/*
 * cc-plinius-bt-contacts.c
 *
 * Plinius: "Contacts" on the Bluetooth panel, a row at its top that opens a page with a
 * switch for each device that asked for the contacts over Bluetooth (PBAP), as a car does to
 * show who is calling. The Privacy panel has the same row below Cameras.
 *
 * obexd (pocketarch-bluez-obex, patch 0004) serves the phone book only to devices allowed in
 * $XDG_DATA_HOME/plinius/bluetooth-contacts:
 *
 *   [devices]
 *   AA:BB:CC:DD:EE:FF=true      allowed
 *   11:22:33:44:55:66=false     refused
 *
 * While the Bluetooth panel is open, a car or hands-free set that has just been paired gets the
 * question in a dialog, so the answer is there before it asks for the phone book. A device not
 * listed in the file is refused, and plinius-pbap-ask asks the user in a notification; the
 * answer goes into the same file. The page shows the file, and switched off the paired devices
 * not decided yet that could ask. It changes single entries: it reads the file again before each
 * change, so an answer given meanwhile is kept. obexd reads the file at each connection, so a
 * change applies when the device connects next.
 *
 * The names come from BlueZ (Device1.Alias); a device BlueZ no longer knows shows its address.
 * Nothing of this shows without pocketarch-bluez-obex. Our own strings use the gettext domain
 * plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-bt-contacts"

#include "cc-plinius-bt-contacts.h"
#include "cc-plinius-auracast.h"

#include <errno.h>
#include <string.h>
#include <glib/gstdio.h>

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

/* Installed by pocketarch-bluez-obex together with the obexd that reads the file */
#define PBAP_ASK "/usr/lib/bluetooth/plinius-pbap-ask"
#define GROUP "devices"

/* The profiles of a device that shows calls: Hands-Free, and the phone book's reading side */
#define UUID_HANDS_FREE "0000111e-0000-1000-8000-00805f9b34fb"
#define UUID_PBAP_CLIENT "0000112e-0000-1000-8000-00805f9b34fb"

static char *
store_path (void)
{
    return g_build_filename (g_get_user_data_dir (), "plinius", "bluetooth-contacts", NULL);
}

static gboolean
valid_address (const char *address)
{
    if (strlen (address) != 17)
        return FALSE;
    for (guint i = 0; i < 17; i++) {
        if (i % 3 == 2 ? address[i] != ':' : !g_ascii_isxdigit (address[i]) || g_ascii_islower (address[i]))
            return FALSE;
    }
    return TRUE;
}

/* Set ADDRESS to ALLOWED in the file as it is now, readable by the user only (as
 * plinius-pbap-ask writes it) */
static gboolean
store_set (const char *address, gboolean allowed, GError **error)
{
    g_autofree char *path = store_path ();
    g_autofree char *dir = g_path_get_dirname (path);
    g_autoptr(GKeyFile) kf = g_key_file_new ();
    g_autoptr(GError) load_error = NULL;
    g_autofree char *data = NULL;
    gsize length;

    if (!g_key_file_load_from_file (kf, path, G_KEY_FILE_KEEP_COMMENTS, &load_error) &&
        !g_error_matches (load_error, G_FILE_ERROR, G_FILE_ERROR_NOENT)) {
        /* A file that does not parse is not overwritten: it may hold decisions */
        g_propagate_error (error, g_steal_pointer (&load_error));
        return FALSE;
    }
    g_key_file_set_boolean (kf, GROUP, address, allowed);
    data = g_key_file_to_data (kf, &length, NULL);
    if (g_mkdir_with_parents (dir, 0700) != 0) {
        int saved = errno;

        g_set_error (error, G_FILE_ERROR, g_file_error_from_errno (saved), "%s: %s", dir, g_strerror (saved));
        return FALSE;
    }
    return g_file_set_contents_full (path, data, length, G_FILE_SET_CONTENTS_CONSISTENT, 0600, error);
}

/* Whether obexd finds a decision on ADDRESS in the file */
static gboolean
store_decided (const char *address)
{
    g_autofree char *path = store_path ();
    g_autoptr(GKeyFile) kf = g_key_file_new ();
    g_autoptr(GError) error = NULL;

    if (!g_key_file_load_from_file (kf, path, G_KEY_FILE_NONE, NULL))
        return FALSE;
    g_key_file_get_boolean (kf, GROUP, address, &error);
    return error == NULL;
}

