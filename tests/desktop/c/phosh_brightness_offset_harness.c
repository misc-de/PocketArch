/*
 * Phosh's brightness-manager.c as built (included below), with its light tracker, and stand-ins for
 * the shell, the ambient light sensor and the backlight. Timers and transitions run fast; the clock
 * the offset ends by (CLOCK_BOOTTIME) only moves with "pass".
 *
 * Commands as arguments: lux=LEVEL (the light, passed on while auto brightness is on), on, off (auto
 * brightness; off is also a dark display), slider=VALUE, pass=SECONDS, setting=VALUE (someone else
 * writes the offset), night=KELVIN, dim, undim (idle), restart (a new manager, as after a start of
 * Phosh). After each, once all is settled, a line "BRIGHTNESS SLIDER SETTING".
 */
#include <time.h>

static int fake_clock_gettime (clockid_t id, struct timespec *ts);
#define clock_gettime fake_clock_gettime
#include BRIGHTNESS_MANAGER
#undef clock_gettime
#undef g_get_monotonic_time

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static gint64 boot = 1000;

static int
fake_clock_gettime (clockid_t id, struct timespec *ts)
{
  g_assert_cmpint (id, ==, CLOCK_BOOTTIME);
  ts->tv_sec = boot;
  ts->tv_nsec = 0;
  return 0;
}

/* GLib's header declared it by the other name */
gint64 g_get_monotonic_time (void);

gint64
fast_monotonic_time (void)
{
  return g_get_monotonic_time () * 20;
}

#undef g_timeout_add_seconds
guint
fast_timeout_add_seconds (guint seconds, GSourceFunc func, gpointer data)
{
  return g_timeout_add (seconds * 5, func, data);
}

/* ---- The D-Bus interface, never on a bus here ---- */

G_DEFINE_INTERFACE (PhoshDBusBrightness, phosh_dbus_brightness, G_TYPE_OBJECT)
static void phosh_dbus_brightness_default_init (PhoshDBusBrightnessInterface *iface) {}
static void on_iface (PhoshDBusBrightnessInterface *iface) {}
G_DEFINE_TYPE_WITH_CODE (PhoshDBusBrightnessSkeleton, phosh_dbus_brightness_skeleton,
                         G_TYPE_DBUS_INTERFACE_SKELETON,
                         G_IMPLEMENT_INTERFACE (PHOSH_DBUS_TYPE_BRIGHTNESS, on_iface))
static void phosh_dbus_brightness_skeleton_class_init (PhoshDBusBrightnessSkeletonClass *klass) {}
static void phosh_dbus_brightness_skeleton_init (PhoshDBusBrightnessSkeleton *self) {}
void phosh_dbus_brightness_complete_set_auto_brightness_target (PhoshDBusBrightness *b, GDBusMethodInvocation *i) {}
void phosh_dbus_brightness_complete_set_dimming (PhoshDBusBrightness *b, GDBusMethodInvocation *i) {}
void phosh_dbus_brightness_set_has_brightness_control (PhoshDBusBrightness *b, gboolean has) {}

/* ---- Backlight ---- */

struct _PhoshBacklight { GObject parent; double value; };
G_DEFINE_TYPE (PhoshBacklight, phosh_backlight, G_TYPE_OBJECT)

static void
backlight_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_double (value, PHOSH_BACKLIGHT (object)->value);
}

static void
phosh_backlight_class_init (PhoshBacklightClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = backlight_get_property;
  g_object_class_install_property (G_OBJECT_CLASS (klass), 1,
                                   g_param_spec_double ("brightness", "", "", 0, 2, 0, G_PARAM_READABLE));
}

static void phosh_backlight_init (PhoshBacklight *self) { self->value = 0.5; }
const char *phosh_backlight_get_name (PhoshBacklight *self) { return "fake"; }
int phosh_backlight_get_levels (PhoshBacklight *self) { return 100; }
double phosh_backlight_get_relative (PhoshBacklight *self) { return self->value; }
/* As a device's udev rule has them */
const char *phosh_backlight_get_auto_levels (PhoshBacklight *self) { return g_getenv ("LEVELS"); }

/* As the Edge 50 Ultra's with SUNLIGHT set: a mode for sunlight above 1.0 */
double
phosh_backlight_get_relative_max (PhoshBacklight *self)
{
  return g_getenv ("SUNLIGHT") ? 1.1 : 1.0;
}

void
phosh_backlight_set_relative (PhoshBacklight *self, double value)
{
  g_assert_cmpfloat (value, <=, phosh_backlight_get_relative_max (self));
  self->value = value;
  g_object_notify (G_OBJECT (self), "brightness");
}

/* ---- Ambient light sensor, shell and monitor manager: one object with all their properties ---- */

struct _PhoshShell { GObject parent; gboolean enabled; double lux; guint temp; };
G_DEFINE_TYPE (PhoshShell, phosh_shell, G_TYPE_OBJECT)
enum { ENABLED = 1, LUX, SENSOR, TEMP, PRIMARY };

static PhoshShell *shell;
static PhoshMonitor monitor;

static void
shell_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  if (id == SENSOR)
    g_value_set_boolean (value, TRUE);
}

