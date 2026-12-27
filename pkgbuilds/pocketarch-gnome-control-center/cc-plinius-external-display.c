/*
 * cc-plinius-external-display.c
 *
 * Plinius: the Displays page of a phone with a port for a monitor (DisplayPort over USB-C, HDMI;
 * a DRM connector of that kind in /sys/class/drm). The page then has two rows only: "Phone
 * Display", which opens the phone's own settings (GNOME's, with ours of cc-plinius-display.c),
 * and "External Display", which opens this page:
 * - the monitor that is plugged in (name, resolution and refresh rate as Phosh's DisplayConfig
 *   tells them), or that none is;
 * - its resolution and refresh rate, chosen among the modes the monitor offers. The choice is kept
 *   for this type of monitor (vendor and product of its EDID) in monitor-resolutions, and
 *   plinius-desktop-session sets it now and whenever such a monitor is plugged in;
 * - what it shows: a screen of its own, or the phone's screen mirrored (turned and scaled to fit);
 * - the desktop on a screen of its own: Phosh's apps with a taskbar, GNOME's shell (nested in a
 *   window of mutter-devkit, GNOME has no X session), labwc or Sway (nested in a window of
 *   phoc's as well), each drawn on the GPU, or an X session found in /usr/share/xsessions (XFCE and whatever else is
 *   installed). GNOME, labwc, Sway and XFCE are offered also when they are not installed:
 *   choosing one installs it first ("pkexec plinius-pkg install", the PIN).
 * plinius-desktop-session --monitor (pocketarch-desktop) shows what is set, at once; the settings
 * are its keys monitor-mode, monitor-session and monitor-resolutions in org.plinius.desktop.
 *
 * A phone without such a port (the Plinius) or without pocketarch-desktop's keys keeps GNOME's
 * page as it is. Our own strings use the gettext domain plinius-control-center.
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-external-display"

#include "cc-plinius-external-display.h"

#include <glib/gi18n.h>

#include "cc-plinius-pkg.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#ifndef CC_PLINIUS_DRM_DIR
#define CC_PLINIUS_DRM_DIR "/sys/class/drm"
#endif
#ifndef CC_PLINIUS_XSESSIONS_DIR
#define CC_PLINIUS_XSESSIONS_DIR "/usr/share/xsessions"
#endif
#ifndef CC_PLINIUS_GNOME_SHELL
#define CC_PLINIUS_GNOME_SHELL "/usr/bin/gnome-shell"
#endif
#ifndef CC_PLINIUS_MUTTER_DEVKIT
#define CC_PLINIUS_MUTTER_DEVKIT "/usr/lib/mutter-devkit"
#endif
#ifndef CC_PLINIUS_LABWC
#define CC_PLINIUS_LABWC "/usr/bin/labwc"
#endif
#ifndef CC_PLINIUS_SWAY
#define CC_PLINIUS_SWAY "/usr/bin/sway"
#endif
#ifndef CC_PLINIUS_PKG_TOOL
#define CC_PLINIUS_PKG_TOOL "/usr/lib/plinius-software/plinius-pkg"
#endif

#define DESKTOP_SCHEMA "org.plinius.desktop"
#define MODE_KEY       "monitor-mode"
#define SESSION_KEY    "monitor-session"
#define MODES_KEY      "monitor-resolutions"
#define PHOSH          "phosh"
#define GNOME          "gnome"
#define LABWC          "labwc"
#define SWAY           "sway"
#define XFCE           "xfce"

/* Narrower modes are not offered: the desktop does not fit them */
#define MIN_WIDTH 1024
/* Refresh rates closer than this count as the same when the resolution changes (59.95 and 60 Hz) */
#define SAME_RATE 1000

/* What resolutions are called besides their numbers */
static const struct {
    int width;
    int height;
    const char *name;
} resolution_names[] = {
    { 1280, 720, "720p" }, { 1920, 1080, "1080p" }, { 2560, 1440, "2K" },
    { 3840, 2160, "4K" }, { 5120, 2880, "5K" }, { 7680, 4320, "8K" },
};

/* The kinds of connector a monitor is plugged into: card0-DP-1, card0-HDMI-A-1 */
static const char *const connector_kinds[] = { "-DP-", "-HDMI-", "-DVI-", NULL };

/* XFCE without the parts that would act for the phone (xfce4-power-manager: the power key,
 * suspend; thunar-volman: memory cards); with Agata, the theme pocketarch-desktop sets for it */
static const char *const xfce_packages[] = {
    "xfce4-session", "xfwm4", "xfce4-panel", "xfdesktop", "xfce4-settings", "xfconf",
    "thunar", "tumbler", "xfce4-terminal", "xfce4-appfinder", "agata-gtk-theme", NULL
};

/* GNOME's shell comes with Phosh; the window it runs nested in does not */
static const char *const gnome_packages[] = { "gnome-shell", "mutter-devkit", NULL };

