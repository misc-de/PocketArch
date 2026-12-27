# sm8635-vidc as GStreamer runs it: the real plugin in a GstHarness against a fake msm_vidc and
# dma-heap (vdec/vidc_harness.c). Checked: which elements there are, what the decoders and
# encoders ask of the driver, that every frame comes out as its picture with its time, a new size
# in the middle, draining, seeking, and every way the driver can fail.

import os
import re
from pathlib import Path

import pytest

from conftest import compile_c
from dhw_harness import PKG, SANITIZE, run, sandboxed_source

HERE = Path(__file__).resolve().parent
VIDC = PKG / "sm8635-vidc"
DECODERS = ("vidch264dec", "vidch265dec", "vidcvp9dec", "vidcav1dec")
ENCODERS = ("vidch264enc", "vidch265enc")


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    d = tmp_path_factory.mktemp("vidc")
    sandboxed_source(VIDC / "vidc.h", d, [(f'"/dev/{n}"', f'"dev/{n}"')
                                          for n in ("video32", "video33", "dma_heap/system")])
    # Nothing here waits for a stuck driver for whole seconds
    sources = [sandboxed_source(VIDC / "vidc.c", d, []),
               sandboxed_source(VIDC / "vidcdec.c", d, [("TIMEOUT_US      3000000", "TIMEOUT_US      200000")]),
               sandboxed_source(VIDC / "vidcenc.c", d, [("TIMEOUT_US  2000000", "TIMEOUT_US  200000")])]
    wrap = [f"-Wl,--wrap={f}" for f in ("open", "close", "ioctl", "poll", "mmap")]
    return compile_c(d / "vidc", [HERE / "vdec" / "vidc_harness.c", *sources],
                     flags=[f"-I{d}", *SANITIZE, "-Wextra", "-Wno-unused-parameter",
                            "-Wno-missing-field-initializers", *wrap],
                     pkgs=("gstreamer-1.0", "gstreamer-video-1.0", "gstreamer-allocators-1.0",
                           "gstreamer-check-1.0"))


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "root"
    (r / "dev/dma_heap").mkdir(parents=True)
    for f in ("video32", "video33", "dma_heap/system"):
        (r / "dev" / f).write_bytes(b"")
    return r


class Result:
    def __init__(self, out, log):
        self.out = out.splitlines()
        self.log = log.read_text().splitlines() if log.exists() else []
        self.pictures = self.lines("picture ")
        self.errors = self.lines("error ")

    def lines(self, prefix):
        return [line[len(prefix):] for line in self.out if line.startswith(prefix)]

    def logged(self, prefix):
        return [line[len(prefix):] for line in self.log if line.startswith(prefix)]


@pytest.fixture
def play(exe, root):
    def go(*script, **fake):
        tmp = root.parent
        (tmp / "script").write_text("\n".join(script) + "\n")
        log = tmp / "fake.log"
        log.unlink(missing_ok=True)
        env = dict(os.environ, FAKE_LOG=str(log), HOME=str(tmp), XDG_CACHE_HOME=str(tmp / "cache"),
                   GST_REGISTRY_1_0=str(tmp / "registry.bin"), GST_PLUGIN_SYSTEM_PATH_1_0="",
                   GST_PLUGIN_PATH_1_0="", GST_DEBUG="0")
        env.update({k: str(v) for k, v in fake.items()})
        r = Result(run(exe, tmp / "script", env=env, cwd=root, timeout=60).stdout, log)
        # Whatever happened: no device, heap or buffer stays open
        assert r.lines("left open ") == ["0"]
        return r
    return go


# ---- Registration ----

def test_elements_above_the_software_codecs(play):
    # primary + 2
    assert play().lines("registered ") == [f"{e} 258" for e in DECODERS + ENCODERS]


@pytest.mark.parametrize("fault", [{"FAKE_CARD": "someone else's"}, {"FAKE_FAIL": "querycap:0:25"},
                                   {"FAKE_FAIL": "open:0:13"}])
