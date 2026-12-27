/*
 * cc-plinius-power-options.c
 *
 * Plinius: "Power Options", a page of the Battery page.
 * - GNOME's Power Mode and Automatic Power Saver, moved here from the Battery page.
 * - "While Saving Power": what is off while the mode is Power Saver. The switches are the settings
 *   of pocketarch-power-saver (org.pocketarch.power-saver), a service of the session that does the
 *   switching and puts everything back; each shows only where the phone has something to switch.
 * - Rows to the pages with the other settings that cost power: a setting has one place only.
 * The row on the Battery page names the mode that is on.
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-power-options"

#include <glib/gi18n.h>

#include "cc-list-row.h"
#include "cc-plinius-power-options.h"
#include "cc-plinius-widgets.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define SAVER_SCHEMA "org.pocketarch.power-saver"
#define DISPLAY_SCHEMA "org.plinius.display"
#define AMBIENT_SCHEMA "org.plinius.ambient"
#define OPTIONS_TAG "plinius-power-options"

#define DISPLAY_CONFIG_NAME "org.gnome.Mutter.DisplayConfig"
#define DISPLAY_CONFIG_PATH "/org/gnome/Mutter/DisplayConfig"
#define MM_NAME "org.freedesktop.ModemManager1"
#define MM_PATH "/org/freedesktop/ModemManager1"

/* As in pocketarch-power-saver: "60 Hz" modes come as 59.95 or 60.02; MMModemMode */
#define LOW_RATE 60.5
#define MODE_4G (1u << 3)
#define MODE_5G (1u << 4)

typedef struct {
    GSettings *settings; /* NULL without pocketarch-power-saver */
    GCancellable *cancellable;
    GtkWidget *rate_row, *lte_row; /* NULL without the settings */
    GtkWidget *mobile_row;
} OptionsPage;

static void
options_page_free (OptionsPage *self)
{
    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_object (&self->settings);
    g_free (self);
}

static gboolean
schema_has_key (const char *schema_id, const char *key)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, schema_id, TRUE) : NULL;

    return schema != NULL && g_settings_schema_has_key (schema, key);
}

/* ----- What the phone can do ----- */

/* Whether the built-in display (of GetCurrentState's monitors) has a mode of 60 Hz and a faster one */
static gboolean
display_can_go_lower (GVariant *monitors)
{
    for (gsize i = 0; i < g_variant_n_children (monitors); i++) {
        g_autoptr(GVariant) modes = NULL;
        g_autoptr(GVariant) properties = NULL;
        gboolean builtin = FALSE, low = FALSE, fast = FALSE;

        g_variant_get_child (monitors, i, "((ssss)@a(siiddada{sv})@a{sv})", NULL, NULL, NULL, NULL, &modes, &properties);
        if (!g_variant_lookup (properties, "is-builtin", "b", &builtin) || !builtin)
            continue;
        for (gsize k = 0; k < g_variant_n_children (modes); k++) {
            double rate;

            g_variant_get_child (modes, k, "(siiddada{sv})", NULL, NULL, NULL, &rate, NULL, NULL, NULL);
            low |= rate <= LOW_RATE;
            fast |= rate > LOW_RATE;
        }
        return low && fast;
    }
    return FALSE;
}

static void
on_display_state (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) state = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    g_autoptr(GVariant) monitors = NULL;
    OptionsPage *self = data;

    /* Cancelled: the page is gone. Otherwise no display to ask, and the row stays hidden */
    if (state == NULL)
        return;
    monitors = g_variant_get_child_value (state, 1);
    gtk_widget_set_visible (self->rate_row, display_can_go_lower (monitors));
}

/* Whether a modem of the SupportedModes @modes may use 5G and may do without */
static gboolean
modem_can_go_lower (GVariant *modes)
{
    gboolean with = FALSE, without = FALSE;

    for (gsize i = 0; modes && i < g_variant_n_children (modes); i++) {
        guint32 allowed, preferred;

        g_variant_get_child (modes, i, "(uu)", &allowed, &preferred);
        with |= (allowed & MODE_5G) != 0;
        without |= (allowed & MODE_4G) && !(allowed & MODE_5G);
    }
    return with && without;
}

