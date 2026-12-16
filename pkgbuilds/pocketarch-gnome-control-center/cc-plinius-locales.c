/*
 * cc-plinius-locales.c
 *
 * Plinius: the names of every locale of the system, from a cache. The first name gnome-desktop
 * gives for a locale makes it check all of them with newlocale(), and the names in a locale's own
 * language load that language's translations: 0.4-0.6 s on the phone for its 249 locales, 1-3 s
 * while their files are not in the page cache yet. Region & Language and its two choosers waited
 * for that, the choosers on every opening.
 *
 * A process of its own (cc-plinius-locale-names) now collects the names once; gnome-desktop's
 * tables are not safe to use from a second thread. They are kept in
 * ~/.cache/gnome-control-center/locale-names: a first line that says what they were made from (the
 * installed locales, iso-codes, the language of Settings), then one line per locale.
 *
 * SPDX-License-Identifier: MIT
 */

#undef G_LOG_DOMAIN
#define G_LOG_DOMAIN "cc-plinius-locales"

#include "cc-plinius-locales.h"

#include <errno.h>
#include <gio/gio.h>
#include <glib/gstdio.h>
#include <locale.h>
#include <string.h>

#define GNOME_DESKTOP_USE_UNSTABLE_API
#include <libgnome-desktop/gnome-languages.h>

#define LOCALE_DIR "/usr/lib/locale"
#define ISO_CODES_DIR "/usr/share/xml/iso-codes"

#define N_FIELDS (sizeof (CcPliniusLocale) / sizeof (char *))

typedef struct {
    GWeakRef owner;
    CcPliniusLocalesReady ready;
} Waiter;

static GPtrArray *loaded;       /* of CcPliniusLocale */
static GHashTable *loaded_ids;  /* locale_key() -> CcPliniusLocale in loaded */
static char *loaded_stamp;
static GSList *waiters;
static gboolean running;

static void
locale_free (gpointer data)
{
    char **fields = data;

    for (gsize i = 0; i < N_FIELDS; i++)
        g_free (fields[i]);
    g_free (fields);
}

static char *
language_name (const char *code, const char *modifier, const char *translation)
{
    g_autofree char *language = gnome_get_language_from_code (code, translation);
    g_autofree char *mod = NULL;

    if (modifier == NULL || language == NULL)
        return g_steal_pointer (&language);
    mod = gnome_get_translated_modifier (modifier, translation);
    return g_strdup_printf ("%s — %s", language, mod);
}

/* Slow: in the helper process, or here if that fails */
GPtrArray *
cc_plinius_locales_compute (void)
{
    GPtrArray *locales = g_ptr_array_new_with_free_func (locale_free);
    g_auto(GStrv) ids = gnome_get_all_locales ();

    for (char **id = ids; *id; id++) {
        g_autofree char *language = NULL, *country = NULL, *modifier = NULL;
        CcPliniusLocale *l;

        if (!gnome_parse_locale (*id, &language, &country, NULL, &modifier))
            continue;
        l = g_new0 (CcPliniusLocale, 1);
        l->id = g_strdup (*id);
        l->language = language_name (language, modifier, *id);
        l->language_local = language_name (language, modifier, NULL);
        if (country != NULL) {
            l->country = gnome_get_country_from_code (country, *id);
            l->country_local = gnome_get_country_from_code (country, NULL);
        }
        l->title = gnome_get_language_from_locale (*id, *id);
        l->format = gnome_get_country_from_locale (*id, *id);
        l->format_local = gnome_get_country_from_locale (*id, NULL);
        l->format_c = gnome_get_country_from_locale (*id, "C");
        g_ptr_array_add (locales, l);
    }
    return locales;
}

char *
cc_plinius_locales_to_text (GPtrArray *locales)
{
    GString *text = g_string_new (NULL);

    for (guint i = 0; i < locales->len; i++) {
        char **fields = locales->pdata[i];

        for (gsize f = 0; f < N_FIELDS; f++) {
            g_autofree char *field = g_strdup (fields[f] ? fields[f] : "");

            g_string_append (text, g_strdelimit (field, "\t\n", ' '));
            g_string_append_c (text, f + 1 < N_FIELDS ? '\t' : '\n');
        }
    }
    return g_string_free_and_steal (text);
}

