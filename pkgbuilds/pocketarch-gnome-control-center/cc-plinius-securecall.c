/*
 * cc-plinius-securecall.c
 *
 * PocketArch: "Encrypted Calls" on the Privacy page, what holds for all SIM cards of
 * pocketarch-securecall (calls between two PocketArch phones, encrypted end to end over Jami).
 * Each SIM's own switch is on its page in Mobile Network (cc-plinius-securecall-sim.c).
 *
 * - "Receive Encrypted Calls": the service's ReceiveOff, inverted. On (the default), the phone
 *   takes offers from other phones once the feature is in use: a SIM's switch on or another phone
 *   known. Until then the service keeps the port of the offers closed, and the subtitle says so
 *   (its property Listening).
 * - "Hide My IP Address": HideIp. The phone looks for others through Jami's DHT proxy; libjami
 *   cannot keep a call on the relay, so the subtitle does not promise more than that.
 * - "My Key": MyKey, the phone's account and device as text to hand on, with a copy button.
 * - "Known Phones": GetPeers, one row per number with the state of its key, and Forget.
 *
 * The group stays hidden without the service (no answer, or the bus cannot start it).
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-securecall"

#include "cc-plinius-securecall.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define SC_NAME "org.pocketarch.SecureCall1"
#define SC_PATH "/org/pocketarch/SecureCall1"
#define SC_INTERFACE "org.pocketarch.SecureCall1"
#define PROPERTIES "org.freedesktop.DBus.Properties"
/* The first call may start the service, which loads its key first */
#define TIMEOUT_MS 10000

typedef struct {
    GDBusConnection *bus;
    GCancellable *cancellable;
    guint changed_id;
    AdwPreferencesGroup *group;
    AdwSwitchRow *receive_row, *hide_row;
    AdwActionRow *key_row;
    AdwExpanderRow *peers_row;
    GPtrArray *peer_rows;
    char *key;
    gboolean receive_off, listening;
    gboolean syncing; /* rows are being set from the service, not by the user */
} SecureCalls;

static void
secure_calls_free (gpointer data)
{
    SecureCalls *self = data;

    g_cancellable_cancel (self->cancellable);
    if (self->changed_id)
        g_dbus_connection_signal_unsubscribe (self->bus, self->changed_id);
    g_clear_object (&self->cancellable);
    g_clear_object (&self->bus);
    g_clear_pointer (&self->peer_rows, g_ptr_array_unref);
    g_free (self->key);
    g_free (self);
}

static SecureCalls *
secure_calls_of (gpointer group)
{
    return g_object_get_data (G_OBJECT (group), "plinius-securecall");
}

static const char *
trust_label (const char *trust)
{
    if (g_strcmp0 (trust, "verified") == 0)
        return P_("Verified");
    if (g_strcmp0 (trust, "changed") == 0)
        return P_("Key changed");
    if (g_strcmp0 (trust, "untrusted") == 0)
        return P_("Not trusted");
    return P_("Key not verified");
}

static void
receive_subtitle (SecureCalls *self)
{
    const char *text;

    if (self->receive_off)
        text = P_("Offers from other phones are ignored");
    else if (self->listening)
        text = P_("Ready for offers from other PocketArch phones");
    else
        text = P_("Ready once a SIM card tries encrypted calls or another phone is known");
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->receive_row), text);
}

/* ------------------------------------------------------------------ properties */

static void
apply_property (SecureCalls *self, const char *name, GVariant *value)
{
    if (g_str_equal (name, "MyKey") && g_variant_is_of_type (value, G_VARIANT_TYPE_STRING)) {
        g_free (self->key);
        self->key = g_variant_dup_string (value, NULL);
        adw_action_row_set_subtitle (self->key_row, self->key);
        gtk_widget_set_visible (GTK_WIDGET (self->key_row), *self->key != '\0');
    } else if (g_str_equal (name, "ReceiveOff") && g_variant_is_of_type (value, G_VARIANT_TYPE_BOOLEAN)) {
        self->receive_off = g_variant_get_boolean (value);
        self->syncing = TRUE;
        adw_switch_row_set_active (self->receive_row, !self->receive_off);
        self->syncing = FALSE;
    } else if (g_str_equal (name, "HideIp") && g_variant_is_of_type (value, G_VARIANT_TYPE_BOOLEAN)) {
        self->syncing = TRUE;
        adw_switch_row_set_active (self->hide_row, g_variant_get_boolean (value));
        self->syncing = FALSE;
    } else if (g_str_equal (name, "Listening") && g_variant_is_of_type (value, G_VARIANT_TYPE_BOOLEAN)) {
        self->listening = g_variant_get_boolean (value);
    }
    receive_subtitle (self);
}

