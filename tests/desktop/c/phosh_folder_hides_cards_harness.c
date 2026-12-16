/*
 * Harness for pocketarch-phosh 0155: an open folder hides the cards of the running apps. Taken as
 * they are built:
 *   - the block "Plinius folder open" of app-grid.c from the patch (FOLDER_OPEN_SOURCE):
 *     phosh_app_grid_get_plinius_folder_open () and plinius_notify_folder_open (),
 *   - plinius_update_cards_visible () and set_has_activities () of overview.c from the prepared
 *     tree (CARDS_VISIBLE_SOURCE),
 * on real widgets (GDK_BACKEND=broadway; exit 77 without a display): the app grid's HdyDeck with
 * the pages "main_grid" and "folder_page", the overview's HdyCarousel of cards. The app grid and
 * the overview are GObjects of their own here with just the property they notify; the deck's and
 * the grid's signals are connected as app-grid.c and overview.c connect them.
 *
 *   stdin "apps N"            the carousel gets N cards, then set_has_activities ()
 *   stdin "folder open|close" the deck shows the folder's page or the grid
 *   stdin "state"             "cards VISIBLE open OPEN notified N has N"
 *   stdin "quit"              ends it
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include <gtk/gtk.h>
#include <handy.h>
#include <stdio.h>
#include <string.h>

static void
say (const char *format, ...)
{
  va_list args;

  va_start (args, format);
  vprintf (format, args);
  va_end (args);
  printf ("\n");
  fflush (stdout);
}

/* The app grid: a GObject with the property the block notifies, its private part one struct */
typedef struct { GObject parent; } PhoshAppGrid;
typedef struct { GObjectClass parent_class; } PhoshAppGridClass;
G_DEFINE_TYPE (PhoshAppGrid, phosh_app_grid, G_TYPE_OBJECT)
#define PHOSH_APP_GRID(o) ((PhoshAppGrid *) (o))
#define PHOSH_IS_APP_GRID(o) G_TYPE_CHECK_INSTANCE_TYPE ((o), phosh_app_grid_get_type ())

enum { PROP_0, PROP_PLINIUS_FOLDER_OPEN, PROP_LAST_PROP };
static GParamSpec *props[PROP_LAST_PROP];

typedef struct {
  GtkWidget *deck;
  gboolean   plinius_folder_open;
} PhoshAppGridPrivate;

static PhoshAppGridPrivate grid_priv;
#define phosh_app_grid_get_instance_private(s) (&grid_priv)

static void phosh_app_grid_init (PhoshAppGrid *self) {}

static gboolean phosh_app_grid_get_plinius_folder_open (PhoshAppGrid *self);

static void
grid_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_boolean (value, phosh_app_grid_get_plinius_folder_open (PHOSH_APP_GRID (object)));
}

static void
phosh_app_grid_class_init (PhoshAppGridClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = grid_get_property;
  props[PROP_PLINIUS_FOLDER_OPEN] =
    g_param_spec_boolean ("plinius-folder-open", "", "", FALSE,
                          G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY | G_PARAM_STATIC_STRINGS);
  g_object_class_install_properties (G_OBJECT_CLASS (klass), PROP_LAST_PROP, props);
}

#include FOLDER_OPEN_SOURCE

/* The overview: a GObject with has-activities */
typedef struct { GObject parent; } PhoshOverview;
typedef struct { GObjectClass parent_class; } PhoshOverviewClass;
G_DEFINE_TYPE (PhoshOverview, phosh_overview, G_TYPE_OBJECT)

enum { PROP_OVERVIEW_0, PROP_HAS_ACTIVITIES, LAST_PROP };
static GParamSpec *overview_props[LAST_PROP];

typedef struct {
  HdyCarousel *carousel_running_activities;
  GtkWidget   *app_grid;
  int          has_activities;
} PhoshOverviewPrivate;

static PhoshOverviewPrivate overview_priv;
#define phosh_overview_get_instance_private(s) (&overview_priv)

static void phosh_overview_init (PhoshOverview *self) {}

static void
overview_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_boolean (value, overview_priv.has_activities == TRUE);
}

