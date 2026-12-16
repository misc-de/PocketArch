/*
 * Harness for pocketarch-phosh 0152: with the cards of the running apps below the app grid the
 * overview puts the folder dock below the cards. Taken as they are built:
 *   - the blocks "Plinius dock box" and "Plinius drag canvas" of app-grid.c from the patch
 *     (FOLDERS_DOCK_BOX_SOURCE, FOLDERS_DRAG_CANVAS_SOURCE),
 *   - plinius_lay_out_bottom () of overview.c with its constants from the prepared tree
 *     (FOLDERS_LAY_OUT_SOURCE),
 * on real GTK widgets in an offscreen window (GDK_BACKEND=broadway; exit 77 without a display).
 *
 * The overview is a vertical box: the grid (margin-top 10, a box with "home": the scrolled
 * window's stand-in of 300 and the dock, a revealer without transition whose folders are 60
 * high), then the cards (a drawing area). The app grid's own functions the blocks call
 * (reveal_folder_dock (), plinius_drag_clear (), on_plinius_drag_draw ()) are stand-ins here that
 * say they ran.
 *
 *   stdin "folders 0|1"             whether the dock has folders (the stand-in reveal_folder_dock ())
 *   stdin "dock overview|home"      phosh_app_grid_set_plinius_dock_box (overview or NULL)
 *   stdin "where"                   "where PARENT INDEX canvas CANVAS grid-draw N overview-draw N"
 *   stdin "shown"                   "shown 0|1 HEIGHT" of phosh_app_grid_get_plinius_dock_shown ()
 *   stdin "drag X Y DX DY W H"      a dragged icon W×H, the finger at X,Y of the grid, its corner
 *   stdin "target dock|scroller|none"  the lit drop target
 *   stdin "nodrag"                  the drag ends (no icon)
 *   stdin "queue"                   plinius_drag_queue_draw (): "drawn X Y W H" and
 *                                   "update X Y W H ..." the rectangles of the window's update area
 *   stdin "layout HEIGHT TOP_BAR BAND"  plinius_lay_out_bottom () for an overview HEIGHT high:
 *                                   "cards MARGIN-TOP MARGIN-BOTTOM HEIGHT-REQUEST"
 *   stdin "quit"                    ends it
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include <gtk/gtk.h>
#include <math.h>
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

/* The app grid: any widget, its private part one struct */
typedef GtkWidget PhoshAppGrid;
#define PHOSH_APP_GRID(o) ((PhoshAppGrid *) (o))
#define PHOSH_IS_APP_GRID(o) GTK_IS_WIDGET (o)

typedef struct {
  GtkWidget       *folder_dock_revealer;
  GtkWidget       *folder_dock_home;
  GtkWidget       *folder_dock_box;
  GtkWidget       *drag_btn;
  cairo_surface_t *drag_icon;
  int              drag_icon_width;
  int              drag_icon_height;
  double           drag_x;
  double           drag_y;
  double           drag_dx;
  double           drag_dy;
  GtkWidget       *drop_target;
  GtkWidget       *drag_canvas;
  GdkRectangle     drag_drawn;
} PhoshAppGridPrivate;

static PhoshAppGridPrivate grid_priv;
#define phosh_app_grid_get_instance_private(s) (&grid_priv)

static gboolean has_folders;

static void
reveal_folder_dock (PhoshAppGrid *self)
{
  say ("reveal %d", has_folders);
  gtk_revealer_set_reveal_child (GTK_REVEALER (grid_priv.folder_dock_revealer), has_folders);
}

static void
plinius_drag_clear (PhoshAppGrid *self)
{
  say ("drag-clear");
}

static gboolean
on_plinius_drag_draw (GtkWidget *widget, cairo_t *cr, gpointer data)
{
  return GDK_EVENT_PROPAGATE;
}

#include FOLDERS_DRAG_CANVAS_SOURCE
#include FOLDERS_DOCK_BOX_SOURCE

/* The overview */
typedef GtkWidget PhoshOverview;

typedef struct {
  GtkWidget *carousel_running_activities;
  GtkWidget *app_grid;
  gboolean   plinius_bottom;
} PhoshOverviewPrivate;

