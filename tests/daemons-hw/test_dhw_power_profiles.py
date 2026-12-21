# pocketarch-power-profiles: power-profiles-daemon's D-Bus interface for GNOME Settings > Power,
# the device's profiles from its files, holds, polkit, and the Android properties it sets. The
# daemon's main() runs on a private dbus-daemon (dhw_daemon_bus) with a fake polkit; Android's
# property service is a Unix socket in tmp that speaks bionic's protocol and records what is set,
# the processor's cpufreq policies a directory of files in tmp.

import os
import shutil
import socket
import struct
import threading
import time

import pytest

from dhw_daemon_bus import Daemon, FakeService, PrivateBus, poll, sanitized_env
from dhw_harness import PKG, build_harness, sandboxed_source

SRC = PKG / "pocketarch-powerhint" / "pocketarch-power-profiles.c"
NAME = "org.freedesktop.UPower.PowerProfiles"
PATH = "/org/freedesktop/UPower/PowerProfiles"
PROPS = "org.freedesktop.DBus.Properties"
ULTRA = PKG / "ctwo-device" / "ctwo-power-profiles.conf"

HARNESS = r"""
#include <gio/gio.h>
#include <stdlib.h>
#include <string.h>
/* FAKE_UID stands in for the bus's answer about the caller (root cannot be had in a test) */
static GVariant *fake_call_sync(GDBusConnection *c, const char *dest, const char *path, const char *iface,
				const char *method, GVariant *params, const GVariantType *reply, GDBusCallFlags flags,
				int timeout, GCancellable *cancel, GError **error)
{
	if (!strcmp(method, "GetConnectionUnixUser") && getenv("FAKE_UID")) {
		g_variant_unref(g_variant_ref_sink(params));
		return g_variant_ref_sink(g_variant_new("(u)", (guint32)atoi(getenv("FAKE_UID"))));
	}
	return g_dbus_connection_call_sync(c, dest, path, iface, method, params, reply, flags, timeout, cancel, error);
}
#define g_dbus_connection_call_sync fake_call_sync
#define main real_main
#include "pocketarch-power-profiles.c"
#undef main
#undef g_dbus_connection_call_sync

int main(void)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	return real_main();
}
"""

POLKIT_XML = """<node><interface name='org.freedesktop.PolicyKit1.Authority'>
<method name='CheckAuthorization'>
 <arg type='(sa{sv})' direction='in'/><arg type='s' direction='in'/><arg type='a{ss}' direction='in'/>
 <arg type='u' direction='in'/><arg type='s' direction='in'/><arg type='(bba{ss})' direction='out'/>
</method></interface></node>"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("pp")
    sandboxed_source(SRC, d, [
        ('"/usr/share/pocketarch-power-profiles"', f'"{d}/profiles"'),
        ('"/var/lib/pocketarch-power-profiles/state"', f'"{d}/state"'),
        ('"/dev/socket"', f'"{d}/socket"'),
        ('"/sys/devices/system/cpu/cpufreq"', f'"{d}/cpufreq"'),
    ])
    return d, build_harness(d, "power_profiles", HARNESS, pkgs=("gio-unix-2.0",),
                            flags=("-DRETRY_S=1", "-DPROPERTY_TIMEOUT_S=1", "-DDEGRADED_S=1"))


class PropertyService:
    """Android's property service: answers each set with the next code of `answers` (then 0)"""

    def __init__(self, path):
        self.path, self.sets, self.answers = str(path), [], []
        self.open()

    def open(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(8)
        threading.Thread(target=self.serve, args=(self.sock,), daemon=True).start()

    def serve(self, sock):
        while True:
            try:
                c, _a = sock.accept()
            except OSError:
                return
            with c:
                f = c.makefile("rb")
                command, = struct.unpack("<I", f.read(4))
                fields = []
                for _i in range(2):
                    n, = struct.unpack("<I", f.read(4))
                    fields.append(f.read(n).decode())
                assert command == 0x00020001
                self.sets.append(tuple(fields))
                c.sendall(struct.pack("<i", self.answers.pop(0) if self.answers else 0))

    def stop_listening(self):
        # shutdown wakes the accept() of the thread; close alone would leave it waiting
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def restart(self):
        """The container starts anew: the socket goes and comes back"""
        self.stop_listening()
        os.unlink(self.path)
        time.sleep(0.1)
        self.open()

    def close(self):
        self.stop_listening()


class Polkit:
    def __init__(self, bus):
        self.answer = True
        self.service = FakeService(bus, "org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority",
                                   POLKIT_XML, {"CheckAuthorization": self.check})

    def check(self, params):
        from gi.repository import GLib
        return GLib.Variant("((bba{ss}))", ((self.answer, False, {}),))

    def actions(self):
        return [c[1][1] for c in self.service.calls]


@pytest.fixture
def setup(built, tmp_path):
    d, exe = built
    (d / "profiles").mkdir(exist_ok=True)
    (d / "socket").mkdir(exist_ok=True)
    for f in [*(d / "profiles").iterdir(), d / "state", d / "socket" / "property_service", d / "cpufreq"]:
        if f.is_dir():
            shutil.rmtree(f)
        else:
            f.unlink(missing_ok=True)
    bus = PrivateBus(tmp_path)
    services = []
    yield d, exe, bus, services
    for s in services:
        s.close()
    bus.close()


def start(setup, **env):
    d, exe, bus, _services = setup
    p = Daemon([exe], sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=bus.address, **env))
    bus.wait_name(NAME)
    return p


