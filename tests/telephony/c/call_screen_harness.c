/*
 * Harness for the screen of a call (pocketarch-gnome-calls 0013, pocketarch-phosh 0191, see
 * test_call_screen.py): libcall-ui's call display as shipped, with a call whose states the
 * command line gives, laid out in a page of a given height. Built twice: with the libcall-ui of
 * Calls (GTK 4) and with the one of Phosh's lock screen (GTK 3).
 *
 *   argv: STATE[,STATE...] HEIGHT light|dark plain|offered|changed|encrypted|verified [PNG]
 *
 * STATE is calling, incoming, active or held; offered is a call the other phone offers to encrypt,
 * changed one whose key is another than last time (neither is encrypted). After each, stdout gets "state STATE" and for each
 * part "NAME X Y WIDTH HEIGHT MAPPED", then "color NAME RRGGBB" for the line on the encryption
 * and (GTK 4) the one on the key, and "class NAME CLASS" for each style class of the hang-up
 * button. PNG gets the last state in the phone's resolution (1080 pixels wide, scale 2.265625):
 * the pictures of the documentation are made this way.
 *
 * Environment: CALL_PICTURE the contact's picture, CALL_CSS another stylesheet (a file for GTK 4,
 * a resource for GTK 3), CALL_NETWORK the text of the line on the network (GTK 4),
 * CALL_TITLE a header bar with that title (GTK 4).
 */
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "call-ui.h"
#include "cui-enums.h"

#if GTK_MAJOR_VERSION == 4
#include <adwaita.h>
#else
#include <handy.h>
#endif

#define WIDTH 477
#define SCALE 2.265625

/* What gnome.mkenums_simple() makes of cui-call.h */
#define DEFINE_ENUM(name, func, ...)                                    \
  GType func (void)                                                     \
  {                                                                     \
    static const GEnumValue values[] = { __VA_ARGS__, { 0, NULL, NULL } }; \
    static GType type;                                                  \
    if (!type)                                                          \
      type = g_enum_register_static (name, values);                     \
    return type;                                                        \
  }
#define VALUE(v) { v, #v, #v }

DEFINE_ENUM ("CuiCallState", cui_call_state_get_type, VALUE (CUI_CALL_STATE_UNKNOWN),
             VALUE (CUI_CALL_STATE_ACTIVE), VALUE (CUI_CALL_STATE_HELD),
             VALUE (CUI_CALL_STATE_CALLING), VALUE (CUI_CALL_STATE_INCOMING),
             VALUE (CUI_CALL_STATE_DISCONNECTED))
#if GTK_MAJOR_VERSION == 4
DEFINE_ENUM ("CuiCallType", cui_call_type_get_type, VALUE (CUI_CALL_TYPE_UNKNOWN),
             VALUE (CUI_CALL_TYPE_CELLULAR), VALUE (CUI_CALL_TYPE_SIP_VOICE))
#endif


/* ---- a call ---- */

typedef struct {
  GObject       parent;
  CuiCallState  state;
  gboolean      encrypted, verified, offered, changed;
  gpointer      picture;
} TestCall;
typedef struct { GObjectClass parent; } TestCallClass;

static void call_iface_init (CuiCallInterface *iface);
G_DEFINE_TYPE_WITH_CODE (TestCall, test_call, G_TYPE_OBJECT,
                         G_IMPLEMENT_INTERFACE (CUI_TYPE_CALL, call_iface_init))

enum { P_0, P_AVATAR, P_ID, P_NAME, P_STATE, P_ENCRYPTED, P_DTMF, P_TIME, P_TYPE };

static const char *get_id (CuiCall *c) { return "0800 1234"; }
static const char *get_name (CuiCall *c) { return "John Doe"; }
static CuiCallState get_state (CuiCall *c) { return ((TestCall *) c)->state; }
static gboolean get_encrypted (CuiCall *c) { return ((TestCall *) c)->encrypted; }
static gboolean get_dtmf (CuiCall *c) { return TRUE; }
static double get_time (CuiCall *c) { return 4; }
static void nothing (CuiCall *c) { }
static void nothing_dtmf (CuiCall *c, const char *dtmf) { }

