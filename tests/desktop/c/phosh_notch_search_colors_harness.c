/*
 * Harness for pocketarch-phosh 0153 and 0156: the notch search in the colors of GNOME Settings, light or
 * dark as org.gnome.desktop.interface color-scheme says. Taken as they are built, from the
 * prepared tree:
 *   - create_row (), on_stem_draw () and on_color_scheme_changed () of notch-search.c with its
 *     constants (NOTCH_SEARCH_SOURCE),
 *   - the stylesheet common.css (NOTCH_SEARCH_CSS), loaded as Phosh loads its own,
 * on real GTK widgets in an offscreen window (GDK_BACKEND=broadway; exit 77 without a display).
 * The widget tree is the one phosh_notch_search_constructed () builds, without the layer
 * surface: stem, card, entry, the apps' list and one provider's section (a header row, then the
 * results).
 *
 *   stdin "rows APPS RESULTS"   the apps' list gets APPS rows, the provider's section RESULTS
 *   stdin "scheme default|prefer-dark|prefer-light"  sets color-scheme (memory backend)
 *   stdin "probe"               "light 0|1", then "NAME bg R,G,B,A fg R,G,B,A" for card, stem
 *                               (its color), entry, and "row LIST INDEX bg … fg … round TOP BOTTOM
 *                               border TOP-WIDTH R,G,B,A BOTTOM-WIDTH" for each row (round: the
 *                               top left, the bottom right corner drawn round), and
 *                               "description fg …" for the first description
 *   stdin "png FILE"            draws the search into FILE
 *   stdin "stem FILE"           draws the stem alone, transparent around it, into FILE:
 *                               "stem WIDTH HEIGHT NOTCH-X NOTCH-WIDTH 0"
 *   stdin "quit"                ends it
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include <gdesktop-enums.h>
#include <gio/gio.h>
#include <gtk/gtk.h>
#include <stdio.h>
#include <string.h>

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

/* The parts of PhoshNotchSearch the functions use */
typedef struct {
  GtkBox     parent;
  GSettings *interface_settings;
  int        stem_notch_x;
  int        stem_notch_width;
  int        stem_notch_height;
} PhoshNotchSearch;

typedef struct {
  GtkBoxClass parent_class;
} PhoshNotchSearchClass;

G_DEFINE_TYPE (PhoshNotchSearch, phosh_notch_search, GTK_TYPE_BOX)

static gboolean
phosh_notch_search_draw (GtkWidget *widget, cairo_t *cr)
{
  gtk_render_background (gtk_widget_get_style_context (widget), cr, 0, 0,
                         gtk_widget_get_allocated_width (widget),
                         gtk_widget_get_allocated_height (widget));
  return GTK_WIDGET_CLASS (phosh_notch_search_parent_class)->draw (widget, cr);
}

static void
phosh_notch_search_class_init (PhoshNotchSearchClass *klass)
{
  GTK_WIDGET_CLASS (klass)->draw = phosh_notch_search_draw;
  gtk_widget_class_set_css_name (GTK_WIDGET_CLASS (klass), "phosh-notch-search");
}

static void
phosh_notch_search_init (PhoshNotchSearch *self)
{
  gtk_orientable_set_orientation (GTK_ORIENTABLE (self), GTK_ORIENTATION_VERTICAL);
}

#include NOTCH_SEARCH_SOURCE

/* The phone's notch in logical px: 90 x 108 px at scale 2.265625, the camera hole in it */
#define NOTCH_WIDTH  40
#define NOTCH_HEIGHT 48

static PhoshNotchSearch *search;
static GtkWidget *window, *stem, *card, *entry, *apps, *provider;

static gboolean
on_settled (gpointer data)
{
  *(gboolean *) data = TRUE;
  return G_SOURCE_REMOVE;
}

/* GTK computes the styles of the children on the frame clock's ticks: a few frames' time */
static void
settle (void)
{
  gboolean settled = FALSE;

  g_timeout_add (100, on_settled, &settled);
  while (!settled)
    g_main_context_iteration (NULL, TRUE);
}

static void
fill (GtkWidget *list, int n, gboolean header, gboolean descriptions)
{
  g_autoptr (GList) rows = gtk_container_get_children (GTK_CONTAINER (list));

  for (GList *l = rows; l; l = l->next)
    gtk_widget_destroy (l->data);

  if (header) {
    g_autoptr (GIcon) icon = g_themed_icon_new ("x-office-calendar");
    GtkWidget *row = create_row (icon, HEADER_ICON_SIZE, "Calendar", NULL);

    gtk_style_context_add_class (gtk_widget_get_style_context (row), "provider-header");
    gtk_container_add (GTK_CONTAINER (list), row);
  }
  for (int i = 0; i < n; i++) {
    g_autoptr (GIcon) icon = g_themed_icon_new (header ? "x-office-calendar" : "utilities-terminal");
    g_autofree char *title = g_strdup_printf (header ? "Meeting %d" : "App %d", i + 1);

    gtk_container_add (GTK_CONTAINER (list),
                       create_row (icon, ICON_SIZE, title,
                                   descriptions ? "Friday 10:00\nRoom 2" : NULL));
  }
  gtk_widget_set_visible (list, n > 0);
}