def test_nothing_where_the_driver_is_not(play, fault):
    assert play(**fault).lines("registered ") == []


def test_only_what_has_its_node(play, root):
    (root / "dev/video33").unlink()
    assert play().lines("registered ") == [f"{e} 258" for e in DECODERS]


def test_an_interrupted_call_is_made_again(play):
    assert len(play(FAKE_FAIL="querycap:1:4").lines("registered ")) == 6


# ---- Decoding ----

H264 = "video/x-h264,stream-format=byte-stream,alignment=au,profile=high,width=160,height=120,framerate=25/1"
H265 = "video/x-h265,stream-format=byte-stream,alignment=au,profile=main-10,width=160,height=120,framerate=25/1"
VP9 = "video/x-vp9,alignment=super-frame,profile=(string)0,width=160,height=120,framerate=25/1"
AV1 = "video/x-av1,stream-format=obu-stream,alignment=tu,profile=main,width=160,height=120,framerate=25/1"
SPS, PPS = "00000001670102", "000000016803"
KEY = SPS + PPS + "00000165"


def data(w=160, h=120, depth=8, kind="v", start="00000141"):
    return f"data {start}{f'#{w}x{h}:{depth}:{kind}'.encode().hex()}"


def shown(i, ms, fmt="NV12", size="160x120", stride=160, key=1):
    y, uv = 16 + i, 128 + i
    return f"pts={ms} key={key} {fmt} {size} y={y}..{y} uv={uv}..{uv} stride={stride}"


def keys_apart(pictures):
    return [re.sub(r"key=\d ", "key=1 ", p) for p in pictures]


def test_every_frame_is_its_picture(play):
    r = play("element vidch264dec", "meta", f"caps {H264}", data(start=KEY), data(), data(), "eos")
    assert r.lines("caps ") == ["1"] and r.lines("push ") == ["ok"] * 3 and r.errors == []
    # As the driver laid them out, not copied: its pitch
    assert keys_apart(r.pictures) == [shown(i, 40 * i, stride=256) for i in range(3)]
    assert r.logged("s_fmt ") == ["out H264 160x120", "cap NV12 160x128"]
    # The frames' numbers as times, spaced as the video's frames
    assert [line.rsplit(" ", 1)[1] for line in r.logged("decode ")] == ["0", "40000", "80000"]
    # What the driver needs and two more
    assert r.logged("reqbufs ") == ["out 8", "cap 5", "cap 0", "out 0"]


@pytest.mark.parametrize("element, caps, fourcc", [("vidch265dec", H265, "HEVC"), ("vidcvp9dec", VP9, "VP90"),
                                                   ("vidcav1dec", AV1, "AV10")])
def test_the_other_codecs(play, element, caps, fourcc):
    r = play(f"element {element}", f"caps {caps}", data(), data(), "eos")
    assert r.errors == [] and len(r.pictures) == 2
    assert r.logged("s_fmt out ") == [f"{fourcc} 160x120"]


def test_ten_bits(play):
    r = play("element vidch265dec", "meta", f"caps {H265}", data(depth=10), "eos")
    assert keys_apart(r.pictures) == [shown(0, 0, fmt="P010_10LE", stride=384)]


def test_copied_for_who_does_not_read_the_layout(play):
    r = play("element vidch264dec", f"caps {H264}", data(), data(), "eos")
    assert keys_apart(r.pictures) == [shown(i, 40 * i) for i in range(2)]


def test_not_copied_when_the_layout_is_the_plain_one(play):
    caps = H264.replace("160", "256").replace("height=120", "height=128")
    r = play("element vidch264dec", f"caps {caps}", data(256, 128), "eos")
    assert keys_apart(r.pictures) == [shown(0, 0, size="256x128", stride=256)]


def test_hidden_pictures_are_not_shown(play):
    r = play("element vidcvp9dec", f"caps {VP9}", data(), data(kind="h"), data(), "eos")
    assert [p.split()[0] for p in r.pictures] == ["pts=0", "pts=80"]