static void
phosh_shell_class_init (PhoshShellClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->get_property = shell_get_property;
  g_object_class_install_property (object_class, ENABLED, g_param_spec_boolean (
    "auto-brightness-enabled", "", "", FALSE, G_PARAM_READABLE));
  g_object_class_install_property (object_class, LUX, g_param_spec_double (
    "light-level", "", "", 0, G_MAXDOUBLE, 0, G_PARAM_READABLE));
  g_object_class_install_property (object_class, SENSOR, g_param_spec_boolean (
    "has-sensor", "", "", FALSE, G_PARAM_READABLE));
  g_object_class_install_property (object_class, TEMP, g_param_spec_uint (
    "night-light-temp", "", "", 0, G_MAXUINT, 0, G_PARAM_READABLE));
  g_object_class_install_property (object_class, PRIMARY, g_param_spec_pointer (
    "primary-monitor", "", "", G_PARAM_READABLE));
}

static void phosh_shell_init (PhoshShell *self) { self->temp = 6500; }
PhoshShell *phosh_shell_get_default (void) { return shell; }
PhoshAmbient *phosh_shell_get_ambient (PhoshShell *self) { return self; }
PhoshMonitorManager *phosh_shell_get_monitor_manager (PhoshShell *self) { return self; }
PhoshMonitor *phosh_shell_get_primary_monitor (PhoshShell *self) { return &monitor; }
PhoshMonitor *phosh_shell_get_builtin_monitor (PhoshShell *self) { return &monitor; }
PhoshShellStateFlags phosh_shell_get_state (PhoshShell *self) { return 0; }
gboolean phosh_monitor_has_gamma (PhoshMonitor *self) { return TRUE; }
guint phosh_monitor_manager_get_night_light_temp (PhoshMonitorManager *self) { return self->temp; }
gboolean phosh_ambient_get_auto_brightness (PhoshAmbient *self) { return self->enabled; }
double phosh_ambient_get_light_level (PhoshAmbient *self) { return self->lux; }
void phosh_shell_show_osd (PhoshShell *self, const char *c, const char *i, const char *l, double v, double m) {}
void phosh_shell_add_global_keyboard_action_entries (PhoshShell *self, const GActionEntry *e, int n, gpointer d) {}
void phosh_shell_remove_global_keyboard_action_entries (PhoshShell *self, GStrv names) {}

/* ---- */

static gboolean on_quiet (gpointer data) { *(gboolean *)data = TRUE; return G_SOURCE_REMOVE; }

static void
settle (PhoshBrightnessManager *self)
{
  gboolean quiet = FALSE;

  /* Longer than the tracker waits */
  g_timeout_add (80, on_quiet, &quiet);
  while (!quiet || self->transition.id)
    g_main_context_iteration (NULL, TRUE);
}

static PhoshBrightnessManager *
new_manager (void)
{
  PhoshBrightnessManager *self = phosh_brightness_manager_new ();

  /* The monitor manager tells its temperature after the start */
  g_object_notify (G_OBJECT (shell), "night-light-temp");
  return self;
}

int
main (int argc, char *argv[])
{
  PhoshBrightnessManager *self;
  g_autoptr (GSettings) other = g_settings_new (BRIGHTNESS_SCHEMA_ID);

  shell = g_object_new (phosh_shell_get_type (), NULL);
  monitor.backlight = g_object_new (PHOSH_TYPE_BACKLIGHT, NULL);
  self = new_manager ();

  for (int i = 1; i < argc; i++) {
    const char *arg = strchr (argv[i], '=');
    double value = arg ? g_ascii_strtod (arg + 1, NULL) : 0;

    if (g_str_has_prefix (argv[i], "lux=")) {
      shell->lux = value;
      g_object_notify (G_OBJECT (shell), "light-level");
    } else if (g_str_equal (argv[i], "on")) {
      shell->enabled = TRUE;
      g_object_notify (G_OBJECT (shell), "auto-brightness-enabled");
      g_object_notify (G_OBJECT (shell), "light-level");
    } else if (g_str_equal (argv[i], "off")) {
      shell->enabled = FALSE;
      g_object_notify (G_OBJECT (shell), "auto-brightness-enabled");
    } else if (g_str_has_prefix (argv[i], "slider=")) {
      gtk_adjustment_set_value (phosh_brightness_manager_get_adjustment (self), value);
    } else if (g_str_has_prefix (argv[i], "pass=")) {
      boot += value;
    } else if (g_str_has_prefix (argv[i], "setting=")) {
      g_settings_set_double (other, BRIGHTNESS_KEY_AUTO_BRIGHTNESS_OFFSET, value);
    } else if (g_str_has_prefix (argv[i], "night=")) {
      shell->temp = value;
      g_object_notify (G_OBJECT (shell), "night-light-temp");
    } else if (g_str_equal (argv[i], "dim") || g_str_equal (argv[i], "undim")) {
      /* The handler of the D-Bus method */
      phosh_brightness_manager_handle_set_dimming (PHOSH_DBUS_BRIGHTNESS (self), NULL,
                                                   g_str_equal (argv[i], "dim"));
    } else if (g_str_equal (argv[i], "restart")) {
      g_object_run_dispose (G_OBJECT (self));
      g_object_unref (self);
      self = new_manager ();
      g_object_notify (G_OBJECT (shell), "auto-brightness-enabled");
      g_object_notify (G_OBJECT (shell), "light-level");
    } else {
      g_error ("Unknown command %s", argv[i]);
    }
    settle (self);
    printf ("%.2f %.2f %.2f\n", monitor.backlight->value,
            phosh_brightness_manager_get_value (self),
            g_settings_get_double (other, BRIGHTNESS_KEY_AUTO_BRIGHTNESS_OFFSET));
  }
  return 0;
}
