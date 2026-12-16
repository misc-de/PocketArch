/*
 * cc-plinius-locales.h
 *
 * Plinius: the names of every locale of the system, from a cache.
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <glib-object.h>

G_BEGIN_DECLS

typedef struct {
    char *id;             /* de_DE.UTF-8 */
    char *language;       /* in its own language: Deutsch */
    char *language_local; /* in the language of Settings: German */
    char *country;        /* Deutschland; NULL without a country */
    char *country_local;  /* Germany */
    char *title;          /* Deutsch (Deutschland) */
    char *format;         /* Deutschland (Deutsch); NULL without a country */
    char *format_local;   /* Germany (German) */
    char *format_c;       /* the same in English */
} CcPliniusLocale;

/* @locales: of CcPliniusLocale, in the order of gnome_get_all_locales() */
typedef void (*CcPliniusLocalesReady) (GObject *owner, GPtrArray *locales);

void cc_plinius_locales_load (GObject *owner, CcPliniusLocalesReady ready);
gboolean cc_plinius_locales_loaded (void);
const CcPliniusLocale *cc_plinius_locales_find (const char *id);
char *cc_plinius_locales_title (const char *id);
char *cc_plinius_locales_format (const char *id);

/* For the helper process */
GPtrArray *cc_plinius_locales_compute (void);
char *cc_plinius_locales_to_text (GPtrArray *locales);

G_END_DECLS
