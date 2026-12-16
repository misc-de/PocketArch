/*
 * Harness for pocketarch-phosh 0163: apps, folders and the cards of the running apps wobble when the
 * phone is shaken. Taken as they are built, from the prepared tree:
 *   - src/plinius-shake.c, src/plinius-swing.c, src/app-grid-base-button.c with its template, and
 *     what that needs (linked),
 *   - the blocks "Plinius wobble" of app-grid.c and overview.c (GRID_SOURCE, OVERVIEW_SOURCE),
 * on real widgets (GDK_BACKEND=broadway; exit 77 without a display) and on a private system bus
 * (DBUS_SYSTEM_BUS_ADDRESS), where this program is sensor-proxy-bridge as well. The shell, the app
 * grid and the overview are stand-ins with what the blocks use of them.
 *
 * Where things are drawn is read from the pixels: the first app is red, the first folder green, the
 * card blue, each a square, and the window is drawn into an image after every sample.
 *
 *   stdin "setting on|off"         org.plinius.display overview-shake
 *   stdin "state WORD..."          the shell's state: overview, locked, blanked
 *   stdin "bridge on|off|refuse"   sensor-proxy-bridge comes, goes, or has no motion sensor
 *   stdin "transform N"            how the screen is turned
 *   stdin "animations on|off"      gtk-enable-animations
 *   stdin "drag on|off"            an app is dragged
 *   stdin "hold on|off"            a card is held
 *   stdin "shake X Y A HZ MS"      the phone swings along (X, Y) with A m/s² at its peak
 *   stdin "knock A"                three samples of A m/s²
 *   stdin "quiet MS"               samples of a phone held still
 *   stdin "silent MS"              no samples at all
 *                                  these answer "app X Y folder X Y card X Y others N", the
 *                                  farthest each was from its place, in hundredths of a px, and
 *                                  how often two apps were not at the same distance from theirs
 *   stdin "info"                   "claims N releases N ticking N pictures N"
 *   stdin "quit"
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include "app-grid-base-button.h"
#include "plinius-shake.h"
#include "plinius-swing.h"

#include <gtk/gtk.h>
#include <handy.h>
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

/* --- The shell --- */
typedef enum {
  PHOSH_STATE_BLANKED = 1 << 1,
  PHOSH_STATE_LOCKED = 1 << 2,
  PHOSH_STATE_OVERVIEW = 1 << 4,
} PhoshShellStateFlags;

typedef struct { GObject parent; } PhoshShell;
typedef struct { GObjectClass parent_class; } PhoshShellClass;
G_DEFINE_TYPE (PhoshShell, phosh_shell, G_TYPE_OBJECT)

static PhoshShellStateFlags shell_state;
static PhoshShell *shell;

static void
shell_get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_int (value, shell_state);
}

static void
phosh_shell_class_init (PhoshShellClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = shell_get_property;
  g_object_class_install_property (G_OBJECT_CLASS (klass), 1,
                                   g_param_spec_int ("shell-state", "", "", 0, G_MAXINT, 0, G_PARAM_READABLE));
}

static void phosh_shell_init (PhoshShell *self) {}
static PhoshShell *phosh_shell_get_default (void) { return shell; }
static PhoshShellStateFlags phosh_shell_get_state (PhoshShell *self) { return shell_state; }

typedef int PhoshMonitor;
static int transform;
static PhoshMonitor *phosh_shell_get_builtin_monitor (PhoshShell *self) { return &transform; }
static guint phosh_monitor_get_transform (PhoshMonitor *monitor) { return *monitor; }

/* --- The app grid --- */
#define MAKE_BUTTON(Name, name)                                                                     \
  typedef struct { PhoshAppGridBaseButton parent; } Name;                                           \
  typedef struct { PhoshAppGridBaseButtonClass parent_class; } Name##Class;                         \
  G_DEFINE_TYPE (Name, name, PHOSH_TYPE_APP_GRID_BASE_BUTTON)                                        \
  static void name##_class_init (Name##Class *klass) {}                                             \
  static void name##_init (Name *self) {}

MAKE_BUTTON (AppButton, app_button)
MAKE_BUTTON (FolderButton, folder_button)
#define PHOSH_IS_APP_GRID_FOLDER_BUTTON(o) G_TYPE_CHECK_INSTANCE_TYPE ((o), folder_button_get_type ())

