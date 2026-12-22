/*
 * Harness for the keypad swipe of pocketarch-phosh 0176 (the block "Plinius keypad swipe:" of
 * lockscreen.c of the prepared tree, see test_desktop_phosh_keypad_swipe.py): libhandy's own
 * carousel with an info page and an unlock page, a keypad of GtkButtons in a grid on the unlock
 * page below some room, the block hooked into the window's capture phase as Phosh hooks it in,
 * and touches put together here.
 *
 *   argv: OPTION... COMMAND...
 *     options:  "plain" (the block is not connected: the carousel as Phosh had it),
 *               "horizontal", "rtl" (the carousel's orientation and text direction),
 *               "mouse" (button and motion events instead of touches), "drawing" (a finger
 *               draws a pattern on the pattern pad), "info" (the carousel starts on the info
 *               page instead of the unlock page)
 *     commands: "key N" (a finger down on the middle of key N), "room" (a finger down in the
 *               room above the keypad), "move DX DY" (by steps of up to 4 pixels, 5 ms apart),
 *               "hold MS", "up", "cancel", "right" (a press of the right mouse button on key 5),
 *               "probe" (prints whether the carousel swipes now)
 *
 * stdout: "digit N" for each click of a key, "interactive 0|1" after each "up", "cancel", "probe"
 * and at the end, and last "page N", the carousel's page once its animation is over.
 */
#include <gtk/gtk.h>
#include <handy.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef GtkWindow PhoshLockscreen;
typedef GtkWidget PhoshPatternPad;

typedef enum {
  PHOSH_LOCKSCREEN_PAGE_INFO,
  PHOSH_LOCKSCREEN_PAGE_EXTRA,
  PHOSH_LOCKSCREEN_PAGE_UNLOCK,
} PhoshLockscreenPage;

typedef struct {
  GtkWidget        *carousel;
  GtkWidget        *keypad;
  GtkWidget        *pattern_pad;
  gint64            last_input;
  gboolean          keypad_touch;
  GdkEventSequence *keypad_sequence;
  double            keypad_x;
  double            keypad_y;
  gboolean          keypad_swiped;
} PhoshLockscreenPrivate;

static PhoshLockscreenPrivate the_priv;
static gboolean drawing;
static int pattern_pad;

#define KEYPAD_SWIPE_DISTANCE 96
#define PHOSH_PATTERN_PAD(w) ((PhoshPatternPad *) (w))

static PhoshLockscreenPrivate *
phosh_lockscreen_get_instance_private (PhoshLockscreen *self)
{
  return &the_priv;
}

static gboolean
phosh_pattern_pad_get_drawing (PhoshPatternPad *pad)
{
  g_assert (pad == (PhoshPatternPad *) &pattern_pad);
  return drawing;
}

/* As Phosh has it, without the extra page */
static PhoshLockscreenPage
phosh_lockscreen_get_page (PhoshLockscreen *self)
{
  guint position = round (hdy_carousel_get_position (HDY_CAROUSEL (the_priv.carousel)));

  return position == 0 ? PHOSH_LOCKSCREEN_PAGE_INFO : PHOSH_LOCKSCREEN_PAGE_UNLOCK;
}

#include KEYPAD_SWIPE_SOURCE

static GtkWidget *keys[10];
static GtkWidget *room;
static GdkDevice *touchscreen, *mouse;
static gboolean use_mouse;
static GdkWindow *touched;
/* The finger, in root coordinates */
static int at_x, at_y;

