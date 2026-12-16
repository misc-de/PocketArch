# pocketarch-phosh 0153: the search from the notch in the colors of GNOME Settings, light or dark as
# org.gnome.desktop.interface color-scheme says ("default" is light, as for the apps): the card
# in the background of its window, the results as rows of boxed lists, the stem in the card's
# color.
#
# c/phosh_notch_search_colors_harness.c builds the search's widgets with create_row (),
# on_stem_draw () and on_color_scheme_changed () of the prepared notch-search.c and loads the
# prepared common.css, on GTK 3 in an offscreen window (gtk3's broadwayd, no screen). It asks GTK
# for the colors, corners and lines it computes.
#
# pocketarch-phosh 0156 (at the end): the stem is a round cap over the camera hole with straight sides
# down to the card, not a strip from the screen's top edge.

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0153-notch-search-*.patch"))
C = Path(__file__).parent / "c"

DARK_BG = (0x22, 0x22, 0x26)
LIGHT_BG = (0xfa, 0xfa, 0xfb)


def test_pkgbuild_applies_the_patch_after_the_folders_below_the_cards():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0152") + 1] == "0153"
    assert PATCH.name in pkgbuild


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-notch-search-colors")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def function(code, name):
    """A static function of code, from the comment or type line above its name to its end"""
    m = re.search(rf"^(static [^\n]*)\n{name} \(", code, re.M)
    return code[m.start():code.index("\n}\n", m.start()) + 3]


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("notch-search-colors")
    code = (phosh / "src/notch-search.c").read_text()
    defines = "\n".join(re.findall(r"^#define (?:ICON_SIZE|HEADER_ICON_SIZE|STEM_\w+|INTERFACE_SCHEMA)"
                                   r"\b.*$", code, re.M))
    (d / "notch_search.c").write_text(
        f"{defines}\n" + "".join(function(code, name) for name in
                                 ("create_row", "on_stem_draw", "on_color_scheme_changed")))
    return compile_c(d / "harness", [C / "phosh_notch_search_colors_harness.c"],
                     flags=[f'-DNOTCH_SEARCH_SOURCE="{d / "notch_search.c"}"',
                            f'-DNOTCH_SEARCH_CSS="{phosh / "src/stylesheet/common.css"}"'],
                     pkgs=["gtk+-3.0", "gsettings-desktop-schemas"])


