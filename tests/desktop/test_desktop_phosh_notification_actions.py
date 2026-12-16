# pocketarch-phosh 0161: the action buttons of a notification stand in up to three rows, so that their
# labels can be read; Android's notifications come with up to seven of them. Labels that fit share
# one row as before.
#
# c/phosh_notification_actions_harness.c runs notification-content.c and notification-actions.c of
# the prepared tree with their .ui file and Phosh's stylesheet (gtk3's broadwayd, no screen).

import re
import shutil
import subprocess
from collections import namedtuple
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
C = Path(__file__).parent / "c"
# The banner's width on the phone (450 at most) less its margins
WIDTH = 438
SEVEN = ["Reply", "Mark as read", "Archive message", "Mute for one hour", "Delete", "Call back",
         "Show contact"]

Button = namedtuple("Button", "y x width height full classes")

RESOURCES = """<?xml version="1.0" encoding="UTF-8"?>
<gresources>
  <gresource prefix="/mobi/phosh">
    <file>ui/notification-content.ui</file>
    <file>stylesheet/common.css</file>
    <file>stylesheet/adwaita-dark.css</file>
  </gresource>
</gresources>
"""

# gmobile is not on every host; notification-content.c takes one function from it
GMOBILE = """#pragma once
#include <glib.h>
static inline gboolean
gm_str_is_null_or_empty (const char *str)
{
  return str == NULL || *str == 0;
}
"""


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-notification-actions")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    if shutil.which("glib-compile-resources") is None:
        pytest.skip("no glib-compile-resources on the host")
    d = tmp_path_factory.mktemp("notification-actions")
    (d / "gmobile.h").write_text(GMOBILE)
    (d / "phosh-config.h").write_text("#pragma once\n")
    (d / "test.gresource.xml").write_text(RESOURCES)
    subprocess.run(["glib-compile-resources", "--generate-source", "--target", "resources.c",
                    "--sourcedir", str(phosh / "src"), "test.gresource.xml"], cwd=d, check=True)
    src = phosh / "src/notifications"
    return compile_c(d / "harness", [C / "phosh_notification_actions_harness.c",
                                     src / "notification-content.c",
                                     src / "notification-actions.c", d / "resources.c"],
                     flags=[f"-I{d}", f"-I{src}", f"-I{phosh / 'src'}"],
                     pkgs=["gtk+-3.0", "gio-unix-2.0"])


@pytest.fixture
def show(harness, display):
    def show(*labels, width=WIDTH, direction="ltr"):
        """The notification's height and its buttons, row by row"""
        r = subprocess.run([str(harness), str(width), direction, "-", *labels],
                           capture_output=True, text=True, timeout=30, env=dict(display, GTK_THEME="Adwaita"))
        if r.returncode == 77:
            pytest.skip("the harness found no display")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "Gtk-CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
        lines = r.stdout.splitlines()
        height = int(lines.pop(0).split()[1])
        buttons = []
        while lines and lines[0].startswith("button "):
            _, y, x, w, h, full, *classes = lines.pop(0).split()
            buttons.append(Button(int(y), int(x), int(w), int(h), full == "full", set(classes)))
        assert len(buttons) == len(labels)
        # Laid out again nothing moves; the last button still triggers its own action
        assert lines == ["again"] + ([f"activate action-{len(labels)}"] if labels else [])
        rows = {}
        for b in buttons:
            rows.setdefault(b.y, []).append(b)
        return height, [rows[y] for y in sorted(rows)]

    return show


def check_rows(rows, width=WIDTH, rtl=False):
    """Every row is filled edge to edge, the rows follow each other, the corners are marked"""
    y = 0
    for number, row in enumerate(rows):
        bottom = number == len(rows) - 1
        assert len({b.height for b in row}) == 1
        assert row[0].y == y
        y += row[0].height
        across = sorted(row, key=lambda b: b.x)
        assert across == (row[::-1] if rtl else row)
        x = 0
        for b in across:
            assert b.x == x
            x += b.width
            marks = {"row-end": b is across[-1], "bottom-left": bottom and b is across[0],
                     "bottom-right": bottom and b is across[-1]}
            assert b.classes == {name for name, here in marks.items() if here}
        assert x == width


def sizes(rows):
    return [len(row) for row in rows]


def all_full(rows):
    return all(b.full for row in rows for b in row)


def test_short_labels_share_one_row(show):
    for labels in (["OK"], ["Reply", "Delete"], ["Reply", "Read", "Delete"]):
        _, rows = show(*labels)
        assert sizes(rows) == [len(labels)] and all_full(rows)
        check_rows(rows)


def test_seven_actions_stand_in_three_rows_and_can_be_read(show):
    _, rows = show(*SEVEN)
    assert sizes(rows) == [2, 2, 3] and all_full(rows)
    check_rows(rows)


def test_two_rows_when_those_are_enough(show):
    _, rows = show("Reply", "Mark as read", "Archive message", "Delete", "Call back")
    assert sizes(rows) == [2, 3] and all_full(rows)
    check_rows(rows)


def test_long_labels_go_below_each_other(show):
    _, rows = show("Answer with a long voice message now", "Remind me about it again tomorrow",
                   "Never show this kind of message again")
    assert sizes(rows) == [1, 1, 1] and all_full(rows)
    check_rows(rows)


def test_never_more_than_three_rows(show):
    _, rows = show(*[f"A rather long label, number {i}" for i in range(9)])
    # What doesn't fit even then shortens its labels, all buttons stay within the notification
    assert sizes(rows) == [3, 3, 3] and not all_full(rows)
    check_rows(rows)


def test_a_short_label_leaves_its_room_to_a_long_one(show):
    _, rows = show("Yes", "Remind me about this again tomorrow morning")
    assert sizes(rows) == [2] and all_full(rows)
    assert rows[0][0].width < rows[0][1].width / 2


def test_a_wide_screen_needs_fewer_rows(show):
    _, rows = show(*SEVEN, width=900)
    assert sizes(rows) == [7] and all_full(rows)
    check_rows(rows, 900)


def test_the_notification_grows_by_its_rows(show):
    one, (first,) = show("Reply", "Delete")
    two, rows = show("Answer with a voice message", "Remind me again tomorrow",
                     "Never show this again")
    assert sizes(rows) == [1, 2] and two == one + first[0].height
    three, rows = show(*SEVEN)
    assert three == one + 2 * first[0].height
    # Without actions there is no empty row
    none, rows = show()
    assert rows == [] and none == one - first[0].height


def test_right_to_left_starts_on_the_right(show):
    _, rows = show(*SEVEN, direction="rtl")
    assert sizes(rows) == [2, 2, 3] and all_full(rows)
    check_rows(rows, rtl=True)


def test_the_new_file_is_built(phosh):
    meson = (phosh / "src/notifications/meson.build").read_text()
    assert "'notification-actions.c'" in meson and "'notification-actions.h'" in meson
    css = (phosh / "src/stylesheet/common.css").read_text()
    for name in ("row-end", "bottom-left", "bottom-right"):
        assert re.search(rf"\.actions-area button\.plinius-{name} {{", css), name
