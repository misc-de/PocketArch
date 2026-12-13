/*
 * cc-steps-panel.c
 *
 * Plinius: "Steps", a page of the hub Health (cc-plinius-hubs.c): the steps of today against a
 * daily goal, the last seven days, the switch and the goal. The counting is plinius-steps-daemon's
 * (org.plinius.Steps1 on the session bus, started by D-Bus when it is not running yet): GetDays
 * gives the days, the signal Changed each new count, the property HasSensor whether there is a
 * step counter, Clear deletes the history. The switch and the goal are the keys count and goal of
 * org.plinius.steps. The panel is only listed with plinius-steps.
 * Our own strings use the gettext domain plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#include "config.h"

#include <adwaita.h>
#include <glib/gi18n.h>
#include <math.h>

#include "cc-steps-panel.h"
#include "shell/cc-application.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define STEPS_SCHEMA "org.plinius.steps"
#define STEPS_NAME "org.plinius.Steps1"
#define STEPS_PATH "/org/plinius/Steps1"
#define STEPS_INTERFACE "org.plinius.Steps1"

#define WEEK 7
#define GOAL_MIN 1000
#define GOAL_MAX 50000
#define GOAL_STEP 500

struct _CcStepsPanel {
    CcPanel parent_instance;

    GSettings *settings;
    GDBusConnection *bus;
    GCancellable *cancellable;
    guint changed_id;
    guint properties_id;
    guint minute_id;

    /* "YYYY-MM-DD" -> steps */
    GHashTable *days;
    gboolean fetched;
    gboolean has_sensor;
    char *today;
    guint goal;
    gboolean updating;

    GtkWidget *today_group;
    GtkWidget *ring;
    GtkLabel *count_label;
    GtkLabel *goal_label;
    GtkLabel *remaining_label;
    GtkWidget *week_group;
    GtkWidget *bars;
    GtkWidget *day_labels;
    GtkWidget *summary_group;
    GtkLabel *total_label;
    GtkLabel *average_label;
    GtkWidget *none_group;
    AdwSpinRow *goal_row;
    GtkWidget *clear_group;
};

G_DEFINE_TYPE (CcStepsPanel, cc_steps_panel, CC_TYPE_PANEL)

static void refresh (CcStepsPanel *self);

/* n with the locale's digit grouping */
static char *
number (guint n)
{
    return g_strdup_printf ("%'u", n);
}

/* The day @days_back before now, local time */
static GDateTime *
day_before (int days_back)
{
    g_autoptr(GDateTime) now = g_date_time_new_now_local ();

    return g_date_time_add_days (now, -days_back);
}

static char *
day_key (GDateTime *day)
{
    return g_date_time_format (day, "%Y-%m-%d");
}

static guint
steps_of (CcStepsPanel *self, const char *day)
{
    return GPOINTER_TO_UINT (g_hash_table_lookup (self->days, day));
}

/* The steps of the last WEEK days up to today, oldest first */
static void
week_values (CcStepsPanel *self, guint values[WEEK])
{
    for (int i = 0; i < WEEK; i++) {
        g_autoptr(GDateTime) day = day_before (WEEK - 1 - i);
        g_autofree char *key = day_key (day);

        values[i] = steps_of (self, key);
    }
}

/* ----- Drawing ----- */

static void
colors (GtkWidget *widget, GdkRGBA *track, GdkRGBA *accent)
{
    g_autoptr(GdkRGBA) rgba = adw_style_manager_get_accent_color_rgba (adw_style_manager_get_default ());

    gtk_widget_get_color (widget, track);
    *accent = *rgba;
}

