/*
 * Harness for Phosh's end-session-dialog.c, taken from the prepared tree of pocketarch-phosh as it
 * is (see test_desktop_phosh_end_session_locked.py), with its real template. Stand-ins: the
 * shell, which is only its "locked" property, and the system modal dialog, a GtkWindow with the
 * two child types the template uses. The inhibitors are a fake gnome-session on the test's bus.
 *
 * argv: ACTION (the number gnome-session passes), TIMEOUT, "locked" or "unlocked", then steps:
 *   PATH       "/..." adds an inhibitor's path, before the dialog opens
 *   settle     lets the main loop run for a moment, so that the inhibitors are asked
 *   lock, unlock
 *   show       a line per label and button a person can see: "text WORDS", "button WORDS on|off"
 *   confirm    a tap on the button that is not Cancel; one that is greyed out takes none
 *   run        lets the countdown run out
 * The dialog's end is the line "closed confirmed" or "closed canceled".
 */
#include <gtk/gtk.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "end-session-dialog.h"
#include "shell.h"
#include "util.h"

/* ---- the shell ---------------------------------------------------------------------------- */

struct _PhoshShell {
  GObject  parent;
  gboolean locked;
};
G_DEFINE_TYPE (PhoshShell, phosh_shell, G_TYPE_OBJECT)

static PhoshShell *shell;

static void
shell_set_property (GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
  ((PhoshShell *)object)->locked = g_value_get_boolean (value);
}

static void
shell_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_boolean (value, ((PhoshShell *)object)->locked);
}

static void
phosh_shell_class_init (PhoshShellClass *klass)
{
  G_OBJECT_CLASS (klass)->set_property = shell_set_property;
  G_OBJECT_CLASS (klass)->get_property = shell_get_property;
  g_object_class_install_property (G_OBJECT_CLASS (klass), 1,
                                   g_param_spec_boolean ("locked", "", "", FALSE, G_PARAM_READWRITE));
}

static void
phosh_shell_init (PhoshShell *self)
{
}

PhoshShell *
phosh_shell_get_default (void)
{
  return shell;
}

gboolean
phosh_shell_get_locked (PhoshShell *self)
{
  g_assert (self == shell);
  return self->locked;
}

/* ---- the system modal dialog --------------------------------------------------------------- */

static void
dialog_add_child (GtkBuildable *buildable, GtkBuilder *builder, GObject *child, const char *type)
{
  GtkWidget *box = gtk_bin_get_child (GTK_BIN (buildable));

  if (box == NULL) {
    box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
    gtk_widget_set_visible (box, TRUE);
    gtk_container_add (GTK_CONTAINER (buildable), box);
  }
  g_assert (g_str_equal (type, "phosh-dialog-content") || g_str_equal (type, "phosh-dialog-button"));
  gtk_container_add (GTK_CONTAINER (box), GTK_WIDGET (child));
}

static void
dialog_buildable_init (GtkBuildableIface *iface)
{
  iface->add_child = dialog_add_child;
}

G_DEFINE_TYPE_WITH_CODE (PhoshSystemModalDialog, phosh_system_modal_dialog, GTK_TYPE_WINDOW,
                         G_IMPLEMENT_INTERFACE (GTK_TYPE_BUILDABLE, dialog_buildable_init))

static void
phosh_system_modal_dialog_class_init (PhoshSystemModalDialogClass *klass)
{
  g_signal_new ("dialog-canceled", G_TYPE_FROM_CLASS (klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                G_TYPE_NONE, 0);
}

static void
phosh_system_modal_dialog_init (PhoshSystemModalDialog *self)
{
}

void
phosh_system_modal_dialog_set_title (PhoshSystemModalDialog *self, const char *title)
{
  gtk_window_set_title (GTK_WINDOW (self), title);
}

GDesktopAppInfo *
phosh_get_desktop_app_info_for_app_id (const char *app_id)
{
  return NULL;
}

/* ---- the steps ------------------------------------------------------------------------------ */

static gboolean closed;

static void
on_closed (PhoshEndSessionDialog *dialog)
{
  closed = TRUE;
  printf ("closed %s\n",
          phosh_end_session_dialog_get_action_confirmed (dialog) ? "confirmed" : "canceled");
}

static void
show (GtkWidget *widget, gpointer data)
{
  if (!gtk_widget_is_visible (widget))
    return;

  if (GTK_IS_BUTTON (widget))
    printf ("button %s %s\n", gtk_button_get_label (GTK_BUTTON (widget)),
            gtk_widget_is_sensitive (widget) ? "on" : "off");
  else if (GTK_IS_LABEL (widget))
    printf ("text %s\n", gtk_label_get_text (GTK_LABEL (widget)));
  else if (GTK_IS_CONTAINER (widget))
    gtk_container_forall (GTK_CONTAINER (widget), show, NULL);
}

static void
confirm (GtkWidget *widget, gpointer data)
{
  if (GTK_IS_BUTTON (widget)) {
    if (!g_str_equal (gtk_button_get_label (GTK_BUTTON (widget)), "Cancel") &&
        gtk_widget_is_visible (widget) && gtk_widget_is_sensitive (widget))
      gtk_button_clicked (GTK_BUTTON (widget));
  } else if (GTK_IS_CONTAINER (widget)) {
    gtk_container_forall (GTK_CONTAINER (widget), confirm, NULL);
  }
}

static gboolean
on_time (gpointer done)
{
  *(gboolean *)done = TRUE;
  return G_SOURCE_REMOVE;
}

static void
run_for (guint ms)
{
  gboolean done = FALSE;
  guint id = g_timeout_add (ms, on_time, &done);

  while (!done && !closed)
    gtk_main_iteration ();
  if (!done)
    g_source_remove (id);
}

int
main (int argc, char **argv)
{
  g_autoptr (GPtrArray) paths = g_ptr_array_new ();
  GtkWidget *dialog;
  int i = 4;

  setvbuf (stdout, NULL, _IOLBF, 0);
  gtk_init (NULL, NULL);
  shell = g_object_new (PHOSH_TYPE_SHELL, "locked", g_str_equal (argv[3], "locked"), NULL);

  for (; i < argc && argv[i][0] == '/'; i++)
    g_ptr_array_add (paths, argv[i]);
  g_ptr_array_add (paths, NULL);

  dialog = phosh_end_session_dialog_new (atoi (argv[1]), atoi (argv[2]),
                                         (const char * const *)paths->pdata);
  g_signal_connect (dialog, "closed", G_CALLBACK (on_closed), NULL);
  gtk_widget_set_visible (dialog, TRUE);

  for (; i < argc && !closed; i++) {
    if (g_str_equal (argv[i], "settle"))
      run_for (400);
    else if (g_str_equal (argv[i], "lock"))
      g_object_set (shell, "locked", TRUE, NULL);
    else if (g_str_equal (argv[i], "unlock"))
      g_object_set (shell, "locked", FALSE, NULL);
    else if (g_str_equal (argv[i], "show")) {
      printf ("show\n");
      show (gtk_bin_get_child (GTK_BIN (dialog)), NULL);
    } else if (g_str_equal (argv[i], "confirm"))
      confirm (gtk_bin_get_child (GTK_BIN (dialog)), NULL);
    else if (g_str_equal (argv[i], "run"))
      run_for (5000);
    else
      g_assert_not_reached ();
  }

  gtk_widget_destroy (dialog);
  /* A dialog that is gone hears nothing of the lock */
  g_object_set (shell, "locked", !shell->locked, NULL);
  g_object_unref (shell);
  printf ("end\n");
  return 0;
}
