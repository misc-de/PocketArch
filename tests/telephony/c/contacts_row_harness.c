/*
 * Harness for the contacts of GNOME Calls (pocketarch-gnome-calls 0017, see
 * test_calls_contact_numbers.py): calls-contacts-row.c as shipped, in a list of a given width,
 * with contacts from the command line (folks_stand_in.h). Nothing is dialed.
 *
 *   argv: WIDTH PNG|- NAME NUMBER[;PARAMETER=VALUE...]... [-- NAME NUMBER...]
 *
 * stdout gets "contact NAME" for each contact, and for each of its numbers "number NUMBER" with
 * what the row shows: "label TEXT", "at X Y WIDTH HEIGHT", "cut 0|1", "small 0|1", "dim 0|1" for
 * each text in the line, then "dial NUMBER" for its button. With CONTACTS_AGAIN set the numbers of
 * the first contact change to that one and everything is reported once more. PNG gets a picture
 * in the phone's resolution (scale 2.265625).
 */
#include <stdlib.h>
#include <string.h>
#include <adwaita.h>
#include <folks/folks.h>

#include "calls-contacts-row.h"

#define SCALE 2.265625


/* ---- folks ---- */

G_DEFINE_TYPE (FolksPhoneFieldDetails, folks_phone_field_details, G_TYPE_OBJECT)
G_DEFINE_TYPE (FolksIndividual, folks_individual, G_TYPE_OBJECT)

static void
folks_phone_field_details_finalize (GObject *object)
{
  g_free (FOLKS_PHONE_FIELD_DETAILS (object)->number);
  g_object_unref (FOLKS_PHONE_FIELD_DETAILS (object)->parameters);
  G_OBJECT_CLASS (folks_phone_field_details_parent_class)->finalize (object);
}

static void
folks_phone_field_details_class_init (FolksPhoneFieldDetailsClass *klass)
{
  G_OBJECT_CLASS (klass)->finalize = folks_phone_field_details_finalize;
}

static void
folks_phone_field_details_init (FolksPhoneFieldDetails *self)
{
  self->parameters = gee_hash_multi_map_new (G_TYPE_STRING, (GBoxedCopyFunc) g_strdup, g_free,
                                             G_TYPE_STRING, (GBoxedCopyFunc) g_strdup, g_free,
                                             NULL, NULL, NULL, NULL, NULL, NULL,
                                             NULL, NULL, NULL, NULL, NULL, NULL);
}

char *
folks_phone_field_details_get_normalised (FolksPhoneFieldDetails *self)
{
  return g_strdup (self->number);
}

GeeCollection *
folks_abstract_field_details_get_parameter_values (FolksAbstractFieldDetails *self,
                                                   const char *name)
{
  GeeMultiMap *map = GEE_MULTI_MAP (self->parameters);

  return gee_multi_map_contains (map, name) ? gee_multi_map_get (map, name) : NULL;
}

static void
folks_individual_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  FolksIndividual *self = (FolksIndividual *) object;

  if (id == 1)
    g_value_set_string (value, self->name);
  else
    g_value_set_object (value, self->numbers);
}

static void
folks_individual_class_init (FolksIndividualClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = folks_individual_get_property;
  g_object_class_install_property (G_OBJECT_CLASS (klass), 1,
                                   g_param_spec_string ("display-name", NULL, NULL, NULL,
                                                        G_PARAM_READABLE));
  g_object_class_install_property (G_OBJECT_CLASS (klass), 2,
                                   g_param_spec_object ("phone-numbers", NULL, NULL, GEE_TYPE_SET,
                                                        G_PARAM_READABLE));
}
static void folks_individual_init (FolksIndividual *self) { }

/* In the order given: a hash set would give them in any */
static int
in_order (gconstpointer a, gconstpointer b, gpointer unused)
{
  return GPOINTER_TO_INT (g_object_get_data (G_OBJECT (a), "nr")) -
         GPOINTER_TO_INT (g_object_get_data (G_OBJECT (b), "nr"));
}

static GeeSet *
new_numbers (void)
{
  return GEE_SET (gee_tree_set_new (G_TYPE_OBJECT, (GBoxedCopyFunc) g_object_ref, g_object_unref,
                                    in_order, NULL, NULL));
}

static void
add_number (GeeSet *numbers, const char *text)
{
  static int nr;
  g_auto (GStrv) parts = g_strsplit (text, ";", -1);
  g_autoptr (FolksPhoneFieldDetails) detail = g_object_new (folks_phone_field_details_get_type (),
                                                            NULL);

  detail->number = g_strdup (parts[0]);
  g_object_set_data (G_OBJECT (detail), "nr", GINT_TO_POINTER (++nr));
  for (int i = 1; parts[i]; i++) {
    char *value = strchr (parts[i], '=');

    g_assert_nonnull (value);
    *value++ = '\0';
    gee_multi_map_set (GEE_MULTI_MAP (detail->parameters), parts[i], value);
  }
  gee_collection_add (GEE_COLLECTION (numbers), detail);
}


/* ---- the list ---- */

static gboolean
count_tick (GtkWidget *widget, GdkFrameClock *clock, gpointer data)
{
  (*(guint *) data)++;
  return G_SOURCE_CONTINUE;
}