def props(setup):
    d, exe, bus, services = setup
    s = PropertyService(d / "socket" / "property_service")
    services.append(s)
    return s


def polkit(setup):
    s = Polkit(setup[2])
    setup[3].append(s.service)
    return s


def get(bus, prop):
    from gi.repository import GLib
    return bus.call(NAME, PATH, PROPS, "Get", GLib.Variant("(ss)", (NAME, prop)), "(v)")[0]


def set_profile(bus, profile):
    """The user picks a profile in GNOME Settings (a caller of its own)"""
    from gi.repository import GLib
    return bus.call(NAME, PATH, PROPS, "Set", GLib.Variant("(ssv)", (NAME, "ActiveProfile", GLib.Variant("s", profile))))


def dbus_error(fn, *args):
    from gi.repository import GLib
    with pytest.raises(GLib.Error) as e:
        fn(*args)
    return e.value.message


class Client:
    """A client of its own on the bus (an app): calls, and the signals it got"""

    def __init__(self, bus):
        from gi.repository import Gio
        self.conn = bus.connect()
        self.signals = []
        self.conn.signal_subscribe(NAME, None, None, PATH, None, Gio.DBusSignalFlags.NONE,
                                   lambda c, s, p, i, n, params: self.signals.append((n, params.unpack())))

    def call(self, method, params, reply="()", iface=NAME):
        from gi.repository import Gio, GLib
        return self.conn.call_sync(NAME, PATH, iface, method, params, GLib.VariantType(reply),
                                   Gio.DBusCallFlags.NONE, 5000, None).unpack()

    def set(self, profile):
        from gi.repository import GLib
        return self.call("Set", GLib.Variant("(ssv)", (NAME, "ActiveProfile", GLib.Variant("s", profile))), iface=PROPS)

    def hold(self, profile, app="org.example.App"):
        from gi.repository import GLib
        return self.call("HoldProfile", GLib.Variant("(sss)", (profile, "Testing", app)), "(u)")[0]

    def release(self, cookie):
        from gi.repository import GLib
        return self.call("ReleaseProfile", GLib.Variant("(u)", (cookie,)))

    def pump(self, until, what):
        from gi.repository import GLib
        end = time.monotonic() + 10
        while not until():
            assert time.monotonic() < end, what
            GLib.MainContext.default().iteration(False)
            time.sleep(0.01)

    def close(self):
        self.conn.close_sync(None)