static PhoshOverviewPrivate overview_priv;
#define phosh_overview_get_instance_private(s) (&overview_priv)

static int top_bar_height;

static gpointer phosh_shell_get_default (void) { return NULL; }

static void
phosh_shell_get_usable_area (gpointer shell, int *x, int *y, int *width, int *height)
{
  if (y)
    *y = top_bar_height;
}

#include FOLDERS_LAY_OUT_SOURCE

static GtkWidget *window, *overview, *grid, *home, *scroller, *dock, *cards;

static const char *
name_of (GtkWidget *w)
{
  if (w == overview)
    return "overview";
  if (w == grid)
    return "grid";
  if (w == home)
    return "home";
  return w ? "other" : "none";
}

/* How many of the grid's drag drawings are connected to the draw signal of @w */
static guint
draw_handlers (GtkWidget *w)
{
  guint n = 0;
  gulong *ids;
  guint count;

  /* g_signal_handler_find () gives the first only: count them by blocking each found one */
  ids = g_new0 (gulong, 8);
  for (count = 0; count < 8; count++) {
    ids[count] = g_signal_handler_find (w, G_SIGNAL_MATCH_ID | G_SIGNAL_MATCH_FUNC |
                                        G_SIGNAL_MATCH_DATA | G_SIGNAL_MATCH_UNBLOCKED,
                                        g_signal_lookup ("draw", GTK_TYPE_WIDGET), 0, NULL,
                                        on_plinius_drag_draw, grid);
    if (ids[count] == 0)
      break;
    g_signal_handler_block (w, ids[count]);
    n++;
  }
  for (guint i = 0; i < count; i++)
    g_signal_handler_unblock (w, ids[i]);
  g_free (ids);

  return n;
}

static gboolean
on_settled (gpointer data)
{
  *(gboolean *) data = TRUE;
  return G_SOURCE_REMOVE;
}

/* Layout and drawing run on the frame clock: a few frames' time for them to happen */
static void
settle (void)
{
  gboolean settled = FALSE;

  g_timeout_add (100, on_settled, &settled);
  while (!settled)
    g_main_context_iteration (NULL, TRUE);
}

static void
build (void)
{
  GtkWidget *folders;

  window = gtk_offscreen_window_new ();
  gtk_window_set_default_size (GTK_WINDOW (window), 400, 800);
  overview = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  grid = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_margin_top (grid, 10);
  gtk_widget_set_vexpand (grid, TRUE);
  home = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  scroller = gtk_drawing_area_new ();
  gtk_widget_set_size_request (scroller, -1, 300);
  gtk_widget_set_vexpand (scroller, TRUE);
  dock = gtk_revealer_new ();
  gtk_revealer_set_transition_type (GTK_REVEALER (dock), GTK_REVEALER_TRANSITION_TYPE_NONE);
  folders = gtk_drawing_area_new ();
  gtk_widget_set_size_request (folders, 300, 60);
  gtk_container_add (GTK_CONTAINER (dock), folders);
  cards = gtk_drawing_area_new ();
  gtk_widget_set_size_request (cards, -1, 100);

  gtk_container_add (GTK_CONTAINER (home), scroller);
  gtk_container_add (GTK_CONTAINER (home), dock);
  gtk_container_add (GTK_CONTAINER (grid), home);
  gtk_container_add (GTK_CONTAINER (overview), grid);
  gtk_container_add (GTK_CONTAINER (overview), cards);
  gtk_container_add (GTK_CONTAINER (window), overview);
  gtk_widget_show_all (window);

  /* As phosh_app_grid_init () sets them */
  grid_priv.folder_dock_revealer = dock;
  grid_priv.folder_dock_home = gtk_widget_get_parent (dock);
  grid_priv.drag_canvas = grid;
  g_signal_connect_after (grid, "draw", G_CALLBACK (on_plinius_drag_draw), grid);

  overview_priv.carousel_running_activities = cards;
  overview_priv.app_grid = grid;
  overview_priv.plinius_bottom = TRUE;
  settle ();
}

