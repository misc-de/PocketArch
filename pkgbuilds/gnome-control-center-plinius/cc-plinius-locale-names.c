/*
 * cc-plinius-locale-names.c
 *
 * Plinius: prints the names of every locale of the system for cc-plinius-locales.c, in a process
 * of its own so that Settings does not wait for it.
 *
 * SPDX-License-Identifier: MIT
 */

#include "cc-plinius-locales.h"

#include <locale.h>
#include <stdio.h>

int
main (void)
{
    g_autoptr(GPtrArray) locales = NULL;
    g_autofree char *text = NULL;

    setlocale (LC_ALL, "");
    locales = cc_plinius_locales_compute ();
    text = cc_plinius_locales_to_text (locales);
    return fputs (text, stdout) < 0 || fflush (stdout) != 0;
}
