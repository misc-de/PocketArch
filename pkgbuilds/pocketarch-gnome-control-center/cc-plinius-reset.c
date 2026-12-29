/*
 * cc-plinius-reset.c
 *
 * Accounts > Local Accounts, on an account's page above "Remove User…":
 *
 * - "Reset Account…" deletes everything an account has and leaves it as new: one's own with one's
 *   own PIN, another one's with an administrator's.
 * - "Reset Phone…", only on the page of the phone's first user: every other account is deleted, the
 *   own one reset, the system's settings and data go, and the phone starts with its first setup.
 *
 * Each opens a page that says what goes and what stays; its button asks for the PIN (pkexec) and
 * notes the reset for the next start (request-reset of pocketarch-account): files of a running session
 * cannot go. Until then the row "Reset at the Next Restart" stands in for the two, with Undo.
 *
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-reset"

#include "config.h"

#include <string.h>
#include <unistd.h>

#include <gio/gio.h>
#include <glib/gi18n.h>

#include "cc-plinius-reset.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define RESET_HELPER  "/usr/lib/pocketarch-account/request-reset"
#define RESET_REQUEST "/var/lib/plinius-account/reset"
/* The phone's first user, as image/mkimage.sh creates it */
#ifndef MAIN_UID
#define MAIN_UID 32011
#endif

/* pkexec exit codes: prompt dismissed, or not authorized */
#define PKEXEC_DISMISSED 126
#define PKEXEC_NOT_AUTHORIZED 127

typedef enum {
    SCHEDULED_NOT,
    SCHEDULED_ACCOUNT,
    SCHEDULED_PHONE,
} Scheduled;

/* Belongs to the group (g_object_set_data_full), whose rows it points to */
typedef struct {
    AdwPreferencesGroup *group; /* not owned */
    ActUser *user;
    GtkWidget *pending_row;
    GtkWidget *undo_button;
    GtkWidget *account_row;
    GtkWidget *phone_row;
} Reset;

/* A helper's run: the group may go away meanwhile */
typedef struct {
    GWeakRef group;
    GWeakRef button;
    gboolean undo;
} Run;

static void
reset_free (gpointer data)
{
    Reset *self = data;

    g_clear_object (&self->user);
    g_free (self);
}

static Reset *
reset_of (AdwPreferencesGroup *group)
{
    return g_object_get_data (G_OBJECT (group), "plinius-reset");
}

static void
run_free (Run *run)
{
    g_weak_ref_clear (&run->group);
    g_weak_ref_clear (&run->button);
    g_free (run);
}

static gboolean
is_own (ActUser *user)
{
    return act_user_get_uid (user) == getuid ();
}

/* What request-reset has noted for this account ("phone" shows on the first user's page) */
static Scheduled
read_scheduled (ActUser *user)
{
    g_autofree char *contents = NULL;
    g_autofree char *account = g_strdup_printf ("account %u", (guint) act_user_get_uid (user));
    g_auto(GStrv) lines = NULL;

    if (!g_file_get_contents (RESET_REQUEST, &contents, NULL, NULL))
        return SCHEDULED_NOT;
    lines = g_strsplit (contents, "\n", -1);
    if (act_user_get_uid (user) == MAIN_UID && g_strv_contains ((const char *const *) lines, "phone"))
        return SCHEDULED_PHONE;
    return g_strv_contains ((const char *const *) lines, account) ? SCHEDULED_ACCOUNT : SCHEDULED_NOT;
}

static void
show_rows (Reset *self)
{
    Scheduled scheduled = read_scheduled (self->user);
    gboolean available = act_user_is_local_account (self->user) && !act_user_uses_homed (self->user)
                         && g_file_test (RESET_HELPER, G_FILE_TEST_IS_EXECUTABLE);
    gboolean main_user = act_user_get_uid (self->user) == MAIN_UID;

    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->pending_row),
                                 scheduled == SCHEDULED_PHONE ? P_("The whole phone") : P_("This account"));
    gtk_widget_set_visible (self->pending_row, available && scheduled != SCHEDULED_NOT);
    /* The first user's account is nobody else's to reset */
    gtk_widget_set_visible (self->account_row,
                            available && scheduled == SCHEDULED_NOT && (is_own (self->user) || !main_user));
    gtk_widget_set_visible (self->phone_row,
                            available && scheduled != SCHEDULED_PHONE && is_own (self->user) && main_user);
    /* An empty group would leave a gap */
    gtk_widget_set_visible (GTK_WIDGET (self->group), gtk_widget_get_visible (self->pending_row)
                                                          || gtk_widget_get_visible (self->account_row)
                                                          || gtk_widget_get_visible (self->phone_row));
}

