/*
 * cc-plinius-power-options.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

#include "shell/cc-panel.h"

G_BEGIN_DECLS

GtkWidget *cc_plinius_power_options_row_new (CcPanel *panel, AdwPreferencesPage *from, AdwPreferencesGroup *mode_group,
                                             AdwPreferencesGroup *saver_group, GDBusProxy *profiles);

G_END_DECLS
