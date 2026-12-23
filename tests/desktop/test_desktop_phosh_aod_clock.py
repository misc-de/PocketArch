# pocketarch-phosh 0177: the always-on display shows its clock and date where the lock screen has
# them, in the lock screen's sizes, so that nothing jumps when the screen wakes. Against burn-in
# the content moves each minute by up to 24 pixels sideways and 20 up or down around that place.
#
# c/phosh_aod_clock_harness.c lays out the lock screen's info page from lockscreen.ui of the
# prepared tree and the always-on display's column from its aod.c, both with Phosh's style sheet
# of the prepared tree, in offscreen windows (gtk3's broadwayd, no screen), and runs
# move_content () as built at given times.

import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0177-aod-*.patch"))
C = Path(__file__).parent / "c"

# The phone's screen in logical pixels (1080×2400 at scale 2.265625), and a small one
PHONE = (477, 1059)
SMALL = (360, 720)
# The battery row and a row of notification icons below the date (aod.c: 22 + a line, 4 + 48 + 66)
ROWS = 160


def test_pkgbuild_applies_the_patch_after_0176():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    # On top of all of the always-on display's patches, the last one 0116
    assert applied.index("0177") == applied.index("0176") + 1
    assert applied.index("0177") > applied.index("0116")
    assert PATCH.name in pkgbuild


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-aod-clock")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def info_page(phosh):
    """box_info of lockscreen.ui as a builder file of its own: without signals (no template to
    connect them to) and bindings, Phosh's media player as a plain box (its revealer stays closed
    as without a player)"""
    root = ET.parse(phosh / "src/ui/lockscreen.ui").getroot()
    page = root.find(".//object[@id='box_info']")
    for parent in page.iter():
        for child in list(parent):
            if child.tag == "signal" or (child.tag == "property" and "bind-source" in child.attrib):
                parent.remove(child)
    phosh_classes = {o.get("class") for o in page.iter("object") if o.get("class").startswith("Phosh")}
    assert phosh_classes == {"PhoshDefaultMediaPlayer"}
    for obj in page.iter("object"):
        if obj.get("class") == "PhoshDefaultMediaPlayer":
            obj.set("class", "GtkBox")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<interface>\n'
            '  <requires lib="gtk+" version="3.24"/>\n  <requires lib="libhandy" version="1.8"/>\n'
            f'{ET.tostring(page, encoding="unicode")}\n</interface>\n')


def aod_part(code, start, end):
    first = code.index(start)
    return code[first:code.index(end, first) + len(end)]


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("aod-clock")
    (d / "lockscreen.ui").write_text(info_page(phosh))
    # The dark style sheet imports common.css from Phosh's resources: here from beside it
    sheets = phosh / "src/stylesheet"
    dark = (sheets / "adwaita-dark.css").read_text()
    resource = 'url("resource:///mobi/phosh/stylesheet/common.css")'
    assert resource in dark
    (d / "adwaita-dark.css").write_text(dark.replace(resource, 'url("common.css")'))
    shutil.copy(sheets / "common.css", d / "common.css")

    code = (phosh / "src/aod.c").read_text()
    (d / "aod_css.c").write_text(aod_part(code, "static const char aod_css[] =", ";\n"))
    (d / "aod_place.c").write_text(aod_part(code, "/* Plinius AoD place:",
                                            "/* Plinius AoD place end */"))
    shifts = re.findall(r"^#define AOD_SHIFT_[XY] .*$", code, re.M)
    assert len(shifts) == 2
    move = aod_part(code, "static void\nmove_content (PhoshAod *self)\n", "\n}\n")
    (d / "aod_move.c").write_text("\n".join(shifts) + "\n\n" + move)
    return compile_c(d / "harness", [C / "phosh_aod_clock_harness.c"],
                     flags=[f'-DLOCK_UI="{d / "lockscreen.ui"}"',
                            f'-DLOCK_CSS="{d / "adwaita-dark.css"}"',
                            f'-DAOD_CSS_SOURCE="{d / "aod_css.c"}"',
                            f'-DAOD_PLACE_SOURCE="{d / "aod_place.c"}"',
                            f'-DAOD_MOVE_SOURCE="{d / "aod_move.c"}"'],
                     pkgs=["gtk+-3.0", "libhandy-1"])


@pytest.fixture
def run(harness, display):
    def run(*commands):
        r = subprocess.run([str(harness)], input="\n".join([*commands, "quit"]) + "\n",
                           capture_output=True, text=True, timeout=60, env=display)
        if r.returncode == 77:
            pytest.skip("the harness found no display")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
        lines = r.stdout.splitlines()
        assert lines[0] == "ready" and lines[-1] == "exit", lines
        steps, current = [], []
        for line in lines[1:-1]:
            if line == "done":
                steps.append(current)
                current = []
            else:
                current.append(line)
        assert len(steps) == len(commands), lines
        return steps

    return run


def parse(step):
    """{"clock": (x, y, w, h), …, "color": ("b4b4b4", "8c8c8c")} of a step"""
    out = {}
    for line in step:
        name, *values = line.split()
        out[name] = tuple(values) if name == "color" else tuple(int(v) for v in values)
    return out


