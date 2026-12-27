# pocketarch-phoc 0068/0069: a glance at the always-on display on a panel without a low-power mode
# (Edge 50 Ultra). Phosh asks for the power mode "glance" of our extension of
# wlr-output-power-management: the panel comes on, but only for the always-on display, and is
# reported as dozing.
#
# The functions of output.c that decide on it are compiled for the host as they are in the prepared
# tree, with small stand-ins for wlroots: what a power mode request does to the output, and which
# frames go out. The protocol is checked with wayland-scanner's own code.

import re
import shutil
import subprocess

import pytest

from conftest import compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

PROTOCOL = "wlr-output-power-management-unstable-v1.xml"

HARNESS = r"""
#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "power-protocol.h"

#define PHOC_IS_OUTPUT(o) ((o) != NULL)
#define ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY 3
#define PHOC_LAYER_SURFACE(s) ((PhocLayerSurface *) (s))

struct wlr_output { const char *name; bool enabled; void *data; };
struct wlr_output_state { bool enabled; };
struct wlr_output_power_v1_set_mode_event { struct wlr_output *output; int mode; };
struct wlr_surface { const char *namespace; };
struct wlr_layer_surface_v1 { struct wlr_surface *surface; };
typedef struct { struct wlr_layer_surface_v1 *layer_surface; gboolean mapped; } PhocLayerSurface;
typedef struct { gboolean doze_showed_aod; } PhocOutputPrivate;
typedef struct { struct wlr_output *wlr_output; } PhocOutput;

static PhocOutputPrivate private;
static GQueue overlay = G_QUEUE_INIT;
static bool is_drm = true, panel_dozes, doze, commit_fails;

static PhocOutputPrivate *phoc_output_get_instance_private (PhocOutput *o) { return &private; }
static GQueue *phoc_output_get_layer_surfaces_for_layer (PhocOutput *o, int layer) { return &overlay; }
static gboolean surface_draws_while_dozing (struct wlr_surface *s)
{
  return strcmp (s->namespace, "phosh aod") == 0;
}
static bool wlr_output_is_drm (struct wlr_output *o) { return is_drm; }
static bool wlr_drm_connector_supports_doze (struct wlr_output *o) { return panel_dozes; }
static bool wlr_drm_connector_get_doze (struct wlr_output *o) { return doze; }
static void wlr_drm_connector_set_doze (struct wlr_output *o, bool on) { doze = on; }
static void phoc_output_damage_whole (PhocOutput *o) { printf ("damage "); }
static void wlr_output_state_init (struct wlr_output_state *s) { }
static void wlr_output_state_finish (struct wlr_output_state *s) { }
static void wlr_output_state_set_enabled (struct wlr_output_state *s, bool on) { s->enabled = on; }
static bool wlr_output_commit_state (struct wlr_output *o, struct wlr_output_state *s)
{
  if (commit_fails)
    return false;
  o->enabled = s->enabled;
  return true;
}
gboolean phoc_output_supports_doze (PhocOutput *self);
gboolean phoc_output_is_awake (PhocOutput *self);
gboolean phoc_output_is_glancing (PhocOutput *self);

@CODE@

static void
map (const char *namespace, gboolean mapped)
{
  PhocLayerSurface *s = g_new0 (PhocLayerSurface, 1);

  s->layer_surface = g_new0 (struct wlr_layer_surface_v1, 1);
  s->layer_surface->surface = g_new0 (struct wlr_surface, 1);
  s->layer_surface->surface->namespace = namespace;
  s->mapped = mapped;
  g_queue_push_tail (&overlay, s);
}

/* argv: panel-dozes, no-drm, commit-fails; off, on, doze, glance: a request; frame: whether one
 * goes out; map:NAME, unmapped:NAME: a surface on top; gone: the topmost surface goes */
int
main (int argc, char **argv)
{
  struct wlr_output wlr_output = { "DSI-1", true };
  PhocOutput output = { &wlr_output };

  wlr_output.data = &output;
  for (int i = 1; i < argc; i++) {
    const char *a = argv[i];
    int mode = !strcmp (a, "off") ? ZWLR_OUTPUT_POWER_V1_MODE_OFF :
      !strcmp (a, "on") ? ZWLR_OUTPUT_POWER_V1_MODE_ON :
      !strcmp (a, "doze") ? ZWLR_OUTPUT_POWER_V1_MODE_DOZE :
      !strcmp (a, "glance") ? ZWLR_OUTPUT_POWER_V1_MODE_GLANCE : -1;

    if (!strcmp (a, "panel-dozes")) {
      panel_dozes = true;
    } else if (!strcmp (a, "no-drm")) {
      is_drm = false;
    } else if (!strcmp (a, "commit-fails")) {
      commit_fails = true;
    } else if (!strcmp (a, "frame")) {
      printf ("frame=%s\n", doze_holds_frame (&output) ? "held" : "out");
    } else if (g_str_has_prefix (a, "map:")) {
      map (a + 4, TRUE);
    } else if (g_str_has_prefix (a, "unmapped:")) {
      map (a + 9, FALSE);
    } else if (!strcmp (a, "gone")) {
      g_queue_pop_tail (&overlay);
    } else {
      struct wlr_output_power_v1_set_mode_event event = { &wlr_output, mode };

      phoc_output_handle_output_power_manager_set_mode (NULL, &event);
      printf ("%s: enabled=%d doze=%d awake=%d glancing=%d\n", a, wlr_output.enabled, doze,
              phoc_output_is_awake (&output), phoc_output_is_glancing (&output));
    }
  }
  return 0;
}
"""


