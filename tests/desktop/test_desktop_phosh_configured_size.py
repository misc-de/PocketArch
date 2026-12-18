# pocketarch-phosh 0164: a layer surface keeps the size the compositor configured. After turning
# the phone back to portrait the overview stayed as wide as its cards had been in landscape (741
# instead of 476): GTK keeps a size a window grew to for one layout, and the compositor sends no
# new configure.
#
# c/phosh_configured_size_harness.c runs the patch's block on a real GtkWindow in an offscreen
# window (gtk3's broadwayd, no screen), "plain" without it shows GTK's own behaviour. How the
# block is hooked into layersurface.c is checked in the patch.

import subprocess
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, compile_c

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0164-layer-surface-*.patch"))
C = Path(__file__).parent / "c"
START = "/* Plinius: keep the configured size: */"
END = "/* Plinius: keep the configured size end */"


def added(path):
    part = PATCH.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(line[1:] for line in part.splitlines() if line.startswith("+")) + "\n"


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("configured-size")
    code = added("src/layersurface.c")
    (d / "block.c").write_text(code[code.index(START):code.index(END)])
    return compile_c(d / "harness", [C / "phosh_configured_size_harness.c"],
                     flags=[f'-DCONFIGURED_SIZE_SOURCE="{d / "block.c"}"'], pkgs=["gtk+-3.0"])


@pytest.fixture
def run(harness, display):
    def run(*commands, mode="fix"):
        r = subprocess.run([str(harness), mode], input="\n".join([*commands, "quit"]) + "\n",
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


# The phone turned back: configured 476×1026, the cards 741 wide for one layout, then 215
TURNED_BACK = ("configure 476 1026", "settle", "content 741 -1", "settle", "content 215 -1",
               "settle")


def test_without_it_gtk_keeps_the_size_the_window_grew_to(run):
    # What happened on the phone: the window stays 741 wide although the content fits again
    assert run(*TURNED_BACK, mode="plain") == [
        [], ["size 476 1026"], [], ["size 741 1026"], [], ["size 741 1026"]]


def test_the_window_goes_back_to_the_configured_size(run):
    assert run(*TURNED_BACK, "left", "pending") == [
        [], ["size 476 1026"], [], ["size 741 1026"], [], ["size 476 1026"],
        # The size it left, nothing waits any more
        ["left 741 1026"], ["pending 0"]]


def test_while_the_content_is_too_large_the_window_stays_large(run):
    # The minimum does not fit: GTK keeps the window at it, no resize is tried or waits
    assert run("configure 476 1026", "settle", "content 741 -1", "settle", "left", "pending") == [
        [], ["size 476 1026"], [], ["size 741 1026"], ["left 0 0"], ["pending 0"]]


def test_a_taller_window_goes_back_too(run):
    assert run("configure 476 1026", "settle", "content -1 1400", "settle", "content -1 -1",
               "settle") == [
        [], ["size 476 1026"], [], ["size 476 1400"], [], ["size 476 1026"]]


def test_landscape_and_back(run):
    # Landscape: the cards are 741 wide and fit; back in portrait they are too wide for a moment
    assert run("configure 1058 476", "settle", "content 741 -1", "settle", "configure 476 1026",
               "settle", "content 215 -1", "settle") == [
        [], ["size 1058 476"], [], ["size 1058 476"], [], ["size 741 1026"], [],
        ["size 476 1026"]]


def test_a_new_configure_lets_any_size_be_left_again(run):
    steps = run(*TURNED_BACK, "configure 476 1026", "left")
    assert steps[-1] == ["left 0 0"]


def test_a_size_once_left_is_not_left_again(run):
    # The window did not get smaller after the resize: no further resize, so no loop
    assert run(*TURNED_BACK, "check 741 1026", "pending") == [
        [], ["size 476 1026"], [], ["size 741 1026"], [], ["size 476 1026"], [], ["pending 0"]]


def test_one_resize_waits_at_a_time(run):
    # Layouts before the main loop runs again ask once; when it runs the window has the configured
    # size already (the checks were made up), so it is left alone
    assert run("configure 476 1026", "settle", "check 741 1026", "pending", "check 741 1026",
               "pending", "settle", "left", "pending") == [
        [], ["size 476 1026"], [], ["pending 1"], [], ["pending 1"], ["size 476 1026"],
        ["left 0 0"], ["pending 0"]]


def test_the_configured_size_and_smaller_windows_are_left_alone(run):
    assert run("configure 476 1026", "settle", "check 476 1026", "pending", "check 400 1100",
               "pending", "check 500 900", "pending") == [
        [], ["size 476 1026"], [], ["pending 0"], [], ["pending 0"], [], ["pending 0"]]


def test_a_destroyed_window_drops_the_waiting_resize(run):
    assert run("configure 476 1026", "settle", "check 741 1026", "pending", "dispose") == [
        [], ["size 476 1026"], [], ["pending 1"], ["disposed"]]


# --- How the block is hooked into layersurface.c ------------------------------------------------

def test_the_block_runs_after_every_layout_of_a_layer_surface():
    code = added("src/layersurface.c")
    assert "  widget_class->size_allocate = phosh_layer_surface_size_allocate;\n" in code
    # After GtkWindow's own allocation, with the window's new size
    allocate = code[code.index("phosh_layer_surface_size_allocate (GtkWidget"):]
    allocate = allocate[:allocate.index("\n}\n")]
    assert allocate.index("->size_allocate (widget, alloc);") < allocate.index(
        "plinius_check_configured_size (PHOSH_LAYER_SURFACE (widget), alloc->width")


def test_a_configure_lets_any_size_be_left_and_dispose_drops_the_resize():
    code = added("src/layersurface.c")
    assert "  priv->plinius_left_width = priv->plinius_left_height = 0;\n" in code
    assert "  g_clear_handle_id (&priv->plinius_resize_id, g_source_remove);\n" in code
    patch = PATCH.read_text()
    # The reset comes right after the configure is acknowledged
    assert (" zwlr_layer_surface_v1_ack_configure (surface, serial);\n"
            "+  /* A new size from the compositor: any size may be left for it again */\n"
            "+  priv->plinius_left_width = priv->plinius_left_height = 0;\n") in patch