/* DEVICE: the properties of a Device1 */
static gboolean
device_has_uuid (GVariant *device, const char *uuid)
{
    g_autofree const char **uuids = NULL;

    return g_variant_lookup (device, "UUIDs", "^a&s", &uuids) && g_strv_contains (uuids, uuid);
}

/* A car or a hands-free set by its class (audio/video: hands-free, car audio), or a device that
 * says it reads phone books. Headphones have Hands-Free as well, but another class */
static gboolean
device_reads_contacts (GVariant *device)
{
    guint32 class = 0;

    if (device_has_uuid (device, UUID_PBAP_CLIENT))
        return TRUE;
    g_variant_lookup (device, "Class", "u", &class);
    return ((class >> 8) & 0x1f) == 4 && (((class >> 2) & 0x3f) == 2 || ((class >> 2) & 0x3f) == 8);
}

typedef struct {
    AdwPreferencesGroup *group;
    GPtrArray *rows;
    /* address -> alias, from BlueZ */
    GHashTable *names;
    /* The addresses of paired devices that could ask, from BlueZ */
    GHashTable *candidates;
} Page;

static void
page_free (Page *page)
{
    g_clear_pointer (&page->rows, g_ptr_array_unref);
    g_clear_pointer (&page->names, g_hash_table_unref);
    g_clear_pointer (&page->candidates, g_hash_table_unref);
    g_free (page);
}

typedef struct {
    char *address;
    char *name;
    gboolean allowed;
} Entry;

static void
entry_free (Entry *entry)
{
    g_free (entry->address);
    g_free (entry->name);
    g_free (entry);
}

static int
entry_compare (gconstpointer a, gconstpointer b)
{
    const Entry *x = *(Entry **) a, *y = *(Entry **) b;

    return g_utf8_collate (x->name, y->name);
}

static void
add_entry (Page *page, GPtrArray *entries, const char *address, gboolean allowed)
{
    const char *name = g_hash_table_lookup (page->names, address);
    Entry *entry = g_new0 (Entry, 1);

    entry->address = g_strdup (address);
    entry->name = g_strdup (name && *name ? name : address);
    entry->allowed = allowed;
    g_ptr_array_add (entries, entry);
}

static void switch_changed (AdwSwitchRow *row, GParamSpec *pspec, gpointer data);

/* Sets the row back to what the file still says, once GTK is done with the user's change */
static gboolean
switch_revert_cb (gpointer data)
{
    AdwSwitchRow *row = data;

    g_signal_handlers_block_by_func (row, switch_changed, NULL);
    adw_switch_row_set_active (row, GPOINTER_TO_INT (g_object_get_data (G_OBJECT (row), "plinius-kept")));
    g_signal_handlers_unblock_by_func (row, switch_changed, NULL);
    return G_SOURCE_REMOVE;
}

static void
switch_changed (AdwSwitchRow *row, GParamSpec *pspec, gpointer data)
{
    const char *address = g_object_get_data (G_OBJECT (row), "plinius-address");
    gboolean active = adw_switch_row_get_active (row);
    g_autoptr(GError) error = NULL;

    if (store_set (address, active, &error))
        return;
    g_warning ("Could not keep the contacts permission of %s: %s", address, error->message);
    /* Not inside this handler: AdwSwitchRow would notify again at once, endlessly */
    g_object_set_data (G_OBJECT (row), "plinius-kept", GINT_TO_POINTER (!active));
    g_idle_add_full (G_PRIORITY_DEFAULT_IDLE, switch_revert_cb, g_object_ref (row), g_object_unref);
}