#if GTK_MAJOR_VERSION == 4
static GdkPaintable *get_avatar (CuiCall *c) { return ((TestCall *) c)->picture; }
static CuiCallType get_ctype (CuiCall *c) { return CUI_CALL_TYPE_CELLULAR; }
static gboolean get_verified (CuiCall *c) { return ((TestCall *) c)->verified; }
static CuiCallSecureState
get_secure (CuiCall *c)
{
  TestCall *self = (TestCall *) c;

  return self->encrypted ? CUI_CALL_SECURE_ON : self->offered ? CUI_CALL_SECURE_OFFERED :
         self->changed ? CUI_CALL_SECURE_KEY_CHANGED : CUI_CALL_SECURE_OFF;
}
#else
static GLoadableIcon *get_avatar (CuiCall *c) { return ((TestCall *) c)->picture; }
#endif

static void
call_iface_init (CuiCallInterface *iface)
{
  iface->get_avatar_icon = get_avatar;
  iface->get_id = get_id;
  iface->get_display_name = get_name;
  iface->get_state = get_state;
  iface->get_encrypted = get_encrypted;
  iface->get_can_dtmf = get_dtmf;
  iface->get_active_time = get_time;
  iface->accept = nothing;
  iface->hang_up = nothing;
  iface->send_dtmf = nothing_dtmf;
#if GTK_MAJOR_VERSION == 4
  iface->get_call_type = get_ctype;
  iface->get_secure_state = get_secure;
  iface->get_secure_verified = get_verified;
#endif
}

static void
call_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  CuiCall *c = CUI_CALL (object);

  switch (id) {
  case P_AVATAR: g_value_set_object (value, ((TestCall *) c)->picture); break;
  case P_ID: g_value_set_string (value, get_id (c)); break;
  case P_NAME: g_value_set_string (value, get_name (c)); break;
  case P_STATE: g_value_set_enum (value, get_state (c)); break;
  case P_ENCRYPTED: g_value_set_boolean (value, get_encrypted (c)); break;
  case P_DTMF: g_value_set_boolean (value, TRUE); break;
  case P_TIME: g_value_set_double (value, get_time (c)); break;
#if GTK_MAJOR_VERSION == 4
  case P_TYPE: g_value_set_enum (value, get_ctype (c)); break;
#endif
  default: G_OBJECT_WARN_INVALID_PROPERTY_ID (object, id, pspec);
  }
}

static void
test_call_class_init (TestCallClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->get_property = call_get_property;
  g_object_class_override_property (object_class, P_AVATAR, "avatar-icon");
  g_object_class_override_property (object_class, P_ID, "id");
  g_object_class_override_property (object_class, P_NAME, "display-name");
  g_object_class_override_property (object_class, P_STATE, "state");
  g_object_class_override_property (object_class, P_ENCRYPTED, "encrypted");
  g_object_class_override_property (object_class, P_DTMF, "can-dtmf");
  g_object_class_override_property (object_class, P_TIME, "active-time");
#if GTK_MAJOR_VERSION == 4
  g_object_class_override_property (object_class, P_TYPE, "call-type");
#endif
}

static void test_call_init (TestCall *self) { }


/* ---- the page ---- */

typedef struct { GtkBox parent; } StandInLockscreen;
typedef struct { GtkBoxClass parent; } StandInLockscreenClass;
G_DEFINE_TYPE (StandInLockscreen, stand_in_lockscreen, GTK_TYPE_BOX)
static void stand_in_lockscreen_init (StandInLockscreen *self) { }
static void
stand_in_lockscreen_class_init (StandInLockscreenClass *klass)
{
  gtk_widget_class_set_css_name (GTK_WIDGET_CLASS (klass), "phosh-lockscreen");
}

static GtkWidget *
part (GtkWidget *display, const char *name)
{
  return GTK_WIDGET (gtk_widget_get_template_child (display, CUI_TYPE_CALL_DISPLAY, name));
}