/* labwc and Sway with the terminal their defaults open; Sway's also with its background and
 * its program menu. labwc's bar is Waybar, which pocketarch-desktop brings. Both with our
 * wlroots, which hands its window's buffers to phoc as gralloc buffers (android_wlegl): with
 * ALARM's they could draw only on the processor */
static const char *const labwc_packages[] = { "labwc", "pocketarch-wlroots0.20", "foot", NULL };
static const char *const sway_packages[] = { "sway", "pocketarch-wlroots0.20", "swaybg", "wmenu", "foot", NULL };

/* A desktop offered before it is installed: its id (monitor-session), its name, its packages */
typedef struct {
    const char *id;
    const char *name;
    const char *const *packages;
} Offer;

static const Offer gnome_offer = { GNOME, "GNOME", gnome_packages };
static const Offer labwc_offer = { LABWC, "labwc", labwc_packages };
static const Offer sway_offer = { SWAY, "Sway", sway_packages };
static const Offer xfce_offer = { XFCE, "XFCE", xfce_packages };

struct _CcPliniusExternalDisplay {
    CcPanel *panel;
    AdwNavigationPage *phone_page;
    GSettings *settings;
    GCancellable *cancellable;

    /* The panel's main page */
    AdwPreferencesGroup *group;
    AdwActionRow *external_row;

    /* This page */
    AdwNavigationPage *page;
    AdwActionRow *monitor_row;
    AdwComboRow *resolution_row;
    AdwComboRow *rate_row;
    char *type;                    /* of the monitor plugged in, its name in monitor-resolutions */
    GArray *modes;                 /* CcPliniusMonitorMode: what it offers */
    GArray *resolutions;           /* CcPliniusMonitorMode, one per row of resolution_row */
    GArray *rates;                 /* CcPliniusMonitorMode, one per row of rate_row */
    gboolean syncing;              /* the rows are set from the monitor, not by the user */
    GtkCheckButton *own_check;
    GtkCheckButton *mirror_check;
    AdwPreferencesGroup *sessions_group;
    GPtrArray *session_rows;       /* AdwActionRow, the session's name in "session" */
    gboolean installing;
};

/* ----- What the phone has ----- */

gboolean
cc_plinius_external_display_has_port (const char *drm_dir)
{
    g_autoptr(GDir) dir = g_dir_open (drm_dir ? drm_dir : CC_PLINIUS_DRM_DIR, 0, NULL);
    const char *name;

    if (dir == NULL)
        return FALSE;
    while ((name = g_dir_read_name (dir)) != NULL) {
        if (!g_str_has_prefix (name, "card"))
            continue;
        for (guint i = 0; connector_kinds[i] != NULL; i++) {
            if (strstr (name, connector_kinds[i]) != NULL)
                return TRUE;
        }
    }
    return FALSE;
}

/* Whether a connector as DisplayConfig names it (DP-1, HDMI-A-1) is one for a monitor: not the
 * panel, not the writeback connectors of a Qualcomm chip (Virtual-1), which show nothing */
gboolean
cc_plinius_external_display_is_monitor (const char *connector)
{
    if (connector == NULL)
        return FALSE;
    for (guint i = 0; connector_kinds[i] != NULL; i++) {
        if (g_str_has_prefix (connector, connector_kinds[i] + 1))
            return TRUE;
    }
    return FALSE;
}

/* The settings, when pocketarch-desktop has the monitor's keys */
static GSettings *
monitor_settings (void)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = NULL;

    if (source != NULL)
        schema = g_settings_schema_source_lookup (source, DESKTOP_SCHEMA, TRUE);
    if (schema == NULL || !g_settings_schema_has_key (schema, MODE_KEY) ||
        !g_settings_schema_has_key (schema, SESSION_KEY))
        return NULL;
    return g_settings_new (DESKTOP_SCHEMA);
}

/* ----- The X sessions ----- */

typedef struct {
    char *id;        /* the file's name without ".desktop" */
    char *name;
    char *comment;
} Session;

static void
session_free (Session *session)
{
    g_free (session->id);
    g_free (session->name);
    g_free (session->comment);
    g_free (session);
}

static gint
session_compare (gconstpointer a, gconstpointer b)
{
    const Session *x = *(Session * const *) a, *y = *(Session * const *) b;
    g_autofree char *fx = g_utf8_casefold (x->name, -1);
    g_autofree char *fy = g_utf8_casefold (y->name, -1);

    return g_utf8_collate (fx, fy);
}

