# pocketarch-phosh 0182: the always-on display for a moment on a panel that cannot doze (Edge 50
# Ultra). Such a panel goes off when the shell asks it to doze; when the phone is picked up or a
# notification comes in, Phosh asks phoc for the power mode "glance" for some seconds instead.
#
# glance.c and monitor.c's functions for it are compiled from the prepared tree into
# c/phosh_glance_harness.c, whose monitor answers as phoc does. A fake plinius-wake on a private
# system bus keeps who watches for the pick-up and answers IsCovered.

import re
import subprocess
import threading
import time
import warnings
from pathlib import Path

import pytest

from conftest import PKG, REPO, compile_c, load_script
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

HARNESS = Path(__file__).parent / "c/phosh_glance_harness.c"
DHW = REPO / "tests/daemons-hw/dhw_daemon_bus.py"
WAKE = PKG / "pocketarch-wake"

# A glance of 10 s takes this long here
GLANCE_S = 0.6

MONITOR_H = """#pragma once
#include <glib-object.h>
enum { ZWLR_OUTPUT_POWER_V1_MODE_OFF, ZWLR_OUTPUT_POWER_V1_MODE_ON, ZWLR_OUTPUT_POWER_V1_MODE_DOZE,
       ZWLR_OUTPUT_POWER_V1_MODE_GLANCE };
#define ZWLR_OUTPUT_POWER_V1_MODE_GLANCE_SINCE_VERSION 2
#define zwlr_output_power_v1_mode zwlr_output_power_v1_mode_unused
enum zwlr_output_power_v1_mode_unused { ZWLR_UNUSED };
struct zwlr_output_power_v1;
@ENUM@
#define PHOSH_TYPE_MONITOR (phosh_monitor_get_type ())
G_DECLARE_FINAL_TYPE (PhoshMonitor, phosh_monitor, PHOSH, MONITOR, GObject)
struct _PhoshMonitor {
  GObject parent;
  struct zwlr_output_power_v1 *wlr_output_power;
  PhoshMonitorPowerSaveMode power_mode;
  gboolean doze_requested;
};
static PhoshMonitor *the_monitor;
void phosh_monitor_set_power_save_mode (PhoshMonitor *self, PhoshMonitorPowerSaveMode mode);
PhoshMonitorPowerSaveMode phosh_monitor_get_power_save_mode (PhoshMonitor *self);
gboolean phosh_monitor_awaits_glance (PhoshMonitor *self);
void phosh_monitor_start_glance (PhoshMonitor *self);
"""


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-glance")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src/phosh"


def function(text, name):
    m = re.search(r"^\w+\n" + name + r" \(.*?^}\n", text, re.M | re.S)
    assert m, name
    return m[0]


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("glance")
    (d / "monitor").mkdir()
    header = (phosh / "src/monitor/monitor.h").read_text()
    enum = re.search(r"^typedef enum _PhoshMonitorPowerSaveMode \{.*?^\} PhoshMonitorPowerSaveMode;\n", header,
                     re.M | re.S)[0]
    assert "gboolean doze_requested;" in header
    (d / "monitor/monitor.h").write_text(MONITOR_H.replace("@ENUM@", enum))
    (d / "phosh-config.h").write_text("")
    monitor = (phosh / "src/monitor/monitor.c").read_text()
    (d / "monitor-functions.c").write_text("\n".join(function(monitor, f"phosh_monitor_{name}") for name in (
        "set_power_save_mode", "get_power_save_mode", "awaits_glance", "start_glance")))
    for name in ("glance.c", "glance.h"):
        (d / name).write_text((phosh / "src" / name).read_text())
    src = d / "harness.c"
    src.write_text(HARNESS.read_text())
    return compile_c(d / "harness", [src], pkgs=["gio-2.0"], flags=[
        f"-I{d}", f"-DGLANCE_TICK_MS={int(GLANCE_S * 100)}"])


@pytest.fixture(scope="module")
def dhw():
    pytest.importorskip("gi")
    return load_script(DHW, "desk_dhw_daemon_bus_glance")