static void
iterate (int ms)
{
  gint64 end = g_get_monotonic_time () + ms * 1000;

  while (g_get_monotonic_time () < end)
    if (!g_main_context_iteration (NULL, FALSE))
      g_usleep (500);
}

#if GTK_MAJOR_VERSION == 4
static gboolean
count_tick (GtkWidget *widget, GdkFrameClock *clock, gpointer data)
{
  (*(guint *) data)++;
  return G_SOURCE_CONTINUE;
}

/* Until a frame has gone by: broadwayd without a browser gives about one a second */
static void
settle (GtkWidget *page)
{
  gint64 end = g_get_monotonic_time () + 10 * G_USEC_PER_SEC;
  guint ticks = 0, id = gtk_widget_add_tick_callback (page, count_tick, &ticks, NULL);

  while (ticks < 2 && g_get_monotonic_time () < end) {
    gtk_widget_queue_resize (page);
    if (!g_main_context_iteration (NULL, FALSE))
      g_usleep (500);
  }
  gtk_widget_remove_tick_callback (page, id);
  if (ticks < 2)
    g_error ("no frame");
}
#else
static void
settle (GtkWidget *page)
{
  iterate (120);
}
#endif

static void
report (GtkWidget *page, const char *name, GtkWidget *widget)
{
#if GTK_MAJOR_VERSION == 4
  graphene_rect_t r;

  if (!gtk_widget_compute_bounds (widget, page, &r))
    g_error ("%s is not on the page", name);
  g_print ("%s %.0f %.0f %.0f %.0f %d\n", name, r.origin.x, r.origin.y, r.size.width,
           r.size.height, gtk_widget_get_mapped (widget));
#else
  int x, y;

  if (!gtk_widget_translate_coordinates (widget, page, 0, 0, &x, &y))
    g_error ("%s is not on the page", name);
  g_print ("%s %d %d %d %d %d\n", name, x, y, gtk_widget_get_allocated_width (widget),
           gtk_widget_get_allocated_height (widget), gtk_widget_get_mapped (widget));
#endif
}

static void
report_color (const char *name, GtkWidget *widget)
{
  GdkRGBA c;

#if GTK_MAJOR_VERSION == 4
  gtk_widget_get_color (widget, &c);
#else
  GtkStyleContext *context = gtk_widget_get_style_context (widget);

  gtk_style_context_get_color (context, gtk_style_context_get_state (context), &c);
#endif
  g_print ("color %s %02x%02x%02x\n", name, (int) (CLAMP (c.red, 0, 1) * 255 + .5),
           (int) (CLAMP (c.green, 0, 1) * 255 + .5), (int) (CLAMP (c.blue, 0, 1) * 255 + .5));
}

/* The label the encryption indicator shows */
static GtkWidget *
encryption_label (GtkWidget *indicator)
{
#if GTK_MAJOR_VERSION == 4
  GtkStack *stack = GTK_STACK (gtk_widget_get_first_child (indicator));

  return gtk_widget_get_last_child (gtk_stack_get_visible_child (stack));
#else
  GtkWidget *box = gtk_stack_get_visible_child (GTK_STACK (indicator));
  g_autoptr (GList) children = gtk_container_get_children (GTK_CONTAINER (box));

  return g_list_last (children)->data;
#endif
}

static void
save (GtkWidget *page, const char *path, int height)
{
#if GTK_MAJOR_VERSION == 4
  g_autoptr (GError) err = NULL;
  g_autoptr (GdkPaintable) paintable = gtk_widget_paintable_new (page);
  g_autoptr (GskRenderer) renderer = gsk_cairo_renderer_new ();
  g_autoptr (GskRenderNode) node = NULL;
  g_autoptr (GdkTexture) texture = NULL;
  GtkSnapshot *snapshot = gtk_snapshot_new ();

  gtk_snapshot_scale (snapshot, SCALE, SCALE);
  gdk_paintable_snapshot (paintable, snapshot, WIDTH, height);
  node = gtk_snapshot_free_to_node (snapshot);
  if (!gsk_renderer_realize_for_display (renderer, gdk_display_get_default (), &err))
    g_error ("renderer: %s", err->message);
  texture = gsk_renderer_render_texture (renderer, node,
                                         &GRAPHENE_RECT_INIT (0, 0, 1080, (int) (height * SCALE)));
  gdk_texture_save_to_png (texture, path);
  gsk_renderer_unrealize (renderer);
#else
  cairo_surface_t *surface = cairo_image_surface_create (CAIRO_FORMAT_RGB24, 1080,
                                                         gtk_widget_get_allocated_height (page) *
                                                         SCALE);
  cairo_t *cr = cairo_create (surface);

  cairo_scale (cr, SCALE, SCALE);
  gtk_widget_draw (page, cr);
  cairo_surface_write_to_png (surface, path);
  cairo_destroy (cr);
  cairo_surface_destroy (surface);
#endif
}

