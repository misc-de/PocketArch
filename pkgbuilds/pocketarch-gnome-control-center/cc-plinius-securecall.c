/*
 * cc-plinius-securecall.c
 *
 * PocketArch: "Encrypted Calls", a row on the Privacy page with a page of its own: what holds for
 * all SIM cards of pocketarch-securecall (calls between two PocketArch phones, encrypted end to
 * end over Jami).
 * Each SIM's own switch is on its page in Mobile Network (cc-plinius-securecall-sim.c).
 *
 * - "Receive Encrypted Calls": the service's ReceiveOff, inverted. On (the default), the phone
 *   takes offers from other phones once the feature is in use: a SIM's switch on or another phone
 *   known. Until then the service keeps the port of the offers closed, and the subtitle says so
 *   (its property Listening).
 * - "Hide My IP Address": HideIp. The phone looks for others through Jami's DHT proxy; libjami
 *   cannot keep a call on the relay, so the subtitle does not promise more than that.
 * - "My Public Key": MyKey, the phone's account and device as text to hand on, with a copy button,
 *   and "Show My Public Key as QR Code" for the other phone to scan.
 * - "Known Phones": GetPeers, one row per number with the state of its key, and Forget.
 * - "Add Phone…": AddKey, a number with the other phone's key, typed, pasted or scanned (the
 *   camera app opens a pocketarch-key: link with Settings, cc_plinius_securecall_open_key()). Only
 *   a key scanned from the other phone's own screen counts as verified, and only if the person
 *   says so.
 *
 * The row stays hidden without the service (no answer, or the bus cannot start it).
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-securecall"

#include "cc-list-row.h"
#include "cc-plinius-securecall.h"
#include "cc-plinius-widgets.h"

#include <gio/gdesktopappinfo.h>
#include <gnome-qr-gtk/gnome-qr-widget.h>

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define SC_NAME "org.pocketarch.SecureCall1"
#define SC_PATH "/org/pocketarch/SecureCall1"
#define SC_INTERFACE "org.pocketarch.SecureCall1"
#define PROPERTIES "org.freedesktop.DBus.Properties"
/* The first call may start the service, which loads its key first */
#define TIMEOUT_MS 10000
#define KEY_PREFIX "pocketarch-key:"
/* The camera app; it reads QR codes and opens their links */
#define CAMERA_APP "org.gnome.Snapshot.desktop"

typedef struct {
    GDBusConnection *bus;
    GCancellable *cancellable;
    guint changed_id;
    AdwPreferencesGroup *group;
    AdwSwitchRow *receive_row, *hide_row;
    AdwActionRow *key_row;
    AdwButtonRow *qr_row, *add_row;
    AdwExpanderRow *peers_row;
    GPtrArray *peer_rows;
    char *key;
    gboolean receive_off, listening;
    gboolean syncing; /* rows are being set from the service, not by the user */
    gboolean ready;   /* the service answered */
    char *pending_key; /* a key handed over before the service answered */
    /* "Add Phone" while it is open */
    AdwDialog *add_dialog;
    AdwEntryRow *number_entry, *key_entry;
    AdwSwitchRow *scanned_row;
    GtkWidget *add_button, *add_error;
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
    if (self->add_dialog)
        adw_dialog_force_close (self->add_dialog);
    g_clear_weak_pointer (&self->add_dialog);
    g_free (self->key);
    g_free (self->pending_key);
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
        gtk_widget_set_visible (GTK_WIDGET (self->qr_row), *self->key != '\0');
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

/* ------------------------------------------------------------------ the key as a QR code */

static void
qr_activated_cb (AdwButtonRow *row, AdwPreferencesGroup *group)
{
    SecureCalls *self = secure_calls_of (group);
    GtkWidget *view, *box, *qr, *label;
    AdwDialog *dialog;

    if (self->key == NULL || *self->key == '\0')
        return;

    dialog = adw_dialog_new ();
    adw_dialog_set_title (dialog, P_("My Public Key"));
    adw_dialog_set_content_width (dialog, 360);
    view = adw_toolbar_view_new ();
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (view), adw_header_bar_new ());

    box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 18);
    gtk_widget_set_margin_top (box, 12);
    gtk_widget_set_margin_bottom (box, 24);
    gtk_widget_set_margin_start (box, 24);
    gtk_widget_set_margin_end (box, 24);
    qr = gnome_qr_widget_new (self->key);
    gnome_qr_widget_set_size (GNOME_QR_WIDGET (qr), 240);
    gnome_qr_widget_set_alternative_text (GNOME_QR_WIDGET (qr), P_("QR code of my public key"));
    gtk_widget_set_halign (qr, GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (qr, "card");
    gtk_box_append (GTK_BOX (box), qr);
    label = gtk_label_new (P_("Scan this code with the other phone: in its Settings under Privacy & Security, "
                              "Encrypted Calls, Add Phone, or with its camera app. Scanned from this screen, the "
                              "key counts as verified there."));
    gtk_label_set_wrap (GTK_LABEL (label), TRUE);
    gtk_label_set_justify (GTK_LABEL (label), GTK_JUSTIFY_CENTER);
    gtk_box_append (GTK_BOX (box), label);
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (view), box);
    adw_dialog_set_child (dialog, view);
    adw_dialog_present (dialog, GTK_WIDGET (self->group));
}

