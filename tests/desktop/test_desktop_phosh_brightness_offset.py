# pocketarch-phosh 0195: where the user puts the slider with auto brightness on counts for the light
# it was set in, not forever. Set low once, the display stayed dark in any light from then on, after
# a restart too.
#
# brightness-manager.c and the light tracker from the prepared tree are compiled as they are into
# c/phosh_brightness_offset_harness.c, which has the light, the clock and the display switched by
# commands. 0196: the offset comes back only once while the display is on, and full brightness in
# sunlight is the panel's mode for it. 0199: a device tells how bright its panel is at which light. 49 lux are 0.40 to the tracker, 200 lux 0.55, 500 lux 0.85 and 3 lux 0.10.

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

HARNESS = Path(__file__).parent / "c/phosh_brightness_offset_harness.c"
MINUTE = 60

SHELL_PRIV = """#pragma once
#include <gtk/gtk.h>
#include "backlight.h"
#include "brightness-manager.h"
G_DECLARE_FINAL_TYPE (PhoshShell, phosh_shell, PHOSH, SHELL, GObject)
typedef PhoshShell PhoshAmbient;
typedef PhoshShell PhoshMonitorManager;
typedef struct { PhoshBacklight *backlight; } PhoshMonitor;
typedef enum { PHOSH_STATE_SETTINGS = 1 } PhoshShellStateFlags;
#define PHOSH_IS_MONITOR_MANAGER(m) ((m) != NULL)
PhoshShell *phosh_shell_get_default (void);
PhoshAmbient *phosh_shell_get_ambient (PhoshShell *self);
PhoshMonitorManager *phosh_shell_get_monitor_manager (PhoshShell *self);
PhoshMonitor *phosh_shell_get_primary_monitor (PhoshShell *self);
PhoshMonitor *phosh_shell_get_builtin_monitor (PhoshShell *self);
PhoshShellStateFlags phosh_shell_get_state (PhoshShell *self);
gboolean phosh_monitor_has_gamma (PhoshMonitor *self);
guint phosh_monitor_manager_get_night_light_temp (PhoshMonitorManager *self);
gboolean phosh_ambient_get_auto_brightness (PhoshAmbient *self);
double phosh_ambient_get_light_level (PhoshAmbient *self);
void phosh_shell_show_osd (PhoshShell *self, const char *c, const char *i, const char *l, double v, double m);
void phosh_shell_add_global_keyboard_action_entries (PhoshShell *self, const GActionEntry *e, int n, gpointer d);
void phosh_shell_remove_global_keyboard_action_entries (PhoshShell *self, GStrv names);
"""

BACKLIGHT = """#pragma once
#include <glib-object.h>
#define PHOSH_TYPE_BACKLIGHT (phosh_backlight_get_type ())
G_DECLARE_FINAL_TYPE (PhoshBacklight, phosh_backlight, PHOSH, BACKLIGHT, GObject)
const char *phosh_backlight_get_name (PhoshBacklight *self);
int phosh_backlight_get_levels (PhoshBacklight *self);
double phosh_backlight_get_relative (PhoshBacklight *self);
double phosh_backlight_get_relative_max (PhoshBacklight *self);
const char *phosh_backlight_get_auto_levels (PhoshBacklight *self);
void phosh_backlight_set_relative (PhoshBacklight *self, double value);
"""

