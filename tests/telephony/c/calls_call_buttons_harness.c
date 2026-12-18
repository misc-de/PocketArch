/*
 * Harness for the colors of a call's buttons in GNOME Calls (pocketarch-gnome-calls 0007, see
 * test_calls_call_buttons.py): the answer and hang-up buttons as libcall-ui's .ui file builds them
 * (the action box, CALL_BUTTONS_UI), inside a stand-in named cui-call-display, with libadwaita
 * and Calls' style.css (CALL_BUTTONS_CSS) at the priority AdwApplication loads it with. Next to
 * them a suggested-action button outside the call display.
 *
 *   argv: light|dark
 *
 * Each state has buttons of its own, in that state before the window shows: GTK takes a state
 * into the style only a frame or two later, and broadwayd without a browser gives about one frame
 * a second. Every button is rendered into a texture; stdout gets "NAME STATE RRGGBB FG" with the
 * color of the button's face above the icon and the color GTK gives the icon. STATE is normal,
 * hover or pressed.
 */
#include <adwaita.h>

typedef struct { GtkBox parent; } StandInCallDisplay;
typedef struct { GtkBoxClass parent; } StandInCallDisplayClass;
G_DEFINE_TYPE (StandInCallDisplay, stand_in_call_display, GTK_TYPE_BOX)

static void
stand_in_call_display_class_init (StandInCallDisplayClass *klass)
{
  gtk_widget_class_set_css_name (GTK_WIDGET_CLASS (klass), "cui-call-display");
}

static void
stand_in_call_display_init (StandInCallDisplay *self)
{
}

static const struct {
  const char    *name;
  GtkStateFlags  flags;
} states[] = {
  { "normal", 0 },
  { "hover", GTK_STATE_FLAG_PRELIGHT },
  { "pressed", GTK_STATE_FLAG_PRELIGHT | GTK_STATE_FLAG_ACTIVE },
};

#define N_STATES G_N_ELEMENTS (states)

static gboolean
count_tick (GtkWidget *widget, GdkFrameClock *clock, gpointer data)
{
  (*(guint *) data)++;
  return G_SOURCE_CONTINUE;
}

/* Until the window has had a frame of its own: its styles are then computed */
static void
settle (GtkWidget *widget)
{
  gint64 end = g_get_monotonic_time () + 5 * G_USEC_PER_SEC;
  guint ticks = 0;
  guint id = gtk_widget_add_tick_callback (widget, count_tick, &ticks, NULL);

  gtk_widget_queue_draw (widget);
  while (ticks < 1 && g_get_monotonic_time () < end) {
    if (!g_main_context_iteration (NULL, FALSE))
      g_usleep (1000);
  }
  gtk_widget_remove_tick_callback (widget, id);
  if (ticks < 1)
    g_error ("no frame");
}

static void
probe (GskRenderer *renderer, const char *name, const char *state, GtkWidget *button)
{
  g_autoptr (GdkPaintable) paintable = gtk_widget_paintable_new (button);
  g_autoptr (GtkSnapshot) snapshot = gtk_snapshot_new ();
  g_autoptr (GskRenderNode) node = NULL;
  g_autoptr (GdkTexture) texture = NULL;
  g_autofree guchar *data = NULL;
  int width = gtk_widget_get_width (button);
  int height = gtk_widget_get_height (button);
  guchar *pixel;
  GdkRGBA fg;

  g_assert_cmpint (gtk_widget_get_state_flags (button) & (GTK_STATE_FLAG_PRELIGHT |
                                                          GTK_STATE_FLAG_ACTIVE), ==,
                   g_str_equal (state, "normal") ? 0 :
                   g_str_equal (state, "hover") ? GTK_STATE_FLAG_PRELIGHT :
                   GTK_STATE_FLAG_PRELIGHT | GTK_STATE_FLAG_ACTIVE);
  gdk_paintable_snapshot (paintable, snapshot, width, height);
  node = gtk_snapshot_free_to_node (g_steal_pointer (&snapshot));
  texture = gsk_renderer_render_texture (renderer, node,
                                         &GRAPHENE_RECT_INIT (0, 0, width, height));
  data = g_malloc (width * height * 4);
  gdk_texture_download (texture, data, width * 4);
  /* Mid-width, above the icon and clear of the rounded ends; BGRA, premultiplied */
  pixel = data + (height / 6) * width * 4 + (width / 2) * 4;
  /* libadwaita's red text can lie outside sRGB: clamped as it is drawn */
  gtk_widget_get_color (button, &fg);
  g_print ("%s %s %02x%02x%02x %02x%02x%02x\n", name, state, pixel[2], pixel[1], pixel[0],
           (int) (CLAMP (fg.red, 0, 1) * 255 + .5), (int) (CLAMP (fg.green, 0, 1) * 255 + .5),
           (int) (CLAMP (fg.blue, 0, 1) * 255 + .5));
}

