/*
 * cc-plinius-reset.h
 *
 * Reset an account, or the whole phone, on an account's page of Local Accounts.
 *
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <act/act.h>
#include <adwaita.h>

G_BEGIN_DECLS

void cc_plinius_reset_update (AdwPreferencesGroup *group, ActUser *user);

G_END_DECLS