static void
on_clicked (GtkButton *button)
{
  g_print ("digit %s\n", gtk_button_get_label (button));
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

static void
send (GdkEventType type, guint button)
{
  GdkEvent *event = gdk_event_new (type);
  guint32 time = (guint32) (g_get_monotonic_time () / 1000);
  int root_x, root_y;
  double x, y;

  gdk_window_get_origin (touched, &root_x, &root_y);
  x = at_x - root_x;
  y = at_y - root_y;

  switch (type) {
  case GDK_BUTTON_PRESS:
  case GDK_BUTTON_RELEASE:
    event->button.window = g_object_ref (touched);
    event->button.time = time;
    event->button.x = x;
    event->button.y = y;
    event->button.x_root = at_x;
    event->button.y_root = at_y;
    event->button.button = button;
    event->button.state = type == GDK_BUTTON_RELEASE ? GDK_BUTTON1_MASK : 0;
    break;
  case GDK_MOTION_NOTIFY:
    event->motion.window = g_object_ref (touched);
    event->motion.time = time;
    event->motion.x = x;
    event->motion.y = y;
    event->motion.x_root = at_x;
    event->motion.y_root = at_y;
    event->motion.state = GDK_BUTTON1_MASK;
    break;
  default:
    event->touch.window = g_object_ref (touched);
    event->touch.time = time;
    event->touch.x = x;
    event->touch.y = y;
    event->touch.x_root = at_x;
    event->touch.y_root = at_y;
    event->touch.sequence = GINT_TO_POINTER (1);
    event->touch.emulating_pointer = TRUE;
    break;
  }
  gdk_event_set_device (event, use_mouse ? mouse : gdk_device_get_associated_device (touchscreen));
  gdk_event_set_source_device (event, use_mouse ? mouse : touchscreen);
  gtk_main_do_event (event);
  gdk_event_free (event);
}

/* A finger (or the mouse) down in the middle of a widget */
static void
press (GtkWidget *widget, guint button)
{
  GtkAllocation alloc;
  int origin_x, origin_y;

  gtk_widget_get_allocation (widget, &alloc);
  /* A button's input window lies on its allocation; other widgets draw in their parent's window,
   * in whose coordinates their allocation is: the window GDK would hand the event to */
  if (GTK_IS_BUTTON (widget)) {
    touched = gtk_button_get_event_window (GTK_BUTTON (widget));
    alloc.x = alloc.y = 0;
  } else {
    touched = gtk_widget_get_window (widget);
  }
  gdk_window_get_origin (touched, &origin_x, &origin_y);
  at_x = origin_x + alloc.x + alloc.width / 2;
  at_y = origin_y + alloc.y + alloc.height / 2;
  send (use_mouse || button != GDK_BUTTON_PRIMARY ? GDK_BUTTON_PRESS : GDK_TOUCH_BEGIN, button);
}

static void
print_interactive (void)
{
  g_print ("interactive %d\n", hdy_carousel_get_interactive (HDY_CAROUSEL (the_priv.carousel)));
}

int
main (int argc, char **argv)
{
  GtkWidget *window, *carousel, *info, *unlock, *grid;
  gboolean plain = FALSE, horizontal = FALSE, rtl = FALSE, on_info = FALSE;
  g_autoptr (GList) slaves = NULL;
  int i, first;

  if (!gtk_init_check (&argc, &argv))
    return 77;
  hdy_init ();

  slaves = gdk_seat_get_slaves (gdk_display_get_default_seat (gdk_display_get_default ()),
                                GDK_SEAT_CAPABILITY_ALL);
  for (GList *l = slaves; l; l = l->next)
    if (gdk_device_get_source (l->data) == GDK_SOURCE_TOUCHSCREEN)
      touchscreen = l->data;
  /* broadway has no mouse of its own: the seat's pointer */
  mouse = gdk_seat_get_pointer (gdk_display_get_default_seat (gdk_display_get_default ()));
  g_assert_nonnull (touchscreen);

  for (i = 1; i < argc; i++) {
    if (g_str_equal (argv[i], "plain"))
      plain = TRUE;
    else if (g_str_equal (argv[i], "horizontal"))
      horizontal = TRUE;
    else if (g_str_equal (argv[i], "rtl"))
      rtl = TRUE;
    else if (g_str_equal (argv[i], "mouse"))
      use_mouse = TRUE;
    else if (g_str_equal (argv[i], "drawing"))
      drawing = TRUE;
    else if (g_str_equal (argv[i], "info"))
      on_info = TRUE;
    else
      break;
  }
  first = i;

  window = gtk_window_new (GTK_WINDOW_TOPLEVEL);
  gtk_window_set_default_size (GTK_WINDOW (window), 360, 720);
  carousel = hdy_carousel_new ();
  if (rtl)
    gtk_widget_set_direction (carousel, GTK_TEXT_DIR_RTL);
  gtk_orientable_set_orientation (GTK_ORIENTABLE (carousel),
                                  horizontal ? GTK_ORIENTATION_HORIZONTAL : GTK_ORIENTATION_VERTICAL);
  hdy_carousel_set_animation_duration (HDY_CAROUSEL (carousel), 200);
  info = gtk_label_new ("12:00");
  gtk_widget_set_hexpand (info, TRUE);
  gtk_widget_set_vexpand (info, TRUE);
  unlock = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  room = gtk_label_new ("Enter Passcode");
  gtk_widget_set_size_request (room, -1, 300);
  grid = gtk_grid_new ();
  gtk_widget_set_halign (grid, GTK_ALIGN_CENTER);
  gtk_grid_set_row_spacing (GTK_GRID (grid), 6);
  gtk_grid_set_column_spacing (GTK_GRID (grid), 6);
  for (i = 0; i < 10; i++) {
    char label[2] = { '0' + i, 0 };

    keys[i] = gtk_button_new_with_label (label);
    gtk_widget_set_size_request (keys[i], 100, 80);
    g_signal_connect (keys[i], "clicked", G_CALLBACK (on_clicked), NULL);
    gtk_grid_attach (GTK_GRID (grid), keys[i], i ? (i - 1) % 3 : 1, i ? (i - 1) / 3 : 3, 1, 1);
  }
  gtk_container_add (GTK_CONTAINER (unlock), room);
  gtk_container_add (GTK_CONTAINER (unlock), grid);
  gtk_container_add (GTK_CONTAINER (carousel), info);
  gtk_container_add (GTK_CONTAINER (carousel), unlock);
  gtk_container_add (GTK_CONTAINER (window), carousel);

  the_priv.carousel = carousel;
  the_priv.keypad = grid;
  the_priv.pattern_pad = (GtkWidget *) &pattern_pad;
  /* As in phosh_lockscreen_constructed () */
  if (!plain)
    g_object_set_data (G_OBJECT (window), "captured-event-handler", on_keypad_touch);

  gtk_widget_show_all (window);
  run (200);
  hdy_carousel_scroll_to_full (HDY_CAROUSEL (carousel), on_info ? info : unlock, 0);
  run (100);

  for (i = first; i < argc; i++) {
    int value = 0, dx = 0, dy = 0;

    if (sscanf (argv[i], "key %d", &value) == 1) {
      press (keys[value], GDK_BUTTON_PRIMARY);
    } else if (g_str_equal (argv[i], "room")) {
      press (room, GDK_BUTTON_PRIMARY);
    } else if (g_str_equal (argv[i], "right")) {
      press (keys[5], GDK_BUTTON_SECONDARY);
      send (GDK_BUTTON_RELEASE, GDK_BUTTON_SECONDARY);
      run (20);
    } else if (sscanf (argv[i], "move %d %d", &dx, &dy) == 2) {
      int steps = MAX (1, (MAX (abs (dx), abs (dy)) + 3) / 4);

      for (int s = 1; s <= steps; s++) {
        int to_x = dx * s / steps, to_y = dy * s / steps;
        int from_x = dx * (s - 1) / steps, from_y = dy * (s - 1) / steps;

        at_x += to_x - from_x;
        at_y += to_y - from_y;
        send (use_mouse ? GDK_MOTION_NOTIFY : GDK_TOUCH_UPDATE, 0);
        run (5);
      }
    } else if (sscanf (argv[i], "hold %d", &value) == 1) {
      run (value);
    } else if (g_str_equal (argv[i], "probe")) {
      print_interactive ();
    } else if (g_str_equal (argv[i], "cancel")) {
      send (GDK_TOUCH_CANCEL, 0);
      run (20);
      print_interactive ();
    } else {
      g_assert_cmpstr (argv[i], ==, "up");
      send (use_mouse ? GDK_BUTTON_RELEASE : GDK_TOUCH_END, GDK_BUTTON_PRIMARY);
      run (20);
      print_interactive ();
    }
  }
  run (500);
  print_interactive ();
  g_print ("page %d\n", (int) round (hdy_carousel_get_position (HDY_CAROUSEL (carousel))));
  gtk_widget_destroy (window);
  return 0;
}
