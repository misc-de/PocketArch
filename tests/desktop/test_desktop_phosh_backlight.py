# pocketarch-phosh 0180: the screen comes back from the idle dimming every time. Each level Phosh
# sets through logind comes back as a change event, whose handler reads the level from sysfs. Read
# before the next level had arrived it replaced that one, and the backlight stayed at the dim level.
#
# backlight.c from the prepared tree is compiled as it is, with c/phosh_backlight_harness.c as the
# backend: the test decides when a write arrives, is answered and is read back.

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