# What gdbus-codegen makes of org.gnome.Shell.Brightness.xml, as far as brightness-manager.c uses it
BRIGHTNESS_DBUS = """#pragma once
#include <gio/gio.h>
#define PHOSH_DBUS_TYPE_BRIGHTNESS (phosh_dbus_brightness_get_type ())
G_DECLARE_INTERFACE (PhoshDBusBrightness, phosh_dbus_brightness, PHOSH_DBUS, BRIGHTNESS, GObject)
struct _PhoshDBusBrightnessInterface {
  GTypeInterface parent;
  gboolean (*handle_set_auto_brightness_target) (PhoshDBusBrightness *, GDBusMethodInvocation *, gdouble);
  gboolean (*handle_set_dimming) (PhoshDBusBrightness *, GDBusMethodInvocation *, gboolean);
  gboolean (*get_has_brightness_control) (PhoshDBusBrightness *);
};
typedef PhoshDBusBrightnessInterface PhoshDBusBrightnessIface;
typedef struct { GDBusInterfaceSkeleton parent; } PhoshDBusBrightnessSkeleton;
typedef struct { GDBusInterfaceSkeletonClass parent; } PhoshDBusBrightnessSkeletonClass;
#define PHOSH_DBUS_TYPE_BRIGHTNESS_SKELETON (phosh_dbus_brightness_skeleton_get_type ())
GType phosh_dbus_brightness_skeleton_get_type (void);
G_DEFINE_AUTOPTR_CLEANUP_FUNC (PhoshDBusBrightnessSkeleton, g_object_unref)
void phosh_dbus_brightness_complete_set_auto_brightness_target (PhoshDBusBrightness *, GDBusMethodInvocation *);
void phosh_dbus_brightness_complete_set_dimming (PhoshDBusBrightness *, GDBusMethodInvocation *);
void phosh_dbus_brightness_set_has_brightness_control (PhoshDBusBrightness *, gboolean);
"""

# The two schemas of other packages, as far as brightness-manager.c reads them
SCHEMAS = """<schemalist>
  <schema id="org.gnome.settings-daemon.plugins.power" path="/power/">
    <key name="idle-brightness" type="i"><default>30</default></key>
  </schema>
  <schema id="org.gnome.shell.keybindings" path="/keys/">
    <key name="screen-brightness-up" type="as"><default>[]</default></key>
    <key name="screen-brightness-down" type="as"><default>[]</default></key>
    <key name="screen-brightness-up-monitor" type="as"><default>[]</default></key>
    <key name="screen-brightness-down-monitor" type="as"><default>[]</default></key>
  </schema>
</schemalist>
"""


@pytest.fixture(scope="module")
def manager(tmp_path_factory):
    if shutil.which("glib-compile-schemas") is None:
        pytest.skip("no glib-compile-schemas")
    d = tmp_path_factory.mktemp("phosh-brightness-offset")
    try:
        r = run_prepare("pocketarch-phosh", d / "src")
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    tree = next((d / "src").rglob("phosh/src/brightness-manager.c")).parents[1]
    build = d / "build"
    build.mkdir()
    for name in ("brightness-manager.c", "brightness-manager.h", "auto-brightness.c", "auto-brightness.h",
                 "auto-brightness-bucket.c", "auto-brightness-bucket.h", "util.h"):
        (build / name).write_text((tree / "src" / name).read_text())
    (build / "phosh-config.h").write_text("")
    (build / "shell-priv.h").write_text(SHELL_PRIV)
    (build / "backlight.h").write_text(BACKLIGHT)
    (build / "phosh-brightness-dbus.h").write_text(BRIGHTNESS_DBUS)
    schemas = d / "schemas"
    schemas.mkdir()
    # Phosh's own from the tree; the rest of that file needs enums the build makes
    own = re.search(r'<schema id="mobi\.phosh\.shell\.brightness".*?</schema>',
                    (tree / "data/mobi.phosh.shell.gschema.xml").read_text(), re.S).group()
    (schemas / "test.gschema.xml").write_text(SCHEMAS.replace("</schemalist>", f"{own}</schemalist>"))
    subprocess.run(["glib-compile-schemas", "--strict", str(schemas)], check=True)
    program = compile_c(
        d / "brightness", [HARNESS, build / "auto-brightness.c", build / "auto-brightness-bucket.c"],
        flags=[f"-I{build}", f'-DBRIGHTNESS_MANAGER="{build}/brightness-manager.c"',
               "-Dg_timeout_add_seconds=fast_timeout_add_seconds",
               "-Dg_get_monotonic_time=fast_monotonic_time", "-lm"],
        pkgs=["gtk+-3.0"])

    def run(steps, **extra):
        """[(brightness, slider, stored offset)] after each step"""
        env = {**os.environ, "GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(schemas),
               "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent", "G_DEBUG": "fatal-criticals", **extra}
        r = subprocess.run([program, *steps.split()], capture_output=True, text=True, timeout=60, env=env)
        assert r.returncode == 0, r.stderr
        return [tuple(map(float, line.split())) for line in r.stdout.splitlines()]

    return run


SET_LOW = "lux=49 on slider=0.08"
LOW, AUTO = (0.08, 0.08, -0.32), (0.40, 0.40, 0.0)


