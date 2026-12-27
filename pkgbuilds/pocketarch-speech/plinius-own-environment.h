/* SPDX-License-Identifier: MIT */
/*
 * own_environment(): a service that others trust by its AppArmor label runs in an environment of its own.
 *
 * The label (pocketarch-apparmor) belongs to the program's path, so whoever starts the program gets a
 * process with the label, and the environment is the starter's. In it a stranger would name another
 * pw-record (PATH), another sound server or client configuration (PIPEWIRE_*, XDG_*), other voices and
 * settings (HOME, XDG_*, GSETTINGS_*, ESPEAK_DATA_PATH), and libraries for the programs the service
 * starts (LD_*), which have no label that keeps them out. The service would then say or hear what the
 * stranger wants, under a name the voice assistant believes.
 *
 * So the first thing the program does is to run itself again with an environment made here: the home
 * directory of the account (from the password database), its runtime directory, /usr/bin, and PipeWire's
 * configuration from the package alone. Taken over are only the address of the session bus (on another bus
 * nobody asks the service) and the language. Run again rather than cleaned: the dynamic loader and the
 * libraries have read their variables before main(). The kernel names the process after /proc/self/exe
 * then, so it gets its name back: ps, the journal and the kernel's messages about memory go by it.
 *
 * pocketarch-dictate and pocketarch-speech have the same file.
 */
#pragma once

#include <glib.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <unistd.h>

extern char **environ;

/* Returns only in the environment made here */
static void
own_environment (char **argv)
{
  static const char *const kept[] = { "DBUS_SESSION_BUS_ADDRESS", "LANG", "LANGUAGE", "LC_ALL", "LC_MESSAGES" };
  const struct passwd *account = getpwuid (getuid ());
  g_autoptr (GPtrArray) own = g_ptr_array_new_with_free_func (g_free);
  guint same = 0;

  g_ptr_array_add (own, g_strdup ("PATH=/usr/bin"));
  /* Neither ~/.config/pipewire nor /etc/pipewire: any program of the account writes the first */
  g_ptr_array_add (own, g_strdup ("PIPEWIRE_CONFIG_DIR=/usr/share/pipewire"));
  g_ptr_array_add (own, g_strdup_printf ("XDG_RUNTIME_DIR=/run/user/%u", (guint) getuid ()));
  if (account)
    g_ptr_array_add (own, g_strdup_printf ("HOME=%s", account->pw_dir));
  for (gsize i = 0; i < G_N_ELEMENTS (kept); i++) {
    const char *value = getenv (kept[i]);

    if (value)
      g_ptr_array_add (own, g_strdup_printf ("%s=%s", kept[i], value));
  }

  while (environ && environ[same] && same < own->len && strcmp (environ[same], own->pdata[same]) == 0)
    same++;
  if (same == own->len && environ[same] == NULL) {
    const char *slash = strrchr (argv[0], '/');

    prctl (PR_SET_NAME, slash ? slash + 1 : argv[0]);
    return;
  }
  g_ptr_array_add (own, NULL);
  execve ("/proc/self/exe", argv, (char **) own->pdata);
  perror ("Cannot start in an environment of its own");
  exit (1);
}
