# pocketarch-mutter 0002: the pointer of a nested session has the size of the screen it is on.
#
# GNOME on a monitor runs in mutter-devkit's window, which gets the picture as a PipeWire stream
# and the pointer beside it: its bitmap when it changed, else only its position. The window comes
# up on the phone's screen (scale 2.4 on the Edge 50 Ultra) and goes fullscreen on the monitor
# (scale 1). That renegotiates the stream, which pauses; the pointer was loaded for the new scale
# just then, while the paused source did not listen, and the bitmap for the phone's screen stayed.
#
# The real functions of meta-stream-source-virtual.c of the prepared tree are compiled for the
# host; the stream, the view and the cursor tracker around them are stand-ins.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

MUTTER = PKG / "pocketarch-mutter"
PATCH = next(MUTTER.glob("0002-stream-source-virtual-*.patch"))

FUNCTIONS = ["pointer_position_invalidated", "cursor_changed", "setup_cursor_handling",
             "meta_stream_source_virtual_enable", "meta_stream_source_virtual_disable",
             "meta_stream_source_virtual_set_cursor_metadata"]

HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <string.h>

typedef enum { META_STREAM_CURSOR_MODE_HIDDEN, META_STREAM_CURSOR_MODE_EMBEDDED,
               META_STREAM_CURSOR_MODE_METADATA } MetaStreamCursorMode;
typedef void MetaStream, MetaBackend, MetaStage, ClutterStage, ClutterStageView, ClutterCursor,
  MetaCursorRenderer;
typedef GObject MetaCursorTracker;
struct spa_meta_cursor { int unused; };

typedef struct {
  gboolean cursor_bitmap_invalid;
  struct { gboolean set; int x, y; } last_cursor_matadata;
  void *paint_watch, *skipped_watch;
  GObject *layout_binding;
  gulong position_invalidated_handler_id, cursor_changed_handler_id;
} MetaStreamSourceVirtual;
typedef MetaStreamSourceVirtual MetaStreamSource;
#define META_STREAM_SOURCE(o) (o)
#define META_STREAM_SOURCE_VIRTUAL(o) (o)
#define META_STAGE(o) (o)
#define META_EIS_VIEWPORT(o) (o)
#define CLUTTER_ACTOR(o) (o)

static int something;
static GObject *tracker;
static MetaStreamCursorMode mode;
static float scale;

#define meta_stream_source_get_stream(source) ((void) (source), (MetaStream *) &something)
#define backend_from_source(source) ((void) (source), (MetaBackend *) &something)
#define stage_from_source(source) ((void) (source), (ClutterStage *) &something)
#define view_from_source(source) ((void) (source), (ClutterStageView *) &something)
#define setup_view(source, view) ((void) (view))
#define meta_backend_get_cursor_tracker(backend) ((void) (backend), tracker)
#define meta_backend_get_cursor_renderer(backend) ((void) (backend), (MetaCursorRenderer *) &something)
#define meta_cursor_renderer_get_cursor(renderer) ((ClutterCursor *) (renderer))
#define meta_stream_get_cursor_mode(stream) ((void) (stream), mode)
#define meta_stream_is_configured(stream) ((void) (stream), TRUE)
#define meta_stream_notify_is_configured(stream) ((void) (stream))
#define meta_eis_viewport_notify_changed(viewport) ((void) (viewport))
#define meta_stage_remove_watch(stage, watch) ((void) (stage))
#define clutter_actor_queue_redraw_with_clip(actor, clip) ((void) (actor))
#define clutter_stage_view_schedule_update(view) ((void) (view))
#define clutter_stage_view_get_scale(view) ((void) (view), scale)
#define should_cursor_metadata_be_set(source) ((void) (source), TRUE)
#define get_cursor_position(source, x, y) (*(x) = 3, *(y) = 4)
#define meta_stream_source_unset_cursor_metadata(source, meta) puts ("unset")
#define meta_stream_source_set_empty_cursor_sprite_metadata(source, meta, x, y) puts ("empty")
#define meta_stream_source_set_cursor_position_metadata(source, meta, x, y) puts ("position")
#define meta_stream_source_set_cursor_sprite_metadata(source, meta, cursor, x, y, view_scale) \
  printf ("bitmap %.1f\n", view_scale)

