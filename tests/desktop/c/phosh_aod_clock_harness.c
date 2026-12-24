/*
 * Harness for pocketarch-phosh 0177: the always-on display's clock and date stand where the lock
 * screen has them. Taken from the prepared tree as it is built:
 *   - the lock screen's info page, box_info of src/ui/lockscreen.ui (LOCK_UI): the media player
 *     as a plain box, without signals and bindings; its revealers stay closed as without
 *     notifications,
 *   - Phosh's dark style sheet with common.css (LOCK_CSS), as the style manager loads it,
 *   - aod_css and the block "Plinius AoD place" of src/aod.c (AOD_CSS_SOURCE, AOD_PLACE_SOURCE),
 *   - move_content () of src/aod.c with AOD_SHIFT_X and AOD_SHIFT_Y (AOD_MOVE_SOURCE), the time
 *     it reads set by the harness,
 * on real GTK widgets in offscreen windows (GDK_BACKEND=broadway; exit 77 without a display), in
 * the phone's font (PHONE_FONT).
 *
 *   stdin "lock W H"             the info page on a screen W×H: "screen X Y W H" (the page),
 *                                "clock X Y W H", "date X Y W H", and where their glyphs are
 *                                drawn: "ink clock X Y W H", "ink date X Y W H"
 *   stdin "aod W H DX DY ROWS"   aod_column_new () on a screen W×H, aod_place_column (DX, DY),
 *                                the always-on display's own rows below the date as a stand-in
 *                                ROWS high (0: none): "screen ...", "clock ...", "date ...",
 *                                "rows X Y W H",
 *                                "color CLOCK DATE" (rrggbb)
 *   stdin "move MINUTE SECOND"   move_content () at that time: "move DX DY"
 *   stdin "quit"                 ends it
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include <gtk/gtk.h>
#include <handy.h>
#include <stdio.h>
#include <string.h>

#include AOD_CSS_SOURCE
#include AOD_PLACE_SOURCE

/* move_content () as built, on a stand-in with the one field it uses */
typedef struct {
  GtkWidget *box;
} PhoshAod;

static gint64 harness_now;
#define g_get_real_time() harness_now
#include AOD_MOVE_SOURCE
#undef g_get_real_time

static void
say (const char *format, ...)
{
  va_list args;

  va_start (args, format);
  vprintf (format, args);
  va_end (args);
  printf ("\n");
  fflush (stdout);
}

static gboolean
on_settled (gpointer data)
{
  *(gboolean *) data = TRUE;
  return G_SOURCE_REMOVE;
}

static void
settle (void)
{
  gboolean settled = FALSE;

  g_timeout_add (100, on_settled, &settled);
  while (!settled)
    g_main_context_iteration (NULL, TRUE);
}

static void
geometry (const char *what, GtkWidget *widget, GtkWidget *window)
{
  int x = 0, y = 0;

  gtk_widget_translate_coordinates (widget, window, 0, 0, &x, &y);
  say ("%s %d %d %d %d", what, x, y, gtk_widget_get_allocated_width (widget),
       gtk_widget_get_allocated_height (widget));
}

/* Where a label's text is drawn: the ink of its glyphs, in the window's coordinates */
static void
ink (const char *what, GtkWidget *label, GtkWidget *window)
{
  GtkAllocation alloc;
  PangoRectangle glyphs;
  int lx, ly, x = 0, y = 0;

  gtk_widget_get_allocation (label, &alloc);
  /* The layout's place in the coordinates the allocation has, so relative to the label first */
  gtk_label_get_layout_offsets (GTK_LABEL (label), &lx, &ly);
  pango_layout_get_pixel_extents (gtk_label_get_layout (GTK_LABEL (label)), &glyphs, NULL);
  gtk_widget_translate_coordinates (label, window, lx - alloc.x + glyphs.x,
                                    ly - alloc.y + glyphs.y, &x, &y);
  say ("ink %s %d %d %d %d", what, x, y, glyphs.width, glyphs.height);
}

/*
 * An offscreen window with a screen W×H in it that gives its child all of its room, undecorated
 * as a layer surface (decorated, broadway would add a title bar's height)
 */
static GtkWidget *
window_new (int width, int height, GtkWidget **screen)
{
  GtkWidget *window = gtk_offscreen_window_new ();

  gtk_window_set_decorated (GTK_WINDOW (window), FALSE);
  *screen = gtk_event_box_new ();
  gtk_widget_set_size_request (*screen, width, height);
  gtk_container_add (GTK_CONTAINER (window), *screen);
  return window;
}

/* The same texts on both, as the wall clock gives them */
#define CLOCK_TEXT "12:34"
#define DATE_TEXT  "Wednesday, December 23"

