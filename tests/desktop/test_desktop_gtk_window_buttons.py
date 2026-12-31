# pocketarch-gtk3 0003 and pocketarch-gtk4 0001: a window that can minimize has minimize, maximize
# and close at the end of its title bar. phoc (0060) lets a window minimize only on a second screen
# (the desktop over VNC or on a TV), so the buttons appear there and never on the phone, whose
# button layout ('appmenu:') stays as it is.
#
# GDK 3's handler of xdg_toplevel.wm_capabilities, GtkHeaderBar's choice and GtkWindowControls'
# choice run here as the patches add them, compiled against GLib/GObject and wayland-util with
# stand-ins for the widgets and surfaces.

import re
import subprocess

import pytest

from conftest import PKG, REPO, compile_c

GTK3 = PKG / "pocketarch-gtk3"
GTK4 = PKG / "pocketarch-gtk4"
PATCH3 = next(GTK3.glob("0003-headerbar-*.patch"))
PATCH4 = next(GTK4.glob("0001-windowcontrols-*.patch"))


def file_diff(patch, name):
    """The part of PATCH that changes the file NAME."""
    text = patch.read_text()
    start = text.index(f"diff --git a/{name} ")
    end = text.find("\ndiff --git ", start + 1)
    return text[start:end + 1 if end > 0 else None]


def added(patch, name, start, end):
    """The lines PATCH adds to NAME, from START up to END."""
    text = "\n".join(l[1:] for l in file_diff(patch, name).splitlines()
                     if l.startswith("+") and not l.startswith("+++"))
    begin = text.index(start)
    return text[begin:text.index(end, begin) + len(end)]


def hunk(patch, name, function):
    """The new text of the hunk of NAME whose header names FUNCTION (context and added lines)."""
    m = re.search(r"^@@ [^@]+ @@ " + re.escape(function) + r".*\n((?:[ +].*\n)+)",
                  file_diff(patch, name), re.M)
    assert m, (name, function)
    return "".join(l[1:] + "\n" for l in m.group(1).splitlines())


HARNESS3 = r"""
#include <glib-object.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-util.h>

typedef GObject GdkWindow;
typedef struct { GdkWindow *window; } GtkWidget;
#define GDK_WINDOW(o) ((GdkWindow *) (o))
static GdkWindow *gtk_widget_get_window (GtkWidget *w) { return w->window; }

/* A toplevel's GdkWindow: only the signal 0003 adds */
typedef struct { GObject parent; } Win;
typedef struct { GObjectClass parent_class; } WinClass;
G_DEFINE_TYPE (Win, win, G_TYPE_OBJECT)
static void
win_class_init (WinClass *klass)
{
  g_signal_new ("plinius-wm-capabilities-changed", G_TYPE_FROM_CLASS (klass), G_SIGNAL_RUN_LAST,
                0, NULL, NULL, NULL, G_TYPE_NONE, 0);
}
static void win_init (Win *w) {}

struct xdg_toplevel;

static void
xdg_toplevel_wm_capabilities (void                *data,
@WAYLAND@
@HEADERBAR@

static void changed (GdkWindow *w, gpointer unused) { printf ("changed\n"); }

/* argv: caps=1,4 (the compositor's capabilities, as the protocol numbers them), desktop
 * (is the window one of a desktop?), unrealized (no GdkWindow yet), layout=TEXT (the layout
 * GtkHeaderBar then uses) */
int
main (int argc, char **argv)
{
  GtkWidget toplevel = { g_object_new (win_get_type (), NULL) };

  g_signal_connect (toplevel.window, "plinius-wm-capabilities-changed", G_CALLBACK (changed), NULL);
  for (int i = 1; i < argc; i++) {
    if (g_str_has_prefix (argv[i], "caps=")) {
      struct wl_array caps;
      char **numbers = g_strsplit (argv[i] + 5, ",", -1);

      wl_array_init (&caps);
      for (char **n = numbers; *n && **n; n++)
        *(uint32_t *) wl_array_add (&caps, sizeof (uint32_t)) = atoi (*n);
      xdg_toplevel_wm_capabilities (toplevel.window, NULL, &caps);
      wl_array_release (&caps);
      g_strfreev (numbers);
    } else if (!strcmp (argv[i], "desktop")) {
      printf ("desktop %d\n", plinius_desktop_window (&toplevel));
    } else if (!strcmp (argv[i], "unrealized")) {
      GtkWidget none = { NULL };
      printf ("desktop %d\n", plinius_desktop_window (&none));
    } else {
      char *layout = plinius_desktop_layout (strcmp (argv[i], "layout") ? argv[i] + 7 : NULL);
      printf ("%s\n", layout);
      g_free (layout);
    }
  }
  return 0;
}
"""

