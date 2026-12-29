/*
 * Harness for PhoshRevealer of pocketarch-phosh 0189 (see test_desktop_phosh_revealer_gap.py):
 * the prepared src/revealer.c with its own revealer.ui, on GTK 3, in a bar as the top bar has it.
 *
 *   harness STEP...
 *     map        the bar is shown and drawn
 *     unmap      the bar is hidden
 *     show/hide  PhoshRevealer:show-child
 *     wait MS    the main loop runs
 *   Prints "visible 0|1" (the child), "width N" (the room the revealer asks for).
 */
#include <gtk/gtk.h>
#include <stdlib.h>
#include <string.h>

#include "revealer.h"

static void
wait_ms (int ms)
{
  gint64 end = g_get_monotonic_time () + ms * G_TIME_SPAN_MILLISECOND;

  while (g_get_monotonic_time () < end) {
    if (!gtk_main_iteration_do (FALSE))
      g_usleep (1000);
  }
}

int
main (int argc, char **argv)
{
  GtkWidget *window, *bar, *child, *revealer;
  int width;

  gtk_init (&argc, &argv);
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", TRUE, NULL);

  window = gtk_window_new (GTK_WINDOW_TOPLEVEL);
  bar = gtk_box_new (GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_container_add (GTK_CONTAINER (window), bar);
  gtk_widget_show (window);

  /* Not visible by itself, as the status icons */
  child = gtk_drawing_area_new ();
  gtk_widget_set_size_request (child, 24, 24);
  revealer = g_object_new (PHOSH_TYPE_REVEALER, "visible", TRUE, "child", child, NULL);
  gtk_box_pack_start (GTK_BOX (bar), revealer, FALSE, FALSE, 0);

  for (int i = 1; i < argc; i++) {
    if (g_str_equal (argv[i], "map")) {
      gtk_widget_show (bar);
      wait_ms (200);
      g_assert_true (gtk_widget_get_mapped (revealer));
    } else if (g_str_equal (argv[i], "unmap")) {
      gtk_widget_hide (bar);
    } else if (g_str_equal (argv[i], "show")) {
      phosh_revealer_set_show_child (PHOSH_REVEALER (revealer), TRUE);
    } else if (g_str_equal (argv[i], "hide")) {
      phosh_revealer_set_show_child (PHOSH_REVEALER (revealer), FALSE);
    } else if (g_str_equal (argv[i], "wait")) {
      wait_ms (atoi (argv[++i]));
    } else {
      g_error ("Unknown step %s", argv[i]);
    }
  }

  gtk_widget_get_preferred_width (revealer, NULL, &width);
  g_print ("visible %d\nwidth %d\n", gtk_widget_get_visible (child), width);
  return 0;
}
