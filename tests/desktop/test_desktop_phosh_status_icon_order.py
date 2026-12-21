# pocketarch-phosh 0173: the order of the top bar's status icons. The status icons box sorts its
# icons by priority, and all of them had the default 10. Among equal ones each icon goes in front
# of those already there, at the moment its revealer gets it. The battery, in a revealer since
# 0167, came first that way, and a phone set to vibrate only showed the vibration icon right of
# the battery. Each icon now has a priority of its own: kill switches, feedback, location, the
# plugins (NFC, camera in use) and the battery at the right end.
#
# phosh_status_icons_box_append (), on_child_changed () and on_priority_changed () of
# status-icons-box.c from the prepared tree are compiled for the host against GLib with small
# stand-ins for GTK, the revealer and the status icon. The harness builds the box the way
# GtkBuilder builds top-panel.ui: the children are appended first, the revealers get their icons
# afterwards (the icons are defined further down), the custom status icons come last.

import re
import subprocess
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0173-top-panel-*.patch"))
OVERRIDE = PHOSH / "91-phosh-plinius.gschema.override"

HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* One stand-in for widgets, revealers and status icons */
typedef struct _GtkWidget {
  const char         *name;
  gboolean            revealer;
  gboolean            icon;
  int                 priority;
  struct _GtkWidget  *child;
} GtkWidget;
typedef GtkWidget PhoshRevealer;
typedef GtkWidget PhoshStatusIcon;

typedef struct {
  GPtrArray  *children;
  GHashTable *table;
} PhoshStatusIconsBox;

#define GTK_WIDGET(w) ((GtkWidget *) (w))
#define GTK_IS_WIDGET(w) ((w) != NULL)
#define PHOSH_IS_STATUS_ICONS_BOX(b) ((b) != NULL)
#define PHOSH_REVEALER(w) ((PhoshRevealer *) (w))
#define PHOSH_IS_REVEALER(w) ((w) != NULL && ((GtkWidget *) (w))->revealer)
#define PHOSH_STATUS_ICON(w) ((PhoshStatusIcon *) (w))
#define PHOSH_IS_STATUS_ICON(w) ((w) != NULL && ((GtkWidget *) (w))->icon)
#define PHOSH_TYPE_STATUS_ICON G_TYPE_OBJECT
#undef G_TYPE_FROM_INSTANCE
#define G_TYPE_FROM_INSTANCE(w) G_TYPE_OBJECT
#undef g_signal_connect_swapped
#define g_signal_connect_swapped(o, s, f, d) ((void) (o), (void) (f), 0)
#undef g_signal_handlers_disconnect_by_func
#define g_signal_handlers_disconnect_by_func(o, f, d) ((void) (o), (void) (f), 0)

static PhoshRevealer *
phosh_revealer_new (void)
{
  GtkWidget *w = g_new0 (GtkWidget, 1);

  w->revealer = TRUE;
  return w;
}

static void phosh_revealer_set_child (PhoshRevealer *r, GtkWidget *c) { r->child = c; }
static GtkWidget *phosh_revealer_get_child (PhoshRevealer *r) { return r->child; }
static void phosh_revealer_set_show_child (PhoshRevealer *r, gboolean show) { }
static int phosh_status_icon_get_priority (PhoshStatusIcon *i) { return i->priority; }
static void gtk_widget_set_parent (GtkWidget *w, GtkWidget *p) { }
static void gtk_widget_queue_resize (GtkWidget *w) { }

@CODE@

static GtkWidget *
widget (const char *spec, gboolean icon)
{
  GtkWidget *w = g_new0 (GtkWidget, 1);
  g_auto (GStrv) parts = g_strsplit (spec, "=", 2);

  w->name = g_strdup (parts[0]);
  w->icon = icon;
  w->priority = parts[1] ? atoi (parts[1]) : 10;
  return w;
}