typedef struct { GtkBox parent; } PhoshAppGrid;
typedef struct { GtkBoxClass parent_class; } PhoshAppGridClass;
G_DEFINE_TYPE (PhoshAppGrid, phosh_app_grid, GTK_TYPE_BOX)
#define PHOSH_APP_GRID(o) ((PhoshAppGrid *) (o))
#define PHOSH_IS_APP_GRID(o) G_TYPE_CHECK_INSTANCE_TYPE ((o), phosh_app_grid_get_type ())

typedef struct { GtkWidget *favs, *apps, *folder_apps, *folder_dock, *drag_btn; } PhoshAppGridPrivate;
static PhoshAppGridPrivate grid_priv;
#define phosh_app_grid_get_instance_private(s) (&grid_priv)
static void phosh_app_grid_class_init (PhoshAppGridClass *klass) {}
static void phosh_app_grid_init (PhoshAppGrid *self) {}

gboolean phosh_app_grid_plinius_wobble (PhoshAppGrid *self, double x, double y, double seconds);
gboolean phosh_app_grid_get_plinius_dragging (PhoshAppGrid *self);
#include GRID_SOURCE

/* --- The overview --- */
typedef struct { GtkBox parent; } PhoshOverview;
typedef struct { GtkBoxClass parent_class; } PhoshOverviewClass;
G_DEFINE_TYPE (PhoshOverview, phosh_overview, GTK_TYPE_BOX)
#define PHOSH_OVERVIEW(o) ((PhoshOverview *) (o))

typedef struct {
  HdyCarousel        *carousel_running_activities;
  GtkWidget          *app_grid;
  GSettings          *plinius_settings;
  GtkWidget          *plinius_moving;
  PhoshPliniusShake  *plinius_shake;
  guint               plinius_wobble_id;
  gint64              plinius_wobble_us;
  PhoshPliniusSwing   plinius_cards;
  gboolean            plinius_cards_swinging;
} PhoshOverviewPrivate;
static PhoshOverviewPrivate overview_priv;
#define phosh_overview_get_instance_private(s) (&overview_priv)
static void phosh_overview_class_init (PhoshOverviewClass *klass) {}
static void phosh_overview_init (PhoshOverview *self) {}

#include OVERVIEW_SOURCE

/* --- sensor-proxy-bridge --- */
static const char bridge_xml[] =
  "<node><interface name='org.plinius.SensorProxyBridge.Gravity'>"
  "<method name='ClaimMotion'/><method name='ReleaseMotion'/>"
  "<signal name='Motion'><arg type='d'/><arg type='d'/><arg type='d'/></signal></interface></node>";
static GDBusConnection *bridge;
static gboolean bridge_refuses;
static int claims, releases;

static void
on_bridge_call (GDBusConnection *bus, const char *sender, const char *path, const char *iface,
                const char *method, GVariant *params, GDBusMethodInvocation *call, gpointer data)
{
  if (strcmp (method, "ClaimMotion") == 0)
    claims++;
  else
    releases++;
  if (bridge_refuses)
    g_dbus_method_invocation_return_dbus_error (call, "org.plinius.Error", "no such sensor");
  else
    g_dbus_method_invocation_return_value (call, NULL);
}

static const GDBusInterfaceVTable bridge_vtable = { on_bridge_call, NULL, NULL };

static void
run_ms (int ms)
{
  gint64 end = g_get_monotonic_time () + ms * 1000;

  while (g_get_monotonic_time () < end) {
    while (g_main_context_iteration (NULL, FALSE));
    g_usleep (500);
  }
}

static void
set_bridge (gboolean on)
{
  g_autoptr (GError) err = NULL;

  if (bridge) {
    g_dbus_connection_close_sync (bridge, NULL, NULL);
    g_clear_object (&bridge);
  }
  if (on) {
    g_autoptr (GDBusNodeInfo) node = g_dbus_node_info_new_for_xml (bridge_xml, NULL);

    bridge = g_dbus_connection_new_for_address_sync (g_getenv ("DBUS_SYSTEM_BUS_ADDRESS"),
                                                     G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT |
                                                     G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION,
                                                     NULL, NULL, &err);
    g_assert_no_error (err);
    g_dbus_connection_register_object (bridge, "/net/hadess/SensorProxy/Gravity", node->interfaces[0],
                                       &bridge_vtable, NULL, NULL, &err);
    g_assert_no_error (err);
    g_bus_own_name_on_connection (bridge, "net.hadess.SensorProxy", 0, NULL, NULL, NULL, NULL);
  }
  run_ms (100);
}