def test_a_new_size_in_the_middle(play):
    """The pictures from before still come, then the new ones in their size"""
    r = play("element vidch264dec", "meta", f"caps {H264}", data(), data(), data(320, 240), data(320, 240), "eos",
             FAKE_LAZY=1)
    assert keys_apart(r.pictures) == [shown(0, 0, stride=256), shown(1, 40, stride=256),
                                      shown(2, 80, size="320x240", stride=384),
                                      shown(3, 120, size="320x240", stride=384)]
    assert r.logged("s_fmt cap ") == ["NV12 160x128", "NV12 320x256"]


def test_new_caps_open_the_decoder_again(play):
    r = play("element vidch264dec", f"caps {H264}", data(), f"caps {H264}", data(),
             f"caps {H264.replace('25/1', '50/1')}", data(), "eos")
    assert len(r.pictures) == 3
    assert len(r.logged("s_fmt out ")) == 2
    assert [line.rsplit(" ", 1)[1] for line in r.logged("decode ")] == ["0", "40000", "40000"]


def test_no_frame_rate(play):
    r = play("element vidch264dec", f"caps {H264.replace(',framerate=25/1', '')}", data(), data(), "eos")
    assert [line.rsplit(" ", 1)[1] for line in r.logged("decode ")] == ["0", "33333"]
    assert len(r.pictures) == 2


def test_parameter_sets_again_after_a_seek(play):
    r = play("element vidch264dec", f"caps {H264}", data(start=KEY), data(), "flush", data(), data(start=KEY), "eos")
    assert [line.split()[0] for line in r.logged("decode ")] == [KEY, "00000141", SPS + PPS + "00000141", KEY]


def test_parameter_sets_of_h265(play):
    sets = "0000014001" + "0000014201" + "0000014401"
    r = play("element vidch265dec", f"caps {H265}", data(start=sets + "00000126"), "flush",
             data(start="0000014e01" + "00000102"), "eos")
    assert [line.split()[0] for line in r.logged("decode ")] == [
        sets + "00000126", sets + "0000014e01" + "00000102"]


def test_parameter_sets_alone(play):
    # Nothing but headers in a buffer: kept to their end
    r = play("element vidch264dec", f"caps {H264}", f"data {SPS}{PPS}", "flush", data(), "eos")
    assert [line.split()[0] for line in r.logged("decode ")] == [SPS + PPS, SPS + PPS + "00000141"]


def test_vp9_has_no_parameter_sets(play):
    r = play("element vidcvp9dec", f"caps {VP9}", data(start=KEY), "flush", data(), "eos")
    assert r.logged("decode ")[1].split()[0] == "00000141"


def test_interlaced_video_is_for_others(play):
    for more in (",interlace-mode=interleaved", ",coded-picture-structure=field"):
        r = play("element vidch264dec", f"caps {H264}{more}", data())
        assert r.pictures == [] and r.logged("s_fmt") == []


def test_frames_without_a_picture_do_not_pile_up(play):
    r = play("element vidch264dec", f"caps {H264}", data(), *[data(kind="n")] * 70, data(), "eos")
    assert [p.split()[0] for p in r.pictures] == ["pts=0", f"pts={71 * 40}"]
    assert r.errors == [] and r.lines("eos ") == ["1"]


def test_the_end_without_a_last_picture(play):
    r = play("element vidch264dec", f"caps {H264}", data(), "eos", FAKE_NO_LAST=1)
    assert len(r.pictures) == 1 and r.errors == [] and r.lines("eos ") == ["1"]


def test_the_end_when_the_driver_knows_no_stop(play):
    r = play("element vidch264dec", f"caps {H264}", data(), "eos", FAKE_FAIL="stop:0:25")
    assert len(r.pictures) == 1 and r.errors == []


def test_the_end_before_anything(play):
    r = play("element vidch264dec", f"caps {H264}", "eos")
    assert r.log == [] and r.lines("eos ") == ["1"]