def profile_names(bus):
    return [p["Profile"] for p in get(bus, "Profiles")]


# --- without a device file: what power-profiles-daemon's placeholder offers -----------------------------

def test_without_device_file_power_saver_and_balanced(setup):
    d, exe, bus, _s = setup
    p = start(setup)
    assert profile_names(bus) == ["power-saver", "balanced"]
    assert get(bus, "Profiles")[0] == {"Profile": "power-saver", "Driver": "pocketarch", "PlatformDriver": "pocketarch"}
    assert (get(bus, "ActiveProfile"), get(bus, "PerformanceDegraded"), get(bus, "PerformanceInhibited"),
            get(bus, "Actions"), get(bus, "ActionsInfo"), get(bus, "ActiveProfileHolds"),
            get(bus, "BatteryAware"), get(bus, "Version")) == ("balanced", "", "", [], [], [], False, "0.2")
    assert "No profile performance" in dbus_error(set_profile, bus, "performance")
    assert "No profile fast" in dbus_error(set_profile, bus, "fast")
    # GDBus itself refuses what the interface does not have or does not let write
    assert "No such property" in dbus_error(get, bus, "Nonsense")
    from gi.repository import GLib
    assert "not writable" in dbus_error(bus.call, NAME, PATH, PROPS, "Set",
                                     GLib.Variant("(ssv)", (NAME, "Version", GLib.Variant("s", "1"))))
    c = Client(bus)
    assert "Cannot hold profile performance" in dbus_error(c.hold, "performance")
    assert "Cannot hold profile balanced" in dbus_error(c.hold, "balanced")
    c.close()
    code, err, _out = p.stop()
    # Nothing to set without a device file: the property service is never asked
    assert code == 0 and "Cannot set" not in err


# --- the Edge 50 Ultra's file ---------------------------------------------------------------------------------

def ultra(d):
    (d / "profiles" / "ctwo.conf").write_text(ULTRA.read_text())


def test_ultra_file_offers_performance(setup):
    d, exe, bus, _s = setup
    ultra(d)
    service, pk = props(setup), polkit(setup)
    p = start(setup)
    assert profile_names(bus) == ["power-saver", "balanced", "performance"]
    # At start the vendor's default
    poll(lambda: service.sets == [("vendor.thermal.mode", "")], what="default at start")
    c = Client(bus)
    c.set("performance")
    assert get(bus, "ActiveProfile") == "performance" and service.sets[-1] == ("vendor.thermal.mode", "perf")
    assert pk.actions() == ["org.freedesktop.UPower.PowerProfiles.switch-profile"]
    c.pump(lambda: ("PropertiesChanged", (NAME, {"ActiveProfile": "performance"}, [])) in c.signals,
           "PropertiesChanged")
    assert "[state]\nprofile=performance" in (d / "state").read_text()
    # The same again sets nothing
    n = len(service.sets)
    c.set("performance")
    assert len(service.sets) == n
    c.set("power-saver")
    assert service.sets[-1] == ("vendor.thermal.mode", "")
    c.set("performance")
    c.close()
    code, err, _out = p.stop()
    # At the end the vendor's default again, and the profile is kept for the next start
    assert code == 0 and service.sets[-1] == ("vendor.thermal.mode", "")
    assert "Power profile performance" in err
    service.sets.clear()
    p = start(setup)
    assert get(bus, "ActiveProfile") == "performance"
    poll(lambda: service.sets == [("vendor.thermal.mode", "perf")], what="kept profile at start")
    p.stop()