static void
lock (int width, int height)
{
  g_autoptr (GtkBuilder) builder = gtk_builder_new ();
  g_autoptr (GError) err = NULL;
  GtkWidget *screen, *window = window_new (width, height, &screen);
  GtkWidget *page, *clock, *date;

  if (!gtk_builder_add_from_file (builder, LOCK_UI, &err))
    g_error ("%s: %s", LOCK_UI, err->message);
  page = GTK_WIDGET (gtk_builder_get_object (builder, "box_info"));
  clock = GTK_WIDGET (gtk_builder_get_object (builder, "lbl_clock"));
  date = GTK_WIDGET (gtk_builder_get_object (builder, "lbl_date"));
  gtk_label_set_text (GTK_LABEL (clock), CLOCK_TEXT);
  gtk_label_set_text (GTK_LABEL (date), DATE_TEXT);

  gtk_container_add (GTK_CONTAINER (screen), page);
  gtk_widget_show_all (window);
  settle ();
  geometry ("screen", page, window);
  geometry ("clock", clock, window);
  geometry ("date", date, window);
  ink ("clock", clock, window);
  ink ("date", date, window);
  gtk_widget_destroy (window);
}

static char *
color_of (GtkWidget *widget)
{
  GtkStyleContext *context = gtk_widget_get_style_context (widget);
  GdkRGBA rgba;

  gtk_style_context_get_color (context, gtk_style_context_get_state (context), &rgba);
  return g_strdup_printf ("%02x%02x%02x", (int) (rgba.red * 255 + 0.5),
                          (int) (rgba.green * 255 + 0.5), (int) (rgba.blue * 255 + 0.5));
}

static void
aod (int width, int height, int dx, int dy, int rows)
{
  GtkWidget *screen, *window = window_new (width, height, &screen);
  GtkWidget *column, *clock, *date, *below, *stand_in;
  g_autofree char *clock_color = NULL;
  g_autofree char *date_color = NULL;

  gtk_style_context_add_class (gtk_widget_get_style_context (window), "phosh-aod");
  column = aod_column_new (&clock, &date, &below);
  gtk_label_set_text (GTK_LABEL (clock), CLOCK_TEXT);
  gtk_label_set_text (GTK_LABEL (date), DATE_TEXT);

  stand_in = gtk_drawing_area_new ();
  gtk_widget_set_size_request (stand_in, 200, rows);
  gtk_widget_set_no_show_all (stand_in, rows == 0);
  gtk_container_add (GTK_CONTAINER (below), stand_in);

  aod_place_column (column, dx, dy);
  gtk_widget_show_all (column);
  gtk_container_add (GTK_CONTAINER (screen), column);
  gtk_widget_show_all (window);
  settle ();

  geometry ("screen", screen, window);
  geometry ("clock", clock, window);
  geometry ("date", date, window);
  if (rows)
    geometry ("rows", stand_in, window);
  else
    say ("rows 0 0 0 0");
  clock_color = color_of (clock);
  date_color = color_of (date);
  say ("color %s %s", clock_color, date_color);
  gtk_widget_destroy (window);
}

static void
move (int minute, int second)
{
  PhoshAod self = { .box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0) };

  g_object_ref_sink (self.box);
  harness_now = ((gint64) minute * 60 + second) * G_USEC_PER_SEC;
  move_content (&self);
  /* Back from the margins aod_place_column () set */
  say ("move %d %d",
       (gtk_widget_get_margin_start (self.box) - gtk_widget_get_margin_end (self.box)) / 2,
       (gtk_widget_get_margin_top (self.box) -
        (gtk_widget_get_margin_bottom (self.box) - AOD_LOCKSCREEN_BOTTOM)) / 2);
  g_object_unref (self.box);
}

static void
load_styles (void)
{
  g_autoptr (GtkCssProvider) lock_css = gtk_css_provider_new ();
  g_autoptr (GtkCssProvider) aod_provider = gtk_css_provider_new ();
  g_autoptr (GError) err = NULL;

  /* As the style manager and phosh_aod_class_init () load them */
  if (!gtk_css_provider_load_from_path (lock_css, LOCK_CSS, &err))
    g_error ("%s: %s", LOCK_CSS, err->message);
  gtk_style_context_add_provider_for_screen (gdk_screen_get_default (),
                                             GTK_STYLE_PROVIDER (lock_css),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
  gtk_css_provider_load_from_data (aod_provider, aod_css, -1, NULL);
  gtk_style_context_add_provider_for_screen (gdk_screen_get_default (),
                                             GTK_STYLE_PROVIDER (aod_provider),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION + 1);
}

int
main (int argc, char **argv)
{
  char buf[256];

  if (!gtk_init_check (&argc, &argv))
    return 77;
  /* The phone's font (PHONE_FONT, pocketarch-gtk3's settings.ini), not this machine's */
  g_object_set (gtk_settings_get_default (), "gtk-font-name", PHONE_FONT, NULL);
  hdy_init ();
  load_styles ();
  say ("ready");

  while (fgets (buf, sizeof buf, stdin)) {
    int a, b, c, d, e;

    buf[strcspn (buf, "\n")] = 0;
    if (strcmp (buf, "quit") == 0)
      break;
    if (sscanf (buf, "lock %d %d", &a, &b) == 2) {
      lock (a, b);
    } else if (sscanf (buf, "aod %d %d %d %d %d", &a, &b, &c, &d, &e) == 5) {
      aod (a, b, c, d, e);
    } else if (sscanf (buf, "move %d %d", &a, &b) == 2) {
      move (a, b);
    } else {
      say ("unknown %s", buf);
      return 1;
    }
    say ("done");
  }

  say ("exit");
  return 0;
}
