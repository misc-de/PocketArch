/* gnome-desktop's locale names over a small table: twelve real locales, of which one has a
 * modifier and one no country, and 60 made-up ones, so that the lists are longer than the rows
 * the choosers add at once. @translation: the locale itself gives its own names, NULL and "C"
 * the English ones. */
#include <libgnome-desktop/gnome-languages.h>

#include <string.h>

int gnome_languages_slow_calls;

typedef struct {
    const char *id, *language, *country, *own_language, *own_country, *en_language, *en_country;
} Entry;

static const Entry table[] = {
    { "de_AT.UTF-8", "de", "AT", "Deutsch", "Österreich", "German", "Austria" },
    { "de_DE.UTF-8", "de", "DE", "Deutsch", "Deutschland", "German", "Germany" },
    { "en_GB.UTF-8", "en", "GB", "English", "United Kingdom", "English", "United Kingdom" },
    { "en_US.UTF-8", "en", "US", "English", "United States", "English", "United States" },
    { "eo.UTF-8", "eo", NULL, "Esperanto", NULL, "Esperanto", NULL },
    { "es_ES.UTF-8", "es", "ES", "Español", "España", "Spanish", "Spain" },
    { "fr_FR.UTF-8", "fr", "FR", "Français", "France", "French", "France" },
    { "it_IT.UTF-8", "it", "IT", "Italiano", "Italia", "Italian", "Italy" },
    { "pl_PL.UTF-8", "pl", "PL", "Polski", "Polska", "Polish", "Poland" },
    { "ru_RU.UTF-8", "ru", "RU", "Русский", "Россия", "Russian", "Russia" },
    { "sr_RS.UTF-8@latin", "sr", "RS", "Srpski", "Srbija", "Serbian", "Serbia" },
    { "uk_UA.UTF-8", "uk", "UA", "Українська", "Україна", "Ukrainian", "Ukraine" },
};

static const Entry *
entry (int i)
{
    static Entry made[60];

    if (i < (int) G_N_ELEMENTS (table))
        return &table[i];
    i -= G_N_ELEMENTS (table);
    if (i >= (int) G_N_ELEMENTS (made))
        return NULL;
    if (!made[i].id) {
        made[i].id = g_strdup_printf ("q%c_%02d.UTF-8", 'a' + i / 10, i);
        made[i].language = g_strdup_printf ("q%c", 'a' + i / 10);
        made[i].country = g_strdup_printf ("%02d", i);
        made[i].own_language = g_strdup_printf ("Lingo %c", 'A' + i / 10);
        made[i].own_country = g_strdup_printf ("Land %02d", i);
        made[i].en_language = g_strdup_printf ("Made-up %c", 'A' + i / 10);
        made[i].en_country = g_strdup_printf ("Country %02d", i);
    }
    return &made[i];
}

static gboolean
english (const char *translation)
{
    return translation == NULL || g_str_equal (translation, "C");
}

static const Entry *
by_id (const char *id)
{
    const Entry *e;

    for (int i = 0; (e = entry (i)); i++)
        if (g_str_equal (e->id, id))
            return e;
    return NULL;
}

char **
gnome_get_all_locales (void)
{
    GPtrArray *ids = g_ptr_array_new ();
    const Entry *e;

    gnome_languages_slow_calls++;
    /* One the parser does not take */
    g_ptr_array_add (ids, g_strdup ("broken"));
    for (int i = 0; (e = entry (i)); i++)
        g_ptr_array_add (ids, g_strdup (e->id));
    g_ptr_array_add (ids, NULL);
    return (char **) g_ptr_array_free (ids, FALSE);
}

gboolean
gnome_parse_locale (const char *locale, char **language, char **country, char **codeset, char **modifier)
{
    const Entry *e = by_id (locale);
    const char *at = strchr (locale, '@');

    if (!e)
        return FALSE;
    if (language)
        *language = g_strdup (e->language);
    if (country)
        *country = g_strdup (e->country);
    if (codeset)
        *codeset = g_strdup ("UTF-8");
    if (modifier)
        *modifier = at ? g_strdup (at + 1) : NULL;
    return TRUE;
}

char *
gnome_normalize_locale (const char *locale)
{
    return g_strdup (locale);
}

char *
gnome_get_language_from_code (const char *code, const char *translation)
{
    const Entry *e;

    for (int i = 0; (e = entry (i)); i++)
        if (g_str_equal (e->language, code))
            return g_strdup (english (translation) ? e->en_language : e->own_language);
    return NULL;
}

char *
gnome_get_country_from_code (const char *code, const char *translation)
{
    const Entry *e;

    for (int i = 0; (e = entry (i)); i++)
        if (g_strcmp0 (e->country, code) == 0)
            return g_strdup (english (translation) ? e->en_country : e->own_country);
    return NULL;
}

char *
gnome_get_translated_modifier (const char *modifier, const char *translation)
{
    return g_ascii_strup (modifier, -1);
}

char *
gnome_get_language_from_locale (const char *locale, const char *translation)
{
    const Entry *e = by_id (locale);

    gnome_languages_slow_calls++;
    if (!e)
        return NULL;
    if (!e->country)
        return g_strdup (e->own_language);
    return english (translation) ? g_strdup_printf ("%s (%s)", e->en_language, e->en_country)
                                 : g_strdup_printf ("%s (%s)", e->own_language, e->own_country);
}

char *
gnome_get_country_from_locale (const char *locale, const char *translation)
{
    const Entry *e = by_id (locale);

    gnome_languages_slow_calls++;
    if (!e || !e->country)
        return NULL;
    return english (translation) ? g_strdup_printf ("%s (%s)", e->en_country, e->en_language)
                                 : g_strdup_printf ("%s (%s)", e->own_country, e->own_language);
}