def test_the_slider_counts_in_its_light(manager):
    assert manager(SET_LOW)[1:] == [AUTO, LOW]


def test_a_short_time_with_the_display_off_keeps_it(manager):
    assert manager(f"{SET_LOW} off pass={29 * MINUTE} on")[-1] == LOW


def test_a_long_time_with_the_display_off_ends_it(manager):
    assert manager(f"{SET_LOW} off pass={30 * MINUTE} on")[-1] == AUTO


def test_each_time_off_counts_on_its_own(manager):
    assert manager(f"{SET_LOW} off pass={20 * MINUTE} on off pass={20 * MINUTE} on")[-1] == LOW


def test_with_the_display_on_it_lasts(manager):
    assert manager(f"{SET_LOW} pass={600 * MINUTE} lux=48")[-1] == LOW


def test_a_start_of_phosh_ends_it(manager):
    assert manager(f"{SET_LOW} restart")[-1] == AUTO


def test_one_step_of_the_light_keeps_it(manager):
    assert manager(f"{SET_LOW} lux=200")[-1] == (0.23, 0.23, -0.32)


def test_one_step_darker_leaves_something(manager):
    """A fifth of the brightness was wanted, not none; more than the auto brightness is added whole"""
    assert manager(f"{SET_LOW} lux=12")[-1] == (0.05, 0.05, -0.32)
    assert manager("lux=49 on slider=0.60 lux=12")[-1] == (0.45, 0.45, 0.20)


def test_in_another_light_it_does_not_count(manager):
    assert manager(f"{SET_LOW} lux=500")[-1][:2] == (0.85, 0.85)
    assert manager("lux=500 on slider=1.0 lux=3")[-1][:2] == (0.10, 0.10)


def test_after_a_moment_in_another_light_it_is_back(manager):
    assert manager(f"{SET_LOW} lux=500 pass=59 lux=49")[-1] == LOW


def test_after_a_while_in_another_light_it_is_forgotten(manager):
    assert manager(f"{SET_LOW} lux=500 pass=60 lux=49")[-1] == AUTO
    assert manager(f"{SET_LOW} lux=500 pass=60 off lux=49 on")[-1] == AUTO


def test_the_dark_of_a_pocket_does_not_end_it(manager):
    """The first value after the display came on is taken at once"""
    pocket = f"{SET_LOW} off lux=0 pass=300 on"
    assert manager(pocket)[-1][0] == 0.10
    assert manager(f"{pocket} pass=5 lux=60")[-1] == LOW
    # Off again before the light was back, and on in the light
    assert manager(f"{pocket} pass=5 off pass=300 lux=60 on")[-1] == LOW


def test_the_slider_in_another_light_starts_anew(manager):
    steps = f"{SET_LOW} lux=500 pass=50 slider=0.60"
    assert manager(steps)[-1] == (0.60, 0.60, -0.25)
    assert manager(f"{steps} pass=50 lux=490")[-1] == (0.60, 0.60, -0.25)
    # The same offset as before, but for this light
    assert manager(f"{SET_LOW} lux=500 slider=0.53 pass=600 lux=490")[-1] == (0.53, 0.53, -0.32)


def test_a_value_written_from_elsewhere_counts(manager):
    assert manager("lux=49 on setting=0.2")[-1] == (0.60, 0.60, 0.20)
    assert manager("lux=49 on off setting=0.2 on")[-1] == (0.60, 0.60, 0.20)
    assert manager(f"{SET_LOW} setting=0")[-1] == AUTO


def test_night_light_does_not_end_it(manager):
    assert manager(f"{SET_LOW} night=3600")[-1] == (0.16, 0.16, -0.32)


def test_the_idle_dimming_comes_back_to_what_counts(manager):
    assert manager("lux=49 on slider=0.35 dim undim")[-2:] == [(0.30, 0.30, -0.05), (0.35, 0.35, -0.05)]
    # The light changed meanwhile
    assert manager("lux=500 on slider=0.60 dim lux=49 undim")[-1][:2] == (0.40, 0.40)


def test_without_auto_brightness_the_slider_leaves_no_offset(manager):
    assert manager("lux=49 slider=0.30")[-1] == (0.30, 0.30, 0.0)


