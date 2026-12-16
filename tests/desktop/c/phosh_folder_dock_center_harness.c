/*
 * Harness for the folder dock of pocketarch-phosh (app-grid.ui's folder_dock_revealer, cut out of the
 * prepared tree, see test_desktop_phosh_folders_below_cards.py): the real widgets in an offscreen
 * window, with buttons of a fixed size in place of the folders.
 *
 *   argv: UI-FILE WIDTH FOLDERS FOLDER-WIDTH [PNG]
 *
 * stdout: "row LEFT RIGHT" (free room left and right of the folders in the window; negative: they
 * reach beyond it) and "scrolls 0|1".
 */
#include <gtk/gtk.h>

int
main (int argc, char **argv)
{
  g_autoptr (GtkBuilder) builder = NULL;
  GtkWidget *window, *revealer, *dock, *scrolled, *first = NULL, *last = NULL;
  GtkAdjustment *adjustment;
  int width, folders, folder_width, left, right;

  if (!gtk_init_check (&argc, &argv))
    return 77;
  g_assert_cmpint (argc, >=, 5);
  width = atoi (argv[2]);
  folders = atoi (argv[3]);
  folder_width = atoi (argv[4]);

  builder = gtk_builder_new_from_file (argv[1]);
  revealer = GTK_WIDGET (gtk_builder_get_object (builder, "folder_dock_revealer"));
  dock = GTK_WIDGET (gtk_builder_get_object (builder, "folder_dock"));
  gtk_revealer_set_transition_type (GTK_REVEALER (revealer), GTK_REVEALER_TRANSITION_TYPE_NONE);
  gtk_revealer_set_reveal_child (GTK_REVEALER (revealer), TRUE);

  for (int i = 0; i < folders; i++) {
    GtkWidget *folder = gtk_button_new_with_label ("F");

    gtk_widget_set_size_request (folder, folder_width, 64);
    gtk_container_add (GTK_CONTAINER (dock), folder);
    last = folder;
    if (first == NULL)
      first = folder;
  }

  window = gtk_offscreen_window_new ();
  gtk_widget_set_size_request (window, width, -1);
  gtk_container_add (GTK_CONTAINER (window), revealer);
  gtk_widget_show_all (window);
  while (gtk_events_pending ())
    gtk_main_iteration ();

  gtk_widget_translate_coordinates (first, window, 0, 0, &left, NULL);
  gtk_widget_translate_coordinates (last, window, gtk_widget_get_allocated_width (last), 0,
                                    &right, NULL);
  scrolled = gtk_widget_get_ancestor (dock, GTK_TYPE_SCROLLED_WINDOW);
  adjustment = gtk_scrolled_window_get_hadjustment (GTK_SCROLLED_WINDOW (scrolled));
  g_print ("row %d %d\n", left, width - right);
  g_print ("scrolls %d\n",
           gtk_adjustment_get_upper (adjustment) > gtk_adjustment_get_page_size (adjustment));

  if (argc > 5) {
    g_autoptr (GdkPixbuf) shot = gtk_offscreen_window_get_pixbuf (GTK_OFFSCREEN_WINDOW (window));

    gdk_pixbuf_save (shot, argv[5], "png", NULL, NULL);
  }
  gtk_widget_destroy (window);
  return 0;
}