static void
apply_properties (SecureCalls *self, GVariant *dict)
{
    GVariantIter iter;
    const char *name;
    GVariant *value;

    g_variant_iter_init (&iter, dict);
    while (g_variant_iter_loop (&iter, "{&sv}", &name, &value))
        apply_property (self, name, value);
}

static void
changed_cb (GDBusConnection *bus, const char *sender, const char *path, const char *interface,
            const char *signal, GVariant *parameters, gpointer user_data)
{
    SecureCalls *self = user_data;
    g_autoptr(GVariant) changed = NULL;
    const char *iface;

    if (!g_variant_is_of_type (parameters, G_VARIANT_TYPE ("(sa{sv}as)")))
        return;
    g_variant_get (parameters, "(&s@a{sv}^a&s)", &iface, &changed, NULL);
    if (g_str_equal (iface, SC_INTERFACE))
        apply_properties (self, changed);
}

/* ------------------------------------------------------------------ known phones */

static void load_peers (SecureCalls *self);

static void
forget_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwPreferencesGroup) group = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GError) error = NULL;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (error != NULL)
        g_dbus_error_strip_remote_error (error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (reply == NULL)
        g_warning ("Cannot forget the phone: %s", error->message);
    load_peers (secure_calls_of (group));
}

static void
forget_clicked_cb (GtkButton *button, AdwPreferencesGroup *group)
{
    SecureCalls *self = secure_calls_of (group);
    const char *number = g_object_get_data (G_OBJECT (button), "number");

    gtk_widget_set_sensitive (GTK_WIDGET (button), FALSE);
    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, SC_INTERFACE, "Forget", g_variant_new ("(s)", number),
                            G_VARIANT_TYPE ("(b)"), G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable,
                            forget_cb, g_object_ref (group));
}

static void
show_peers (SecureCalls *self, GVariant *peers)
{
    GVariantIter iter;
    GVariant *peer;
    guint count = 0;

    for (guint i = 0; i < self->peer_rows->len; i++)
        adw_expander_row_remove (self->peers_row, g_ptr_array_index (self->peer_rows, i));
    g_ptr_array_set_size (self->peer_rows, 0);

    g_variant_iter_init (&iter, peers);
    while (g_variant_iter_next (&iter, "@a{sv}", &peer)) {
        g_autoptr(GVariant) owned = peer;
        const char *number = NULL, *trust = NULL;
        GtkWidget *row, *button;

        if (!g_variant_lookup (peer, "number", "&s", &number) || *number == '\0')
            continue;
        g_variant_lookup (peer, "trust", "&s", &trust);

        row = adw_action_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), number);
        adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), trust_label (trust));
        if (g_strcmp0 (trust, "changed") == 0 || g_strcmp0 (trust, "untrusted") == 0)
            gtk_widget_add_css_class (row, "warning");

        button = gtk_button_new_from_icon_name ("user-trash-symbolic");
        gtk_widget_set_tooltip_text (button, P_("Forget"));
        gtk_accessible_update_property (GTK_ACCESSIBLE (button), GTK_ACCESSIBLE_PROPERTY_LABEL, P_("Forget"), -1);
        gtk_widget_set_valign (button, GTK_ALIGN_CENTER);
        gtk_widget_add_css_class (button, "flat");
        g_object_set_data_full (G_OBJECT (button), "number", g_strdup (number), g_free);
        g_signal_connect_object (button, "clicked", G_CALLBACK (forget_clicked_cb), self->group, 0);
        adw_action_row_add_suffix (ADW_ACTION_ROW (row), button);

        adw_expander_row_add_row (self->peers_row, row);
        g_ptr_array_add (self->peer_rows, row);
        count++;
    }

    if (count > 0) {
        g_autofree char *text = g_strdup_printf (g_dngettext (PLINIUS_DOMAIN, "%u phone", "%u phones", count),
                                                 count);
        adw_expander_row_set_subtitle (self->peers_row, text);
    }
    gtk_widget_set_visible (GTK_WIDGET (self->peers_row), count > 0);
}

