/*
 * cc-plinius-epo.c
 *
 * "Faster GPS Fix" on the Location page, a group right below the location switch, for the orbit
 * predictions of the phone's chip: MediaTek's EPO (mt6878-epo) or Qualcomm's XTRA (sm8635-xtra),
 * whichever is installed. The switch runs "pkexec <package>-set on|off" (no password): on, the
 * package's service downloads the file and hands it to the GNSS engine, so the GPS needs not wait
 * for the satellites' own orbit data before its first position; off, the files are removed and
 * the engine runs without them. The download carries nothing of the phone.
 *
 * The switch shows enabled= of the package's config (default yes, as the packages read it), the
 * row below the time of the last download (the stamp, seconds since the epoch), followed with a
 * file monitor: the service writes it a moment after the switch went on.
 *
 * Nothing of this shows without one of the packages. Our own strings use the gettext domain
 * plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-epo"

#include "cc-plinius-epo.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)
#ifndef N_
/* Marks a string for xgettext (-k N_); translated later through P_() */
#define N_(String) (String)
#endif

/* One package per chip; each set tool writes enabled= into its config, each service replaces the
 * stamp in its state directory after a download */
typedef struct {
    const char *set_tool;
    const char *conf;
    const char *dir;
    const char *stamp;
    const char *subtitle;
} EpoSource;

static const EpoSource sources[] = {
    /* mt6878-epo: plinius-epo and plinius-epo-set, MediaTek's EPO for mnld */
    { "/usr/lib/plinius-epo/plinius-epo-set", "/etc/plinius-epo.conf", "/var/lib/plinius-epo",
      "/var/lib/plinius-epo/last",
      N_("Downloads satellite orbit predictions from MediaTek every 6 hours (once a day on mobile data), "
         "about 80 KB. The GPS then finds the position in seconds instead of about a minute. No data is "
         "sent.") },
    /* sm8635-xtra: sm8635-xtra and sm8635-xtra-set, Qualcomm's XTRA for the modem's GNSS engine */
    { "/usr/lib/sm8635-xtra/sm8635-xtra-set", "/etc/sm8635-xtra.conf", "/var/lib/sm8635-xtra",
      "/var/lib/sm8635-xtra/last",
      N_("Downloads satellite orbit predictions from Qualcomm once a day (every three days on mobile "
         "data), about 60 KB. The GPS then finds the position faster. No data is sent.") },
};

/* Kept on the switch row; the row is referenced by a running pkexec call */
typedef struct {
    const EpoSource *source;
    AdwSwitchRow *row;
    AdwActionRow *last_row;
    GtkLabel *last;
    GFileMonitor *monitor; /* on the stamp's directory, the file is replaced, not written */
    gboolean syncing;      /* the row is set from the file, not by the user */
} PliniusEpo;

static void
epo_free (gpointer data)
{
    PliniusEpo *self = data;

    if (self->monitor)
        g_file_monitor_cancel (self->monitor);
    g_clear_object (&self->monitor);
    g_free (self);
}

/* enabled= of the config file: the last line counts, missing file or key = on */
static gboolean
read_enabled (const EpoSource *source)
{
    g_autofree char *text = NULL;
    g_auto(GStrv) lines = NULL;
    gboolean enabled = TRUE;

    if (!g_file_get_contents (source->conf, &text, NULL, NULL))
        return TRUE;
    lines = g_strsplit (text, "\n", -1);
    for (char **l = lines; *l; l++) {
        if (g_str_has_prefix (*l, "enabled="))
            enabled = g_strcmp0 (g_strstrip (*l + strlen ("enabled=")), "no") != 0;
    }
    return enabled;
}

/* The time of the last download, shown only while on and once there was one */
static void
update_last (PliniusEpo *self)
{
    g_autofree char *text = NULL, *when = NULL;
    g_autoptr(GDateTime) time = NULL;
    gint64 seconds;

    if (!adw_switch_row_get_active (self->row) || !g_file_get_contents (self->source->stamp, &text, NULL, NULL) ||
        (seconds = g_ascii_strtoll (g_strstrip (text), NULL, 10)) <= 0 ||
        (time = g_date_time_new_from_unix_local (seconds)) == NULL) {
        gtk_widget_set_visible (GTK_WIDGET (self->last_row), FALSE);
        return;
    }
    /* Translators: date and time of the last download of the orbit files, strftime format */
    when = g_date_time_format (time, P_("%x, %H:%M"));
    gtk_label_set_text (self->last, when);
    gtk_widget_set_visible (GTK_WIDGET (self->last_row), TRUE);
}

