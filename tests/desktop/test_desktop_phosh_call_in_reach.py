# pocketarch-phosh 0166: during a call the lock screen keeps the call in reach, so hanging up never
# needs the PIN. Back from the ear (the proximity fader goes), with the screen on again, when the
# lock screen is shown and when the keypad has been idle, it goes back to the call's page, wherever
# a cheek swiped it to. Without a call nothing changes: the default page as before.
#
# show_call (), keypad_check_idle (), on_show () and phosh_lockscreen_show_call () of lockscreen.c,
# phosh_lockscreen_manager_show_call () of lockscreen-manager.c and on_proximity_fader_changed ()
# and on_builtin_monitor_power_mode_changed () of shell.c, all from the prepared tree, are compiled
# for the host against GLib with small stand-ins for the calls manager, the carousel and the deck.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0166-lockscreen-*.patch"))

HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <string.h>

typedef enum {
  PHOSH_LOCKSCREEN_PAGE_INFO,
  PHOSH_LOCKSCREEN_PAGE_EXTRA,
  PHOSH_LOCKSCREEN_PAGE_UNLOCK,
} PhoshLockscreenPage;
static const char *page_names[] = { "info", "extra", "unlock" };

typedef struct { const char *name; } GtkWidget;
typedef struct { GtkWidget *visible; } HdyDeck;
#define GTK_WIDGET(w) ((GtkWidget *) (w))
static void hdy_deck_set_visible_child (HdyDeck *deck, GtkWidget *w) { deck->visible = w; }

typedef struct { const char *active; } PhoshCallsManager;
static const char *
phosh_calls_manager_get_active_call_handle (PhoshCallsManager *m)
{
  return m->active;
}

typedef struct { int dummy; } PhoshLockscreen;
typedef struct {
  PhoshCallsManager   *calls_manager;
  char                *active;
  HdyDeck             *deck;
  GtkWidget           *box_call_display;
  GtkWidget           *box_info;
  PhoshLockscreenPage  default_page;
  gpointer             auth;
  gint64               last_input;
  guint                idle_timer;
  PhoshLockscreenPage  page;
  int                  updates;
} PhoshLockscreenPrivate;
static PhoshLockscreenPrivate the_priv;
#define phosh_lockscreen_get_instance_private(s) (&the_priv)
#define PHOSH_IS_LOCKSCREEN(o) ((o) != NULL)
#define LOCKSCREEN_IDLE_SECONDS 5

static void
phosh_lockscreen_set_page (PhoshLockscreen *self, PhoshLockscreenPage page)
{
  the_priv.page = page;
}

/* As the real one: the call goes into the call display */
static void
update_active_call (PhoshLockscreen *self, const char *path)
{
  g_free (the_priv.active);
  the_priv.active = g_strdup (path);
  the_priv.updates++;
}

typedef struct { PhoshLockscreen *lockscreen; } PhoshLockscreenManager;
#define PHOSH_IS_LOCKSCREEN_MANAGER(o) ((o) != NULL)

typedef enum {
  PHOSH_MONITOR_POWER_SAVE_MODE_ON,
  PHOSH_MONITOR_POWER_SAVE_MODE_DOZE,
  PHOSH_MONITOR_POWER_SAVE_MODE_OFF,
} PhoshMonitorPowerSaveMode;
typedef struct { PhoshMonitorPowerSaveMode mode; } PhoshMonitor;
#define g_object_get(m, prop, out, end) (*(out) = ((PhoshMonitor *) (m))->mode)

typedef struct { gboolean fader; } PhoshProximity;
static gboolean phosh_proximity_has_fader (PhoshProximity *p) { return p->fader; }

typedef struct { int dummy; } PhoshShell;
typedef struct {
  PhoshProximity         *proximity;
  PhoshLockscreenManager *lockscreen_manager;
  gpointer                aod;
  int                     layer_updates;
} PhoshShellPrivate;
static PhoshShellPrivate the_shell;
#define phosh_shell_get_instance_private(s) (&the_shell)
static void update_top_level_layer (PhoshShell *self) { the_shell.layer_updates++; }
static void aod_show (PhoshShell *self, PhoshMonitor *m) { the_shell.aod = self; }
static void aod_hide (PhoshShell *self) { the_shell.aod = NULL; }

gboolean phosh_lockscreen_show_call (PhoshLockscreen *self);

@CODE@