static void
on_modems (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, NULL);
    g_autoptr(GVariant) objects = NULL;
    OptionsPage *self = data;
    gboolean any = FALSE, lower = FALSE;

    if (reply == NULL)
        return;
    objects = g_variant_get_child_value (reply, 0);
    for (gsize i = 0; i < g_variant_n_children (objects); i++) {
        g_autoptr(GVariant) interfaces = NULL;
        g_autoptr(GVariant) modem = NULL;
        g_autoptr(GVariant) modes = NULL;

        g_variant_get_child (objects, i, "{&o@a{sa{sv}}}", NULL, &interfaces);
        modem = g_variant_lookup_value (interfaces, MM_NAME ".Modem", G_VARIANT_TYPE_VARDICT);
        if (modem == NULL)
            continue;
        any = TRUE;
        modes = g_variant_lookup_value (modem, "SupportedModes", G_VARIANT_TYPE ("a(uu)"));
        lower |= modem_can_go_lower (modes);
    }
    gtk_widget_set_visible (self->mobile_row, any);
    if (self->lte_row)
        gtk_widget_set_visible (self->lte_row, lower);
}

/* Asked each time the page opens, without holding it up */
static void
on_showing (OptionsPage *self)
{
    g_autoptr(GDBusConnection) session = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, NULL);
    g_autoptr(GDBusConnection) system = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, NULL);

    if (session && self->rate_row)
        g_dbus_connection_call (session, DISPLAY_CONFIG_NAME, DISPLAY_CONFIG_PATH, DISPLAY_CONFIG_NAME,
                                "GetCurrentState", NULL,
                                G_VARIANT_TYPE ("(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})"),
                                G_DBUS_CALL_FLAGS_NO_AUTO_START, -1, self->cancellable, on_display_state, self);
    if (system)
        g_dbus_connection_call (system, MM_NAME, MM_PATH, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
                                NULL, G_VARIANT_TYPE ("(a{oa{sa{sv}}})"), G_DBUS_CALL_FLAGS_NO_AUTO_START, -1,
                                self->cancellable, on_modems, self);
}

/* ----- The page ----- */

static GtkWidget *
add_switch (OptionsPage *self, AdwPreferencesGroup *group, const char *key, const char *title, const char *subtitle,
            gboolean visible)
{
    GtkWidget *row = adw_switch_row_new ();

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    g_settings_bind (self->settings, key, row, "active", G_SETTINGS_BIND_DEFAULT);
    gtk_widget_set_visible (row, visible);
    adw_preferences_group_add (group, row);
    return row;
}

static void
add_saving_group (OptionsPage *self, AdwPreferencesPage *prefs)
{
    AdwPreferencesGroup *group;

    if (!schema_has_key (SAVER_SCHEMA, "no-5g"))
        return;
    self->settings = g_settings_new (SAVER_SCHEMA);

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (group, P_("While Saving Power"));
    adw_preferences_group_set_description (group, P_("Applies as long as the power saver is on. Afterwards everything is as before."));
    add_switch (self, group, "always-on-display-off", P_("Turn Off Always-On Display"),
                P_("The screen goes fully dark instead"), schema_has_key (DISPLAY_SCHEMA, "always-on-display"));
    add_switch (self, group, "live-background-off", P_("Turn Off Animated Background"),
                P_("No effects, videos or 360° photos, only the background picture"),
                schema_has_key (AMBIENT_SCHEMA, "effect"));
    self->rate_row = add_switch (self, group, "low-refresh-rate", P_("Limit Refresh Rate to 60 Hz"),
                                 P_("Movements look less smooth"), FALSE);
    self->lte_row = add_switch (self, group, "no-5g", P_("LTE Instead of 5G"),
                                P_("Mobile data drops out briefly when switching"), FALSE);
    adw_preferences_page_add (prefs, group);
}

/* A row to another panel, or to its page @page */
static GtkWidget *
panel_row_new (const char *panel_id, const char *page, const char *icon, const char *title, const char *subtitle)
{
    GVariantBuilder parameters;
    GtkWidget *row = g_object_new (CC_TYPE_LIST_ROW, "show-arrow", TRUE, "icon-name", icon, "title", title,
                                   "subtitle", subtitle, NULL);

    g_variant_builder_init (&parameters, G_VARIANT_TYPE ("av"));
    if (page)
        g_variant_builder_add (&parameters, "v", g_variant_new_string (page));
    gtk_actionable_set_action_target (GTK_ACTIONABLE (row), "(sav)", panel_id, &parameters);
    gtk_actionable_set_action_name (GTK_ACTIONABLE (row), "app.launch-panel");
    return row;
}

