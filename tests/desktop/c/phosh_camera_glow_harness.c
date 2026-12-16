/*
 * Harness for pocketarch-phosh 0057 and 0154 (src/camera-glow.c): the drawing of the ring around the
 * camera with the waves out of it, and the step from one frame to the next, taken from the
 * prepared tree as they are (GLOW_DEFINES: the #defines, GLOW_PAINT: add_sector … paint_glow,
 * GLOW_STEP: step_glow).
 *
 *   harness paint W H CX CY INNER LEVEL PULSE BEAT_US [X,Y …]
 *       paints into a W × H ARGB surface and prints "X Y A" (alpha 0 … 255) for each point;
 *       with GLOW_PNG set in the environment the picture goes there too
 *   harness step LEVEL ON PULSE BEAT_US FRAME_US N
 *       N frames of FRAME_US each, prints "LEVEL PULSE BEAT_US" after each
 *   harness defines                     prints the constants: "GLOW_SPREAD 5" …
 */

#include <cairo.h>
#include <glib.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

/* What step_glow uses of the real object */
typedef struct {
  double   level;
  gboolean on;
  double   pulse;
  gint64   beat_us;
} PhoshCameraGlow;

#include GLOW_DEFINES
#include GLOW_PAINT
#include GLOW_STEP

static double
arg (const char *s)
{
  return g_ascii_strtod (s, NULL);
}

static int
paint (int argc, char **argv)
{
  int w, h, status = 0;
  cairo_surface_t *surface;
  cairo_t *cr;
  const char *png = g_getenv ("GLOW_PNG");

  if (argc < 10)
    return 2;

  w = atoi (argv[2]);
  h = atoi (argv[3]);
  surface = cairo_image_surface_create (CAIRO_FORMAT_ARGB32, w, h);
  cr = cairo_create (surface);
  paint_glow (cr, arg (argv[4]), arg (argv[5]), arg (argv[6]), arg (argv[7]), arg (argv[8]),
              g_ascii_strtoll (argv[9], NULL, 10));
  cairo_destroy (cr);
  cairo_surface_flush (surface);

  for (int i = 10; i < argc; i++) {
    int x, y;
    guint32 px;

    if (sscanf (argv[i], "%d,%d", &x, &y) != 2 || x < 0 || y < 0 || x >= w || y >= h) {
      status = 2;
      break;
    }
    px = *(guint32 *) (cairo_image_surface_get_data (surface) +
                       y * cairo_image_surface_get_stride (surface) + 4 * x);
    printf ("%d %d %u\n", x, y, px >> 24);
  }
  if (png && status == 0)
    cairo_surface_write_to_png (surface, png);
  cairo_surface_destroy (surface);
  return status;
}

static int
step (int argc, char **argv)
{
  PhoshCameraGlow glow;
  gint64 frame_us;
  int n;

  if (argc != 8)
    return 2;
  glow = (PhoshCameraGlow) {
    .level = arg (argv[2]),
    .on = atoi (argv[3]),
    .pulse = arg (argv[4]),
    .beat_us = g_ascii_strtoll (argv[5], NULL, 10),
  };
  frame_us = g_ascii_strtoll (argv[6], NULL, 10);
  n = atoi (argv[7]);
  for (int i = 0; i < n; i++) {
    step_glow (&glow, frame_us);
    printf ("%.6f %.6f %" G_GINT64_FORMAT "\n", glow.level, glow.pulse, glow.beat_us);
  }
  return 0;
}

int
main (int argc, char **argv)
{
  if (argc >= 2 && g_str_equal (argv[1], "paint"))
    return paint (argc, argv);
  if (argc >= 2 && g_str_equal (argv[1], "step"))
    return step (argc, argv);
  if (argc == 2 && g_str_equal (argv[1], "defines")) {
    printf ("GLOW_SPREAD %d\nSWEEP_US %d\nPULSE_US %d\nPULSE_RUN_US %d\nPULSE_REACH %d\n"
            "PULSE_FADE_US %d\n", GLOW_SPREAD, SWEEP_US, PULSE_US, PULSE_RUN_US, PULSE_REACH,
            PULSE_FADE_US);
    return 0;
  }
  return 2;
}