/* The X sessions that can run: their file names, names and comments, sorted by name */
GPtrArray *
cc_plinius_external_display_list_sessions (const char *dir_path)
{
    GPtrArray *sessions = g_ptr_array_new_with_free_func ((GDestroyNotify) session_free);
    const char *path = dir_path ? dir_path : CC_PLINIUS_XSESSIONS_DIR;
    g_autoptr(GDir) dir = g_dir_open (path, 0, NULL);
    const char *file;

    if (dir == NULL)
        return sessions;
    while ((file = g_dir_read_name (dir)) != NULL) {
        g_autoptr(GKeyFile) keys = g_key_file_new ();
        g_autofree char *full = NULL;
        g_autofree char *exec = NULL;
        g_autofree char *try_exec = NULL;
        g_autofree char *found = NULL;
        Session *session;

        if (!g_str_has_suffix (file, ".desktop") || g_str_has_prefix (file, PHOSH))
            continue;
        full = g_build_filename (path, file, NULL);
        if (!g_key_file_load_from_file (keys, full, G_KEY_FILE_NONE, NULL))
            continue;
        exec = g_key_file_get_string (keys, G_KEY_FILE_DESKTOP_GROUP, G_KEY_FILE_DESKTOP_KEY_EXEC, NULL);
        try_exec = g_key_file_get_string (keys, G_KEY_FILE_DESKTOP_GROUP, G_KEY_FILE_DESKTOP_KEY_TRY_EXEC, NULL);
        if (exec == NULL || *g_strstrip (exec) == '\0' ||
            g_key_file_get_boolean (keys, G_KEY_FILE_DESKTOP_GROUP, G_KEY_FILE_DESKTOP_KEY_HIDDEN, NULL))
            continue;
        if (try_exec != NULL && *g_strstrip (try_exec) != '\0' &&
            (found = g_find_program_in_path (try_exec)) == NULL)
            continue;

        session = g_new0 (Session, 1);
        session->id = g_strndup (file, strlen (file) - strlen (".desktop"));
        session->name = g_key_file_get_locale_string (keys, G_KEY_FILE_DESKTOP_GROUP,
                                                      G_KEY_FILE_DESKTOP_KEY_NAME, NULL, NULL);
        if (session->name == NULL)
            session->name = g_strdup (session->id);
        session->comment = g_key_file_get_locale_string (keys, G_KEY_FILE_DESKTOP_GROUP,
                                                         G_KEY_FILE_DESKTOP_KEY_COMMENT, NULL, NULL);
        g_ptr_array_add (sessions, session);
    }
    g_ptr_array_sort (sessions, session_compare);
    return sessions;
}

/* ----- Resolution and refresh rate ----- */

static gboolean
has_modes_key (CcPliniusExternalDisplay *self)
{
    g_autoptr(GSettingsSchema) schema = NULL;

    g_object_get (self->settings, "settings-schema", &schema, NULL);
    return g_settings_schema_has_key (schema, MODES_KEY);
}

/* A mode as monitor-resolutions has it, e.g. "2560x1440@59.951" */
static char *
mode_text (const CcPliniusMonitorMode *mode)
{
    return g_strdup_printf ("%dx%d@%d.%03d", mode->width, mode->height, mode->rate / 1000, mode->rate % 1000);
}

static char *
resolution_label (const CcPliniusMonitorMode *mode)
{
    for (guint i = 0; i < G_N_ELEMENTS (resolution_names); i++)
        if (resolution_names[i].width == mode->width && resolution_names[i].height == mode->height)
            return g_strdup_printf ("%d × %d (%s)", mode->width, mode->height, resolution_names[i].name);
    return g_strdup_printf ("%d × %d", mode->width, mode->height);
}

/* "60 Hz", or "59.95 Hz" */
static char *
rate_label (const CcPliniusMonitorMode *mode)
{
    int hundredths = (mode->rate + 5) / 10;
    g_autofree char *number = hundredths % 100 == 0 ? g_strdup_printf ("%d", hundredths / 100)
                                                    : g_strdup_printf ("%.2f", hundredths / 100.0);

    return g_strdup_printf ("%s Hz", number);
}

static gboolean
same_resolution (const CcPliniusMonitorMode *a, const CcPliniusMonitorMode *b)
{
    return a->width == b->width && a->height == b->height;
}

/* The largest first, of one resolution the highest rate first */
static gint
mode_compare (gconstpointer a, gconstpointer b)
{
    const CcPliniusMonitorMode *x = a, *y = b;

    if (x->width * x->height != y->width * y->height)
        return y->width * y->height - x->width * x->height;
    if (x->width != y->width)
        return y->width - x->width;
    return y->rate - x->rate;
}

/* The mode the rows show: the one kept for this type of monitor if this one offers it, otherwise
 * the one it has now */
static const CcPliniusMonitorMode *
shown_mode (CcPliniusExternalDisplay *self)
{
    g_autoptr(GVariant) kept = g_settings_get_value (self->settings, MODES_KEY);
    const CcPliniusMonitorMode *current = NULL;
    const char *wanted = NULL;

    g_variant_lookup (kept, self->type, "&s", &wanted);
    for (guint i = 0; i < self->modes->len; i++) {
        const CcPliniusMonitorMode *mode = &g_array_index (self->modes, CcPliniusMonitorMode, i);
        g_autofree char *text = mode_text (mode);

        if (g_strcmp0 (text, wanted) == 0)
            return mode;
        if (mode->current)
            current = mode;
    }
    return current;
}

