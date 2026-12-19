# pocketarch-phosh 0168: Power Off and Restart in the power menu on the lock screen too.
# on_shell_locked_changed () runs here as it is after the patch (the hunk holds the whole
# function), against GLib's real GSimpleActionGroup and a shell that is only a lock state.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0168-power-menu-*.patch"))

# Every action of the power menu, as menu_entries in power-menu-manager.c (0001, 0028, 0088)
ACTIONS = ["emergency-call", "logout", "poweroff", "restart", "restart-shell", "screen-lock",
           "screenshot", "suspend"]

HARNESS = r"""
#include <gio/gio.h>
#include <stdio.h>
#include <string.h>

typedef struct { gboolean locked; } PhoshShell;
typedef struct { GSimpleActionGroup *menu_actions; } PhoshPowerMenuManager;

#define PHOSH_IS_POWER_MENU_MANAGER(p) ((p) != NULL)
#define PHOSH_IS_SHELL(p) ((p) != NULL)

static gboolean
phosh_shell_get_locked (PhoshShell *shell)
{
  return shell->locked;
}

@CODE@

static void
noop (GSimpleAction *action, GVariant *param, gpointer data)
{
}

int
main (int argc, char **argv)
{
  const char *names[] = { @NAMES@ };
  PhoshPowerMenuManager self = { g_simple_action_group_new () };
  PhoshShell shell = { FALSE };

  for (guint i = 0; i < G_N_ELEMENTS (names); i++) {
    GActionEntry entry = { .name = names[i], .activate = noop };

    g_action_map_add_action_entries (G_ACTION_MAP (self.menu_actions), &entry, 1, NULL);
  }

  /* Each argument: "locked" or "unlocked", the shell's state as notify::locked reports it */
  for (int i = 1; i < argc; i++) {
    shell.locked = strcmp (argv[i], "locked") == 0;
    on_shell_locked_changed (&self, NULL, &shell);
    printf ("%s", argv[i]);
    for (guint j = 0; j < G_N_ELEMENTS (names); j++)
      printf (" %s=%d", names[j],
              g_action_group_get_action_enabled (G_ACTION_GROUP (self.menu_actions), names[j]));
    printf ("\n");
  }
  g_object_unref (self.menu_actions);
  return 0;
}
"""


def hunk():
    """The patch's only hunk in power-menu-manager.c: its removed and its resulting lines."""
    text = PATCH.read_text()
    assert text.count("\n+++ b/") == 1 and "+++ b/src/power-menu-manager.c\n" in text
    body = text.split("+++ b/src/power-menu-manager.c\n", 1)[1].split("\n-- \n", 1)[0]
    lines = body.splitlines()
    assert lines[0].startswith("@@ ") and not any(line.startswith("@@") for line in lines[1:])
    removed = [line[1:] for line in lines[1:] if line.startswith("-")]
    after = [line[1:] for line in lines[1:] if line[:1] in (" ", "+")]
    return removed, "\n".join(after)


def patched_function():
    """on_shell_locked_changed () as it is once 0168 is applied."""
    _removed, after = hunk()
    start = after.index("on_shell_locked_changed (PhoshPowerMenuManager *self")
    end = after.index("\n}\n", start) + 3
    return "static void\n" + after[start:end]


@pytest.fixture(scope="module")
def menu(tmp_path_factory):
    build = tmp_path_factory.mktemp("power-menu-locked")
    source = build / "harness.c"
    names = ", ".join(f'"{name}"' for name in ACTIONS)
    source.write_text(HARNESS.replace("@CODE@", patched_function()).replace("@NAMES@", names))
    program = compile_c(build / "harness", [source], pkgs=["gio-2.0"])

    def run(*states):
        r = subprocess.run([str(program), *states], capture_output=True, text=True, check=True)
        result = []
        for line in r.stdout.splitlines():
            state, *fields = line.split()
            result.append((state, {k: v == "1" for k, v in (f.split("=") for f in fields)}))
        return result
    return run


def test_power_off_and_restart_stay_on_while_locked(menu):
    (_, locked), = menu("locked")
    assert locked["poweroff"] and locked["restart"]


def test_the_rest_stays_off_on_the_lock_screen(menu):
    (_, locked), = menu("locked")
    # Lock has nothing to do there; Restart Phosh and Log Out stay for the owner alone
    assert not locked["screen-lock"]
    assert not locked["restart-shell"]
    assert not locked["logout"]
    # Emergency call, screenshot and suspend are not this function's business
    for name in ("emergency-call", "screenshot", "suspend"):
        assert locked[name]


def test_unlocking_turns_everything_on_again(menu):
    states = menu("locked", "unlocked", "locked", "unlocked")
    assert [state for state, _ in states] == ["locked", "unlocked", "locked", "unlocked"]
    for state, enabled in states:
        if state == "unlocked":
            assert all(enabled.values()), enabled
        else:
            assert enabled["poweroff"] and enabled["restart"] and not enabled["logout"]


def test_the_patch_removes_only_the_two_switches():
    removed, after = hunk()
    switches = [line for line in removed if "set_enabled" in line or "lookup_action" in line]
    assert re.findall(r'"([a-z-]+)"\);', "\n".join(switches)) == ["poweroff", "restart"]
    assert "TODO: Make them work on the lock screen too" in "\n".join(removed)
    assert '"poweroff"' not in after and '"restart")' not in after


def test_no_later_patch_turns_them_off_again():
    number = int(PATCH.name[:4])
    for patch in sorted(PHOSH.glob("[0-9][0-9][0-9][0-9]-*.patch")):
        if int(patch.name[:4]) <= number:
            continue
        added = "\n".join(line for line in patch.read_text().splitlines() if line.startswith("+"))
        assert '"poweroff"' not in added and '"restart")' not in added, patch.name


def test_the_pkgbuild_applies_it_last_with_its_checksum():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0167") + 1] == "0168"
    assert f"\t{PATCH.name}\n" in pkgbuild
