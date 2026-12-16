/*
 * Harness for a notification's action buttons (pocketarch-phosh 0161, see
 * test_desktop_phosh_notification_actions.py): notification-content.c and notification-actions.c
 * of the prepared tree with their .ui file and Phosh's stylesheet, in an offscreen window. Only
 * PhoshNotification is a stand-in with the properties the widget reads.
 *
 *   argv: WIDTH ltr|rtl PNG|- LABEL...
 *
 * stdout: "height H" (of the whole notification), then per button
 * "button ROW-Y X WIDTH HEIGHT full|short CLASSES" with the place in the actions' area, whether the
 * label shows in full, and the style classes 0161 sets. Then "again" when laying out once more
 * changed nothing, and "activate ID" for the action of the last button, pressed at the end.
 */
#include <gtk/gtk.h>

#include "notification-content.h"

typedef struct {
  GStrv actions;
} PhoshNotificationPrivate;

G_DEFINE_TYPE_WITH_PRIVATE (PhoshNotification, phosh_notification, G_TYPE_OBJECT)

enum { PROP_0, PROP_SUMMARY, PROP_BODY, PROP_IMAGE, PROP_ACTIONS };

static void
get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  if (id == PROP_SUMMARY)
    g_value_set_string (value, "New message");
  else if (id == PROP_BODY)
    g_value_set_string (value, "Are we still meeting at eight?");
  else if (id == PROP_IMAGE)
    g_value_set_object (value, NULL);
}

static void
phosh_notification_class_init (PhoshNotificationClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->get_property = get_property;
  g_object_class_install_property (object_class, PROP_SUMMARY,
                                   g_param_spec_string ("summary", "", "", NULL, G_PARAM_READABLE));
  g_object_class_install_property (object_class, PROP_BODY,
                                   g_param_spec_string ("body", "", "", NULL, G_PARAM_READABLE));
  g_object_class_install_property (object_class, PROP_IMAGE,
                                   g_param_spec_object ("image", "", "", G_TYPE_ICON,
                                                        G_PARAM_READABLE));
  g_object_class_install_property (object_class, PROP_ACTIONS,
                                   g_param_spec_boxed ("actions", "", "", G_TYPE_STRV,
                                                       G_PARAM_READABLE));
}

static void
phosh_notification_init (PhoshNotification *self)
{
}

GStrv
phosh_notification_get_actions (PhoshNotification *self)
{
  PhoshNotificationPrivate *priv = phosh_notification_get_instance_private (self);

  return priv->actions;
}

GAppInfo *
phosh_notification_get_app_info (PhoshNotification *self)
{
  return NULL;
}

void
phosh_notification_activate (PhoshNotification *self, const char *action)
{
  g_print ("activate %s\n", action);
}

/* PhoshNotificationFrame as far as the stylesheet goes */
typedef GtkEventBox Frame;
typedef GtkEventBoxClass FrameClass;
G_DEFINE_TYPE (Frame, frame, GTK_TYPE_EVENT_BOX)

static void
frame_class_init (FrameClass *klass)
{
  gtk_widget_class_set_css_name (GTK_WIDGET_CLASS (klass), "phosh-notification-frame");
}

static void
frame_init (Frame *self)
{
}

static GtkWidget *
find_actions (GtkWidget *widget)
{
  GtkWidget *found = NULL;
  g_autoptr (GList) children = NULL;

  if (g_strcmp0 (G_OBJECT_TYPE_NAME (widget), "PhoshNotificationActions") == 0)
    return widget;
  if (!GTK_IS_CONTAINER (widget))
    return NULL;
  children = gtk_container_get_children (GTK_CONTAINER (widget));
  for (GList *l = children; l && !found; l = l->next)
    found = find_actions (l->data);
  return found;
}

static void
iterate (void)
{
  while (gtk_events_pending ())
    gtk_main_iteration ();
}