def test_polkit_decides_for_everyone_but_root(setup):
    d, exe, bus, _s = setup
    ultra(d)
    service, pk = props(setup), polkit(setup)
    pk.answer = False
    p = start(setup)
    assert "Not allowed to switch" in dbus_error(set_profile, bus, "performance")
    c = Client(bus)
    assert "Not allowed to hold" in dbus_error(c.hold, "performance")
    assert get(bus, "ActiveProfile") == "balanced" and ("vendor.thermal.mode", "perf") not in service.sets
    c.close()
    p.stop()
    # root needs no polkit
    p = start(setup, FAKE_UID="0")
    calls = len(pk.actions())
    set_profile(bus, "performance")
    assert get(bus, "ActiveProfile") == "performance" and len(pk.actions()) == calls
    p.stop()


def test_without_polkit_nobody_switches(setup):
    d, exe, bus, _s = setup
    ultra(d)
    props(setup)
    p = start(setup)
    assert "Not allowed to switch" in dbus_error(set_profile, bus, "performance")
    _code, err, _out = p.stop()
    assert "polkit: " in err


# --- holds ----------------------------------------------------------------------------------------------------

def test_holds(setup):
    d, exe, bus, _s = setup
    ultra(d)
    service, pk = props(setup), polkit(setup)
    p = start(setup)
    game, saver = Client(bus), Client(bus)
    first = game.hold("performance", "org.example.Game")
    assert get(bus, "ActiveProfile") == "performance" and service.sets[-1] == ("vendor.thermal.mode", "perf")
    assert get(bus, "ActiveProfileHolds") == [
        {"Profile": "performance", "Reason": "Testing", "ApplicationId": "org.example.Game"}]
    assert pk.actions()[-1] == "org.freedesktop.UPower.PowerProfiles.hold-profile"
    # Power Saver wins over Performance
    second = saver.hold("power-saver")
    assert second == first + 1 and get(bus, "ActiveProfile") == "power-saver"
    assert service.sets[-1] == ("vendor.thermal.mode", "")
    # Only the app that holds may release
    assert f"No hold {second}" in dbus_error(game.release, second)
    assert "No hold 99" in dbus_error(saver.release, 99)
    saver.release(second)
    assert get(bus, "ActiveProfile") == "performance"
    saver.pump(lambda: ("ProfileReleased", (second,)) in saver.signals, "ProfileReleased")
    # The app leaves the bus: its hold ends
    game.close()
    poll(lambda: get(bus, "ActiveProfile") == "balanced", what="hold of a gone app ends")
    assert get(bus, "ActiveProfileHolds") == [] and service.sets[-1] == ("vendor.thermal.mode", "")
    # The user picks a profile: every hold ends, the choice counts
    third = saver.hold("power-saver")
    set_profile(bus, "performance")
    assert get(bus, "ActiveProfileHolds") == [] and get(bus, "ActiveProfile") == "performance"
    saver.pump(lambda: ("ProfileReleased", (third,)) in saver.signals, "ProfileReleased at the user's pick")
    saver.close()
    _code, err, _out = p.stop()
    assert "Hold 1 of org.example.Game (performance): Testing" in err and f"Hold {third} of" in err


def test_a_hold_does_not_change_the_kept_choice(setup):
    d, exe, bus, _s = setup
    ultra(d)
    props(setup), polkit(setup)
    p = start(setup)
    c = Client(bus)
    c.hold("performance")
    c.close()
    p.stop()
    assert not (d / "state").exists()


# --- the container --------------------------------------------------------------------------------------------

def test_container_restart_sets_the_profile_again(setup):
    d, exe, bus, _s = setup
    ultra(d)
    (d / "state").write_text("[state]\nprofile=performance\n")
    service = props(setup)
    p = start(setup)
    poll(lambda: service.sets == [("vendor.thermal.mode", "perf")], what="set at start")
    service.restart()
    poll(lambda: service.sets == [("vendor.thermal.mode", "perf")] * 2, what="set again after the restart")
    p.stop()