@pytest.fixture(scope="module")
def display():
    """gtk3's broadwayd on a unix socket of its own; yields the environment for GTK"""
    tool = shutil.which("broadwayd")
    if tool is None:
        pytest.skip("no broadwayd (gtk3) on the host")
    # Unix socket paths are short: a directory of our own in /tmp
    run = Path(tempfile.mkdtemp(prefix="notch-colors-", dir="/tmp"))
    daemon = subprocess.Popen([tool, "-u", str(run / "http"), ":9"],
                              env=dict(os.environ, XDG_RUNTIME_DIR=str(run)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (run / "http").exists():
            if daemon.poll() is not None or time.monotonic() > deadline:
                pytest.skip("broadwayd did not start")
            time.sleep(0.01)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(run),
               "XDG_RUNTIME_DIR": str(run), "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":9",
               "NO_AT_BRIDGE": "1", "GSETTINGS_BACKEND": "memory", "LC_ALL": "C.UTF-8"}
        for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP", "XDG_DATA_DIRS"):
            if name in os.environ:
                env[name] = os.environ[name]
        yield env
    finally:
        daemon.terminate()
        try:
            daemon.wait(5)
        except subprocess.TimeoutExpired:
            daemon.kill()
        shutil.rmtree(run, ignore_errors=True)


@pytest.fixture
def run(harness, display):
    def run(*commands):
        r = subprocess.run([str(harness)], input="\n".join([*commands, "quit"]) + "\n",
                           capture_output=True, text=True, timeout=30, env=display)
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


def color(text):
    r, g, b, a = text.split(",")
    return int(r), int(g), int(b), float(a)


def parse(lines):
    """The answer of "probe": {"light": bool, "card": {...}, "rows": {(list, i): {...}}, ...}"""
    out = {"rows": {}}
    for line in lines:
        words = line.split()
        if words[0] == "light":
            out["light"] = words[1] == "1"
        elif words[0] == "row":
            out["rows"][(words[1], int(words[2]))] = {
                "bg": color(words[4]), "fg": color(words[6]),
                "round": (words[8] == "1", words[9] == "1"),
                "border": (int(words[11]), color(words[12]), int(words[13]))}
        else:
            values = dict(zip(words[1::2], words[2::2]))
            out[words[0]] = {k: color(v) for k, v in values.items()}
    return out


def over(fg, bg):
    """fg (with alpha) painted over the opaque bg"""
    a = fg[3]
    return tuple(round(f * a + b * (1 - a)) for f, b in zip(fg[:3], bg[:3]))


def contrast(a, b):
    def lum(c):
        cs = [v / 255 for v in c]
        cs = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in cs]
        return 0.2126 * cs[0] + 0.7152 * cs[1] + 0.0722 * cs[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# --- Light or dark ------------------------------------------------------------------------------

@pytest.mark.parametrize("scheme,light", [("prefer-dark", False), ("default", True),
                                          ("prefer-light", True)])
def test_the_scheme_picks_the_colors_of_gnome_settings(run, scheme, light):
    (_, lines), = [run(f"scheme {scheme}", "probe")]
    p = parse(lines)
    assert p["light"] is light
    window = LIGHT_BG if light else DARK_BG
    assert p["card"]["bg"] == (*window, 1.0)
    # The stem is drawn in its color: notch, stem and card stay one shape
    assert p["stem"]["fg"] == (*window, 1.0)
    if light:
        assert p["card"]["fg"] == (0, 0, 6, 0.8)
    else:
        assert p["card"]["fg"] == (255, 255, 255, 1.0)


def test_switching_while_open_follows_at_once(run):
    steps = run("scheme prefer-dark", "probe", "scheme default", "probe", "scheme prefer-dark",
                "probe")
    dark, light, dark_again = (parse(s) for s in steps[1::2])
    assert not dark["light"] and light["light"] and not dark_again["light"]
    assert dark["card"] == dark_again["card"]
    assert light["card"]["bg"] == (*LIGHT_BG, 1.0)


# --- The results as boxed lists ------------------------------------------------------------------

@pytest.mark.parametrize("scheme", ["prefer-dark", "default"])
def test_results_are_rows_of_a_boxed_list(run, scheme):
    (_, _, lines), = [run(f"scheme {scheme}", "rows 3 2", "probe")]
    p = parse(lines)
    rows = p["rows"]
    apps = [rows[("apps", i)] for i in range(3)]
    # One card: rounded at its ends only, a line between neighbouring rows
    assert [r["round"] for r in apps] == [(True, False), (False, False), (False, True)]
    assert apps[1]["border"][0] == 1 and apps[2]["border"][0] == 1
    # All rows of a list in the color of a card in GNOME Settings
    card = (255, 255, 255, 1.0) if scheme == "default" else (255, 255, 255, 0.08)
    assert {r["bg"] for r in apps} == {card}
    # The provider's header stands above its list, without a card of its own
    header = rows[("provider", 0)]
    assert header["bg"][3] == 0 and header["border"][0] == 0 and header["border"][2] == 0
    results = [rows[("provider", i)] for i in (1, 2)]
    assert [r["round"] for r in results] == [(True, False), (False, True)]
    assert results[0]["bg"] == card
    assert results[1]["border"][0] == 1


def test_a_single_result_is_rounded_all_round(run):
    (_, _, lines), = [run("scheme prefer-dark", "rows 1 1", "probe")]
    rows = parse(lines)["rows"]
    assert rows[("apps", 0)]["round"] == (True, True)
    assert rows[("provider", 1)]["round"] == (True, True)
    # No line above the only row of the dark list
    assert rows[("apps", 0)]["border"][0] == 0


def test_light_lists_have_an_outline_on_the_window_background(run):
    # White rows on #fafafb need the outline GNOME Settings draws as a shadow
    (_, _, lines), = [run("scheme default", "rows 2 1", "probe")]
    rows = parse(lines)["rows"]
    first, last = rows[("apps", 0)], rows[("apps", 1)]
    assert first["border"][0] == 1 and last["border"][2] == 1
    assert first["border"][1][:3] == (0, 0, 6) and 0 < first["border"][1][3] < 0.2


@pytest.mark.parametrize("scheme", ["prefer-dark", "default"])
def test_text_is_readable_on_both(run, scheme):
    (_, lines), = [run(f"scheme {scheme}", "probe")]
    p = parse(lines)
    window = over(p["card"]["bg"], (0, 0, 0))
    row = p["rows"][("apps", 0)]
    row_bg = over(row["bg"], window)
    assert contrast(over(row["fg"], row_bg), row_bg) >= 7
    result_bg = over(p["rows"][("provider", 1)]["bg"], window)
    assert contrast(over(p["description"]["fg"], result_bg), result_bg) >= 4.5
    entry_bg = over(p["entry"]["bg"], window)
    assert contrast(over(p["entry"]["fg"], entry_bg), entry_bg) >= 7


def test_draws_both(run, tmp_path):
    files = [tmp_path / "dark.png", tmp_path / "light.png"]
    steps = run("scheme prefer-dark", f"png {files[0]}", "scheme default", f"png {files[1]}")
    assert steps[1] == ["png 0"] and steps[3] == ["png 0"]
    assert all(f.stat().st_size > 1000 for f in files)
    if os.environ.get("PLINIUS_NOTCH_PNG"):
        for f in files:
            shutil.copy(f, os.environ["PLINIUS_NOTCH_PNG"])


# --- The code as it is built --------------------------------------------------------------------

def test_the_search_watches_the_scheme_and_lets_go_of_it(phosh):
    code = (phosh / "src/notch-search.c").read_text()
    constructed = function(code, "phosh_notch_search_constructed")
    assert 'g_settings_new (INTERFACE_SCHEMA)' in constructed
    assert re.search(r'"changed::color-scheme",\s*G_CALLBACK \(on_color_scheme_changed\), self, '
                     r'G_CONNECT_SWAPPED\);\s*on_color_scheme_changed \(self\);', constructed)
    # Before the card: the first frame already has the right colors
    assert constructed.index("on_color_scheme_changed (self)") < constructed.index("self->card =")
    assert "g_clear_object (&self->interface_settings);" in function(code, "phosh_notch_search_dispose")
    assert '#define INTERFACE_SCHEMA         "org.gnome.desktop.interface"' in code


def test_no_black_left_in_the_search(phosh):
    css = (phosh / "src/stylesheet/common.css").read_text()
    part = css[css.index(" * Plinius: the search that unfolds from the notch"):
               css.index(" * System modal dialogs")]
    assert "background-color: black" not in part and "color: black" not in part


# --- pocketarch-phosh 0156: the stem rounds over the camera hole -------------------------------------

STEM_PATCH = next(PHOSH.glob("0156-notch-search-*.patch"))


def test_pkgbuild_applies_the_stem_after_log_out():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0155") + 1] == "0156"
    assert STEM_PATCH.name in pkgbuild


def test_the_stem_is_a_cap_over_the_hole_not_a_strip_to_the_top_edge(run, tmp_path):
    Image = pytest.importorskip("PIL.Image")
    f = tmp_path / "stem.png"
    steps = run("scheme prefer-dark", f"stem {f}")
    w, h, nx, nw, rc = map(int, steps[1][0].split()[1:])
    assert rc == 0 and h == 48 and nw == 40
    img = Image.open(f).convert("RGBA")
    alpha = lambda x, y: img.getpixel((x, y))[3]
    cx = nx + nw // 2
    # The hole (round, 20 px) plus the ring of 4 px: the cap's top touches the top edge right over
    # the hole only
    assert alpha(cx, 1) == 255
    for dx in (14, 20, 24):
        assert alpha(cx - dx, 1) == 0 and alpha(cx + dx - 1, 1) == 0, dx
    # No strip beside the hole at the top: the old one was as wide as the notch from y = 0
    assert alpha(nx + 1, 3) == 0 and alpha(nx + nw - 2, 3) == 0
    # Round on both sides, the same on the left as on the right
    for y in range(h):
        row = [alpha(x, y) for x in range(w)]
        left = next((x for x, a in enumerate(row) if a > 127), None)
        right = next((w - 1 - x for x, a in enumerate(reversed(row)) if a > 127), None)
        if left is not None:
            assert abs((cx - left) - (right + 1 - cx)) <= 1, (y, left, right)
    # Straight sides 4 px beyond the hole down to the card, then the curves into it
    assert alpha(cx - 24 + 1, 30) == 255 and alpha(cx - 24 - 2, 30) == 0
    assert alpha(cx + 24 - 2, 30) == 255 and alpha(cx + 24 + 1, 30) == 0
    assert alpha(cx - 24 - 6, h - 1) == 255 and alpha(cx + 24 + 5, h - 1) == 255
    assert alpha(cx - 24 - 6, 30) == 0 and alpha(cx + 24 + 5, 30) == 0
    # The bottom row is filled across: it meets the card without a gap
    assert all(alpha(x, h - 1) == 255 for x in range(cx - 24 - 6, cx + 24 + 6))
    if os.environ.get("PLINIUS_NOTCH_PNG"):
        shutil.copy(f, os.environ["PLINIUS_NOTCH_PNG"])


def test_the_stem_takes_the_holes_size_from_the_notch(phosh):
    code = (phosh / "src/notch-search.c").read_text()
    constructed = function(code, "phosh_notch_search_constructed")
    assert "self->stem_notch_height = notch.height;" in constructed
    assert "int curve = STEM_RING + STEM_CARD_RADIUS;" in constructed
    assert "STEM_TOP_RADIUS" not in code
    draw = function(code, "on_stem_draw")
    # As the camera light: round in the middle of the notch, as wide as its shorter side
    assert "MIN (self->stem_notch_width, self->stem_notch_height) / 2.0" in draw
    assert "cairo_move_to (cr, x0 - rt, 0)" not in draw
