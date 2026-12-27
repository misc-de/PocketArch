/*
 * plinius_end_closed_android_app of pocketarch-phosh 0184 as it is, over a list of windows:
 *   harness APP_ID...   the first window is the one swiped away; prints what is ended
 * An app id "(null)" is a window without one.
 */

#include <gio/gio.h>
#include <stdio.h>

typedef struct { const char *app_id; } PhoshToplevel;
typedef struct { PhoshToplevel *windows; guint n; } PhoshToplevelManager;
typedef PhoshToplevelManager PhoshShell;

static PhoshShell shell;

static PhoshShell *phosh_shell_get_default (void) { return &shell; }
static PhoshToplevelManager *phosh_shell_get_toplevel_manager (PhoshShell *self) { return self; }
static guint phosh_toplevel_manager_get_num_toplevels (PhoshToplevelManager *self) { return self->n; }
static PhoshToplevel *phosh_toplevel_manager_get_toplevel (PhoshToplevelManager *self, guint i) { return &self->windows[i]; }
static const char *phosh_toplevel_get_app_id (PhoshToplevel *self) { return self->app_id; }

/* The real one is tested in phosh_force_quit_harness.c */
static char *
phosh_plinius_force_quit_android_package (const char *app_id)
{
  return app_id && g_str_has_prefix (app_id, "waydroid.") ? g_strdup (app_id + strlen ("waydroid.")) : NULL;
}

static gboolean
phosh_plinius_force_quit_android_closed (const char *package, GError **error)
{
  if (g_str_equal (package, "com.example.broken")) {
    g_set_error (error, G_IO_ERROR, G_IO_ERROR_NOT_FOUND, "no helper");
    return FALSE;
  }
  printf ("%s\n", package);
  return TRUE;
}

#include CLOSED_SOURCE

int
main (int argc, char **argv)
{
  g_autofree PhoshToplevel *windows = g_new0 (PhoshToplevel, argc);

  for (int i = 1; i < argc; i++)
    windows[i - 1].app_id = g_str_equal (argv[i], "(null)") ? NULL : argv[i];
  shell.windows = windows;
  shell.n = argc - 1;
  plinius_end_closed_android_app (&windows[0]);
  return 0;
}
