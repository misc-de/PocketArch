/*
 * Harness for the dial page of GNOME Calls (pocketarch-gnome-calls 0004, 0015, 0016, see
 * test_calls_dial_page.py): calls-new-call-box.c and libcall-ui's dial pad as shipped, in a page
 * of a given size. The SIM slots (or a VoIP account) are stand-ins, nothing is dialed.
 *
 *   argv: WIDTH HEIGHT SLOTS NUMBER[,NUMBER...] [PNG]
 *
 * SLOTS is how many SIM slots there are, or "voip" for one VoIP account. For each number in turn
 * ("-" is none) stdout gets "number NUMBER", then "NAME X Y WIDTH HEIGHT MAPPED" for each part,
 * "font SIZE" and "text WIDTH" for the digits as drawn (pixels), "placeholder SIZE" and "frame 0|1".
 * With a second size, "WIDTHxWIDTH2", the page gets WIDTH2 after the last number, which is
 * reported once more. PNG gets the last state in the phone's resolution (scale 2.265625).
 *
 * Environment: DIAL_CSS the stylesheet of Calls, DIAL_LIGHT a light page.
 */
#include <stdlib.h>
#include <string.h>

#include "calls-account.h"
#include "calls-main-window.h"
#include "calls-manager.h"
#include "calls-new-call-box.h"
#include "calls-settings.h"
#include "calls-ussd.h"
#include "calls-util.h"
#include "call_screen_enums.h"

#define SCALE 2.265625


/* ---- what the page asks of the rest of Calls ---- */

typedef struct { GObject parent; } TestSlot;
typedef struct { GObjectClass parent; } TestSlotClass;

G_DEFINE_INTERFACE (CallsOrigin, calls_origin, G_TYPE_OBJECT)
G_DEFINE_INTERFACE (CallsAccount, calls_account, CALLS_TYPE_ORIGIN)
G_DEFINE_INTERFACE (CallsUssd, calls_ussd, CALLS_TYPE_ORIGIN)

static void
calls_origin_default_init (CallsOriginInterface *iface)
{
  g_object_interface_install_property (iface, g_param_spec_string ("name", NULL, NULL, NULL,
                                                                   G_PARAM_READABLE));
}
static void calls_account_default_init (CallsAccountInterface *iface) { }
static void calls_ussd_default_init (CallsUssdInterface *iface) { }

static void slot_iface_init (CallsOriginInterface *iface) { }
G_DEFINE_TYPE_WITH_CODE (TestSlot, test_slot, G_TYPE_OBJECT,
                         G_IMPLEMENT_INTERFACE (CALLS_TYPE_ORIGIN, slot_iface_init))

static void
slot_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_string (value, "SIM 1 · Operator");
}

static void
test_slot_class_init (TestSlotClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = slot_get_property;
  g_object_class_override_property (G_OBJECT_CLASS (klass), 1, "name");
}
static void test_slot_init (TestSlot *self) { }

static GListStore *slots;
static gboolean voip;

CallsManager *calls_manager_get_default (void) { return NULL; }
GListModel *calls_manager_get_origins (CallsManager *m) { return G_LIST_MODEL (slots); }
GListModel *calls_manager_get_suitable_origins (CallsManager *m, const char *t) { return NULL; }
CallsSettings *calls_manager_get_settings (CallsManager *m) { return NULL; }
gboolean calls_settings_get_use_default_origins (CallsSettings *s) { return TRUE; }
char *calls_origin_get_id (CallsOrigin *o) { return g_strdup ("sim"); }
char *calls_origin_get_name (CallsOrigin *o) { return g_strdup ("SIM"); }
void calls_origin_dial (CallsOrigin *o, const char *number) { g_error ("dialed %s", number); }
gboolean
calls_origin_supports_protocol (CallsOrigin *o, const char *protocol)
{
  return g_str_equal (protocol, voip ? "sip" : "tel");
}
CallsAccountState calls_account_get_state (CallsAccount *a) { return CALLS_ACCOUNT_STATE_ONLINE; }
gboolean calls_find_in_model (GListModel *l, gpointer o, guint *p) { return FALSE; }
gboolean calls_number_is_ussd (const char *number) { return FALSE; }
GType calls_main_window_get_type (void) { return ADW_TYPE_APPLICATION_WINDOW; }
void calls_main_window_dial (CallsMainWindow *w, const char *t) { g_error ("dialed %s", t); }
void calls_ussd_initiate_async (CallsUssd *s, const char *c, GCancellable *x,
                                GAsyncReadyCallback cb, gpointer d) { g_error ("USSD %s", c); }