static void
build (void)
{
  GtkWidget *results;

  window = gtk_offscreen_window_new ();
  gtk_window_set_default_size (GTK_WINDOW (window), 400, 560);
  search = g_object_new (phosh_notch_search_get_type (), NULL);

  /* As phosh_notch_search_constructed () */
  search->interface_settings = g_settings_new (INTERFACE_SCHEMA);
  g_signal_connect_object (search->interface_settings, "changed::color-scheme",
                           G_CALLBACK (on_color_scheme_changed), search, G_CONNECT_SWAPPED);
  on_color_scheme_changed (search);

  stem = gtk_drawing_area_new ();
  search->stem_notch_x = 150 + STEM_RING + STEM_CARD_RADIUS;
  search->stem_notch_width = NOTCH_WIDTH;
  search->stem_notch_height = NOTCH_HEIGHT;
  gtk_style_context_add_class (gtk_widget_get_style_context (stem), "notch-stem");
  gtk_widget_set_halign (stem, GTK_ALIGN_START);
  gtk_widget_set_size_request (stem, search->stem_notch_x + NOTCH_WIDTH + STEM_RING + STEM_CARD_RADIUS,
                               NOTCH_HEIGHT);
  g_signal_connect_swapped (stem, "draw", G_CALLBACK (on_stem_draw), search);
  gtk_container_add (GTK_CONTAINER (search), stem);

  card = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_style_context_add_class (gtk_widget_get_style_context (card), "card");
  entry = gtk_search_entry_new ();
  gtk_entry_set_text (GTK_ENTRY (entry), "me");
  gtk_container_add (GTK_CONTAINER (card), entry);

  results = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  apps = gtk_list_box_new ();
  gtk_list_box_set_selection_mode (GTK_LIST_BOX (apps), GTK_SELECTION_NONE);
  gtk_container_add (GTK_CONTAINER (results), apps);
  provider = gtk_list_box_new ();
  gtk_list_box_set_selection_mode (GTK_LIST_BOX (provider), GTK_SELECTION_NONE);
  gtk_style_context_add_class (gtk_widget_get_style_context (provider), "provider");
  gtk_container_add (GTK_CONTAINER (results), provider);
  gtk_container_add (GTK_CONTAINER (card), results);
  gtk_container_add (GTK_CONTAINER (search), card);

  gtk_container_add (GTK_CONTAINER (window), GTK_WIDGET (search));
  gtk_widget_show_all (window);
  fill (apps, 2, FALSE, FALSE);
  fill (provider, 2, TRUE, TRUE);
  settle ();
}

static char *
rgba (const GdkRGBA *c)
{
  char alpha[G_ASCII_DTOSTR_BUF_SIZE];

  g_ascii_formatd (alpha, sizeof alpha, "%.2f", c->alpha);
  return g_strdup_printf ("%d,%d,%d,%s", (int) (c->red * 255 + 0.5), (int) (c->green * 255 + 0.5),
                          (int) (c->blue * 255 + 0.5), alpha);
}

/* Whether GTK draws the row's background round at the top left and the bottom right corner:
 * GTK 3 tells the radius of the first corner only, so the background is drawn and the corner
 * pixels looked at (transparent where the curve cuts them off) */
static void
corners (GtkStyleContext *context, int width, int height, gboolean *top, gboolean *bottom)
{
  cairo_surface_t *surface = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, width, height);
  cairo_t *cr = cairo_create (surface);
  unsigned char *data;
  int stride;

  gtk_render_background (context, cr, 0, 0, width, height);
  cairo_destroy (cr);
  cairo_surface_flush (surface);
  data = cairo_image_surface_get_data (surface);
  stride = cairo_image_surface_get_stride (surface);
  /* ARGB32, native endian: alpha is the high byte of each pixel */
  *top = (((guint32 *) (data + stride))[1] >> 24) == 0;
  *bottom = (((guint32 *) (data + (height - 2) * stride))[width - 2] >> 24) == 0;
  cairo_surface_destroy (surface);
}

static void
colors (const char *name, GtkWidget *widget)
{
  GtkStyleContext *context = gtk_widget_get_style_context (widget);
  GtkStateFlags state = gtk_style_context_get_state (context);
  GdkRGBA *bg = NULL, fg;
  g_autofree char *b = NULL, *f = NULL;

  gtk_style_context_get (context, state, "background-color", &bg, NULL);
  gtk_style_context_get_color (context, state, &fg);
  b = rgba (bg);
  f = rgba (&fg);
  say ("%s bg %s fg %s", name, b, f);
  gdk_rgba_free (bg);
}