/* The row's choices; its list is only replaced when it changed, the choice may come from it */
static void
fill_combo (AdwComboRow *row, GPtrArray *labels, guint selected)
{
    GListModel *model = adw_combo_row_get_model (row);
    gboolean same = model != NULL && g_list_model_get_n_items (model) == labels->len;

    for (guint i = 0; same && i < labels->len; i++)
        same = g_strcmp0 (gtk_string_list_get_string (GTK_STRING_LIST (model), i), labels->pdata[i]) == 0;
    if (!same) {
        g_autoptr(GtkStringList) list = gtk_string_list_new (NULL);

        for (guint i = 0; i < labels->len; i++)
            gtk_string_list_append (list, labels->pdata[i]);
        adw_combo_row_set_model (row, G_LIST_MODEL (list));
    }
    adw_combo_row_set_selected (row, selected);
}

static void
sync_modes (CcPliniusExternalDisplay *self)
{
    const CcPliniusMonitorMode *shown = self->modes->len > 0 ? shown_mode (self) : NULL;
    g_autoptr(GPtrArray) resolutions = g_ptr_array_new_with_free_func (g_free);
    g_autoptr(GPtrArray) rates = g_ptr_array_new_with_free_func (g_free);
    g_autofree char *recommended = NULL;
    guint resolution = 0, rate = 0;

    gtk_widget_set_visible (GTK_WIDGET (self->resolution_row), shown != NULL);
    gtk_widget_set_visible (GTK_WIDGET (self->rate_row), shown != NULL);
    if (shown == NULL)
        return;

    g_array_set_size (self->resolutions, 0);
    g_array_set_size (self->rates, 0);
    for (guint i = 0; i < self->modes->len; i++) {
        const CcPliniusMonitorMode *mode = &g_array_index (self->modes, CcPliniusMonitorMode, i);
        gboolean chosen = same_resolution (mode, shown);

        if (mode->preferred && recommended == NULL) {
            g_autofree char *label = resolution_label (mode);

            /* TRANSLATORS: %s is a resolution, e.g. "2560 × 1440 (2K)" */
            recommended = g_strdup_printf (P_("Recommended: %s"), label);
        }
        /* Sorted: the modes of one resolution follow each other */
        if ((mode->width >= MIN_WIDTH || mode->preferred || chosen) &&
            (self->resolutions->len == 0 ||
             !same_resolution (mode, &g_array_index (self->resolutions, CcPliniusMonitorMode,
                                                     self->resolutions->len - 1)))) {
            if (chosen)
                resolution = self->resolutions->len;
            g_array_append_val (self->resolutions, *mode);
            g_ptr_array_add (resolutions, resolution_label (mode));
        }
        if (chosen) {
            g_autofree char *label = rate_label (mode);

            /* Two that read the same are one */
            if (rates->len == 0 || g_strcmp0 (label, rates->pdata[rates->len - 1]) != 0) {
                g_array_append_val (self->rates, *mode);
                g_ptr_array_add (rates, g_steal_pointer (&label));
            }
            if (mode == shown)
                rate = rates->len - 1;
        }
    }

    self->syncing = TRUE;
    fill_combo (self->resolution_row, resolutions, resolution);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (self->resolution_row), recommended ? recommended : "");
    fill_combo (self->rate_row, rates, rate);
    self->syncing = FALSE;
}

/* Keep the mode for this type of monitor; plinius-desktop-session sets it */
static void
keep_mode (CcPliniusExternalDisplay *self, const CcPliniusMonitorMode *mode)
{
    g_autoptr(GVariant) kept = g_settings_get_value (self->settings, MODES_KEY);
    g_autofree char *text = mode_text (mode);
    GVariantBuilder builder;
    GVariantIter iter;
    const char *type, *value;

    g_variant_builder_init (&builder, G_VARIANT_TYPE ("a{ss}"));
    g_variant_iter_init (&iter, kept);
    while (g_variant_iter_next (&iter, "{&s&s}", &type, &value)) {
        if (g_strcmp0 (type, self->type) != 0)
            g_variant_builder_add (&builder, "{ss}", type, value);
    }
    g_variant_builder_add (&builder, "{ss}", self->type, text);
    g_settings_set_value (self->settings, MODES_KEY, g_variant_builder_end (&builder));
}

/* Another resolution keeps the refresh rate, or takes the closest it has, the higher one of 59.94
 * and 60 Hz */
static void
resolution_selected_cb (CcPliniusExternalDisplay *self)
{
    guint selected = adw_combo_row_get_selected (self->resolution_row);
    const CcPliniusMonitorMode *resolution, *best = NULL;
    int rate;

    if (self->syncing || selected >= self->resolutions->len)
        return;
    resolution = &g_array_index (self->resolutions, CcPliniusMonitorMode, selected);
    rate = shown_mode (self)->rate;
    for (guint i = 0; i < self->modes->len; i++) {
        const CcPliniusMonitorMode *mode = &g_array_index (self->modes, CcPliniusMonitorMode, i);

        if (same_resolution (mode, resolution) &&
            (best == NULL || ABS (mode->rate - rate) + SAME_RATE < ABS (best->rate - rate)))
            best = mode;
    }
    keep_mode (self, best);
}

