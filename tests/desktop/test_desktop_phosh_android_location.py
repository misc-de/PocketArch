# pocketarch-phosh 0160: the top bar's location icon also while Android uses the GPS receiver. Android
# gets its positions from gnss-nmea-bridge, past geoclue; the bridge tells with the property
# AndroidInUse of org.plinius.Gnss on the system bus. android-location.c of the patch follows it;
# it is taken from the patch as it is and compiled into c/phosh_android_location_harness.c, run
# against a fake bridge on a private bus. The bridge's own side: daemons-hw/test_dhw_gnss_location.py.

import re
import threading
import warnings
from pathlib import Path

import pytest

from conftest import PKG, REPO, compile_c, load_script

PATCH = next((PKG / "pocketarch-phosh").glob("0160-location-manager-*.patch"))
BRIDGE = PKG / "gnss-nmea-bridge" / "gnss-nmea-bridge.c"
HARNESS = Path(__file__).parent / "c/phosh_android_location_harness.c"
DHW = REPO / "tests/daemons-hw/dhw_daemon_bus.py"
NAME, PATH = "org.plinius.Gnss", "/org/plinius/Gnss"


def new_file(name):
    """A file the patch adds, as it is after the patch"""
    part = PATCH.read_text().split(f"+++ b/{name}\n", 1)[1].split("\ndiff --git", 1)[0]
    lines = part.splitlines()[1:]  # the hunk header
    assert all(line.startswith("+") for line in lines), name
    return "\n".join(line[1:] for line in lines) + "\n"


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("android-location")
    for name in ("android-location.c", "android-location.h"):
        (d / name).write_text(new_file(f"src/{name}"))
    return compile_c(d / "harness", [HARNESS],
                     flags=[f"-I{d}", f'-DANDROID_LOCATION_SOURCE="{d / "android-location.c"}"'],
                     pkgs=["gio-unix-2.0"])


@pytest.fixture
def dhw():
    pytest.importorskip("gi")
    return load_script(DHW, "desk_dhw_daemon_bus")


class Bridge:
    """org.plinius.Gnss with AndroidInUse (None: a bridge without the property), in a thread of its own."""

    def __init__(self, bus, in_use, kind="b"):
        from gi.repository import Gio, GLib
        self.GLib, self.value, self.kind = GLib, in_use, kind
        self.ctx = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.ctx, False)
        prop = "" if in_use is None else f"<property name='AndroidInUse' type='{kind}' access='read'/>"
        info = Gio.DBusNodeInfo.new_for_xml(f"<node><interface name='{NAME}'>{prop}</interface></node>").interfaces[0]
        ready = threading.Event()

        def thread():
            self.ctx.push_thread_default()
            self.conn = bus.connect()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self.conn.register_object(PATH, info, None,
                                          lambda *a: GLib.Variant(kind, self.value), None)
            self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                "RequestName", GLib.Variant("(su)", (NAME, 0)), GLib.VariantType("(u)"),
                                Gio.DBusCallFlags.NONE, 5000, None)
            ready.set()
            self.loop.run()
            self.ctx.pop_thread_default()

        self.thread = threading.Thread(target=thread, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    def set(self, in_use):
        def change():
            self.value = in_use
            changed = {"AndroidInUse": self.GLib.Variant("b", in_use)}
            self.conn.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                  self.GLib.Variant("(sa{sv}as)", (NAME, changed, [])))
            return False
        self.ctx.invoke_full(0, change)

    def close(self):
        self.ctx.invoke_full(0, lambda: (self.conn.close_sync(None), self.loop.quit(), False)[-1])
        self.thread.join(10)


@pytest.fixture
def world(dhw, harness, tmp_path):
    bus = dhw.PrivateBus(tmp_path)
    started = []

    def start(*args):
        d = dhw.Daemon([harness, *args], dhw.sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=bus.address,
                                                           G_DEBUG="fatal-criticals"))
        started.append(d)

        def last(want, n=1):
            dhw.poll(lambda: len(d.out) >= n and d.out[-1].strip() == want, what=f"{want} in {d.out}")
        d.last = last
        return d
    start.bus = bus
    yield start
    for d in started:
        code, err, _ = d.stop()
        assert code == 0, err
    bus.close()


def test_follows_the_bridge(world):
    bridge = Bridge(world.bus, False)
    shell = world()
    shell.last("in-use 0")
    bridge.set(True)
    shell.last("in-use 1")
    bridge.set(False)
    shell.last("in-use 0", 3)
    bridge.close()


def test_android_using_it_before_phosh_is_up(world):
    bridge = Bridge(world.bus, True)
    world().last("in-use 1")
    bridge.close()


def test_a_bridge_that_ends_uses_nothing(world):
    """It crashed or was updated while in use: the icon goes, and follows the next one."""
    bridge = Bridge(world.bus, True)
    shell = world()
    shell.last("in-use 1")
    bridge.close()
    shell.last("in-use 0", 2)
    bridge = Bridge(world.bus, True)
    shell.last("in-use 1", 3)
    bridge.close()


@pytest.mark.parametrize("value,kind", [(None, "b"), ("yes", "s")])
def test_without_the_property_nothing_shows(world, value, kind):
    bridge = Bridge(world.bus, value, kind)
    world().last("in-use 0")
    bridge.close()


def test_cancelled_as_the_manager_goes(world):
    shell = world("cancel")
    shell.last("cancelled")


def test_both_sides_name_the_same():
    source, shell = BRIDGE.read_text(), new_file("src/android-location.c")
    for value in (NAME, PATH, "AndroidInUse"):
        assert re.search(rf"[\"']{value}[\"']", source) and f'"{value}"' in shell


def test_location_is_active_for_either():
    patch = PATCH.read_text()
    assert "+  active = geoclue || android;" in patch
    for signal in ("g-properties-changed", "notify::g-name-owner"):
        assert f'"swapped-object-signal::{signal}", update_active, self' in patch
    assert "+  'android-location.c'," in patch
