# Windows stay on their screen: an output moved in the layout takes its windows along, and a
# floating window on a second screen reaches into no screen beside it.
#
# pocketarch-phoc 0065: with a monitor at the Edge 50 Ultra's USB-C port, windows on it ended up
# half on the phone. Placing the monitor right of the phone (the desktop session, wlr-randr,
# Settings) left its windows where they were in the layout, and a dragged window could reach
# over the monitor's left edge onto the phone. The harness runs the prepared tree's code
# (follow_moved_outputs () with its iterator from desktop.c, view_keep_off_other_outputs () from
# view.c), compiled against GLib and wayland-util with stand-ins for wlroots' layout and views.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0065-view-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def test_pkgbuild_applies_the_patch_after_0041():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d \S+ -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied.index("0065") > applied.index("0041")
    assert pkgbuild.count(PATCH.name) == 2  # in source=() and in prepare()


HARNESS = r"""
#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-util.h>

/* wlroots: boxes and the layout, as far as the code below uses them */
struct wlr_box { int x, y, width, height; };
struct wlr_output { const char *name; };
struct wlr_output_layout_output { struct wlr_output *output; struct wl_list link; struct wlr_box box; };
struct wlr_output_layout { struct wl_list outputs; };

static bool wlr_box_empty (const struct wlr_box *b) { return b == NULL || b->width <= 0 || b->height <= 0; }
static bool
wlr_box_contains_point (const struct wlr_box *b, double x, double y)
{
  return !wlr_box_empty (b) && x >= b->x && x < b->x + b->width && y >= b->y && y < b->y + b->height;
}
static void
wlr_output_layout_get_box (struct wlr_output_layout *l, struct wlr_output *o, struct wlr_box *b)
{
  struct wlr_output_layout_output *lo;

  *b = (struct wlr_box) { 0 };
  wl_list_for_each (lo, &l->outputs, link) {
    if (lo->output == o)
      *b = lo->box;
  }
}

typedef struct { struct wl_list link; struct wlr_output *wlr_output; int lx, ly; gboolean placed; } PhocOutput;
typedef struct { struct wl_list outputs; struct wlr_output_layout *layout; } PhocDesktop;
typedef struct { int dummy; } PhocServer;
typedef struct { const char *name; struct wlr_box box; gboolean floating, fullscreen; PhocOutput *arranged; } PhocView;
typedef gboolean (*ViewIter) (PhocDesktop *self, PhocView *view, gpointer data);

static PhocServer the_server;
static PhocDesktop the_desktop;
static struct wlr_output_layout the_layout;
static PhocView views[8];
static int n_views;

static PhocServer *phoc_server_get_default (void) { return &the_server; }
static PhocDesktop *phoc_server_get_desktop (PhocServer *s) { return &the_desktop; }
static void phoc_view_get_box (PhocView *v, struct wlr_box *b) { *b = v->box; }
static gboolean phoc_view_is_fullscreen (PhocView *v) { return v->fullscreen; }
static gboolean phoc_view_is_floating (PhocView *v) { return v->floating; }
static void phoc_view_move (PhocView *v, double x, double y) { v->box.x = x; v->box.y = y; }
static void phoc_view_arrange (PhocView *v, PhocOutput *o, gboolean center) { v->arranged = o; }
static void
phoc_desktop_for_each_view (PhocDesktop *self, ViewIter iter, gpointer data)
{
  for (int i = 0; i < n_views; i++)
    iter (self, &views[i], data);
}

@FOLLOW@

@KEEP_OFF@

/* argv: OUT:NAME:x,y,w,h[:new] (an output, placed unless "new"), MOVE:NAME:x,y (moves it in the
 * layout, then runs the change handler), VIEW:NAME:x,y,w,h[:max|:full] (a window, floating
 * unless max or full), DRAG:NAME:OUTPUT:x,y (where view_keep_off_other_outputs () puts the
 * window at x,y on that output). Prints each window's place (or the output it was arranged on)
 * after the moves, and each drag's x. */
int
main (int argc, char **argv)
{
  PhocOutput outputs[8] = { 0 };
  struct wlr_output wlr_outputs[8] = { 0 };
  struct wlr_output_layout_output l_outputs[8] = { 0 };
  int n = 0;

  the_desktop.layout = &the_layout;
  wl_list_init (&the_desktop.outputs);
  wl_list_init (&the_layout.outputs);
  for (int i = 1; i < argc; i++) {
    g_auto (GStrv) parts = g_strsplit (argv[i], ":", -1);

    if (g_str_equal (parts[0], "OUT")) {
      wlr_outputs[n].name = g_strdup (parts[1]);
      outputs[n].wlr_output = l_outputs[n].output = &wlr_outputs[n];
      sscanf (parts[2], "%d,%d,%d,%d", &l_outputs[n].box.x, &l_outputs[n].box.y,
              &l_outputs[n].box.width, &l_outputs[n].box.height);
      if (!(parts[3] && g_str_equal (parts[3], "new"))) {
        outputs[n].lx = l_outputs[n].box.x;
        outputs[n].ly = l_outputs[n].box.y;
        outputs[n].placed = TRUE;
      }
      wl_list_insert (the_desktop.outputs.prev, &outputs[n].link);
      wl_list_insert (the_layout.outputs.prev, &l_outputs[n].link);
      n++;
    } else if (g_str_equal (parts[0], "MOVE")) {
      for (int j = 0; j < n; j++) {
        if (g_str_equal (wlr_outputs[j].name, parts[1]))
          sscanf (parts[2], "%d,%d", &l_outputs[j].box.x, &l_outputs[j].box.y);
      }
      follow_moved_outputs (&the_desktop);
    } else if (g_str_equal (parts[0], "VIEW")) {
      PhocView *v = &views[n_views++];
      v->name = g_strdup (parts[1]);
      sscanf (parts[2], "%d,%d,%d,%d", &v->box.x, &v->box.y, &v->box.width, &v->box.height);
      v->floating = !parts[3];
      v->fullscreen = parts[3] && g_str_equal (parts[3], "full");
    } else if (g_str_equal (parts[0], "DRAG")) {
      PhocView *v = NULL;
      PhocOutput *o = NULL;
      double x, y;

      for (int j = 0; j < n_views; j++)
        if (g_str_equal (views[j].name, parts[1]))
          v = &views[j];
      for (int j = 0; j < n; j++)
        if (g_str_equal (wlr_outputs[j].name, parts[2]))
          o = &outputs[j];
      sscanf (parts[3], "%lf,%lf", &x, &y);
      view_keep_off_other_outputs (v, o, &x, y);
      printf ("drag:%s=%g\n", v->name, x);
    }
  }
  for (int i = 0; i < n_views; i++) {
    if (views[i].arranged)
      printf ("%s=on:%s\n", views[i].name, views[i].arranged->wlr_output->name);
    else
      printf ("%s=%d,%d\n", views[i].name, views[i].box.x, views[i].box.y);
  }
  for (int j = 0; j < n; j++)
    printf ("%s@%d,%d\n", wlr_outputs[j].name, outputs[j].lx, outputs[j].ly);
  return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("phoc")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    src = work / "src" / "phoc" / "src"
    desktop = (src / "desktop.c").read_text()
    view = (src / "view.c").read_text()

    code = (HARNESS
            .replace("@FOLLOW@", block(desktop, "struct follow_output_data {",
                                       "    output->placed = TRUE;\n  }\n}\n"))
            .replace("@KEEP_OFF@", block(view, "static void\nview_keep_off_other_outputs (",
                                         "\n}\n")))
    d = tmp_path_factory.mktemp("stay")
    (d / "harness.c").write_text(code)
    return compile_c(d / "harness", [d / "harness.c"], pkgs=["glib-2.0", "wayland-server"])


# The Edge 50 Ultra in portrait at 240 % (1220x2712 -> 509x1131 logical) and a 1440p monitor
PHONE = "OUT:DSI-1:0,0,509,1131"
MONITOR = "OUT:DP-1:508,0,2560,1440"


def test_a_monitor_placed_elsewhere_takes_its_windows_along(harness):
    out = run(harness, PHONE, MONITOR,
              "VIEW:phone:0,0,509,1131:max", "VIEW:firefox:600,80,1800,1200",
              "VIEW:files:2600,300,400,300", "VIEW:video:508,0,2560,1440:full",
              "VIEW:editor:508,0,2560,1400:max", "MOVE:DP-1:1131,0")
    # Moved by 623 like the monitor; a maximized one is arranged there anew, a fullscreen one
    # its output places itself; the phone's window stays
    assert out == ["phone=0,0", "firefox=1223,80", "files=3223,300",
                   "video=508,0", "editor=on:DP-1", "DSI-1@0,0", "DP-1@1131,0"]


def test_a_new_output_takes_no_window_along(harness):
    # A monitor just plugged in: its lx and ly are still zero, the phone's windows lie there
    out = run(harness, PHONE, "OUT:DP-1:509,0,2560,1440:new", "VIEW:phone:0,0,509,1131",
              "MOVE:DP-1:1131,0")
    assert out == ["phone=0,0", "DSI-1@0,0", "DP-1@1131,0"]


def test_lx_and_ly_follow_the_layout_so_a_move_counts_once(harness):
    out = run(harness, PHONE, MONITOR, "VIEW:firefox:600,80,1800,1200",
              "MOVE:DP-1:1131,0", "MOVE:DP-1:1131,0")
    assert out == ["firefox=1223,80", "DSI-1@0,0", "DP-1@1131,0"]


def test_an_output_moved_by_another_one_takes_its_windows_too(harness):
    # The layout placed a third screen anew (auto placement): its lx was stale, now it follows
    out = run(harness, PHONE, "OUT:DP-1:1131,0,1000,800", "OUT:HDMI-A-1:2131,0,1000,800",
              "VIEW:a:2200,100,300,200", "MOVE:HDMI-A-1:2200,0")
    assert out == ["a=2269,100", "DSI-1@0,0", "DP-1@1131,0", "HDMI-A-1@2200,0"]


def test_a_window_dragged_left_stops_at_the_phone(harness):
    out = run(harness, PHONE, "OUT:DP-1:1131,0,2560,1440", "VIEW:firefox:1200,80,1800,1200",
              "DRAG:firefox:DP-1:300,80", "DRAG:firefox:DP-1:700,80", "DRAG:firefox:DP-1:508,80")
    # Over the phone it stops at its right edge; beside it (the gap, the screen's own area) it
    # goes where it is dragged
    assert out[:3] == ["drag:firefox=509", "drag:firefox=700", "drag:firefox=509"]


def test_a_window_dragged_right_stops_at_a_screen_there(harness):
    out = run(harness, "OUT:DP-1:0,0,1920,1080", "OUT:HDMI-A-1:1920,0,1920,1080",
              "VIEW:w:100,100,800,600", "DRAG:w:DP-1:1500,100", "DRAG:w:DP-1:1100,100")
    assert out[:2] == ["drag:w=1120", "drag:w=1100"]


def test_a_screen_above_or_below_the_window_is_no_stop(harness):
    # A screen left of the monitor but below the window's rows does not stop it
    out = run(harness, "OUT:LOW:0,2000,500,500", "OUT:DP-1:1131,0,2560,1440",
              "VIEW:w:1200,100,800,600", "DRAG:w:DP-1:100,100")
    assert out[0] == "drag:w=100"


def test_the_patch_says_why():
    text = PATCH.read_text()
    assert "half on the phone" in text and "0041" in text
    assert "+  follow_moved_outputs (self);" in text
    assert "+  view_keep_off_other_outputs (self, output, x, *y);" in text
