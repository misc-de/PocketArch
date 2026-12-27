/*
 * Phosh's keyboard-events.c and run-command-manager.c as built, on a shell that is only its lock
 * state and a compositor (phoc's phosh-private protocol) that is only the test: every accelerator
 * is granted, and pressing one is the event phoc sends.
 *
 * Commands as arguments: lock, unlock, press=ACCELERATOR, release=ACCELERATOR (nothing else in
 * between), type=COMMAND (typed into the run dialog with Enter). Prints one line per event: the
 * signals "pressed" and "released", the actions "ACCELERATOR=0|1" as other parts of the shell get
 * them, and "dialog open", "dialog closed", "dialog destroyed".
 */
#include "keyboard-events.h"
#include "run-command-dialog.h"
#include "run-command-manager.h"
#include "shell-priv.h"
#include "util.h"

#include "phosh-private-client-protocol.h"
#include "phosh-wayland.h"

#include <stdio.h>
#include <string.h>

/* ---- The shell ---- */

struct _PhoshShell {
  GObject parent;
  gboolean locked;
};
G_DEFINE_TYPE (PhoshShell, phosh_shell, G_TYPE_OBJECT)

static PhoshShell *shell;
static PhoshKeyboardEvents *events;

static void
shell_set (GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
  ((PhoshShell *)object)->locked = g_value_get_boolean (value);
}

static void
shell_get (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_boolean (value, ((PhoshShell *)object)->locked);
}

static void
phosh_shell_class_init (PhoshShellClass *klass)
{
  G_OBJECT_CLASS (klass)->set_property = shell_set;
  G_OBJECT_CLASS (klass)->get_property = shell_get;
  g_object_class_install_property (G_OBJECT_CLASS (klass), 1,
                                   g_param_spec_boolean ("locked", "", "", FALSE,
                                                         G_PARAM_READWRITE));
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
  return self->locked;
}

void
phosh_shell_add_global_keyboard_action_entries (PhoshShell *self, const GActionEntry *entries,
                                                gint n, gpointer data)
{
  g_action_map_add_action_entries (G_ACTION_MAP (events), entries, n, data);
}

void
phosh_shell_remove_global_keyboard_action_entries (PhoshShell *self, GStrv names)
{
  for (int i = 0; names[i]; i++)
    g_action_map_remove_action (G_ACTION_MAP (events), names[i]);
}

/* ---- The compositor ---- */

static const struct phosh_private_keyboard_event_listener *listener;
static gpointer listener_data;
static GPtrArray *grabbed;

PhoshWayland *
phosh_wayland_get_default (void)
{
  return (PhoshWayland *)&shell;
}

struct phosh_private *
phosh_wayland_get_phosh_private (PhoshWayland *self)
{
  return (struct phosh_private *)&shell;
}

struct phosh_private_keyboard_event *
phosh_private_get_keyboard_event (struct phosh_private *self)
{
  return (struct phosh_private_keyboard_event *)&grabbed;
}

void
phosh_private_keyboard_event_add_listener (struct phosh_private_keyboard_event *self,
                                           const struct phosh_private_keyboard_event_listener *l,
                                           void *data)
{
  listener = l;
  listener_data = data;
}

void
phosh_private_keyboard_event_grab_accelerator_request (struct phosh_private_keyboard_event *self,
                                                       const char *accelerator)
{
  g_ptr_array_add (grabbed, g_strdup (accelerator));
  listener->grab_success_event (listener_data, self, accelerator, grabbed->len);
}

void
phosh_private_keyboard_event_ungrab_accelerator_request (struct phosh_private_keyboard_event *self,
                                                         uint32_t action_id)
{
}

void
phosh_private_keyboard_event_destroy (struct phosh_private_keyboard_event *self)
{
}

static guint
action_id (const char *accelerator)
{
  guint i;

  if (!g_ptr_array_find_with_equal_func (grabbed, accelerator, g_str_equal, &i))
    g_error ("%s is not grabbed", accelerator);
  return i + 1;
}

/* ---- The run dialog ---- */

struct _PhoshRunCommandDialog {
  GObject parent;
};
G_DEFINE_TYPE (PhoshRunCommandDialog, phosh_run_command_dialog, G_TYPE_OBJECT)

static PhoshRunCommandDialog *dialog;

static void
phosh_run_command_dialog_class_init (PhoshRunCommandDialogClass *klass)
{
  g_signal_new ("submitted", G_TYPE_FROM_CLASS (klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                G_TYPE_NONE, 1, G_TYPE_STRING);
  g_signal_new ("cancelled", G_TYPE_FROM_CLASS (klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                G_TYPE_NONE, 0);
}

static void
phosh_run_command_dialog_init (PhoshRunCommandDialog *self)
{
}

GtkWidget *
phosh_run_command_dialog_new (void)
{
  dialog = g_object_new (PHOSH_TYPE_RUN_COMMAND_DIALOG, NULL);
  return (GtkWidget *)dialog;
}

void
phosh_run_command_dialog_set_message (PhoshRunCommandDialog *self, const char *message)
{
}

void
gtk_widget_set_visible (GtkWidget *widget, gboolean visible)
{
  puts ("dialog open");
}

void
phosh_system_modal_dialog_close (PhoshSystemModalDialog *self)
{
  puts ("dialog closed");
  g_clear_object (&dialog);
}

void
phosh_cp_widget_destroy (void *widget)
{
  puts ("dialog destroyed");
  g_clear_object (&dialog);
}

/* ---- The test ---- */

static void
on_events (PhoshKeyboardEvents *self, const char *combo, const char *what)
{
  printf ("%s %s\n", what, combo);
}

static void
on_action (GSimpleAction *action, GVariant *pressed, gpointer data)
{
  printf ("%s=%d\n", g_action_get_name (G_ACTION (action)), g_variant_get_boolean (pressed));
}

int
main (int argc, char **argv)
{
  /* As gnome-settings-daemon and the shell's other parts grab them: with a "pressed" parameter */
  const char *names[] = { @NAMES@ };
  g_autoptr (PhoshRunCommandManager) manager = NULL;

  setvbuf (stdout, NULL, _IONBF, 0);
  grabbed = g_ptr_array_new ();
  shell = g_object_new (phosh_shell_get_type (), NULL);
  events = phosh_keyboard_events_new (NULL);
  g_signal_connect (events, "pressed", G_CALLBACK (on_events), "pressed");
  g_signal_connect (events, "released", G_CALLBACK (on_events), "released");
  manager = phosh_run_command_manager_new ();
  for (guint i = 0; i < G_N_ELEMENTS (names); i++) {
    GActionEntry entry = { .name = names[i], .activate = on_action, .parameter_type = "b" };

    g_action_map_add_action_entries (G_ACTION_MAP (events), &entry, 1, NULL);
  }

  for (int i = 1; i < argc; i++) {
    const char *arg = strchr (argv[i], '=');

    arg = arg ? arg + 1 : "";
    if (g_str_equal (argv[i], "lock") || g_str_equal (argv[i], "unlock"))
      g_object_set (shell, "locked", g_str_equal (argv[i], "lock"), NULL);
    else if (g_str_has_prefix (argv[i], "press="))
      listener->accelerator_activated_event (listener_data, NULL, action_id (arg), 0);
    else if (g_str_has_prefix (argv[i], "release="))
      listener->accelerator_released_event (listener_data, NULL, action_id (arg), 0);
    else if (g_str_has_prefix (argv[i], "type=") && dialog)
      g_signal_emit_by_name (dialog, "submitted", arg);
  }
  return 0;
}
