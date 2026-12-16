# pocketarch-phoc 0054 and 0055: the screens in grayscale on request (mobi.phosh.Phoc.Grayscale), for
# plinius-screentime once the daily screen time limit is reached. The renderer's GLES2 pass takes
# matrices besides gamma LUTs, phoc fades the colors out and back in.
#
# src/grayscale.c runs here as the patch adds it, with the clock, the timers and the bus faked and
# stand-ins for phoc's outputs. What the renderer makes of the color transforms is checked with
# the functions of render/gles2/pass.c and util/matrix.c taken from the prepared tree.

import re
import subprocess
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0055-server-*.patch"))
SCREENTIME = PKG / "pocketarch-screentime" / "plinius-screentime.py"


def new_file(path):
    """The file the patch adds at path."""
    part = PATCH.read_text().split(f"--- /dev/null\n+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(l[1:] for l in part.split("\n")[1:] if l.startswith("+")) + "\n"


# ----- src/grayscale.c -----

STANDIN_H = r"""
#pragma once
#include <gio/gio.h>
#include <wayland-util.h>

/* wlroots */
struct wlr_color_transform { int refs; float matrix[9]; };
struct wlr_renderer { struct { gboolean output_color_transform; } features; };
struct wlr_color_transform *wlr_color_transform_init_matrix (const float matrix[static 9]);
void wlr_color_transform_unref (struct wlr_color_transform *tr);

/* phoc */
typedef struct { struct wl_list link; gboolean awake; float matrix[9]; gboolean gray;
                 int drawn; } PhocOutput;
typedef struct { struct wl_list outputs; } PhocDesktop;
typedef struct PhocRenderer PhocRenderer;
typedef struct PhocServer PhocServer;
PhocServer *phoc_server_get_default (void);
PhocDesktop *phoc_server_get_desktop (PhocServer *self);
PhocRenderer *phoc_server_get_renderer (PhocServer *self);
struct wlr_renderer *phoc_renderer_get_wlr_renderer (PhocRenderer *self);
gboolean phoc_output_is_awake (PhocOutput *self);
void phoc_output_set_color_filter (PhocOutput *self, struct wlr_color_transform *filter);

/* What gdbus-codegen makes of the interface */
typedef struct _PhocDBusGrayscale PhocDBusGrayscale;
typedef struct {
  GTypeInterface parent;
  gboolean (*handle_set_enabled) (PhocDBusGrayscale *, GDBusMethodInvocation *, gboolean);
} PhocDBusGrayscaleIface;
#define PHOC_DBUS_TYPE_GRAYSCALE (phoc_dbus_grayscale_get_type ())
GType phoc_dbus_grayscale_get_type (void);
typedef struct { GObject parent; } PhocDBusGrayscaleSkeleton;
typedef struct { GObjectClass parent; } PhocDBusGrayscaleSkeletonClass;
#define PHOC_DBUS_TYPE_GRAYSCALE_SKELETON (phoc_dbus_grayscale_skeleton_get_type ())
GType phoc_dbus_grayscale_skeleton_get_type (void);
G_DEFINE_AUTOPTR_CLEANUP_FUNC (PhocDBusGrayscaleSkeleton, g_object_unref)

/* The bus, the clock and the timers */
gint64 fake_monotonic (void);
guint fake_timeout_add (guint ms, GSourceFunc func, gpointer data);
gboolean fake_source_remove (guint id);
guint fake_watch (const char *name, GBusNameVanishedCallback vanished, gpointer data);
void fake_unwatch (guint id);
guint fake_own (const char *name, GBusAcquiredCallback acquired, gpointer data);
void fake_unown (guint id);
gboolean fake_export (const char *path, GError **error);
const char *fake_object_path (void);
void fake_unexport (void);
void fake_complete (void);
void fake_fail (int code);
#define g_get_monotonic_time() fake_monotonic ()
#define g_timeout_add(ms, func, data) fake_timeout_add (ms, func, data)
#define g_source_remove fake_source_remove
#define g_bus_watch_name_on_connection(conn, name, flags, up, down, data, free) fake_watch (name, down, data)
#define g_bus_unwatch_name fake_unwatch
#define g_bus_own_name(type, name, flags, acquired, ok, lost, data, free) fake_own (name, acquired, data)
#define g_bus_unown_name fake_unown
#define g_dbus_interface_skeleton_export(skeleton, conn, path, error) fake_export (path, error)
#define g_dbus_interface_skeleton_get_object_path(skeleton) fake_object_path ()
#define g_dbus_interface_skeleton_unexport(skeleton) fake_unexport ()
#define g_dbus_method_invocation_get_connection(invocation) NULL
#define g_dbus_method_invocation_get_sender(invocation) ":1.7"
#define g_dbus_method_invocation_return_error(invocation, domain, code, ...) fake_fail (code)
#define phoc_dbus_grayscale_complete_set_enabled(object, invocation) fake_complete ()
"""

HARNESS = r"""
#include "grayscale.h"
#include <stdio.h>
#include <string.h>

typedef PhocDBusGrayscaleIface PhocDBusGrayscaleInterface;
G_DEFINE_INTERFACE (PhocDBusGrayscale, phoc_dbus_grayscale, G_TYPE_OBJECT)
static void phoc_dbus_grayscale_default_init (PhocDBusGrayscaleIface *iface) { }
static void skeleton_iface_init (PhocDBusGrayscaleIface *iface) { }
G_DEFINE_TYPE_WITH_CODE (PhocDBusGrayscaleSkeleton, phoc_dbus_grayscale_skeleton, G_TYPE_OBJECT,
                         G_IMPLEMENT_INTERFACE (PHOC_DBUS_TYPE_GRAYSCALE, skeleton_iface_init))
static void phoc_dbus_grayscale_skeleton_class_init (PhocDBusGrayscaleSkeletonClass *k) { }
static void phoc_dbus_grayscale_skeleton_init (PhocDBusGrayscaleSkeleton *s) { }

static int transforms;   /* alive */
struct wlr_color_transform *
wlr_color_transform_init_matrix (const float matrix[static 9])
{
  struct wlr_color_transform *tr = g_new0 (struct wlr_color_transform, 1);
  memcpy (tr->matrix, matrix, sizeof tr->matrix);
  transforms++;
  return tr;
}
void wlr_color_transform_unref (struct wlr_color_transform *tr) { transforms--; g_free (tr); }

static PhocDesktop desktop;
static PhocOutput outputs[2];
static struct wlr_renderer renderer = { { TRUE } };
PhocServer *phoc_server_get_default (void) { return NULL; }
PhocDesktop *phoc_server_get_desktop (PhocServer *self) { return &desktop; }
PhocRenderer *phoc_server_get_renderer (PhocServer *self) { return NULL; }
struct wlr_renderer *phoc_renderer_get_wlr_renderer (PhocRenderer *self) { return &renderer; }
gboolean phoc_output_is_awake (PhocOutput *self) { return self->awake; }
void
phoc_output_set_color_filter (PhocOutput *self, struct wlr_color_transform *filter)
{
  self->drawn++;
  self->gray = filter != NULL;
  if (filter)
    memcpy (self->matrix, filter->matrix, sizeof self->matrix);
}

static gint64 now_us = 1000;
static GSourceFunc timer; static gpointer timer_data; static guint timer_ms;
static GBusNameVanishedCallback vanished; static gpointer vanished_data;
static GBusAcquiredCallback acquired; static gpointer acquired_data;
static const char *path; static gboolean export_fails;
gint64 fake_monotonic (void) { return now_us; }
guint
fake_timeout_add (guint ms, GSourceFunc func, gpointer data)
{
  g_assert (timer == NULL);
  timer = func; timer_data = data; timer_ms = ms;
  return 5;
}
gboolean fake_source_remove (guint id) { g_assert (id == 5 && timer); timer = NULL; return TRUE; }
guint
fake_watch (const char *name, GBusNameVanishedCallback down, gpointer data)
{
  g_assert_cmpstr (name, ==, ":1.7");
  g_assert (vanished == NULL);
  vanished = down; vanished_data = data;
  return 6;
}
void fake_unwatch (guint id) { g_assert (id == 6 && vanished); vanished = NULL; }
guint
fake_own (const char *name, GBusAcquiredCallback up, gpointer data)
{
  printf ("name %s\n", name);
  acquired = up; acquired_data = data;
  return 8;
}
void fake_unown (guint id) { g_assert (id == 8); acquired = NULL; }
gboolean
fake_export (const char *p, GError **error)
{
  if (export_fails) {
    g_set_error (error, G_IO_ERROR, G_IO_ERROR_FAILED, "taken");
    return FALSE;
  }
  printf ("path %s\n", p);
  path = p;
  return TRUE;
}
const char *fake_object_path (void) { return path; }
void fake_unexport (void) { g_assert (path); path = NULL; }
void fake_complete (void) { printf ("done\n"); }
void fake_fail (int code) { printf ("not supported %d\n", code == G_DBUS_ERROR_NOT_SUPPORTED); }

static void
set_enabled (PhocGrayscale *self, gboolean on)
{
  PhocDBusGrayscaleIface *iface =
    g_type_interface_peek (G_OBJECT_GET_CLASS (self), PHOC_DBUS_TYPE_GRAYSCALE);
  g_assert_true (iface->handle_set_enabled ((PhocDBusGrayscale *) self, NULL, on));
}

/* Runs the fade for ms, returns the number of steps */
static int
run (int ms)
{
  int steps = 0;
  gint64 end = now_us + ms * 1000;
  while (timer && now_us < end) {
    GSourceFunc func = timer;
    now_us += timer_ms * 1000;
    steps++;
    if (func (timer_data) == G_SOURCE_REMOVE)
      timer = NULL;
  }
  now_us = MAX (now_us, end);
  return steps;
}

static void
show (const char *what)
{
  const float *m = outputs[1].matrix;
  printf ("%s:", what);
  if (!outputs[1].gray)
    printf (" colors");
  else
    for (int i = 0; i < 9; i++)
      printf (" %.3f", m[i]);
  g_assert (outputs[0].gray == outputs[1].gray);
  printf ("\n");
}

int
main (void)
{
  PhocGrayscale *self;
  int steps;

  wl_list_init (&desktop.outputs);
  for (int i = 0; i < 2; i++)
    wl_list_insert (&desktop.outputs, &outputs[i].link);
  outputs[1].awake = TRUE;

  g_assert_null (phoc_grayscale_get_transform (NULL));
  self = phoc_grayscale_new ();
  export_fails = TRUE;
  g_test_expect_message ("phoc-grayscale", G_LOG_LEVEL_WARNING, "*taken*");
  acquired (NULL, "", acquired_data);
  g_test_assert_expected_messages ();
  export_fails = FALSE;
  acquired (NULL, "", acquired_data);
  show ("start");

  set_enabled (self, TRUE);
  run (1500);
  show ("half");
  steps = run (5000);
  show ("gray");
  g_assert_cmpint (steps, <, 60);
  g_assert_null (timer);
  g_assert_cmpint (transforms, ==, 1);
  /* A new output takes it over */
  g_assert_nonnull (phoc_grayscale_get_transform (self));

  /* Asked again: nothing is drawn anew */
  outputs[0].drawn = 0;
  set_enabled (self, TRUE);
  g_assert_null (timer);
  g_assert_cmpint (outputs[0].drawn, ==, 0);

  /* The caller is gone, then back in the middle of it */
  g_assert_nonnull (vanished);
  vanished (NULL, ":1.7", vanished_data);
  g_assert_null (vanished);
  run (1500);
  show ("half back");
  set_enabled (self, TRUE);
  steps = run (5000);
  show ("gray again");
  g_assert_cmpint (steps, <, 60);      /* only the half that was missing */

  set_enabled (self, FALSE);
  g_assert_null (vanished);
  run (5000);
  show ("off");
  g_assert_cmpint (transforms, ==, 0);
  g_assert_null (phoc_grayscale_get_transform (self));

  /* With the screens off or dozing it just changes */
  outputs[1].awake = FALSE;
  set_enabled (self, TRUE);
  g_assert_null (timer);
  show ("dark");

  /* Gone in the middle of a fade: nothing is left */
  outputs[1].awake = TRUE;
  set_enabled (self, FALSE);
  run (1000);
  set_enabled (self, TRUE);
  run (100);
  g_assert_nonnull (timer);
  g_object_unref (self);
  g_assert_null (timer);
  g_assert_null (vanished);
  g_assert_null (path);
  g_assert_null (acquired);
  g_assert_cmpint (transforms, ==, 0);

  renderer.features.output_color_transform = FALSE;
  self = phoc_grayscale_new ();
  set_enabled (self, TRUE);
  g_assert_null (timer);
  g_object_unref (self);
  return 0;
}
"""


def test_fading_the_colors(tmp_path):
    (tmp_path / "grayscale.c").write_text(new_file("src/grayscale.c"))
    (tmp_path / "grayscale.h").write_text(new_file("src/grayscale.h"))
    (tmp_path / "standin.h").write_text(STANDIN_H)
    for name in ("phoc-config.h", "desktop.h", "output.h", "render-private.h", "server.h",
                 "phoc-dbus-grayscale.h", "wlr/render/color.h", "wlr/render/wlr_renderer.h"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text('#include "standin.h"\n')
    (tmp_path / "harness.c").write_text(HARNESS)
    binary = compile_c(tmp_path / "harness", [tmp_path / "harness.c", tmp_path / "grayscale.c"],
                       flags=["-I", str(tmp_path)], pkgs=("gio-2.0", "wayland-server"))
    r = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    gray = "0.299 0.587 0.114 0.299 0.587 0.114 0.299 0.587 0.114"
    lines = r.stdout.splitlines()
    half, half_back = (next(l for l in lines if l.startswith(p + ":")) for p in ("half", "half back"))
    assert [l for l in lines if l not in (half, half_back)] == [
        "name mobi.phosh.Phoc.Grayscale", "path /mobi/phosh/Phoc/Grayscale", "start: colors",
        "done", f"gray: {gray}", "done", "done", f"gray again: {gray}", "done", "off: colors",
        "done", f"dark: {gray}", "done", "done",
        "name mobi.phosh.Phoc.Grayscale", "not supported 1"]
    for line in half, half_back:
        m = [float(x) for x in line.split(":")[1].split()]
        assert 0.6 < m[0] < 0.7 and 0.28 < m[1] < 0.31  # half gray
        for row in m[:3], m[3:6], m[6:]:
            assert sum(row) == pytest.approx(1, abs=0.002)  # white and gray stay what they are


# ----- the prepared tree -----

@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-grayscale-prepare")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc"


def test_the_caller_and_phoc_speak_of_the_same_interface(prepared):
    iface = ET.parse(prepared / "src/dbus/mobi.phosh.Phoc.Grayscale.xml").getroot().find("interface")
    (method,) = iface.findall("method")
    source = SCREENTIME.read_text()
    assert f'GRAYSCALE = "{iface.get("name")}"' in source
    c = (prepared / "src/grayscale.c").read_text()
    path = re.search(r'GRAYSCALE_DBUS_PATH "(.*)"', c).group(1)
    assert f'GRAYSCALE_PATH = "{path}"' in source
    assert f'"{method.get("name")}", GLib.Variant("(b)"' in source
    assert [(a.get("direction"), a.get("type")) for a in method.findall("arg")] == [("in", "b")]


def test_every_output_is_drawn_with_it(prepared):
    output = (prepared / "src/output.c").read_text()
    # The filter counts for the picture as well as for handing a window's buffer to the panel
    assert ".color_transform = priv->render_transform," in output
    assert "if (self->fullscreen_view && !priv->render_transform)" in output
    init = output.split("\nphoc_output_initable_init (", 1)[1].split("\n}\n", 1)[0]
    assert "phoc_output_set_color_filter (self, phoc_server_get_color_filter (server));" in init
    # The filter comes before the night light, which then tints the gray
    update = output.split("\nphoc_output_update_render_transform (", 1)[1].split("\n}\n", 1)[0]
    assert update.index("= priv->color_filter;") < update.index("= priv->color_transform;")
    assert "'grayscale.c'," in (prepared / "src/meson.build").read_text()


COLOR_STANDIN = r"""
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-util.h>
#include "util/matrix.h"
#include "render/color.h"
#define WLR_DEBUG 0
static int logged;
#define wlr_log(level, ...) (logged++)
struct wlr_gles2_render_pass { float color_matrix[9]; float color_offset[3]; };
struct wlr_color_transform_lut_3x1d *
color_transform_lut_3x1d_from_base (struct wlr_color_transform *tr)
{
  struct wlr_color_transform_lut_3x1d *lut = wl_container_of (tr, lut, base);
  return lut;
}
"""

COLOR_MAIN = r"""
static void
apply (const char *what, struct wlr_color_transform *tr)
{
  struct wlr_gles2_render_pass pass;
  const float c[3] = { 1.0f, 0.5f, 0.25f };
  memset (&pass, 0x55, sizeof pass);      /* the pass comes from malloc */
  gles2_render_pass_set_color_transform (&pass, tr);
  printf ("%s", what);
  for (int i = 0; i < 3; i++)
    printf (" %.3f", pass.color_matrix[i * 3] * c[0] + pass.color_matrix[i * 3 + 1] * c[1] +
            pass.color_matrix[i * 3 + 2] * c[2] + pass.color_offset[i]);
  printf ("\n");
}

int
main (void)
{
  /* red and blue change places, green is halved */
  struct wlr_color_transform_matrix swap = { { .type = COLOR_TRANSFORM_MATRIX },
                                             { 0, 0, 1, 0, .5, 0, 1, 0, 0 } };
  /* red as it is, green from 0.2 to 1, blue to half */
  uint16_t values[9] = { 0, 32768, 65535, 13107, 39321, 65535, 0, 16384, 32768 };
  struct wlr_color_transform_lut_3x1d lut = { .base = { .type = COLOR_TRANSFORM_LUT_3X1D },
                                              .lut_3x1d = values, .dim = 3 };
  struct wlr_color_transform_lut_3x1d tiny = { .base = { .type = COLOR_TRANSFORM_LUT_3X1D },
                                               .lut_3x1d = values, .dim = 1 };
  struct wlr_color_transform *both[] = { &swap.base, &lut.base }, *other[] = { &lut.base, &swap.base };
  struct wlr_color_transform_pipeline p1 = { { .type = COLOR_TRANSFORM_PIPELINE }, both, 2 };
  struct wlr_color_transform_pipeline p2 = { { .type = COLOR_TRANSFORM_PIPELINE }, other, 2 };
  struct wlr_color_transform eotf = { .type = COLOR_TRANSFORM_INVERSE_EOTF };

  apply ("none", NULL);
  apply ("matrix", &swap.base);
  apply ("lut", &lut.base);
  apply ("tiny", &tiny.base);
  apply ("matrix,lut", &p1.base);
  apply ("lut,matrix", &p2.base);
  if (logged)
    return 1;
  apply ("eotf", &eotf);
  return logged != 1;
}
"""


def function(source, name):
    """A static or global function of wlroots' C (one line or two for its head)."""
    m = re.search(rf"^(?:static )?\w[\w ]*\*?{name}\(.*?^}}\n", source, re.S | re.M)
    assert m, name
    return m.group(0)


def test_what_the_renderer_makes_of_the_transforms(prepared, tmp_path):
    wlroots = prepared / "subprojects" / "wlroots-0.20.x"
    gles2 = (wlroots / "render/gles2/pass.c").read_text()
    matrix = (wlroots / "util/matrix.c").read_text()
    source = tmp_path / "color.c"
    source.write_text(COLOR_STANDIN
                      + function(matrix, "wlr_matrix_identity") + function(matrix, "wlr_matrix_multiply")
                      + function(gles2, "render_pass_append_color_transform")
                      + function(gles2, "gles2_render_pass_set_color_transform") + COLOR_MAIN)
    binary = compile_c(tmp_path / "color", [source], counted=False,
                       flags=["-DWLR_USE_UNSTABLE", "-I", str(wlroots / "include")],
                       pkgs=("wayland-server",))
    r = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    got = {l.split()[0]: [float(x) for x in l.split()[1:]] for l in r.stdout.splitlines()}
    same = [1, 0.5, 0.25]
    assert got["none"] == got["tiny"] == got["eotf"] == same
    assert got["matrix"] == pytest.approx([0.25, 0.25, 1], abs=0.001)
    assert got["lut"] == pytest.approx([1, 0.6, 0.125], abs=0.001)
    # One after the other, in the order of the pipeline
    assert got["matrix,lut"] == pytest.approx([0.25, 0.4, 0.5], abs=0.001)
    assert got["lut,matrix"] == pytest.approx([0.125, 0.3, 1], abs=0.001)


def test_the_shaders_take_the_matrix(prepared):
    gles2 = prepared / "subprojects/wlroots-0.20.x/render/gles2"
    for name in ("tex_rgba", "tex_rgbx", "tex_external"):
        shader = (gles2 / "shaders" / f"{name}.frag").read_text()
        assert "uniform mat3 color_matrix;" in shader
        assert "color_matrix * c.rgb + color_offset * c.a" in shader
    assert (gles2 / "renderer.c").read_text().count('glGetUniformLocation(prog, "color_matrix")') == 3
    # Nothing is left of the gain per channel
    assert "color_gain" not in "".join(p.read_text() for p in gles2.rglob("*") if p.is_file())