/* The goal as a ring: the part reached in the accent color, the rest as a faint track */
static void
draw_ring (GtkDrawingArea *area, cairo_t *cr, int width, int height, gpointer user_data)
{
    CcStepsPanel *self = user_data;
    double line = MAX (8.0, MIN (width, height) * 0.08);
    double r = MIN (width, height) / 2.0 - line / 2;
    double fraction = self->goal ? (double) steps_of (self, self->today) / self->goal : 0;
    GdkRGBA track, accent;

    colors (GTK_WIDGET (area), &track, &accent);
    cairo_set_line_width (cr, line);
    cairo_set_line_cap (cr, CAIRO_LINE_CAP_ROUND);
    cairo_set_source_rgba (cr, track.red, track.green, track.blue, 0.12);
    cairo_arc (cr, width / 2.0, height / 2.0, r, 0, 2 * G_PI);
    cairo_stroke (cr);

    fraction = CLAMP (fraction, 0.0, 1.0);
    if (fraction > 0) {
        cairo_set_source_rgba (cr, accent.red, accent.green, accent.blue, 1.0);
        cairo_arc (cr, width / 2.0, height / 2.0, r, -G_PI / 2, -G_PI / 2 + 2 * G_PI * fraction);
        cairo_stroke (cr);
    }
}

/* One bar per day, scaled to the highest of the days and the goal, the goal as a dashed line;
 * days that reached it in the accent color, the others faint */
static void
draw_bars (GtkDrawingArea *area, cairo_t *cr, int width, int height, gpointer user_data)
{
    CcStepsPanel *self = user_data;
    static const double dash[] = { 4.0, 4.0 };
    guint values[WEEK];
    guint top = MAX (self->goal, 1);
    double slot = (double) width / WEEK;
    double bar = MIN (slot * 0.55, 28.0);
    GdkRGBA track, accent;
    double y;

    colors (GTK_WIDGET (area), &track, &accent);
    week_values (self, values);
    for (int i = 0; i < WEEK; i++)
        top = MAX (top, values[i]);

    for (int i = 0; i < WEEK; i++) {
        double h = (double) height * values[i] / top;
        double x = i * slot + (slot - bar) / 2;
        double radius = MIN (bar / 2, h);

        if (h <= 0)
            continue;
        if (values[i] >= self->goal)
            cairo_set_source_rgba (cr, accent.red, accent.green, accent.blue, 1.0);
        else
            cairo_set_source_rgba (cr, track.red, track.green, track.blue, 0.35);
        cairo_new_sub_path (cr);
        cairo_arc (cr, x + radius, height - h + radius, radius, G_PI, 1.5 * G_PI);
        cairo_arc (cr, x + bar - radius, height - h + radius, radius, 1.5 * G_PI, 2 * G_PI);
        cairo_line_to (cr, x + bar, height);
        cairo_line_to (cr, x, height);
        cairo_close_path (cr);
        cairo_fill (cr);
    }

    y = height - (double) height * self->goal / top;
    cairo_set_source_rgba (cr, track.red, track.green, track.blue, 0.4);
    cairo_set_line_width (cr, 1.0);
    cairo_set_dash (cr, dash, G_N_ELEMENTS (dash), 0);
    cairo_move_to (cr, 0, y);
    cairo_line_to (cr, width, y);
    cairo_stroke (cr);
}

/* ----- What shows ----- */

static void
show_days (CcStepsPanel *self)
{
    guint steps = steps_of (self, self->today);
    g_autofree char *count = number (steps);
    g_autofree char *goal = number (self->goal);
    g_autofree char *of_goal = g_strdup_printf (P_("of %s"), goal);
    g_autofree char *remaining = NULL;
    g_autofree char *total_text = NULL;
    g_autofree char *average_text = NULL;
    guint values[WEEK];
    guint total = 0;
    GtkWidget *child;

    gtk_label_set_label (self->count_label, count);
    gtk_label_set_label (self->goal_label, of_goal);
    if (steps >= self->goal) {
        gtk_label_set_label (self->remaining_label, P_("Goal reached"));
    } else {
        g_autofree char *left = number (self->goal - steps);

        remaining = g_strdup_printf (P_("%s to go"), left);
        gtk_label_set_label (self->remaining_label, remaining);
    }

    week_values (self, values);
    for (int i = 0; i < WEEK; i++)
        total += values[i];
    total_text = number (total);
    average_text = number ((guint) round ((double) total / WEEK));
    gtk_label_set_label (self->total_label, total_text);
    gtk_label_set_label (self->average_label, average_text);

    while ((child = gtk_widget_get_first_child (self->day_labels)))
        gtk_box_remove (GTK_BOX (self->day_labels), child);
    for (int i = 0; i < WEEK; i++) {
        g_autoptr(GDateTime) day = day_before (WEEK - 1 - i);
        g_autofree char *name = g_date_time_format (day, "%a");
        GtkWidget *label = gtk_label_new (name);

        gtk_widget_add_css_class (label, "caption");
        if (i == WEEK - 1)
            gtk_widget_add_css_class (label, "heading");
        gtk_box_append (GTK_BOX (self->day_labels), label);
    }

    gtk_widget_queue_draw (self->ring);
    gtk_widget_queue_draw (self->bars);
}

