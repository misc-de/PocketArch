# pocketarch-phosh 0167: the battery shows once UPower knows it. At start the top bar showed "0%"
# without an icon for a few seconds, before the lock screen came with all its icons: the battery
# info started with that text, and the top bar's status icons box wrapped it in a revealer of its
# own that showed it at once. upowerd first reports the battery as present with 0 % in an unknown
# state.
#
# on_property_changed () of battery-manager.c and phosh_battery_info_set_present () of
# battery-info.c, both from the prepared tree, are compiled for the host against GLib with small
# stand-ins for UPower's display device and for GTK.

import re
import subprocess
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0167-battery-info-*.patch"))

HARNESS = r"""
#include <glib-object.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef enum {
  UP_DEVICE_STATE_UNKNOWN,
  UP_DEVICE_STATE_CHARGING,
  UP_DEVICE_STATE_DISCHARGING,
  UP_DEVICE_STATE_EMPTY,
  UP_DEVICE_STATE_FULLY_CHARGED,
} UpDeviceState;

/* UPower's display device */
typedef struct {
  UpDeviceState state;
  double        percentage;
  gboolean      is_present;
} UpDevice;

static void
device_get (UpDevice *device, const char *first, ...)
{
  va_list ap;

  va_start (ap, first);
  for (const char *name = first; name; name = va_arg (ap, const char *)) {
    if (g_str_equal (name, "state"))
      *va_arg (ap, UpDeviceState *) = device->state;
    else if (g_str_equal (name, "percentage"))
      *va_arg (ap, double *) = device->percentage;
    else if (g_str_equal (name, "is-present"))
      *va_arg (ap, gboolean *) = device->is_present;
    else
      g_error ("unknown property %s", name);
  }
  va_end (ap);
}
#define g_object_get device_get

/* Notifications in the order they come */
static GString *notes;
static void
notify (gpointer object, GParamSpec *pspec)
{
  g_string_append_printf (notes, "%s%s", notes->len ? "," : "", g_param_spec_get_name (pspec));
}
#undef G_OBJECT
#define G_OBJECT(o) (o)
#define g_object_notify_by_pspec notify

enum { PROP_0, PROP_PRESENT, PROP_ICON_NAME, PROP_PERCENT, PROP_SHOW_DETAIL, PROP_LAST_PROP };
static GParamSpec *props[PROP_LAST_PROP];

typedef struct {
  UpDevice *device;
  gboolean  present;
  char     *icon_name;
  guint     percent;
} PhoshBatteryManager;

typedef struct { gboolean visible; } GtkWidget;
#define GTK_WIDGET(w) ((GtkWidget *) &(w)->widget)
static void gtk_widget_set_visible (GtkWidget *w, gboolean visible) { w->visible = visible; }

typedef struct {
  GtkWidget widget;
  gboolean  present;
  gboolean  show_detail;
} PhoshBatteryInfo;
#define PHOSH_IS_BATTERY_INFO(o) ((o) != NULL)

@CODE@

int
main (int argc, char **argv)
{
  PhoshBatteryManager manager = { 0 };
  PhoshBatteryInfo info = { 0 };
  UpDevice device = { 0 };

  notes = g_string_new (NULL);
  props[PROP_PRESENT] = g_param_spec_boolean ("present", "", "", FALSE, G_PARAM_READWRITE);
  props[PROP_ICON_NAME] = g_param_spec_string ("icon-name", "", "", NULL, G_PARAM_READWRITE);
  props[PROP_PERCENT] = g_param_spec_uint ("percent", "", "", 0, 100, 0, G_PARAM_READWRITE);
  manager.device = &device;

  for (int i = 1; i < argc; i++) {
    const char *step = argv[i];
    char state[16];
    int present;

    g_string_truncate (notes, 0);
    if (sscanf (step, "device=%d,%15[a-z],%lf", &present, state, &device.percentage) == 3) {
      device.is_present = present;
      device.state = g_str_equal (state, "charging") ? UP_DEVICE_STATE_CHARGING :
                     g_str_equal (state, "full") ? UP_DEVICE_STATE_FULLY_CHARGED :
                     g_str_equal (state, "unknown") ? UP_DEVICE_STATE_UNKNOWN :
                     UP_DEVICE_STATE_DISCHARGING;
      on_property_changed (&manager, NULL, &device);
      printf ("%s: present=%d percent=%u icon=%s notify=%s\n", step, manager.present,
              manager.percent, manager.icon_name ? manager.icon_name : "-", notes->str);
    } else if (sscanf (step, "info=%d", &present) == 1) {
      phosh_battery_info_set_present (&info, present);
      printf ("%s: present=%d visible=%d notify=%s\n", step, info.present, info.widget.visible,
              notes->str);
    } else {
      g_error ("unknown step %s", step);
    }
  }
  g_free (manager.icon_name);
  return 0;
}
"""


def test_pkgbuild_applies_the_patch_after_the_call():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0166") + 1] == "0167"
    assert PATCH.name in pkgbuild


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-battery-start")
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
    manager = (phosh / "src/battery-manager.c").read_text()
    info = (phosh / "src/battery-info.c").read_text()
    code = function(manager, "on_property_changed") + function(info, "phosh_battery_info_set_present")
    d = tmp_path_factory.mktemp("battery-start")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    return compile_c(d / "harness", [src], pkgs=["gobject-2.0"], flags=["-lm"])


