/* SPDX-License-Identifier: MIT */
/*
 * appaccess-label.h: who is behind a bus name, by the AppArmor label the kernel gave the bus when
 * the program connected (LinuxSecurityLabel of GetConnectionCredentials), for plinius-appaccessd
 * and its agent. The program file (/proc/PID/exe) says little: any program of the account can start
 * it with its own code inside (LD_PRELOAD); the profiles of pocketarch-apparmor keep that code out.
 */
#pragma once

#include <gio/gio.h>
#include <string.h>

/* The profile of the agent, and of Phosh, which shows its questions (pocketarch-apparmor) */
#define AGENT_PROFILE "plinius.appaccess-agent"
#define SHELL_PROFILE "plinius.phosh"

/* What the daemon refuses an agent with, besides AccessDenied */
#define ERROR_NOT_CONFINED "org.plinius.AppAccess1.Error.NotConfined"
#define ERROR_AGENT_EXISTS "org.plinius.AppAccess1.Error.AgentExists"

#ifndef AA_LSM_FILE
#define AA_LSM_FILE "/sys/kernel/security/lsm"
#endif
/* root's emergency brakes for all profiles (plinius-apparmor-load) */
#ifndef AA_BRAKE_OFF
#define AA_BRAKE_OFF "/etc/plinius-apparmor/off"
#endif
#ifndef AA_BRAKE_COMPLAIN
#define AA_BRAKE_COMPLAIN "/etc/plinius-apparmor/complain"
#endif

/* The profiles of the phone as a whole: at work, all of them only logging, none at all. A single
 * profile set to Learning or Off in GNOME Settings changes nothing here. */
enum { LABELS_ON, LABELS_LOG, LABELS_OFF };

static int
labels_state (void)
{
    g_autofree char *text = NULL;

    /* A list that cannot be read is no kernel without AppArmor */
    if (g_file_get_contents (AA_LSM_FILE, &text, NULL, NULL)) {
        g_auto(GStrv) names = g_strsplit (g_strstrip (text), ",", -1);

        if (!g_strv_contains ((const char *const *) names, "apparmor"))
            return LABELS_OFF;
    }
    if (g_file_test (AA_BRAKE_OFF, G_FILE_TEST_EXISTS))
        return LABELS_OFF;
    return g_file_test (AA_BRAKE_COMPLAIN, G_FILE_TEST_EXISTS) ? LABELS_LOG : LABELS_ON;
}

/* What the bus knows of the connection @name (a{sv}), NULL for nothing */
static GVariant *
credentials_of (GDBusConnection *bus, const char *name)
{
    g_autoptr(GVariant) reply = NULL;

    reply = g_dbus_connection_call_sync (bus, "org.freedesktop.DBus", "/org/freedesktop/DBus",
                                         "org.freedesktop.DBus", "GetConnectionCredentials",
                                         g_variant_new ("(s)", name), G_VARIANT_TYPE ("(a{sv})"),
                                         G_DBUS_CALL_FLAGS_NONE, 2000, NULL, NULL);
    return reply ? g_variant_get_child_value (reply, 0) : NULL;
}

/* The label in @creds, "NAME (enforce)", "NAME (complain)" or "unconfined"; NULL without one */
static char *
credentials_label (GVariant *creds)
{
    g_autoptr(GVariant) bytes = g_variant_lookup_value (creds, "LinuxSecurityLabel", G_VARIANT_TYPE_BYTESTRING);
    gsize len = 0;
    const char *text = bytes ? g_variant_get_fixed_array (bytes, &len, 1) : NULL;

    return text ? g_strndup (text, len) : NULL;
}
