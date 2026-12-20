# pocketarch-phoc 0060: a window on a second screen (the desktop over VNC or on a TV) may
# minimize, one on the phone's own panel may not. Our GTK 3 and GTK 4 show minimize, maximize
# and close in the title bar of a window that can minimize, so the buttons appear on the
# desktop only; phoc follows a request to minimize there and ignores it on the phone.
#
# phoc_view_is_on_second_screen (), the screen capabilities sent on every commit and the
# request handler run here as 0060 adds them, with view_output_is_phone () as 0020 adds it,
# compiled against GLib and wayland-util with stand-ins for the view and its toplevel.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0060-xdg-toplevel-*.patch"))
PHONE = next(PHOC.glob("0020-view-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <wayland-util.h>

/* As in wlroots' xdg-shell */
enum wlr_xdg_toplevel_wm_capabilities {
  WLR_XDG_TOPLEVEL_WM_CAPABILITIES_WINDOW_MENU = 1 << 0,
  WLR_XDG_TOPLEVEL_WM_CAPABILITIES_MAXIMIZE = 1 << 1,
  WLR_XDG_TOPLEVEL_WM_CAPABILITIES_FULLSCREEN = 1 << 2,
  WLR_XDG_TOPLEVEL_WM_CAPABILITIES_MINIMIZE = 1 << 3,
};
struct wl_listener { struct wl_list link; void (*notify) (struct wl_listener *, void *); };
struct wlr_xdg_toplevel { struct { bool minimized; } requested; };

typedef struct { const char *name; } PhocOutput;
typedef struct { PhocOutput *output; } PhocView;
typedef struct {
  PhocView view;
  struct wlr_xdg_toplevel *xdg_toplevel;
  struct wl_listener request_minimize;
  gboolean on_second_screen;
} PhocXdgToplevel;

#define PHOC_VIEW(o) ((PhocView *) (o))
#define PHOC_IS_VIEW(o) ((o) != NULL)

static const char *phoc_output_get_name (PhocOutput *o) { return o->name; }
static PhocOutput *phoc_view_get_output (PhocView *v) { return v->output; }
static void
phoc_xdg_toplevel_set_capabilities (PhocXdgToplevel *self, enum wlr_xdg_toplevel_wm_capabilities caps)
{
  printf ("caps%s%s%s\n", caps & WLR_XDG_TOPLEVEL_WM_CAPABILITIES_MAXIMIZE ? " maximize" : "",
          caps & WLR_XDG_TOPLEVEL_WM_CAPABILITIES_FULLSCREEN ? " fullscreen" : "",
          caps & WLR_XDG_TOPLEVEL_WM_CAPABILITIES_MINIMIZE ? " minimize" : "");
}
static void phoc_view_set_minimized (PhocView *v, gboolean m) { printf ("minimized %d\n", m); }

@PHONE@

@CODE@

/* argv: steps. on=NAME (none: no output) moves the window, commit is a mapped commit,
 * min / unmin a request of the client */
int
main (int argc, char **argv)
{
  struct wlr_xdg_toplevel xdg = { { false } };
  PhocOutput output = { NULL };
  PhocXdgToplevel self = { { &output }, &xdg };

  for (int i = 1; i < argc; i++) {
    if (g_str_has_prefix (argv[i], "on=")) {
      output.name = argv[i] + 3;
      self.view.output = strcmp (output.name, "none") ? &output : NULL;
    } else if (!strcmp (argv[i], "commit")) {
      phoc_xdg_toplevel_update_screen_capabilities (&self);
    } else {
      xdg.requested.minimized = !strcmp (argv[i], "min");
      handle_request_minimize (&self.request_minimize, NULL);
    }
  }
  return 0;
}
"""


def added(patch, start, end):
    """The lines a patch adds, from START up to END (included when it is a line of code)."""
    text = "\n".join(l[1:] for l in patch.read_text().splitlines()
                     if l.startswith("+") and not l.startswith("+++"))
    begin = text.index(start)
    return text[begin:text.index(end, begin) + len(end)]


def code():
    second = added(PATCH, "gboolean\nphoc_view_is_on_second_screen", "\n}\n")
    caps = added(PATCH, "static void\nphoc_xdg_toplevel_update_screen_capabilities",
                 "/* Plinius screen capabilities end */")
    request = added(PATCH, "static void\nhandle_request_minimize", "/* Plinius request minimize end */")
    return second + "\n" + caps + "\n" + request


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-window-buttons")
    src = out / "harness.c"
    phone = added(PHONE, "static gboolean\nview_output_is_phone", "\n}\n")
    src.write_text(HARNESS.replace("@PHONE@", phone).replace("@CODE@", code()))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0", "wayland-server"])

    def run(*steps):
        r = subprocess.run([str(exe), *steps], capture_output=True, text=True, timeout=30, check=True)
        return r.stdout.splitlines()
    return run


def test_a_window_on_the_phone_keeps_what_it_had(run):
    # The first configure (not run here) sent maximize and fullscreen, as before
    assert run("on=DSI-1", "commit", "commit") == []
    assert run("on=DPI-1", "commit") == []


def test_a_window_on_a_second_screen_may_minimize_once_told(run):
    assert run("on=HEADLESS-2", "commit", "commit", "commit") == ["caps maximize fullscreen minimize"]
    assert run("on=HDMI-A-1", "commit") == ["caps maximize fullscreen minimize"]


def test_moving_between_the_screens_changes_the_capabilities_each_time(run):
    assert run("on=HEADLESS-2", "commit", "on=DSI-1", "commit", "commit", "on=HEADLESS-2", "commit") == [
        "caps maximize fullscreen minimize", "caps maximize fullscreen",
        "caps maximize fullscreen minimize"]


def test_a_window_off_every_screen_counts_as_on_the_phone(run):
    assert run("on=none", "commit") == []
    assert run("on=HEADLESS-2", "commit", "on=none", "commit") == [
        "caps maximize fullscreen minimize", "caps maximize fullscreen"]


def test_a_request_to_minimize_is_followed_on_a_second_screen_only(run):
    assert run("on=HEADLESS-2", "commit", "min") == ["caps maximize fullscreen minimize", "minimized 1"]
    assert run("on=DSI-1", "min") == []
    assert run("on=none", "min") == []


def test_a_request_without_minimized_does_nothing(run):
    # wlroots signals request_minimize when the client asks; requested.minimized tells the rest
    assert run("on=HEADLESS-2", "unmin") == []


def test_the_toplevel_listens_and_stops_listening():
    text = PATCH.read_text()
    assert ("+  self->request_minimize.notify = handle_request_minimize;\n"
            "+  wl_signal_add (&self->xdg_toplevel->events.request_minimize, &self->request_minimize);"
            in text)
    assert "+  wl_list_remove (&self->request_minimize.link);" in text
    # The first configure resets what a mapped commit compares against
    assert re.search(r"WLR_XDG_TOPLEVEL_WM_CAPABILITIES_FULLSCREEN\);\n\+    self->on_second_screen = FALSE;",
                     text)
    # Every mapped commit checks, before the damage is applied
    assert ("+  phoc_xdg_toplevel_update_screen_capabilities (self);\n+\n"
            "   phoc_view_apply_damage (view);" in text)
    assert "+gboolean              phoc_view_is_on_second_screen (PhocView *self);" in text
    assert "Co-Authored-By" in text


def test_pkgbuild_applies_it_after_the_older_ones_and_bumps_pkgrel():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phoc\S* -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    # Later patches (0061 for Adreno) may follow it
    assert "0060" in applied
    assert all(n < "0060" for n in applied[:applied.index("0060")])
    assert pkgbuild.count(PATCH.name) == 2
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 36
