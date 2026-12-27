/*
 * cc-plinius-external-display.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <adwaita.h>

#include "shell/cc-panel.h"

G_BEGIN_DECLS

typedef struct _CcPliniusExternalDisplay CcPliniusExternalDisplay;

/* A mode the monitor offers */
typedef struct {
    int width;
    int height;
    int rate; /* in mHz */
    gboolean current;
    gboolean preferred;
} CcPliniusMonitorMode;

gboolean                  cc_plinius_external_display_has_port      (const char *drm_dir);
gboolean                  cc_plinius_external_display_is_monitor    (const char *connector);
GPtrArray                *cc_plinius_external_display_list_sessions (const char *dir_path);
CcPliniusExternalDisplay *cc_plinius_external_display_new           (CcPanel           *panel,
                                                                     AdwNavigationPage *phone_page);
AdwPreferencesGroup      *cc_plinius_external_display_get_group     (CcPliniusExternalDisplay *self);
void                      cc_plinius_external_display_set_monitor   (CcPliniusExternalDisplay *self,
                                                                     const char               *name,
                                                                     const char               *details);
void                      cc_plinius_external_display_set_modes     (CcPliniusExternalDisplay *self,
                                                                     const char               *vendor,
                                                                     const char               *product,
                                                                     GArray                   *modes);
void                      cc_plinius_external_display_free          (CcPliniusExternalDisplay *self);

G_DEFINE_AUTOPTR_CLEANUP_FUNC (CcPliniusExternalDisplay, cc_plinius_external_display_free)

G_END_DECLS