int
main (int argc, char **argv)
{
  g_auto (GStrv) states = NULL;
  const char *picture = g_getenv ("CALL_PICTURE"), *css = g_getenv ("CALL_CSS");
  GtkCssProvider *provider = gtk_css_provider_new ();
  g_autoptr (GError) err = NULL;
  GtkWidget *window, *page, *display;
  TestCall *call;
  gboolean dark;
  int height;

  g_assert_cmpint (argc, >=, 5);
  states = g_strsplit (argv[1], ",", -1);
  height = atoi (argv[2]);
  dark = g_str_equal (argv[3], "dark");

#if GTK_MAJOR_VERSION == 4
  if (!gtk_init_check ())
    return 77;
  adw_init ();
  adw_style_manager_set_color_scheme (adw_style_manager_get_default (), dark ?
                                      ADW_COLOR_SCHEME_FORCE_DARK : ADW_COLOR_SCHEME_FORCE_LIGHT);
#else
  if (!gtk_init_check (NULL, NULL))
    return 77;
  hdy_init ();
  g_object_set (gtk_settings_get_default (), "gtk-application-prefer-dark-theme", dark, NULL);
#endif
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", FALSE,
                "gtk-font-name", "Adwaita Sans 11", NULL);
  cui_init (FALSE);

  if (css) {
#if GTK_MAJOR_VERSION == 4
    gtk_css_provider_load_from_path (provider, css);
    gtk_style_context_add_provider_for_display (gdk_display_get_default (),
                                                GTK_STYLE_PROVIDER (provider),
                                                GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
#else
    gtk_css_provider_load_from_resource (provider, css);
    gtk_style_context_add_provider_for_screen (gdk_screen_get_default (),
                                               GTK_STYLE_PROVIDER (provider),
                                               GTK_STYLE_PROVIDER_PRIORITY_APPLICATION + 1);
#endif
  }

  call = g_object_new (test_call_get_type (), NULL);
  call->verified = g_str_equal (argv[4], "verified");
  call->encrypted = call->verified || g_str_equal (argv[4], "encrypted");
  call->offered = g_str_equal (argv[4], "offered");
  call->changed = g_str_equal (argv[4], "changed");
  if (picture) {
#if GTK_MAJOR_VERSION == 4
    call->picture = gdk_texture_new_from_filename (picture, &err);
    if (!call->picture)
      g_error ("picture: %s", err->message);
#else
    call->picture = g_file_icon_new (g_file_new_for_path (picture));
#endif
  }

  page = g_object_new (stand_in_lockscreen_get_type (),
                       "orientation", GTK_ORIENTATION_VERTICAL, NULL);
  gtk_widget_set_size_request (page, WIDTH, height);
  display = GTK_WIDGET (cui_call_display_new (NULL));

  /* The page is taller than broadwayd's screen */
#if GTK_MAJOR_VERSION == 4
  {
    GtkWidget *scrolled = gtk_scrolled_window_new ();

    gtk_widget_add_css_class (page, "background");
    if (g_getenv ("CALL_TITLE")) {
      GtkWidget *bar = gtk_header_bar_new (), *title = gtk_label_new (g_getenv ("CALL_TITLE"));

      gtk_widget_add_css_class (title, "title");
      gtk_header_bar_set_title_widget (GTK_HEADER_BAR (bar), title);
      gtk_header_bar_set_show_title_buttons (GTK_HEADER_BAR (bar), FALSE);
      gtk_header_bar_pack_start (GTK_HEADER_BAR (bar), gtk_button_new_from_icon_name
                                 ("system-switch-user-symbolic"));
      gtk_box_append (GTK_BOX (page), bar);
    }
    gtk_box_append (GTK_BOX (page), display);
    gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scrolled), page);
    window = gtk_window_new ();
    gtk_window_set_child (GTK_WINDOW (window), scrolled);
    /* Lower than any page: the scrolled window gives the page at least its own height */
    gtk_window_set_default_size (GTK_WINDOW (window), WIDTH, 100);
    gtk_window_present (GTK_WINDOW (window));
  }