/* The steps while counting with a step counter, a note without one */
static void
update_view (CcStepsPanel *self)
{
    gboolean count = g_settings_get_boolean (self->settings, "count");
    gboolean steps = count && self->fetched && self->has_sensor;

    gtk_widget_set_visible (self->today_group, steps);
    gtk_widget_set_visible (self->week_group, steps);
    gtk_widget_set_visible (self->summary_group, steps);
    gtk_widget_set_visible (self->none_group, count && self->fetched && !self->has_sensor);
    gtk_widget_set_sensitive (GTK_WIDGET (self->goal_row), count);
    if (steps)
        show_days (self);
}

/* ----- The daemon ----- */

static void
fetch_done (CcStepsPanel *self, GHashTable *days, gboolean has_sensor)
{
    g_hash_table_remove_all (self->days);
    if (days) {
        GHashTableIter iter;
        gpointer key, value;

        g_hash_table_iter_init (&iter, days);
        while (g_hash_table_iter_next (&iter, &key, &value))
            g_hash_table_insert (self->days, g_strdup (key), value);
    }
    self->has_sensor = has_sensor;
    self->fetched = TRUE;
    update_view (self);
}

typedef struct {
    CcStepsPanel *self;
    GHashTable *days;
} Fetch;

static void
fetch_free (Fetch *fetch)
{
    g_clear_pointer (&fetch->days, g_hash_table_unref);
    g_free (fetch);
}

G_DEFINE_AUTOPTR_CLEANUP_FUNC (Fetch, fetch_free)

static void
has_sensor_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(Fetch) fetch = user_data;
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    g_autoptr(GVariant) value = NULL;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (!reply) {
        g_warning ("Steps: %s", error->message);
        fetch_done (fetch->self, NULL, FALSE);
        return;
    }
    g_variant_get (reply, "(v)", &value);
    fetch_done (fetch->self, fetch->days, g_variant_is_of_type (value, G_VARIANT_TYPE_BOOLEAN) &&
                                              g_variant_get_boolean (value));
}

static void
get_days_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(Fetch) fetch = user_data;
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);
    g_autoptr(GVariantIter) iter = NULL;
    CcStepsPanel *self = fetch->self;
    const char *day;
    guint32 steps;

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (!reply) {
        g_warning ("Steps: %s", error->message);
        fetch_done (self, NULL, FALSE);
        return;
    }

    fetch->days = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    g_variant_get (reply, "(a{su})", &iter);
    while (g_variant_iter_loop (iter, "{&su}", &day, &steps))
        g_hash_table_insert (fetch->days, g_strdup (day), GUINT_TO_POINTER (steps));

    g_dbus_connection_call (self->bus, STEPS_NAME, STEPS_PATH, "org.freedesktop.DBus.Properties", "Get",
                            g_variant_new ("(ss)", STEPS_INTERFACE, "HasSensor"), G_VARIANT_TYPE ("(v)"),
                            G_DBUS_CALL_FLAGS_NONE, 5000, self->cancellable, has_sensor_cb,
                            g_steal_pointer (&fetch));
}

/* The days and whether there is a step counter, anew; only while counting */
static void
refresh (CcStepsPanel *self)
{
    Fetch *fetch;

    g_clear_pointer (&self->today, g_free);
    {
        g_autoptr(GDateTime) now = day_before (0);

        self->today = day_key (now);
    }
    self->goal = g_settings_get_uint (self->settings, "goal");

    /* An answer to an earlier question is of no use any more */
    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    self->cancellable = g_cancellable_new ();

    if (!g_settings_get_boolean (self->settings, "count")) {
        update_view (self);
        return;
    }
    /* Without a session bus there is no one to ask */
    if (!self->bus) {
        fetch_done (self, NULL, FALSE);
        return;
    }

    fetch = g_new0 (Fetch, 1);
    fetch->self = self;
    g_dbus_connection_call (self->bus, STEPS_NAME, STEPS_PATH, STEPS_INTERFACE, "GetDays", NULL,
                            G_VARIANT_TYPE ("(a{su})"), G_DBUS_CALL_FLAGS_NONE, 5000, self->cancellable, get_days_cb,
                            fetch);
}