char *calls_ussd_initiate_finish (CallsUssd *s, GAsyncResult *r, GError **e) { return NULL; }


/* ---- the page ---- */

static GtkWidget *
find (GtkWidget *widget, GType type, const char *css_class)
{
  if ((!type || G_TYPE_CHECK_INSTANCE_TYPE (widget, type)) &&
      (!css_class || gtk_widget_has_css_class (widget, css_class)))
    return widget;
  for (GtkWidget *w = gtk_widget_get_first_child (widget); w; w = gtk_widget_get_next_sibling (w)) {
    GtkWidget *found = find (w, type, css_class);

    if (found)
      return found;
  }
  return NULL;
}

static gboolean
count_tick (GtkWidget *widget, GdkFrameClock *clock, gpointer data)
{
  (*(guint *) data)++;
  return G_SOURCE_CONTINUE;
}

/* Until what an allocation set off in the next frame is laid out too */
static void
settle (GtkWidget *page)
{
  gint64 end = g_get_monotonic_time () + 20 * G_USEC_PER_SEC;
  guint ticks = 0, id = gtk_widget_add_tick_callback (page, count_tick, &ticks, NULL);

  while (ticks < 4 && g_get_monotonic_time () < end) {
    gtk_widget_queue_resize (page);
    if (!g_main_context_iteration (NULL, FALSE))
      g_usleep (500);
  }
  gtk_widget_remove_tick_callback (page, id);
  if (ticks < 4)
    g_error ("no frame");
}

static void
report_part (GtkWidget *page, const char *name, GtkWidget *widget)
{
  graphene_rect_t r;

  if (!gtk_widget_compute_bounds (widget, page, &r))
    g_error ("%s is not on the page", name);
  g_print ("%s %.0f %.0f %.0f %.0f %d\n", name, r.origin.x, r.origin.y, r.size.width,
           r.size.height, gtk_widget_get_mapped (widget));
}

static int
font_size (GtkWidget *widget)
{
  PangoContext *context = gtk_widget_get_pango_context (widget);

  return pango_font_description_get_size (pango_context_get_font_description (context)) /
         PANGO_SCALE;
}

static void
report (GtkWidget *page, GtkWidget *box, const char *number)
{
  GtkWidget *dialpad = find (box, CUI_TYPE_DIALPAD, NULL);
  GtkWidget *entry = find (dialpad, GTK_TYPE_ENTRY, NULL);
  GtkWidget *text = GTK_WIDGET (gtk_editable_get_delegate (GTK_EDITABLE (entry)));
  PangoAttrList *attributes = gtk_entry_get_attributes (GTK_ENTRY (entry));
  g_autoptr (PangoLayout) layout = gtk_widget_create_pango_layout (text, cui_dialpad_get_number
                                                                   (CUI_DIALPAD (dialpad)));
  double scale = 1;
  int width;

  g_print ("number %s\n", number);
  report_part (page, "page", page);
  report_part (page, "slots", gtk_widget_get_parent (find (box, ADW_TYPE_COMBO_ROW, NULL)));
  report_part (page, "entry", entry);
  report_part (page, "digits", text);
  report_part (page, "keys", find (dialpad, CUI_TYPE_KEYPAD, NULL));
  report_part (page, "dial", find (dialpad, 0, "dial-button"));
  report_part (page, "delete", find (dialpad, 0, "delete-button"));
  report_part (page, "address", find (box, 0, "address-entry"));

  if (attributes) {
    g_autoslist (PangoAttribute) list = pango_attr_list_get_attributes (attributes);

    g_assert_cmpint (g_slist_length (list), ==, 1);
    scale = ((PangoAttrFloat *) list->data)->value;
    pango_layout_set_attributes (layout, attributes);
  }
  pango_layout_get_pixel_size (layout, &width, NULL);
  g_print ("font %.1f\ntext %d\n", font_size (text) * scale, width);
  g_print ("placeholder %d\n", font_size (gtk_widget_get_first_child (text)));
  g_print ("frame %d\n", gtk_entry_get_has_frame (GTK_ENTRY (entry)));
}

