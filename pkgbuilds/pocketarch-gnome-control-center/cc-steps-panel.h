/*
 * cc-steps-panel.h
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include "shell/cc-panel.h"

G_BEGIN_DECLS

#define CC_TYPE_STEPS_PANEL (cc_steps_panel_get_type ())
G_DECLARE_FINAL_TYPE (CcStepsPanel, cc_steps_panel, CC, STEPS_PANEL, CcPanel)

void cc_steps_panel_static_init_func (void);

G_END_DECLS