def test_the_panels_own_light_does_not_make_it_go_up_and_down(manager):
    """Measured on the Edge 50 Ultra: set at 12 lux, the offset made full brightness at 46 lux, the
    sensor then read 192, without the offset 46 again, every 17 seconds"""
    steps = manager("lux=12 on slider=0.85 lux=51 lux=192 lux=46 lux=192 lux=46")
    assert [s[0] for s in steps[2:]] == [0.85, 1.00, 0.55, 1.00, 0.55, 0.40]
    assert steps[-1][2] == 0.0


def test_each_time_the_display_is_on_it_may_come_back(manager):
    once = "lux=500 pass=5 lux=49"
    assert manager(f"{SET_LOW} {once}")[-1] == LOW
    assert manager(f"{SET_LOW} {once} {once}")[-1] == AUTO
    assert manager(f"{SET_LOW} {once} off pass=60 on {once}")[-1] == LOW


SUN, SHADE = (1.10, 1.00, 0.0), (1.00, 1.00, 0.0)


def test_sunlight_takes_the_panels_mode_for_it(manager):
    assert manager("lux=1500 on lux=3000 lux=1200 lux=900", SUNLIGHT="1")[1:] == [SHADE, SUN, SUN, SHADE]
    # A panel without one
    assert manager("lux=3000 on")[-1] == SHADE


def test_the_slider_alone_never_gets_there(manager):
    assert manager("lux=49 on slider=1.0", SUNLIGHT="1")[-1][0] == 1.00
    assert manager("lux=3000 slider=1.0", SUNLIGHT="1")[-1][0] == 1.00


def test_the_slider_in_sunlight(manager):
    assert manager("lux=3000 on slider=0.8 slider=1.0", SUNLIGHT="1")[2:] == [(0.80, 0.80, -0.20), SUN]


def test_the_idle_dimming_in_sunlight(manager):
    assert [s[0] for s in manager("lux=3000 on dim undim", SUNLIGHT="1")[1:]] == [1.10, 0.30, 1.10]


def test_without_auto_brightness_the_sunlight_mode_ends(manager):
    assert manager("lux=3000 on off", SUNLIGHT="1")[-1] == SHADE
    assert manager("lux=3000 on dim off undim", SUNLIGHT="1")[-1] == SHADE


ULTRA = "0.20 0.50 0.58 0.65 0.75 0.85 1.00"


def test_a_panels_own_levels(manager):
    """Each of the seven, from the dark up and down again"""
    light = "lux=3 on lux=30 lux=80 lux=200 lux=350 lux=500 lux=900 lux=300 lux=100 lux=40 lux=10 lux=3"
    assert [s[0] for s in manager(light, LEVELS=ULTRA)[1:]] == [
        0.20, 0.50, 0.58, 0.65, 0.75, 0.85, 1.00, 0.85, 0.65, 0.58, 0.50, 0.20]


def test_sunlight_stays_above_a_panels_own_levels(manager):
    assert manager("lux=3000 on", LEVELS=ULTRA, SUNLIGHT="1")[-1] == SUN


def test_a_panels_own_levels_after_a_start(manager):
    """The light is in the bucket the tracker starts with: its first brightness is the panel's too"""
    assert manager("lux=200 on restart", LEVELS=ULTRA)[1:] == [(0.65, 0.65, 0.0)] * 2


def test_the_slider_counts_with_a_panels_own_levels(manager):
    assert manager("lux=49 on slider=0.40 lux=3", LEVELS=ULTRA)[2:] == [(0.40, 0.40, -0.18), (0.20, 0.20, -0.18)]


@pytest.mark.parametrize("bad", [
    "", "0.5", "0.20 0.50 0.58 0.65 0.75 0.85", f"{ULTRA} 1.00", "0.20 0.50 0.58 0.65 0.75 0.85 1.10",
    "0.50 0.20 0.58 0.65 0.75 0.85 1.00", "-0.1 0.50 0.58 0.65 0.75 0.85 1.00", "0.20 x 0.58 0.65 0.75 0.85 1.00",
    "0.20 0.50x 0.58 0.65 0.75 0.85 1.00", "0.20 nan 0.58 0.65 0.75 0.85 1.00"])
def test_levels_that_make_no_sense_are_ignored(manager, bad):
    assert manager("lux=49 on", LEVELS=bad)[-1] == AUTO
