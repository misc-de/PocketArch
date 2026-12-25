# The taps of unl0kr's keys on the vibration motor (0010 and 0020 of pkgbuilds/buffybox), in the
# tree prepare() makes, compiled for the host against a stand-in for the kernel's force-feedback
# device (c/force_feedback.c) that behaves as each driver was measured:
#  - Qualcomm's qcom-hv-haptics of the Motorola Edge 50 Ultra counts the length of an FF_CONSTANT
#    effect from its upload and ignores a stop: each key press uploads the tap again and it ends
#    after 20 ms (uploaded once, it ran from the first key press until the prompt closed)
#  - the Volla's aw-haptic-hv refuses FF_RUMBLE and plays FF_CONSTANT for its length from the play
#  - a driver that plays FF_RUMBLE keeps upstream's way: one upload, 50 ms from each play
#  - an upload refused costs that press its tap, never a motor that keeps running; a device that is
#    gone is closed

import shutil
import subprocess

import pytest

from conftest import REPO
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = [pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache"),
              pytest.mark.skipif(not shutil.which("gcc"), reason="no gcc")]

# unl0kr tries FF_RUMBLE first; both phones refuse it and get the constant tap
CONSTANT = ["refused FF_RUMBLE at 0", "upload FF_CONSTANT at 0"]


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    work = tmp_path_factory.mktemp("unl0kr-haptics")
    try:
        r = run_prepare("buffybox", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    udev = subprocess.run(["pkg-config", "--cflags", "libudev"], capture_output=True, text=True)
    if udev.returncode != 0:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip("libudev missing on the host")
    exe = work / "force_feedback"
    r = subprocess.run(["gcc", "-std=gnu11", "-O0", "-w", "-I.", "-Iunl0kr", *udev.stdout.split(),
                        "-DLV_CONF_INCLUDE_SIMPLE", str(REPO / "tests/boot/c/force_feedback.c"),
                        "-o", str(exe)],
                       cwd=work / "src/buffybox", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-3000:]
    yield exe
    shutil.rmtree(work, ignore_errors=True)


def presses(harness, driver, *args):
    r = subprocess.run([str(harness), driver, *map(str, args)], capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.splitlines(), r.stderr.splitlines()


def test_each_key_press_a_tap_of_20_ms_on_the_qualcomm_driver(harness):
    out, _ = presses(harness, "qcom", 1000, 2000)
    assert out == CONSTANT + ["upload FF_CONSTANT at 1000", "run 1000-1020",
                              "upload FF_CONSTANT at 2000", "run 2000-2020", "close at 10000"]


def test_a_quick_second_press_ends_with_the_first_tap(harness):
    # The driver leaves the stop it queued for the first press as it is; nothing runs longer
    out, _ = presses(harness, "qcom", 1000, 1010, 3000)
    assert out == CONSTANT + ["upload FF_CONSTANT at 1000", "upload FF_CONSTANT at 1010",
                              "run 1000-1020", "upload FF_CONSTANT at 3000", "run 3000-3020",
                              "close at 10000"]


def test_the_awinic_driver_taps_as_before(harness):
    out, _ = presses(harness, "awinic", 1000, 2000)
    assert out == CONSTANT + ["upload FF_CONSTANT at 1000", "run 1000-1020",
                              "upload FF_CONSTANT at 2000", "run 2000-2020", "close at 10000"]


def test_a_rumble_driver_keeps_the_single_upload(harness):
    out, _ = presses(harness, "rumble", 1000, 2000)
    assert out == ["upload FF_RUMBLE at 0", "run 1000-1050", "run 2000-2050", "close at 10000"]


def test_a_refused_upload_costs_the_tap_not_a_motor_that_keeps_running(harness):
    out, err = presses(harness, "qcom", "-r", 1000, 2000)
    assert out == CONSTANT + ["close at 10000"]
    assert [line for line in err if "again" in line] == ["log 1: Can't upload the effect again"] * 2


def test_a_device_that_is_gone_is_closed_at_the_next_press(harness):
    out, _ = presses(harness, "qcom", "-g", 1000, 2000)
    assert out == CONSTANT + ["close at 1000"]