/* NULL if it is not what cc_plinius_locales_to_text() writes */
static GPtrArray *
locales_from_text (const char *text)
{
    g_autoptr(GPtrArray) locales = g_ptr_array_new_with_free_func (locale_free);
    g_auto(GStrv) lines = g_strsplit (text, "\n", -1);

    for (char **line = lines; *line && **line; line++) {
        g_auto(GStrv) fields = g_strsplit (*line, "\t", -1);
        char **l;

        if (g_strv_length (fields) != N_FIELDS || *fields[0] == '\0')
            return NULL;
        l = (char **) g_new0 (CcPliniusLocale, 1);
        for (gsize f = 0; f < N_FIELDS; f++)
            if (*fields[f])
                l[f] = g_strdup (fields[f]);
        g_ptr_array_add (locales, l);
    }
    return locales->len > 0 ? g_steal_pointer (&locales) : NULL;
}

/* What the names depend on */
static char *
current_stamp (void)
{
    const char *dirs[] = { LOCALE_DIR, ISO_CODES_DIR };
    const char *language = g_getenv ("LANGUAGE");
    GString *stamp = g_string_new ("v2");

    for (guint i = 0; i < G_N_ELEMENTS (dirs); i++) {
        GStatBuf st;

        if (g_stat (dirs[i], &st) == 0)
            g_string_append_printf (stamp, " %" G_GINT64_FORMAT, (gint64) st.st_mtime);
    }
    g_string_append_printf (stamp, " %s %s", setlocale (LC_MESSAGES, NULL), language ? language : "");
    g_strdelimit (stamp->str, "\n", ' ');
    return g_string_free_and_steal (stamp);
}

static char *
cache_path (void)
{
    return g_build_filename (g_get_user_cache_dir (), "gnome-control-center", "locale-names", NULL);
}

/* "en_US.utf-8" and "en_US.UTF-8" are the same locale */
static char *
locale_key (const char *id)
{
    GString *key = g_string_new (NULL);
    gboolean codeset = FALSE;

    for (const char *c = id; *c; c++) {
        if (*c == '.')
            codeset = TRUE;
        else if (*c == '@')
            codeset = FALSE;
        if (codeset && *c == '-')
            continue;
        g_string_append_c (key, codeset ? g_ascii_tolower (*c) : *c);
    }
    return g_string_free_and_steal (key);
}

static void
take_locales (GPtrArray *locales, const char *stamp)
{
    g_clear_pointer (&loaded_ids, g_hash_table_unref);
    g_clear_pointer (&loaded, g_ptr_array_unref);
    loaded = locales;
    loaded_ids = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, NULL);
    for (guint i = 0; i < loaded->len; i++) {
        CcPliniusLocale *l = loaded->pdata[i];

        g_hash_table_insert (loaded_ids, locale_key (l->id), l);
    }
    g_set_str (&loaded_stamp, stamp);
}

static gboolean
load_cache (const char *stamp)
{
    g_autofree char *path = cache_path ();
    g_autofree char *text = NULL;
    GPtrArray *locales;
    char *body;

    if (!g_file_get_contents (path, &text, NULL, NULL) || !(body = strchr (text, '\n')))
        return FALSE;
    *body++ = '\0';
    if (!g_str_equal (text, stamp) || !(locales = locales_from_text (body)))
        return FALSE;
    take_locales (locales, stamp);
    return TRUE;
}

static void
save_cache (const char *stamp, const char *body)
{
    g_autofree char *path = cache_path ();
    g_autofree char *dir = g_path_get_dirname (path);
    g_autofree char *text = g_strconcat (stamp, "\n", body, NULL);
    g_autoptr(GError) error = NULL;

    if (g_mkdir_with_parents (dir, 0700) != 0 || !g_file_set_contents (path, text, -1, &error))
        g_warning ("Could not keep the names of the locales: %s", error ? error->message : g_strerror (errno));
}