def test_container_later_and_refusals_are_tried_again(setup):
    d, exe, bus, _s = setup
    ultra(d)
    (d / "state").write_text("[state]\nprofile=performance\n")
    # No container yet: the set fails and is tried again every RETRY_S (1 s here)
    p = start(setup)
    p.wait_for("Cannot set vendor.thermal.mode to \"perf\" (answer -1)")
    service = props(setup)
    service.answers = [5]
    poll(lambda: ("vendor.thermal.mode", "perf") in service.sets, what="set once the container is there")
    # The socket came (a set may come from the watch at once): the refusal (5) is tried again too
    poll(lambda: len(service.sets) >= 2 and service.sets[-1] == ("vendor.thermal.mode", "perf") and not service.answers,
         what="refusal tried again")
    time.sleep(1.5)
    sets = len(service.sets)
    time.sleep(1.5)
    assert len(service.sets) == sets, "no more sets once one went through"
    _code, err, _out = p.stop()
    assert "(answer 5)" in err


# --- throttling --------------------------------------------------------------------------------------------

def policy(d, name, top, allowed):
    """A cpufreq policy of the processor: its top clock and the one it is allowed now"""
    p = d / "cpufreq" / name
    p.mkdir(parents=True, exist_ok=True)
    (p / "cpuinfo_max_freq").write_text(f"{top}\n")
    (p / "scaling_max_freq").write_text(f"{allowed}\n")


def test_performance_held_down_by_temperature(setup):
    d, exe, bus, _s = setup
    ultra(d)
    props(setup), polkit(setup)
    # The Edge 50 Ultra's three clusters; the fast core is held down already, as at 38 °C
    policy(d, "policy0", 2016000, 2016000)
    policy(d, "policy3", 2803200, 2803200)
    policy(d, "policy7", 3014400, 2457600)
    # Not a policy, and a policy whose files cannot be read: neither counts
    (d / "cpufreq" / "boost").write_text("1\n")
    (d / "cpufreq" / "policy9").mkdir()
    p = start(setup)
    c = Client(bus)
    # Balanced throttles as the vendor wants it: nothing to say
    time.sleep(1.5)
    assert get(bus, "PerformanceDegraded") == ""
    c.set("performance")
    # Looked at at once on the switch
    assert get(bus, "PerformanceDegraded") == "high-operating-temperature"
    c.pump(lambda: ("PropertiesChanged", (NAME, {"PerformanceDegraded": "high-operating-temperature"}, []))
           in c.signals, "PropertiesChanged degraded")
    # Cooled down: full clock again
    policy(d, "policy7", 3014400, 3014400)
    poll(lambda: get(bus, "PerformanceDegraded") == "", what="full clock again")
    c.pump(lambda: ("PropertiesChanged", (NAME, {"PerformanceDegraded": ""}, [])) in c.signals,
           "PropertiesChanged full clock")
    policy(d, "policy3", 2803200, 2361600)
    poll(lambda: get(bus, "PerformanceDegraded") == "high-operating-temperature", what="held down again")
    # Back to Balanced: no longer looked at, and said at once
    c.set("balanced")
    assert get(bus, "PerformanceDegraded") == ""
    policy(d, "policy3", 2803200, 1401600)
    time.sleep(1.5)
    assert get(bus, "PerformanceDegraded") == ""
    # A hold of Performance (the benchmark app) is looked at as well
    c.hold("performance")
    assert get(bus, "PerformanceDegraded") == "high-operating-temperature"
    c.close()
    poll(lambda: get(bus, "PerformanceDegraded") == "", what="hold ended")
    _code, err, _out = p.stop()
    assert "Performance held down by the phone's temperature" in err and "Performance at full clock again" in err


def test_performance_kept_from_the_last_start_is_looked_at(setup):
    d, exe, bus, _s = setup
    ultra(d)
    (d / "state").write_text("[state]\nprofile=performance\n")
    props(setup)
    policy(d, "policy7", 3014400, 2457600)
    p = start(setup)
    assert get(bus, "PerformanceDegraded") == "high-operating-temperature"
    p.stop()


