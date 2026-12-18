/*
 * Harness for the colors of a call's buttons on the lock screen (pocketarch-phosh 0165, see
 * test_desktop_phosh_call_buttons.py): the answer and hang-up buttons as libcall-ui's .ui file
 * builds them (the action box, CALL_BUTTONS_UI), inside stand-ins named phosh-lockscreen and
 * cui-call-display, with Phosh's stylesheet (adwaita-dark.css with common.css, as resources)
 * loaded as Phosh loads it. Next to them a suggested-action button outside the call display.
 *
 * For every button and state the button is drawn into an image; stdout gets
 * "NAME STATE RRGGBB FG" with the color of the button's face above the icon and the color GTK
 * gives the icon. STATE is normal, hover, pressed, focus or focus-hover.
 */
#include <gtk/gtk.h>

#define DEFINE_STAND_IN(TypeName, type_name, css)                                   \
  typedef struct { GtkBox parent; } TypeName;                                       \
  typedef struct { GtkBoxClass parent; } TypeName##Class;                           \
  G_DEFINE_TYPE (TypeName, type_name, GTK_TYPE_BOX)                                 \
  static void type_name##_class_init (TypeName##Class *klass)                       \
  {                                                                                 \
    gtk_widget_class_set_css_name (GTK_WIDGET_CLASS (klass), css);                  \
  }                                                                                 \
  static void type_name##_init (TypeName *self) {}

DEFINE_STAND_IN (StandInLockscreen, stand_in_lockscreen, "phosh-lockscreen")
DEFINE_STAND_IN (StandInCallDisplay, stand_in_call_display, "cui-call-display")

static const struct {
  const char    *name;
  GtkStateFlags  flags;
} states[] = {
  { "normal", 0 },
  { "hover", GTK_STATE_FLAG_PRELIGHT },
  { "pressed", GTK_STATE_FLAG_PRELIGHT | GTK_STATE_FLAG_ACTIVE },
  { "focus", GTK_STATE_FLAG_FOCUSED },
  { "focus-hover", GTK_STATE_FLAG_FOCUSED | GTK_STATE_FLAG_PRELIGHT },
};

/* GTK 3 takes a new state into the style on the next frame */
static void
settle (void)
{
  for (int i = 0; i < 5; i++) {
    g_usleep (20000);
    while (gtk_events_pending ())
      gtk_main_iteration ();
  }
}

static void
probe (const char *name, GtkWidget *button)
{
  for (guint i = 0; i < G_N_ELEMENTS (states); i++) {
    GtkStyleContext *context = gtk_widget_get_style_context (button);
    int width = gtk_widget_get_allocated_width (button);
    int height = gtk_widget_get_allocated_height (button);
    cairo_surface_t *surface;
    cairo_t *cr;
    guint32 pixel;
    GdkRGBA fg;

    gtk_widget_unset_state_flags (button, GTK_STATE_FLAG_PRELIGHT | GTK_STATE_FLAG_ACTIVE |
                                  GTK_STATE_FLAG_FOCUSED);
    gtk_widget_set_state_flags (button, states[i].flags, FALSE);
    settle ();
    surface = cairo_image_surface_create (CAIRO_FORMAT_RGB24, width, height);
    cr = cairo_create (surface);
    gtk_widget_draw (button, cr);
    cairo_destroy (cr);
    cairo_surface_flush (surface);
    /* Mid-width, above the icon and clear of the border and the rounded ends */
    pixel = *(guint32 *) (cairo_image_surface_get_data (surface) +
                          (height / 6) * cairo_image_surface_get_stride (surface) + (width / 2) * 4);
    cairo_surface_destroy (surface);
    gtk_style_context_get_color (context, gtk_style_context_get_state (context), &fg);
    g_print ("%s %s %06x %02x%02x%02x\n", name, states[i].name, pixel & 0xffffff,
             (int) (fg.red * 255 + .5), (int) (fg.green * 255 + .5), (int) (fg.blue * 255 + .5));
  }
}

int
main (int argc, char **argv)
{
  g_autoptr (GtkCssProvider) provider = NULL;
  g_autoptr (GtkBuilder) builder = NULL;
  g_autoptr (GError) err = NULL;
  GtkWidget *window, *lockscreen, *display, *other;

  if (!gtk_init_check (&argc, &argv))
    return 77;

  /* The colors at the end of a transition, not in between */
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", FALSE, NULL);
  provider = gtk_css_provider_new ();
  gtk_css_provider_load_from_resource (provider, "/mobi/phosh/stylesheet/adwaita-dark.css");
  gtk_style_context_add_provider_for_screen (gdk_screen_get_default (),
                                             GTK_STYLE_PROVIDER (provider),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);

  builder = gtk_builder_new ();
  if (!gtk_builder_add_from_file (builder, CALL_BUTTONS_UI, &err))
    g_error ("ui: %s", err->message);

  window = gtk_window_new (GTK_WINDOW_TOPLEVEL);
  gtk_window_set_default_size (GTK_WINDOW (window), 360, 200);
  lockscreen = g_object_new (stand_in_lockscreen_get_type (), "orientation",
                             GTK_ORIENTATION_VERTICAL, NULL);
  display = g_object_new (stand_in_call_display_get_type (), "orientation",
                          GTK_ORIENTATION_VERTICAL, NULL);
  gtk_container_add (GTK_CONTAINER (window), lockscreen);
  gtk_container_add (GTK_CONTAINER (lockscreen), display);
  gtk_container_add (GTK_CONTAINER (display),
                     GTK_WIDGET (gtk_builder_get_object (builder, "action_box")));
  /* Another button of the lock screen with the same classes keeps Phosh's colors */
  other = gtk_button_new_from_icon_name ("call-start-symbolic", GTK_ICON_SIZE_DND);
  gtk_widget_set_size_request (other, 112, 72);
  gtk_widget_set_halign (other, GTK_ALIGN_CENTER);
  gtk_style_context_add_class (gtk_widget_get_style_context (other), "image-button");
  gtk_style_context_add_class (gtk_widget_get_style_context (other), "suggested-action");
  gtk_container_add (GTK_CONTAINER (lockscreen), other);
  gtk_widget_show_all (window);
  while (!gtk_widget_get_mapped (other) || gtk_widget_get_allocated_width (other) <= 1)
    gtk_main_iteration ();
  settle ();

  probe ("answer", GTK_WIDGET (gtk_builder_get_object (builder, "answer")));
  probe ("hang_up", GTK_WIDGET (gtk_builder_get_object (builder, "hang_up")));
  probe ("other", other);

  gtk_widget_destroy (window);
  return 0;
}