static void
on_changed (GDBusConnection *bus, const char *sender, const char *path, const char *interface, const char *signal,
            GVariant *parameters, gpointer user_data)
{
    CcStepsPanel *self = user_data;
    const char *day;
    guint32 steps;

    if (!g_variant_is_of_type (parameters, G_VARIANT_TYPE ("(su)")))
        return;
    g_variant_get (parameters, "(&su)", &day, &steps);
    g_hash_table_insert (self->days, g_strdup (day), GUINT_TO_POINTER (steps));
    if (gtk_widget_get_visible (self->today_group))
        show_days (self);
}

static void
on_properties_changed (GDBusConnection *bus, const char *sender, const char *path, const char *interface,
                       const char *signal, GVariant *parameters, gpointer user_data)
{
    refresh (user_data);
}

/* Past midnight a new day begins */
static gboolean
on_minute (gpointer user_data)
{
    CcStepsPanel *self = user_data;
    g_autoptr(GDateTime) now = day_before (0);
    g_autofree char *today = day_key (now);

    if (g_strcmp0 (today, self->today) != 0)
        refresh (self);
    return G_SOURCE_CONTINUE;
}

/* ----- Settings ----- */

static void
on_settings_changed (CcStepsPanel *self, const char *key)
{
    if (g_strcmp0 (key, "goal") == 0) {
        self->updating = TRUE;
        adw_spin_row_set_value (self->goal_row, g_settings_get_uint (self->settings, "goal"));
        self->updating = FALSE;
    }
    refresh (self);
}

static void
on_goal_changed (CcStepsPanel *self)
{
    guint goal = (guint) adw_spin_row_get_value (self->goal_row);

    if (!self->updating && goal != g_settings_get_uint (self->settings, "goal"))
        g_settings_set_uint (self->settings, "goal", goal);
}

