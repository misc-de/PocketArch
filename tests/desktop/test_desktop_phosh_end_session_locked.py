# pocketarch-phosh 0185: Power Off and Restart are in the power menu of the locked phone, and
# gnome-session asks through Phosh's end session dialog, which shows above the lock screen. While
# locked it names no app and no reason, whoever takes inhibitors, and confirms only these two.
#
# end-session-dialog.c and its template run here as they are in the prepared tree, with GTK 3 on
# broadwayd, in c/phosh_end_session_harness.c (stand-ins for the shell's lock and the modal
# dialog); a fake gnome-session on a private bus answers for the inhibitors. What is checked is
# what a person sees: the labels and buttons that are visible.

import re
import subprocess
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, REPO, compile_c, load_script
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
SOFTWARE = PKG / "pocketarch-software"
HARNESS = Path(__file__).parent / "c/phosh_end_session_harness.c"
DHW = REPO / "tests/daemons-hw/dhw_daemon_bus.py"

LOGOUT, SHUTDOWN, REBOOT = "0", "1", "2"
RESTART_UI = "6"
FLAG_LOGOUT, FLAG_SUSPEND = 1, 4
APP, REASON = "org.example.Files", "Copying diary.odt to the stick"
BUSY = "text Some applications are busy or have unsaved work"
PATH = "/org/gnome/SessionManager/Inhibitor7"
XML = """<node><interface name='org.gnome.SessionManager.Inhibitor'>
  <method name='GetAppId'><arg direction='out' type='s'/></method>
  <method name='GetReason'><arg direction='out' type='s'/></method>
  <method name='GetFlags'><arg direction='out' type='u'/></method>
</interface></node>"""

STANDINS = {
    "phosh-config.h": '#pragma once\n#define GETTEXT_PACKAGE "phosh"\n',
    "gmobile.h": "#pragma once\n#include <glib.h>\n"
                 "#define gm_str_is_null_or_empty(s) ((s) == NULL || *(s) == '\\0')\n",
    "util.h": "#pragma once\n#include <gio/gdesktopappinfo.h>\n"
              "GDesktopAppInfo *phosh_get_desktop_app_info_for_app_id (const char *app_id);\n",
    "shell.h": """#pragma once
#include <glib-object.h>
#define PHOSH_TYPE_SHELL (phosh_shell_get_type ())
G_DECLARE_FINAL_TYPE (PhoshShell, phosh_shell, PHOSH, SHELL, GObject)
PhoshShell *phosh_shell_get_default (void);
gboolean    phosh_shell_get_locked (PhoshShell *self);
""",
    "system-modal-dialog.h": """#pragma once
#include <gtk/gtk.h>
#define PHOSH_TYPE_SYSTEM_MODAL_DIALOG (phosh_system_modal_dialog_get_type ())
G_DECLARE_DERIVABLE_TYPE (PhoshSystemModalDialog, phosh_system_modal_dialog, PHOSH,
                          SYSTEM_MODAL_DIALOG, GtkWindow)
struct _PhoshSystemModalDialogClass { GtkWindowClass parent_class; };
void phosh_system_modal_dialog_set_title (PhoshSystemModalDialog *self, const char *title);
""",
}


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("end-session")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    src = work / "src/phosh/src"
    d = work / "harness"
    d.mkdir()
    for name, text in STANDINS.items():
        (d / name).write_text(text)
    for name in ("end-session-dialog.c", "end-session-dialog.h", "ui/end-session-dialog.ui"):
        (d / Path(name).name).write_bytes((src / name).read_bytes())
    (d / "ui.gresource.xml").write_text(
        '<gresources><gresource prefix="/mobi/phosh/ui"><file>end-session-dialog.ui</file>'
        "</gresource></gresources>")
    subprocess.run(["glib-compile-resources", "--generate-source", "--target=ui.c",
                    "ui.gresource.xml"], cwd=d, check=True)
    return compile_c(d / "harness", [HARNESS, d / "end-session-dialog.c", d / "ui.c"],
                     flags=["-I", str(d), "-DGLIB_DISABLE_DEPRECATION_WARNINGS"],
                     pkgs=["gtk+-3.0", "gio-unix-2.0"])