static void
peers_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwPreferencesGroup) group = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GVariant) peers = NULL;
    g_autoptr(GError) error = NULL;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (error != NULL)
        g_dbus_error_strip_remote_error (error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (reply == NULL) {
        g_warning ("Cannot list the known phones: %s", error->message);
        return;
    }
    g_variant_get (reply, "(@aa{sv})", &peers);
    show_peers (secure_calls_of (group), peers);
}

static void
load_peers (SecureCalls *self)
{
    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, SC_INTERFACE, "GetPeers", NULL,
                            G_VARIANT_TYPE ("(aa{sv})"), G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable,
                            peers_cb, g_object_ref (self->group));
}

/* ------------------------------------------------------------------ switches and key */

static void
reread_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwPreferencesGroup) group = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GVariant) dict = NULL;
    g_autoptr(GError) error = NULL;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (error != NULL)
        g_dbus_error_strip_remote_error (error);
    if (reply == NULL)
        return;
    g_variant_get (reply, "(@a{sv})", &dict);
    apply_properties (secure_calls_of (group), dict);
}

static void
set_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwPreferencesGroup) group = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GError) error = NULL;
    SecureCalls *self;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (error != NULL)
        g_dbus_error_strip_remote_error (error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    self = secure_calls_of (group);
    gtk_widget_set_sensitive (GTK_WIDGET (self->receive_row), TRUE);
    gtk_widget_set_sensitive (GTK_WIDGET (self->hide_row), TRUE);
    /* The service announces what it keeps; after a refusal, read it back */
    if (reply == NULL) {
        g_warning ("Cannot change encrypted calls: %s", error->message);
        g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, PROPERTIES, "GetAll", g_variant_new ("(s)", SC_INTERFACE),
                                G_VARIANT_TYPE ("(a{sv})"), G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable,
                                reread_cb, g_object_ref (group));
    }
}

static void
set_property (SecureCalls *self, const char *name, gboolean value)
{
    gtk_widget_set_sensitive (GTK_WIDGET (self->receive_row), FALSE);
    gtk_widget_set_sensitive (GTK_WIDGET (self->hide_row), FALSE);
    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, PROPERTIES, "Set",
                            g_variant_new ("(ssv)", SC_INTERFACE, name, g_variant_new_boolean (value)), NULL,
                            G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable, set_cb,
                            g_object_ref (self->group));
}

static void
receive_changed_cb (AdwSwitchRow *row, GParamSpec *pspec, AdwPreferencesGroup *group)
{
    SecureCalls *self = secure_calls_of (group);

    if (self->syncing)
        return;
    self->receive_off = !adw_switch_row_get_active (row);
    receive_subtitle (self);
    set_property (self, "ReceiveOff", self->receive_off);
}

static void
hide_changed_cb (AdwSwitchRow *row, GParamSpec *pspec, AdwPreferencesGroup *group)
{
    SecureCalls *self = secure_calls_of (group);

    if (!self->syncing)
        set_property (self, "HideIp", adw_switch_row_get_active (row));
}

static void
copy_clicked_cb (GtkButton *button, AdwPreferencesGroup *group)
{
    SecureCalls *self = secure_calls_of (group);

    if (self->key != NULL && *self->key != '\0')
        gdk_clipboard_set_text (gtk_widget_get_clipboard (GTK_WIDGET (button)), self->key);
}

