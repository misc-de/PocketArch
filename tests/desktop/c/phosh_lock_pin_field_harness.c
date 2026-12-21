/*
 * Harness for pocketarch-phosh 0174: the lock screen's PIN and password field as the greeter's
 * fields. Taken as they are built, from the prepared tree:
 *   - the GtkEntry entry_pin of lockscreen.ui, as a builder fragment (argv[1]; the test leaves out
 *     its signal and its buffer, which name the rest of the template),
 *   - a stylesheet (argv[2]), loaded as Phosh loads its own (GTK_STYLE_PROVIDER_PRIORITY_APPLICATION),
 * on a real GtkEntry in an offscreen window (GDK_BACKEND=broadway; exit 77 without a display). The
 * field sits in a vertical box KEYPAD_WIDTH wide, as above the keypad, drawn on a backdrop of grey
 * 128, so that what the field draws over it can be read from the pixels.
 *
 *   stdin "text TEXT"        puts TEXT into the field ("text" alone empties it)
 *   stdin "sensitive 0|1"    as the lock screen while it checks a PIN
 *   stdin "probe"            "field X Y W H" (its allocation in the window) and
 *                            "pixel NAME R G B" for: corner (its top left pixel), edge (the middle
 *                            of its top row), inside (a quarter across, half down)
 *   stdin "png FILE"         draws the box with the field over the backdrop into FILE
 *   stdin "quit"             ends it
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include <gtk/gtk.h>
#include <stdio.h>
#include <string.h>

#define KEYPAD_WIDTH 300
#define BACKDROP 128

static GtkWidget *window;
static GtkWidget *entry;

static void
say (const char *format, ...)
{
  va_list args;

  va_start (args, format);
  vprintf (format, args);
  va_end (args);
  putchar ('\n');
  fflush (stdout);
}

static void
settle (void)
{
  for (int i = 0; i < 20; i++) {
    while (gtk_events_pending ())
      gtk_main_iteration ();
    g_usleep (5000);
  }
}

/* The box with the field drawn over a backdrop of grey 128, as Phosh draws it over the lock
   screen's background: the offscreen window itself keeps its pixels outside the field transparent */
static cairo_surface_t *
draw (void)
{
  GtkWidget *box = gtk_bin_get_child (GTK_BIN (window));
  cairo_surface_t *surface;
  cairo_t *cr;

  gtk_widget_queue_draw (window);
  settle ();
  surface = cairo_image_surface_create (CAIRO_FORMAT_RGB24, gtk_widget_get_allocated_width (box),
                                        gtk_widget_get_allocated_height (box));
  cr = cairo_create (surface);
  cairo_set_source_rgb (cr, BACKDROP / 255.0, BACKDROP / 255.0, BACKDROP / 255.0);
  cairo_paint (cr);
  gtk_widget_draw (box, cr);
  cairo_destroy (cr);
  return surface;
}

static void
pixel (cairo_surface_t *surface, const char *name, int x, int y)
{
  unsigned char *data;
  guint32 p;

  cairo_surface_flush (surface);
  data = cairo_image_surface_get_data (surface);
  p = *(guint32 *) (data + y * cairo_image_surface_get_stride (surface) + x * 4);
  say ("pixel %s %u %u %u", name, (p >> 16) & 0xff, (p >> 8) & 0xff, p & 0xff);
}

static void
probe (void)
{
  GtkAllocation a;
  cairo_surface_t *surface = draw ();

  gtk_widget_get_allocation (entry, &a);
  say ("field %d %d %d %d", a.x, a.y, a.width, a.height);
  pixel (surface, "corner", a.x, a.y);
  pixel (surface, "edge", a.x + a.width / 2, a.y);
  pixel (surface, "inside", a.x + a.width / 4, a.y + a.height / 2);
  cairo_surface_destroy (surface);
}

int
main (int argc, char **argv)
{
  g_autoptr (GtkCssProvider) css = NULL;
  g_autoptr (GtkBuilder) builder = NULL;
  g_autoptr (GError) err = NULL;
  GtkWidget *box;
  char buf[512];

  if (argc != 3)
    return 2;
  if (!gtk_init_check (&argc, &argv))
    return 77;
  g_object_set (gtk_settings_get_default (), "gtk-application-prefer-dark-theme", TRUE,
                "gtk-enable-animations", FALSE, "gtk-cursor-blink", FALSE, NULL);
  css = gtk_css_provider_new ();
  if (!gtk_css_provider_load_from_path (css, argv[2], &err)) {
    say ("css %s", err->message);
    return 1;
  }
  gtk_style_context_add_provider_for_screen (gdk_screen_get_default (), GTK_STYLE_PROVIDER (css),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
  builder = gtk_builder_new ();
  if (!gtk_builder_add_from_file (builder, argv[1], &err)) {
    say ("ui %s", err->message);
    return 1;
  }
  entry = GTK_WIDGET (gtk_builder_get_object (builder, "entry_pin"));
  if (!entry) {
    say ("ui no entry_pin");
    return 1;
  }

  window = gtk_offscreen_window_new ();
  box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 12);
  gtk_widget_set_size_request (box, KEYPAD_WIDTH, -1);
  gtk_container_add (GTK_CONTAINER (box), entry);
  gtk_container_add (GTK_CONTAINER (window), box);
  gtk_widget_show_all (window);
  settle ();
  say ("ready");

  while (fgets (buf, sizeof buf, stdin)) {
    int n;
    char word[256];

    buf[strcspn (buf, "\n")] = 0;
    if (strcmp (buf, "quit") == 0)
      break;
    if (strncmp (buf, "text", 4) == 0) {
      gtk_entry_set_text (GTK_ENTRY (entry), buf[4] == ' ' ? buf + 5 : "");
      settle ();
    } else if (sscanf (buf, "sensitive %d", &n) == 1) {
      gtk_widget_set_sensitive (entry, n);
      settle ();
    } else if (strcmp (buf, "probe") == 0) {
      probe ();
    } else if (sscanf (buf, "png %255s", word) == 1) {
      cairo_surface_t *surface = draw ();

      say ("png %d", cairo_surface_write_to_png (surface, word));
      cairo_surface_destroy (surface);
    } else {
      say ("unknown %s", buf);
    }
    say ("done");
  }

  gtk_widget_destroy (window);
  say ("exit");
  return 0;
}