def states(harness, *steps):
    r = subprocess.run([str(harness), *steps], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_a_display_device_without_a_battery_yet_is_not_present(harness):
    """upowerd at boot, before it found the battery: no 0 % for the top bar"""
    out = states(harness, "device=0,unknown,0")
    assert out == ["device=0,unknown,0: present=0 percent=0 icon=battery-level-0-symbolic "
                   "notify=icon-name"]


def test_a_battery_upowerd_has_not_read_yet_is_not_present(harness):
    """upowerd's first word at boot: present, 0 % and an unknown state, the real values follow"""
    out = states(harness, "device=1,unknown,0", "device=1,discharging,73")
    assert out == ["device=1,unknown,0: present=0 percent=0 icon=battery-level-0-symbolic "
                   "notify=icon-name",
                   "device=1,discharging,73: present=1 percent=73 "
                   "icon=battery-level-70-symbolic notify=icon-name,percent,present"]


def test_a_read_battery_in_an_unknown_state_is_present(harness):
    """A battery whose status the driver does not name still has its percentage"""
    out = states(harness, "device=1,unknown,55")
    assert out == ["device=1,unknown,55: present=1 percent=55 icon=battery-level-50-symbolic "
                   "notify=icon-name,percent,present"]


def test_the_battery_is_present_after_its_icon_and_percentage(harness):
    """Shown, the battery has its values already"""
    out = states(harness, "device=0,unknown,0", "device=1,discharging,77")
    assert out[1] == ("device=1,discharging,77: present=1 percent=77 "
                      "icon=battery-level-70-symbolic notify=icon-name,percent,present")


def test_known_at_once_the_battery_is_present_at_once(harness):
    out = states(harness, "device=1,charging,41.6")
    assert out == ["device=1,charging,41.6: present=1 percent=42 "
                   "icon=battery-level-40-charging-symbolic notify=icon-name,percent,present"]


def test_changes_of_a_present_battery_notify_only_what_changed(harness):
    out = states(harness, "device=1,discharging,77", "device=1,discharging,76",
                 "device=1,full,100")
    assert out[1] == ("device=1,discharging,76: present=1 percent=76 "
                      "icon=battery-level-70-symbolic notify=percent")
    assert out[2] == ("device=1,full,100: present=1 percent=100 "
                      "icon=battery-level-100-charged-symbolic notify=icon-name,percent")


def test_a_battery_that_goes_away_is_no_longer_present(harness):
    out = states(harness, "device=1,discharging,77", "device=0,unknown,0")
    assert out[1] == ("device=0,unknown,0: present=0 percent=0 "
                      "icon=battery-level-0-symbolic notify=icon-name,percent,present")


def test_the_battery_info_shows_only_while_present(harness):
    out = states(harness, "info=1", "info=1", "info=0")
    assert out == ["info=1: present=1 visible=1 notify=present",
                   "info=1: present=1 visible=1 notify=",
                   "info=0: present=0 visible=0 notify=present"]


def test_present_follows_the_display_device(phosh):
    """No longer present as soon as UPower answers: is-present is watched"""
    code = (phosh / "src/battery-manager.c").read_text()
    ready = function(code, "on_up_client_new_ready")
    assert '"swapped-object-signal::notify::is-present",' in ready
    assert "self->present = TRUE" not in ready
    assert "props[PROP_PRESENT]" not in ready


def test_no_visible_from_the_ui_files_and_no_show_all(phosh):
    """A .ui file's visible and the always-on display's gtk_widget_show_all () wait for present"""
    info = (phosh / "src/battery-info.c").read_text()
    assert "gtk_widget_set_no_show_all (GTK_WIDGET (self), TRUE);" in function(
        info, "phosh_battery_info_init")
    for ui in ("top-panel.ui", "quick-settings.ui"):
        text = (phosh / "src/ui" / ui).read_text()
        m = re.search(r'<object class="PhoshBatteryInfo" id="batteryinfo">(.*?)</object>', text,
                      re.S)
        assert m, ui
        assert 'name="visible"' not in m.group(1), ui


def test_the_top_bar_reveals_the_battery_only_while_present(phosh):
    """The status icons box shows a child of its own at once: the battery comes in its revealer"""
    icons_box = (phosh / "src/status-icons-box.c").read_text()
    # What made "0%" show at start: a widget without a revealer gets one that always shows it
    assert "phosh_revealer_set_show_child (revealer, TRUE);" in function(
        icons_box, "phosh_status_icons_box_append")

    root = ET.parse(phosh / "src/ui/top-panel.ui").getroot()
    box = root.find(".//object[@id='status_icons_box']")
    assert box is not None
    children = [c.find("object") for c in box.findall("child")]
    assert not [o for o in children if o.get("class") == "PhoshBatteryInfo"]

    revealers = [o for o in children if o.get("class") == "PhoshRevealer"
                 and o.findtext("property[@name='child']") == "batteryinfo"]
    assert len(revealers) == 1
    show = revealers[0].find("property[@name='show-child']")
    assert show.get("bind-source") == "batteryinfo"
    assert show.get("bind-property") == "present"
    assert show.get("bind-flags") == "sync-create"

    battery = root.find("object[@id='batteryinfo']")
    assert battery is not None and battery.get("class") == "PhoshBatteryInfo"