/* ------------------------------------------------------------------ adding a phone */

static void add_dialog_present (SecureCalls *self, const char *key);

/* A key as the QR code or the link has it: the service checks the rest */
static char *
key_of (const char *text)
{
    g_autofree char *key = g_strstrip (g_strdup (text != NULL ? text : ""));

    if (!g_str_has_prefix (key, KEY_PREFIX))
        return NULL;
    return g_steal_pointer (&key);
}

static void
add_check (SecureCalls *self)
{
    const char *number = gtk_editable_get_text (GTK_EDITABLE (self->number_entry));
    g_autofree char *key = key_of (gtk_editable_get_text (GTK_EDITABLE (self->key_entry)));
    g_autofree char *stripped = g_strstrip (g_strdup (number));

    gtk_widget_set_sensitive (self->add_button, *stripped != '\0' && key != NULL);
    gtk_widget_set_visible (self->add_error, FALSE);
}

static void
add_error (SecureCalls *self, const char *text)
{
    gtk_label_set_label (GTK_LABEL (self->add_error), text);
    gtk_widget_set_visible (self->add_error, TRUE);
}

static void
add_key_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwPreferencesGroup) group = user_data;
    g_autoptr(GVariant) reply = NULL;
    g_autoptr(GError) error = NULL;
    g_autofree char *name = NULL;
    SecureCalls *self;

    reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    self = secure_calls_of (group);
    if (reply != NULL) {
        if (self->add_dialog)
            adw_dialog_force_close (self->add_dialog);
        load_peers (self);
        return;
    }
    name = g_dbus_error_get_remote_error (error);
    g_dbus_error_strip_remote_error (error);
    if (self->add_dialog == NULL)
        return;
    gtk_widget_set_sensitive (GTK_WIDGET (self->add_dialog), TRUE);
    if (g_strcmp0 (name, SC_INTERFACE ".Error.BadKey") == 0)
        add_error (self, P_("This is not the key of a PocketArch phone"));
    else if (g_strcmp0 (name, SC_INTERFACE ".Error.OwnKey") == 0)
        add_error (self, P_("This is the key of this phone"));
    else if (g_strcmp0 (name, SC_INTERFACE ".Error.NotMobile") == 0)
        add_error (self, P_("Encrypted calls need a mobile number"));
    else {
        g_warning ("Cannot add the phone: %s", error->message);
        add_error (self, P_("The phone could not be added"));
    }
}

static void
add_clicked_cb (SecureCalls *self)
{
    g_autofree char *number = g_strstrip (g_strdup (gtk_editable_get_text (GTK_EDITABLE (self->number_entry))));
    g_autofree char *key = key_of (gtk_editable_get_text (GTK_EDITABLE (self->key_entry)));

    if (*number == '\0' || key == NULL)
        return;
    gtk_widget_set_sensitive (GTK_WIDGET (self->add_dialog), FALSE);
    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, SC_INTERFACE, "AddKey",
                            g_variant_new ("(ssb)", number, key,
                                           adw_switch_row_get_active (self->scanned_row)),
                            NULL, G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable, add_key_cb,
                            g_object_ref (self->group));
}

static void
scan_activated_cb (SecureCalls *self)
{
    g_autoptr(GDesktopAppInfo) camera = g_desktop_app_info_new (CAMERA_APP);
    g_autoptr(GError) error = NULL;

    /* Its link of the code comes back to Settings, into this dialog */
    if (camera && !g_app_info_launch (G_APP_INFO (camera), NULL, NULL, &error))
        g_warning ("Cannot open the camera: %s", error->message);
}

static void
add_dialog_closed_cb (SecureCalls *self, AdwDialog *dialog)
{
    if (self->add_dialog == dialog)
        g_clear_weak_pointer (&self->add_dialog);
}

