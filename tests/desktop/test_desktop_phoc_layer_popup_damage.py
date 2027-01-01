# A closed menu of the bar or a panel leaves the screen it was on.
#
# pocketarch-phoc 0072: on the desktop on a TV a closed list stayed visible until the mouse pointer
# went over it. The box of a layer surface was relative to its output, phoc_view_child_damage_whole ()
# takes it as layout coordinates: with the TV at 1100,0 the place of the popup was drawn anew 1100
# further left, off the screen. phoc_view_child_map_default () told the popup for the same reason
# that it is on the phone. The harness runs the prepared tree's code (layer-surface.c,
# view-child.c), compiled against GLib and wayland-util with stand-ins for the outputs and wlroots.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0072-layer-surface-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-util.h>

struct wlr_box { int x, y, width, height; };
struct wlr_output { struct wlr_box layout_box; const char *name; };
struct wlr_output_layout { int unused; };
struct wlr_surface { int width, height; };
struct wlr_layer_surface_v1 { struct wlr_output *output; };

typedef struct { struct wl_list link; struct wlr_output *wlr_output; } PhocOutput;
typedef struct { struct wl_list outputs; struct wlr_output_layout *layout; } PhocDesktop;
typedef struct { struct wlr_box geo; struct wlr_layer_surface_v1 *layer_surface; } PhocLayerSurface;
typedef PhocLayerSurface PhocChildRoot;
typedef struct { PhocChildRoot *root; struct wlr_surface *wlr_surface; bool mapped; } PhocViewChildPrivate;
typedef struct { PhocViewChildPrivate priv; int sx, sy; } PhocViewChild;

static PhocDesktop desktop_;

#define PHOC_LAYER_SURFACE(o) (o)
#define PHOC_IS_LAYER_SURFACE(o) ((o) != NULL)
#define phoc_server_get_default() NULL
#define phoc_server_get_desktop(s) (&desktop_)
#define phoc_view_child_get_instance_private(s) (&(s)->priv)
#define phoc_view_child_is_mapped(s) ((s)->priv.mapped)
#define phoc_child_root_is_mapped(r) TRUE

static void
wlr_output_layout_get_box (struct wlr_output_layout *l, struct wlr_output *o, struct wlr_box *box)
{
  *box = o->layout_box;
}
static bool
wlr_output_layout_intersects (struct wlr_output_layout *l, struct wlr_output *o,
                              const struct wlr_box *b)
{
  const struct wlr_box *a = &o->layout_box;
  return b->x < a->x + a->width && a->x < b->x + b->width &&
         b->y < a->y + a->height && a->y < b->y + b->height;
}
static void
phoc_utils_wlr_surface_enter_output (struct wlr_surface *s, struct wlr_output *o)
{
  printf ("enter %s\n", o->name);
}
static void
phoc_view_child_get_pos (PhocViewChild *self, int *sx, int *sy)
{
  *sx = self->sx;
  *sy = self->sy;
}
/* As in output.c: only what is on the output */
static void
phoc_output_damage_from_surface (PhocOutput *o, struct wlr_surface *s, double ox, double oy,
                                 bool whole)
{
  int x1 = MAX (ox, 0), y1 = MAX (oy, 0);
  int x2 = MIN (ox + s->width, o->wlr_output->layout_box.width);
  int y2 = MIN (oy + s->height, o->wlr_output->layout_box.height);

  g_assert (whole);
  if (x1 < x2 && y1 < y2)
    printf ("damage %s %d,%d %dx%d\n", o->wlr_output->name, x1, y1, x2 - x1, y2 - y1);
}

@GET_BOX@

static void
phoc_child_root_get_box (PhocChildRoot *self, struct wlr_box *box)
{
  phoc_layer_surface_child_root_get_box (self, box);
}
static void phoc_view_child_damage_whole (PhocViewChild *self);

@MAP@
@UNMAP@
static @DAMAGE@

/* A popup of 312x288 at 24,-54 of a panel that is at 1550,54 of its output */
int
main (int argc, char **argv)
{
  struct wlr_output phone = { { 0, 0, 509, 1131 }, "phone" }, tv = { { 1100, 0, 1920, 1080 }, "tv" };
  PhocOutput outputs[] = { { .wlr_output = &phone }, { .wlr_output = &tv } };
  struct wlr_layer_surface_v1 layer = { NULL };
  PhocLayerSurface panel = { { 1550, 54, 360, 312 }, &layer };
  struct wlr_surface surface = { 312, 288 };
  PhocViewChild popup = { { &panel, &surface, false }, 24, -54 };

  if (!strcmp (argv[1], "phone")) {
    layer.output = &phone;
    panel.geo = (struct wlr_box) { 100, 54, 360, 312 };
  } else if (!strcmp (argv[1], "tv")) {
    layer.output = &tv;
  }
  wl_list_init (&desktop_.outputs);
  for (int i = 0; i < 2; i++)
    wl_list_insert (desktop_.outputs.prev, &outputs[i].link);

  phoc_view_child_map_default (&popup);
  puts ("close");
  phoc_view_child_unmap_default (&popup);
  return 0;
}
"""


def function(text, name):
    """The function with its return type, from its name to the brace that closes it"""
    return re.search(rf"^(static )?\w+\n{name} \(.*?^}}\n", text, re.M | re.S).group(0)


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("phoc")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    src = work / "src" / "phoc" / "src"
    layer = (src / "layer-surface.c").read_text()
    child = (src / "view-child.c").read_text()
    code = (HARNESS
            .replace("@GET_BOX@", function(layer, "phoc_layer_surface_child_root_get_box"))
            .replace("@MAP@", function(child, "phoc_view_child_map_default"))
            .replace("@UNMAP@", function(child, "phoc_view_child_unmap_default"))
            .replace("@DAMAGE@", function(child, "phoc_view_child_damage_whole")))
    (work / "popup.c").write_text(code)
    return compile_c(work / "popup", [work / "popup.c"], pkgs=("glib-2.0", "wayland-server"))


def run(program, where):
    r = subprocess.run([str(program), where], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    opened, closed = r.stdout.split("close\n")
    return opened.splitlines(), closed.splitlines()


def test_a_closed_popup_on_the_tv_is_drawn_over(program):
    opened, closed = run(program, "tv")
    assert closed == ["damage tv 1574,0 312x288"]
    assert opened == ["damage tv 1574,0 312x288", "enter tv"]


def test_on_the_phone_everything_stays_where_it_was(program):
    opened, closed = run(program, "phone")
    assert closed == ["damage phone 124,0 312x288"]
    assert opened == ["damage phone 124,0 312x288", "enter phone"]


def test_a_layer_surface_whose_output_is_gone(program):
    # No position to add; nothing to crash on
    run(program, "none")


def test_pkgbuild_applies_the_patch():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    assert pkgbuild.count(PATCH.name) == 2  # in source=() and in prepare()