static void
tell_waiters (void)
{
    g_autoptr(GPtrArray) locales = g_ptr_array_ref (loaded);
    GSList *all = g_slist_reverse (g_steal_pointer (&waiters));

    for (GSList *w = all; w; w = w->next) {
        Waiter *waiter = w->data;
        g_autoptr(GObject) owner = g_weak_ref_get (&waiter->owner);

        if (owner != NULL)
            waiter->ready (owner, locales);
        g_weak_ref_clear (&waiter->owner);
        g_free (waiter);
    }
    g_slist_free (all);
}

static void
helper_done_cb (GObject *source, GAsyncResult *result, gpointer data)
{
    g_autofree char *stamp = data;
    g_autofree char *now = current_stamp ();
    g_autofree char *out = NULL;
    g_autoptr(GError) error = NULL;
    GPtrArray *locales = NULL;

    running = FALSE;
    if (g_subprocess_communicate_utf8_finish (G_SUBPROCESS (source), result, &out, NULL, &error)
        && g_subprocess_get_successful (G_SUBPROCESS (source)) && out != NULL)
        locales = locales_from_text (out);

    if (locales != NULL) {
        /* Locales installed meanwhile: these names do for now, the next page asks again */
        if (g_str_equal (stamp, now))
            save_cache (stamp, out);
    } else {
        g_warning ("No names from the helper (%s), collecting them here", error ? error->message : "failed");
        locales = cc_plinius_locales_compute ();
    }
    take_locales (locales, stamp);
    tell_waiters ();
}

static void
start_helper (void)
{
    g_autoptr(GError) error = NULL;
    g_autoptr(GSubprocess) helper = NULL;
    g_autofree char *stamp = current_stamp ();

    helper = g_subprocess_new (G_SUBPROCESS_FLAGS_STDOUT_PIPE, &error, PLINIUS_LOCALE_NAMES, NULL);
    if (helper == NULL) {
        g_warning ("%s, collecting the names of the locales here", error->message);
        take_locales (cc_plinius_locales_compute (), stamp);
        tell_waiters ();
        return;
    }
    running = TRUE;
    g_subprocess_communicate_utf8_async (helper, NULL, NULL, helper_done_cb, g_steal_pointer (&stamp));
}

/* Calls @ready with the names: at once if they are there, otherwise when the helper has them, if
 * @owner is still alive then. */
void
cc_plinius_locales_load (GObject *owner, CcPliniusLocalesReady ready)
{
    g_autofree char *stamp = current_stamp ();
    Waiter *waiter;

    if (g_strcmp0 (stamp, loaded_stamp) == 0 || load_cache (stamp)) {
        g_autoptr(GPtrArray) locales = g_ptr_array_ref (loaded);

        ready (owner, locales);
        return;
    }
    waiter = g_new0 (Waiter, 1);
    g_weak_ref_init (&waiter->owner, owner);
    waiter->ready = ready;
    waiters = g_slist_prepend (waiters, waiter);
    if (!running)
        start_helper ();
}

gboolean
cc_plinius_locales_loaded (void)
{
    return loaded != NULL;
}

/* NULL for a locale the system does not have, and before the names are loaded */
const CcPliniusLocale *
cc_plinius_locales_find (const char *id)
{
    g_autofree char *key = NULL;

    if (loaded == NULL || id == NULL)
        return NULL;
    key = locale_key (id);
    return g_hash_table_lookup (loaded_ids, key);
}

/* "Deutsch (Deutschland)"; a locale that is not among the loaded ones costs gnome-desktop's check */
char *
cc_plinius_locales_title (const char *id)
{
    const CcPliniusLocale *l = cc_plinius_locales_find (id);

    return l ? g_strdup (l->title) : gnome_get_language_from_locale (id, id);
}

/* "Deutschland (Deutsch)" */
char *
cc_plinius_locales_format (const char *id)
{
    const CcPliniusLocale *l = cc_plinius_locales_find (id);

    return l ? g_strdup (l->format) : gnome_get_country_from_locale (id, id);
}
