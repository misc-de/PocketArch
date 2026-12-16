# pocketarch-phoc 0056: the power button in the greeter. phoc offers clients a keyboard only for
# devices udev calls one; the phone's buttons are keys to udev (ID_INPUT_KEY), not a keyboard. Phosh
# subscribes to the keys it wants, but plinius-greeter runs on phoc alone and has only wl_keyboard:
# the power button did nothing there.
#
# Without a shell (no --shell) any key device now makes wl_seat offer a keyboard; with one nothing
# changes. seat.c's functions are compiled for the host as they are in the prepared tree, against
# GLib with small stand-ins for the rest of phoc.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0056-seat-*.patch"))


def block(text, start, end="\n}\n"):
    """From start up to and including end"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def test_pkgbuild_applies_it_after_0055_and_bumps_pkgrel():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0055") + 1] == "0056"
    assert pkgbuild.count(PATCH.name) == 2      # source and prepare()
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 30


def test_only_the_phone_session_starts_phoc_with_a_shell():
    """The greeter's phoc has no shell, which is what 0056 goes by"""
    session = (PKG / "pocketarch-greeter" / "plinius-greeter-session").read_text()
    (start,) = re.findall(r"^systemd-cat .* phoc (.*)$", session, re.M)
    assert "-S" not in start.split() and "--shell" not in start


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-greeter-buttons")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc" / "src"


HARNESS = r"""
#include <glib.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

enum { WL_SEAT_CAPABILITY_POINTER = 1, WL_SEAT_CAPABILITY_KEYBOARD = 2, WL_SEAT_CAPABILITY_TOUCH = 4 };
#define PHOC_XCURSOR_DEFAULT "default"
typedef enum { PHOC_SERVER_FLAG_NONE = 0, PHOC_SERVER_FLAG_SHELL_MODE = 1 << 0 } PhocServerFlags;
typedef struct { PhocServerFlags flags; } PhocServer;
typedef struct { gboolean libinput, keyboard; } PhocKeyboard;
struct wlr_seat { uint32_t capabilities; };
typedef struct { GSList *keyboards, *pointers, *touch; struct wlr_seat *seat; void *cursor; } PhocSeat;
typedef struct { void *device_state; } PhocSeatPrivate;
#define PHOC_KEYBOARD(x) ((PhocKeyboard *) (x))
#define PHOC_INPUT_DEVICE(x) (x)
#define PHOC_IS_SERVER(x) ((x) != NULL)

static PhocServer server;
static PhocSeatPrivate priv_;
static int device_state_updates;

static PhocServer *phoc_server_get_default (void) { return &server; }
static PhocSeatPrivate *phoc_seat_get_instance_private (PhocSeat *s) { (void) s; return &priv_; }
static gboolean phoc_input_device_get_is_libinput (PhocKeyboard *k) { return k->libinput; }
static gboolean phoc_input_device_get_is_keyboard (PhocKeyboard *k) { return k->keyboard; }
static void wlr_seat_set_capabilities (struct wlr_seat *s, uint32_t caps) { s->capabilities = caps; }
static void phoc_cursor_set_name (void *c, void *o, const char *n) { (void) c; (void) o; (void) n; }
static void phoc_device_state_update_capabilities (void *d) { (void) d; device_state_updates++; }

@CODE@

/* argv: shell mode (0/1), then the devices: b(utton), k(eyboard), v(irtual keyboard), t(ouch) */
int main (int argc, char **argv)
{
  static PhocKeyboard button = { TRUE, FALSE }, keyboard = { TRUE, TRUE }, virtual = { FALSE, FALSE };
  struct wlr_seat wlr = { 0 };
  PhocSeat seat = { .seat = &wlr };

  server.flags = argv[1][0] == '1' ? PHOC_SERVER_FLAG_SHELL_MODE : PHOC_SERVER_FLAG_NONE;
  for (const char *c = argc > 2 ? argv[2] : ""; *c; c++) {
    if (*c == 't')
      seat.touch = g_slist_prepend (seat.touch, &seat);
    else
      seat.keyboards = g_slist_prepend (seat.keyboards, *c == 'b' ? &button : *c == 'k' ? &keyboard : &virtual);
  }
  seat_update_capabilities (&seat);
  g_assert (device_state_updates == 1);
  printf ("%u\n", wlr.capabilities);
  return 0;
}
"""


@pytest.fixture(scope="module")
def seat_caps(prepared, tmp_path_factory):
    seat, server = (prepared / "seat.c").read_text(), (prepared / "server.c").read_text()
    code = "\n".join((block(server, "gboolean\nphoc_server_is_shell_mode ("),
                      block(seat, "static gboolean\nseat_has_keyboard ("),
                      block(seat, "static gboolean\nseat_has_buttons_for_client ("),
                      block(seat, "static void\nseat_update_capabilities (")))
    d = tmp_path_factory.mktemp("seat-caps")
    (d / "caps.c").write_text(HARNESS.replace("@CODE@", code))
    binary = compile_c(d / "caps", [d / "caps.c"], pkgs=["glib-2.0"])

    def run(shell, devices):
        return int(subprocess.run([binary, "1" if shell else "0", devices], check=True, capture_output=True,
                                  text=True, timeout=20).stdout)
    return run


KEYBOARD, TOUCH = 2, 4


@pytest.mark.parametrize("shell, devices, caps", [
    (False, "tbb", TOUCH | KEYBOARD),   # the greeter on the phone
    (True, "tbb", TOUCH),               # Phosh: as upstream
    (False, "t", TOUCH),                # nothing with keys
    (False, "tk", TOUCH | KEYBOARD),
    (True, "tbk", TOUCH | KEYBOARD),    # a real keyboard beside the buttons
    (True, "v", KEYBOARD),              # the on-screen keyboard's virtual one
])
def test_when_clients_get_a_keyboard(seat_caps, shell, devices, caps):
    assert seat_caps(shell, devices) == caps


def test_the_osk_still_asks_for_a_real_keyboard(prepared):
    """device_state, by which the OSK hides itself, does not go by wl_seat"""
    state = (prepared / "device-state.c").read_text()
    assert "phoc_seat_has_hw_keyboard (" in state and "phoc_seat_has_keyboard (" not in state