static void
print (const char *step)
{
  printf ("%s: page=%s deck=%s display=%s updates=%d\n", step, page_names[the_priv.page],
          the_priv.deck->visible->name, the_priv.active ? the_priv.active : "-",
          the_priv.updates);
}

int
main (int argc, char **argv)
{
  PhoshLockscreen lockscreen;
  PhoshCallsManager calls = { NULL };
  GtkWidget info = { "info" }, call = { "call" };
  HdyDeck deck = { &info };
  PhoshProximity proximity = { FALSE };
  PhoshLockscreenManager manager = { &lockscreen };
  PhoshShell shell;
  PhoshMonitor monitor = { PHOSH_MONITOR_POWER_SAVE_MODE_ON };

  the_priv.calls_manager = &calls;
  the_priv.deck = &deck;
  the_priv.box_call_display = &call;
  the_priv.box_info = &info;
  the_priv.default_page = PHOSH_LOCKSCREEN_PAGE_INFO;
  the_shell.proximity = &proximity;
  the_shell.lockscreen_manager = &manager;

  for (int i = 1; i < argc; i++) {
    const char *a = argv[i];

    if (g_str_has_prefix (a, "call=")) {
      calls.active = a + 5;
    } else if (g_str_equal (a, "hangup")) {
      calls.active = NULL;
    } else if (g_str_equal (a, "known")) {
      /* The display has the call already, as after call-added */
      the_priv.active = g_strdup (calls.active);
    } else if (g_str_equal (a, "swipe-unlock")) {
      the_priv.page = PHOSH_LOCKSCREEN_PAGE_UNLOCK;
    } else if (g_str_equal (a, "swipe-info")) {
      deck.visible = &info;
    } else if (g_str_equal (a, "default-unlock")) {
      the_priv.default_page = PHOSH_LOCKSCREEN_PAGE_UNLOCK;
    } else if (g_str_equal (a, "unlocked")) {
      manager.lockscreen = NULL;
    } else if (g_str_equal (a, "near")) {
      proximity.fader = TRUE;
      on_proximity_fader_changed (&shell);
    } else if (g_str_equal (a, "far")) {
      proximity.fader = FALSE;
      on_proximity_fader_changed (&shell);
    } else if (g_str_has_prefix (a, "power=")) {
      monitor.mode = g_str_equal (a + 6, "on") ? PHOSH_MONITOR_POWER_SAVE_MODE_ON :
                     g_str_equal (a + 6, "doze") ? PHOSH_MONITOR_POWER_SAVE_MODE_DOZE :
                     PHOSH_MONITOR_POWER_SAVE_MODE_OFF;
      on_builtin_monitor_power_mode_changed (&shell, NULL, &monitor);
    } else if (g_str_equal (a, "show")) {
      on_show (&lockscreen, NULL);
    } else if (g_str_has_prefix (a, "idle")) {
      gboolean more;

      the_priv.auth = g_str_equal (a, "idle-auth") ? &lockscreen : NULL;
      the_priv.last_input = g_get_monotonic_time () - 6 * G_USEC_PER_SEC;
      the_priv.idle_timer = 3;
      more = keypad_check_idle (&lockscreen);
      printf ("more=%d timer=%u ", more, the_priv.idle_timer);
    } else if (g_str_equal (a, "api")) {
      printf ("shown=%d ", phosh_lockscreen_show_call (&lockscreen));
    } else {
      g_error ("unknown step %s", a);
    }
    print (a);
  }
  return 0;
}
"""


def test_pkgbuild_applies_the_patch_after_the_call_buttons():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0165") + 1] == "0166"
    assert PATCH.name in pkgbuild


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-call-in-reach")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def function(code, name):
    """A function of code, from its type line to its end"""
    m = re.search(rf"^((?:static )?[A-Za-z]+)\n{name} \(", code, re.M)
    assert m, name
    return code[m.start():code.index("\n}\n", m.start()) + 3]


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    lockscreen = (phosh / "src/lockscreen.c").read_text()
    manager = (phosh / "src/lockscreen-manager.c").read_text()
    shell = (phosh / "src/shell.c").read_text()
    code = "".join([function(lockscreen, n) for n in ("show_call", "keypad_check_idle", "on_show",
                                                      "phosh_lockscreen_show_call")] +
                   [function(manager, "phosh_lockscreen_manager_show_call")] +
                   [function(shell, n) for n in ("on_proximity_fader_changed",
                                                 "on_builtin_monitor_power_mode_changed")])
    d = tmp_path_factory.mktemp("call-in-reach")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"])


def states(harness, *steps):
    r = subprocess.run([str(harness), *steps], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_back_from_the_ear_the_call_shows_wherever_the_cheek_swiped(harness):
    out = states(harness, "call=/c/1", "known", "near", "swipe-unlock", "swipe-info", "far")
    # Near the ear the fader only covers the screen
    assert out[2] == "near: page=info deck=info display=/c/1 updates=0"
    assert out[-1] == "far: page=info deck=call display=/c/1 updates=0"


def test_the_screen_on_again_shows_the_call(harness):
    out = states(harness, "call=/c/1", "known", "swipe-unlock", "power=off", "power=on")
    assert out[3] == "power=off: page=unlock deck=info display=/c/1 updates=0"
    assert out[4] == "power=on: page=info deck=call display=/c/1 updates=0"


def test_the_always_on_display_still_comes_and_goes(harness):
    out = states(harness, "power=doze", "power=on")
    assert out == ["power=doze: page=info deck=info display=- updates=0",
                   "power=on: page=info deck=info display=- updates=0"]


def test_shown_during_a_call_the_lock_screen_opens_on_it(harness):
    """Locked while the call ran: the display gets the call, the deck shows it"""
    out = states(harness, "default-unlock", "call=/c/2", "show")
    assert out[-1] == "show: page=info deck=call display=/c/2 updates=1"


def test_an_idle_keypad_goes_back_to_the_call(harness):
    out = states(harness, "call=/c/1", "known", "swipe-unlock", "swipe-info", "idle")
    assert out[-1] == "more=0 timer=0 idle: page=info deck=call display=/c/1 updates=0"


def test_while_the_pin_is_checked_the_keypad_stays(harness):
    out = states(harness, "call=/c/1", "known", "swipe-unlock", "idle-auth")
    assert out[-1] == "more=1 timer=3 idle-auth: page=unlock deck=info display=/c/1 updates=0"


def test_without_a_call_everything_is_as_before(harness):
    out = states(harness, "default-unlock", "swipe-info", "show", "far", "power=on", "idle", "api")
    assert out[2] == "show: page=unlock deck=info display=- updates=0"
    assert out[3] == "far: page=unlock deck=info display=- updates=0"
    assert out[4] == "power=on: page=unlock deck=info display=- updates=0"
    assert out[5] == "more=0 timer=0 idle: page=unlock deck=info display=- updates=0"
    assert out[6] == "shown=0 api: page=unlock deck=info display=- updates=0"


def test_after_hanging_up_the_default_page_comes_back(harness):
    out = states(harness, "default-unlock", "call=/c/1", "show", "hangup", "show")
    assert out[2] == "show: page=info deck=call display=/c/1 updates=1"
    assert out[-1] == "show: page=unlock deck=call display=/c/1 updates=1"


def test_a_second_call_takes_the_display_over(harness):
    out = states(harness, "call=/c/1", "known", "call=/c/2", "far")
    assert out[-1] == "far: page=info deck=call display=/c/2 updates=1"


def test_unlocked_nothing_is_shown(harness):
    out = states(harness, "call=/c/1", "unlocked", "far", "power=on")
    assert out[-1] == "power=on: page=info deck=info display=- updates=0"


def test_a_lock_screen_made_during_a_call_opens_on_it(phosh):
    """constructed (): the call into the display and the deck to the call's page"""
    code = (phosh / "src/lockscreen.c").read_text()
    m = re.search(r"  active = phosh_calls_manager_get_active_call_handle \(priv->calls_manager\);\n"
                  r"  if \(active\) \{\n(.*?)\n  \}\n", code, re.S)
    assert m, "the active call in constructed ()"
    body = m.group(1)
    assert "update_active_call (self, active);" in body
    assert "hdy_deck_set_visible_child (priv->deck, GTK_WIDGET (priv->box_call_display));" in body


def test_the_shell_and_the_manager_know_the_new_call():
    """Declared in the headers the shell and the manager include"""
    patch = PATCH.read_text()
    assert "+gboolean            phosh_lockscreen_show_call        (PhoshLockscreen *self);" in patch
    assert "+gboolean                phosh_lockscreen_manager_show_call (PhoshLockscreenManager *self);" in patch