static void
phosh_overview_class_init (PhoshOverviewClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = overview_get_property;
  overview_props[PROP_HAS_ACTIVITIES] =
    g_param_spec_boolean ("has-activities", "", "", FALSE,
                          G_PARAM_READABLE | G_PARAM_EXPLICIT_NOTIFY | G_PARAM_STATIC_STRINGS);
  g_object_class_install_properties (G_OBJECT_CLASS (klass), LAST_PROP, overview_props);
}

#define props overview_props
#include CARDS_VISIBLE_SOURCE
#undef props

static PhoshOverview *overview;
static PhoshAppGrid *grid;
static GtkWidget *window;
static int notified;

static void
settle (void)
{
  while (gtk_events_pending ())
    gtk_main_iteration ();
}

static void
on_notified (void)
{
  notified++;
}

static void
build (void)
{
  GtkWidget *box, *page;

  window = gtk_offscreen_window_new ();
  box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_container_add (GTK_CONTAINER (window), box);

  grid = g_object_new (phosh_app_grid_get_type (), NULL);
  grid_priv.deck = hdy_deck_new ();
  page = gtk_label_new ("grid");
  gtk_container_add_with_properties (GTK_CONTAINER (grid_priv.deck), page, "name", "main_grid", NULL);
  page = gtk_label_new ("folder");
  gtk_container_add_with_properties (GTK_CONTAINER (grid_priv.deck), page, "name", "folder_page",
                                     NULL);
  gtk_container_add (GTK_CONTAINER (box), grid_priv.deck);
  /* As phosh_app_grid_init () */
  g_signal_connect_object (grid_priv.deck, "notify::visible-child",
                           G_CALLBACK (plinius_notify_folder_open), grid, G_CONNECT_SWAPPED);
  g_signal_connect (grid, "notify::plinius-folder-open", G_CALLBACK (on_notified), NULL);

  overview = g_object_new (phosh_overview_get_type (), NULL);
  overview_priv.has_activities = -1;
  overview_priv.app_grid = (GtkWidget *) grid;
  overview_priv.carousel_running_activities = HDY_CAROUSEL (hdy_carousel_new ());
  gtk_container_add (GTK_CONTAINER (box), GTK_WIDGET (overview_priv.carousel_running_activities));
  /* As phosh_overview_init () */
  g_signal_connect_object (overview_priv.app_grid, "notify::plinius-folder-open",
                           G_CALLBACK (plinius_update_cards_visible), overview, G_CONNECT_SWAPPED);

  gtk_widget_show_all (window);
  set_has_activities (overview);
  settle ();
}

static void
set_apps (int n)
{
  g_autoptr (GList) pages =
    gtk_container_get_children (GTK_CONTAINER (overview_priv.carousel_running_activities));

  for (GList *l = pages; l; l = l->next)
    gtk_widget_destroy (l->data);
  for (int i = 0; i < n; i++) {
    GtkWidget *card = gtk_label_new ("card");

    gtk_widget_show (card);
    hdy_carousel_insert (overview_priv.carousel_running_activities, card, -1);
  }
  set_has_activities (overview);
}

int
main (int argc, char **argv)
{
  char buf[256];

  if (!gtk_init_check (&argc, &argv))
    return 77;
  hdy_init ();
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", FALSE, NULL);
  build ();
  say ("ready");

  while (fgets (buf, sizeof buf, stdin)) {
    int n;

    buf[strcspn (buf, "\n")] = 0;
    if (strcmp (buf, "quit") == 0)
      break;
    if (sscanf (buf, "apps %d", &n) == 1) {
      set_apps (n);
    } else if (strcmp (buf, "folder open") == 0) {
      hdy_deck_set_visible_child_name (HDY_DECK (grid_priv.deck), "folder_page");
    } else if (strcmp (buf, "folder close") == 0) {
      hdy_deck_set_visible_child_name (HDY_DECK (grid_priv.deck), "main_grid");
    } else if (strcmp (buf, "state") == 0) {
      say ("cards %d open %d notified %d has %d",
           gtk_widget_get_visible (GTK_WIDGET (overview_priv.carousel_running_activities)),
           phosh_app_grid_get_plinius_folder_open (grid), notified, overview_priv.has_activities);
    } else {
      say ("unknown %s", buf);
    }
    settle ();
    say ("done");
  }

  gtk_widget_destroy (window);
  g_object_unref (overview);
  g_object_unref (grid);
  say ("exit");
  return 0;
}
