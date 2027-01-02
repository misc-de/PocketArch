/*
 * cc-plinius-sound.c
 *
 * "Enhanced Sound" on the Sound page, the last row of the group Output: music and videos on the
 * phone's speaker go through a sound processing tuned for it, the one of the phone's maker or our
 * own. audio-hal-bridge does it and follows the switch at once (the key enhance-speaker of
 * org.pocketarch.sound); off, the sound goes to the speaker as it is.
 *
 * Nothing of this shows without the bridge's schema, or on a phone without such a processing: where
 * there is one, the bridge keeps a file in the runtime directory while it runs. Our own strings use the gettext domain
 * plinius-control-center (not GNOME's po/).
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-sound"

#include "cc-plinius-sound.h"

#define PLINIUS_DOMAIN "plinius-control-center"
#define P_(String) g_dgettext (PLINIUS_DOMAIN, String)

#define SCHEMA "org.pocketarch.sound"
#define KEY "enhance-speaker"
#define AVAILABLE "audio-hal-bridge-enhances"

/**
 * cc_plinius_sound_setup:
 * @group: the group Output of the Sound page
 *
 * Adds the switch "Enhanced Sound" below the rows of @group. Returns %FALSE when the phone has
 * nothing to switch.
 */
gboolean
cc_plinius_sound_setup (AdwPreferencesGroup *group)
{
    GSettingsSchemaSource *source = g_settings_schema_source_get_default ();
    g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup (source, SCHEMA, TRUE) : NULL;
    g_autofree char *available = g_build_filename (g_get_user_runtime_dir (), AVAILABLE, NULL);
    g_autoptr(GSettings) settings = NULL;
    GtkWidget *row;

    if (schema == NULL || !g_settings_schema_has_key (schema, KEY) || !g_file_test (available, G_FILE_TEST_EXISTS))
        return FALSE;

    row = adw_switch_row_new ();
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), P_("Enhanced Sound"));
    adw_action_row_set_subtitle (ADW_ACTION_ROW (row), P_("Louder and fuller music and videos on the phone's speaker"));
    adw_preferences_group_add (group, row);

    /* The binding keeps the settings alive as long as the row */
    settings = g_settings_new (SCHEMA);
    g_settings_bind (settings, KEY, row, "active", G_SETTINGS_BIND_DEFAULT);
    return TRUE;
}