static void
rate_selected_cb (CcPliniusExternalDisplay *self)
{
    guint selected = adw_combo_row_get_selected (self->rate_row);

    if (!self->syncing && selected < self->rates->len)
        keep_mode (self, &g_array_index (self->rates, CcPliniusMonitorMode, selected));
}

/* ----- The rows follow the settings ----- */

static void
sync_rows (CcPliniusExternalDisplay *self)
{
    g_autofree char *mode = g_settings_get_string (self->settings, MODE_KEY);
    g_autofree char *wanted = g_settings_get_string (self->settings, SESSION_KEY);
    gboolean mirror = g_strcmp0 (mode, "mirror") == 0;
    GtkCheckButton *phosh_check = NULL;
    gboolean found = FALSE;

    gtk_check_button_set_active (mirror ? self->mirror_check : self->own_check, TRUE);
    gtk_widget_set_sensitive (GTK_WIDGET (self->sessions_group), !mirror && !self->installing);

    for (guint i = 0; i < self->session_rows->len; i++) {
        GtkWidget *row = g_ptr_array_index (self->session_rows, i);
        GtkCheckButton *check = g_object_get_data (G_OBJECT (row), "check");
        const char *id = g_object_get_data (G_OBJECT (row), "session");

        if (g_strcmp0 (id, PHOSH) == 0)
            phosh_check = check;
        /* A session not installed is never the chosen one */
        if (g_strcmp0 (id, wanted) == 0 && !g_object_get_data (G_OBJECT (row), "install")) {
            gtk_check_button_set_active (check, TRUE);
            found = TRUE;
        }
    }
    /* A session that is gone counts as Phosh, as for plinius-desktop-session */
    if (!found && phosh_check != NULL)
        gtk_check_button_set_active (phosh_check, TRUE);
}

static void
settings_changed_cb (CcPliniusExternalDisplay *self)
{
    sync_rows (self);
    sync_modes (self);
}

static void
mode_toggled_cb (CcPliniusExternalDisplay *self, GtkCheckButton *check)
{
    const char *mode = check == self->mirror_check ? "mirror" : "desktop";
    g_autofree char *now = NULL;

    if (!gtk_check_button_get_active (check))
        return;
    now = g_settings_get_string (self->settings, MODE_KEY);
    if (g_strcmp0 (now, mode) != 0)
        g_settings_set_string (self->settings, MODE_KEY, mode);
    gtk_widget_set_sensitive (GTK_WIDGET (self->sessions_group),
                              check == self->own_check && !self->installing);
}

static void install_session (CcPliniusExternalDisplay *self, GtkWidget *row);

static void
session_toggled_cb (GtkCheckButton *check, CcPliniusExternalDisplay *self)
{
    GtkWidget *row = g_object_get_data (G_OBJECT (check), "row");
    const char *id = g_object_get_data (G_OBJECT (row), "session");
    g_autofree char *now = NULL;

    if (!gtk_check_button_get_active (check))
        return;
    if (g_object_get_data (G_OBJECT (row), "install")) {
        /* Not installed yet: the choice stays as it is until it is */
        sync_rows (self);
        install_session (self, row);
        return;
    }
    now = g_settings_get_string (self->settings, SESSION_KEY);
    if (g_strcmp0 (now, id) != 0)
        g_settings_set_string (self->settings, SESSION_KEY, id);
}

static GtkWidget *
add_check_row (AdwPreferencesGroup *group, const char *title, const char *subtitle,
               GtkCheckButton **check_out, GtkCheckButton *radio_group)
{
    GtkWidget *row = adw_action_row_new ();
    GtkWidget *check = gtk_check_button_new ();

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    if (subtitle != NULL && *subtitle != '\0')
        adw_action_row_set_subtitle (ADW_ACTION_ROW (row), subtitle);
    gtk_widget_set_valign (check, GTK_ALIGN_CENTER);
    if (radio_group != NULL)
        gtk_check_button_set_group (GTK_CHECK_BUTTON (check), radio_group);
    adw_action_row_add_prefix (ADW_ACTION_ROW (row), check);
    adw_action_row_set_activatable_widget (ADW_ACTION_ROW (row), check);
    adw_preferences_group_add (group, row);
    g_object_set_data (G_OBJECT (row), "check", check);
    g_object_set_data (G_OBJECT (check), "row", row);
    *check_out = GTK_CHECK_BUTTON (check);
    return row;
}

