# pocketarch-phosh 0183: a keyboard plugged into the locked phone opens and starts nothing. phoc
# hands subscribed shortcuts to Phosh on the lock screen too: Alt+F2 opened the "Run command"
# dialog above it, and what was typed there ran as the user.
#
# keyboard-events.c and run-command-manager.c from the prepared tree are compiled as they are; the
# shell, the compositor's protocol and the dialog's window are c/phosh_locked_keys_harness.c.

import re
import subprocess
from pathlib import Path

import pytest
from gi.repository import Gio

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

HARNESS = Path(__file__).parent / "c/phosh_locked_keys_harness.c"
WM_KEYS = "org.gnome.desktop.wm.keybindings"

# Grabbed by gnome-settings-daemon (its static media keys) and by Phosh (power, brightness)
PHONE_KEYS = [
    "XF86PowerOff", "XF86Sleep", "XF86ScreenSaver",
    "XF86AudioRaiseVolume", "XF86AudioLowerVolume", "<Shift>XF86AudioRaiseVolume",
    "<Alt><Ctrl>XF86AudioLowerVolume", "XF86AudioMute", "XF86AudioMicMute",
    "XF86MonBrightnessUp", "XF86MonBrightnessDown", "<Shift>XF86MonBrightnessUp",
    "XF86AudioPlay", "XF86AudioPause", "XF86AudioStop", "XF86AudioPrev", "<Ctrl>XF86AudioNext",
]
# Apps, custom commands, the overview, the message tray, screenshots
OTHER_KEYS = ["<Super>t", "<Ctrl><Alt>Delete", "Super_L", "<Super>v", "Print", "XF86WWW",
              "XF86Mail", "XF86Tools", "XF86AudioMedia", "<Ctrl>XF86AudioPlayer"]

STUBS = {
    "phosh-config.h": "",
    "wlr-screencopy-unstable-v1-client-protocol.h": "",
    "phosh-wayland.h": """#pragma once
#include "phosh-private-client-protocol.h"
typedef struct _PhoshWayland PhoshWayland;
PhoshWayland *phosh_wayland_get_default (void);
struct phosh_private *phosh_wayland_get_phosh_private (PhoshWayland *self);
""",
    "shell.h": """#pragma once
#include <gio/gio.h>
G_DECLARE_FINAL_TYPE (PhoshShell, phosh_shell, PHOSH, SHELL, GObject)
PhoshShell *phosh_shell_get_default (void);
gboolean phosh_shell_get_locked (PhoshShell *self);
""",
    "shell-priv.h": """#pragma once
#include "shell.h"
#include <glib/gi18n.h>
void phosh_shell_add_global_keyboard_action_entries (PhoshShell *self, const GActionEntry *entries,
                                                     gint n, gpointer data);
void phosh_shell_remove_global_keyboard_action_entries (PhoshShell *self, GStrv names);
""",
    "run-command-dialog.h": """#pragma once
#include <gio/gio.h>
typedef struct _GtkWidget GtkWidget;
typedef struct _PhoshSystemModalDialog PhoshSystemModalDialog;
#define GTK_WIDGET(widget) ((GtkWidget *)(widget))
void gtk_widget_set_visible (GtkWidget *widget, gboolean visible);
void phosh_system_modal_dialog_close (PhoshSystemModalDialog *self);
#define PHOSH_TYPE_RUN_COMMAND_DIALOG (phosh_run_command_dialog_get_type ())
G_DECLARE_FINAL_TYPE (PhoshRunCommandDialog, phosh_run_command_dialog, PHOSH, RUN_COMMAND_DIALOG,
                      GObject)
GtkWidget *phosh_run_command_dialog_new (void);
void phosh_run_command_dialog_set_message (PhoshRunCommandDialog *self, const char *message);
""",
    # The client header wayland-scanner makes of phoc's protocol, as far as it is used here
    "phosh-private-client-protocol.h": """#pragma once
#include <stdint.h>
struct phosh_private;
struct phosh_private_keyboard_event;
enum phosh_private_keyboard_event_error {
  PHOSH_PRIVATE_KEYBOARD_EVENT_ERROR_INVALID_ARGUMENT,
  PHOSH_PRIVATE_KEYBOARD_EVENT_ERROR_MISC_ERROR,
  PHOSH_PRIVATE_KEYBOARD_EVENT_ERROR_ALREADY_SUBSCRIBED,
  PHOSH_PRIVATE_KEYBOARD_EVENT_ERROR_INVALID_KEYSYM,
};
typedef struct phosh_private_keyboard_event Kb;
struct phosh_private_keyboard_event_listener {
  void (*accelerator_activated_event) (void *, Kb *, uint32_t, uint32_t);
  void (*accelerator_released_event) (void *, Kb *, uint32_t, uint32_t);
  void (*grab_failed_event) (void *, Kb *, const char *, uint32_t);
  void (*grab_success_event) (void *, Kb *, const char *, uint32_t);
  void (*ungrab_failed_event) (void *, Kb *, uint32_t, uint32_t);
  void (*ungrab_success_event) (void *, Kb *, uint32_t);
};
Kb *phosh_private_get_keyboard_event (struct phosh_private *);
void phosh_private_keyboard_event_add_listener (
  Kb *, const struct phosh_private_keyboard_event_listener *, void *);
void phosh_private_keyboard_event_grab_accelerator_request (Kb *, const char *);
void phosh_private_keyboard_event_ungrab_accelerator_request (Kb *, uint32_t);
void phosh_private_keyboard_event_destroy (Kb *);
""",
}


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    if Gio.SettingsSchemaSource.get_default().lookup(WM_KEYS, True) is None:
        pytest.skip("gsettings-desktop-schemas is not installed")
    d = tmp_path_factory.mktemp("phosh-locked-keys")
    try:
        r = run_prepare("pocketarch-phosh", d / "src")
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    src = next((d / "src").rglob("phosh/src/keyboard-events.c")).parent
    build = d / "build"
    build.mkdir()
    for name in ("keyboard-events.c", "keyboard-events.h", "run-command-manager.c",
                 "run-command-manager.h"):
        (build / name).write_text((src / name).read_text())
    for name, text in STUBS.items():
        (build / name).write_text(text)
    # Phosh's own macro for the settings' shortcuts, without the rest of util.h (GTK)
    macro = re.search(r"#define PHOSH_UTIL_BUILD_KEYBINDING.*?G_STMT_END\n",
                      (src / "util.h").read_text(), re.S).group()
    (build / "util.h").write_text(f"#pragma once\n{macro}\nvoid phosh_cp_widget_destroy (void *);\n")
    names = ", ".join(f'"{key}"' for key in PHONE_KEYS + OTHER_KEYS)
    (build / "harness.c").write_text(HARNESS.read_text().replace("@NAMES@", names))
    program = compile_c(d / "locked-keys", [build / "harness.c", build / "keyboard-events.c",
                                            build / "run-command-manager.c"],
                        flags=[f"-I{build}"], pkgs=["gio-2.0"])

    def run(*steps):
        r = subprocess.run([str(program), *steps], capture_output=True, text=True, timeout=20,
                           env={"PATH": "/usr/bin:/bin", "HOME": str(d), "LC_ALL": "C.UTF-8",
                                "GSETTINGS_BACKEND": "memory", "G_DEBUG": "fatal-warnings"})
        assert r.returncode == 0, r.stderr
        return r.stdout.splitlines()

    return run


