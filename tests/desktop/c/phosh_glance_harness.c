/*
 * Harness for glance.c of pocketarch-phosh 0182 and the functions of monitor.c it uses, both from
 * the prepared tree (see test_desktop_phosh_glance.py). The monitor is a plain GObject whose
 * compositor is set_mode () below: phoc on a panel with or without a low-power mode, which answers
 * from the main loop. What PhoshAod and the shell do about the flag file is done here as well. On
 * the system bus of the test (a private dbus-daemon with a fake plinius-wake):
 *
 *   stdin "version N", "dozes"   the protocol's version, a panel with a low-power mode
 *   stdin "allowed 0|1"          phosh_glance_set_allowed ()
 *   stdin "on", "off", "doze"    the power save mode the shell asks for
 *   stdin "deaf"                 the compositor answers nothing from here on
 *   stdin "notification"         phosh_glance_new_notification ()
 *   stdin "monitor", "none"      the built-in panel comes, goes
 *   stdin "flag"                 prints whether the always-on display's flag file is there
 *   stdin "drop", "quit"         the shell drops the glance; ends it
 *
 * stdout: "ready", "set <mode> flag=<0|1>" for each request, "is <mode>" for each report, "exit".
 */
#include <gio/gio.h>
#include <glib/gstdio.h>
#include <stdio.h>
#include <string.h>

#include "monitor/monitor.h"

G_DEFINE_TYPE (PhoshMonitor, phosh_monitor, G_TYPE_OBJECT)

static const char *const names[] = { "off", "on", "doze", "glance" };
static GParamSpec *power_mode_prop;
static char *flag;
static int version = 2;
static gboolean dozes, deaf;

static gboolean
flag_there (void)
{
  return g_file_test (flag, G_FILE_TEST_EXISTS);
}

static gboolean
report (gpointer data)
{
  PhoshMonitor *monitor = the_monitor;
  int mode = GPOINTER_TO_INT (data);

  monitor->power_mode = mode;
  printf ("is %s\n", names[mode]);
  g_object_notify_by_pspec (G_OBJECT (monitor), power_mode_prop);
  return G_SOURCE_REMOVE;
}

static void
zwlr_output_power_v1_set_mode (struct zwlr_output_power_v1 *power, int mode)
{
  int is = mode;

  printf ("set %s flag=%d\n", names[mode], flag_there ());
  if (mode == ZWLR_OUTPUT_POWER_V1_MODE_GLANCE)
    is = PHOSH_MONITOR_POWER_SAVE_MODE_DOZE;
  else if (mode == ZWLR_OUTPUT_POWER_V1_MODE_DOZE && !dozes)
    is = PHOSH_MONITOR_POWER_SAVE_MODE_OFF;
  if (!deaf && is != (int) the_monitor->power_mode)
    g_idle_add (report, GINT_TO_POINTER (is));
}

static int
zwlr_output_power_v1_get_version (struct zwlr_output_power_v1 *power)
{
  return version;
}

static gboolean
phosh_monitor_is_configured (PhoshMonitor *self)
{
  return TRUE;
}

#include "monitor-functions.c"
/* The time of a glance in ticks of the test */
#define g_timeout_add_seconds(s, f, d) g_timeout_add ((s) * GLANCE_TICK_MS, f, d)
#undef G_LOG_DOMAIN
#include "glance.c"

static void
get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_int (value, PHOSH_MONITOR (object)->power_mode);
}

static void
phosh_monitor_class_init (PhoshMonitorClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = get_property;
  power_mode_prop = g_param_spec_int ("power-mode", "", "", 0, 2, 0, G_PARAM_READABLE);
  g_object_class_install_property (G_OBJECT_CLASS (klass), 1, power_mode_prop);
}

static void
phosh_monitor_init (PhoshMonitor *self)
{
  self->power_mode = PHOSH_MONITOR_POWER_SAVE_MODE_ON;
  self->wlr_output_power = (struct zwlr_output_power_v1 *) self;
}

