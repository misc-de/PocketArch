# pocketarch-phosh 0152: with the cards of the running apps below the app grid (overview-running-apps
# "bottom") the folders at the bottom (app-grid-folder-dock) stay at the bottom edge, the cards go
# between the grid and the folders.
#
# c/phosh_folders_below_cards_harness.c runs the real code on GTK widgets in an offscreen window
# (gtk3's broadwayd, no screen): moving the dock between the grid and the overview, the drawing of
# a dragged icon over the overview, and plinius_lay_out_bottom () of the prepared tree. The rest is
# checked in the prepared tree as it would be built.

import re
import subprocess
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0152-overview-*.patch"))
C = Path(__file__).parent / "c"


def added(path):
    part = PATCH.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(line[1:] for line in part.splitlines() if line.startswith("+")) + "\n"


def block(path, start, end):
    """The lines the patch adds to path from the comment start to the comment end"""
    code = added(path)
    first = code.index(f"/* {start}")
    return code[first:code.index(f"/* {end} */", first)]


def function(code, name):
    start = re.search(rf"^{name} \(", code, re.M).start()
    return code[start:code.index("\n}\n", start)]


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-folders-below-cards")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("folders-below-cards")
    (d / "dock_box.c").write_text(block("src/app-grid.c", "Plinius dock box:",
                                        "Plinius dock box end"))
    canvas = block("src/app-grid.c", "Plinius drag canvas:", "Plinius drag canvas end")
    # The icon's lift comes from 0150, as the grid has it
    lift = re.search(r"^#define PLINIUS_DRAG_LIFT .*$", (phosh / "src/app-grid.c").read_text(),
                     re.M).group(0)
    (d / "drag_canvas.c").write_text(f"{lift}\n{canvas}")
    overview = (phosh / "src/overview.c").read_text()
    start = overview.index("/* Plinius: the least room below the cards")
    (d / "lay_out.c").write_text(
        overview[start:overview.index("\n}\n", overview.index("plinius_lay_out_bottom (", start))]
        + "\n}\n")
    return compile_c(d / "harness", [C / "phosh_folders_below_cards_harness.c"],
                     flags=[f'-DFOLDERS_DOCK_BOX_SOURCE="{d / "dock_box.c"}"',
                            f'-DFOLDERS_DRAG_CANVAS_SOURCE="{d / "drag_canvas.c"}"',
                            f'-DFOLDERS_LAY_OUT_SOURCE="{d / "lay_out.c"}"', "-lm"],
                     pkgs=["gtk+-3.0"])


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


# --- The dock between grid and overview --------------------------------------------------------

def test_the_dock_starts_in_the_grid(run):
    # Last in its box, after the scrolled window; the dragged icon is drawn over the grid
    assert run("where") == [["where home 1 canvas grid grid-draw 1 overview-draw 0"]]


def test_the_overview_takes_the_dock_below_the_cards(run):
    assert run("folders 1", "dock overview", "where", "shown") == [
        [],
        # A drag going on ends, the dock shows as before
        ["drag-clear", "reveal 1"],
        # Last in the overview: grid, cards, folders; the icon is drawn over the overview only
        ["where overview 2 canvas overview grid-draw 0 overview-draw 1"],
        # The folders' 60 pixels
        ["shown 1 60"],
    ]


def test_the_dock_goes_back_into_the_grid(run):
    assert run("folders 1", "dock overview", "dock home", "where", "shown") == [
        [],
        ["drag-clear", "reveal 1"],
        ["drag-clear", "reveal 1"],
        ["where home 1 canvas grid grid-draw 1 overview-draw 0"],
        # In the grid the overview has nothing to make room for
        ["shown 0 0"],
    ]


def test_asked_again_the_dock_stays_and_stays_last(run):
    # The settings' signal may come again with the same value: nothing is moved or connected twice
    assert run("folders 1", "dock overview", "dock overview", "where") == [
        [], ["drag-clear", "reveal 1"], [],
        ["where overview 2 canvas overview grid-draw 0 overview-draw 1"]]
    assert run("dock home", "where") == [
        [], ["where home 1 canvas grid grid-draw 1 overview-draw 0"]]


def test_without_folders_the_dock_takes_no_room(run):
    assert run("folders 0", "dock overview", "shown") == [
        [], ["drag-clear", "reveal 0"], ["shown 0 0"]]


# --- The dragged icon over the overview -------------------------------------------------------

def rect(text):
    return tuple(int(v) for v in text.split(","))


def covered(rects, x, y, w, h):
    """Whether the rectangles cover the area x, y, w, h"""
    need = {(px, py) for px in range(x, x + w) for py in range(y, y + h)}
    have = {(px, py) for rx, ry, rw, rh in rects for px in range(rx, rx + rw)
            for py in range(ry, ry + rh)}
    return need <= have, len(have)


