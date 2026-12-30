# audio-hal-bridge: the sounds of a call: at its end, busy, when the other side answers, and the
# ringback tone when the network sends none. Loading the sound (16 bit stereo PCM WAV at
# 48 kHz, at most 3 s), feedbackd's "silent" profile, the start with the call's volume (or the
# headset's own over SCO), the mix on top of the sinks in the playback thread, normal mode after
# the jingle has sounded (or after the safety timeout), a call that starts meanwhile, and the same
# through callaudiod's SelectMode on the test's own D-Bus session bus.

import shutil
import subprocess
import wave

import pytest

from conftest import PKG
from dhw_audio_helpers import Bus, audio  # noqa: F401 (fixture)

RATE = 48000
CHUNK_FRAMES = 4096  # the stand-in HAL's transfer: 16384 bytes, stereo, 16 bit


@pytest.fixture(scope="module")
def bus(tmp_path_factory):
    b = Bus(tmp_path_factory.mktemp("bus"))
    yield b.address
    b.stop()


def write_wav(path, frames, value=1000, channels=2, rate=RATE, width=2, last=None):
    samples = [value] * (frames * channels)
    if last is not None and samples:
        samples[-1] = last
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"".join(s.to_bytes(width, "little", signed=True) for s in samples))


def no_schemas(cwd):
    """Settings schemas only from the test directory (none unless a test compiles one)."""
    d = cwd / "data"
    (d / "glib-2.0" / "schemas").mkdir(parents=True, exist_ok=True)
    return {"XDG_DATA_DIRS": d}


def feedbackd_schema(cwd, profile, key="profile"):
    """feedbackd's schema as on the phone (type s with choices), its default the profile given."""
    if shutil.which("glib-compile-schemas") is None:
        pytest.skip("no glib-compile-schemas")
    env = no_schemas(cwd)
    d = env["XDG_DATA_DIRS"] / "glib-2.0" / "schemas"
    (d / "org.sigxcpu.feedbackd.gschema.xml").write_text(f"""<schemalist>
  <schema id="org.sigxcpu.feedbackd" path="/org/sigxcpu/feedbackd/">
    <key name="{key}" type="s">
      <choices><choice value='full'/><choice value='quiet'/><choice value='silent'/></choices>
      <default>'{profile}'</default>
    </key>
  </schema>
</schemalist>
""")
    subprocess.run(["glib-compile-schemas", str(d)], check=True)
    return env


def hal(out):
    return [line for line in out.splitlines() if line.startswith(("out-", "out routing", "playback"))]


def lines_of(out, *prefixes):
    return [line for line in out.splitlines() if line.startswith(prefixes)]


# ---- the sound ----

def test_jingle_loaded(audio):
    write_wav(audio.cwd / "j.wav", 4800, value=1200, last=-7)
    assert "jingle-load frames=4800 first=1200 last=-7" in audio("jingle-load:j.wav")


@pytest.mark.parametrize("name, frames", [("call-end", 40800), ("call-busy", 57600), ("call-connected", 40800)])
def test_the_packaged_sounds_load(audio, name, frames):
    # The files the package installs: 48 kHz, starting and ending in silence
    shutil.copy(PKG / "audio-hal-bridge" / f"{name}.wav", audio.cwd / "packaged.wav")
    out = audio("jingle-load:packaged.wav")
    assert f"jingle-load frames={frames} first=0 last=0" in out


def test_jingle_after_other_chunks(audio):
    # A LIST chunk of odd length before fmt: chunks are padded to even sizes
    write_wav(audio.cwd / "plain.wav", 10)
    data = (audio.cwd / "plain.wav").read_bytes()
    body = b"LIST" + (3).to_bytes(4, "little") + b"abc\0" + data[12:]
    (audio.cwd / "j.wav").write_bytes(b"RIFF" + (len(body) + 4).to_bytes(4, "little") + b"WAVE" + body)
    assert "jingle-load frames=10 first=1000 last=1000" in audio("jingle-load:j.wav")