static void
add_session_row (CcPliniusExternalDisplay *self, const char *id, const char *title,
                 const char *subtitle, const Offer *install)
{
    GtkCheckButton *first = NULL;
    GtkCheckButton *check;
    GtkWidget *row;

    if (self->session_rows->len > 0)
        first = g_object_get_data (G_OBJECT (g_ptr_array_index (self->session_rows, 0)), "check");
    row = add_check_row (self->sessions_group, title, subtitle, &check, first);
    g_object_set_data_full (G_OBJECT (row), "session", g_strdup (id), g_free);
    g_object_set_data (G_OBJECT (row), "install", (gpointer) install);
    g_signal_connect (check, "toggled", G_CALLBACK (session_toggled_cb), self);
    g_ptr_array_add (self->session_rows, row);
}

static gboolean
gnome_installed (void)
{
    return g_file_test (CC_PLINIUS_GNOME_SHELL, G_FILE_TEST_IS_EXECUTABLE) &&
           g_file_test (CC_PLINIUS_MUTTER_DEVKIT, G_FILE_TEST_IS_EXECUTABLE);
}

/* A nested desktop: its row, what it is when installed, or to install when chosen */
static void
add_nested_row (CcPliniusExternalDisplay *self, const Offer *offer, gboolean installed,
                const char *subtitle)
{
    add_session_row (self, offer->id, offer->name,
                     installed ? subtitle : P_("Installed when chosen"),
                     installed ? NULL : offer);
}

/* Phosh, GNOME, labwc, Sway, the X sessions there are, XFCE to install when it is not one of
 * them */
static void
fill_sessions (CcPliniusExternalDisplay *self)
{
    g_autoptr(GPtrArray) sessions = cc_plinius_external_display_list_sessions (NULL);
    gboolean has_gnome = gnome_installed ();
    gboolean has_xfce = FALSE;

    for (guint i = 0; i < self->session_rows->len; i++)
        adw_preferences_group_remove (self->sessions_group, g_ptr_array_index (self->session_rows, i));
    g_ptr_array_set_size (self->session_rows, 0);

    add_session_row (self, PHOSH, "Phosh", P_("The phone's apps with a taskbar"), NULL);
    add_nested_row (self, &gnome_offer, has_gnome, P_("Activities overview and dash, as on a computer"));
    add_nested_row (self, &labwc_offer,
                    g_file_test (CC_PLINIUS_LABWC, G_FILE_TEST_IS_EXECUTABLE),
                    P_("Light, with windows as on a computer"));
    add_nested_row (self, &sway_offer,
                    g_file_test (CC_PLINIUS_SWAY, G_FILE_TEST_IS_EXECUTABLE),
                    P_("Windows side by side, used with the keyboard"));
    for (guint i = 0; i < sessions->len; i++) {
        Session *session = g_ptr_array_index (sessions, i);

        /* The nested ones are above, whatever X session has their name */
        if (g_strcmp0 (session->id, GNOME) == 0 || g_strcmp0 (session->id, LABWC) == 0 ||
            g_strcmp0 (session->id, SWAY) == 0)
            continue;
        add_session_row (self, session->id, session->name, session->comment, NULL);
        has_xfce |= g_strcmp0 (session->id, XFCE) == 0;
    }
    if (!has_xfce)
        add_session_row (self, XFCE, "XFCE", P_("Installed when chosen"), &xfce_offer);
    sync_rows (self);
}

/* ----- Installing GNOME, labwc, Sway or XFCE ----- */

typedef struct {
    CcPliniusExternalDisplay *self;
    GtkWidget *row;
    GtkWidget *spinner;
    const Offer *offer;
} Install;

static void
show_install_error (Install *install, int status)
{
    g_autofree char *title = g_strdup_printf (P_("%s Not Installed"), install->offer->name);

    cc_plinius_pkg_show_error (GTK_WIDGET (install->self->page), status, title);
}

static void
install_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    Install *install = user_data;
    CcPliniusExternalDisplay *self = install->self;
    gboolean cancelled;
    int status;

    status = cc_plinius_pkg_finish (G_SUBPROCESS (source), result, &cancelled);
    if (cancelled) {
        g_free (install);
        return;
    }
    self->installing = FALSE;
    adw_action_row_remove (ADW_ACTION_ROW (install->row), install->spinner);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (install->row), P_("Installed when chosen"));
    if (status == 0) {
        /* Now one of the sessions there are, then the chosen one */
        fill_sessions (self);
        g_settings_set_string (self->settings, SESSION_KEY, install->offer->id);
    } else {
        show_install_error (install, status);
        sync_rows (self);
    }
    g_free (install);
}

