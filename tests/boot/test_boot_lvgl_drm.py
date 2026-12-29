# How unl0kr and plinius-progress drive the display with LVGL's DRM backend (lvgl-0001 to
# lvgl-0003 of pkgbuilds/buffybox, linked from pkgbuilds/pocketarch-progress), in the tree each
# package's prepare() makes, compiled for the host with stand-ins for libdrm:
#  - the output (drm_find_connector, c/drm_connector.c): the panel of a Qualcomm phone, listed after
#    the writeback connectors its driver reports as connected all the time; a device with nothing
#    but virtual connectors (virtio-gpu in QEMU); a connector asked for by its id; and that
#    everything taken from libdrm is given back
#  - the commits (drm_dmabuf_set_plane, c/drm_commit.c): the first one, the modeset, blocking and
#    with the plane unrotated, as compositors take the display over from the boot loader's splash;
#    its picture once more, as MediaTek's driver in the Motorola Edge 50 Neo drops the first one
#    (lvgl-0003); the page flips after it nonblocking, as before

import shutil
import subprocess

import pytest

from conftest import REPO
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = [pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache"),
              pytest.mark.skipif(not shutil.which("gcc"), reason="no gcc")]

# DRM_MODE_CONNECTOR_* of drm_mode.h
DP, HDMI, VIRTUAL, DSI, WRITEBACK = 10, 11, 15, 16, 18
# The Motorola Edge 50 Ultra's msm_drm, as modetest lists it: two writeback connectors (Virtual-1,
# Virtual-2) without an encoder, the panel on CRTC 181, DisplayPort over USB-C
QUALCOMM = [f"33:{VIRTUAL}:c:2:0:0", f"64:{VIRTUAL}:c:2:0:0", f"67:{DSI}:c:2:66:181",
            f"87:{DP}:d:0:0:0"]


@pytest.fixture(scope="module", params=["buffybox", "pocketarch-progress"])
def programs(request, tmp_path_factory):
    work = tmp_path_factory.mktemp(f"lvgl-drm-{request.param}")
    try:
        r = run_prepare(request.param, work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    drm = subprocess.run(["pkg-config", "--cflags", "libdrm"], capture_output=True, text=True)
    if drm.returncode != 0:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip("libdrm missing on the host")
    built = {}
    for name in ("connector", "commit"):
        built[name] = work / f"drm_{name}"
        # Only the function under test runs: what the rest of the backend calls is left out with its
        # code
        r = subprocess.run(["gcc", "-std=gnu11", "-O0", "-w", "-I.", "-Iunl0kr", *drm.stdout.split(),
                            "-DLV_CONF_INCLUDE_SIMPLE", "-DLV_USE_LINUX_DRM=1",
                            "-DLV_BIG_ENDIAN_SYSTEM=0", "-DLV_USE_DRAW_SW_ASM=LV_DRAW_SW_ASM_NONE",
                            "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections",
                            str(REPO / f"tests/boot/c/drm_{name}.c"), "-o", str(built[name])],
                           cwd=work / "src/buffybox", capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-3000:]
    yield built
    shutil.rmtree(work, ignore_errors=True)


@pytest.fixture
def harness(programs):
    return programs["connector"]


def commits(programs, *args):
    r = subprocess.run([str(programs["commit"]), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.splitlines()


def choose(harness, *connectors, wanted=None):
    args = [str(harness)] + (["-c", str(wanted)] if wanted is not None else []) + list(connectors)
    r = subprocess.run(args, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[-1] == "freed", r.stdout
    return lines[0]


def test_the_panel_before_the_writeback_connectors_listed_first(harness):
    # Its own encoder and CRTC, its first mode (the harness gives connector N a width of 1000 + N)
    assert choose(harness, *QUALCOMM) == "connector 67 crtc 181 1067x2000"


def test_any_display_type_before_a_writeback_connector(harness):
    assert choose(harness, f"50:{WRITEBACK}:c:1:0:0", f"51:{VIRTUAL}:c:1:0:0",
                  f"52:{HDMI}:c:1:0:0") == "connector 52 crtc 181 1052x2000"


def test_a_display_that_is_not_connected_or_has_no_modes_is_passed_over(harness):
    assert choose(harness, f"33:{VIRTUAL}:c:2:0:0", f"67:{DSI}:c:0:66:181",
                  f"87:{DP}:d:1:0:0", f"88:{HDMI}:u:1:0:0") == "connector 33 crtc 181 1033x2000"


def test_only_virtual_connectors_as_with_virtio_gpu(harness):
    assert choose(harness, f"40:{VIRTUAL}:c:1:0:0") == "connector 40 crtc 181 1040x2000"
    assert choose(harness, f"50:{WRITEBACK}:c:1:0:0") == "connector 50 crtc 181 1050x2000"


def test_a_connector_asked_for_by_its_id_whatever_its_type(harness):
    assert choose(harness, *QUALCOMM, wanted=33) == "connector 33 crtc 181 1033x2000"
    assert choose(harness, *QUALCOMM, wanted=67) == "connector 67 crtc 181 1067x2000"
    assert choose(harness, *QUALCOMM, wanted=87) == "none"


def test_nothing_connected(harness):
    assert choose(harness, f"87:{DP}:d:0:0:0") == "none"
    assert choose(harness) == "none"


PLANE = ("plane.FB_ID={fb} plane.CRTC_ID=181 plane.SRC_X=0 plane.SRC_Y=0 plane.SRC_W=79953920 "
         "plane.SRC_H=177733632 plane.CRTC_X=0 plane.CRTC_Y=0 plane.CRTC_W=1220 plane.CRTC_H=2712")


def test_the_modeset_blocks_and_sets_the_plane_unrotated(programs):
    first, again, second = commits(programs, "-r")
    # DRM_MODE_ROTATE_0 is 1
    assert first == ("commit ALLOW_MODESET connector.CRTC_ID=181 crtc.MODE_ID=5 "
                     "crtc.ACTIVE=1 plane.rotation=1 " + PLANE.format(fb=7))
    # The same picture again, blocking, no modeset: its page flip event, the only one of the two,
    # ends the wait of the next flush
    assert again == "commit PAGE_FLIP_EVENT " + PLANE.format(fb=7)
    # Every page flip after it as before: nonblocking, no modeset, the rotation left as it is
    assert second == "commit NONBLOCK PAGE_FLIP_EVENT " + PLANE.format(fb=8)


def test_a_plane_without_a_rotation_property_gets_none(programs):
    first, again, second = commits(programs)
    assert first == ("commit ALLOW_MODESET connector.CRTC_ID=181 crtc.MODE_ID=5 "
                     "crtc.ACTIVE=1 " + PLANE.format(fb=7))
    assert again == "commit PAGE_FLIP_EVENT " + PLANE.format(fb=7)
    assert second == "commit NONBLOCK PAGE_FLIP_EVENT " + PLANE.format(fb=8)


@pytest.mark.parametrize("failing", [1, 2])
def test_a_refused_first_picture_leaves_nothing_to_wait_for(programs, failing):
    # Neither the request, whose event never comes, nor a repetition for the next picture
    lines = commits(programs, "-f", str(failing))
    assert lines[failing:] == ["refused, request freed",
                               "commit NONBLOCK PAGE_FLIP_EVENT " + PLANE.format(fb=8)]