static void
save (GtkWidget *page, const char *path)
{
  g_autoptr (GError) err = NULL;
  g_autoptr (GdkPaintable) paintable = gtk_widget_paintable_new (page);
  g_autoptr (GskRenderer) renderer = gsk_cairo_renderer_new ();
  g_autoptr (GskRenderNode) node = NULL;
  g_autoptr (GdkTexture) texture = NULL;
  GtkSnapshot *snapshot = gtk_snapshot_new ();
  int width = gtk_widget_get_width (page), height = gtk_widget_get_height (page);

  gtk_snapshot_scale (snapshot, SCALE, SCALE);
  gdk_paintable_snapshot (paintable, snapshot, width, height);
  node = gtk_snapshot_free_to_node (snapshot);
  if (!gsk_renderer_realize_for_display (renderer, gdk_display_get_default (), &err))
    g_error ("renderer: %s", err->message);
  texture = gsk_renderer_render_texture (renderer, node,
                                         &GRAPHENE_RECT_INIT (0, 0, (int) (width * SCALE),
                                                              (int) (height * SCALE)));
  gdk_texture_save_to_png (texture, path);
  gsk_renderer_unrealize (renderer);
}

int
main (int argc, char **argv)
{
  g_auto (GStrv) sizes = NULL, numbers = NULL;
  g_autoptr (GtkApplication) app = NULL;
  GtkCssProvider *provider = gtk_css_provider_new ();
  GtkWidget *window, *scrolled, *page, *box;
  int count, height, last;

  g_assert_cmpint (argc, >=, 5);
  sizes = g_strsplit (argv[1], "x", 2);
  height = atoi (argv[2]);
  voip = g_str_equal (argv[3], "voip");
  count = voip ? 1 : atoi (argv[3]);
  numbers = g_strsplit (argv[4], ",", -1);

  if (!gtk_init_check ())
    return 77;
  adw_init ();
  adw_style_manager_set_color_scheme (adw_style_manager_get_default (), g_getenv ("DIAL_LIGHT") ?
                                      ADW_COLOR_SCHEME_FORCE_LIGHT : ADW_COLOR_SCHEME_FORCE_DARK);
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", FALSE,
                "gtk-font-name", "Adwaita Sans 11", NULL);
  cui_init (FALSE);
  gtk_css_provider_load_from_path (provider, g_getenv ("DIAL_CSS"));
  gtk_style_context_add_provider_for_display (gdk_display_get_default (),
                                              GTK_STYLE_PROVIDER (provider),
                                              GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);

  /* The page listens to the application's "main-window-closed" */
  app = gtk_application_new (NULL, G_APPLICATION_NON_UNIQUE);
  g_signal_new ("main-window-closed", GTK_TYPE_APPLICATION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                G_TYPE_NONE, 0);
  g_application_set_default (G_APPLICATION (app));

  slots = g_list_store_new (CALLS_TYPE_ORIGIN);
  for (int i = 0; i < count; i++) {
    g_autoptr (GObject) slot = g_object_new (test_slot_get_type (), NULL);

    g_list_store_append (slots, slot);
  }

  /* The page is taller than broadwayd's screen */
  box = GTK_WIDGET (calls_new_call_box_new ());
  page = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_add_css_class (page, "background");
  gtk_widget_set_halign (page, GTK_ALIGN_START);
  gtk_widget_set_valign (page, GTK_ALIGN_START);
  gtk_widget_set_size_request (page, atoi (sizes[0]), height);
  gtk_box_append (GTK_BOX (page), box);
  scrolled = gtk_scrolled_window_new ();
  gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scrolled), page);
  window = gtk_window_new ();
  gtk_window_set_child (GTK_WINDOW (window), scrolled);
  gtk_window_set_default_size (GTK_WINDOW (window), 200, 100);
  gtk_window_present (GTK_WINDOW (window));
  settle (page);

  for (last = 0; numbers[last]; last++) {
    calls_new_call_box_set_target (CALLS_NEW_CALL_BOX (box),
                                   g_str_equal (numbers[last], "-") ? "" : numbers[last]);
    settle (page);
    report (page, box, numbers[last]);
  }
  if (sizes[1]) {
    gtk_widget_set_size_request (page, atoi (sizes[1]), height);
    settle (page);
    report (page, box, numbers[last - 1]);
  }
  if (argc > 5)
    save (page, argv[5]);

  gtk_window_destroy (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE));
  return 0;
}
