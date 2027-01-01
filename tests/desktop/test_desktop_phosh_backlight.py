# pocketarch-phosh 0180: the screen comes back from the idle dimming every time. Each level Phosh
# sets through logind comes back as a change event, whose handler reads the level from sysfs. Read
# before the next level had arrived it replaced that one, and the backlight stayed at the dim level.
#
# backlight.c from the prepared tree is compiled as it is, with c/phosh_backlight_harness.c as the
# backend: the test decides when a write arrives, is answered and is read back.
#
# 0196: a device tells the levels its panel is normally used at (Edge 50 Ultra: 647 to 14056 of
# 16248). The slider covers these evenly, the sunlight mode above is no place on it.

import os
import re
import subprocess
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

HARNESS = Path(__file__).parent / "c/phosh_backlight_harness.c"
DIM, BRIGHT = 646, 7315

SHELL_PRIV = """#pragma once
#include <glib-object.h>
typedef enum { PHOSH_SHELL_DEBUG_BACKLIGHT_NON_LINEAR = 1 } PhoshShellDebugFlags;
PhoshShellDebugFlags phosh_shell_get_debug_flags (void);
"""


@pytest.fixture(scope="module")
def backlight(tmp_path_factory):
    d = tmp_path_factory.mktemp("phosh-backlight")
    try:
        r = run_prepare("pocketarch-phosh", d / "src")
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    src = next((d / "src").rglob("phosh/src/backlight.c")).parent
    build = d / "build"
    build.mkdir()
    for name in ("backlight.c", "backlight.h", "backlight-priv.h"):
        (build / name).write_text((src / name).read_text())
    (build / "phosh-config.h").write_text("")
    (build / "shell-priv.h").write_text(SHELL_PRIV)
    program = compile_c(d / "backlight", [HARNESS, build / "backlight.c"],
                        flags=[f"-I{build}", "-lm"], pkgs=["gtk+-3.0"])

    def run(steps):
        r = subprocess.run([program, *steps.split()], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, r.stderr
        hardware, wanted = map(int, re.fullmatch(r"(\d+) (\d+)\n", r.stdout).groups())
        return hardware, wanted

    def levels(steps, **env):
        """[(level, relative, highest relative)] of each "show", and what was warned about"""
        r = subprocess.run([program, *steps.split()], capture_output=True, text=True, timeout=20,
                           env={**os.environ, **env})
        assert r.returncode == 0, r.stderr
        return [tuple(map(float, line.split())) for line in r.stdout.splitlines()[:-1]], r.stderr

    run.levels = levels
    return run


@pytest.mark.parametrize("steps", [
    # The last step of the transition waits for the answer to the one before, whose event comes
    f"set=700 write set={BRIGHT} event reply",
    # An event from before is handled while the level is on its way
    f"set={BRIGHT} event write reply",
    # Someone writes the dim level again after ours (plinius-backlight-wake)
    f"set={BRIGHT} write extern={DIM} event reply",
    # Nothing in between
    f"set={BRIGHT} write event reply",
    f"set={BRIGHT} write reply event",
])
def test_the_level_set_last_arrives(backlight, steps):
    assert backlight(steps) == (BRIGHT, BRIGHT)


def test_a_change_from_elsewhere_is_still_followed(backlight):
    assert backlight("extern=3000 event") == (3000, 3000)
    assert backlight(f"set={BRIGHT} write reply event extern=3000 event") == (3000, 3000)


def test_after_a_failed_write_changes_are_followed_again(backlight):
    assert backlight(f"set={BRIGHT} event fail extern=900 event") == (900, 900)


NORMAL = "normal=647-14056"


def test_the_slider_covers_the_normal_range(backlight):
    shown, warned = backlight.levels(f"{NORMAL} slider=0.5 show slider=0 show slider=1 show")
    assert [s[:2] for s in shown] == [(5184, 0.5), (647, 0.0), (14056, 1.0)]
    assert warned == ""


def test_the_light_grows_evenly_along_the_slider(backlight):
    """The panel's light goes by the level's power of 2.2: each tenth of the slider is to be seen,
    and none is more than a third of all the eye makes of it (its cube root)."""
    steps = " ".join(f"slider={i / 10} show" for i in range(1, 10))
    shown, _ = backlight.levels(f"{NORMAL} {steps} slider=1 show")
    seen = [(647 / 14056) ** (2.2 / 3)] + [(s[0] / 14056) ** (2.2 / 3) for s in shown]
    growth = [b - a for a, b in zip(seen, seen[1:])]
    assert min(growth) > 0.05 and max(growth) < 0.14


def test_above_the_slider_is_the_sunlight_mode(backlight):
    (top,), warned = backlight.levels(f"{NORMAL} slider=max show")
    assert top[0] == 16248 and top[1] == top[2] == 1.096
    assert warned == ""


def test_a_level_of_the_sunlight_mode_set_elsewhere_is_known(backlight):
    (shown,), warned = backlight.levels(f"{NORMAL} extern=16248 event show")
    assert shown == (16248, 1.096, 1.096)
    assert warned == ""


def test_without_a_normal_range_the_curve_stays_as_it_was(backlight):
    shown, _ = backlight.levels("slider=0.5 show slider=1 show", SCALE_UNKNOWN="1")
    assert shown == [(1622, 0.5, 1.0), (16248, 1.0, 1.0)]
    shown, _ = backlight.levels("slider=0.5 show slider=max show")
    assert shown == [(8205, 0.5, 1.0), (16248, 1.0, 1.0)]


@pytest.mark.parametrize("bad", ["100-14056", "647-20000", "900-900"])
def test_a_range_the_hardware_does_not_have_is_ignored(backlight, bad):
    shown, warned = backlight.levels(f"normal={bad} slider=1 show", SCALE_UNKNOWN="1")
    assert shown == [(16248, 1.0, 1.0)]
    assert "Ignoring the normal range" in warned
