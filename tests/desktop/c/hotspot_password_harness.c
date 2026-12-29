/*
 * Harness for the hotspot's password of pocketarch-phosh 0190 and pocketarch-gnome-control-center
 * 0136 (see test_desktop_hotspot_password.py): PHOSH_KEY, GCC_KEY and GCC_ROW are the functions of
 * the prepared sources.
 *
 *   harness keys N            N passwords each of Phosh and GNOME Settings, "phosh KEY", "gcc KEY"
 *   harness row MONO [VALUE]  a row of the running hotspot's page: "visible 0|1", "text TEXT" as
 *                             it shows, "family FAMILY" of its font if it has one of its own
 */
#include <pango/pango.h>
#include <stdlib.h>
#include <string.h>

/* The row, as far as the block needs it */
typedef struct {
    char *subtitle;
    gboolean visible;
} AdwActionRow;
typedef AdwActionRow GtkWidget;
#define GTK_WIDGET(row) (row)

static void
adw_action_row_set_subtitle (AdwActionRow *row, const char *subtitle)
{
    row->subtitle = g_strdup (subtitle);
}

static void
gtk_widget_set_visible (GtkWidget *widget, gboolean visible)
{
    widget->visible = visible;
}

#include PHOSH_KEY
#include GCC_KEY
#include GCC_ROW

int
main (int argc, char **argv)
{
    g_assert (argc >= 3);

    if (g_str_equal (argv[1], "keys")) {
        for (int i = atoi (argv[2]); i > 0; i--) {
            g_autofree char *phosh = generate_wpa_key ();
            g_autofree char *gcc = get_random_wpa_key ();

            g_print ("phosh %s\ngcc %s\n", phosh, gcc);
        }
    } else {
        AdwActionRow row = { 0 };
        g_autoptr (PangoAttrList) attrs = NULL;
        g_autoptr (GError) error = NULL;
        g_autofree char *text = NULL;
        PangoAttrIterator *iter;
        PangoAttribute *family;

        set_property_row (&row, argc > 3 ? argv[3] : NULL, atoi (argv[2]));
        if (!pango_parse_markup (row.subtitle, -1, 0, &attrs, &text, NULL, &error))
            g_error ("%s", error->message);
        g_print ("visible %d\ntext %s\n", row.visible, text);
        iter = pango_attr_list_get_iterator (attrs);
        family = pango_attr_iterator_get (iter, PANGO_ATTR_FAMILY);
        if (family)
            g_print ("family %s\n", ((PangoAttrString *) family)->value);
        pango_attr_iterator_destroy (iter);
        g_free (row.subtitle);
    }
    return 0;
}
