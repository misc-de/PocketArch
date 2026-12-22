/*
 * cc-plinius-securecall.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

G_BEGIN_DECLS

gboolean cc_plinius_securecall_add (AdwPreferencesPage *page);
gboolean cc_plinius_securecall_open_key (AdwPreferencesPage *page, const char *text);

G_END_DECLS