static void
sample (double x, double y, double z)
{
  if (bridge)
    g_dbus_connection_emit_signal (bridge, NULL, "/net/hadess/SensorProxy/Gravity",
                                   "org.plinius.SensorProxyBridge.Gravity", "Motion",
                                   g_variant_new ("(ddd)", x, y, z), NULL);
}

/* --- What shows --- */
enum { APP, FOLDER, CARD, SECOND, N_THINGS };
static const guint32 colors[N_THINGS] = { 0xff0000, 0x00ff00, 0x0000ff, 0xffff00 };
static GtkWidget *window;
static PhoshOverview *overview;
static double place[N_THINGS][2];

static gboolean
on_square (GtkWidget *widget, cairo_t *cr, gpointer data)
{
  guint32 c = GPOINTER_TO_UINT (data);

  cairo_set_source_rgb (cr, (c >> 16) / 255, (c >> 8 & 255) / 255, (c & 255) / 255);
  cairo_paint (cr);
  return TRUE;
}

static GtkWidget *
square (guint32 color, int size)
{
  GtkWidget *area = gtk_drawing_area_new ();

  gtk_widget_set_size_request (area, size, size);
  gtk_widget_set_halign (area, GTK_ALIGN_CENTER);
  gtk_widget_set_valign (area, GTK_ALIGN_CENTER);
  g_signal_connect (area, "draw", G_CALLBACK (on_square), GUINT_TO_POINTER (color));
  gtk_widget_show (area);
  return area;
}

static cairo_surface_t *
draw_window (void)
{
  cairo_surface_t *image;
  cairo_t *cr;

  image = cairo_image_surface_create (CAIRO_FORMAT_RGB24, gtk_widget_get_allocated_width (window),
                                      gtk_widget_get_allocated_height (window));
  cr = cairo_create (image);
  gtk_widget_draw (window, cr);
  cairo_destroy (cr);
  cairo_surface_flush (image);
  return image;
}

/* The middle of each thing's pixels, the edges by how much of the colour they have */
static void
find (double at[N_THINGS][2])
{
  cairo_surface_t *image = draw_window ();
  int width = cairo_image_surface_get_width (image), height = cairo_image_surface_get_height (image);
  int stride = cairo_image_surface_get_stride (image);
  const guint8 *data = cairo_image_surface_get_data (image);
  double sum[N_THINGS][3] = { 0 };

  for (int y = 0; y < height; y++) {
    const guint32 *row = (const guint32 *) (data + y * stride);

    for (int x = 0; x < width; x++) {
      int r = row[x] >> 16 & 255, g = row[x] >> 8 & 255, b = row[x] & 255;
      int max = MAX (r, MAX (g, b));
      int what;

      if (max < 64)
        continue;
      if (b > 2 * r && b > 2 * g)
        what = CARD;
      else if (r > 2 * g && r > 2 * b)
        what = APP;
      else if (g > 2 * r && g > 2 * b)
        what = FOLDER;
      else if (r > 2 * b && g > 2 * b)
        what = SECOND;
      else
        continue;
      sum[what][0] += x * max;
      sum[what][1] += y * max;
      sum[what][2] += max;
    }
  }
  for (int i = 0; i < N_THINGS; i++) {
    at[i][0] = sum[i][2] ? sum[i][0] / sum[i][2] : NAN;
    at[i][1] = sum[i][2] ? sum[i][1] / sum[i][2] : NAN;
  }
  cairo_surface_destroy (image);
}

static double farthest[N_THINGS][2];
static int apart;

static void
watch (void)
{
  double at[N_THINGS][2];

  find (at);
  for (int i = 0; i < N_THINGS; i++)
    for (int j = 0; j < 2; j++)
      if (fabs (at[i][j] - place[i][j]) > fabs (farthest[i][j]))
        farthest[i][j] = at[i][j] - place[i][j];
  if (fabs ((at[APP][0] - place[APP][0]) - (at[SECOND][0] - place[SECOND][0])) > 0.3)
    apart++;
}