#else
  window = gtk_offscreen_window_new ();
  gtk_container_add (GTK_CONTAINER (page), display);
  gtk_container_add (GTK_CONTAINER (window), page);
  gtk_widget_show (page);
  gtk_widget_show (display);
  gtk_widget_show (window);
#endif

  for (guint i = 0; states[i]; i++) {
    GtkWidget *label, *hang_up = part (display, "hang_up");
    g_auto (GStrv) classes = NULL;

    call->state = g_str_equal (states[i], "calling") ? CUI_CALL_STATE_CALLING :
                  g_str_equal (states[i], "incoming") ? CUI_CALL_STATE_INCOMING :
                  g_str_equal (states[i], "held") ? CUI_CALL_STATE_HELD : CUI_CALL_STATE_ACTIVE;
    if (i == 0)
      cui_call_display_set_call (CUI_CALL_DISPLAY (display), CUI_CALL (call));
    else
      g_object_notify (G_OBJECT (call), "state");
#if GTK_MAJOR_VERSION == 4
    if (g_getenv ("CALL_NETWORK")) {
      gtk_label_set_label (GTK_LABEL (part (display, "network")), g_getenv ("CALL_NETWORK"));
      gtk_widget_set_visible (part (display, "network"), TRUE);
    }
#endif
    settle (page);

    g_print ("state %s\n", states[i]);
    report (page, "page", page);
    report (page, "picture", part (display, "avatar"));
    report (page, "name", part (display, "primary_contact_info"));
    report (page, "contact", gtk_widget_get_parent (part (display, "primary_contact_info")));
    report (page, "status", gtk_widget_get_parent (part (display, "status")));
    report (page, "controls", part (display, "controls"));
    report (page, "general", part (display, "general_controls"));
    report (page, "gsm", part (display, "gsm_controls"));
    report (page, "hang_up", hang_up);
    label = encryption_label (part (display, "encryption_indicator"));
    g_print ("text encryption %s\n", gtk_label_get_label (GTK_LABEL (label)));
    report_color ("encryption", label);
#if GTK_MAJOR_VERSION == 4
    g_print ("text key %s\n", gtk_label_get_label (GTK_LABEL (part (display, "secure_note"))));
    report_color ("key", part (display, "secure_note"));
    classes = gtk_widget_get_css_classes (hang_up);
#else
    {
      g_autoptr (GList) list = gtk_style_context_list_classes (gtk_widget_get_style_context (hang_up));
      g_autoptr (GPtrArray) names = g_ptr_array_new ();

      for (GList *l = list; l; l = l->next)
        g_ptr_array_add (names, g_strdup (l->data));
      g_ptr_array_add (names, NULL);
      classes = (GStrv) g_ptr_array_free (g_steal_pointer (&names), FALSE);
    }
#endif
    for (guint j = 0; classes[j]; j++)
      g_print ("class hang_up %s\n", classes[j]);
  }

  if (argc > 5)
    save (page, argv[5], height);

  /* The display goes with its call still there, as when the lock screen is unlocked */
#if GTK_MAJOR_VERSION == 4
  gtk_window_destroy (GTK_WINDOW (window));
#else
  gtk_widget_destroy (window);
#endif
  iterate (10);
  g_object_unref (call);
  return 0;
}