@pytest.mark.parametrize("kind", ["mono", "rate", "width", "long", "missing", "garbage", "truncated", "no-fmt"])
def test_jingle_refused(audio, kind):
    path = audio.cwd / "j.wav"
    if kind == "mono":
        write_wav(path, 100, channels=1)
    elif kind == "rate":
        write_wav(path, 100, rate=44100)
    elif kind == "width":
        write_wav(path, 100, value=10, width=1)
    elif kind == "long":
        write_wav(path, 3 * RATE + 1)
    elif kind == "garbage":
        path.write_bytes(b"OggS" + bytes(60))
    elif kind == "truncated":
        write_wav(path, 100)
        path.write_bytes(path.read_bytes()[:-8])  # the data chunk says more than there is
    elif kind == "no-fmt":
        path.write_bytes(b"RIFF" + (16).to_bytes(4, "little") + b"WAVE" + b"data" + (4).to_bytes(4, "little") +
                         bytes(4))
    out = audio("jingle-load:j.wav")
    assert "jingle-load frames=0 first=0 last=0" in out
    if kind == "missing":
        assert "audio-hal-bridge: no call sound j.wav" in out
    else:
        assert "audio-hal-bridge: call sound j.wav is not 16 bit stereo PCM at 48000 Hz up to 3 s" in out


# ---- feedbackd's profile ----

def test_feedback_silent_without_feedbackd(audio):
    assert "feedback-silent=0" in audio("feedback-silent", **no_schemas(audio.cwd))


@pytest.mark.parametrize("profile,key,silent", [("silent", "profile", 1), ("quiet", "profile", 0),
                                                ("full", "profile", 0), ("silent", "other", 0)])
def test_feedback_silent(audio, profile, key, silent):
    assert f"feedback-silent={silent}" in audio("feedback-silent", **feedbackd_schema(audio.cwd, profile, key))


# ---- start, cancel, the volume ----

def start(audio, *cmds, **env):
    return audio("compact", "route:0:0:0:1:0:0:0", *cmds, "call-end:start", **(env or no_schemas(audio.cwd)))


def test_no_jingle_no_wait(audio):
    out = start(audio)
    assert "call-end-start=0" in out
    assert "call-end ending=0 gen=0 timeout=0 call=1 playing=0 pos=0 gain=0.000 jingle-gen=0" in out


def test_silent_profile_no_wait(audio):
    out = start(audio, "jingle:100:1000", **feedbackd_schema(audio.cwd, "silent"))
    assert "call-end-start=0" in out and "timeout-add" not in out


@pytest.mark.parametrize("cmds,gain", [
    (["set:call_step:7"], "1.000"),
    (["set:call_step:3"], "0.206"),                                         # 24 dB from the top: -13.7 dB
    (["set:role_phone_gain:0.5", "set:voice_applied:0.6"], "0.331"),        # role based: what the HAL got
    (["set:role_phone_gain:0.5", "set:voice_applied:0"], "0.094"),          # never below the first step
])
def test_start_with_the_call_volume(audio, cmds, gain):
    out = start(audio, "jingle:4800:1000", *cmds)
    assert "call-end-start=1" in out
    # Call mode stays; the safety timeout: the jingle's 100 ms, the warm-up, the slack
    assert "timeout-add 2600" in out and "set-mode=0" not in out
    assert f"call-end ending=1 gen=1 timeout=1 call=1 playing=1 pos=0 gain={gain} jingle-gen=1" in out
    assert f"audio-hal-bridge: call end sound, gain {float(gain):.2f}" in out


def test_start_on_bluetooth_leaves_the_volume_to_the_headset(audio):
    out = audio("compact", "jingle:4800:1000", "set:call_step:2", "route:1:0:0:1:0:0:0", "call-end:start",
                **no_schemas(audio.cwd))
    assert "call-end ending=1 gen=1 timeout=1 call=1 playing=1 pos=0 gain=1.000 jingle-gen=1" in out


def test_cancel(audio):
    out = audio("compact", "route:0:0:0:1:0:0:0", "jingle:4800:1000", "set:call_step:6", "call-end:start",
                "call-end:cancel", **no_schemas(audio.cwd))
    assert "timeout-remove 2600" in out
    assert "audio-hal-bridge: call end sound cut short: a call again" in out
    assert out.splitlines()[-1] == "call-end ending=0 gen=2 timeout=0 call=1 playing=0 pos=0 gain=0.674 jingle-gen=1"