static void
moved (void)
{
  say ("app %.0f %.0f folder %.0f %.0f card %.0f %.0f others %d", 100 * farthest[APP][0],
       100 * farthest[APP][1], 100 * farthest[FOLDER][0], 100 * farthest[FOLDER][1],
       100 * farthest[CARD][0], 100 * farthest[CARD][1], apart);
}

static void
shake (double x, double y, double a, double hz, int ms, gboolean silent)
{
  gint64 start = g_get_monotonic_time ();

  memset (farthest, 0, sizeof farthest);
  apart = 0;
  for (int t = 0; t < ms; t += 20) {
    double now = a * sin (2 * G_PI * hz * t / 1000.0);

    if (!silent)
      sample (x * now, y * now, 0);
    while (g_get_monotonic_time () < start + (t + 20) * 1000) {
      while (g_main_context_iteration (NULL, FALSE));
      g_usleep (500);
    }
    watch ();
  }
}

static GtkWidget *
flowbox (GtkWidget *box)
{
  GtkWidget *flow = gtk_flow_box_new ();

  g_object_set (flow, "homogeneous", TRUE, "selection-mode", GTK_SELECTION_NONE,
                "min-children-per-line", 4, "max-children-per-line", 4, "margin", 6, NULL);
  gtk_container_add (GTK_CONTAINER (box), flow);
  return flow;
}

static void
add_button (GtkWidget *flow, GType type, const char *label, guint32 color)
{
  GtkWidget *button = g_object_new (type, "label", label, NULL);

  phosh_app_grid_base_button_set_child (PHOSH_APP_GRID_BASE_BUTTON (button), square (color, 64));
  gtk_widget_show (button);
  gtk_container_add (GTK_CONTAINER (flow), button);
}

static void
build (void)
{
  g_autoptr (GSettingsSchema) schema = NULL;
  GtkWidget *grid, *card;

  shell = g_object_new (phosh_shell_get_type (), NULL);
  window = gtk_window_new (GTK_WINDOW_TOPLEVEL);
  overview = g_object_new (phosh_overview_get_type (), "orientation", GTK_ORIENTATION_VERTICAL, NULL);
  gtk_container_add (GTK_CONTAINER (window), GTK_WIDGET (overview));

  overview_priv.carousel_running_activities = HDY_CAROUSEL (hdy_carousel_new ());
  card = gtk_event_box_new ();
  gtk_container_add (GTK_CONTAINER (card), square (colors[CARD], 160));
  gtk_widget_set_size_request (card, 240, 220);
  gtk_container_add (GTK_CONTAINER (overview_priv.carousel_running_activities), card);
  gtk_container_add (GTK_CONTAINER (overview), GTK_WIDGET (overview_priv.carousel_running_activities));

  grid = g_object_new (phosh_app_grid_get_type (), "orientation", GTK_ORIENTATION_VERTICAL, NULL);
  overview_priv.app_grid = grid;
  gtk_container_add (GTK_CONTAINER (overview), grid);
  grid_priv.favs = flowbox (grid);
  grid_priv.apps = flowbox (grid);
  grid_priv.folder_apps = flowbox (grid);
  grid_priv.folder_dock = flowbox (grid);
  add_button (grid_priv.favs, app_button_get_type (), NULL, 0x202020);
  add_button (grid_priv.apps, app_button_get_type (), "Mail", colors[APP]);
  add_button (grid_priv.apps, app_button_get_type (), "Maps", colors[SECOND]);
  add_button (grid_priv.folder_dock, folder_button_get_type (), "Games", colors[FOLDER]);

  /* As setup_running_apps_position () */
  schema = g_settings_schema_source_lookup (g_settings_schema_source_get_default (),
                                            "org.plinius.display", TRUE);
  overview_priv.plinius_settings = g_settings_new_full (schema, NULL, NULL);
  plinius_setup_shake (overview, schema);

  gtk_widget_show_all (window);
  run_ms (200);
  find (place);
}

static int pictures (void);