def lock(run, size):
    out = parse(run(f"lock {size[0]} {size[1]}")[0])
    # The page has the whole screen, as in the lock screen's carousel
    assert out["screen"] == (0, 0, *size)
    return out


def aod(run, size, dx=0, dy=0, rows=ROWS):
    out = parse(run(f"aod {size[0]} {size[1]} {dx} {dy} {rows}")[0])
    assert out["screen"] == (0, 0, *size)
    return out


def center_x(rect):
    return rect[0] + rect[2] / 2


# --- The place of the lock screen --------------------------------------------------------------

@pytest.mark.parametrize("size", [PHONE, SMALL])
def test_the_clock_stands_where_the_lock_screen_has_it(run, size):
    screen, shown = lock(run, size), aod(run, size)
    # Its height: the lock screen's font size, padding and margins
    assert shown["clock"][3] == screen["clock"][3]
    # GTK rounds the halves of the room left a pixel apart
    assert abs(shown["clock"][1] - screen["clock"][1]) <= 1
    assert abs(center_x(shown["clock"]) - center_x(screen["clock"])) <= 1


@pytest.mark.parametrize("size", [PHONE, SMALL])
def test_the_date_stands_where_the_lock_screen_has_it(run, size):
    screen, shown = lock(run, size), aod(run, size)
    assert shown["date"][3] == screen["date"][3]
    assert abs(shown["date"][1] - screen["date"][1]) <= 1
    assert abs(center_x(shown["date"]) - center_x(screen["date"])) <= 1


def test_on_the_phone_the_clock_is_near_the_middle(run):
    # Before, the content started at 22 % of the height: the lock screen's clock is far lower
    clock = lock(run, PHONE)["clock"]
    middle = clock[1] + clock[3] / 2
    assert 0.35 * PHONE[1] < middle < 0.55 * PHONE[1]


def test_the_rows_below_don_t_move_the_clock(run):
    without, with_rows = aod(run, PHONE, rows=0), aod(run, PHONE, rows=ROWS)
    assert with_rows["clock"] == without["clock"]
    assert with_rows["date"] == without["date"]


def test_the_rows_hang_below_the_date(run):
    shown = aod(run, PHONE)
    date, rows = shown["date"], shown["rows"]
    assert rows[1] == date[1] + date[3]
    assert rows[3] == ROWS


# --- Against burn-in ----------------------------------------------------------------------------

@pytest.mark.parametrize("dx,dy", [(24, 20), (-24, -20), (7, -13), (-1, 1)])
def test_the_shift_moves_everything_by_as_much(run, dx, dy):
    still, moved = aod(run, PHONE), aod(run, PHONE, dx, dy)
    for name in ("clock", "date", "rows"):
        assert abs(moved[name][1] - still[name][1] - dy) <= 1, name
        assert abs(center_x(moved[name]) - center_x(still[name]) - dx) <= 1, name
        assert moved[name][2:] == still[name][2:], name


@pytest.mark.parametrize("size", [PHONE, SMALL])
def test_at_the_lowest_place_the_rows_stay_on_the_screen(run, size):
    shown = aod(run, size, 24, 20)
    rows = shown["rows"]
    assert rows[1] + rows[3] <= size[1]
    assert rows[0] >= 0 and rows[0] + rows[2] <= size[0]


def test_a_minute_keeps_its_place_and_the_places_stay_in_the_box(run):
    minutes = range(0, 400)
    steps = run(*[f"move {m} 1" for m in minutes], *[f"move {m} 59" for m in minutes])
    places = [tuple(int(v) for v in s[0].split()[1:]) for s in steps]
    early, late = places[:len(minutes)], places[len(minutes):]
    # The always-on display made anew within the minute stands where the first one stood
    assert early == late
    xs, ys = {p[0] for p in early}, {p[1] for p in early}
    assert min(xs) >= -24 and max(xs) <= 24
    assert min(ys) >= -20 and max(ys) <= 20
    # Up and down around the lock screen's place, not only below it
    assert min(ys) <= -15 and max(ys) >= 15
    assert min(xs) <= -18 and max(xs) >= 18
    # A new place most minutes
    assert len(set(early)) > len(minutes) // 2


# --- Its own look ----------------------------------------------------------------------------

def test_the_clock_and_the_date_keep_the_grey_of_the_always_on_display(run):
    assert aod(run, PHONE)["color"] == ("b4b4b4", "8c8c8c")


def test_the_lock_screen_s_shadow_and_transition_are_switched_off(phosh):
    code = (phosh / "src/aod.c").read_text()
    css = aod_part(code, "static const char aod_css[] =", ";\n")
    for cls in ("phosh-aod-clock", "phosh-aod-date"):
        rule = re.search(rf"\.{cls} \{{([^}}]*)\}}", css).group(1)
        assert "text-shadow: none" in rule and "transition: none" in rule
        # Size and margins come from the lock screen's rules alone
        assert "font-size" not in rule
    sheet = (phosh / "src/stylesheet/common.css").read_text()
    for name in ("phosh-lockscreen-clock", "phosh-lockscreen-date"):
        assert f"#{name} {{" in sheet
        assert f'gtk_widget_set_name (*{name.rsplit("-", 1)[1]}, "{name}");' in code