static void
probe_rows (const char *name, GtkWidget *list)
{
  g_autoptr (GList) rows = gtk_container_get_children (GTK_CONTAINER (list));
  int i = 0;

  for (GList *l = rows; l; l = l->next, i++) {
    GtkStyleContext *context = gtk_widget_get_style_context (l->data);
    GtkStateFlags state = gtk_style_context_get_state (context);
    GdkRGBA *bg = NULL, *top_color = NULL, fg;
    GtkBorder border;
    gboolean top_round, bottom_round;
    g_autofree char *b = NULL, *f = NULL, *t = NULL;

    gtk_style_context_get (context, state, "background-color", &bg,
                           "border-top-color", &top_color, NULL);
    gtk_style_context_get_border (context, state, &border);
    gtk_style_context_get_color (context, state, &fg);
    corners (context, 200, 50, &top_round, &bottom_round);
    b = rgba (bg);
    f = rgba (&fg);
    t = rgba (top_color);
    say ("row %s %d bg %s fg %s round %d %d border %d %s %d", name, i, b, f, top_round,
         bottom_round, border.top, t, border.bottom);
    gdk_rgba_free (bg);
    gdk_rgba_free (top_color);
  }
}

static GtkWidget *
find_description (GtkWidget *widget)
{
  if (gtk_style_context_has_class (gtk_widget_get_style_context (widget), "description"))
    return widget;
  if (GTK_IS_CONTAINER (widget)) {
    g_autoptr (GList) children = gtk_container_get_children (GTK_CONTAINER (widget));

    for (GList *l = children; l; l = l->next) {
      GtkWidget *found = find_description (l->data);

      if (found)
        return found;
    }
  }
  return NULL;
}

static void
probe (void)
{
  GtkStyleContext *context = gtk_widget_get_style_context (stem);
  GdkRGBA color;
  g_autofree char *s = NULL;
  GtkWidget *description = find_description (provider);

  say ("light %d", gtk_style_context_has_class (gtk_widget_get_style_context (GTK_WIDGET (search)),
                                                "light"));
  colors ("card", card);
  gtk_style_context_get_color (context, gtk_style_context_get_state (context), &color);
  s = rgba (&color);
  say ("stem fg %s", s);
  colors ("entry", entry);
  probe_rows ("apps", apps);
  probe_rows ("provider", provider);
  if (description) {
    GtkStyleContext *dc = gtk_widget_get_style_context (description);
    g_autofree char *d = NULL;

    gtk_style_context_get_color (dc, gtk_style_context_get_state (dc), &color);
    d = rgba (&color);
    say ("description fg %s", d);
  }
}

/* The stem alone, on a transparent surface as large as its drawing area */
static void
stem_png (const char *file)
{
  int w = gtk_widget_get_allocated_width (stem), h = gtk_widget_get_allocated_height (stem);
  cairo_surface_t *surface;
  cairo_t *cr;

  settle ();
  surface = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, w, h);
  cr = cairo_create (surface);
  on_stem_draw (search, cr, stem);
  cairo_destroy (cr);
  say ("stem %d %d %d %d %d", w, h, search->stem_notch_x, NOTCH_WIDTH,
       cairo_surface_write_to_png (surface, file));
  cairo_surface_destroy (surface);
}

static void
png (const char *file)
{
  cairo_surface_t *surface;

  settle ();
  gtk_widget_queue_draw (window);
  settle ();
  surface = gtk_offscreen_window_get_surface (GTK_OFFSCREEN_WINDOW (window));
  say ("png %d", surface ? cairo_surface_write_to_png (surface, file) : -1);
}

int
main (int argc, char **argv)
{
  g_autoptr (GtkCssProvider) css = NULL;
  g_autoptr (GError) err = NULL;
  char buf[512];

  if (!gtk_init_check (&argc, &argv))
    return 77;
  /* No transitions: the probes see the colors a change ends with */
  g_object_set (gtk_settings_get_default (), "gtk-application-prefer-dark-theme", TRUE,
                "gtk-enable-animations", FALSE, NULL);
  css = gtk_css_provider_new ();
  if (!gtk_css_provider_load_from_path (css, NOTCH_SEARCH_CSS, &err)) {
    say ("css %s", err->message);
    return 1;
  }
  gtk_style_context_add_provider_for_screen (gdk_screen_get_default (), GTK_STYLE_PROVIDER (css),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
  build ();
  say ("ready");

  while (fgets (buf, sizeof buf, stdin)) {
    int a, b;
    char word[256];

    buf[strcspn (buf, "\n")] = 0;
    if (strcmp (buf, "quit") == 0)
      break;
    if (sscanf (buf, "rows %d %d", &a, &b) == 2) {
      fill (apps, a, FALSE, FALSE);
      fill (provider, b, TRUE, TRUE);
      settle ();
    } else if (sscanf (buf, "scheme %255s", word) == 1) {
      const char *names[] = { "default", "prefer-dark", "prefer-light" };

      for (int i = 0; i < 3; i++) {
        if (strcmp (word, names[i]) == 0)
          g_settings_set_enum (search->interface_settings, "color-scheme", i);
      }
      settle ();
    } else if (strcmp (buf, "probe") == 0) {
      probe ();
    } else if (sscanf (buf, "png %255s", word) == 1) {
      png (word);
    } else if (sscanf (buf, "stem %255s", word) == 1) {
      stem_png (word);
    } else {
      say ("unknown %s", buf);
    }
    say ("done");
  }

  gtk_widget_destroy (window);
  say ("exit");
  return 0;
}