int
main (int argc, char **argv)
{
  char buf[256];

  /* Phosh's other system bus users keep the shared connection open */
  g_autoptr (GDBusConnection) bus = g_bus_get_sync (G_BUS_TYPE_SYSTEM, NULL, NULL);

  if (!gtk_init_check (&argc, &argv))
    return 77;
  hdy_init ();
  g_object_set (gtk_settings_get_default (), "gtk-enable-animations", TRUE, NULL);
  build ();
  for (int i = 0; i < N_THINGS; i++)
    g_assert_false (isnan (place[i][0]));
  say ("ready");

  while (fgets (buf, sizeof buf, stdin)) {
    double x, y, a, hz;
    int n;

    buf[strcspn (buf, "\n")] = 0;
    if (strcmp (buf, "quit") == 0)
      break;
    if (g_str_has_prefix (buf, "setting ")) {
      g_settings_set_boolean (overview_priv.plinius_settings, PLINIUS_SHAKE_KEY, strcmp (buf + 8, "on") == 0);
      run_ms (50);
    } else if (g_str_has_prefix (buf, "state")) {
      shell_state = (strstr (buf, "overview") ? PHOSH_STATE_OVERVIEW : 0) |
        (strstr (buf, "locked") ? PHOSH_STATE_LOCKED : 0) |
        (strstr (buf, "blanked") ? PHOSH_STATE_BLANKED : 0);
      g_object_notify (G_OBJECT (shell), "shell-state");
      run_ms (50);
    } else if (g_str_has_prefix (buf, "bridge ")) {
      bridge_refuses = strcmp (buf + 7, "refuse") == 0;
      set_bridge (strcmp (buf + 7, "off") != 0);
    } else if (sscanf (buf, "transform %d", &n) == 1) {
      transform = n;
    } else if (g_str_has_prefix (buf, "animations ")) {
      g_object_set (gtk_settings_get_default (), "gtk-enable-animations", strcmp (buf + 11, "on") == 0, NULL);
    } else if (g_str_has_prefix (buf, "drag ")) {
      grid_priv.drag_btn = strcmp (buf + 5, "on") == 0 ? grid_priv.apps : NULL;
    } else if (g_str_has_prefix (buf, "hold ")) {
      overview_priv.plinius_moving = strcmp (buf + 5, "on") == 0 ? window : NULL;
    } else if (sscanf (buf, "shake %lf %lf %lf %lf %d", &x, &y, &a, &hz, &n) == 5) {
      shake (x, y, a, hz, n, FALSE);
      moved ();
    } else if (sscanf (buf, "knock %lf", &a) == 1) {
      memset (farthest, 0, sizeof farthest);
      apart = 0;
      for (int i = 0; i < 25; i++) {
        sample (0, 0, i < 3 ? a : 0);
        run_ms (20);
        watch ();
      }
      moved ();
    } else if (sscanf (buf, "quiet %d", &n) == 1 || sscanf (buf, "silent %d", &n) == 1) {
      shake (1, 0, 0.05, 3, n, buf[0] == 's');
      moved ();
    } else if (strcmp (buf, "info") == 0) {
      say ("claims %d releases %d ticking %d pictures %d", claims, releases,
           overview_priv.plinius_wobble_id != 0, pictures ());
    } else {
      say ("unknown %s", buf);
    }
    say ("done");
  }

  /* As phosh_overview_dispose () */
  g_clear_object (&overview_priv.plinius_shake);
  run_ms (50);
  say ("releases %d", releases);
  g_clear_object (&overview_priv.plinius_settings);
  gtk_widget_destroy (window);
  say ("exit");
  return 0;
}

/* The template's private part, to count the pictures: the struct's definition comes from the source */
#include PRIVATE_SOURCE
static int
pictures (void)
{
  GtkWidget *boxes[] = { grid_priv.favs, grid_priv.apps, grid_priv.folder_dock };
  int offset = g_type_class_get_instance_private_offset (g_type_class_peek (PHOSH_TYPE_APP_GRID_BASE_BUTTON));
  int n = 0;

  for (guint i = 0; i < G_N_ELEMENTS (boxes); i++) {
    g_autoptr (GList) buttons = gtk_container_get_children (GTK_CONTAINER (boxes[i]));

    for (GList *l = buttons; l; l = l->next)
      n += ((PhoshAppGridBaseButtonPrivate *) ((char *) l->data + offset))->swing_picture != NULL;
  }
  return n;
}
