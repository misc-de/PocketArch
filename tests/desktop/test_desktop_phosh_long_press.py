# pocketarch-phosh 0162: a long press in the app grid buzzes once, when the app lifts. GTK's scrolled
# window has a long press of its own, after which it only hands the touch on to the button: Phosh
# buzzed for that one too, 500 ms before anything happened, and the button began to count there.
#
# c/phosh_long_press_harness.c runs the code of the prepared tree on GTK's real scrolled window and
# gestures (gtk3's broadwayd, no screen), with touches put together in the harness.

import re
import subprocess
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

C = Path(__file__).parent / "c"


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-long-press")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh" / "src"


def block(path, name):
    code = path.read_text()
    first = code.index(f"/* Plinius {name}:")
    return code[first:code.index(f"/* Plinius {name} end */", first)]


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("long-press")
    (d / "hook.c").write_text(block(phosh / "feedback-manager.c", "hook"))
    (d / "press.c").write_text(block(phosh / "app-grid-base-button.c", "long press"))
    return compile_c(d / "harness", [C / "phosh_long_press_harness.c"],
                     flags=[f'-DHOOK_SOURCE="{d / "hook.c"}"',
                            f'-DLONG_PRESS_SOURCE="{d / "press.c"}"'], pkgs=["gtk+-3.0"])


def touch(harness, display, *args):  # noqa: F811
    r = subprocess.run([str(harness), *args], env=display, capture_output=True, text=True,
                       timeout=30)
    if r.returncode == 77:
        pytest.skip("GTK does not start")
    assert r.returncode == 0, r.stdout + r.stderr
    lines = [line.split() for line in r.stdout.splitlines() if line]
    times = {kind: [int(line[1]) for line in lines if line[0] == kind] for kind in ("buzz", "long")}
    scrolled = next(int(line[1]) for line in lines if line[0] == "scrolled")
    return times, ["click"] in lines, scrolled


@pytest.mark.parametrize("window, due", [
    # 500 ms until the window hands the touch on, and half of the button's 500 ms
    ("scrolls", 750),
    # The touch goes to the button at once: GTK's usual time
    ("fixed", 500),
])
def test_one_buzz_when_the_button_s_long_press_comes(harness, display, window, due):  # noqa: F811
    times, _, scrolled = touch(harness, display, window, "hold 1400", "up")
    assert len(times["buzz"]) == len(times["long"]) == 1
    assert due <= times["long"][0] < due + 200
    assert abs(times["buzz"][0] - times["long"][0]) < 50
    assert scrolled == 0


@pytest.mark.parametrize("window", ["scrolls", "fixed"])
@pytest.mark.parametrize("moves", [["hold 60"], ["hold 30", "move -4", "hold 30"]])
def test_a_tap_still_clicks(harness, display, window, moves):  # noqa: F811
    # The tap reaches the button the same way as a held touch, but ends before the shorter time
    times, clicked, _ = touch(harness, display, window, *moves, "up")
    assert times == {"buzz": [], "long": []}
    assert clicked


def test_moving_at_once_scrolls(harness, display):  # noqa: F811
    times, clicked, scrolled = touch(harness, display, "scrolls", "move -100", "hold 900", "up")
    assert times == {"buzz": [], "long": []}
    assert not clicked
    assert scrolled > 50


@pytest.mark.parametrize("button, gesture", [("app-grid-button.c", "priv->long_gesture"),
                                             ("app-grid-folder-button.c", "self->long_gesture")])
def test_apps_and_folders_use_it(phosh, button, gesture):
    code = (phosh / button).read_text()
    init = code.index(f"\nphosh_{button[:-2].replace('-', '_')}_init (")
    call = f"phosh_app_grid_base_button_plinius_shorten_long_press ({gesture});"
    assert init < code.index(call) < code.index("\n}\n", init)
    ui = (phosh / "ui" / button.replace(".c", ".ui")).read_text()
    assert re.search(r'class="GtkGestureLongPress" id="long_gesture"', ui)
