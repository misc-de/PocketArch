/* Stand-in for gnome-desktop-4's gnome-languages.h (not on the host): the functions the locale
 * names use, over the table in gnome_languages_stub.c. */
#pragma once

#include <glib.h>

char **gnome_get_all_locales (void);
gboolean gnome_parse_locale (const char *locale, char **language, char **country, char **codeset, char **modifier);
char *gnome_normalize_locale (const char *locale);
char *gnome_get_language_from_code (const char *code, const char *translation);
char *gnome_get_country_from_code (const char *code, const char *translation);
char *gnome_get_translated_modifier (const char *modifier, const char *translation);
char *gnome_get_language_from_locale (const char *locale, const char *translation);
char *gnome_get_country_from_locale (const char *locale, const char *translation);

/* How often the functions ran that check every locale of the system in the real library */
extern int gnome_languages_slow_calls;
