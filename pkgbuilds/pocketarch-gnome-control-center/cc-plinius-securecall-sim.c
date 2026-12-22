/*
 * cc-plinius-securecall-sim.c
 *
 * PocketArch: encrypted calls on the page of a SIM card in Mobile Network, below Data Usage.
 *
 * - "Try Encrypted Calls Automatically": the SIM's switch of pocketarch-securecall. On, the phone
 *   offers encryption by itself to the numbers it calls over this SIM (one SMS per new number),
 *   and it takes offers from other phones. Off by default: a SIM that was never switched on
 *   sends nothing.
 * - "For", below it while it is on: all mobile numbers, or only the numbers in the contacts.
 *
 * Both come from GetSim (modem) and go out with SetSim (modem, automatic, contacts_only) of
 * org.pocketarch.SecureCall1 on the session bus. The modem is ModemManager's path, which the
 * service maps to its own; the service keeps the setting by the SIM's IMSI, so another card in
 * the slot starts with the switch off. The rows stay hidden without the service (no answer, or
 * the bus cannot start it) and without a SIM in the modem (its error NoSim).
 *
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-securecall-sim"

#include "cc-plinius-securecall-sim.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define SC_NAME "org.pocketarch.SecureCall1"
#define SC_PATH "/org/pocketarch/SecureCall1"
#define SC_INTERFACE "org.pocketarch.SecureCall1"
/* The first call may start the service, which loads its key first */
#define TIMEOUT_MS 10000

enum { FOR_ALL, FOR_CONTACTS };

typedef struct {
    char *modem;
    GDBusConnection *bus;
    GCancellable *cancellable;
    AdwSwitchRow *auto_row;
    AdwComboRow *for_row; /* our own reference: the page may drop it before the service answers */
    gboolean syncing; /* rows are being set from the service, not by the user */
} SimSecure;

static void
sim_secure_free (gpointer data)
{
    SimSecure *self = data;

    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_object (&self->bus);
    g_clear_object (&self->for_row);
    g_free (self->modem);
    g_free (self);
}

static SimSecure *
sim_secure_of (gpointer row)
{
    return g_object_get_data (G_OBJECT (row), "plinius-securecall-sim");
}

static void
sim_show (SimSecure *self, gboolean automatic, gboolean contacts_only)
{
    self->syncing = TRUE;
    adw_switch_row_set_active (self->auto_row, automatic);
    adw_combo_row_set_selected (self->for_row, contacts_only ? FOR_CONTACTS : FOR_ALL);
    self->syncing = FALSE;
    gtk_widget_set_visible (GTK_WIDGET (self->auto_row), TRUE);
    gtk_widget_set_visible (GTK_WIDGET (self->for_row), automatic);
    gtk_widget_set_sensitive (GTK_WIDGET (self->auto_row), TRUE);
    gtk_widget_set_sensitive (GTK_WIDGET (self->for_row), TRUE);
}

static void
sim_get_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwSwitchRow) row = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GError) error = NULL;
    SimSecure *self;
    gboolean automatic, contacts_only;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (error != NULL)
        g_dbus_error_strip_remote_error (error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    self = sim_secure_of (row);
    if (reply == NULL) {
        /* No service, or no SIM in this modem: nothing to switch */
        g_debug ("No encrypted calls for %s: %s", self->modem, error->message);
        gtk_widget_set_visible (GTK_WIDGET (self->auto_row), FALSE);
        gtk_widget_set_visible (GTK_WIDGET (self->for_row), FALSE);
        return;
    }
    g_variant_get (reply, "(bb)", &automatic, &contacts_only);
    sim_show (self, automatic, contacts_only);
}

static void
sim_load (SimSecure *self)
{
    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, SC_INTERFACE, "GetSim",
                            g_variant_new ("(s)", self->modem), G_VARIANT_TYPE ("(bb)"),
                            G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable, sim_get_cb,
                            g_object_ref (self->auto_row));
}

static void
sim_set_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwSwitchRow) row = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GError) error = NULL;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (error != NULL)
        g_dbus_error_strip_remote_error (error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (reply == NULL)
        g_warning ("Cannot change encrypted calls of the SIM card: %s", error->message);
    /* What the service keeps, also after a refusal */
    sim_load (sim_secure_of (row));
}

/* Connected with the switch row as its object: the state lives on that row */
static void
sim_changed_cb (AdwSwitchRow *row)
{
    SimSecure *self = sim_secure_of (row);
    gboolean automatic;

    if (self == NULL || self->syncing)
        return;
    automatic = adw_switch_row_get_active (self->auto_row);
    gtk_widget_set_visible (GTK_WIDGET (self->for_row), automatic);
    /* One change at a time: the rows wait for the service's answer */
    gtk_widget_set_sensitive (GTK_WIDGET (self->auto_row), FALSE);
    gtk_widget_set_sensitive (GTK_WIDGET (self->for_row), FALSE);
    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, SC_INTERFACE, "SetSim",
                            g_variant_new ("(sbb)", self->modem, automatic,
                                           adw_combo_row_get_selected (self->for_row) == FOR_CONTACTS),
                            NULL, G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable, sim_set_cb,
                            g_object_ref (self->auto_row));
}

/* Adds the two rows to LIST (the SIM page's list of data settings) for MODEM, ModemManager's
 * path of the modem; they show once the service knows a SIM in it. FALSE when there is nothing
 * to ask: no modem or no session bus. */
gboolean
cc_plinius_securecall_sim_setup (GtkListBox *list, const char *modem)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GtkStringList) choices = NULL;
    SimSecure *self;
    GDBusConnection *bus;

    g_return_val_if_fail (GTK_IS_LIST_BOX (list), FALSE);

    if (modem == NULL || *modem == '\0')
        return FALSE;
    bus = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, &error);
    if (bus == NULL) {
        g_warning ("No session bus for encrypted calls: %s", error->message);
        return FALSE;
    }

    self = g_new0 (SimSecure, 1);
    self->modem = g_strdup (modem);
    self->bus = bus;
    self->cancellable = g_cancellable_new ();

    self->auto_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->auto_row), P_("Try Encrypted Calls Automatically"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->auto_row),
                                 P_("Sends one SMS to each new number to find other PocketArch phones"));
    gtk_widget_set_visible (GTK_WIDGET (self->auto_row), FALSE);
    g_object_set_data_full (G_OBJECT (self->auto_row), "plinius-securecall-sim", self, sim_secure_free);

    choices = gtk_string_list_new ((const char * const[]) { P_("All Mobile Numbers"), P_("Contacts Only"), NULL });
    self->for_row = g_object_ref_sink (ADW_COMBO_ROW (adw_combo_row_new ()));
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->for_row), P_("For"));
    adw_combo_row_set_model (self->for_row, G_LIST_MODEL (choices));
    gtk_widget_set_visible (GTK_WIDGET (self->for_row), FALSE);

    gtk_list_box_append (list, GTK_WIDGET (self->auto_row));
    gtk_list_box_append (list, GTK_WIDGET (self->for_row));

    g_signal_connect (self->auto_row, "notify::active", G_CALLBACK (sim_changed_cb), NULL);
    g_signal_connect_object (self->for_row, "notify::selected", G_CALLBACK (sim_changed_cb), self->auto_row,
                             G_CONNECT_SWAPPED);

    sim_load (self);
    return TRUE;
}