/* The rows from the file as it is now, named after BlueZ' devices */
static void
page_fill (Page *page)
{
    g_autofree char *path = store_path ();
    g_autoptr(GKeyFile) kf = g_key_file_new ();
    g_auto(GStrv) keys = NULL;
    g_autoptr(GPtrArray) entries = g_ptr_array_new_with_free_func ((GDestroyNotify) entry_free);
    GHashTableIter candidates;
    gpointer candidate;

    for (guint i = 0; i < page->rows->len; i++)
        adw_preferences_group_remove (page->group, g_ptr_array_index (page->rows, i));
    g_ptr_array_set_size (page->rows, 0);

    if (g_key_file_load_from_file (kf, path, G_KEY_FILE_NONE, NULL))
        keys = g_key_file_get_keys (kf, GROUP, NULL, NULL);
    for (guint i = 0; keys && keys[i]; i++) {
        g_autoptr(GError) error = NULL;
        gboolean allowed = g_key_file_get_boolean (kf, GROUP, keys[i], &error);

        /* obexd takes only these; anything else would be a switch that does nothing */
        if (error || !valid_address (keys[i]))
            continue;
        add_entry (page, entries, keys[i], allowed);
        g_hash_table_remove (page->candidates, keys[i]);
    }
    /* Not decided yet: obexd refuses them until they are switched on or the question is answered */
    g_hash_table_iter_init (&candidates, page->candidates);
    while (g_hash_table_iter_next (&candidates, &candidate, NULL))
        add_entry (page, entries, candidate, FALSE);
    g_ptr_array_sort (entries, entry_compare);

    for (guint i = 0; i < entries->len; i++) {
        Entry *entry = g_ptr_array_index (entries, i);
        AdwSwitchRow *row = ADW_SWITCH_ROW (adw_switch_row_new ());

        adw_preferences_row_set_use_markup (ADW_PREFERENCES_ROW (row), FALSE);
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), entry->name);
        if (!g_str_equal (entry->name, entry->address))
            adw_action_row_set_subtitle (ADW_ACTION_ROW (row), entry->address);
        adw_switch_row_set_active (row, entry->allowed);
        g_object_set_data_full (G_OBJECT (row), "plinius-address", g_strdup (entry->address), g_free);
        g_signal_connect (row, "notify::active", G_CALLBACK (switch_changed), NULL);
        adw_preferences_group_add (page->group, GTK_WIDGET (row));
        g_ptr_array_add (page->rows, row);
    }
    if (entries->len == 0) {
        GtkWidget *row = adw_action_row_new ();

        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("No device has asked for the contacts yet"));
        gtk_widget_add_css_class (row, "dim-label");
        adw_preferences_group_add (page->group, row);
        g_ptr_array_add (page->rows, row);
    }
}

/* BlueZ' answer: the names of the devices it knows, then the rows (with addresses only if
 * BlueZ does not answer) */
static void
names_received (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(AdwPreferencesGroup) group = data;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, NULL);
    Page *page = g_object_get_data (G_OBJECT (group), "plinius-page");
    g_autoptr(GVariantIter) objects = NULL;
    GVariant *interfaces;

    if (page == NULL)
        return;
    if (reply) {
        g_variant_get (reply, "(a{oa{sa{sv}}})", &objects);
        while (g_variant_iter_loop (objects, "{&o@a{sa{sv}}}", NULL, &interfaces)) {
            g_autoptr(GVariant) device = g_variant_lookup_value (interfaces, "org.bluez.Device1", G_VARIANT_TYPE_VARDICT);
            const char *address = NULL, *alias = NULL;
            gboolean paired = FALSE;

            if (!device || !g_variant_lookup (device, "Address", "&s", &address))
                continue;
            if (g_variant_lookup (device, "Alias", "&s", &alias) && !g_hash_table_contains (page->names, address))
                g_hash_table_insert (page->names, g_strdup (address), g_strdup (alias));
            /* Headphones too: some car kits have their class */
            if (g_variant_lookup (device, "Paired", "b", &paired) && paired && valid_address (address) &&
                (device_reads_contacts (device) || device_has_uuid (device, UUID_HANDS_FREE)))
                g_hash_table_add (page->candidates, g_strdup (address));
        }
    }
    page_fill (page);
}

static void
page_showing (AdwNavigationPage *navigation_page, gpointer data)
{
    AdwPreferencesGroup *group = data;
    Page *page = g_object_get_data (G_OBJECT (group), "plinius-page");
    g_autoptr(GDBusConnection) bus = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, NULL);

    /* A notification may have been answered since the page was last shown */
    g_hash_table_remove_all (page->candidates);
    if (bus == NULL) {
        page_fill (page);
        return;
    }
    g_hash_table_remove_all (page->names);
    g_dbus_connection_call (bus, "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", NULL,
                            G_VARIANT_TYPE ("(a{oa{sa{sv}}})"), G_DBUS_CALL_FLAGS_NONE, 5000, NULL, names_received,
                            g_object_ref (group));
}