static char *
describe (GtkWidget *actions)
{
  GString *text = g_string_new (NULL);
  g_autoptr (GList) children = gtk_container_get_children (GTK_CONTAINER (actions));

  for (GList *l = children; l; l = l->next) {
    const char *classes[] = { "plinius-bottom-left", "plinius-bottom-right", "plinius-row-end" };
    GtkWidget *label = gtk_bin_get_child (GTK_BIN (l->data));
    GtkStyleContext *context = gtk_widget_get_style_context (l->data);
    GtkAllocation a;
    int x, y;

    gtk_widget_get_allocation (l->data, &a);
    gtk_widget_translate_coordinates (l->data, actions, 0, 0, &x, &y);
    g_string_append_printf (text, "button %d %d %d %d %s", y, x, a.width, a.height,
                            pango_layout_is_ellipsized (gtk_label_get_layout (GTK_LABEL (label)))
                            ? "short" : "full");
    for (guint i = 0; i < G_N_ELEMENTS (classes); i++) {
      if (gtk_style_context_has_class (context, classes[i]))
        g_string_append_printf (text, " %s", classes[i] + strlen ("plinius-"));
    }
    g_string_append_c (text, '\n');
  }

  return g_string_free (text, FALSE);
}

int
main (int argc, char **argv)
{
  g_autoptr (PhoshNotification) notification = NULL;
  g_autoptr (GtkCssProvider) provider = NULL;
  g_autoptr (GStrvBuilder) builder = g_strv_builder_new ();
  g_auto (GStrv) list = NULL;
  g_autofree char *before = NULL, *after = NULL;
  g_autoptr (GList) children = NULL;
  PhoshNotificationPrivate *priv;
  GtkWidget *window, *frame, *box, *list_box, *content, *actions;

  if (!gtk_init_check (&argc, &argv))
    return 77;
  g_assert_cmpint (argc, >=, 4);

  provider = gtk_css_provider_new ();
  gtk_css_provider_load_from_resource (provider, "/mobi/phosh/stylesheet/adwaita-dark.css");
  gtk_style_context_add_provider_for_screen (gdk_screen_get_default (),
                                             GTK_STYLE_PROVIDER (provider),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
  if (g_str_equal (argv[2], "rtl"))
    gtk_widget_set_default_direction (GTK_TEXT_DIR_RTL);

  /* The default action is the body's, it gets no button */
  g_strv_builder_add_many (builder, "default", "Open", NULL);
  for (int i = 4; i < argc; i++) {
    g_autofree char *id = g_strdup_printf ("action-%d", i - 3);

    g_strv_builder_add_many (builder, id, argv[i], NULL);
  }
  list = g_strv_builder_end (builder);

  notification = g_object_new (PHOSH_TYPE_NOTIFICATION, NULL);
  priv = phosh_notification_get_instance_private (notification);
  priv->actions = list;

  content = phosh_notification_content_new (notification, TRUE, NULL);
  /* As in notification-frame.ui: the notification is a row of a list in the container. The
   * stylesheet knows both by the frame around them. */
  list_box = gtk_list_box_new ();
  gtk_list_box_set_selection_mode (GTK_LIST_BOX (list_box), GTK_SELECTION_NONE);
  gtk_container_add (GTK_CONTAINER (list_box), content);
  box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_valign (box, GTK_ALIGN_START);
  gtk_style_context_add_class (gtk_widget_get_style_context (box), "notification-container");
  gtk_container_add (GTK_CONTAINER (box), list_box);
  frame = g_object_new (frame_get_type (), NULL);
  gtk_container_add (GTK_CONTAINER (frame), box);
  window = gtk_offscreen_window_new ();
  gtk_widget_set_size_request (window, atoi (argv[1]), -1);
  gtk_container_add (GTK_CONTAINER (window), frame);
  gtk_widget_show_all (window);
  iterate ();

  actions = find_actions (content);
  g_print ("height %d\n", gtk_widget_get_allocated_height (content));
  before = describe (actions);
  g_print ("%s", before);

  gtk_widget_queue_resize (actions);
  iterate ();
  after = describe (actions);
  g_print ("%s\n", g_str_equal (before, after) ? "again" : "changed");

  if (g_strcmp0 (argv[3], "-") != 0) {
    g_autoptr (GdkPixbuf) shot = gtk_offscreen_window_get_pixbuf (GTK_OFFSCREEN_WINDOW (window));

    gdk_pixbuf_save (shot, argv[3], "png", NULL, NULL);
  }

  children = gtk_container_get_children (GTK_CONTAINER (actions));
  if (children)
    gtk_button_clicked (g_list_last (children)->data);

  gtk_widget_destroy (window);
  return 0;
}