/* argv: label, then revealer:NAME[=PRIORITY] and plugin:NAME[=PRIORITY] in the .ui's order */
int
main (int argc, char **argv)
{
  PhoshStatusIconsBox box = { g_ptr_array_new (), g_hash_table_new (NULL, NULL) };
  g_autoptr (GPtrArray) revealers = g_ptr_array_new ();
  g_autoptr (GPtrArray) icons = g_ptr_array_new ();

  phosh_status_icons_box_append (&box, widget (argv[1], FALSE));

  for (int i = 2; i < argc; i++) {
    if (g_str_has_prefix (argv[i], "revealer:")) {
      PhoshRevealer *r = phosh_revealer_new ();

      phosh_status_icons_box_append (&box, GTK_WIDGET (r));
      g_ptr_array_add (revealers, r);
      g_ptr_array_add (icons, widget (argv[i] + strlen ("revealer:"), TRUE));
    }
  }
  /* GtkBuilder sets the revealers' "child" once the icons further down exist */
  for (guint i = 0; i < revealers->len; i++) {
    phosh_revealer_set_child (g_ptr_array_index (revealers, i), g_ptr_array_index (icons, i));
    on_child_changed (&box, NULL, g_ptr_array_index (revealers, i));
  }
  /* load_custom_status_icons () of top-panel.c */
  for (int i = 2; i < argc; i++) {
    if (g_str_has_prefix (argv[i], "plugin:"))
      phosh_status_icons_box_append (&box, widget (argv[i] + strlen ("plugin:"), TRUE));
  }

  for (guint i = 0; i < box.children->len; i++) {
    GtkWidget *r = g_ptr_array_index (box.children, i);

    printf ("%s%s", i ? " " : "", r->child->name);
  }
  printf ("\n");
  return 0;
}
"""


def test_pkgbuild_applies_the_patch_after_the_torch():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0172") + 1] == "0173"
    assert pkgbuild.count(PATCH.name) == 2


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-status-icon-order")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def function(code, name):
    """A function of code, from its type line to its end"""
    m = re.search(rf"^((?:static )?[A-Za-z]+)\n{name} \(", code, re.M)
    assert m, name
    return code[m.start():code.index("\n}\n", m.start()) + 3]


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    code = (phosh / "src/status-icons-box.c").read_text()
    funcs = "".join(function(code, f) for f in (
        "on_priority_changed", "on_child_changed", "phosh_status_icons_box_append"))
    d = tmp_path_factory.mktemp("status-icon-order")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", funcs))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"])


@pytest.fixture(scope="module")
def top_panel(phosh):
    """The status icons box of top-panel.ui: its label, its revealers' icons and priorities"""
    root = ET.parse(phosh / "src/ui/top-panel.ui").getroot()
    box = root.find(".//object[@id='status_icons_box']")
    assert box is not None
    children = [c.find("object") for c in box.findall("child")]
    assert children[0].get("class") == "GtkLabel"
    icons = []
    for o in children[1:]:
        assert o.get("class") == "PhoshRevealer"
        name = o.findtext("property[@name='child']")
        icon = root.find(f"object[@id='{name}']")
        assert icon is not None, name
        icons.append((name, icon.findtext("property[@name='priority']")))
    return icons


def plugins():
    """The custom status icons the phone loads, in their order"""
    m = re.search(r"^status-icons=\[(.*)\]$", OVERRIDE.read_text(), re.M)
    assert m
    return re.findall(r"'([^']+)'", m.group(1))


def order(harness, revealers, plugin_names):
    args = ["lbl_lang"]
    args += [f"revealer:{n}" + (f"={p}" if p is not None else "") for n, p in revealers]
    args += [f"plugin:{n}" for n in plugin_names]
    r = subprocess.run([str(harness), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.split()


def test_every_icon_of_the_top_bar_has_a_priority_of_its_own(top_panel):
    priorities = dict(top_panel)
    assert set(priorities) == {"hks_info_mic", "hks_info_camera", "feedback_info",
                               "location_info", "batteryinfo"}
    assert None not in priorities.values()
    values = [int(p) for p in priorities.values()]
    assert len(set(values)) == len(values)
    # The plugins keep the default 10, between location and the battery
    assert int(priorities["location_info"]) > 10 > int(priorities["batteryinfo"])


def test_the_harness_shows_the_order_seen_before(harness, top_panel):
    """All at 10: the order the Edge 50 Ultra showed, NFC, battery, location, vibration"""
    without = [(name, None) for name, _ in top_panel]
    assert order(harness, without, plugins()) == [
        "lbl_lang", "nfc-status-icon", "camera-status-icon", "batteryinfo", "location_info",
        "feedback_info", "hks_info_camera", "hks_info_mic"]


def test_feedback_left_of_location_and_nfc_the_battery_at_the_right_end(harness, top_panel):
    assert order(harness, top_panel, plugins()) == [
        "lbl_lang", "hks_info_mic", "hks_info_camera", "feedback_info", "location_info",
        "nfc-status-icon", "camera-status-icon", "batteryinfo"]


def test_without_plugins_the_battery_stays_at_the_right_end(harness, top_panel):
    assert order(harness, top_panel, []) == [
        "lbl_lang", "hks_info_mic", "hks_info_camera", "feedback_info", "location_info",
        "batteryinfo"]


def test_a_later_priority_change_keeps_the_order(phosh):
    """The box re-sorts on notify::priority: nothing in Phosh sets one after the .ui"""
    for c in list((phosh / "src").rglob("*.c")) + list((phosh / "plugins").rglob("*.c")):
        if c.name == "status-icon.c":
            continue
        assert "phosh_status_icon_set_priority" not in c.read_text(), c