def test_only_the_icon_s_place_is_drawn_anew(run):
    # A 40×40 icon, its corner 20 left of and above the finger at 100,200 of the grid; the grid is
    # at 10 of the overview: the lifted icon (46 wide) around 100,210, a pixel more each side
    steps = run("folders 1", "dock overview", "drag 100 200 -20 -20 40 40", "queue")
    drawn, update = steps[3]
    assert drawn == "drawn 76 186 48 48"
    rects = [rect(r) for r in update.split()[1:]]
    full, area = covered(rects, 76, 186, 48, 48)
    assert full and area == 48 * 48


def test_where_the_icon_was_is_drawn_anew_too(run):
    steps = run("folders 1", "dock overview", "drag 100 200 -20 -20 40 40", "queue",
                "drag 150 300 -20 -20 40 40", "queue", "nodrag", "queue")
    drawn, update = steps[5]
    assert drawn == "drawn 126 286 48 48"
    rects = [rect(r) for r in update.split()[1:]]
    assert covered(rects, 76, 186, 48, 48)[0] and covered(rects, 126, 286, 48, 48)[0]
    assert covered(rects, 0, 0, 1, 1)[1] == 2 * 48 * 48
    # The drag over: its last place is cleared, nothing new is drawn
    drawn, update = steps[7]
    assert drawn == "drawn 0 0 0 0"
    assert covered([rect(r) for r in update.split()[1:]], 126, 286, 48, 48)[0]


def test_the_lit_folder_below_the_cards_is_drawn_too(run):
    # 800 high: the grid from 10, the cards 100 above the folders' 60 at the bottom edge
    steps = run("folders 1", "dock overview", "drag 100 700 -20 -20 40 40", "target dock", "queue")
    drawn, update = steps[4]
    x, y, w, h = (int(v) for v in drawn.split()[1:])
    # The icon's place and the whole dock, at the bottom edge of the overview
    assert (y + h, x) == (800, 0) and w == 400 and y <= 740
    assert covered([rect(r) for r in update.split()[1:]], x, y, w, h)[0]


def test_over_the_grid_the_icon_is_drawn_on_the_grid(run):
    # At home the grid is the canvas: its own coordinates, the overview's offset of 10 drops out
    steps = run("drag 100 200 -20 -20 40 40", "queue")
    assert steps[1][0] == "drawn 76 176 48 48"


# --- The cards between grid and folders --------------------------------------------------------

def test_without_folders_below_the_cards_keep_the_top_bar_s_room(run):
    # 1000 high, a top bar of 40, a band of 40: half less the margin and the band
    assert run("layout 1000 40 40") == [["cards 6 40 457"]]


def test_with_folders_below_the_cards_keep_only_their_margin(run):
    # The folders keep the cards clear of the edge; the cards keep their size
    assert run("folders 1", "dock overview", "layout 1000 40 40") == [
        [], ["drag-clear", "reveal 1"], ["cards 6 6 457"]]


def test_a_low_overview_gives_the_folders_their_height(run):
    # 200 high: cards of 57 would fit, the folders' 60 and the margins of 6 leave 128 at most;
    # 120 high: 120 - 12 - 60 = 48
    assert run("folders 1", "dock overview", "layout 200 40 40", "layout 120 40 0") == [
        [], ["drag-clear", "reveal 1"], ["cards 6 6 57"], ["cards 6 6 48"]]


def test_with_the_folders_at_home_the_cards_keep_the_top_bar_s_room(run):
    # Folders in the grid (cards above it before) don't count below the cards
    assert run("folders 1", "layout 1000 40 40") == [[], ["cards 6 40 457"]]


# --- The prepared tree ------------------------------------------------------------------------

def test_the_overview_moves_the_dock_with_the_cards(phosh):
    code = (phosh / "src/overview.c").read_text()
    changed = function(code, "on_running_apps_position_changed")
    # After the cards went last: the dock goes after them, or home with the cards above the grid
    assert changed.index("gtk_box_reorder_child (GTK_BOX (self), carousel") < changed.index(
        "phosh_app_grid_set_plinius_dock_box (PHOSH_APP_GRID (priv->app_grid),\n"
        "                                       bottom ? GTK_BOX (self) : NULL);")
    assert "phosh_app_grid_get_plinius_dock_shown" in function(code, "plinius_lay_out_bottom")