HARNESS4 = r"""
#include <glib.h>
#include <stdio.h>
#include <string.h>

#define GDK_WINDOWING_WAYLAND
#define GDK_TOPLEVEL_CAPABILITIES_MAXIMIZE (1 << 4)
#define GDK_TOPLEVEL_CAPABILITIES_MINIMIZE (1 << 6)
typedef struct { gboolean wayland; unsigned caps; } GdkSurface;
typedef GdkSurface GdkToplevel;
typedef struct { GdkSurface *surface; } GtkRoot;
#define GTK_NATIVE(r) (r)
#define GDK_TOPLEVEL(s) (s)
#define GDK_IS_WAYLAND_TOPLEVEL(s) ((s)->wayland)
static GdkSurface *gtk_native_get_surface (GtkRoot *r) { return r->surface; }
static unsigned gdk_toplevel_get_capabilities (GdkToplevel *t) { return t->caps; }

@CODE@

/* argv: what to ask. phone, desktop, x11 (a desktop's capabilities, not Wayland's), unmapped
 * (no surface yet), layout=TEXT */
int
main (int argc, char **argv)
{
  GdkSurface phone = { TRUE, GDK_TOPLEVEL_CAPABILITIES_MAXIMIZE };
  GdkSurface desktop = { TRUE, GDK_TOPLEVEL_CAPABILITIES_MAXIMIZE | GDK_TOPLEVEL_CAPABILITIES_MINIMIZE };
  GdkSurface x11 = { FALSE, GDK_TOPLEVEL_CAPABILITIES_MINIMIZE };

  for (int i = 1; i < argc; i++) {
    GtkRoot root = { NULL };

    if (!strcmp (argv[i], "phone"))
      root.surface = &phone;
    else if (!strcmp (argv[i], "desktop"))
      root.surface = &desktop;
    else if (!strcmp (argv[i], "x11"))
      root.surface = &x11;
    if (strcmp (argv[i], "unmapped") && !root.surface) {
      char *layout = plinius_desktop_layout (strcmp (argv[i], "layout") ? argv[i] + 7 : NULL);
      printf ("%s\n", layout);
      g_free (layout);
    } else {
      printf ("%s %d\n", argv[i], plinius_desktop_window (&root));
    }
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def gtk3(tmp_path_factory):
    out = tmp_path_factory.mktemp("gtk3-window-buttons")
    src = out / "harness.c"
    wayland = hunk(PATCH3, "gdk/wayland/gdkwindow-wayland.c", "xdg_toplevel_wm_capabilities")
    wayland = wayland[:wayland.index("\n}\n") + 3]
    headerbar = added(PATCH3, "gtk/gtkheaderbar.c", "#define PLINIUS_WM_CAPABILITY_MINIMIZE",
                      "/* Plinius desktop layout end */")
    src.write_text(HARNESS3.replace("@WAYLAND@", wayland).replace("@HEADERBAR@", headerbar))
    exe = compile_c(out / "harness", [src], pkgs=["gobject-2.0", "wayland-server"])

    def run(*steps):
        r = subprocess.run([str(exe), *steps], capture_output=True, text=True, timeout=30, check=True)
        return r.stdout.splitlines()
    return run


@pytest.fixture(scope="module")
def gtk4(tmp_path_factory):
    out = tmp_path_factory.mktemp("gtk4-window-buttons")
    src = out / "harness.c"
    code = added(PATCH4, "gtk/gtkwindowcontrols.c", "static gboolean\nplinius_desktop_window",
                 "/* Plinius desktop layout end */")
    src.write_text(HARNESS4.replace("@CODE@", code))
    exe = compile_c(out / "harness", [src], pkgs=["glib-2.0"])

    def run(*steps):
        r = subprocess.run([str(exe), *steps], capture_output=True, text=True, timeout=30, check=True)
        return r.stdout.splitlines()
    return run


# --- GTK 3 ---

def test_gtk3_a_window_on_the_phone_is_none_of_a_desktop(gtk3):
    # phoc on the phone: maximize (2) and fullscreen (3)
    assert gtk3("desktop", "caps=2,3", "desktop") == ["desktop 0", "changed", "desktop 0"]


def test_gtk3_a_window_that_may_minimize_is_one_of_a_desktop(gtk3):
    # On a second screen phoc adds minimize (4); back on the phone it takes it away
    assert gtk3("caps=2,3,4", "desktop", "caps=2,3", "desktop") == [
        "changed", "desktop 1", "changed", "desktop 0"]


def test_gtk3_the_same_capabilities_again_change_nothing(gtk3):
    assert gtk3("caps=2,3,4", "caps=2,3,4", "caps=4,2,3") == ["changed"]


def test_gtk3_capabilities_told_empty_differ_from_none_told(gtk3):
    # An empty list is an answer: the buttons follow it once it came
    assert gtk3("caps=", "caps=", "desktop") == ["changed", "desktop 0"]


def test_gtk3_capabilities_beyond_the_kept_bits_are_left_out(gtk3):
    assert gtk3("caps=31,40", "desktop") == ["changed", "desktop 0"]
    assert gtk3("caps=4,99", "desktop") == ["changed", "desktop 1"]


def test_gtk3_a_window_not_realized_is_none_of_a_desktop(gtk3):
    assert gtk3("unrealized") == ["desktop 0"]


def test_gtk3_the_desktop_layout_keeps_the_start_and_puts_the_buttons_at_the_end(gtk3):
    assert gtk3("layout=appmenu:", "layout=menu:close", "layout=:", "layout=", "layout") == [
        "appmenu:minimize,maximize,close", "menu:minimize,maximize,close",
        ":minimize,maximize,close", ":minimize,maximize,close", ":minimize,maximize,close"]


def test_gtk3_the_header_bar_follows_the_window_and_lets_it_go():
    bar = file_diff(PATCH3, "gtk/gtkheaderbar.c")
    # Only without an application's own layout
    assert re.search(r"layout_desc = g_strdup \(priv->decoration_layout\);\n     }\n"
                     r"\+  else if \(plinius_desktop_window \(toplevel\)\)", bar)
    assert ('+    g_signal_connect_object (gtk_widget_get_window (toplevel), '
            '"plinius-wm-capabilities-changed",') in bar
    assert "+    g_signal_handlers_disconnect_by_func (gtk_widget_get_window (toplevel),\n" in bar
    window = file_diff(PATCH3, "gdk/gdkwindow.c")
    assert "+  PLINIUS_WM_CAPABILITIES_CHANGED,\n   LAST_SIGNAL" in window
    assert 'g_signal_new (g_intern_static_string ("plinius-wm-capabilities-changed"),' in window
    assert "Co-Authored-By" in PATCH3.read_text()


def test_gtk3_pkgbuild_applies_it_and_bumps_pkgrel():
    pkgbuild = (GTK3 / "PKGBUILD").read_text()
    assert re.findall(r"git apply -3 \.\./(\d{4})-", pkgbuild) == ["0001", "0002", "0003"]
    assert pkgbuild.count(PATCH3.name) == 2
    assert int(re.search(r"^pkgrel=(\d+)$", pkgbuild, re.M).group(1)) >= 12


# --- GTK 4 ---

def test_gtk4_only_a_wayland_window_that_may_minimize_is_one_of_a_desktop(gtk4):
    assert gtk4("phone", "desktop", "x11", "unmapped") == [
        "phone 0", "desktop 1", "x11 0", "unmapped 0"]


def test_gtk4_the_desktop_layout_keeps_the_start_and_puts_the_buttons_at_the_end(gtk4):
    assert gtk4("layout=appmenu:", "layout=icon:close", "layout=", "layout") == [
        "appmenu:minimize,maximize,close", "icon:minimize,maximize,close",
        ":minimize,maximize,close", ":minimize,maximize,close"]


def test_gtk4_the_controls_follow_the_window_s_surface():
    controls = file_diff(PATCH4, "gtk/gtkwindowcontrols.c")
    # Only without an application's own layout (libadwaita's header bar passes none)
    assert "+  if (!self->decoration_layout && plinius_desktop_window (root))" in controls
    assert ('+  g_signal_connect_object (surface, "notify::capabilities",\n'
            "+                           G_CALLBACK (update_window_buttons), self, G_CONNECT_SWAPPED);"
            in controls)
    # Each realize brings a new surface; one connection at a time
    assert "+  g_signal_handlers_disconnect_by_func (surface, update_window_buttons, self);" in controls
    assert '+      g_signal_connect_object (root, "realize",' in controls
    assert "+  g_signal_handlers_disconnect_by_func (gtk_widget_get_root (widget), plinius_watch_surface, widget);" in controls
    assert "Co-Authored-By" in PATCH4.read_text()


def test_gtk4_package_takes_the_place_of_gtk4():
    pkgbuild = (GTK4 / "PKGBUILD").read_text()
    assert re.search(r"^replaces=\(gtk4\)$", pkgbuild, re.M)
    assert re.search(r"^conflicts=\(gtk4\)$", pkgbuild, re.M)
    assert '"gtk4=$epoch:$pkgver"' in pkgbuild
    assert re.findall(r"git apply -3 \.\./(\d{4})-", pkgbuild) == ["0001", "0002"]
    assert pkgbuild.count(PATCH4.name) == 2
    # Arch's gtk-update-icon-cache stays the one for GTK 3 and GTK 4
    assert 'rm -f "$pkgdir/usr/bin/gtk4-update-icon-cache"' in pkgbuild
    assert "gtk-update-icon-cache\n" in pkgbuild


def test_the_image_takes_both():
    packages = (REPO / "image" / "mkimage.sh").read_text()
    assert re.search(r"^\tpocketarch-gnome-online-accounts .* pocketarch-gtk3 pocketarch-gtk4 ", packages, re.M)