def test_without_cpufreq_nothing_is_held_down(setup):
    d, exe, bus, _s = setup
    ultra(d)
    props(setup), polkit(setup)
    p = start(setup)
    set_profile(bus, "performance")
    time.sleep(1.5)
    assert get(bus, "PerformanceDegraded") == ""
    p.stop()


# --- the device files --------------------------------------------------------------------------------------------

def test_device_files_in_order_and_bad_lines(setup):
    d, exe, bus, _s = setup
    (d / "profiles" / "10-a.conf").write_text(
        "[performance]\nAndroidProperties=a.mode=fast;nonsense;=nothing;b.mode=\n[unknown]\nAndroidProperties=x=1\n")
    (d / "profiles" / "20-b.conf").write_text("[performance]\nAndroidProperties=a.mode=faster\n"
                                             "[power-saver]\nAndroidProperties=c.mode=slow\n")
    (d / "profiles" / "30-broken.conf").write_text("not a key file\n")
    (d / "profiles" / "readme.txt").write_text("[performance]\nAndroidProperties=z=1\n")
    (d / "state").write_text("[state]\nprofile=nonsense\n")
    service, _pk = props(setup), polkit(setup)
    p = start(setup)
    assert get(bus, "ActiveProfile") == "balanced"
    # Every property any profile names, "" where the profile does not name it
    poll(lambda: sorted(service.sets) == [("a.mode", ""), ("b.mode", ""), ("c.mode", "")], what="balanced")
    service.sets.clear()
    set_profile(bus, "performance")
    # The later file wins for the same property
    assert service.sets == [("a.mode", "faster"), ("b.mode", ""), ("c.mode", "")]
    service.sets.clear()
    set_profile(bus, "power-saver")
    assert service.sets == [("a.mode", ""), ("b.mode", ""), ("c.mode", "slow")]
    _code, err, _out = p.stop()
    assert "AndroidProperties: no name=value: nonsense" in err and "no name=value: =nothing" in err
    assert "Cannot read" in err and "30-broken.conf" in err and "z" not in [s[0] for s in service.sets]


def test_a_kept_profile_the_phone_no_longer_offers(setup):
    d, exe, bus, _s = setup
    (d / "state").write_text("[state]\nprofile=performance\n")
    p = start(setup)
    assert get(bus, "ActiveProfile") == "balanced"
    p.stop()


def test_state_that_cannot_be_saved(setup):
    d, exe, bus, _s = setup
    ultra(d)
    (d / "state").mkdir()
    props(setup), polkit(setup)
    p = start(setup)
    set_profile(bus, "performance")
    _code, err, _out = p.stop()
    (d / "state").rmdir()
    assert "Cannot save the profile" in err


def test_name_taken(setup):
    d, exe, bus, services = setup
    other = FakeService(bus, NAME, "/x", "<node><interface name='x.y'/></node>", {})
    services.append(other)
    p = Daemon([exe], sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=bus.address))
    # It ends by itself
    assert p.proc.wait(timeout=20) == 0
    _code, err, _out = p.stop()
    assert "Lost or could not own" in err


# --- the device package --------------------------------------------------------------------------------------

def test_ultra_file_sets_motorolas_performance_rules():
    from gi.repository import GLib
    k = GLib.KeyFile()
    k.load_from_file(str(ULTRA), GLib.KeyFileFlags.NONE)
    assert k.get_groups()[0] == ["performance"]
    assert k.get_string_list("performance", "AndroidProperties") == ["vendor.thermal.mode=perf"]
    pkgbuild = (PKG / "ctwo-device" / "PKGBUILD").read_text()
    assert '/usr/share/pocketarch-power-profiles/ctwo.conf' in pkgbuild and "'pocketarch-powerhint>=0.2'" in pkgbuild