int
main (int argc, char **argv)
{
  g_autoptr (GtkCssProvider) provider = gtk_css_provider_new ();
  g_autoptr (GskRenderer) renderer = NULL;
  g_autoptr (GError) err = NULL;
  GtkBuilder *builders[N_STATES];
  GtkWidget *others[N_STATES];
  GtkWidget *window, *box;

  g_assert_cmpint (argc, ==, 2);
  if (!gtk_init_check ())
    return 77;
  adw_init ();
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", FALSE, NULL);
  adw_style_manager_set_color_scheme (adw_style_manager_get_default (),
                                      g_str_equal (argv[1], "dark") ?
                                      ADW_COLOR_SCHEME_FORCE_DARK : ADW_COLOR_SCHEME_FORCE_LIGHT);

  /* As AdwApplication loads the resource style.css */
  gtk_css_provider_load_from_path (provider, CALL_BUTTONS_CSS);
  gtk_style_context_add_provider_for_display (gdk_display_get_default (),
                                              GTK_STYLE_PROVIDER (provider),
                                              GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);

  window = gtk_window_new ();
  gtk_window_set_default_size (GTK_WINDOW (window), 360, 480);
  box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_window_set_child (GTK_WINDOW (window), box);
  for (guint i = 0; i < N_STATES; i++) {
    GtkWidget *display = g_object_new (stand_in_call_display_get_type (), NULL);

    builders[i] = gtk_builder_new ();
    if (!gtk_builder_add_from_file (builders[i], CALL_BUTTONS_UI, &err))
      g_error ("ui: %s", err->message);
    gtk_box_append (GTK_BOX (box), display);
    gtk_box_append (GTK_BOX (display),
                    GTK_WIDGET (gtk_builder_get_object (builders[i], "action_box")));
    gtk_widget_set_state_flags (GTK_WIDGET (gtk_builder_get_object (builders[i], "answer")),
                                states[i].flags, FALSE);
    gtk_widget_set_state_flags (GTK_WIDGET (gtk_builder_get_object (builders[i], "hang_up")),
                                states[i].flags, FALSE);
    /* Another button of the app with the same classes keeps the accent color */
    others[i] = gtk_button_new_from_icon_name ("call-start-symbolic");
    gtk_widget_set_size_request (others[i], 112, 72);
    gtk_widget_set_halign (others[i], GTK_ALIGN_CENTER);
    gtk_widget_add_css_class (others[i], "image-button");
    gtk_widget_add_css_class (others[i], "suggested-action");
    gtk_widget_set_state_flags (others[i], states[i].flags, FALSE);
    gtk_box_append (GTK_BOX (box), others[i]);
  }
  gtk_window_present (GTK_WINDOW (window));
  while (!gtk_widget_get_mapped (others[N_STATES - 1]) ||
         gtk_widget_get_width (others[N_STATES - 1]) <= 1)
    g_main_context_iteration (NULL, TRUE);
  settle (window);

  renderer = gsk_cairo_renderer_new ();
  if (!gsk_renderer_realize_for_display (renderer, gdk_display_get_default (), &err))
    g_error ("renderer: %s", err->message);

  for (guint i = 0; i < N_STATES; i++) {
    probe (renderer, "answer", states[i].name,
           GTK_WIDGET (gtk_builder_get_object (builders[i], "answer")));
    probe (renderer, "hang_up", states[i].name,
           GTK_WIDGET (gtk_builder_get_object (builders[i], "hang_up")));
    probe (renderer, "other", states[i].name, others[i]);
  }

  gsk_renderer_unrealize (renderer);
  gtk_window_destroy (GTK_WINDOW (window));
  for (guint i = 0; i < N_STATES; i++)
    g_object_unref (builders[i]);
  return 0;
}