def test_the_end_of_a_stream_nothing_came_of(play):
    r = play("element vidch264dec", f"caps {H264}", data(0, 0), "eos", FAKE_HOLD=1)
    assert r.pictures == [] and r.logged("stop") == [] and r.lines("eos ") == ["1"]


def test_picture_size_the_driver_does_not_tell(play):
    r = play("element vidch264dec", "meta", f"caps {H264}", data(), "eos", FAKE_FAIL="g_selection:0:25,g_ctrl:0:25")
    # with the padding; four buffers and two more
    assert keys_apart(r.pictures) == [shown(0, 0, size="160x128", stride=256)]
    assert "cap 6" in r.logged("reqbufs ")


def test_a_buffer_nobody_knows_is_left_alone(play):
    r = play("element vidch264dec", f"caps {H264}", data(), data(), "eos", FAKE_FAIL="bad_index:1")
    assert len(r.pictures) == 2 and r.errors == []


CANNOT_DECODE = "Cannot use the hardware video decoder"


@pytest.mark.parametrize("fault, what", [
    ("open:4:16", "opening dev/video32: Device or resource busy"),
    ("s_fmt_out:1:22", "VIDIOC_S_FMT: Invalid argument"),
    ("subscribe:2:25", "VIDIOC_SUBSCRIBE_EVENT: Inappropriate ioctl for device"),
    ("reqbufs_out:1:12", "VIDIOC_REQBUFS: Cannot allocate memory"),
    ("alloc:3:12", "allocating input buffers: Cannot allocate memory"),
    ("mmap:1:12", "allocating input buffers: Cannot allocate memory"),
    ("streamon_out:1:5", "VIDIOC_STREAMON: Input/output error"),
])
def test_decoder_that_cannot_be_set_up(play, fault, what):
    # (its node is opened for the fourth time: both were for registering, then the element's own look)
    r = play("element vidch264dec", f"caps {H264}", data(), FAKE_FAIL=fault)
    assert r.errors == [f"{CANNOT_DECODE} | {what}"]
    assert r.lines("push ") == ["error"]


def test_decoder_that_takes_another_format(play):
    r = play("element vidch264dec", f"caps {H264}", data(), FAKE_OTHER_OUT=1)
    assert r.errors == [f"{CANNOT_DECODE} | VIDIOC_S_FMT: Invalid argument"]


@pytest.mark.parametrize("fault", [
    {"FAKE_FAIL": "g_fmt:1"}, {"FAKE_FORMATS": 1}, {"FAKE_FAIL": "s_fmt_cap:1"}, {"FAKE_OTHER_CAP": 1},
    {"FAKE_SHORT": 8192}, {"FAKE_FAIL": "reqbufs_cap:1"}, {"FAKE_FAIL": "qbuf_cap:2"},
    {"FAKE_FAIL": "alloc:10:12"}, {"FAKE_FAIL": "streamon_cap:1"}])
def test_pictures_the_decoder_cannot_give(play, fault):
    r = play("element vidch264dec", f"caps {H264}", data(), "eos", **fault)
    assert r.pictures == []
    assert r.errors[0].split(" | ")[0] == "The hardware decoder cannot decode this video"
    assert r.errors[0].split(" | ")[1].startswith("picture buffers: ")


def test_a_picture_buffer_refused_later(play):
    r = play("element vidch264dec", f"caps {H264}", data(), data(), FAKE_FAIL="qbuf_cap:6")
    assert r.lines("push ")[0] == "error"
    assert r.errors == ["The hardware video decoder failed | no picture buffer: Input/output error"]


def test_a_frame_refused(play):
    r = play("element vidch264dec", f"caps {H264}", data(), FAKE_FAIL="qbuf_out:1:22")
    assert r.errors == ["The hardware video decoder refused data | VIDIOC_QBUF: Invalid argument"]


def test_a_frame_too_large(play):
    r = play("element vidch264dec", f"caps {H264}", data(), FAKE_IN_SIZE=8)
    assert len(r.errors) == 1 and "is too large" in r.errors[0]