static void
install_response_cb (AdwAlertDialog *dialog, const char *response, Install *install)
{
    CcPliniusExternalDisplay *self = install->self;
    g_autoptr(GStrvBuilder) builder = g_strv_builder_new ();
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;
    g_auto(GStrv) argv = NULL;

    if (g_strcmp0 (response, "install") != 0) {
        g_free (install);
        return;
    }
    g_strv_builder_add_many (builder, "pkexec", CC_PLINIUS_PKG_TOOL, "install", NULL);
    g_strv_builder_addv (builder, (const char **) install->offer->packages);
    argv = g_strv_builder_end (builder);
    process = g_subprocess_newv ((const char * const *) argv,
                                 G_SUBPROCESS_FLAGS_STDOUT_PIPE | G_SUBPROCESS_FLAGS_STDERR_MERGE, &error);
    if (process == NULL) {
        g_warning ("Cannot run %s: %s", CC_PLINIUS_PKG_TOOL, error->message);
        show_install_error (install, 1);
        g_free (install);
        return;
    }
    self->installing = TRUE;
    gtk_widget_set_sensitive (GTK_WIDGET (self->sessions_group), FALSE);
    install->spinner = adw_spinner_new ();
    adw_action_row_add_suffix (ADW_ACTION_ROW (install->row), install->spinner);
    adw_action_row_set_subtitle (ADW_ACTION_ROW (install->row), P_("Installing…"));
    /* The output is only read so that a full pipe never stops plinius-pkg */
    g_subprocess_communicate_utf8_async (process, NULL, self->cancellable, install_done_cb, install);
}

static void
install_session (CcPliniusExternalDisplay *self, GtkWidget *row)
{
    /* While it installs, the sessions cannot be chosen (sync_rows): one install at a time */
    Install *install = g_new0 (Install, 1);
    g_autofree char *heading = NULL;
    g_autofree char *body = NULL;
    AdwDialog *dialog;

    install->self = self;
    install->row = row;
    install->offer = g_object_get_data (G_OBJECT (row), "install");
    /* TRANSLATORS: %s is a desktop's name: GNOME, labwc, Sway or XFCE */
    heading = g_strdup_printf (P_("Install %s?"), install->offer->name);
    /* TRANSLATORS: %s is a desktop's name: GNOME, labwc, Sway or XFCE */
    body = g_strdup_printf (P_("%s is downloaded from the package server and installed. "
                               "Then the monitor shows it, the phone keeps Phosh."),
                            install->offer->name);
    dialog = adw_alert_dialog_new (heading, body);
    adw_alert_dialog_add_responses (ADW_ALERT_DIALOG (dialog),
                                    "cancel", P_("_Cancel"),
                                    "install", P_("_Install"),
                                    NULL);
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (dialog), "install", ADW_RESPONSE_SUGGESTED);
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (dialog), "cancel");
    g_signal_connect (dialog, "response", G_CALLBACK (install_response_cb), install);
    adw_dialog_present (dialog, GTK_WIDGET (self->page));
}

/* ----- The pages ----- */

static void
phone_row_activated_cb (CcPliniusExternalDisplay *self)
{
    cc_panel_push_subpage (self->panel, self->phone_page);
}

static void
external_row_activated_cb (CcPliniusExternalDisplay *self)
{
    cc_panel_push_subpage (self->panel, self->page);
}

static GtkWidget *
new_link_row (const char *title, const char *icon)
{
    GtkWidget *row = adw_action_row_new ();

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_action_row_add_prefix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name (icon));
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), gtk_image_new_from_icon_name ("go-next-symbolic"));
    gtk_list_box_row_set_activatable (GTK_LIST_BOX_ROW (row), TRUE);
    return row;
}

static void
build_page (CcPliniusExternalDisplay *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *prefs = adw_preferences_page_new ();
    AdwPreferencesGroup *group;

    self->page = adw_navigation_page_new (toolbar, P_("External Display"));
    g_object_ref_sink (self->page);
    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), prefs);

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    self->monitor_row = ADW_ACTION_ROW (adw_action_row_new ());
    adw_action_row_add_prefix (self->monitor_row, gtk_image_new_from_icon_name ("video-display-symbolic"));
    adw_preferences_group_add (group, GTK_WIDGET (self->monitor_row));
    self->resolution_row = ADW_COMBO_ROW (adw_combo_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->resolution_row), P_("Resolution"));
    g_signal_connect_swapped (self->resolution_row, "notify::selected", G_CALLBACK (resolution_selected_cb), self);
    adw_preferences_group_add (group, GTK_WIDGET (self->resolution_row));
    self->rate_row = ADW_COMBO_ROW (adw_combo_row_new ());
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->rate_row), P_("Refresh Rate"));
    g_signal_connect_swapped (self->rate_row, "notify::selected", G_CALLBACK (rate_selected_cb), self);
    adw_preferences_group_add (group, GTK_WIDGET (self->rate_row));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), group);

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (group, P_("Display Mode"));
    add_check_row (group, P_("Own Screen"),
                   P_("A desktop of its own on the monitor, the phone keeps its screen"),
                   &self->own_check, NULL);
    add_check_row (group, P_("Mirror"), P_("The phone's screen, turned to fit the monitor"),
                   &self->mirror_check, self->own_check);
    g_signal_connect_swapped (self->own_check, "toggled", G_CALLBACK (mode_toggled_cb), self);
    g_signal_connect_swapped (self->mirror_check, "toggled", G_CALLBACK (mode_toggled_cb), self);
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), group);

    self->sessions_group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_title (self->sessions_group, P_("Desktop"));
    adw_preferences_group_set_description (self->sessions_group,
                                           P_("What the monitor shows as a screen of its own"));
    adw_preferences_page_add (ADW_PREFERENCES_PAGE (prefs), self->sessions_group);
    fill_sessions (self);
}