static void
add_panels_group (OptionsPage *self, AdwPreferencesPage *prefs)
{
    AdwPreferencesGroup *group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());

    adw_preferences_group_set_title (group, P_("More Settings That Affect Power"));
    adw_preferences_group_add (group, panel_row_new ("display", NULL, "org.gnome.Settings-display-symbolic",
                                                     P_("Display"), P_("Brightness, screen off, refresh rate, always-on display")));
    self->mobile_row = panel_row_new ("wwan", NULL, "org.gnome.Settings-mobile-network-symbolic", P_("Mobile Network"),
                                      P_("5G or LTE"));
    gtk_widget_set_visible (self->mobile_row, FALSE);
    adw_preferences_group_add (group, self->mobile_row);
    adw_preferences_group_add (group, panel_row_new ("privacy", "location",
                                                     "org.gnome.Settings-location-access-symbolic", P_("Location"),
                                                     P_("GPS and contributing to beaconDB")));
    adw_preferences_page_add (prefs, group);
}

/* ----- The row on the Battery page ----- */

static void
update_subtitle (GtkWidget *row, GVariant *changed, GStrv invalidated, GDBusProxy *profiles)
{
    g_autoptr(GVariant) value = g_dbus_proxy_get_cached_property (profiles, "ActiveProfile");
    const char *profile = value ? g_variant_get_string (value, NULL) : "";
    const char *text = "";
    g_auto(GStrv) parts = NULL;
    g_autofree char *plain = NULL;

    /* GNOME's names and translations (cc-power-profile-row.c), without the mnemonic */
    if (g_str_equal (profile, "power-saver"))
        text = C_("Power profile", "P_ower Saver");
    else if (g_str_equal (profile, "balanced"))
        text = C_("Power profile", "Ba_lanced");
    else if (g_str_equal (profile, "performance"))
        text = C_("Power profile", "P_erformance");
    parts = g_strsplit (text, "_", -1);
    plain = g_strjoinv ("", parts);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), plain);
}

/**
 * cc_plinius_power_options_row_new:
 * @panel: the Battery panel, which gets the page
 * @from: the page that holds the groups now
 * @mode_group: GNOME's Power Mode
 * @saver_group: GNOME's group with Automatic Power Saver
 * @profiles: (nullable): the power profile service
 *
 * Moves both groups to the page Power Options.
 *
 * Returns: (transfer floating) (nullable): the row that opens the page; %NULL without the power
 * profile service, the groups then stay where they are
 */
GtkWidget *
cc_plinius_power_options_row_new (CcPanel *panel, AdwPreferencesPage *from, AdwPreferencesGroup *mode_group,
                                  AdwPreferencesGroup *saver_group, GDBusProxy *profiles)
{
    AdwPreferencesPage *prefs;
    AdwNavigationPage *page;
    OptionsPage *self;
    GtkWidget *row;

    if (profiles == NULL)
        return NULL;

    self = g_new0 (OptionsPage, 1);
    self->cancellable = g_cancellable_new ();
    prefs = ADW_PREFERENCES_PAGE (adw_preferences_page_new ());

    g_object_ref (mode_group);
    adw_preferences_page_remove (from, mode_group);
    adw_preferences_page_add (prefs, mode_group);
    g_object_unref (mode_group);
    g_object_ref (saver_group);
    adw_preferences_page_remove (from, saver_group);
    adw_preferences_page_add (prefs, saver_group);
    g_object_unref (saver_group);
    /* Right below the modes it switches */
    adw_preferences_group_set_title (saver_group, "");

    add_saving_group (self, prefs);
    add_panels_group (self, prefs);

    page = cc_plinius_subpage_new (GTK_WIDGET (prefs), P_("Power Options"), OPTIONS_TAG);
    g_object_set_data_full (G_OBJECT (page), OPTIONS_TAG, self, (GDestroyNotify) options_page_free);
    g_signal_connect_swapped (page, "showing", G_CALLBACK (on_showing), self);
    cc_panel_add_subpage (panel, OPTIONS_TAG, page);

    row = g_object_new (CC_TYPE_LIST_ROW, "show-arrow", TRUE, "use-underline", TRUE, "icon-name",
                        "power-saving-symbolic", "action-name", "navigation.push", NULL);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Power _Options"));
    gtk_actionable_set_action_target (GTK_ACTIONABLE (row), "s", OPTIONS_TAG);
    g_signal_connect_object (profiles, "g-properties-changed", G_CALLBACK (update_subtitle), row, G_CONNECT_SWAPPED);
    update_subtitle (row, NULL, NULL, profiles);
    return row;
}