def test_safety_timeout(audio):
    out = audio("compact", "route:0:0:0:1:0:0:0", "jingle:4800:1000", "call-end:start", "fire:2600", "call-end:state",
                **no_schemas(audio.cwd))
    lines = out.splitlines()
    i = lines.index("audio-hal-bridge: call end sound not through in time")
    assert "set-mode=0" in lines[i:] and "audio-hal-bridge: normal mode" in lines[i:]
    # The input is opened anew after the call, as without the jingle
    assert "close-in 0x80000004" in lines[i:]
    assert lines[-1].startswith("call-end ending=0 gen=1 timeout=0 call=0 playing=0")


# ---- the playback thread ----

def test_jingle_played_then_normal_mode(audio):
    out = audio("setup", "compact", "route:0:0:0:1:0:0:0", "set:call_step:7", "jingle:5000:1000", "call-end:start",
                "at:out-standby:1:async:quit", "run-playback", "idle", "fire:200", "call-end:state",
                **no_schemas(audio.cwd))
    # Out of standby: the warm-up, the jingle (one whole transfer, the rest of it with silence
    # after it), the linger, standby; nothing streams in any sink
    assert hal(out)[:5] == ["out routing=1", "out-write silence x6", "out-write data 1000..1000", "out-write data 1000..0",
                            "out-write silence x35"]
    lines = out.splitlines()
    i = lines.index("timeout-add 200")
    j = lines.index("audio-hal-bridge: call end sound played")
    assert i < j and "timeout-remove 2604" in lines[i:j + 1]
    assert "set-mode=0" in lines[j:] and "audio-hal-bridge: normal mode" in lines[j:]
    assert lines[-1].startswith("call-end ending=0 gen=1 timeout=0 call=0 playing=0 pos=5000")


def test_jingle_on_top_of_a_sink(audio):
    out = audio("setup", "compact", "route:0:0:0:1:0:0:0", "set:call_step:7", "jingle:4096:30000",
                "stream:hal_earpiece:value:20000", "on:hal_earpiece", "call-end:start",
                "at:out-write:7:sync:off:hal_earpiece", "at:out-standby:1:async:quit", "run-playback",
                **no_schemas(audio.cwd))
    assert "out-write data 32767..32767" in hal(out)


def test_jingle_of_an_ended_call_does_not_end_the_next(audio):
    # The jingle of the first end sounded, then a call came and ended again: the first one's
    # tail must not end the second one's call mode early
    out = audio("setup", "compact", "route:0:0:0:1:0:0:0", "jingle:100:1000", "call-end:start",
                "at:out-standby:1:async:quit", "run-playback", "idle", "call-end:cancel", "call-end:start",
                "fire:200", "call-end:state", **no_schemas(audio.cwd))
    assert "audio-hal-bridge: call end sound played" not in out
    assert out.splitlines()[-1].startswith("call-end ending=1 gen=3 timeout=1 call=1 playing=1")


# ---- busy, and the other side answers ----

BUSY = "call-signal:(int32 1, int32 7, uint32 5)"
ENDED = "call-signal:(int32 4, int32 7, uint32 4)"
ANSWERED = "call-signal:(int32 2, int32 4, uint32 3)"


def test_busy_plays_the_busy_tone_twice(audio):
    out = audio("setup", "compact", "route:0:0:0:1:0:0:0", "set:call_step:7", "jingle:100:1000", "jingle:4096:2000:busy",
                BUSY, "call-end:start", "at:out-standby:1:async:quit", "run-playback", "idle", "fire:200",
                "call-end:state", **no_schemas(audio.cwd))
    assert "audio-hal-bridge: call busy sound, gain 1.00" in out and "call end sound," not in out
    # Both rounds without a gap, and the safety timeout after both
    assert "out-write data 2000..2000 x2" in hal(out)
    assert "timeout-add 2670" in out
    assert out.splitlines()[-1].startswith("call-end ending=0 gen=1 timeout=0 call=0 playing=0 pos=8192")


def test_a_sound_starts_over_within_a_transfer(audio):
    # 3000 frames twice in transfers of 4096: the second transfer ends in silence, the first has none
    out = audio("setup", "compact", "route:0:0:0:1:0:0:0", "set:call_step:7", "jingle:3000:2000:busy", BUSY,
                "call-end:start", "at:out-standby:1:async:quit", "run-playback", **no_schemas(audio.cwd))
    assert hal(out)[2:4] == ["out-write data 2000..2000", "out-write data 2000..0"]


