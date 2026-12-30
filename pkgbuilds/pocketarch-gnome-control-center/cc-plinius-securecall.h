/*
 * cc-plinius-securecall.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

#include "shell/cc-panel.h"

G_BEGIN_DECLS

/* The page's tag, for a subpage named in the panel's parameters */
#define CC_PLINIUS_SECURECALL_TAG "encrypted-calls"

GtkWidget *cc_plinius_securecall_row_new (CcPanel *panel);
gboolean cc_plinius_securecall_open_key (CcPanel *panel, const char *text);

G_END_DECLS