static void
show_error (GtkWidget *parent, const char *heading, const char *message)
{
    AdwDialog *dialog = adw_alert_dialog_new (heading, message);

    adw_alert_dialog_add_response (ADW_ALERT_DIALOG (dialog), "close", P_("_Close"));
    adw_dialog_present (dialog, parent);
}

static void
on_restarted (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwPreferencesGroup) group = ADW_PREFERENCES_GROUP (user_data);
    g_autoptr(GVariant) ret = NULL;
    g_autoptr(GError) error = NULL;

    ret = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (ret == NULL) {
        g_dbus_error_strip_remote_error (error);
        show_error (GTK_WIDGET (group), P_("Restarting failed"), error->message);
    }
}

static void
on_restart (AdwPreferencesGroup *group)
{
    g_autoptr(GDBusConnection) bus = NULL;
    g_autoptr(GError) error = NULL;

    bus = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, &error);
    if (bus == NULL) {
        show_error (GTK_WIDGET (group), P_("Restarting failed"), error->message);
        return;
    }
    /* Interactive: if other sessions are open, polkit asks for the password */
    g_dbus_connection_call (bus, "org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
                            "Reboot", g_variant_new ("(b)", TRUE), NULL,
                            G_DBUS_CALL_FLAGS_ALLOW_INTERACTIVE_AUTHORIZATION, -1, NULL, on_restarted,
                            g_object_ref (group));
}

static void
ask_restart (Reset *self)
{
    AdwDialog *dialog = adw_alert_dialog_new (
        P_("Restart Now?"), P_("Everything is deleted at the next restart. Until then you can undo it."));

    adw_alert_dialog_add_responses (ADW_ALERT_DIALOG (dialog), "later", P_("_Later"), "restart", P_("_Restart"), NULL);
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (dialog), "restart", ADW_RESPONSE_DESTRUCTIVE);
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (dialog), "later");
    g_signal_connect_object (dialog, "response::restart", G_CALLBACK (on_restart), self->group, G_CONNECT_SWAPPED);
    adw_dialog_present (dialog, GTK_WIDGET (self->group));
}

static void
on_helper_done (GObject *source, GAsyncResult *result, gpointer user_data)
{
    Run *run = user_data;
    GSubprocess *process = G_SUBPROCESS (source);
    g_autoptr(AdwPreferencesGroup) group = g_weak_ref_get (&run->group);
    g_autoptr(GtkWidget) button = g_weak_ref_get (&run->button);
    g_autoptr(GError) error = NULL;
    g_autofree char *err = NULL;
    const char *message;
    gboolean undo = run->undo;
    gboolean finished;
    int status = -1;

    finished = g_subprocess_communicate_utf8_finish (process, result, NULL, &err, &error);
    run_free (run);
    if (button)
        gtk_widget_set_sensitive (button, TRUE);
    if (!group)
        return;

    /* Killed by a signal: no exit status to ask for */
    if (finished && g_subprocess_get_if_exited (process))
        status = g_subprocess_get_exit_status (process);
    show_rows (reset_of (group));
    if (status == PKEXEC_DISMISSED || status == PKEXEC_NOT_AUTHORIZED)
        return;
    if (status == 0) {
        if (!undo) {
            GtkWidget *view = gtk_widget_get_ancestor (GTK_WIDGET (group), ADW_TYPE_NAVIGATION_VIEW);
            GtkWidget *page = gtk_widget_get_ancestor (GTK_WIDGET (group), ADW_TYPE_NAVIGATION_PAGE);

            if (view && page)
                adw_navigation_view_pop_to_page (ADW_NAVIGATION_VIEW (view), ADW_NAVIGATION_PAGE (page));
            ask_restart (reset_of (group));
        }
        return;
    }
    message = error ? error->message : g_strstrip (err);
    show_error (GTK_WIDGET (group), undo ? P_("Undoing failed") : P_("Resetting failed"), message);
}

/* pkexec request-reset COMMAND [NAME]; button waits until it is done */
static void
run_helper (Reset *self, const char *command, const char *name, GtkWidget *button)
{
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;
    gboolean undo = g_str_equal (command, "cancel");
    Run *run;

    process = g_subprocess_new (G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_PIPE, &error, "pkexec",
                                RESET_HELPER, command, name, NULL);
    if (process == NULL) {
        show_error (GTK_WIDGET (self->group), undo ? P_("Undoing failed") : P_("Resetting failed"), error->message);
        return;
    }
    gtk_widget_set_sensitive (button, FALSE);
    run = g_new0 (Run, 1);
    g_weak_ref_init (&run->group, self->group);
    g_weak_ref_init (&run->button, button);
    run->undo = undo;
    g_subprocess_communicate_utf8_async (process, NULL, NULL, on_helper_done, run);
}

static void
on_undo (Reset *self)
{
    run_helper (self, "cancel", is_own (self->user) ? NULL : act_user_get_user_name (self->user), self->undo_button);
}