static AdwNavigationPage *
contacts_page_new (void)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *prefs = adw_preferences_page_new ();
    AdwPreferencesGroup *group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    AdwNavigationPage *navigation_page = adw_navigation_page_new (toolbar, P_("Contacts"));
    Page *page = g_new0 (Page, 1);

    page->group = group;
    page->rows = g_ptr_array_new ();
    page->names = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, g_free);
    page->candidates = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    g_object_set_data_full (G_OBJECT (group), "plinius-page", page, (GDestroyNotify) page_free);

    adw_preferences_group_set_title (group, P_("Devices"));
    adw_preferences_group_set_description (
        group, P_("Devices switched on here may read your contacts over Bluetooth, a car for example to show who is "
                  "calling. A new device asks first. Changes apply when the device connects again."));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), group);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), prefs);
    g_signal_connect (navigation_page, "showing", G_CALLBACK (page_showing), group);
    return navigation_page;
}

static void
row_activated (AdwActionRow *row, CcPanel *panel)
{
    cc_panel_push_subpage (panel, contacts_page_new ());
}

/* The row to the page; on the Privacy page it says that it is about Bluetooth */
GtkWidget *
cc_plinius_bt_contacts_row_new (CcPanel *panel, gboolean on_privacy)
{
    GtkWidget *row;

    if (!g_file_test (PBAP_ASK, G_FILE_TEST_IS_EXECUTABLE))
        return NULL;
    row = adw_action_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Contacts"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), on_privacy ? P_("Which Bluetooth devices may read them")
                                                                  : P_("Which devices may read them"));
    adw_action_row_add_prefix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("x-office-address-book-symbolic"));
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    g_signal_connect (row, "activated", G_CALLBACK (row_activated), panel);
    return row;
}

/* The question right after pairing */
typedef struct {
    CcPanel *panel;
    GDBusConnection *bus;
    guint subscription;
    GCancellable *cancellable;
    /* Object paths of the devices paired since the panel opened that were not asked about yet */
    GHashTable *fresh;
} Watch;

static void
watch_free (Watch *watch)
{
    g_cancellable_cancel (watch->cancellable);
    g_dbus_connection_signal_unsubscribe (watch->bus, watch->subscription);
    g_object_unref (watch->cancellable);
    g_object_unref (watch->bus);
    g_hash_table_unref (watch->fresh);
    g_free (watch);
}

static void
question_answered (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autofree char *address = data;
    const char *response = adw_alert_dialog_choose_finish (ADW_ALERT_DIALOG (source), result);
    g_autoptr(GError) error = NULL;

    /* Closed without an answer: plinius-pbap-ask asks when the device wants the contacts */
    if (g_str_equal (response, "close"))
        return;
    if (!store_set (address, g_str_equal (response, "allow"), &error))
        g_warning ("Could not keep the contacts permission of %s: %s", address, error->message);
}

static void
ask_contacts (CcPanel *panel, const char *address, const char *name)
{
    g_autofree char *heading = g_strdup_printf (P_("Share Contacts with “%s”?"), name);
    g_autofree char *body = g_strdup_printf (
        P_("“%s” can then show who is calling and call your contacts. You can change this under Contacts."), name);
    AdwAlertDialog *dialog = ADW_ALERT_DIALOG (adw_alert_dialog_new (heading, body));

    adw_alert_dialog_add_responses (dialog, "deny", P_("Don't Allow"), "allow", P_("Allow"), NULL);
    adw_alert_dialog_set_response_appearance (dialog, "allow", ADW_RESPONSE_SUGGESTED);
    adw_alert_dialog_choose (dialog, GTK_WIDGET (panel), NULL, question_answered, g_strdup (address));
}

typedef struct {
    Watch *watch;
    char *path;
} Check;