static void
add_dialog_present (SecureCalls *self, const char *key)
{
    g_autoptr(GDesktopAppInfo) camera = NULL;
    GtkWidget *view, *header, *cancel, *page, *group, *scan;
    g_autofree char *description = NULL;
    AdwDialog *dialog;

    if (self->add_dialog) {
        /* A code scanned meanwhile goes into the dialog that is open */
        if (key)
            gtk_editable_set_text (GTK_EDITABLE (self->key_entry), key);
        return;
    }

    dialog = adw_dialog_new ();
    adw_dialog_set_title (dialog, P_("Add Phone"));
    adw_dialog_set_content_width (dialog, 400);
    view = adw_toolbar_view_new ();
    header = adw_header_bar_new ();
    adw_header_bar_set_show_start_title_buttons (ADW_HEADER_BAR (header), FALSE);
    adw_header_bar_set_show_end_title_buttons (ADW_HEADER_BAR (header), FALSE);
    cancel = gtk_button_new_with_mnemonic (P_("_Cancel"));
    g_signal_connect_swapped (cancel, "clicked", G_CALLBACK (adw_dialog_close), dialog);
    adw_header_bar_pack_start (ADW_HEADER_BAR (header), cancel);
    self->add_button = gtk_button_new_with_mnemonic (P_("_Add"));
    gtk_widget_add_css_class (self->add_button, "suggested-action");
    g_signal_connect_swapped (self->add_button, "clicked", G_CALLBACK (add_clicked_cb), self);
    adw_header_bar_pack_end (ADW_HEADER_BAR (header), self->add_button);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (view), header);

    page = adw_preferences_page_new ();
    group = adw_preferences_group_new ();
    /* The description is markup */
    description = g_markup_escape_text (P_("The other phone shows its key as a QR code: in its Settings under "
                                           "Privacy & Security, Encrypted Calls, Show My Public Key as QR Code. "
                                           "Encrypted calls with this number then take only that key."), -1);
    adw_preferences_group_set_description (ADW_PREFERENCES_GROUP (group), description);
    self->number_entry = ADW_ENTRY_ROW (adw_entry_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->number_entry), P_("Phone Number"));
    adw_entry_row_set_input_purpose (self->number_entry, GTK_INPUT_PURPOSE_PHONE);
    g_signal_connect_swapped (self->number_entry, "changed", G_CALLBACK (add_check), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (self->number_entry));
    self->key_entry = ADW_ENTRY_ROW (adw_entry_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->key_entry), P_("Key"));
    adw_entry_row_set_input_hints (self->key_entry, GTK_INPUT_HINT_NO_SPELLCHECK | GTK_INPUT_HINT_LOWERCASE);
    g_signal_connect_swapped (self->key_entry, "changed", G_CALLBACK (add_check), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (self->key_entry));
    self->scanned_row = ADW_SWITCH_ROW (adw_switch_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->scanned_row), P_("Scanned on the Other Phone"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->scanned_row),
                                 P_("Only if the code came from the other phone's own screen: its key then "
                                    "counts as verified"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (self->scanned_row));
    camera = g_desktop_app_info_new (CAMERA_APP);
    if (camera) {
        scan = adw_button_row_new ();
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (scan), P_("Scan Code"));
        adw_button_row_set_start_icon_name (ADW_BUTTON_ROW (scan), "camera-photo-symbolic");
        g_signal_connect_swapped (scan, "activated", G_CALLBACK (scan_activated_cb), self);
        adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), scan);
    }
    self->add_error = gtk_label_new (NULL);
    gtk_label_set_wrap (GTK_LABEL (self->add_error), TRUE);
    gtk_widget_set_margin_top (self->add_error, 12);
    gtk_widget_add_css_class (self->add_error, "error");
    gtk_widget_set_visible (self->add_error, FALSE);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), self->add_error);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (group));
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (view), page);
    adw_dialog_set_child (dialog, view);

    if (key)
        gtk_editable_set_text (GTK_EDITABLE (self->key_entry), key);
    add_check (self);
    g_signal_connect_swapped (dialog, "closed", G_CALLBACK (add_dialog_closed_cb), self);
    /* It may also go with the window, without "closed" */
    g_set_weak_pointer (&self->add_dialog, dialog);
    adw_dialog_present (dialog, GTK_WIDGET (self->group));
    gtk_widget_grab_focus (GTK_WIDGET (key ? self->number_entry : self->key_entry));
}

static void
add_activated_cb (AdwButtonRow *row, AdwPreferencesGroup *group)
{
    add_dialog_present (secure_calls_of (group), NULL);
}

/* A key handed to PANEL, the Privacy panel (the link of a scanned code, gnome-control-center
 * privacy pocketarch-key:...): "Add Phone" with it, once the service answered. The panel shows the
 * page. FALSE for other texts. */
