# pocketarch-phosh 0157: an open folder hides the cards of the running apps, above or below the
# grid, and the folder gets their room; closed, the cards come back. 0074 no longer closes the
# cards below the grid with a swipe down: they go up when swiped away, as above the grid.
#
# c/phosh_folder_hides_cards_harness.c runs the app grid's block "Plinius folder open" from the
# patch and plinius_update_cards_visible () and set_has_activities () of the prepared overview.c on
# a real HdyDeck and HdyCarousel (gtk3's broadwayd, no screen). The rest is checked in the
# prepared tree as it would be built.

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
PATCH = next(PHOSH.glob("0157-overview-*.patch"))
KEEP_SIZE = next(PHOSH.glob("0074-overview-*.patch"))
C = Path(__file__).parent / "c"


def added(path):
    part = PATCH.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(line[1:] for line in part.splitlines() if line.startswith("+")) + "\n"


def function(code, name):
    """A function of code from its return type's line to its closing brace"""
    m = re.search(rf"^(?:static )?\w[^\n]*\n{name} \(", code, re.M)
    return code[m.start():code.index("\n}\n", m.start()) + 3]


def test_pkgbuild_applies_the_patch_after_the_stem():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0156") + 1] == "0157"
    assert PATCH.name in pkgbuild and KEEP_SIZE.name in pkgbuild


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-folder-hides-cards")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@pytest.fixture(scope="module")
def display():
    """gtk3's broadwayd on a unix socket of its own; yields the environment for GTK"""
    tool = shutil.which("broadwayd")
    if tool is None:
        pytest.skip("no broadwayd (gtk3) on the host")
    # Unix socket paths are short: a directory of our own in /tmp
    run = Path(tempfile.mkdtemp(prefix="folder-cards-", dir="/tmp"))
    daemon = subprocess.Popen([tool, "-u", str(run / "http"), ":11"],
                              env=dict(os.environ, XDG_RUNTIME_DIR=str(run)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (run / "http").exists():
            if daemon.poll() is not None or time.monotonic() > deadline:
                pytest.skip("broadwayd did not start")
            time.sleep(0.01)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(run),
               "XDG_RUNTIME_DIR": str(run), "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":11",
               "NO_AT_BRIDGE": "1", "GSETTINGS_BACKEND": "memory", "LC_ALL": "C.UTF-8"}
        for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP"):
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


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("folder-hides-cards")
    code = added("src/app-grid.c")
    start = code.index("/* Plinius folder open: */")
    (d / "folder_open.c").write_text(code[start:code.index("/* Plinius folder open end */")])
    overview = (phosh / "src/overview.c").read_text()
    (d / "cards_visible.c").write_text(function(overview, "plinius_update_cards_visible")
                                       + "\n" + function(overview, "set_has_activities"))
    return compile_c(d / "harness", [C / "phosh_folder_hides_cards_harness.c"],
                     flags=[f'-DFOLDER_OPEN_SOURCE="{d / "folder_open.c"}"',
                            f'-DCARDS_VISIBLE_SOURCE="{d / "cards_visible.c"}"'],
                     pkgs=["gtk+-3.0", "libhandy-1"])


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
        return [s[0] if s else None for s in steps]

    return run


# --- Folder open, cards hidden ------------------------------------------------------------------

def test_cards_show_with_running_apps_and_no_folder(run):
    assert run("state", "apps 2", "state")[::2] == ["cards 0 open 0 notified 0 has 0",
                                                    "cards 1 open 0 notified 0 has 1"]


def test_an_open_folder_hides_the_cards_and_closing_brings_them_back(run):
    *_, opened, _, closed = run("apps 3", "folder open", "state", "folder close", "state")
    assert opened == "cards 0 open 1 notified 1 has 1"
    assert closed == "cards 1 open 0 notified 2 has 1"


def test_apps_that_start_while_a_folder_is_open_stay_hidden_until_it_closes(run):
    *_, during, _, after = run("folder open", "apps 1", "state", "folder close", "state")
    assert during == "cards 0 open 1 notified 1 has 1"
    assert after == "cards 1 open 0 notified 2 has 1"


def test_without_running_apps_a_closed_folder_shows_no_cards(run):
    *_, after = run("folder open", "folder close", "apps 0", "state")
    assert after == "cards 0 open 0 notified 2 has 0"


def test_the_last_app_closing_inside_a_folder_and_a_new_one_after(run):
    *_, s1, _, _, s2 = run("apps 1", "folder open", "apps 0", "state", "folder close", "apps 2",
                           "state")
    assert s1 == "cards 0 open 1 notified 1 has 0"
    assert s2 == "cards 1 open 0 notified 2 has 1"


def test_the_same_page_again_tells_nothing_new(run):
    *_, s = run("folder open", "folder open", "folder close", "folder close", "state")
    assert s == "cards 0 open 0 notified 2 has 0"


# --- The code as it is built --------------------------------------------------------------------

def test_the_grid_tells_and_the_overview_listens(phosh):
    grid = (phosh / "src/app-grid.c").read_text()
    assert re.search(r'g_signal_connect_object \(priv->deck, "notify::visible-child",\s*'
                     r'G_CALLBACK \(plinius_notify_folder_open\), self, G_CONNECT_SWAPPED\);', grid)
    getter = function(grid, "phosh_app_grid_get_property")
    assert "case PROP_PLINIUS_FOLDER_OPEN:" in getter
    assert "phosh_app_grid_get_plinius_folder_open (self)" in getter
    assert '"plinius-folder-open"' in grid and "G_PARAM_EXPLICIT_NOTIFY" in grid
    assert "phosh_app_grid_get_plinius_folder_open (PhoshAppGrid *self);" in \
        (phosh / "src/app-grid.h").read_text()
    overview = (phosh / "src/overview.c").read_text()
    init = function(overview, "phosh_overview_init")
    assert re.search(r'g_signal_connect_object \(priv->app_grid, "notify::plinius-folder-open",\s*'
                     r'G_CALLBACK \(plinius_update_cards_visible\), self, G_CONNECT_SWAPPED\);', init)
    # Before the position is set up, which may lay the cards out
    assert init.index("notify::plinius-folder-open") < init.index("setup_running_apps_position")
    # Nothing else shows the carousel past the folder
    assert len(re.findall(r"gtk_widget_set_visible \(GTK_WIDGET \(priv->carousel_running_activities\)",
                          overview)) == 1


def test_cards_below_the_grid_close_upwards_as_above_it(phosh):
    for path in ("src/overview.c", "src/activity.c", "src/activity.h", "src/swipe-away-bin.c",
                 "src/swipe-away-bin.h"):
        assert "downwards" not in (phosh / path).read_text(), path
    assert "downwards" not in KEEP_SIZE.read_text().lower()
    # The swipe away bin takes its child up, as shipped
    bin_ = (phosh / "src/swipe-away-bin.c").read_text()
    assert "child_alloc.y -= (int) (self->progress * self->distance);" in bin_
