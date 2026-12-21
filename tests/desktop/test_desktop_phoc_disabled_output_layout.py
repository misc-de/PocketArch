# An output that phoc.ini turns off stays out of the layout, so it is no screen beside the phone.
#
# pocketarch-phoc 0064: phoc_output_initable_init () puts an output into the layout only if
# phoc_output_fill_state () turns it on. The Edge 50 Ultra's display driver lists two writeback
# connectors (Virtual-1, Virtual-2) besides its panel; turned off, they still lay in the layout,
# 0046 took them for screens beside the built-in panel and kept auto-maximize off: every window
# on the phone floated. The harness runs the prepared tree's code (the start of
# phoc_output_fill_state () up to its decision to turn the output on, the lines of
# phoc_output_initable_init () that place the output, phoc_output_set_layout_pos () and
# has_screen_beside_builtin () of 0046), compiled against GLib and wayland-util with stand-ins
# for wlroots' state and layout.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0064-output-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def run(program, *args):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def test_pkgbuild_applies_the_patch_last():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d \S+ -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert "0064" in applied and applied.index("0064") > applied.index("0063")
    assert pkgbuild.count(PATCH.name) == 2  # in source=() and in prepare()


HARNESS = r"""
#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <wayland-util.h>

/* wlroots: an output's pending state and the layout, as far as the code below uses them */
struct wlr_output_state { bool enabled; };
struct wlr_box { int x, y, width, height; };
struct wlr_output { const char *name; int in_layout, x, y, width; };
struct wlr_output_layout { int next_x; };

static void wlr_output_state_init (struct wlr_output_state *s) { s->enabled = false; }
static void wlr_output_state_set_enabled (struct wlr_output_state *s, bool e) { s->enabled = e; }
static void
wlr_output_layout_add (struct wlr_output_layout *l, struct wlr_output *o, int x, int y)
{
  o->in_layout = 1;
  o->x = x;
  o->y = y;
  if (x + o->width > l->next_x)
    l->next_x = x + o->width;
}
static void
wlr_output_layout_add_auto (struct wlr_output_layout *l, struct wlr_output *o)
{
  wlr_output_layout_add (l, o, l->next_x, 0);
}
static void *
wlr_output_layout_get (struct wlr_output_layout *l, struct wlr_output *o)
{
  return o->in_layout ? o : NULL;
}
static void
wlr_output_layout_get_box (struct wlr_output_layout *l, struct wlr_output *o, struct wlr_box *b)
{
  *b = (struct wlr_box) { 0 };
  if (o->in_layout)
    *b = (struct wlr_box) { o->x, o->y, o->width, 1 };
}

typedef struct { gboolean enable; int x, y; } PhocOutputConfig;
typedef struct { struct wl_list link; struct wlr_output *wlr_output; int lx, ly; gboolean placed; } PhocOutput;
typedef struct { int dummy; } PhocOutputPrivate;
typedef struct { struct wl_list outputs; struct wlr_output_layout *layout; } PhocDesktop;
typedef struct { int dummy; } PhocServer;

static PhocOutputPrivate the_output_priv;
static PhocServer the_server;
static PhocDesktop the_desktop;
static struct wlr_output_layout the_layout;

static PhocOutputPrivate *phoc_output_get_instance_private (PhocOutput *o) { return &the_output_priv; }
static PhocServer *phoc_server_get_default (void) { return &the_server; }
static PhocDesktop *phoc_server_get_desktop (PhocServer *s) { return &the_desktop; }
static struct wlr_output *phoc_output_get_wlr_output (PhocOutput *o) { return o->wlr_output; }
static void *wlr_output_preferred_mode (struct wlr_output *o) { return NULL; }
static PhocOutput *
phoc_desktop_get_builtin_output (PhocDesktop *self)
{
  PhocOutput *output;

  wl_list_for_each (output, &self->outputs, link) {
    if (g_str_has_prefix (output->wlr_output->name, "DSI-"))
      return output;
  }
  return NULL;
}

/* phoc_output_fill_state () of the prepared tree up to its decision to turn the output on */
static void
phoc_output_fill_state (PhocOutput *self, PhocOutputConfig *output_config,
                        struct wlr_output_state *pending)
{
  PhocOutputPrivate *priv = phoc_output_get_instance_private (self);
  @FILL@
  (void) priv;
  (void) preferred_mode;
  (void) enable;
}

@LAYOUT_POS@

@BESIDE@

/* The lines of phoc_output_initable_init () that place a new output */
static void
output_init (PhocOutput *self, PhocOutputConfig *output_config)
{
  struct wlr_output_state pending;

  @INIT@
}

/* argv: outputs in the order the driver lists them, NAME[:off][:x,y]; "on:NAME" turns one on
 * later over output management (which places it with phoc_output_set_layout_pos ()). Prints
 * each output with whether it lies in the layout, then whether a screen lies beside the panel. */
int
main (int argc, char **argv)
{
  PhocOutput outputs[8] = { 0 };
  struct wlr_output wlr_outputs[8] = { 0 };
  PhocOutputConfig configs[8] = { 0 };
  int n = 0;

  the_desktop.layout = &the_layout;
  wl_list_init (&the_desktop.outputs);
  for (int i = 1; i < argc; i++) {
    if (g_str_has_prefix (argv[i], "on:")) {
      for (int j = 0; j < n; j++) {
        if (g_str_equal (wlr_outputs[j].name, argv[i] + 3)) {
          configs[j].enable = TRUE;
          phoc_output_set_layout_pos (&outputs[j], &configs[j]);
        }
      }
      continue;
    }

    g_auto (GStrv) parts = g_strsplit (argv[i], ":", -1);
    PhocOutputConfig *config = NULL;

    wlr_outputs[n].name = g_strdup (parts[0]);
    wlr_outputs[n].width = 500;
    outputs[n].wlr_output = &wlr_outputs[n];
    configs[n] = (PhocOutputConfig) { .enable = TRUE, .x = -1, .y = -1 };
    for (int k = 1; parts[k]; k++) {
      config = &configs[n];
      if (g_str_equal (parts[k], "off"))
        config->enable = FALSE;
      else
        sscanf (parts[k], "%d,%d", &config->x, &config->y);
    }
    wl_list_insert (the_desktop.outputs.prev, &outputs[n].link);
    output_init (&outputs[n], config);
    n++;
  }
  for (int j = 0; j < n; j++)
    printf ("%s=%s\n", wlr_outputs[j].name, wlr_outputs[j].in_layout ? "layout" : "out");
  printf ("beside=%d\n", has_screen_beside_builtin (&the_desktop));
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
    output = (src / "output.c").read_text()
    desktop = (src / "desktop.c").read_text()

    fill = block(block(output, "\nphoc_output_fill_state (PhocOutput", "\n}\n"),
                 "  struct wlr_output_mode *preferred_mode", "    enable = TRUE;\n  }\n")
    code = (HARNESS
            .replace("@FILL@", fill.replace("struct wlr_output_mode *", "void *"))
            .replace("@LAYOUT_POS@", block(output, "static void\nphoc_output_set_layout_pos (",
                                           "\n}\n"))
            .replace("@BESIDE@", block(desktop, "static gboolean\nhas_screen_beside_builtin (",
                                       "\n}\n"))
            .replace("@INIT@", block(output, "  phoc_output_fill_state (self, output_config, &pending);",
                                     "    phoc_output_set_layout_pos (self, output_config);\n")))
    d = tmp_path_factory.mktemp("layout")
    (d / "harness.c").write_text(code)
    return compile_c(d / "harness", [d / "harness.c"], pkgs=["glib-2.0", "wayland-server"])


def test_the_ultra_s_writeback_connectors_are_no_screen_beside_the_panel(harness):
    # As the Edge 50 Ultra's driver lists them, with its phoc.ini (panel at 0,0, both off)
    assert run(harness, "Virtual-1:off", "Virtual-2:off", "DSI-1:0,0") == [
        "Virtual-1=out", "Virtual-2=out", "DSI-1=layout", "beside=0"]


def test_outputs_without_a_config_or_turned_on_still_get_into_the_layout(harness):
    assert run(harness, "DSI-1") == ["DSI-1=layout", "beside=0"]
    # A monitor on a cable or the desktop's virtual screen next to the phone
    assert run(harness, "DSI-1:0,0", "HDMI-A-1") == ["DSI-1=layout", "HDMI-A-1=layout", "beside=1"]
    assert run(harness, "DSI-1:0,0", "HEADLESS-1:600,0") == [
        "DSI-1=layout", "HEADLESS-1=layout", "beside=1"]


def test_an_output_turned_off_at_start_gets_there_once_turned_on(harness):
    assert run(harness, "DSI-1:0,0", "HDMI-A-1:off", "on:HDMI-A-1") == [
        "DSI-1=layout", "HDMI-A-1=layout", "beside=1"]


def test_the_patch_says_why(harness):
    text = PATCH.read_text()
    assert "Virtual-1" in text and "0046" in text
    assert "+  if (pending.enabled)\n+    phoc_output_set_layout_pos (self, output_config);" in text
