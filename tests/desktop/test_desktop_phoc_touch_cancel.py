# pocketarch-phoc 0067: the first tap after waking up got lost. libinput cancels the touches of a
# device it suspends, which happens on every session pause around a suspend; phoc did not listen to
# the cursor's touch_cancel, so the point stayed tracked in phoc and in the wlr_seat, and the next
# touch with its slot was dropped as already down ("Touch point 0 already tracked", wlroots: "could
# not create touch point"). Only the tap after it reached the lock screen's keypad.
#
# A cancelled touch now ends like a lifted finger (its gestures, a move it drove, the client gets
# wl_touch.cancel), without counting as activity. A slot down again ends its stale point first.
# cursor.c's phoc_cursor_handle_touch_cancel (), handle_touch_cancel () and the new block of
# phoc_cursor_handle_touch_down () are compiled for the host as they are in the prepared tree,
# against GLib with small stand-ins for wlroots and the rest of phoc.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0067-cursor-*.patch"))


def block(text, start, end):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def test_pkgbuild_applies_it_after_0066_and_bumps_pkgrel():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0066") + 1] == "0067"
    assert pkgbuild.count(PATCH.name) == 2      # source and prepare()
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 44


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-touch-cancel")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc" / "src"


HARNESS = r"""
#include <glib.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define wl_container_of(ptr, sample, member) \
  (__typeof__ (sample)) ((char *) (ptr) - offsetof (__typeof__ (*sample), member))
#define PHOC_CURSOR(p) ((PhocCursor *) (p))

struct wl_listener { void *notify; };
struct wlr_touch { int unused; };
struct wlr_touch_down_event { struct wlr_touch *touch; uint32_t time_msec; int32_t touch_id; };
struct wlr_touch_cancel_event { struct wlr_touch *touch; uint32_t time_msec; int32_t touch_id; };
struct wlr_surface { int client; };
/* client -1: a client without a wl_seat of its own, a cancel cannot reach it */
struct wlr_touch_point { int used; int32_t touch_id; struct wlr_surface *surface; int client; };
struct wlr_seat { struct wlr_touch_point points[4]; };
typedef struct { struct wlr_seat *seat; int touch_id; } PhocSeat;
typedef enum { PHOC_CURSOR_PASSTHROUGH, PHOC_CURSOR_MOVE } PhocCursorMode;
typedef struct { void *view; } PhocViewState;
typedef struct {
  PhocCursorMode mode;
  int grab_touch_id;
  PhocViewState view_state;
  GHashTable *touch_points;
} PhocCursorPrivate;
typedef struct { PhocSeat *seat; struct wl_listener touch_cancel; PhocCursorPrivate priv; } PhocCursor;
typedef struct { double lx, ly; } PhocTouchPoint;
typedef enum { PHOC_EVENT_TOUCH_BEGIN, PHOC_EVENT_TOUCH_CANCEL } PhocEventType;

static PhocCursorPrivate *phoc_cursor_get_instance_private (PhocCursor *self) { return &self->priv; }
static PhocTouchPoint *phoc_cursor_get_touch_point (PhocCursor *self, int touch_id)
{
  return g_hash_table_lookup (self->priv.touch_points, GINT_TO_POINTER (touch_id));
}
static void phoc_cursor_remove_touch_point (PhocCursor *self, int touch_id)
{
  g_assert (g_hash_table_remove (self->priv.touch_points, GINT_TO_POINTER (touch_id)));
}
static void handle_gestures_for_event_at (PhocCursor *self, double lx, double ly,
                                          PhocEventType type, gpointer event, gsize size)
{
  g_assert (size == sizeof (struct wlr_touch_cancel_event));
  printf ("gesture %s %d at %.0f,%.0f\n", type == PHOC_EVENT_TOUCH_CANCEL ? "cancel" : "other",
          ((struct wlr_touch_cancel_event *) event)->touch_id, lx, ly);
}
static void phoc_cursor_submit_pending_view_state_change (PhocCursor *self) { printf ("submit view\n"); }
static void phoc_cursor_update_focus (PhocCursor *self) { printf ("update focus\n"); }
static void phoc_seat_notify_activity (PhocSeat *seat) { printf ("activity\n"); }
static struct wlr_touch_point *wlr_seat_touch_get_point (struct wlr_seat *seat, int32_t touch_id)
{
  for (int i = 0; i < 4; i++)
    if (seat->points[i].used && seat->points[i].touch_id == touch_id)
      return &seat->points[i];
  return NULL;
}
/* wlr_seat_touch_notify_cancel (): every point of the client ends */
static void send_touch_cancel (PhocSeat *seat, struct wlr_surface *surface)
{
  printf ("wl_touch.cancel to client %d\n", surface->client);
  if (surface->client < 0)
    return;
  for (int i = 0; i < 4; i++)
    if (seat->seat->points[i].used && seat->seat->points[i].client == surface->client)
      seat->seat->points[i].used = 0;
}
static uint32_t wlr_seat_touch_notify_up (struct wlr_seat *seat, uint32_t time, int32_t touch_id)
{
  struct wlr_touch_point *point = wlr_seat_touch_get_point (seat, touch_id);

  printf ("up %d at %u\n", touch_id, time);
  point->used = 0;
  return 1;
}

@CANCEL@

static void
stale_check (PhocCursor *self, PhocSeat *seat, struct wlr_touch_down_event *event)
{
@STALE@
}

static int
count_seat (struct wlr_seat *seat)
{
  int n = 0;

  for (int i = 0; i < 4; i++)
    n += seat->points[i].used;
  return n;
}

/*
 * argv[1]: the scenario. A phoc touch point and a seat point at slot 0 (client 1) unless the
 * scenario says otherwise; then a cancel (cancel-*) or a down (down-*) on slot 0 at time 42.
 */
int
main (int argc, char **argv)
{
  const char *s = argv[1];
  struct wlr_seat wlr_seat = { 0 };
  PhocSeat seat = { &wlr_seat, -1 };
  PhocCursor cursor = { &seat };
  struct wlr_touch touch;
  struct wlr_surface surface = { 1 }, other = { 2 };
  PhocTouchPoint tp0 = { 100, 200 }, tp1 = { 300, 400 };

  cursor.priv.touch_points = g_hash_table_new (NULL, NULL);
  cursor.priv.grab_touch_id = -1;

  if (!g_str_has_suffix (s, "-unknown") && !g_str_has_suffix (s, "-seat-only") &&
      strcmp (s, "down-fresh") != 0)
    g_hash_table_insert (cursor.priv.touch_points, GINT_TO_POINTER (0), &tp0);
  if (!g_str_has_suffix (s, "-unknown") && strcmp (s, "down-fresh") != 0)
    wlr_seat.points[0] = (struct wlr_touch_point) { 1, 0, &surface, 1 };
  if (strcmp (s, "cancel-no-surface") == 0)
    wlr_seat.points[0].surface = NULL;
  if (strcmp (s, "cancel-no-seat-client") == 0)
    surface.client = -1;
  if (strcmp (s, "cancel-two-fingers") == 0 || strcmp (s, "cancel-other-client") == 0) {
    g_hash_table_insert (cursor.priv.touch_points, GINT_TO_POINTER (1), &tp1);
    wlr_seat.points[1] = (struct wlr_touch_point) { 1, 1, &surface, 1 };
    if (strcmp (s, "cancel-other-client") == 0)
      wlr_seat.points[1] = (struct wlr_touch_point) { 1, 1, &other, 2 };
  }
  if (strcmp (s, "cancel-seat-touch") == 0)
    seat.touch_id = 0;
  if (strcmp (s, "cancel-grab") == 0 || strcmp (s, "cancel-other-grab") == 0) {
    cursor.priv.mode = PHOC_CURSOR_MOVE;
    cursor.priv.grab_touch_id = strcmp (s, "cancel-grab") == 0 ? 0 : 1;
    cursor.priv.view_state.view = &tp1;
  }

  if (g_str_has_prefix (s, "cancel")) {
    struct wlr_touch_cancel_event event = { &touch, 42, 0 };
    void (*notify) (struct wl_listener *, void *) = handle_touch_cancel;

    notify (&cursor.touch_cancel, &event);
  } else {
    struct wlr_touch_down_event event = { &touch, 42, 0 };

    stale_check (&cursor, &seat, &event);
  }

  printf ("phoc=%u seat=%d seat.touch_id=%d mode=%d grab=%d\n",
          g_hash_table_size (cursor.priv.touch_points), count_seat (&wlr_seat), seat.touch_id,
          cursor.priv.mode, cursor.priv.grab_touch_id);
  return 0;
}
"""