def wake_xml():
    """plinius-wake's own introspection data"""
    text = (WAKE / "plinius-wake.c").read_text()
    text = text[text.index("introspection[] ="):]
    text = text[:text.index(";\n")].replace("INTERFACE", '"org.plinius.Wake"')
    return "".join(re.findall(r'"([^"]*)"', text))


class Wake:
    """plinius-wake as far as Phosh uses it, in a thread of its own"""

    def __init__(self, bus):
        from gi.repository import Gio, GLib
        self.GLib = GLib
        self.covered = False
        self.fails = False
        self.calls = []
        self.watchers = set()
        self.ctx = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.ctx, False)
        ready = threading.Event()

        def thread():
            self.ctx.push_thread_default()
            self.conn = bus.connect()
            info = Gio.DBusNodeInfo.new_for_xml(wake_xml()).interfaces[0]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self.conn.register_object("/org/plinius/Wake", info, self._call, None, None)
            self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                "RequestName", GLib.Variant("(su)", ("org.plinius.Wake", 0)),
                                GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
            ready.set()
            self.loop.run()
            self.ctx.pop_thread_default()

        self.thread = threading.Thread(target=thread, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    def _call(self, conn, sender, path, iface, method, params, invocation):
        self.calls.append((method, *params.unpack()))
        if self.fails:
            invocation.return_dbus_error("org.example.Failed", "no")
        elif method == "WatchPickUp":
            (self.watchers.add if params.unpack()[0] else self.watchers.discard)(sender)
            invocation.return_value(None)
        else:
            invocation.return_value(self.GLib.Variant("(b)", (self.covered,)))

    def signal(self, name):
        done = threading.Event()

        def emit():
            self.conn.emit_signal(None, "/org/plinius/Wake", "org.plinius.Wake", name, None)
            self.conn.flush_sync(None)
            done.set()
            return False
        self.ctx.invoke_full(0, emit)
        assert done.wait(10)

    def close(self):
        self.ctx.invoke_full(0, lambda: (self.conn.close_sync(None), self.loop.quit(), False)[-1])
        self.thread.join(10)


class World:
    def __init__(self, dhw, harness, d, wake=True, bus=True):
        self.dhw = dhw
        (d / "bus").mkdir(parents=True)
        (d / "run").mkdir()
        self.flag = d / "run/plinius-aod"
        self.bus = dhw.PrivateBus(d / "bus") if bus else None
        self.wake = Wake(self.bus) if wake and bus else None
        env = dhw.sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=self.bus.address if bus else f"unix:path={d}/none",
                                G_MESSAGES_DEBUG="all", G_DEBUG="fatal-criticals", XDG_RUNTIME_DIR=str(d / "run"))
        self.proc = subprocess.Popen([str(harness)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True)
        self.lines = []
        threading.Thread(target=lambda: [self.lines.append(line.rstrip("\n")) for line in self.proc.stdout],
                         daemon=True).start()
        self.wait_for("ready")

    def send(self, *commands):
        self.proc.stdin.write("".join(c + "\n" for c in commands))
        self.proc.stdin.flush()

    def poll(self, predicate, what):
        return self.dhw.poll(predicate, timeout=10, what=what)

    def wait_for(self, text, count=1):
        self.poll(lambda: sum(text in line for line in list(self.lines)) >= count, f"{count}x {text}")

    def modes(self):
        """What was asked for and reported"""
        return [line for line in list(self.lines) if line.startswith(("set ", "is "))]

    def blank(self):
        """The screen goes off with the always-on display wanted, on a panel that cannot"""
        self.send("monitor", "allowed 1", "doze")
        self.wait_for("is off")
        if self.wake:
            self.poll(lambda: self.wake.watchers, "the watch")

    def close(self):
        self.send("quit")
        code = self.proc.wait(timeout=20)
        if self.wake:
            self.wake.close()
        if self.bus:
            self.bus.close()
        assert code == 0, "\n".join(self.lines)
        assert not [line for line in self.lines if "CRITICAL" in line], self.lines


@pytest.fixture
def world(dhw, harness, tmp_path):
    worlds = []

    def make(**kw):
        worlds.append(World(dhw, harness, tmp_path / str(len(worlds)), **kw))
        return worlds[-1]
    yield make
    for w in worlds:
        w.close()


BLANKED = ["set doze flag=0", "is off"]


def test_picked_up_shows_the_clock_for_a_moment(world):
    w = world()
    w.blank()
    w.wake.signal("PickedUp")
    w.wait_for("is doze")
    started = time.monotonic()
    assert w.flag.exists()
    w.wait_for("is off", 2)
    assert time.monotonic() - started > GLANCE_S / 2
    # The flag is there before the panel comes on, else the screen counts as on; it ends with it
    assert w.modes() == BLANKED + ["set glance flag=1", "is doze", "set doze flag=1", "is off"]
    w.poll(lambda: not w.flag.exists(), "the flag gone")
    # Ready for the next one, watched all along
    assert w.wake.calls == [("WatchPickUp", True)]
    w.wake.signal("PickedUp")
    w.wait_for("is doze", 2)


def test_a_notification_shows_it_unless_covered(world):
    w = world()
    w.blank()
    w.wake.covered = True
    w.send("notification")
    w.wait_for("proximity sensor covered")
    assert w.modes() == BLANKED
    w.wake.covered = False
    w.send("notification", "notification")
    w.wait_for("is doze")
    # Two at once: one look at the sensor
    assert w.wake.calls.count(("IsCovered",)) == 2


def test_a_notification_without_an_answer_shows_it(world):
    w = world()
    w.blank()
    w.wake.fails = True
    w.send("notification")
    w.wait_for("is doze")
    w.wait_for("No proximity from plinius-wake")


def test_a_notification_during_a_glance_makes_it_longer(world):
    w = world()
    w.blank()
    w.wake.signal("PickedUp")
    w.wait_for("is doze")
    started = time.monotonic()
    for _ in range(4):
        time.sleep(GLANCE_S / 3)
        w.send("notification")
    w.wait_for("is off", 2)
    assert time.monotonic() - started > GLANCE_S * 1.8
    assert ("IsCovered",) not in w.wake.calls
    assert w.modes().count("set glance flag=1") == 1


def test_waking_during_a_glance_ends_it_for_good(world):
    w = world()
    w.blank()
    w.wake.signal("PickedUp")
    w.wait_for("is doze")
    w.send("on")
    w.wait_for("is on")
    w.poll(lambda: not w.wake.watchers, "the watch ended")
    time.sleep(GLANCE_S * 1.5)
    assert w.modes()[-2:] == ["set on flag=1", "is on"]
    assert not w.flag.exists()


def test_the_end_does_not_switch_off_a_screen_asked_to_come_on(world):
    w = world()
    w.blank()
    w.wake.signal("PickedUp")
    w.wait_for("is doze")
    # The compositor is slow with the answer: the end of the glance falls in between
    w.send("deaf", "on")
    w.wait_for("Glance over")
    assert w.modes()[-1] == "set on flag=1"


def test_a_glance_that_never_came_up_leaves_no_flag(world):
    w = world()
    w.blank()
    w.send("deaf")
    w.wake.signal("PickedUp")
    w.wait_for("set glance flag=1")
    w.wait_for("Glance over")
    w.poll(lambda: not w.flag.exists(), "the flag gone")


def test_a_call_ends_it(world):
    w = world()
    w.blank()
    w.wake.signal("PickedUp")
    w.wait_for("is doze")
    w.send("allowed 0")
    w.wait_for("is off", 2)
    w.poll(lambda: not w.wake.watchers, "the watch ended")
    assert w.modes()[-2:] == ["set off flag=1", "is off"] and not w.flag.exists()
    w.wake.signal("PickedUp")
    w.send("notification", "flag")
    w.wait_for("flag 0")
    assert w.modes()[-1] == "is off"


def test_not_allowed_leaves_a_screen_asked_to_come_on(world):
    w = world()
    w.blank()
    w.wake.signal("PickedUp")
    w.wait_for("is doze")
    w.send("deaf", "on", "allowed 0", "flag")
    w.wait_for("flag 0")
    assert w.modes()[-1] == "set on flag=1"


@pytest.mark.parametrize("commands", [
    ("dozes", "monitor", "allowed 1", "doze"),          # the panel dozes: it has no use for a glance
    ("version 1", "monitor", "allowed 1", "doze"),      # a phoc that doesn't know it
    ("monitor", "allowed 0", "off"),                    # the user doesn't want it
    ("monitor", "allowed 1"),                           # the screen is on
    ("allowed 1", "doze"),                              # no built-in panel
])
def test_nothing_asked_of_plinius_wake_without_need(world, commands):
    w = world()
    w.send(*commands, "notification", "notification", "flag")
    w.wait_for("flag ")
    time.sleep(0.2)
    w.wake.signal("PickedUp")
    time.sleep(0.2)
    assert not w.wake.calls
    assert not any("glance" in m for m in w.modes())


def test_plinius_wake_started_anew_is_asked_again(world):
    w = world()
    w.blank()
    w.wake.close()
    w.wake = Wake(w.bus)
    w.poll(lambda: w.wake.watchers, "the watch at the new one")
    w.wake.signal("PickedUp")
    w.wait_for("is doze")


def test_without_plinius_wake(world):
    w = world(wake=False)
    w.blank()
    w.send("notification")
    w.wait_for("is doze")


def test_an_older_plinius_wake(world):
    w = world()
    w.wake.fails = True
    w.send("monitor", "allowed 1", "doze")
    w.wait_for("No pick-up from plinius-wake")


def test_without_a_system_bus(world):
    w = world(bus=False)
    w.send("monitor", "allowed 1", "doze")
    w.wait_for("No system bus for plinius-wake")
    w.send("notification", "flag")
    w.wait_for("flag 0")


def test_the_panel_gone_during_a_glance(world):
    w = world()
    w.blank()
    w.wake.signal("PickedUp")
    w.wait_for("is doze")
    w.send("none", "flag")
    w.wait_for("flag 0")
    w.poll(lambda: not w.wake.watchers, "the watch ended")
    time.sleep(GLANCE_S * 1.5)
    assert w.modes()[-1] == "is doze"


def test_dropped_while_the_proxy_is_made(world):
    w = world()
    w.send("monitor", "allowed 1", "doze", "drop")
    w.wait_for("dropped")


def test_a_runtime_directory_that_takes_no_file(world):
    w = world()
    w.blank()
    w.flag.mkdir()
    (w.flag / "x").write_text("")
    w.wake.signal("PickedUp")
    w.wait_for("Failed to create")
    w.wait_for("is doze")


def test_the_shell_uses_it(phosh):
    shell = (phosh / "src/shell.c").read_text()
    body = function(shell.replace("static ", ""), "update_doze_allowed")
    assert "phosh_glance_set_allowed (priv->glance, allowed);" in body
    body = function(shell.replace("static ", ""), "on_new_notification")
    # Not for a notification that shows no banner either (do not disturb, the app's own switch)
    assert re.search(r"if \(phosh_notify_manager_get_show_notification_banner \(manager, notification\)\)\n"
                     r"    phosh_glance_new_notification \(priv->glance\);", body)
    body = function(shell.replace("static ", ""), "phosh_shell_set_builtin_monitor")
    assert "phosh_glance_set_monitor (priv->glance, monitor);" in body
    assert "g_clear_object (&priv->glance);" in shell
    # An older phoc offers version 1 only, and would end Phosh for the unknown mode
    wayland = (phosh / "src/phosh-wayland.c").read_text()
    bind = wayland[wayland.index("&zwlr_output_power_manager_v1_interface,"):][:200]
    assert "MIN (2, version)" in bind
    meson = (phosh / "src/meson.build").read_text()
    assert "'glance.c'," in meson and "'glance.h'," in meson


def test_both_sides_have_the_same_protocol(phosh):
    ours = (phosh / "protocol/wlr-output-power-management-unstable-v1.xml").read_text()
    patch = next((PKG / "pocketarch-phoc").glob("0069-*.patch")).read_text()
    added = [line[1:] for line in patch.split("diff --git")[1].splitlines()
             if line.startswith("+") and not line.startswith("+++")]
    assert len(added) == 4 and all(line in ours.splitlines() for line in added)
