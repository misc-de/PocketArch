# pocketarch-phosh 0176: a tap on the lock screen's keypad that slides a little no longer swipes the
# unlock page away. libhandy's carousel took a press on a button for the start of a swipe after
# 16 px; a finger that goes down on the keypad now leaves the carousel alone and goes back only after
# one row of keys (96 px) towards the previous page, without the digit it went down on. A swipe
# that starts elsewhere on the page goes as before.
#
# c/phosh_keypad_swipe_harness.c runs the block "Plinius keypad swipe:" of the prepared lockscreen.c
# on libhandy's real carousel and GTK's real buttons (gtk3's broadwayd, no screen), with touches put
# together in the harness; "plain" leaves the block out, as Phosh was before.

import re
import subprocess
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

C = Path(__file__).parent / "c"
PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0176-lockscreen-*.patch"))


@pytest.fixture(scope="module")
def lockscreen(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-keypad-swipe")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return (work / "src" / "phosh" / "src" / "lockscreen.c").read_text()


@pytest.fixture(scope="module")
def harness(lockscreen, tmp_path_factory):
    d = tmp_path_factory.mktemp("keypad-swipe")
    first = lockscreen.index("/* Plinius keypad swipe:")
    (d / "block.c").write_text(lockscreen[first:lockscreen.index("/* Plinius keypad swipe end */")])
    return compile_c(d / "harness", [C / "phosh_keypad_swipe_harness.c"],
                     flags=[f'-DKEYPAD_SWIPE_SOURCE="{d / "block.c"}"', "-lm"],
                     pkgs=["gtk+-3.0", "libhandy-1"])


def touch(harness, display, *args):  # noqa: F811
    r = subprocess.run([str(harness), *args], env=display, capture_output=True,
                       text=True, timeout=60)
    if r.returncode == 77:
        pytest.skip("GTK does not start")
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.split("\n")
    return {
        "digits": [line.split()[1] for line in lines if line.startswith("digit ")],
        "interactive": [int(line.split()[1]) for line in lines if line.startswith("interactive ")],
        "page": next(int(line.split()[1]) for line in lines if line.startswith("page ")),
    }


def test_pkgbuild_applies_the_patch_after_the_centered_unlock_page():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0175") + 1] == "0176"
    assert PATCH.name in pkgbuild


def test_the_window_watches_before_the_carousel(lockscreen):
    # The same private hook of GTK 3 as libhandy's swipe tracker: the window comes first
    assert ('g_object_set_data (G_OBJECT (self), "captured-event-handler", on_keypad_touch);'
            in lockscreen)
    # The pattern pad keeps the carousel still through the same function
    body = lockscreen[lockscreen.index("on_pattern_drawing_changed (PhoshLockscreen"):]
    assert "update_carousel_interactive (self);" in body[:body.index("\n}\n")]


def test_without_it_a_tap_that_slides_swipes_the_pin_away(harness, display):  # noqa: F811
    # As before: 30 px down on key 5 and the clock is back, the digit is gone
    got = touch(harness, display, "plain", "key 5", "move 0 30", "up")
    assert got["page"] == 0 and got["digits"] == []


@pytest.mark.parametrize("moves", [[], ["move 0 30"], ["move 0 -30"], ["move 30 20"]])
def test_a_tap_that_slides_types_its_digit(harness, display, moves):  # noqa: F811
    got = touch(harness, display, "key 5", "probe", *moves, "probe", "up")
    assert got["page"] == 1 and got["digits"] == ["5"]
    # Still while the finger is down, swiping again once it is up
    assert got["interactive"] == [0, 0, 1, 1]


def test_a_long_swipe_on_the_keypad_goes_back_without_the_digit(harness, display):  # noqa: F811
    got = touch(harness, display, "key 5", "move 0 200", "hold 50", "move 0 20", "up")
    assert got["page"] == 0 and got["digits"] == []
    assert got["interactive"] == [1, 1]


def test_a_finger_that_leaves_the_key_types_nothing(harness, display):  # noqa: F811
    # 60 px: off the key, but less than a row of keys: the page stays, no digit
    got = touch(harness, display, "key 5", "move 0 60", "up")
    assert got["page"] == 1 and got["digits"] == []


def test_sideways_and_up_do_not_go_back(harness, display):  # noqa: F811
    assert touch(harness, display, "key 5", "move 200 0", "up")["page"] == 1
    # Further across than down
    assert touch(harness, display, "key 5", "move 150 120", "up")["page"] == 1
    # Up: there is no page after the unlock page
    assert touch(harness, display, "key 8", "move 0 -200", "up")["page"] == 1


def test_elsewhere_on_the_page_the_carousel_swipes_as_before(harness, display):  # noqa: F811
    got = touch(harness, display, "room", "probe", "move 0 40", "up")
    assert got["page"] == 0 and got["interactive"][0] == 1


def test_with_the_mouse_as_with_a_finger(harness, display):  # noqa: F811
    assert touch(harness, display, "mouse", "key 5", "move 0 30", "up") == {
        "digits": ["5"], "interactive": [1, 1], "page": 1}
    assert touch(harness, display, "mouse", "key 5", "move 0 200", "up")["page"] == 0


def test_the_right_button_is_no_touch(harness, display):  # noqa: F811
    got = touch(harness, display, "right", "probe")
    assert got["interactive"][0] == 1 and got["digits"] == []


@pytest.mark.parametrize("options, dx, page", [
    (["horizontal"], 200, 0),
    (["horizontal"], -200, 1),
    (["horizontal", "rtl"], -200, 0),
    (["horizontal", "rtl"], 200, 1),
])
def test_a_horizontal_carousel_goes_back_with_the_text_direction(harness, display,  # noqa: F811
                                                                 options, dx, page):
    assert touch(harness, display, *options, "key 5", f"move {dx} 0", "up")["page"] == page


def test_on_the_info_page_the_keypad_is_out_of_reach(harness, display):  # noqa: F811
    got = touch(harness, display, "info", "key 5", "probe", "up")
    assert got["interactive"][0] == 1


def test_a_drawn_pattern_keeps_the_carousel_still(harness, display):  # noqa: F811
    got = touch(harness, display, "drawing", "key 5", "up")
    assert got["interactive"] == [0, 0]


def test_a_cancelled_touch_lets_the_carousel_swipe_again(harness, display):  # noqa: F811
    got = touch(harness, display, "key 5", "cancel")
    assert got["interactive"] == [1, 1] and got["digits"] == []


def test_a_new_press_ends_one_whose_release_never_came(harness, display):  # noqa: F811
    # The lock screen turned insensitive while the finger was down: GTK keeps the release from it
    got = touch(harness, display, "key 5", "room", "probe", "move 0 40", "up")
    assert got["interactive"][0] == 1 and got["page"] == 0