static void
where (void)
{
  GtkWidget *parent = gtk_widget_get_parent (dock);
  g_autoptr (GList) children = gtk_container_get_children (GTK_CONTAINER (parent));

  say ("where %s %d canvas %s grid-draw %u overview-draw %u", name_of (parent),
       g_list_index (children, dock), name_of (grid_priv.drag_canvas), draw_handlers (grid),
       draw_handlers (overview));
}

static void
queue (void)
{
  GdkWindow *gdk_window = gtk_widget_get_window (window);
  cairo_region_t *update;
  GString *line = g_string_new ("update");

  /* What showing and sizing left to draw first */
  settle ();
  update = gdk_window_get_update_area (gdk_window);
  g_clear_pointer (&update, cairo_region_destroy);

  plinius_drag_queue_draw (grid);
  say ("drawn %d %d %d %d", grid_priv.drag_drawn.x, grid_priv.drag_drawn.y,
       grid_priv.drag_drawn.width, grid_priv.drag_drawn.height);

  update = gdk_window_get_update_area (gdk_window);
  for (int i = 0; update && i < cairo_region_num_rectangles (update); i++) {
    cairo_rectangle_int_t r;

    cairo_region_get_rectangle (update, i, &r);
    g_string_append_printf (line, " %d,%d,%d,%d", r.x, r.y, r.width, r.height);
  }
  g_clear_pointer (&update, cairo_region_destroy);
  say ("%s", line->str);
  g_string_free (line, TRUE);
}

int
main (int argc, char **argv)
{
  char buf[256];

  if (!gtk_init_check (&argc, &argv))
    return 77;
  build ();
  say ("ready");

  while (fgets (buf, sizeof buf, stdin)) {
    int a, b, c, d, e, f;
    char word[32];

    buf[strcspn (buf, "\n")] = 0;
    if (strcmp (buf, "quit") == 0)
      break;
    if (sscanf (buf, "folders %d", &a) == 1) {
      has_folders = a;
    } else if (strcmp (buf, "dock overview") == 0) {
      phosh_app_grid_set_plinius_dock_box (grid, GTK_BOX (overview));
      settle ();
    } else if (strcmp (buf, "dock home") == 0) {
      phosh_app_grid_set_plinius_dock_box (grid, NULL);
      settle ();
    } else if (strcmp (buf, "where") == 0) {
      where ();
    } else if (strcmp (buf, "shown") == 0) {
      int height = -1;
      gboolean shown = phosh_app_grid_get_plinius_dock_shown (grid, &height);

      say ("shown %d %d", shown, height);
    } else if (sscanf (buf, "drag %d %d %d %d %d %d", &a, &b, &c, &d, &e, &f) == 6) {
      g_clear_pointer (&grid_priv.drag_icon, cairo_surface_destroy);
      grid_priv.drag_icon = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, e, f);
      grid_priv.drag_x = a;
      grid_priv.drag_y = b;
      grid_priv.drag_dx = c;
      grid_priv.drag_dy = d;
      grid_priv.drag_icon_width = e;
      grid_priv.drag_icon_height = f;
    } else if (sscanf (buf, "target %31s", word) == 1) {
      grid_priv.drop_target = strcmp (word, "dock") == 0 ? dock :
        strcmp (word, "scroller") == 0 ? scroller : NULL;
    } else if (strcmp (buf, "nodrag") == 0) {
      g_clear_pointer (&grid_priv.drag_icon, cairo_surface_destroy);
      grid_priv.drop_target = NULL;
    } else if (strcmp (buf, "queue") == 0) {
      queue ();
    } else if (sscanf (buf, "layout %d %d %d", &a, &b, &c) == 3) {
      GtkAllocation alloc = { 0, 0, 400, a };
      int request;

      top_bar_height = b;
      plinius_lay_out_bottom (overview, &alloc, c);
      gtk_widget_get_size_request (cards, NULL, &request);
      say ("cards %d %d %d", gtk_widget_get_margin_top (cards),
           gtk_widget_get_margin_bottom (cards), request);
    } else {
      say ("unknown %s", buf);
      return 1;
    }
    say ("done");
  }

  say ("exit");
  return 0;
}