static void
clear_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GVariant) reply = g_dbus_connection_call_finish (G_DBUS_CONNECTION (source), result, &error);

    if (g_error_matches (error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
        return;
    if (!reply)
        g_warning ("Steps: %s", error->message);
    refresh (user_data);
}

static void
on_clear_response (CcStepsPanel *self, const char *response)
{
    if (g_strcmp0 (response, "clear") != 0 || !self->bus)
        return;
    g_dbus_connection_call (self->bus, STEPS_NAME, STEPS_PATH, STEPS_INTERFACE, "Clear", NULL, NULL,
                            G_DBUS_CALL_FLAGS_NONE, 5000, self->cancellable, clear_cb, self);
}

static void
on_clear_activated (CcStepsPanel *self)
{
    AdwDialog *dialog = adw_alert_dialog_new (P_("Clear History?"), P_("All counted steps are deleted from this phone."));

    adw_alert_dialog_add_responses (ADW_ALERT_DIALOG (dialog), "cancel", P_("_Cancel"), "clear", P_("C_lear"), NULL);
    adw_alert_dialog_set_response_appearance (ADW_ALERT_DIALOG (dialog), "clear", ADW_RESPONSE_DESTRUCTIVE);
    adw_alert_dialog_set_default_response (ADW_ALERT_DIALOG (dialog), "cancel");
    adw_alert_dialog_set_close_response (ADW_ALERT_DIALOG (dialog), "cancel");
    g_signal_connect_object (dialog, "response", G_CALLBACK (on_clear_response), self, G_CONNECT_SWAPPED);
    adw_dialog_present (dialog, GTK_WIDGET (self));
}

/* ----- The page ----- */

static GtkWidget *
value_row (const char *title, GtkLabel **label)
{
    GtkWidget *row = adw_action_row_new ();

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    *label = GTK_LABEL (gtk_label_new (NULL));
    gtk_widget_add_css_class (GTK_WIDGET (*label), "numeric");
    adw_action_row_add_suffix (ADW_ACTION_ROW (row), GTK_WIDGET (*label));
    return row;
}

static void
build_today (CcStepsPanel *self, AdwPreferencesPage *page)
{
    GtkWidget *box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 18);
    GtkWidget *overlay = gtk_overlay_new ();
    GtkWidget *inner = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);

    self->ring = gtk_drawing_area_new ();
    gtk_drawing_area_set_content_width (GTK_DRAWING_AREA (self->ring), 220);
    gtk_drawing_area_set_content_height (GTK_DRAWING_AREA (self->ring), 220);
    gtk_drawing_area_set_draw_func (GTK_DRAWING_AREA (self->ring), draw_ring, self, NULL);
    gtk_widget_set_halign (overlay, GTK_ALIGN_CENTER);
    gtk_overlay_set_child (GTK_OVERLAY (overlay), self->ring);

    self->count_label = GTK_LABEL (gtk_label_new (NULL));
    gtk_widget_add_css_class (GTK_WIDGET (self->count_label), "title-1");
    gtk_widget_add_css_class (GTK_WIDGET (self->count_label), "numeric");
    self->goal_label = GTK_LABEL (gtk_label_new (NULL));
    gtk_widget_add_css_class (GTK_WIDGET (self->goal_label), "dim-label");
    gtk_widget_set_valign (inner, GTK_ALIGN_CENTER);
    gtk_widget_set_halign (inner, GTK_ALIGN_CENTER);
    gtk_box_append (GTK_BOX (inner), GTK_WIDGET (self->count_label));
    gtk_box_append (GTK_BOX (inner), GTK_WIDGET (self->goal_label));
    gtk_overlay_add_overlay (GTK_OVERLAY (overlay), inner);
    gtk_box_append (GTK_BOX (box), overlay);

    self->remaining_label = GTK_LABEL (gtk_label_new (NULL));
    gtk_widget_add_css_class (GTK_WIDGET (self->remaining_label), "title-4");
    gtk_box_append (GTK_BOX (box), GTK_WIDGET (self->remaining_label));

    self->today_group = adw_preferences_group_new ();
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (self->today_group), box);
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (self->today_group));
}

static void
build_week (CcStepsPanel *self, AdwPreferencesPage *page)
{
    GtkWidget *box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 6);

    self->bars = gtk_drawing_area_new ();
    gtk_drawing_area_set_content_height (GTK_DRAWING_AREA (self->bars), 140);
    gtk_drawing_area_set_draw_func (GTK_DRAWING_AREA (self->bars), draw_bars, self, NULL);
    gtk_box_append (GTK_BOX (box), self->bars);
    self->day_labels = gtk_box_new (GTK_ORIENTATION_HORIZONTAL, 0);
    gtk_box_set_homogeneous (GTK_BOX (self->day_labels), TRUE);
    gtk_box_append (GTK_BOX (box), self->day_labels);

    self->week_group = adw_preferences_group_new ();
    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (self->week_group), P_("Last 7 Days"));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (self->week_group), box);
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (self->week_group));

    self->summary_group = adw_preferences_group_new ();
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (self->summary_group), value_row (P_("Total"), &self->total_label));
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (self->summary_group),
                               value_row (P_("Daily Average"), &self->average_label));
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (self->summary_group));
}

static void
build_settings (CcStepsPanel *self, AdwPreferencesPage *page)
{
    GtkWidget *group = adw_preferences_group_new ();
    GtkWidget *none = adw_action_row_new ();
    GtkWidget *count = adw_switch_row_new ();
    GtkWidget *clear = adw_button_row_new ();

    /* Counting on, but no step counter to count with */
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (none), P_("No Step Counter"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (none), P_("Steps cannot be counted on this phone right now."));
    adw_action_row_add_prefix (ADW_ACTION_ROW (none), gtk_image_new_from_icon_name ("dialog-warning-symbolic"));
    self->none_group = adw_preferences_group_new ();
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (self->none_group), none);
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (self->none_group));

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (count), P_("Count Steps"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (count),
                                 P_("Counted by the motion sensor, also while the phone sleeps. The steps stay on this phone."));
    g_settings_bind (self->settings, "count", count, "active", G_SETTINGS_BIND_DEFAULT);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), count);

    self->goal_row = ADW_SPIN_ROW (adw_spin_row_new_with_range (GOAL_MIN, GOAL_MAX, GOAL_STEP));
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (self->goal_row), P_("Daily Goal"));
    adw_spin_row_set_value (self->goal_row, g_settings_get_uint (self->settings, "goal"));
    g_signal_connect_swapped (self->goal_row, "notify::value", G_CALLBACK (on_goal_changed), self);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), GTK_WIDGET (self->goal_row));
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (group));

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (clear), P_("Clear History…"));
    gtk_widget_add_css_class (clear, "destructive-action");
    g_signal_connect_swapped (clear, "activated", G_CALLBACK (on_clear_activated), self);
    self->clear_group = adw_preferences_group_new ();
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (self->clear_group), clear);
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (self->clear_group));
}