CcPliniusExternalDisplay *
cc_plinius_external_display_new (CcPanel *panel, AdwNavigationPage *phone_page)
{
    CcPliniusExternalDisplay *self;
    g_autoptr(GSettings) settings = NULL;
    GtkWidget *row;

    if (!cc_plinius_external_display_has_port (NULL))
        return NULL;
    settings = monitor_settings ();
    if (settings == NULL)
        return NULL;

    self = g_new0 (CcPliniusExternalDisplay, 1);
    self->panel = panel;
    self->phone_page = phone_page;
    self->settings = g_steal_pointer (&settings);
    self->cancellable = g_cancellable_new ();
    self->session_rows = g_ptr_array_new ();
    self->modes = g_array_new (FALSE, FALSE, sizeof (CcPliniusMonitorMode));
    self->resolutions = g_array_new (FALSE, FALSE, sizeof (CcPliniusMonitorMode));
    self->rates = g_array_new (FALSE, FALSE, sizeof (CcPliniusMonitorMode));

    self->group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    g_object_ref_sink (self->group);
    row = new_link_row (P_("Phone Display"), "phone-symbolic");
    g_signal_connect_swapped (row, "activated", G_CALLBACK (phone_row_activated_cb), self);
    adw_preferences_group_add (self->group, row);
    self->external_row = ADW_ACTION_ROW (new_link_row (P_("External Display"), "video-display-symbolic"));
    g_signal_connect_swapped (self->external_row, "activated", G_CALLBACK (external_row_activated_cb), self);
    adw_preferences_group_add (self->group, GTK_WIDGET (self->external_row));

    build_page (self);
    cc_plinius_external_display_set_monitor (self, NULL, NULL);
    cc_plinius_external_display_set_modes (self, NULL, NULL, NULL);
    g_signal_connect_swapped (self->settings, "changed", G_CALLBACK (settings_changed_cb), self);
    return self;
}

AdwPreferencesGroup *
cc_plinius_external_display_get_group (CcPliniusExternalDisplay *self)
{
    return self->group;
}

/* The monitor that is plugged in: its name and "2560 × 1440, 60 Hz"; NULL for none */
void
cc_plinius_external_display_set_monitor (CcPliniusExternalDisplay *self, const char *name,
                                         const char *details)
{
    if (name == NULL) {
        adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->monitor_row), P_("No Monitor Connected"));
        adw_action_row_set_subtitle (self->monitor_row, P_("Connect a monitor to the phone's USB-C port"));
        adw_action_row_set_subtitle (self->external_row, P_("Not connected"));
        return;
    }
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->monitor_row), name);
    adw_action_row_set_subtitle (self->monitor_row, details ? details : "");
    adw_action_row_set_subtitle (self->external_row, name);
}

/* The modes of the monitor that is plugged in (CcPliniusMonitorMode); NULL for none. Its type is
 * vendor and product, as plinius-desktop-session names it from wlr-randr ("Dell Inc. DELL U2520D") */
void
cc_plinius_external_display_set_modes (CcPliniusExternalDisplay *self, const char *vendor,
                                       const char *product, GArray *modes)
{
    g_autofree char *make = g_strstrip (g_strdup (vendor ? vendor : ""));
    g_autofree char *model = g_strstrip (g_strdup (product ? product : ""));

    g_free (self->type);
    self->type = g_strstrip (g_strdup_printf ("%s %s", make, model));
    if (*self->type == '\0') {
        g_free (self->type);
        self->type = g_strdup ("unknown");
    }
    g_array_set_size (self->modes, 0);
    if (modes != NULL && modes->len > 0 && has_modes_key (self)) {
        g_array_append_vals (self->modes, modes->data, modes->len);
        g_array_sort (self->modes, mode_compare);
    }
    sync_modes (self);
}

void
cc_plinius_external_display_free (CcPliniusExternalDisplay *self)
{
    if (self == NULL)
        return;
    g_cancellable_cancel (self->cancellable);
    g_signal_handlers_disconnect_by_data (self->settings, self);
    /* The page may outlive this in the window: its rows ask nobody any more */
    g_signal_handlers_disconnect_by_data (self->resolution_row, self);
    g_signal_handlers_disconnect_by_data (self->rate_row, self);
    g_clear_object (&self->cancellable);
    g_clear_object (&self->settings);
    g_clear_pointer (&self->session_rows, g_ptr_array_unref);
    g_clear_pointer (&self->modes, g_array_unref);
    g_clear_pointer (&self->resolutions, g_array_unref);
    g_clear_pointer (&self->rates, g_array_unref);
    g_clear_pointer (&self->type, g_free);
    g_clear_object (&self->page);
    g_clear_object (&self->group);
    g_free (self);
}