static void
properties_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwPreferencesGroup) group = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GVariant) dict = NULL;
    g_autoptr(GError) error = NULL;
    SecureCalls *self;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (error != NULL)
        g_dbus_error_strip_remote_error (error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (reply == NULL) {
        /* No service: nothing to set */
        g_debug ("No encrypted calls: %s", error->message);
        return;
    }
    self = secure_calls_of (group);
    g_variant_get (reply, "(@a{sv})", &dict);
    apply_properties (self, dict);
    gtk_widget_set_visible (GTK_WIDGET (self->group), TRUE);

    self->changed_id = g_dbus_connection_signal_subscribe (self->bus, SC_NAME, PROPERTIES, "PropertiesChanged",
                                                           SC_PATH, NULL, G_DBUS_SIGNAL_FLAGS_NONE, changed_cb,
                                                           self, NULL);
    load_peers (self);
}

/* Adds the group "Encrypted Calls" to PAGE (the Privacy page); it shows once the service
 * answers. FALSE without a session bus. */
gboolean
cc_plinius_securecall_add (AdwPreferencesPage *page)
{
    g_autoptr(GError) error = NULL;
    SecureCalls *self;
    GDBusConnection *bus;
    GtkWidget *copy;

    g_return_val_if_fail (ADW_IS_PREFERENCES_PAGE (page), FALSE);

    bus = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, &error);
    if (bus == NULL) {
        g_warning ("No session bus for encrypted calls: %s", error->message);
        return FALSE;
    }

    self = g_new0 (SecureCalls, 1);
    self->bus = bus;
    self->cancellable = g_cancellable_new ();
    self->peer_rows = g_ptr_array_new ();

    self->group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->group, P_("Encrypted Calls"));
    adw_preferences_group_set_description (self->group,
                                           P_("Calls between PocketArch phones, encrypted end to end. "
                                              "Each SIM card's switch is in Mobile Network."));
    gtk_widget_set_visible (GTK_WIDGET (self->group), FALSE);
    g_object_set_data_full (G_OBJECT (self->group), "plinius-securecall", self, secure_calls_free);

    self->receive_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->receive_row), P_("Receive Encrypted Calls"));
    adw_switch_row_set_active (self->receive_row, TRUE);
    receive_subtitle (self);
    g_signal_connect_object (self->receive_row, "notify::active", G_CALLBACK (receive_changed_cb), self->group, 0);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->receive_row));

    self->hide_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->hide_row), P_("Hide My IP Address"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->hide_row),
                                 P_("Looks for other phones through Jami's proxy. During a call, the other "
                                    "phone may still see the address"));
    g_signal_connect_object (self->hide_row, "notify::active", G_CALLBACK (hide_changed_cb), self->group, 0);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->hide_row));

    self->key_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->key_row), P_("My Key"));
    adw_action_row_set_subtitle_selectable (self->key_row, TRUE);
    adw_action_row_set_subtitle_lines (self->key_row, 0);
    gtk_widget_add_css_class (GTK_WIDGET (self->key_row), "property");
    copy = gtk_button_new_from_icon_name ("edit-copy-symbolic");
    gtk_widget_set_tooltip_text (copy, P_("Copy"));
    gtk_accessible_update_property (GTK_ACCESSIBLE (copy), GTK_ACCESSIBLE_PROPERTY_LABEL, P_("Copy"), -1);
    gtk_widget_set_valign (copy, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (copy, "flat");
    g_signal_connect_object (copy, "clicked", G_CALLBACK (copy_clicked_cb), self->group, 0);
    adw_action_row_add_suffix (self->key_row, copy);
    gtk_widget_set_visible (GTK_WIDGET (self->key_row), FALSE);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->key_row));

    self->peers_row = ADW_EXPANDER_ROW (adw_expander_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->peers_row), P_("Known Phones"));
    gtk_widget_set_visible (GTK_WIDGET (self->peers_row), FALSE);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->peers_row));

    adw_preferences_page_add (page, self->group);

    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, PROPERTIES, "GetAll", g_variant_new ("(s)", SC_INTERFACE),
                            G_VARIANT_TYPE ("(a{sv})"), G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable,
                            properties_cb, g_object_ref (self->group));
    return TRUE;
}