static void
paired_device_received (GObject *source, GAsyncResult *result, gpointer data)
{
    Check *check = data;
    Watch *watch = check->watch;
    g_autofree char *path = check->path;
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    g_autoptr(GVariant) device = NULL;
    const char *address = NULL, *alias = NULL;

    g_free (check);
    /* Cancelled: the panel is gone, and the watch with it. Another error: the device is */
    if (reply == NULL)
        return;
    device = g_variant_get_child_value (reply, 0);
    /* Not (yet) known as one that reads contacts: its services may still come */
    if (!device_reads_contacts (device) || !g_variant_lookup (device, "Address", "&s", &address) ||
        !valid_address (address) || !g_hash_table_remove (watch->fresh, path))
        return;
    if (store_decided (address))
        return;
    g_variant_lookup (device, "Alias", "&s", &alias);
    ask_contacts (watch->panel, address, alias && *alias ? alias : address);
}

static void
device_changed (GDBusConnection *bus, const char *sender, const char *path, const char *interface, const char *signal,
                GVariant *parameters, gpointer data)
{
    Watch *watch = data;
    g_autoptr(GVariant) changed = NULL;
    g_autoptr(GVariant) uuids = NULL;
    gboolean paired = FALSE, has_paired;
    Check *check;

    if (!g_variant_is_of_type (parameters, G_VARIANT_TYPE ("(sa{sv}as)")))
        return;
    changed = g_variant_get_child_value (parameters, 1);
    has_paired = g_variant_lookup (changed, "Paired", "b", &paired);
    uuids = g_variant_lookup_value (changed, "UUIDs", NULL);
    if (has_paired && paired)
        g_hash_table_add (watch->fresh, g_strdup (path));
    else if (has_paired)
        g_hash_table_remove (watch->fresh, path);
    if ((!has_paired && !uuids) || !g_hash_table_contains (watch->fresh, path))
        return;
    check = g_new0 (Check, 1);
    check->watch = watch;
    check->path = g_strdup (path);
    g_dbus_connection_call (bus, "org.bluez", path, "org.freedesktop.DBus.Properties", "GetAll",
                            g_variant_new ("(s)", "org.bluez.Device1"), G_VARIANT_TYPE ("(a{sv})"),
                            G_DBUS_CALL_FLAGS_NONE, 5000, watch->cancellable, paired_device_received, check);
}

static void
watch_pairing (CcPanel *panel)
{
    g_autoptr(GDBusConnection) bus = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, NULL);
    Watch *watch;

    if (bus == NULL)
        return;
    watch = g_new0 (Watch, 1);
    watch->panel = panel;
    watch->bus = g_steal_pointer (&bus);
    watch->cancellable = g_cancellable_new ();
    watch->fresh = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    watch->subscription = g_dbus_connection_signal_subscribe (
        watch->bus, "org.bluez", "org.freedesktop.DBus.Properties", "PropertiesChanged", NULL, "org.bluez.Device1",
        G_DBUS_SIGNAL_FLAGS_NONE, device_changed, watch, NULL);
    g_object_set_data_full (G_OBJECT (panel), "plinius-contacts-watch", watch, (GDestroyNotify) watch_free);
}

/* Below the header bar, so that they show also with Bluetooth off: Contacts and Share Audio
 * (cc-plinius-auracast.c), each only with its package */
void
cc_plinius_bt_contacts_add (CcPanel *panel, AdwToolbarView *toolbar)
{
    GtkWidget *list, *row, *share;

    row = cc_plinius_bt_contacts_row_new (panel, FALSE);
    share = cc_plinius_auracast_row_new (panel);
    if (row != NULL)
        watch_pairing (panel);
    if (row == NULL && share == NULL)
        return;
    list = gtk_list_box_new ();
    gtk_list_box_set_selection_mode (GTK_LIST_BOX (list), GTK_SELECTION_NONE);
    gtk_widget_add_css_class (list, "boxed-list");
    gtk_widget_set_margin_start (list, 12);
    gtk_widget_set_margin_end (list, 12);
    gtk_widget_set_margin_top (list, 12);
    gtk_widget_set_margin_bottom (list, 6);
    if (row != NULL)
        gtk_list_box_append (GTK_LIST_BOX (list), row);
    if (share != NULL)
        gtk_list_box_append (GTK_LIST_BOX (list), share);
    adw_toolbar_view_add_top_bar (toolbar, list);
}