static void
on_account_confirmed (AdwPreferencesGroup *group, GtkWidget *button)
{
    Reset *self = reset_of (group);

    if (is_own (self->user))
        run_helper (self, "own", NULL, button);
    else
        run_helper (self, "account", act_user_get_user_name (self->user), button);
}

static void
on_phone_confirmed (AdwPreferencesGroup *group, GtkWidget *button)
{
    run_helper (reset_of (group), "phone", NULL, button);
}

static void
add_text (AdwPreferencesPage *page, const char *title, const char *text)
{
    GtkWidget *group = adw_preferences_group_new ();
    GtkWidget *row = adw_action_row_new ();

    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (group), title);
    adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), text);
    adw_action_row_set_title_lines (ADW_ACTION_ROW (row), 0);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (group));
}

/* The page that says what goes and what stays, with the button that does it */
static void
push_page (Reset *self, const char *title, const char *deleted, const char *kept, GCallback confirmed)
{
    GtkWidget *view = gtk_widget_get_ancestor (GTK_WIDGET (self->group), ADW_TYPE_NAVIGATION_VIEW);
    GtkWidget *page = adw_preferences_page_new ();
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *go = adw_preferences_group_new ();
    GtkWidget *button = adw_button_row_new ();

    g_return_if_fail (view != NULL);

    add_text (ADW_PREFERENCES_PAGE (page), P_("Deleted"), deleted);
    add_text (ADW_PREFERENCES_PAGE (page), P_("Kept"), kept);

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (button), title);
    gtk_widget_add_css_class (button, "destructive-action");
    g_signal_connect_object (button, "activated", confirmed, self->group, G_CONNECT_SWAPPED);
    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (go), P_("What is deleted cannot be brought back."));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (go), button);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (go));

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), page);
    adw_navigation_view_push (ADW_NAVIGATION_VIEW (view), adw_navigation_page_new (toolbar, title));
}

static void
on_reset_account (Reset *self)
{
    push_page (self, P_("Reset Account"),
               P_("All files, photos, messages and contacts of this account, its settings, online accounts and saved "
                  "passwords, its Android apps with their data, its unlock pattern and face. The fingerprints of all "
                  "accounts on this phone, which are stored together."),
               P_("The account with its name and PIN, the other accounts, and the settings that apply to the whole "
                  "phone, such as Wi-Fi networks."),
               G_CALLBACK (on_account_confirmed));
}

static void
on_reset_phone (Reset *self)
{
    push_page (self, P_("Reset Phone"),
               P_("All accounts with their files and settings, Wi-Fi networks, Bluetooth devices, printers, the "
                  "settings of the SIM cards, Android, all Flatpak apps, SSH keys, fingerprints and your PIN. The "
                  "phone then starts with its first setup and asks for a new PIN and username."),
               P_("The system with its updates and the apps installed from its package sources, the encryption with "
                  "its password, eSIM profiles, and the files on a memory card."),
               G_CALLBACK (on_phone_confirmed));
}

static GtkWidget *
add_button_row (Reset *self, const char *title, GCallback activated)
{
    GtkWidget *row = adw_button_row_new ();

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    gtk_widget_add_css_class (row, "destructive-action");
    g_signal_connect_swapped (row, "activated", activated, self);
    adw_preferences_group_add (self->group, row);
    return row;
}

/**
 * cc_plinius_reset_update:
 * @group: a group of its own on an account's page
 * @user: the page's account
 *
 * Adds the rows to @group the first time and shows those that apply to @user now.
 */
void
cc_plinius_reset_update (AdwPreferencesGroup *group, ActUser *user)
{
    Reset *self;

    g_return_if_fail (ADW_IS_PREFERENCES_GROUP (group));
    g_return_if_fail (ACT_IS_USER (user));

    self = reset_of (group);
    if (!self) {
        self = g_new0 (Reset, 1);
        self->group = group;
        g_object_set_data_full (G_OBJECT (group), "plinius-reset", self, reset_free);

        self->pending_row = adw_action_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->pending_row), P_("Reset at the Next Restart"));
        self->undo_button = gtk_button_new_with_mnemonic (P_("_Undo"));
        gtk_widget_set_valign (self->undo_button, GTK_ALIGN_CENTER);
        g_signal_connect_swapped (self->undo_button, "clicked", G_CALLBACK (on_undo), self);
        adw_action_row_add_suffix (ADW_ACTION_ROW (self->pending_row), self->undo_button);
        adw_preferences_group_add (group, self->pending_row);

        self->account_row = add_button_row (self, P_("Reset Account…"), G_CALLBACK (on_reset_account));
        self->phone_row = add_button_row (self, P_("Reset Phone…"), G_CALLBACK (on_reset_phone));
    }
    g_set_object (&self->user, user);
    show_rows (self);
}
