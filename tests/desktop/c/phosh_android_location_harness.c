/*
 * Harness for android-location.c of pocketarch-phosh 0160 (included from the patch, see
 * test_desktop_phosh_android_location.py): whether Android uses the location, as
 * gnss-nmea-bridge tells on the system bus of the environment (a private dbus-daemon).
 *
 *   harness          "in-use 0|1" once the proxy is there and at each signal the location
 *                    manager follows, until SIGTERM
 *   harness cancel   "cancelled": the manager went away before the proxy was there
 */
#include <gio/gio.h>
#include <glib-unix.h>
#include <stdio.h>

#include ANDROID_LOCATION_SOURCE

static GDBusProxy *proxy;

static void
report (void)
{
  printf ("in-use %d\n", phosh_android_location_in_use (proxy));
  fflush (stdout);
}

static void
on_ready (GObject *source, GAsyncResult *res, gpointer loop)
{
  g_autoptr (GError) err = NULL;

  proxy = phosh_android_location_new_finish (res, &err);
  if (!proxy) {
    puts (g_error_matches (err, G_IO_ERROR, G_IO_ERROR_CANCELLED) ? "cancelled" : err->message);
    g_main_loop_quit (loop);
    return;
  }
  g_signal_connect_swapped (proxy, "g-properties-changed", G_CALLBACK (report), NULL);
  g_signal_connect_swapped (proxy, "notify::g-name-owner", G_CALLBACK (report), NULL);
  report ();
}

static gboolean
on_term (gpointer loop)
{
  g_main_loop_quit (loop);
  return G_SOURCE_REMOVE;
}

int
main (int argc, char **argv)
{
  g_autoptr (GMainLoop) loop = g_main_loop_new (NULL, FALSE);
  g_autoptr (GCancellable) cancel = g_cancellable_new ();

  g_unix_signal_add (SIGTERM, on_term, loop);
  g_assert (!phosh_android_location_in_use (NULL));
  phosh_android_location_new (cancel, on_ready, loop);
  if (argc > 1)
    g_cancellable_cancel (cancel);
  g_main_loop_run (loop);
  g_clear_object (&proxy);
  return 0;
}