/* The switch as the file says, without running the tool again */
static void
sync_from_conf (PliniusEpo *self)
{
    self->syncing = TRUE;
    adw_switch_row_set_active (self->row, read_enabled (self->source));
    self->syncing = FALSE;
    update_last (self);
}

static void
stamp_changed_cb (GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event, PliniusEpo *self)
{
    update_last (self);
}

static gboolean
sync_idle_cb (gpointer data)
{
    PliniusEpo *self = g_object_get_data (G_OBJECT (data), "plinius-epo");

    if (self)
        sync_from_conf (self);
    return G_SOURCE_REMOVE;
}

static void
set_done_cb (GObject *source, GAsyncResult *result, gpointer user_data)
{
    g_autoptr(AdwSwitchRow) row = user_data;
    PliniusEpo *self = g_object_get_data (G_OBJECT (row), "plinius-epo");
    g_autoptr(GError) error = NULL;

    if (!g_subprocess_wait_check_finish (G_SUBPROCESS (source), result, &error))
        g_warning ("%s failed: %s", self->source->set_tool, error->message);
    /* Also on failure: the switch goes back to what is true */
    sync_from_conf (self);
}

static void
on_active_changed (AdwSwitchRow *row, GParamSpec *pspec, PliniusEpo *self)
{
    g_autoptr(GSubprocess) process = NULL;
    g_autoptr(GError) error = NULL;

    if (self->syncing)
        return;
    update_last (self);
    process = g_subprocess_new (G_SUBPROCESS_FLAGS_STDOUT_SILENCE | G_SUBPROCESS_FLAGS_STDERR_SILENCE, &error,
                                "pkexec", self->source->set_tool, adw_switch_row_get_active (row) ? "on" : "off",
                                NULL);
    if (process == NULL) {
        g_warning ("Cannot run pkexec %s: %s", self->source->set_tool, error->message);
        /* Not inside this handler: set back while GTK still hands on the user's change, the row
         * notifies again and the handler would run the tool once more */
        g_idle_add_full (G_PRIORITY_DEFAULT_IDLE, sync_idle_cb, g_object_ref (row), g_object_unref);
        return;
    }
    g_subprocess_wait_check_async (process, NULL, set_done_cb, g_object_ref (row));
}

/**
 * cc_plinius_epo_setup:
 * @page: the Location page
 *
 * Adds the group "Faster GPS Fix" right below the location switch, for the first package of
 * sources[] that is installed. Returns %FALSE without any.
 */
gboolean
cc_plinius_epo_setup (AdwPreferencesPage *page)
{
    g_autoptr(GFile) dir = NULL;
    AdwPreferencesGroup *group;
    GtkWidget *row, *last_row, *last;
    const EpoSource *source = NULL;
    PliniusEpo *self;

    for (gsize i = 0; i < G_N_ELEMENTS (sources) && source == NULL; i++) {
        if (g_file_test (sources[i].set_tool, G_FILE_TEST_IS_EXECUTABLE))
            source = &sources[i];
    }
    if (source == NULL)
        return FALSE;

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_page_insert (page, group, 1);

    row = adw_switch_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Faster GPS Fix"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), P_(source->subtitle));
    adw_preferences_group_add (group, row);

    last_row = adw_action_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (last_row), P_("Last Download"));
    last = gtk_label_new (NULL);
    gtk_widget_add_css_class (last, "dim-label");
    adw_action_row_add_suffix (ADW_ACTION_ROW (last_row), last);
    gtk_widget_set_visible (last_row, FALSE);
    adw_preferences_group_add (group, last_row);

    self = g_new0 (PliniusEpo, 1);
    self->source = source;
    self->row = ADW_SWITCH_ROW (row);
    self->last_row = ADW_ACTION_ROW (last_row);
    self->last = GTK_LABEL (last);
    g_object_set_data_full (G_OBJECT (row), "plinius-epo", self, epo_free);

    /* The services replace the stamp (rename), so watch its directory */
    dir = g_file_new_for_path (source->dir);
    self->monitor = g_file_monitor_directory (dir, G_FILE_MONITOR_NONE, NULL, NULL);
    if (self->monitor)
        g_signal_connect (self->monitor, "changed", G_CALLBACK (stamp_changed_cb), self);

    sync_from_conf (self);
    g_signal_connect (row, "notify::active", G_CALLBACK (on_active_changed), self);
    return TRUE;
}
