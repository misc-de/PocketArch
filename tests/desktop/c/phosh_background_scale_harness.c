/*
 * Harness for pocketarch-phosh 0188: the wallpaper's image is made anew when the scale factor of
 * its surface changes. Taken from the patch (BACKGROUND_SCALE_SOURCE): on_scale_factor_changed ()
 * and the line that connects it. The background is a GObject with the property GtkWidget has
 * and the private fields the code uses; update_image () notes the size of the image it would make.
 *
 *   argv: the steps, in order
 *     size WIDTH HEIGHT   the surface's configured size
 *     scale N             the surface's scale factor changes to N, as GTK says it
 *     configured          the compositor's configure: the image starts to load
 *     loaded              the image is there
 *
 * stdout: "image WIDTH HEIGHT" for each image made.
 */
#include <glib-object.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PHOSH_TYPE_BACKGROUND (phosh_background_get_type ())
G_DECLARE_FINAL_TYPE (PhoshBackground, phosh_background, PHOSH, BACKGROUND, GObject)

struct _PhoshBackground {
  GObject  parent;
  int      width, height, scale;
  gboolean configured;
  gboolean needs_update;
};

G_DEFINE_TYPE (PhoshBackground, phosh_background, G_TYPE_OBJECT)

static void
update_image (PhoshBackground *self)
{
  printf ("image %d %d\n", self->width * self->scale, self->height * self->scale);
  self->needs_update = FALSE;
}

#include BACKGROUND_SCALE_SOURCE

static void
get_property (GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
  g_value_set_int (value, PHOSH_BACKGROUND (object)->scale);
}

static void
phosh_background_class_init (PhoshBackgroundClass *klass)
{
  G_OBJECT_CLASS (klass)->get_property = get_property;
  g_object_class_install_property (G_OBJECT_CLASS (klass), 1,
                                   g_param_spec_int ("scale-factor", "", "", 1, G_MAXINT, 1,
                                                     G_PARAM_READABLE));
}

static void
phosh_background_init (PhoshBackground *self)
{
  self->scale = 1;
  BACKGROUND_SCALE_CONNECT
}

int
main (int argc, char **argv)
{
  PhoshBackground *self = g_object_new (PHOSH_TYPE_BACKGROUND, NULL);

  for (int i = 1; i < argc; i++) {
    if (!strcmp (argv[i], "size")) {
      self->width = atoi (argv[++i]);
      self->height = atoi (argv[++i]);
    } else if (!strcmp (argv[i], "scale")) {
      self->scale = atoi (argv[++i]);
      g_object_notify (G_OBJECT (self), "scale-factor");
    } else if (!strcmp (argv[i], "configured")) {
      self->configured = TRUE;
      self->needs_update = TRUE;
    } else if (!strcmp (argv[i], "loaded")) {
      update_image (self);
    } else {
      return 2;
    }
  }
  g_object_unref (self);
  return 0;
}