@pytest.mark.parametrize("signals", [[ENDED], [BUSY, ENDED], []])
def test_a_usual_end_has_the_usual_sound(audio, signals):
    out = start(audio, "jingle:100:1000", "jingle:100:2000:busy", *signals)
    assert "audio-hal-bridge: call end sound, gain" in out


def test_busy_without_its_sound_ends_as_usual(audio):
    assert "audio-hal-bridge: call end sound, gain" in start(audio, "jingle:100:1000", BUSY)


def test_busy_counts_for_one_call(audio):
    out = start(audio, "jingle:100:1000", "jingle:100:2000:busy", BUSY, "call-end:start", "call-end:cancel")
    assert out.count("audio-hal-bridge: call busy sound") == 1
    assert out.count("audio-hal-bridge: call end sound, gain") == 1


def test_busy_plays_with_the_silent_profile_too(audio):
    # The phone does not ring then; that the other side is busy is part of the call
    out = start(audio, "jingle:100:2000:busy", BUSY, **feedbackd_schema(audio.cwd, "silent"))
    assert "call-end-start=1" in out and "audio-hal-bridge: call busy sound" in out


def test_answered_plays_on_top_of_the_call(audio):
    out = audio("setup", "compact", "route:0:0:0:1:0:0:0", "set:call_step:7", "jingle:4096:3000:connected", ANSWERED,
                "at:out-standby:1:async:quit", "run-playback", "idle", "fire:200", "call-end:state",
                **no_schemas(audio.cwd))
    assert "audio-hal-bridge: call connected sound, gain 1.00" in out
    assert "out-write data 3000..3000" in hal(out)
    # The call goes on
    assert "set-mode=0" not in out.split("connected sound")[1]
    assert out.splitlines()[-1].startswith("call-end ending=0 gen=0 timeout=0 call=1 playing=0 pos=4096")


@pytest.mark.parametrize("route, cmds", [
    ("route:0:0:0:1:0:0:0", ["call-signal:(int32 3, int32 4, uint32 3)"]),  # an incoming call, taken here
    ("route:0:0:0:1:0:0:0", ["call-signal:(int32 5, int32 4, uint32 0)"]),  # back from hold
    ("route:0:0:0:1:0:0:0", ["call-signal:(int32 1, int32 2, uint32 1)"]),  # it rings there
    ("route:0:0:0:1:0:0:0", ["call-signal:(int32 2, int32 4)"]),            # not the signal expected
    ("route:0:0:0:0:0:0:0", [ANSWERED]),                                    # no call mode
])
def test_no_connected_sound(audio, route, cmds):
    out = audio("compact", route, "jingle:100:3000:connected", *cmds, "call-end:state", **no_schemas(audio.cwd))
    assert "connected sound" not in out and "playing=0" in out


def test_no_connected_sound_silent_profile_or_at_an_end(audio):
    cmds = ["compact", "route:0:0:0:1:0:0:0", "jingle:100:3000:connected", "jingle:100:1000"]
    assert "connected sound" not in audio(*cmds, ANSWERED, **feedbackd_schema(audio.cwd, "silent"))
    (audio.cwd / "data").rename(audio.cwd / "silent")
    assert "connected sound" not in audio(*cmds, "call-end:start", ANSWERED, **no_schemas(audio.cwd))


def test_the_end_takes_over_from_the_connected_sound(audio):
    # Hung up at once: the connected sound's end must not end the end sound's call mode
    out = audio("setup", "compact", "route:0:0:0:1:0:0:0", "jingle:100:3000:connected", "jingle:100:1000", ANSWERED,
                "at:out-standby:1:async:quit", "run-playback", "idle", "call-end:start", "fire:200", "call-end:state",
                **no_schemas(audio.cwd))
    assert "audio-hal-bridge: call end sound played" not in out
    assert out.splitlines()[-1].startswith("call-end ending=1 gen=1 timeout=1 call=1 playing=1")


# ---- the ringback tone ----

RING = "ringback-signal:(true,)"
RING_OFF = "ringback-signal:(false,)"
CALL = ["compact", "route:0:0:0:1:0:0:0", "set:call_step:7", "jingle:3000:2000:ringback"]


