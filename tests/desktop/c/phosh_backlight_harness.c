/*
 * Phosh's backlight.c as built, with a backend that stands in for logind and sysfs: a write reaches
 * the hardware and is answered only when the test says so, and so is the kernel's change event,
 * whose handler reads the level the hardware has then (as backlight-sysfs.c does).
 *
 * Commands as arguments: set=LEVEL (Phosh wants this level), write (the hardware takes the oldest
 * write), reply (its answer arrives), fail (an error arrives), event (a change event is handled),
 * extern=LEVEL (someone else sets the hardware), normal=MIN-MAX (as the device's udev rule has it; the
 * brightness is a curve then), slider=VALUE (a relative brightness), show (prints "HARDWARE RELATIVE
 * RELATIVE_MAX" once all is written). Prints "HARDWARE WANTED" after the last.
 */
#include <gio/gio.h>

#include "backlight-priv.h"
#include "shell-priv.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { PhoshBacklight parent; } Fake;
typedef struct { PhoshBacklightClass parent_class; } FakeClass;
G_DEFINE_TYPE (Fake, fake, PHOSH_TYPE_BACKLIGHT)

static int hardware = 646;
static GTask *task;
static gboolean written;

PhoshShellDebugFlags
phosh_shell_get_debug_flags (void)
{
  return 0;
}

static void
fake_set_level (PhoshBacklight *self, int level, GCancellable *cancel, GAsyncReadyCallback cb, gpointer data)
{
  g_assert_null (task);
  task = g_task_new (self, cancel, cb, data);
  g_task_set_task_data (task, GINT_TO_POINTER (level), NULL);
  written = FALSE;
}

static int
fake_set_level_finish (PhoshBacklight *self, GAsyncResult *res, GError **err)
{
  return g_task_propagate_int (G_TASK (res), err);
}

static void
fake_class_init (FakeClass *klass)
{
  PHOSH_BACKLIGHT_CLASS (klass)->set_level = fake_set_level;
  PHOSH_BACKLIGHT_CLASS (klass)->set_level_finish = fake_set_level_finish;
}

static void
fake_init (Fake *self)
{
}

static void
do_write (void)
{
  if (task && !written)
    hardware = GPOINTER_TO_INT (g_task_get_task_data (task));
  written = TRUE;
}

static void
do_reply (gboolean ok)
{
  GTask *done = g_steal_pointer (&task);

  g_assert_nonnull (done);
  if (ok)
    g_task_return_int (done, GPOINTER_TO_INT (g_task_get_task_data (done)));
  else
    g_task_return_new_error (done, G_IO_ERROR, G_IO_ERROR_FAILED, "no");
  g_object_unref (done);
  while (g_main_context_iteration (NULL, FALSE));
}

static void
flush (void)
{
  while (task) {
    do_write ();
    do_reply (TRUE);
  }
}

int
main (int argc, char **argv)
{
  PhoshBacklight *self = g_object_new (fake_get_type (), NULL);
  int min, max = 16248;

  min = max / 100;
  phosh_backlight_set_name (self, "DSI-1");
  phosh_backlight_set_range (self, min, max,
                             g_getenv ("SCALE_UNKNOWN") ? PHOSH_BACKLIGHT_SCALE_UNKNOWN
                                                        : PHOSH_BACKLIGHT_SCALE_NON_LINEAR);
  phosh_backlight_backend_update_level (self, hardware);

  for (int i = 1; i < argc; i++) {
    if (g_str_has_prefix (argv[i], "set="))
      phosh_backlight_set_brightness (self, atoi (argv[i] + 4));
    else if (g_str_has_prefix (argv[i], "extern="))
      hardware = atoi (argv[i] + 7);
    else if (!strcmp (argv[i], "write"))
      do_write ();
    else if (!strcmp (argv[i], "reply") || !strcmp (argv[i], "fail"))
      do_reply (argv[i][0] == 'r');
    else if (!strcmp (argv[i], "event"))
      phosh_backlight_backend_update_level (self, hardware);
    else if (sscanf (argv[i], "normal=%d-%d", &min, &max) == 2)
      phosh_backlight_set_normal_range (self, min, max);
    else if (g_str_has_prefix (argv[i], "slider="))
      phosh_backlight_set_relative (self, g_str_equal (argv[i] + 7, "max")
                                          ? phosh_backlight_get_relative_max (self)
                                          : g_ascii_strtod (argv[i] + 7, NULL));
    else if (!strcmp (argv[i], "show")) {
      flush ();
      printf ("%d %.3f %.3f\n", hardware, phosh_backlight_get_relative (self),
              phosh_backlight_get_relative_max (self));
    } else
      g_error ("%s?", argv[i]);
  }
  /* Whatever is still queued goes out */
  flush ();
  printf ("%d %d\n", hardware, phosh_backlight_get_brightness (self));
  return 0;
}