def test_a_decoder_that_stopped(play):
    r = play("element vidch264dec", f"caps {H264}", *[data()] * 9, FAKE_HOLD=1, FAKE_LAZY=10000)
    assert r.lines("push ") == ["ok"] * 8 + ["error"]
    assert r.errors == ["The hardware video decoder stopped | no input buffer free for 200 ms"]


def test_poll_fails(play):
    r = play("element vidch264dec", f"caps {H264}", data(), FAKE_FAIL="poll:1:22")
    assert r.lines("push ") == ["error"]


def test_a_device_that_only_reports_an_error(play):
    # does not spin, and ends
    r = play("element vidch264dec", f"caps {H264}", data(0, 0), "eos", FAKE_HOLD=1, FAKE_POLLERR=1)
    assert r.lines("eos ") == ["1"]


def test_the_decoder_says_early_that_it_is_missing(play, root):
    r = play("start vidch264dec", FAKE_FAIL="open:3:16")
    assert r.lines("start ") == ["FAILURE"]
    assert r.errors[0] == f"{CANNOT_DECODE} | opening dev/video32: Device or resource busy"
    r = play("start vidch264dec")
    assert r.lines("start ") == ["SUCCESS"]


@pytest.mark.parametrize("element", ["vidch264dec", "vidch264enc"])
def test_no_heap(play, root, element):
    (root / "dev/dma_heap/system").unlink()
    r = play(f"start {element}")
    assert r.lines("start ") == ["FAILURE"]
    assert r.errors[0] == "Cannot open dev/dma_heap/system | No such file or directory"


# ---- Encoding ----

def raw(w=160, h=128, fmt="NV12", rate="25/1"):
    return f"caps video/x-raw,format={fmt},width={w},height={h},framerate={rate}"