def test_the_ringback_tone(audio):
    # 425 Hz, one second on and four off, both channels alike, no click at its ends
    out = audio("ringback-make")
    line = lines_of(out, "ringback frames")[0].split(" peaks ")
    assert line[0] == "ringback frames=240000 periods=425 first=0"
    peaks = [int(p) for p in line[1].split()]
    assert len(peaks) == 50 and all(4900 <= p <= 5000 for p in peaks[:10]) and not any(peaks[10:])


def test_ringback_repeats_until_it_stops(audio):
    # Longer than the sound: 3000 frames fill transfers of 4096 without a gap, until the signal
    out = audio("setup", *CALL, RING, f"at:out-write:12:async:{RING_OFF}", "at:out-standby:1:async:quit",
                "run-playback", "call-end:state", **no_schemas(audio.cwd))
    assert "audio-hal-bridge: ringback tone, gain 1.00" in out
    data = [line for line in hal(out) if line.startswith("out-write data")]
    assert data and all(line.startswith("out-write data 2000..2000") for line in data)
    assert "audio-hal-bridge: ringback tone off" in out
    # The call goes on
    assert "set-mode=0" not in out.split("ringback tone, gain")[1]
    assert "call=1 playing=0" in out.splitlines()[-1]


@pytest.mark.parametrize("stop", [RING_OFF, "call-signal:(int32 2, int32 4, uint32 3)",
                                  "call-signal:(int32 1, int32 7, uint32 4)"])
def test_ringback_ends(audio, stop):
    # The network's own tone comes, the other side answers, the call ends; once each
    out = audio(*CALL, RING, RING, stop, stop, "call-end:state", **no_schemas(audio.cwd))
    assert out.count("audio-hal-bridge: ringback tone, gain") == 1
    assert out.count("audio-hal-bridge: ringback tone off") == 1
    assert "playing=0" in out.splitlines()[-1]


def test_ringback_goes_on_beside_another_call(audio):
    # The call on hold is resumed or ends: not the one that rings
    out = audio(*CALL, RING, "call-signal:(int32 5, int32 4, uint32 0)", ENDED, "ringback-signal:(int32 0,)",
                "call-end:state", **no_schemas(audio.cwd))
    assert "ringback tone off" not in out and "playing=1" in out.splitlines()[-1]


def test_ringback_gives_way_to_the_connected_and_the_busy_sound(audio):
    out = audio(*CALL, "jingle:100:3000:connected", RING, ANSWERED, RING_OFF, "call-end:state",
                **no_schemas(audio.cwd))
    assert out.index("ringback tone off") < out.index("call connected sound")
    assert "playing=1" in out.splitlines()[-1]  # the connected sound goes on
    out = audio(*CALL, "jingle:100:3000:busy", RING, BUSY, "call-end:start", RING, **no_schemas(audio.cwd))
    assert "audio-hal-bridge: call busy sound" in out
    assert out.count("ringback tone, gain") == 1  # not over the end of the call


def test_ringback_plays_with_the_silent_profile_too(audio):
    assert "ringback tone, gain" in audio(*CALL, RING, **feedbackd_schema(audio.cwd, "silent"))


def test_ringback_follows_the_volume(audio):
    out = audio(*CALL, RING, "step-volume:3", "call-end:state", **no_schemas(audio.cwd))
    assert "gain=0.206" in out.splitlines()[-1]


# ---- through callaudiod's API and the calls' signals ----

def test_select_mode_plays_the_jingle_first(audio, bus):
    write_wav(audio.cwd / "call-end.wav", 4800)
    r = audio.main(["dbus-wait", "dbus:SelectMode:(uint32 1,)", "barrier",
                    "dbus:SelectMode:(uint32 0,)", "dbus:SelectMode:(uint32 0,)", "barrier",
                    "delay:500:barrier", "fire:200", "barrier", "dbus-get:AudioMode", "sigterm"],
                   bus=bus, **no_schemas(audio.cwd))
    out = r.stdout
    lines = out.splitlines()
    # Both replies at once; one jingle; normal mode only after it sounded
    assert lines_of(out, "reply")[:3] == ["reply SelectMode (true,)"] * 3
    assert out.count("audio-hal-bridge: call end sound, gain 0.67") == 1
    j = lines.index("audio-hal-bridge: call end sound played")
    assert lines.index("audio-hal-bridge: call mode") < j
    assert lines.index("audio-hal-bridge: normal mode") > j
    assert lines_of(out, "reply AudioMode") == ["reply AudioMode (<uint32 0>,)"]