def function(text, name):
    """The definition of name with its return type, up to the closing brace"""
    m = re.search(r"^(?:static )?\w+\n" + name + r" \(.*?^}\n", text, re.M | re.S)
    assert m, name
    return m[0]


@pytest.fixture(scope="module")
def phoc(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-glance")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src/phoc"


@pytest.fixture(scope="module")
def scanned(phoc, tmp_path_factory):
    if not shutil.which("wayland-scanner"):
        pytest.skip("no wayland-scanner")
    d = tmp_path_factory.mktemp("glance")
    subprocess.run(["wayland-scanner", "server-header", phoc / "protocols" / PROTOCOL, d / "power-protocol.h"],
                   check=True)
    return d


@pytest.fixture(scope="module")
def output(phoc, scanned):
    text = (phoc / "src/output.c").read_text()
    code = "\n".join(function(text, name) for name in (
        "phoc_output_supports_doze", "phoc_output_is_awake", "phoc_output_is_glancing", "doze_holds_frame",
        "phoc_output_handle_output_power_manager_set_mode"))
    src = scanned / "glance.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    exe = compile_c(scanned / "glance", [src], pkgs=["glib-2.0", "wayland-server"])

    def run(*args):
        r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return r.stdout.splitlines()
    return run


def test_a_glance_switches_the_panel_on_for_the_always_on_display(output):
    out = output("doze", "glance", "frame", "map:phosh lockscreen", "frame", "map:phosh aod", "frame",
                 "doze")
    assert out == [
        "doze: enabled=0 doze=0 awake=0 glancing=0",        # the panel cannot: off
        "damage glance: enabled=1 doze=1 awake=0 glancing=1",
        "frame=held", "frame=held",                         # neither what was there nor the lock screen
        "frame=out",
        "doze: enabled=0 doze=0 awake=0 glancing=0",        # over: off again
    ]


def test_the_lock_screen_does_not_flash_up_during_a_glance(output):
    # The phone locks: the lock screen maps above, the always-on display is made anew on top
    assert output("off", "glance", "map:phosh aod", "frame", "map:phosh lockscreen", "frame", "gone",
                  "unmapped:phosh lockscreen", "frame")[2:] == ["frame=out", "frame=held", "frame=out"]


def test_waking_from_a_glance_shows_everything(output):
    out = output("off", "glance", "on", "frame")
    # The panel stays on and is only drawn anew, without a modeset
    assert out[-2:] == ["damage on: enabled=1 doze=0 awake=1 glancing=0", "frame=out"]


def test_a_panel_with_a_low_power_mode_gets_into_it_with_its_first_frame(output):
    out = output("panel-dozes", "doze", "frame", "map:phosh aod", "frame", "gone", "frame")
    assert out == ["damage doze: enabled=1 doze=1 awake=0 glancing=0", "frame=out", "frame=out", "frame=held"]
    # Asked for a glance it dozes
    assert output("panel-dozes", "off", "glance")[-1] == "damage glance: enabled=1 doze=1 awake=0 glancing=0"


def test_a_glance_needs_a_real_panel(output):
    assert output("no-drm", "glance") == ["glance: enabled=0 doze=0 awake=0 glancing=0"]


def test_a_glance_the_panel_refuses_leaves_it_off(output):
    assert output("off", "commit-fails", "glance")[-1].startswith("glance: enabled=0")


def test_only_clients_of_version_2_may_ask_for_it(phoc, scanned):
    """An older phoc ends a client that asks for a mode it doesn't know, so Phosh looks at the version"""
    wlroots = next((phoc / "subprojects").glob("wlroots-*"))
    ours, theirs = (phoc / "protocols" / PROTOCOL).read_text(), (wlroots / "protocol" / PROTOCOL).read_text()
    for xml in (ours, theirs):
        assert re.findall(r'<interface name="(\w+)" version="(\d)"', xml) == [
            ("zwlr_output_power_manager_v1", "2"), ("zwlr_output_power_v1", "2")]
        assert re.search(r'<entry name="glance" value="3" since="2"', xml)
        assert re.search(r'<entry name="doze" value="2"\n', xml)
    manager = (wlroots / "types/wlr_output_power_management_v1.c").read_text()
    assert "#define OUTPUT_POWER_MANAGER_V1_VERSION 2\n" in manager
    src = scanned / "version.c"
    subprocess.run(["wayland-scanner", "server-header", wlroots / "protocol" / PROTOCOL,
                    scanned / "wlroots-protocol.h"], check=True)
    # The enum's validator, which wlroots asks, comes with its own switch
    src.write_text('#include <stdio.h>\n#include <stdbool.h>\n'
                   '#include "wlroots-protocol.h"\n'
                   'int main(void) { for (int v = 1; v <= 2; v++) for (int m = 0; m < 5; m++) '
                   'printf("%d", zwlr_output_power_v1_mode_is_valid(m, v)); return 0; }\n')
    exe = compile_c(scanned / "version", [src], pkgs=["wayland-server"])
    assert subprocess.run([str(exe)], capture_output=True, text=True).stdout == "11100" "11110"