static void
cc_steps_panel_dispose (GObject *object)
{
    CcStepsPanel *self = CC_STEPS_PANEL (object);

    g_cancellable_cancel (self->cancellable);
    g_clear_object (&self->cancellable);
    g_clear_handle_id (&self->minute_id, g_source_remove);
    if (self->bus) {
        if (self->changed_id)
            g_dbus_connection_signal_unsubscribe (self->bus, self->changed_id);
        if (self->properties_id)
            g_dbus_connection_signal_unsubscribe (self->bus, self->properties_id);
        self->changed_id = self->properties_id = 0;
    }
    g_clear_object (&self->bus);
    g_clear_object (&self->settings);
    g_clear_pointer (&self->days, g_hash_table_unref);
    g_clear_pointer (&self->today, g_free);

    G_OBJECT_CLASS (cc_steps_panel_parent_class)->dispose (object);
}

static void
cc_steps_panel_class_init (CcStepsPanelClass *klass)
{
    G_OBJECT_CLASS (klass)->dispose = cc_steps_panel_dispose;
}

static void
cc_steps_panel_init (CcStepsPanel *self)
{
    GtkWidget *toolbar = adw_toolbar_view_new ();
    GtkWidget *page = adw_preferences_page_new ();
    g_autoptr(GError) error = NULL;

    self->settings = g_settings_new (STEPS_SCHEMA);
    self->days = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    self->cancellable = g_cancellable_new ();

    build_today (self, ADW_PREFERENCES_PAGE (page));
    build_week (self, ADW_PREFERENCES_PAGE (page));
    build_settings (self, ADW_PREFERENCES_PAGE (page));

    adw_toolbar_view_add_top_bar (ADW_TOOLBAR_VIEW (toolbar), adw_header_bar_new ());
    adw_toolbar_view_set_content (ADW_TOOLBAR_VIEW (toolbar), page);
    adw_navigation_page_set_child (ADW_NAVIGATION_PAGE (self), toolbar);

    g_signal_connect_object (self->settings, "changed", G_CALLBACK (on_settings_changed), self, G_CONNECT_SWAPPED);

    self->bus = g_bus_get_sync (G_BUS_TYPE_SESSION, NULL, &error);
    if (self->bus) {
        self->changed_id = g_dbus_connection_signal_subscribe (self->bus, STEPS_NAME, STEPS_INTERFACE, "Changed",
                                                               STEPS_PATH, NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_changed,
                                                               self, NULL);
        self->properties_id = g_dbus_connection_signal_subscribe (self->bus, STEPS_NAME,
                                                                  "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                                                  STEPS_PATH, NULL, G_DBUS_SIGNAL_FLAGS_NONE,
                                                                  on_properties_changed, self, NULL);
    } else {
        g_warning ("Steps: %s", error->message);
    }
    gtk_widget_set_visible (self->clear_group, self->bus != NULL);
    self->minute_id = g_timeout_add_seconds (60, on_minute, self);

    /* Nothing of the days shows before the daemon has answered */
    update_view (self);
    refresh (self);
}

/* Only with plinius-steps */
void
cc_steps_panel_static_init_func (void)
{
    CcApplication *application = CC_APPLICATION (g_application_get_default ());
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, STEPS_SCHEMA, TRUE) : NULL;

    cc_shell_model_set_panel_visibility (cc_application_get_model (application), "steps",
                                         schema ? CC_PANEL_VISIBLE : CC_PANEL_HIDDEN);
}