def test_select_mode_call_again_cuts_it_short(audio, bus):
    write_wav(audio.cwd / "call-end.wav", 4800)
    r = audio.main(["dbus-wait", "dbus:SelectMode:(uint32 1,)", "barrier", "dbus:SelectMode:(uint32 0,)",
                    "dbus:SelectMode:(uint32 1,)", "barrier", "dbus-get:AudioMode", "sigterm"],
                   bus=bus, **no_schemas(audio.cwd))
    out = r.stdout
    assert "audio-hal-bridge: call end sound cut short: a call again" in out
    assert "audio-hal-bridge: normal mode" not in out
    assert lines_of(out, "reply AudioMode") == ["reply AudioMode (<uint32 1>,)"]


def call_sounds(audio):
    write_wav(audio.cwd / "call-end.wav", 480)
    write_wav(audio.cwd / "call-busy.wav", 480)
    write_wav(audio.cwd / "call-connected.wav", 480)


def test_an_answered_call_then_a_busy_one(audio, bus):
    call_sounds(audio)
    call = ["dbus:SelectMode:(uint32 1,)"]
    end = ["dbus:SelectMode:(uint32 0,)", "barrier"]
    r = audio.main(["dbus-wait", "mm-own", "delay:300:barrier", *call, "mm-call:(int32 2, int32 4, uint32 3)",
                    "delay:300:barrier", "mm-call:(int32 4, int32 7, uint32 4)", "delay:300:barrier", *end,
                    *call, "mm-call:(int32 1, int32 7, uint32 5)", "delay:300:barrier", *end, "sigterm"],
                   bus=bus, system_bus=bus, **no_schemas(audio.cwd))
    assert "mm-own=1" in r.stdout
    sounds = [line.split(",")[0] for line in r.stdout.splitlines() if " sound, gain" in line]
    assert sounds == [f"audio-hal-bridge: call {s} sound" for s in ("connected", "end", "busy")]


def test_ringback_from_ofono(audio, bus):
    # Once before call mode (it starts with it), once hung up while it rings, and never after
    call_sounds(audio)
    ring, call, end = "ofono-ringback:true", "dbus:SelectMode:(uint32 1,)", "dbus:SelectMode:(uint32 0,)"
    r = audio.main(["dbus-wait", "ofono-own", "delay:300:barrier", ring, "delay:300:barrier", call, "barrier",
                    "ofono-ringback:false", "delay:300:barrier", ring, "delay:300:barrier", end, "barrier",
                    call, "barrier", "sigterm"], bus=bus, system_bus=bus, **no_schemas(audio.cwd))
    assert "ofono-own=1" in r.stdout
    assert [line.split(":")[1].split(",")[0].strip() for line in r.stdout.splitlines()
            if "ringback tone" in line or "call mode" in line or "end sound, gain" in line] == [
                "call mode", "ringback tone", "ringback tone off", "ringback tone", "ringback tone off",
                "call end sound", "call mode"]


def test_a_new_call_forgets_the_busy_one(audio, bus):
    # Busy before call mode came: nothing sounds, and the next call ends as usual
    call_sounds(audio)
    r = audio.main(["dbus-wait", "mm-own", "delay:300:barrier", "mm-call:(int32 1, int32 7, uint32 5)",
                    "delay:300:barrier", "dbus:SelectMode:(uint32 1,)", "dbus:SelectMode:(uint32 0,)", "barrier",
                    "sigterm"], bus=bus, system_bus=bus, **no_schemas(audio.cwd))
    assert "audio-hal-bridge: call end sound, gain" in r.stdout
    assert "busy sound" not in r.stdout


def test_without_a_system_bus(audio, bus):
    r = audio.main(["dbus-wait", "barrier", "delay:300:barrier", "dbus-get:AudioMode", "sigterm"], bus=bus)
    assert "audio-hal-bridge: no busy, ringback and connected sound: " in r.stdout
    assert "reply AudioMode (<uint32 0>,)" in r.stdout