def test_alt_f2_opens_no_dialog_on_the_lock_screen(keys, tmp_path):
    ran = tmp_path / "ran"
    assert keys("lock", "press=<Alt>F2", f"type=touch {ran}", "release=<Alt>F2") == [
        "released <Alt>F2"]
    assert not ran.exists()


def test_the_run_dialog_works_unlocked(keys, tmp_path):
    ran = tmp_path / "ran"
    assert keys("lock", "unlock", "press=<Alt>F2", f"type=/bin/sh -c 'echo > {ran}'") == [
        "pressed <Alt>F2", "dialog open", "dialog closed"]
    for _ in range(100):  # the command is not waited for
        if ran.exists():
            break
        subprocess.run(["sleep", "0.05"])
    assert ran.exists()


def test_an_open_dialog_goes_when_the_phone_locks(keys, tmp_path):
    ran = tmp_path / "ran"
    assert keys("press=<Alt>F2", "lock", f"type=touch {ran}", "unlock") == [
        "pressed <Alt>F2", "dialog open", "dialog destroyed"]
    assert not ran.exists()
    # Nothing open: locking has nothing to close
    assert keys("lock", "unlock", "lock") == []


@pytest.mark.parametrize("key", PHONE_KEYS)
def test_the_phone_s_own_keys_work_locked(keys, key):
    pressed = [f"pressed {key}", f"{key}=1", f"released {key}", f"{key}=0"]
    assert keys("lock", f"press={key}", f"release={key}") == pressed
    assert keys(f"press={key}", f"release={key}") == pressed


@pytest.mark.parametrize("key", OTHER_KEYS)
def test_every_other_shortcut_waits_for_the_unlocking(keys, key):
    assert f"{key}=1" not in keys("lock", f"press={key}", f"release={key}")
    assert keys("lock", "unlock", f"press={key}") == [f"pressed {key}", f"{key}=1"]


def test_a_key_held_while_the_phone_locks_is_released(keys):
    assert keys("press=<Super>t", "lock", "release=<Super>t") == [
        "pressed <Super>t", "<Super>t=1", "released <Super>t", "<Super>t=0"]