@pytest.fixture
def dialog(harness, display, tmp_path):  # noqa: F811
    pytest.importorskip("gi")
    from gi.repository import GLib
    dhw = load_script(DHW, "desk_end_session_dhw")
    bus = dhw.PrivateBus(tmp_path)
    flags = [FLAG_LOGOUT]
    session = dhw.FakeService(bus, "org.gnome.SessionManager", PATH, XML, {
        "GetAppId": lambda p: GLib.Variant("(s)", (APP,)),
        "GetReason": lambda p: GLib.Variant("(s)", (REASON,)),
        "GetFlags": lambda p: GLib.Variant("(u)", (flags[0],))})

    def run(action, lock, *steps, timeout=0, inhibitor=FLAG_LOGOUT):
        """The dialog for ACTION; returns what each "show" step showed, and how it was closed"""
        flags[0] = inhibitor
        r = subprocess.run([str(harness), action, str(timeout), lock, *([PATH] if inhibitor else []), *steps],
                           env={**display, "DBUS_SESSION_BUS_ADDRESS": bus.address,
                                "G_DEBUG": "fatal-criticals"},
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        lines = r.stdout.splitlines()
        assert lines.pop() == "end"
        closed = [line for line in lines if line.startswith("closed")]
        shown = [part.strip().splitlines() for part in "\n".join(lines).split("show\n")[1:]]
        return shown, (closed or [None])[0]

    yield run
    session.close()
    bus.close()


def names(shown):
    return [line for line in shown if APP in line or REASON in line]


def test_unlocked_the_dialog_lists_who_is_busy(dialog):
    (shown,), _ = dialog(SHUTDOWN, "unlocked", "settle", "show")
    assert BUSY in shown
    assert names(shown) == [f"text {APP}", f"text {REASON}"]


@pytest.mark.parametrize("action, title", [(SHUTDOWN, "Power Off"), (REBOOT, "Restart")])
def test_locked_it_says_that_apps_are_busy_but_not_which(dialog, action, title):
    (shown,), _ = dialog(action, "locked", "settle", "show")
    assert BUSY in shown
    assert names(shown) == []
    # Nothing else on it than the question and its two answers
    assert [line for line in shown if line.startswith("button")] == ["button Cancel on",
                                                                     f"button {title} on"]
    assert len(shown) == 4


def test_locking_with_the_dialog_open_hides_them_and_unlocking_brings_them_back(dialog):
    (before, locked, after), _ = dialog(SHUTDOWN, "unlocked", "settle", "show", "lock", "show",
                                        "unlock", "show")
    assert len(names(before)) == 2
    assert BUSY in locked and names(locked) == []
    assert after == before


def test_an_answer_of_an_inhibitor_that_comes_after_the_lock_stays_hidden(dialog):
    (shown,), _ = dialog(SHUTDOWN, "unlocked", "lock", "settle", "show")
    assert BUSY in shown and names(shown) == []


@pytest.mark.parametrize("lock", ["locked", "unlocked"])
@pytest.mark.parametrize("inhibitor", [None, FLAG_SUSPEND])
def test_nobody_busy_no_warning(dialog, lock, inhibitor):
    (shown,), _ = dialog(REBOOT, lock, "settle", "show", inhibitor=inhibitor)
    assert BUSY not in shown and names(shown) == []


def test_power_off_and_restart_can_be_confirmed_while_locked(dialog):
    for action in (SHUTDOWN, REBOOT):
        assert dialog(action, "locked", "settle", "confirm")[1] == "closed confirmed"


@pytest.mark.parametrize("action", [LOGOUT, RESTART_UI])
def test_nothing_else_can_be_confirmed_while_locked(dialog, action):
    (shown, again), closed = dialog(action, "unlocked", "lock", "show", "confirm", "unlock", "show")
    assert closed is None
    confirm = [[line for line in s if line.startswith("button")][1] for s in (shown, again)]
    assert confirm[0].endswith(" off") and confirm[1].endswith(" on")
    assert dialog(action, "unlocked", "confirm")[1] == "closed confirmed"


def test_the_countdown_the_owner_started_goes_on_while_locked(dialog):
    assert dialog(LOGOUT, "unlocked", "lock", "run", timeout=1)[1] == "closed confirmed"
    assert dialog(SHUTDOWN, "locked", "run", timeout=1)[1] == "closed confirmed"


def test_software_being_installed_is_not_cut_off():
    """The dialog leaves that to logind: plinius-pkg holds a block inhibitor (systemd-inhibit's
    own mode) against the shutdown, and logind refuses power off and restart meanwhile."""
    text = (SOFTWARE / "plinius-pkg").read_text()
    inhibit = re.search(r"^inhibit\(\) \{\n\tsystemd-inhibit (.*)$", text, re.M).group(1)
    assert "--what=sleep:shutdown" in inhibit and "--mode" not in inhibit
    assert re.search(r"^run\(\) \{ inhibit .*pacman ", text, re.M)
    assert re.search(r"^flatpak_run\(\) \{ inhibit flatpak ", text, re.M)