@pytest.fixture(scope="module")
def harness(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("touch-cancel")
    text = (prepared / "cursor.c").read_text()
    cancel = block(text, "/*\n * Plinius: a touch point that ends without lifting",
                   "  phoc_cursor_handle_touch_cancel (self, data);\n}\n")
    down = block(text, "void\nphoc_cursor_handle_touch_down (", "\n}\n")
    stale = block(down, "  /* Plinius: a slot goes down only once",
                  "    phoc_cursor_handle_touch_cancel (self, &cancel);\n  }\n")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CANCEL@", cancel).replace("@STALE@", stale))
    return compile_c(d / "harness", [src], pkgs=["glib-2.0"])


def run(harness, scenario):
    r = subprocess.run([str(harness), scenario], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip().splitlines(), r.stderr


def test_a_cancelled_touch_ends_in_phoc_and_in_the_seat_without_activity(harness):
    # The session pause of a suspend: the finger's point must not outlive it
    out, _ = run(harness, "cancel")
    assert out == ["gesture cancel 0 at 100,200",
                   "wl_touch.cancel to client 1",
                   "phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]
    assert "activity" not in out


def test_a_cancel_for_a_touch_phoc_never_took_does_nothing(harness):
    # A touch on the dozing panel was ignored on its way down (0016), its cancel goes nowhere too
    out, _ = run(harness, "cancel-unknown")
    assert out == ["phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]


def test_a_point_whose_surface_went_away_ends_as_a_plain_up(harness):
    out, _ = run(harness, "cancel-no-surface")
    assert out == ["gesture cancel 0 at 100,200", "up 0 at 42",
                   "phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]


def test_a_point_the_cancel_cannot_end_ends_as_a_plain_up(harness):
    out, _ = run(harness, "cancel-no-seat-client")
    assert out == ["gesture cancel 0 at 100,200", "wl_touch.cancel to client -1", "up 0 at 42",
                   "phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]


def test_the_cancel_ends_all_of_the_client_s_points_and_none_of_another_client(harness):
    # wl_touch.cancel is per client; phoc keeps its own other point, whose up then finds no seat
    # point and goes nowhere, as for a cancelled gesture
    out, _ = run(harness, "cancel-two-fingers")
    assert out[-1] == "phoc=1 seat=0 seat.touch_id=-1 mode=0 grab=-1"
    out, _ = run(harness, "cancel-other-client")
    assert out[-1] == "phoc=1 seat=1 seat.touch_id=-1 mode=0 grab=-1"


def test_the_seat_s_own_touch_is_given_up(harness):
    out, _ = run(harness, "cancel-seat-touch")
    assert out[-1] == "phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"


def test_a_move_the_cancelled_touch_drove_ends_and_one_of_another_touch_goes_on(harness):
    out, _ = run(harness, "cancel-grab")
    assert out[1:] == ["submit view", "update focus", "wl_touch.cancel to client 1",
                       "phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]
    out, _ = run(harness, "cancel-other-grab")
    assert "submit view" not in out
    assert out[-1] == "phoc=0 seat=0 seat.touch_id=-1 mode=1 grab=1"


def test_a_slot_down_again_ends_its_stale_point_first(harness):
    # The lost tap: before, phoc only logged "already tracked" and wlroots dropped the down
    out, err = run(harness, "down-again")
    assert out == ["gesture cancel 0 at 100,200", "wl_touch.cancel to client 1",
                   "phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]
    assert "Touch point 0 down again, ending its stale one" in err


def test_a_stale_point_only_in_the_seat_ends_too(harness):
    out, err = run(harness, "down-seat-only")
    assert out == ["wl_touch.cancel to client 1", "phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]
    assert "down again" in err


def test_a_fresh_down_goes_on_as_before(harness):
    out, err = run(harness, "down-fresh")
    assert out == ["phoc=0 seat=0 seat.touch_id=-1 mode=0 grab=-1"]
    assert "down again" not in err


def test_the_cursor_listens_to_touch_cancel_for_its_whole_life(prepared):
    text = (prepared / "cursor.c").read_text()
    constructed = block(text, "phoc_cursor_constructed (GObject *object)", "\n}\n")
    assert "wl_signal_add (&wlr_cursor->events.touch_cancel, &self->touch_cancel);" in constructed
    assert "self->touch_cancel.notify = handle_touch_cancel;" in constructed
    finalize = block(text, "phoc_cursor_finalize (GObject *object)", "\n}\n")
    assert "wl_list_remove (&self->touch_cancel.link);" in finalize
    assert "struct wl_listener                touch_cancel;" in (prepared / "cursor.h").read_text()


def test_the_stale_check_comes_before_the_new_point_is_added(prepared):
    text = (prepared / "cursor.c").read_text()
    down = block(text, "void\nphoc_cursor_handle_touch_down (", "\n}\n")
    assert down.index("phoc_cursor_handle_touch_cancel (self, &cancel);") < \
        down.index("touch_point = phoc_cursor_add_touch_point (self, event);")