static void
settle (GtkWidget *page)
{
  gint64 end = g_get_monotonic_time () + 20 * G_USEC_PER_SEC;
  guint ticks = 0, id = gtk_widget_add_tick_callback (page, count_tick, &ticks, NULL);

  while (ticks < 3 && g_get_monotonic_time () < end) {
    gtk_widget_queue_resize (page);
    if (!g_main_context_iteration (NULL, FALSE))
      g_usleep (500);
  }
  gtk_widget_remove_tick_callback (page, id);
  if (ticks < 3)
    g_error ("no frame");
}

static void
report_line (GtkWidget *page, GtkWidget *widget)
{
  if (GTK_IS_LABEL (widget)) {
    graphene_rect_t r;

    if (!gtk_widget_compute_bounds (widget, page, &r))
      g_error ("a label is not on the page");
    g_print ("label %s\nat %.0f %.0f %.0f %.0f\ncut %d\nsmall %d\ndim %d\n",
             gtk_label_get_label (GTK_LABEL (widget)),
             r.origin.x, r.origin.y, r.size.width, r.size.height,
             pango_layout_is_ellipsized (gtk_label_get_layout (GTK_LABEL (widget))),
             gtk_widget_has_css_class (widget, "caption"),
             gtk_widget_has_css_class (widget, "dim-label"));
    return;
  }
  for (GtkWidget *w = gtk_widget_get_first_child (widget); w; w = gtk_widget_get_next_sibling (w))
    report_line (page, w);
}

static void
report (GtkWidget *page, GtkWidget *list)
{
  GtkListBoxRow *row;

  for (int i = 0; (row = gtk_list_box_get_row_at_index (GTK_LIST_BOX (list), i)); i++) {
    GtkGrid *grid = GTK_GRID (gtk_list_box_row_get_child (row));
    GtkWidget *line;

    g_print ("contact %s\n", gtk_label_get_label (GTK_LABEL (gtk_grid_get_child_at (grid, 1, 0))));
    for (int n = 1; (line = gtk_grid_get_child_at (grid, 1, n)); n++) {
      GtkActionable *button = GTK_ACTIONABLE (gtk_grid_get_child_at (grid, 2, n));

      g_print ("number\n");
      report_line (page, line);
      g_assert_cmpstr (gtk_actionable_get_action_name (button), ==, "app.dial");
      g_print ("dial %s\n",
               g_variant_get_string (gtk_actionable_get_action_target_value (button), NULL));
    }
  }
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
  g_autoptr (GPtrArray) contacts = g_ptr_array_new_with_free_func (g_object_unref);
  FolksIndividual *contact = NULL;
  GtkWidget *window, *scrolled, *page, *list;
  const char *again = g_getenv ("CONTACTS_AGAIN");

  g_assert_cmpint (argc, >=, 5);
  if (!gtk_init_check ())
    return 77;
  adw_init ();
  adw_style_manager_set_color_scheme (adw_style_manager_get_default (), ADW_COLOR_SCHEME_FORCE_DARK);
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", FALSE,
                "gtk-font-name", "Adwaita Sans 11", NULL);

  list = gtk_list_box_new ();
  gtk_widget_add_css_class (list, "boxed-list");
  for (int i = 3; i < argc; i++) {
    if (g_str_equal (argv[i], "--")) {
      contact = NULL;
    } else if (!contact) {
      contact = g_object_new (folks_individual_get_type (), NULL);
      contact->name = argv[i];
      contact->numbers = new_numbers ();
      g_ptr_array_add (contacts, contact);
    } else {
      add_number (contact->numbers, argv[i]);
    }
  }
  for (guint i = 0; i < contacts->len; i++)
    gtk_list_box_append (GTK_LIST_BOX (list), calls_contacts_row_new (contacts->pdata[i]));

  page = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_add_css_class (page, "background");
  gtk_widget_set_halign (page, GTK_ALIGN_START);
  gtk_widget_set_valign (page, GTK_ALIGN_START);
  gtk_widget_set_size_request (page, atoi (argv[1]), -1);
  gtk_widget_set_margin_top (list, 12);
  gtk_widget_set_margin_bottom (list, 12);
  gtk_widget_set_margin_start (list, 12);
  gtk_widget_set_margin_end (list, 12);
  gtk_box_append (GTK_BOX (page), list);
  /* Its width is the page's, whatever broadwayd's screen has */
  scrolled = gtk_scrolled_window_new ();
  gtk_scrolled_window_set_child (GTK_SCROLLED_WINDOW (scrolled), page);
  window = gtk_window_new ();
  gtk_window_set_child (GTK_WINDOW (window), scrolled);
  gtk_window_set_default_size (GTK_WINDOW (window), 200, 100);
  gtk_window_present (GTK_WINDOW (window));
  settle (page);
  report (page, list);

  if (again) {
    contact = contacts->pdata[0];
    g_object_unref (contact->numbers);
    contact->numbers = new_numbers ();
    add_number (contact->numbers, again);
    g_object_notify (G_OBJECT (contact), "phone-numbers");
    settle (page);
    report (page, list);
  }
  if (!g_str_equal (argv[2], "-"))
    save (page, argv[2]);

  gtk_window_destroy (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE));
  return 0;
}