gboolean
cc_plinius_securecall_open_key (CcPanel *panel, const char *text)
{
    g_autoptr(AdwPreferencesGroup) group = NULL;
    g_autofree char *key = key_of (text);
    GWeakRef *ref;
    SecureCalls *self;

    g_return_val_if_fail (CC_IS_PANEL (panel), FALSE);

    ref = g_object_get_data (G_OBJECT (panel), "plinius-securecall-group");
    group = ref ? g_weak_ref_get (ref) : NULL;
    if (key == NULL || group == NULL)
        return FALSE;
    self = secure_calls_of (group);
    if (self->ready) {
        add_dialog_present (self, key);
    } else {
        g_free (self->pending_key);
        self->pending_key = g_steal_pointer (&key);
    }
    return TRUE;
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
    self->ready = TRUE;
    if (self->pending_key) {
        g_autofree char *key = g_steal_pointer (&self->pending_key);

        add_dialog_present (self, key);
    }

    self->changed_id = g_dbus_connection_signal_subscribe (self->bus, SC_NAME, PROPERTIES, "PropertiesChanged",
                                                           SC_PATH, NULL, G_DBUS_SIGNAL_FLAGS_NONE, changed_cb,
                                                           self, NULL);
    load_peers (self);
}

static void
weak_ref_free (gpointer data)
{
    g_weak_ref_clear (data);
    g_free (data);
}

/* The row "Encrypted Calls" for PANEL (Privacy), which opens the page with the options; it shows
 * once the service answers. NULL without a session bus. */
GtkWidget *
cc_plinius_securecall_row_new (CcPanel *panel)
{
    g_autoptr(GError) error = NULL;
    SecureCalls *self;
    GDBusConnection *bus;
    GtkWidget *copy, *page, *row;
    GWeakRef *ref;

    g_return_val_if_fail (CC_IS_PANEL (panel), NULL);

    bus = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, &error);
    if (bus == NULL) {
        g_warning ("No session bus for encrypted calls: %s", error->message);
        return NULL;
    }

    self = g_new0 (SecureCalls, 1);
    self->bus = bus;
    self->cancellable = g_cancellable_new ();
    self->peer_rows = g_ptr_array_new ();

    self->group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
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
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->key_row), P_("My Public Key"));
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

    self->qr_row = ADW_BUTTON_ROW (adw_button_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->qr_row), P_("Show My Public Key as QR Code"));
    g_signal_connect_object (self->qr_row, "activated", G_CALLBACK (qr_activated_cb), self->group, 0);
    gtk_widget_set_visible (GTK_WIDGET (self->qr_row), FALSE);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->qr_row));

    self->peers_row = ADW_EXPANDER_ROW (adw_expander_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->peers_row), P_("Known Phones"));
    gtk_widget_set_visible (GTK_WIDGET (self->peers_row), FALSE);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->peers_row));

    self->add_row = ADW_BUTTON_ROW (adw_button_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->add_row), P_("Add Phone…"));
    adw_button_row_set_start_icon_name (self->add_row, "list-add-symbolic");
    g_signal_connect_object (self->add_row, "activated", G_CALLBACK (add_activated_cb), self->group, 0);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->add_row));

    page = adw_preferences_page_new ();
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (page), self->group);
    cc_panel_add_subpage (panel, CC_PLINIUS_SECURECALL_TAG,
                          cc_plinius_subpage_new (page, P_("Encrypted Calls"), CC_PLINIUS_SECURECALL_TAG));

    row = g_object_new (CC_TYPE_LIST_ROW, "show-arrow", TRUE, "icon-name", "channel-secure-symbolic", "action-name",
                        "navigation.push", NULL);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Encrypted Calls"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), P_("End to end between PocketArch phones"));
    gtk_actionable_set_action_target (GTK_ACTIONABLE (row), "s", CC_PLINIUS_SECURECALL_TAG);
    g_object_bind_property (self->group, "visible", row, "visible", G_BINDING_SYNC_CREATE);

    /* For a key handed to the panel; the group may go before it */
    ref = g_new0 (GWeakRef, 1);
    g_weak_ref_init (ref, self->group);
    g_object_set_data_full (G_OBJECT (panel), "plinius-securecall-group", ref, weak_ref_free);

    g_dbus_connection_call (self->bus, SC_NAME, SC_PATH, PROPERTIES, "GetAll", g_variant_new ("(s)", SC_INTERFACE),
                            G_VARIANT_TYPE ("(a{sv})"), G_DBUS_CALL_FLAGS_NONE, TIMEOUT_MS, self->cancellable,
                            properties_cb, g_object_ref (self->group));
    return row;
}