def test_an_open_folder_hides_the_dock_outside_the_grid(phosh):
    code = (phosh / "src/app-grid.c").read_text()
    reveal = function(code, "reveal_folder_dock")
    assert ('if (priv->folder_dock_box &&\n      g_strcmp0 (hdy_deck_get_visible_child_name '
            '(HDY_DECK (priv->deck)), "main_grid") != 0)\n    reveal = FALSE;') in reveal
    assert reveal.index("reveal = FALSE") < reveal.index("gtk_revealer_set_reveal_child")
    init = function(code, "phosh_app_grid_init")
    assert ('g_signal_connect_object (priv->deck, "notify::visible-child",\n'
            '                           G_CALLBACK (reveal_folder_dock)') in init
    assert "priv->folder_dock_home = gtk_widget_get_parent (priv->folder_dock_revealer);" in init
    # At home the grid draws the icon, as 0150 has it
    assert 'g_signal_connect_after (self, "draw", G_CALLBACK (on_plinius_drag_draw), self);' in init


def test_the_drag_draws_only_on_its_canvas(phosh):
    code = (phosh / "src/app-grid.c").read_text()
    draw = function(code, "on_plinius_drag_draw")
    assert "widget != priv->drag_canvas" in draw
    # Every redraw of the drag goes through the canvas' areas
    for name in ["plinius_update_drop_target", "plinius_drag_clear", "on_plinius_drag_motion"]:
        body = function(code, name)
        assert "plinius_drag_queue_draw (self);" in body, name
        assert "gtk_widget_queue_draw (GTK_WIDGET (self))" not in body, name
    dispose = function(code, "phosh_app_grid_dispose")
    assert "g_signal_handlers_disconnect_by_func (priv->drag_canvas, on_plinius_drag_draw, self)" \
        in dispose


def test_the_dock_keeps_its_look_outside_the_grid(phosh):
    ui = (phosh / "src/ui/app-grid.ui").read_text()
    revealer = ui[ui.index('id="folder_dock_revealer"'):]
    assert revealer.index('<class name="phosh-folder-dock"/>') < revealer.index("<child>")
    css = (phosh / "src/stylesheet/common.css").read_text()
    for selector in ["phosh-app-grid,\n.phosh-folder-dock {",
                     "phosh-app-grid separator,\n.phosh-folder-dock separator {",
                     "phosh-home:not(.p-solid) phosh-app-grid label,\n"
                     "phosh-home:not(.p-solid) .phosh-folder-dock label {"]:
        assert selector in css, selector


# --- The folders in the middle ----------------------------------------------------------------

@pytest.fixture(scope="module")
def dock_row(phosh, display, tmp_path_factory):
    """Lays the dock of app-grid.ui out in a window: the room left and right, whether it scrolls"""
    d = tmp_path_factory.mktemp("folder-dock")
    ui = (phosh / "src/ui/app-grid.ui").read_text()
    start = ui.index('<object class="GtkRevealer" id="folder_dock_revealer">')
    depth = 0
    for tag in re.finditer(r"<object\b|</object>", ui[start:]):
        depth += 1 if tag.group(0) == "<object" else -1
        if depth == 0:
            break
    (d / "dock.ui").write_text(f"<interface>{ui[start:start + tag.end()]}</interface>")
    exe = compile_c(d / "harness", [C / "phosh_folder_dock_center_harness.c"], pkgs=["gtk+-3.0"])

    def row(width, folders, folder_width):
        r = subprocess.run([str(exe), str(d / "dock.ui"), str(width), str(folders),
                            str(folder_width)],
                           capture_output=True, text=True, timeout=30, env=display)
        if r.returncode == 77:
            pytest.skip("the harness found no display")
        assert r.returncode == 0, r.stdout + r.stderr
        left, right, scrolls = re.fullmatch(r"row (-?\d+) (-?\d+)\nscrolls ([01])\n",
                                            r.stdout).groups()
        return int(left), int(right), scrolls == "1"

    return row


@pytest.mark.parametrize("folders", [1, 2, 3, 4])
def test_folders_that_fit_stand_in_the_middle(dock_row, folders):
    left, right, scrolls = dock_row(400, folders, 80)
    assert abs(left - right) <= 1 and not scrolls
    # Side by side in one row, at their own size rather than stretched over the width
    assert 400 - left - right < folders * 80 + folders * 20


def test_folders_that_do_not_fit_scroll_from_the_first(dock_row):
    left, right, scrolls = dock_row(400, 8, 80)
    # The first folder is in full view, the last ones are reached by scrolling
    assert 0 <= left <= 10 and right < 0 and scrolls


def test_turned_the_same_folders_stand_in_the_middle_again(dock_row):
    left, right, scrolls = dock_row(900, 8, 80)
    assert abs(left - right) <= 1 and left > 10 and not scrolls