@FUNCTIONS@

/* Each argument is a step: enable, disable, frame, change (the tracker's cursor), scale=N, embedded */
int
main (int argc, char **argv)
{
  MetaStreamSourceVirtual source = { .cursor_bitmap_invalid = TRUE };  /* as its init */
  struct spa_meta_cursor meta;

  tracker = g_object_new (G_TYPE_OBJECT, NULL);
  for (int i = 0; i < 2; i++)
    g_signal_new (i ? "position-invalidated" : "cursor-changed", G_TYPE_OBJECT,
                  G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL, G_TYPE_NONE, 0);
  mode = META_STREAM_CURSOR_MODE_METADATA;
  for (int i = 1; i < argc; i++)
    {
      if (!strcmp (argv[i], "enable"))
        meta_stream_source_virtual_enable (&source);
      else if (!strcmp (argv[i], "disable"))
        meta_stream_source_virtual_disable (&source);
      else if (!strcmp (argv[i], "frame"))
        meta_stream_source_virtual_set_cursor_metadata (&source, &meta);
      else if (!strcmp (argv[i], "change"))
        g_signal_emit_by_name (tracker, "cursor-changed");
      else if (!strcmp (argv[i], "embedded"))
        mode = META_STREAM_CURSOR_MODE_EMBEDDED;
      else if (g_str_has_prefix (argv[i], "scale="))
        scale = (float) g_ascii_strtod (argv[i] + 6, NULL);
      else
        return 2;
    }
  printf ("handlers %d\n", !!source.cursor_changed_handler_id);
  return 0;
}
"""


def function(text, name):
    """The definition of a static function, from its return type to its closing brace."""
    found = re.search(rf"^static \w+\n{name} \(.*?^}}\n", text, re.M | re.S)
    assert found, name
    return found.group(0)


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("pocketarch-mutter", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    text = (work / "src/mutter/src/backends/meta-stream-source-virtual.c").read_text()
    d = tmp_path_factory.mktemp("cursor-scale")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@FUNCTIONS@", "\n".join(function(text, f) for f in FUNCTIONS)))
    program = compile_c(d / "harness", [src], pkgs=["gobject-2.0"])

    def run(*steps):
        r = subprocess.run([str(program), *steps], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


def test_the_pointer_follows_the_scale_of_a_stream_that_paused(source):
    # The phone's screen, then the monitor: the cursor changes while the stream is paused
    assert source("scale=2.4", "enable", "frame", "frame",
                  "disable", "scale=1", "change", "enable", "frame", "frame") == [
        "bitmap 2.4", "position", "bitmap 1.0", "position", "handlers 1"]


def test_every_pause_ends_with_the_bitmap(source):
    # A fullscreen window pauses the stream twice (scale and size)
    assert source("scale=2.4", "enable", "frame", "disable", "enable", "frame",
                  "disable", "scale=1", "enable", "frame") == [
        "bitmap 2.4", "bitmap 2.4", "bitmap 1.0", "handlers 1"]


def test_a_running_stream_sends_the_bitmap_only_on_a_change(source):
    assert source("scale=1", "enable", "frame", "frame", "change", "frame", "frame") == [
        "bitmap 1.0", "position", "bitmap 1.0", "position", "handlers 1"]


def test_a_pointer_drawn_into_the_picture_is_not_followed(source):
    assert source("embedded", "scale=1", "enable") == ["handlers 0"]
    assert source("scale=1", "enable", "disable") == ["handlers 0"]


def test_pkgbuild_applies_the_patch():
    pkgbuild = (MUTTER / "PKGBUILD").read_text()
    assert pkgbuild.count(f"git apply -3 ../{PATCH.name}") == 1
    assert PATCH.name in pkgbuild.split("b2sums=")[0]
