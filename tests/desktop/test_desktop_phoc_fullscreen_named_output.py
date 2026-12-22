# A window fullscreen on a screen it named stays there.
#
# pocketarch-phoc 0066: with a monitor at the phone's port, the X desktop picked in Settings came
# up on the phone. Xwayland (rootful, -fullscreen -output DP-1) asks to be fullscreen on DP-1
# with its first commit; on map view_place_initially () (0018, 0020, 0026) moved every new
# window to the screen of the last tap, the phone where Settings was. A window that named the
# output of its fullscreen request now stays there; one that named none (Firefox restoring
# itself fullscreen) still goes where the user last tapped or clicked. The harness runs the
# prepared tree's view_place_initially (), compiled against GLib with stand-ins that log what
# it does to the window.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0066-view-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


HARNESS = r"""
#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { const char *name; gboolean phone; } PhocOutput;
typedef struct { int dummy; } PhocServer;
typedef struct { gboolean auto_maximize; } PhocDesktop;
typedef struct { int dummy; } PhocInput;
typedef struct { int dummy; } PhocSeat;
typedef struct _PhocView PhocView;
typedef struct { gboolean (*want_auto_maximize) (PhocView *self); } PhocViewClass;
typedef struct { gboolean fullscreen_output_named; } PhocViewPrivate;
struct _PhocView {
  PhocView *parent;
  PhocOutput *output;
  gboolean fullscreen, floating;
  PhocViewPrivate priv;
};

static PhocServer the_server;
static PhocDesktop the_desktop;
static PhocInput the_input;
static PhocSeat the_seat;
static PhocOutput *last_press;

static gboolean want_auto_maximize (PhocView *self) { return self->parent == NULL; }
static PhocViewClass the_class = { want_auto_maximize };
#define PHOC_VIEW_GET_CLASS(v) (&the_class)

static PhocServer *phoc_server_get_default (void) { return &the_server; }
static PhocDesktop *phoc_server_get_desktop (PhocServer *s) { return &the_desktop; }
static PhocInput *phoc_server_get_input (PhocServer *s) { return &the_input; }
static PhocSeat *phoc_input_get_last_active_seat (PhocInput *i) { return &the_seat; }
static PhocOutput *view_output_of_last_press (PhocSeat *s) { return last_press; }
static PhocViewPrivate *phoc_view_get_instance_private (PhocView *v) { return &v->priv; }
static gboolean phoc_view_is_fullscreen (PhocView *v) { return v->fullscreen; }
static gboolean phoc_view_is_floating (PhocView *v) { return v->floating; }
static PhocOutput *phoc_view_get_output (PhocView *v) { return v->output; }
static gboolean view_output_is_phone (PhocOutput *o) { return o->phone; }
static gboolean phoc_desktop_get_auto_maximize (PhocDesktop *d) { return d->auto_maximize; }
static void view_float_on_output (PhocView *v, PhocOutput *o) { printf ("float:%s\n", o->name); }
static void phoc_view_maximize (PhocView *v, PhocOutput *o) { printf ("maximize:%s\n", o->name); }
static void view_center (PhocView *v, PhocOutput *o) { printf ("center:%s\n", o ? o->name : "-"); }
static void
phoc_view_move_to_output (PhocView *v, PhocOutput *o)
{
  printf ("move:%s\n", o->name);
}

@PLACE@

/* argv: the screen of the last tap (DSI-1, DP-1), the window's screen, its state (full,
 * full-named, max, float). Prints what view_place_initially () did, "stay" for nothing. */
int
main (int argc, char **argv)
{
  PhocOutput phone = { "DSI-1", TRUE }, monitor = { "DP-1", FALSE };
  PhocView view = { 0 };

  last_press = g_str_equal (argv[1], "DSI-1") ? &phone : &monitor;
  view.output = g_str_equal (argv[2], "DSI-1") ? &phone : &monitor;
  view.fullscreen = g_str_has_prefix (argv[3], "full");
  view.priv.fullscreen_output_named = g_str_equal (argv[3], "full-named");
  view.floating = g_str_equal (argv[3], "float");
  view_place_initially (&view);
  printf ("stay\n");
  return 0;
}
"""


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("phoc")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return (work / "src" / "phoc" / "src" / "view.c").read_text()


@pytest.fixture(scope="module")
def place(prepared, tmp_path_factory):
    code = HARNESS.replace("@PLACE@", block(prepared, "static void\nview_place_initially (",
                                            "\n}\n"))
    d = tmp_path_factory.mktemp("place")
    (d / "harness.c").write_text(code)
    program = compile_c(d / "harness", [d / "harness.c"], pkgs=["glib-2.0"])

    def run(last_press, output, state):
        r = subprocess.run([str(program), last_press, output, state], capture_output=True,
                           text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return r.stdout.split()[0]
    return run


def test_the_x_desktop_stays_on_the_monitor_it_named(place):
    # Picked in Settings on the phone: Xwayland asked for DP-1, and DP-1 it stays on
    assert place("DSI-1", "DP-1", "full-named") == "stay"


def test_a_fullscreen_window_that_named_no_screen_comes_to_the_last_tap(place):
    # Firefox restoring itself fullscreen, from the layout's origin (the phone)
    assert place("DP-1", "DSI-1", "full") == "move:DP-1"


def test_other_windows_are_placed_as_before(place):
    assert place("DSI-1", "DP-1", "max") == "maximize:DSI-1"
    assert place("DP-1", "DSI-1", "max") == "float:DP-1"
    assert place("DP-1", "DSI-1", "float") == "float:DP-1"


def test_set_fullscreen_remembers_whether_the_client_named_the_output(prepared):
    body = block(prepared, "phoc_view_set_fullscreen (PhocView *self, bool fullscreen, PhocOutput *output)\n{",
                 "\n}\n")
    fullscreen = body[body.index("  if (fullscreen) {"):]
    # Before the output given defaults to the view's own
    named = fullscreen.index("priv->fullscreen_output_named = output != NULL;")
    assert named < fullscreen.index("if (output == NULL)\n      output = phoc_view_get_output (self);")
    assert "gboolean       fullscreen_output_named;" in prepared


def test_pkgbuild_applies_the_patch_after_the_placement():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d \S+ -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied.index("0066") > max(applied.index(n) for n in ("0018", "0020", "0026"))
    assert pkgbuild.count(PATCH.name) == 2  # in source=() and in prepare()


def test_the_patch_says_why():
    text = PATCH.read_text()
    assert "-fullscreen -output DP-1" in text and "last tap" in text
    assert "+  if (phoc_view_is_fullscreen (self) && priv->fullscreen_output_named)" in text