def read(k, w, h):
    """What the fake reads of frame k"""
    y = sum((k + x + yy) % 256 for yy in range(h) for x in range(w))
    uv = sum((k + 2 * x + yy) % 256 for yy in range(h // 2) for x in range(w))
    return f"y={y} uv={uv} first={k},{k}"


@pytest.mark.parametrize("element, fourcc", [("vidch264enc", "H264"), ("vidch265enc", "HEVC")])
def test_every_frame_is_encoded(play, element, fourcc):
    # 132 lines: the driver's chroma plane begins after 160
    r = play(f"element {element}", raw(160, 132), "frame 1", "frame 2", "frame 3", "eos")
    assert r.errors == [] and r.lines("push ") == ["ok"] * 3
    assert r.pictures == [f"pts={40 * i} key={int(i == 0)} pic {i} {read(i + 1, 160, 132)}" for i in range(3)]
    assert r.logged("s_fmt ") == [f"cap {fourcc} 160x132", "out NV12 160x132"]
    assert r.logged("crop ") == ["160x132"] and r.logged("rate ") == ["25/1"]


def controls(r):
    return dict(line.split() for line in r.logged("ctrl "))


# V4L2's numbers of the levels
@pytest.mark.parametrize("element, w, h, rate, bitrate, level", [
    ("vidch264enc", 1280, 720, "30/1", 14000000, 9), ("vidch264enc", 1920, 1080, "30/1", 20000000, 12),
    ("vidch264enc", 1920, 1080, "60/1", 20000000, 15), ("vidch264enc", 3840, 2160, "30/1", 50000000, 15),
    ("vidch264enc", 3840, 2160, "60/1", 50000000, 16),
    ("vidch265enc", 1280, 720, "30/1", 7000000, 4), ("vidch265enc", 1920, 1080, "30/1", 10000000, 6),
    ("vidch265enc", 3840, 2160, "60/1", 35000000, 8)])
def test_rates_and_levels_by_size(play, element, w, h, rate, bitrate, level):
    r = play(f"element {element}", raw(w, h, rate=rate), "frame 1", "eos")
    c, codec = controls(r), element[4:8]
    assert (int(c["bitrate"]), int(c[f"{codec}-level"])) == (bitrate, level)
    assert f"{codec}-profile" in c
    # Key frames once a second, each with the parameter sets
    assert int(c["gop"]) == int(rate.split("/")[0]) - 1
    assert (c["header"], c["prepend"]) == ("1", "1")


def test_what_the_app_asks_for(play):
    r = play("element vidch264enc bitrate=2500 key-int-max=2", raw(fmt="NV21", rate="0/1"),
             *[f"frame {i}" for i in range(4)], "frame 4 key", "eos")
    assert r.lines("property ") == ["bitrate 2500", "key-int-max 2"]
    assert controls(r)["bitrate"] == "2500000"
    assert r.logged("rate ") == ["30/1"]
    assert r.logged("s_fmt out ") == ["NV21 160x128"]
    assert [p.split()[1] for p in r.pictures] == ["key=1", "key=0", "key=1", "key=0", "key=1"]


# V4L2's numbers of the profiles and levels
@pytest.mark.parametrize("accept, out, profile, level", [
    ("video/x-h264", "high (null)", 4, 9),
    ("video/x-h264,profile=main,level=(string)4", "main 4", 2, 11),
    ("video/x-h264,profile=(string){constrained-baseline,baseline},level=(string)3.2", "constrained-baseline 3.2", 1,
     10)])
def test_profile_and_level_as_downstream_takes_them(play, accept, out, profile, level):
    """A screen cast: what the TV knows"""
    r = play("element vidch264enc", f"accept {accept}", raw(), "frame 1", "eos")
    assert r.lines("out ") == [out] and len(r.pictures) == 1
    assert (controls(r)["h264-profile"], controls(r)["h264-level"]) == (str(profile), str(level))


@pytest.mark.parametrize("element, accept", [("vidch264enc", "video/x-h264,profile=(string)high-10"),
                                             ("vidch264enc", "video/x-h264,level=(string)1b"),
                                             ("vidch265enc", "video/x-h265,level=(string)4")])
def test_what_the_encoder_cannot_give_is_refused(play, element, accept):
    r = play(f"element {element}", f"accept {accept}", raw(), "frame 1")
    assert r.pictures == [] and r.log == []


def test_frames_of_the_same_time(play):
    r = play("element vidch264enc", raw(), "frame 1", "frame 2 late", "frame 3", "eos")
    assert [p.split()[0] for p in r.pictures] == ["pts=0", "pts=40", "pts=40"]


def test_a_new_format_and_a_seek(play):
    r = play("element vidch264enc", raw(), "frame 1", raw(320, 240), "frame 2", "flush", "frame 3", "eos",
             FAKE_LAZY=2)
    assert r.logged("s_fmt out ") == ["NV12 160x128", "NV12 320x240", "NV12 320x240"]
    # the first came out before the new format, the second went with the seek
    assert [p.split()[0] for p in r.pictures] == ["pts=0", "pts=80"]


def test_controls_the_encoder_does_not_have(play):
    r = play("element vidch264enc", raw(), "frame 1", "eos", FAKE_FAIL="s_ctrl:0:22,s_parm:1:25")
    assert len(r.pictures) == 1 and r.errors == []


CANNOT_ENCODE = "Cannot use the hardware video encoder"


@pytest.mark.parametrize("fault, what", [
    ({"FAKE_FAIL": "open:3:16"}, "opening dev/video33: Device or resource busy"),
    ({"FAKE_FAIL": "s_fmt_cap:1:22"}, "VIDIOC_S_FMT (bitstream): Invalid argument"),
    ({"FAKE_OTHER_CAP": 1}, "VIDIOC_S_FMT (bitstream): Invalid argument"),
    ({"FAKE_FAIL": "s_fmt_out:1:22"}, "VIDIOC_S_FMT (frames): Invalid argument"),
    ({"FAKE_OTHER_OUT": 1}, "VIDIOC_S_FMT (frames): Invalid argument"),
    ({"FAKE_SHORT": 1}, "the frame layout: Invalid argument"),
    ({"FAKE_FAIL": "s_selection:1:22"}, "VIDIOC_S_SELECTION: Invalid argument"),
    ({"FAKE_FAIL": "g_fmt:1:22"}, "VIDIOC_G_FMT: Invalid argument"),
    ({"FAKE_FAIL": "reqbufs_cap:1:12"}, "VIDIOC_REQBUFS: Cannot allocate memory"),
    ({"FAKE_FAIL": "alloc:2:12"}, "allocating frame buffers: Cannot allocate memory"),
    ({"FAKE_FAIL": "alloc:8:12"}, "allocating bitstream buffers: Cannot allocate memory"),
    ({"FAKE_FAIL": "qbuf_cap:1:22"}, "VIDIOC_QBUF: Invalid argument"),
    ({"FAKE_FAIL": "streamon_cap:1:5"}, "VIDIOC_STREAMON: Input/output error"),
])
def test_encoder_that_cannot_be_set_up(play, fault, what):
    r = play("element vidch264enc", raw(), "frame 1", **fault)
    assert r.errors == [f"{CANNOT_ENCODE} | {what}"]
    assert r.lines("push ") == ["error"]


def test_pictures_without_a_frame(play):
    """One with a time no frame has, one that is empty: left out, the end does not hang on them"""
    r = play("element vidch264enc", raw(), "frame 1", "frame 2", "frame 3", "eos", FAKE_STRANGER=0, FAKE_EMPTY=1)
    assert [p.split()[0] for p in r.pictures] == ["pts=80"]
    assert r.errors == [] and r.lines("eos ") == ["1"]


def test_an_encoded_picture_nobody_knows_is_left_alone(play):
    r = play("element vidch264enc", raw(), "frame 1", "frame 2", "eos", FAKE_FAIL="bad_index:1")
    assert len(r.pictures) == 2 and r.errors == []


def test_a_bitstream_buffer_refused_later(play):
    r = play("element vidch264enc", raw(), "frame 1", FAKE_FAIL="qbuf_cap:7:22")
    assert r.errors == ["The hardware video encoder failed | VIDIOC_QBUF: Invalid argument"]


def test_a_frame_the_encoder_refuses(play):
    r = play("element vidch264enc", raw(), "frame 1", FAKE_FAIL="qbuf_out:1:22")
    assert r.errors == ["The hardware video encoder refused a frame | VIDIOC_QBUF: Invalid argument"]


def test_a_frame_that_cannot_be_read(play):
    r = play("element vidch264enc", raw(), "frame 1 short")
    assert [e.split(" | ")[0] for e in r.errors] == ["Cannot read the frame"]


def test_an_encoder_that_reports_an_error(play):
    r = play("element vidch264enc", raw(), "frame 1", FAKE_POLLERR=1)
    assert [e.split(" | ")[0] for e in r.errors] == ["The hardware video encoder failed"]
    r = play("element vidch264enc", raw(), "frame 1", FAKE_FAIL="poll:1:22")
    assert r.lines("push ") == ["error"]


def test_an_encoder_that_stopped(play):
    r = play("element vidch264enc", raw(), *[f"frame {i}" for i in range(7)], FAKE_HOLD=1, FAKE_LAZY=10000)
    assert r.lines("push ") == ["ok"] * 6 + ["error"]
    assert r.errors == ["The hardware video encoder stopped | no frame buffer free for 200 ms"]


# ---- Next to GStreamer's own ----

def test_gstreamers_v4l2_codecs_stay_out_of_the_way():
    """They register for this driver but cannot use it"""
    conf = (VIDC / "60-sm8635-vidc.conf").read_text().splitlines()
    ranks = dict(f.split(":") for f in conf[-1].removeprefix("GST_PLUGIN_FEATURE_RANK=").split(","))
    assert ranks == {f"v4l2{c}": "NONE" for c in ("h264dec", "h265dec", "vp9dec", "h264enc", "h265enc")}
