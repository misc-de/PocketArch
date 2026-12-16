/*
 * Harness for the long presses in the app grid of pocketarch-phosh 0162 (the blocks "Plinius hook:" of
 * feedback-manager.c and "Plinius long press:" of app-grid-base-button.c of the prepared tree, see
 * test_desktop_phosh_long_press.py): GTK's own scrolled window and gestures, with a button in it
 * built as PhoshAppGridBaseButton's, and touches put together here.
 *
 *   argv: scrolls|fixed (whether the window can scroll and so keeps the touch to itself at first)
 *         COMMAND...: "hold MS", "move DY" (by steps of 4 pixels), "up", each after a first touch
 *
 * stdout: "buzz MS" (haptic feedback), "long MS" (the button's long press), both with the
 * milliseconds since the touch began, "click" and at the end "scrolled PIXELS". A click after a long
 * press says nothing about Phosh: no grid and no menu take the touch here.
 */
#include <gtk/gtk.h>
#include <stdio.h>
#include <stdlib.h>

static gint64 began;
static GdkWindow *touched;
static GdkDevice *device;
/* The finger, in root coordinates */
static int at_x, at_y;

static int
since (void)
{
  return (int) ((g_get_monotonic_time () - began) / 1000);
}

static void
phosh_trigger_feedback (const char *name, gboolean important)
{
  g_assert_cmpstr (name, ==, "button-pressed");
  g_print ("buzz %d\n", since ());
}

#include HOOK_SOURCE
#include LONG_PRESS_SOURCE

static void
on_long_pressed (GtkGesture *gesture, double x, double y, gpointer data)
{
  g_print ("long %d\n", since ());
  gtk_gesture_set_state (gesture, GTK_EVENT_SEQUENCE_CLAIMED);
}

static void
on_clicked (void)
{
  g_print ("click\n");
}

static void
touch (GdkEventType type)
{
  GdkEvent *event = gdk_event_new (type);
  int root_x, root_y;

  gdk_window_get_origin (touched, &root_x, &root_y);
  event->touch.window = g_object_ref (touched);
  event->touch.time = (guint32) (g_get_monotonic_time () / 1000);
  event->touch.x = at_x - root_x;
  event->touch.y = at_y - root_y;
  event->touch.x_root = at_x;
  event->touch.y_root = at_y;
  event->touch.sequence = GINT_TO_POINTER (1);
  event->touch.emulating_pointer = TRUE;
  gdk_event_set_device (event, gdk_device_get_associated_device (device));
  gdk_event_set_source_device (event, device);
  gtk_main_do_event (event);
  gdk_event_free (event);
}

static gboolean
quit (gpointer data)
{
  gtk_main_quit ();
  return G_SOURCE_REMOVE;
}

static void
run (int ms)
{
  g_timeout_add (ms, quit, NULL);
  gtk_main ();
}

int
main (int argc, char **argv)
{
  GtkWidget *window, *scrolled, *box, *child, *button;
  GtkGesture *gesture;
  g_autoptr (GTypeClass) type_class = NULL;
  g_autoptr (GList) slaves = NULL;

  if (!gtk_init_check (&argc, &argv))
    return 77;
  g_object_set (gtk_settings_get_default (), "gtk-long-press-time", 500, NULL);

  slaves = gdk_seat_get_slaves (gdk_display_get_default_seat (gdk_display_get_default ()),
                                GDK_SEAT_CAPABILITY_ALL);
  for (GList *l = slaves; l; l = l->next)
    if (gdk_device_get_source (l->data) == GDK_SOURCE_TOUCHSCREEN)
      device = l->data;
  g_assert_nonnull (device);

  window = gtk_window_new (GTK_WINDOW_TOPLEVEL);
  gtk_window_set_default_size (GTK_WINDOW (window), 300, 400);
  scrolled = gtk_scrolled_window_new (NULL, NULL);
  gtk_scrolled_window_set_policy (GTK_SCROLLED_WINDOW (scrolled), GTK_POLICY_NEVER,
                                  g_str_equal (argv[1], "scrolls") ? GTK_POLICY_EXTERNAL
                                                                   : GTK_POLICY_NEVER);
  box = gtk_flow_box_new ();
  gtk_widget_set_valign (box, GTK_ALIGN_START);
  gtk_widget_set_size_request (box, -1, g_str_equal (argv[1], "scrolls") ? 2000 : 200);
  child = gtk_flow_box_child_new ();
  button = gtk_button_new_with_label ("App");
  gtk_container_add (GTK_CONTAINER (child), button);
  gtk_container_add (GTK_CONTAINER (box), child);
  gtk_container_add (GTK_CONTAINER (scrolled), box);
  gtk_container_add (GTK_CONTAINER (window), scrolled);
  g_signal_connect (button, "clicked", G_CALLBACK (on_clicked), NULL);

  /* As in app-grid-button.ui */
  gesture = gtk_gesture_long_press_new (child);
  gtk_gesture_single_set_touch_only (GTK_GESTURE_SINGLE (gesture), TRUE);
  gtk_event_controller_set_propagation_phase (GTK_EVENT_CONTROLLER (gesture), GTK_PHASE_CAPTURE);
  g_signal_connect (gesture, "pressed", G_CALLBACK (on_long_pressed), NULL);
  phosh_app_grid_base_button_plinius_shorten_long_press (gesture);

  type_class = g_type_class_ref (GTK_TYPE_GESTURE_LONG_PRESS);
  g_signal_add_emission_hook (g_signal_lookup ("pressed", GTK_TYPE_GESTURE_LONG_PRESS), 0,
                              on_signal_hook, (gpointer) "button-pressed", NULL);

  gtk_widget_show_all (window);
  run (200);

  touched = gtk_button_get_event_window (GTK_BUTTON (button));
  gdk_window_get_origin (touched, &at_x, &at_y);
  at_x += 20;
  at_y += 20;
  began = g_get_monotonic_time ();
  touch (GDK_TOUCH_BEGIN);
  for (int i = 2; i < argc; i++) {
    int value = 0;

    if (sscanf (argv[i], "hold %d", &value) == 1) {
      run (value);
    } else if (sscanf (argv[i], "move %d", &value) == 1) {
      for (int d = 0; d < abs (value); d += 4) {
        at_y += value > 0 ? 4 : -4;
        touch (GDK_TOUCH_UPDATE);
        run (5);
      }
    } else {
      g_assert_cmpstr (argv[i], ==, "up");
      touch (GDK_TOUCH_END);
      run (50);
    }
  }
  g_print ("scrolled %d\n", (int) gtk_adjustment_get_value (
             gtk_scrolled_window_get_vadjustment (GTK_SCROLLED_WINDOW (scrolled))));
  g_object_unref (gesture);
  gtk_widget_destroy (window);
  return 0;
}
