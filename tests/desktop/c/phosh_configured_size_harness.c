/*
 * Harness for pocketarch-phosh 0164: a layer surface keeps the size the compositor configured.
 * Taken as it is built: the block "Plinius: keep the configured size" of layersurface.c from the
 * patch (CONFIGURED_SIZE_SOURCE), on a real GtkWindow in an offscreen window
 * (GDK_BACKEND=broadway; exit 77 without a display).
 *
 * The layer surface is a GtkWindow subclass with the private fields the block uses; its child is
 * a drawing area whose size request stands in for content that is too large for a moment (the
 * overview's cards with their landscape aspect). "configure" does what layer_surface_configure ()
 * does with a new size: resize the window to it, keep it as the configured size, and let any size
 * be left again.
 *
 *   argv[1] "fix"|"plain"              with the block's size_allocate () or with GtkWindow's alone
 *   stdin "configure WIDTH HEIGHT"     a configure from the compositor
 *   stdin "content WIDTH HEIGHT"       the child's size request (-1: none)
 *   stdin "settle"                     runs the main loop until nothing is pending:
 *                                      "size WIDTH HEIGHT" of the window
 *   stdin "left"                       "left WIDTH HEIGHT": the size last left for the configured
 *   stdin "check WIDTH HEIGHT"         plinius_check_configured_size () as after a layout to
 *                                      WIDTH×HEIGHT, without running the main loop
 *   stdin "pending"                    "pending 0|1": whether a resize waits for the main loop
 *   stdin "dispose"                    destroys the window with a resize waiting: "disposed"
 *   stdin "quit"                       ends it
 *
 * stdout: "ready", the answers, "done" after each command, "exit".
 */
#include <gtk/gtk.h>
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

/* The layer surface: a GtkWindow with the private fields of layersurface.c the block uses */
typedef struct {
  GtkWindow parent;
} PhoshLayerSurface;

typedef struct {
  GtkWindowClass parent_class;
} PhoshLayerSurfaceClass;

typedef struct {
  int      configured_width, configured_height;
  char    *namespace;
  guint    plinius_resize_id;
  int      plinius_left_width, plinius_left_height;
} PhoshLayerSurfacePrivate;

G_DEFINE_TYPE_WITH_PRIVATE (PhoshLayerSurface, phosh_layer_surface, GTK_TYPE_WINDOW)
#define PHOSH_LAYER_SURFACE(o) ((PhoshLayerSurface *) (o))

#include CONFIGURED_SIZE_SOURCE

static gboolean with_fix;

static void
phosh_layer_surface_dispose (GObject *object)
{
  PhoshLayerSurfacePrivate *priv =
    phosh_layer_surface_get_instance_private (PHOSH_LAYER_SURFACE (object));

  /* As phosh_layer_surface_dispose () */
  g_clear_handle_id (&priv->plinius_resize_id, g_source_remove);
  G_OBJECT_CLASS (phosh_layer_surface_parent_class)->dispose (object);
}

static void
phosh_layer_surface_class_init (PhoshLayerSurfaceClass *klass)
{
  G_OBJECT_CLASS (klass)->dispose = phosh_layer_surface_dispose;
  if (with_fix)
    GTK_WIDGET_CLASS (klass)->size_allocate = phosh_layer_surface_size_allocate;
}

static void
phosh_layer_surface_init (PhoshLayerSurface *self)
{
  PhoshLayerSurfacePrivate *priv = phosh_layer_surface_get_instance_private (self);

  priv->namespace = "test";
}

static GtkWidget *window, *content;

static void
settle (void)
{
  /* Layouts and idles; the window may need a few rounds to take a new size */
  for (int round = 0; round < 20; round++) {
    while (gtk_events_pending ())
      gtk_main_iteration ();
    g_usleep (5000);
  }
}

static void
run (const char *line)
{
  PhoshLayerSurfacePrivate *priv = window ?
    phosh_layer_surface_get_instance_private (PHOSH_LAYER_SURFACE (window)) : NULL;
  int a, b;

  if (sscanf (line, "configure %d %d", &a, &b) == 2) {
    gtk_window_resize (GTK_WINDOW (window), a, b);
    priv->configured_width = a;
    priv->configured_height = b;
    priv->plinius_left_width = priv->plinius_left_height = 0;
  } else if (sscanf (line, "content %d %d", &a, &b) == 2) {
    gtk_widget_set_size_request (content, a, b);
  } else if (strcmp (line, "settle") == 0) {
    settle ();
    gtk_window_get_size (GTK_WINDOW (window), &a, &b);
    say ("size %d %d", a, b);
  } else if (strcmp (line, "left") == 0) {
    say ("left %d %d", priv->plinius_left_width, priv->plinius_left_height);
  } else if (sscanf (line, "check %d %d", &a, &b) == 2) {
    plinius_check_configured_size (PHOSH_LAYER_SURFACE (window), a, b);
  } else if (strcmp (line, "pending") == 0) {
    say ("pending %d", priv->plinius_resize_id != 0);
  } else if (strcmp (line, "dispose") == 0) {
    gtk_widget_destroy (window);
    window = NULL;
    settle ();
    say ("disposed");
  } else {
    say ("unknown %s", line);
  }
}

int
main (int argc, char **argv)
{
  char line[256];

  with_fix = argc > 1 && strcmp (argv[1], "fix") == 0;
  if (!gtk_init_check (NULL, NULL))
    return 77;

  window = g_object_new (phosh_layer_surface_get_type (), "type", GTK_WINDOW_TOPLEVEL, NULL);
  content = gtk_drawing_area_new ();
  gtk_container_add (GTK_CONTAINER (window), content);
  gtk_widget_show_all (window);
  settle ();

  say ("ready");
  while (fgets (line, sizeof line, stdin)) {
    line[strcspn (line, "\n")] = '\0';
    if (strcmp (line, "quit") == 0)
      break;
    run (line);
    say ("done");
  }
  say ("exit");
  return 0;
}