/* aod_show () and aod_hide (): PhoshAod makes the flag file and takes it away */
static void
aod (PhoshMonitor *monitor)
{
  static gboolean shown;

  if (monitor->power_mode == PHOSH_MONITOR_POWER_SAVE_MODE_DOZE) {
    shown = TRUE;
    g_file_set_contents (flag, "", 0, NULL);
  } else if (shown) {
    shown = FALSE;
    g_unlink (flag);
  }
}

static gboolean
on_stdin (GIOChannel *channel, GIOCondition condition, gpointer loop)
{
  static PhoshGlance *shell_glance;
  g_autofree char *line = NULL;
  gsize end;

  if (!shell_glance)
    shell_glance = phosh_glance_new ();
  if (g_io_channel_read_line (channel, &line, NULL, &end, NULL) != G_IO_STATUS_NORMAL) {
    g_main_loop_quit (loop);
    return G_SOURCE_REMOVE;
  }
  line[end] = '\0';

  if (g_str_has_prefix (line, "version ")) {
    version = atoi (line + 8);
  } else if (!strcmp (line, "dozes")) {
    dozes = TRUE;
  } else if (!strcmp (line, "deaf")) {
    deaf = TRUE;
  } else if (g_str_has_prefix (line, "allowed ")) {
    phosh_glance_set_allowed (shell_glance, atoi (line + 8));
  } else if (!strcmp (line, "on")) {
    phosh_monitor_set_power_save_mode (the_monitor, PHOSH_MONITOR_POWER_SAVE_MODE_ON);
  } else if (!strcmp (line, "off")) {
    phosh_monitor_set_power_save_mode (the_monitor, PHOSH_MONITOR_POWER_SAVE_MODE_OFF);
  } else if (!strcmp (line, "doze")) {
    phosh_monitor_set_power_save_mode (the_monitor, PHOSH_MONITOR_POWER_SAVE_MODE_DOZE);
  } else if (!strcmp (line, "notification")) {
    phosh_glance_new_notification (shell_glance);
  } else if (!strcmp (line, "monitor")) {
    phosh_glance_set_monitor (shell_glance, the_monitor);
    /* After the glance's own handler, as in the shell */
    g_signal_handlers_disconnect_by_func (the_monitor, aod, NULL);
    g_signal_connect (the_monitor, "notify::power-mode", G_CALLBACK (aod), NULL);
  } else if (!strcmp (line, "none")) {
    phosh_glance_set_monitor (shell_glance, NULL);
  } else if (!strcmp (line, "flag")) {
    printf ("flag %d\n", flag_there ());
  } else if (!strcmp (line, "drop") || !strcmp (line, "quit")) {
    g_clear_object (&shell_glance);
    if (!strcmp (line, "quit"))
      g_main_loop_quit (loop);
    else
      printf ("dropped\n");
  } else {
    g_error ("unknown command %s", line);
  }
  return G_SOURCE_CONTINUE;
}

int
main (void)
{
  g_autoptr (GMainLoop) loop = g_main_loop_new (NULL, FALSE);
  g_autoptr (GIOChannel) channel = g_io_channel_unix_new (0);

  setvbuf (stdout, NULL, _IOLBF, 0);
  flag = g_build_filename (g_get_user_runtime_dir (), "plinius-aod", NULL);
  the_monitor = g_object_new (PHOSH_TYPE_MONITOR, NULL);
  /* One command per main loop turn, so that what it leads to comes before the next */
  g_io_add_watch_full (channel, G_PRIORITY_LOW, G_IO_IN, on_stdin, loop, NULL);
  printf ("ready\n");
  g_main_loop_run (loop);
  g_assert_cmpint (G_OBJECT (the_monitor)->ref_count, ==, 1);
  printf ("exit\n");
  return 0;
}
