# pocketarch-power-saver: what is off while the profile "power-saver" is active, and that all of it
# comes back. The service's main() runs on a private dbus-daemon that is both its session and its
# system bus, with fakes of the profile service, Phosh's DisplayConfig, ModemManager and logind.
# Settings live in GSettings' keyfile backend in tmp, which the service and the test both write.

import subprocess
import time
import warnings

import pytest

from dhw_daemon_bus import Daemon, PrivateBus, poll, sanitized_env
from dhw_harness import PKG, build_harness, sandboxed_source

SRC = PKG / "pocketarch-powerhint" / "pocketarch-power-saver.c"
SCHEMAS = [PKG / "pocketarch-powerhint" / "org.pocketarch.power-saver.gschema.xml",
           PKG / "pocketarch-phosh" / "org.plinius.display.gschema.xml",
           PKG / "pocketarch-ambient" / "org.plinius.ambient.gschema.xml"]
PROFILES = "org.freedesktop.UPower.PowerProfiles"
DISPLAY = "org.gnome.Mutter.DisplayConfig"
MM = "org.freedesktop.ModemManager1"
MODEM1, MODEM2 = f"/{MM.replace('.', '/')}/Modem/1", f"/{MM.replace('.', '/')}/Modem/2"
LOGIND = "org.freedesktop.login1"
PROPS = "org.freedesktop.DBus.Properties"

# MMModemMode as ofono2mm fills it: allowed, preferred
G2, G3, G4, G5 = 2, 4, 8, 16
WITH_5G = (G2 | G3 | G4 | G5, G5)
WITH_LTE = (G2 | G3 | G4, G4)
WITH_3G = (G2 | G3, G3)
ALL_MODES = [WITH_5G, WITH_LTE, WITH_3G]

XML = {
    PROFILES: f"<node><interface name='{PROFILES}'><property name='ActiveProfile' type='s' access='read'/>"
              "</interface></node>",
    DISPLAY: f"""<node><interface name='{DISPLAY}'>
<method name='GetCurrentState'><arg type='u' direction='out'/>
 <arg type='a((ssss)a(siiddada{{sv}})a{{sv}})' direction='out'/>
 <arg type='a(iiduba(ssss)a{{sv}})' direction='out'/><arg type='a{{sv}}' direction='out'/></method>
<method name='ApplyMonitorsConfig'><arg type='u' direction='in'/><arg type='u' direction='in'/>
 <arg type='a(iiduba(ssa{{sv}}))' direction='in'/><arg type='a{{sv}}' direction='in'/></method>
<signal name='MonitorsChanged'/></interface></node>""",
    "manager": """<node><interface name='org.freedesktop.DBus.ObjectManager'>
<method name='GetManagedObjects'><arg type='a{oa{sa{sv}}}' direction='out'/></method></interface></node>""",
    "modem": f"<node><interface name='{MM}.Modem'><method name='SetCurrentModes'>"
             "<arg type='(uu)' direction='in'/></method></interface></node>",
}

HARNESS = """
#define main real_main
#include "pocketarch-power-saver.c"
#undef main
int main(void) { return real_main(); }
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("ps")
    sandboxed_source(SRC, d, [])
    exe = build_harness(d, "power_saver", HARNESS, pkgs=("gio-unix-2.0",), flags=("-DRETRY_S=1",))
    schemas = d / "schemas"
    schemas.mkdir()
    for s in SCHEMAS:
        (schemas / s.name).write_text(s.read_text())
    subprocess.run(["glib-compile-schemas", "--strict", str(schemas)], check=True, capture_output=True)
    return exe, schemas


def mode(name, w, h, rate, current=False):
    from gi.repository import GLib
    return (name, w, h, rate, 1.0, [1.0], {"is-current": GLib.Variant("b", True)} if current else {})


class Phone:
    """The fakes, answered from a thread of their own, and the service under test"""

    def __init__(self, tmp, exe, schemas):
        import threading
        from gi.repository import GLib
        self.tmp, self.exe, self.schemas = tmp, exe, schemas
        self.bus = PrivateBus(tmp)
        self.ctx = GLib.MainContext.new()
        self.loop = GLib.MainLoop.new(self.ctx, False)
        self.profile, self.locked, self.serial = "balanced", False, 7
        self.rates = {"DSI-1": "120", "HDMI-A-1": None}
        self.offered = ["60", "90", "120"]
        self.builtin, self.asked = True, 0
        self.applied, self.denied, self.set_modes, self.fail_modes = [], 0, [], 0
        self.modems = {MODEM1: {"modes": WITH_5G, "supported": ALL_MODES, "calls": []}}
        self.names, self.daemon = {}, None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert self.ready.wait(10)

    def _run(self):
        from gi.repository import Gio
        self.ctx.push_thread_default()
        self.conn = self.bus.connect()

        def export(path, key):
            info = Gio.DBusNodeInfo.new_for_xml(XML[key]).interfaces[0]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                self.conn.register_object(path, info, self._call, self._get, None)
        export("/org/freedesktop/UPower/PowerProfiles", PROFILES)
        export("/org/gnome/Mutter/DisplayConfig", DISPLAY)
        export("/org/freedesktop/ModemManager1", "manager")
        export(MODEM1, "modem")
        export(MODEM2, "modem")
        self.ready.set()
        self.loop.run()
        self.ctx.pop_thread_default()

    def do(self, fn):
        """fn() in the fakes' thread"""
        import threading
        done = threading.Event()
        self.ctx.invoke_full(0, lambda: (fn(), done.set(), False)[-1])
        assert done.wait(10)

    def _get(self, conn, sender, path, iface, prop):
        from gi.repository import GLib
        return GLib.Variant("s", self.profile)

    def monitors(self):
        from gi.repository import GLib
        out = [(("DSI-1", "v", "p", "s"), [mode(r, 1080, 2400, float(r), r == self.rates["DSI-1"])
                                           for r in self.offered] + [mode("tiny", 640, 480, 60.0)],
                {"is-builtin": GLib.Variant("b", True)})]
        if not self.builtin:
            out.clear()
        if self.rates["HDMI-A-1"]:
            out.insert(0, (("HDMI-A-1", "v", "p", "s"),
                           [mode("tv", 3840, 2160, 120.0, self.rates["HDMI-A-1"] == "tv"),
                            mode("tv60", 3840, 2160, 60.0)], {}))
        return out

    def _call(self, conn, sender, path, iface, method, params, invocation):
        from gi.repository import GLib
        if method == "GetCurrentState":
            self.asked += 1
            logical = [(0, 0, 2.265625, 0, True, [("DSI-1", "v", "p", "s")], {})]
            if self.rates["HDMI-A-1"]:
                logical.append((1080, 0, 1.0, 1, False, [("HDMI-A-1", "v", "p", "s")], {}))
            invocation.return_value(GLib.Variant(
                "(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})", (self.serial, self.monitors(), logical, {})))
        elif method == "ApplyMonitorsConfig":
            if self.locked:
                self.denied += 1
                invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied",
                                             "Can't configure outputs when locked")
                return
            config = params.unpack()
            self.applied.append(config)
            for logical in config[2]:
                for connector, mode_id, _p in logical[5]:
                    self.rates[connector] = mode_id
            invocation.return_value(None)
        elif method == "GetManagedObjects":
            objects = {}
            for p, m in self.modems.items():
                props = {}
                if m["modes"]:
                    props = {"CurrentModes": GLib.Variant("(uu)", m["modes"]),
                             "SupportedModes": GLib.Variant("a(uu)", m["supported"])}
                objects[p] = {f"{MM}.Modem": props,
                              f"{MM}.Modem.Voice": {"Calls": GLib.Variant("ao", m["calls"])}}
            objects[f"/{MM.replace('.', '/')}/SIM/1"] = {f"{MM}.Sim": {}}
            invocation.return_value(GLib.Variant("(a{oa{sa{sv}}})", (objects,)))
        else:
            if self.fail_modes:
                self.fail_modes -= 1
                invocation.return_dbus_error("org.ofono.Error.Failed", "Operation failed")
                return
            modes = params.unpack()[0]
            self.set_modes.append((path, modes))
            self.modems[path]["modes"] = modes
            invocation.return_value(None)

    def own(self, *names):
        from gi.repository import Gio, GLib
        for name in names:
            self.do(lambda name=name: self.conn.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                GLib.Variant("(su)", (name, 0)), None, Gio.DBusCallFlags.NONE, 5000, None))

    def release(self, name):
        from gi.repository import Gio, GLib
        self.do(lambda: self.conn.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ReleaseName",
            GLib.Variant("(s)", (name,)), None, Gio.DBusCallFlags.NONE, 5000, None))

    def emit(self, path, iface, signal, params=None):
        def go():
            self.conn.emit_signal(None, path, iface, signal, params)
            self.conn.flush_sync(None)
        self.do(go)

    def changed(self, path, iface, props):
        from gi.repository import GLib
        self.emit(path, PROPS, "PropertiesChanged", GLib.Variant("(sa{sv}as)", (iface, props, [])))

    def set_profile(self, profile):
        from gi.repository import GLib
        self.do(lambda: setattr(self, "profile", profile))
        self.changed("/org/freedesktop/UPower/PowerProfiles", PROFILES, {"ActiveProfile": GLib.Variant("s", profile)})

    def lock(self, locked):
        """The lock as logind hears of it from Phosh"""
        from gi.repository import GLib
        self.do(lambda: setattr(self, "locked", locked))
        self.changed("/org/freedesktop/login1/session/_31", f"{LOGIND}.Session",
                     {"LockedHint": GLib.Variant("b", locked)})

    def env(self):
        return sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=self.bus.address, DBUS_SESSION_BUS_ADDRESS=self.bus.address,
                             GSETTINGS_BACKEND="keyfile", GSETTINGS_SCHEMA_DIR=self.schemas,
                             XDG_CONFIG_HOME=self.tmp / "config", XDG_STATE_HOME=self.tmp / "state",
                             XDG_DATA_DIRS=self.tmp / "none", HOME=self.tmp)

    def gsettings(self, *args):
        return subprocess.run(["gsettings", *args], env=self.env(), check=True, capture_output=True,
                              text=True).stdout.strip()

    def set(self, schema, key, value):
        self.gsettings("set", schema, key, value)

    def get(self, schema, key):
        return self.gsettings("get", schema, key)

    def option(self, key, on):
        self.set("org.pocketarch.power-saver", key, "true" if on else "false")

    def start(self):
        self.daemon = Daemon([self.exe], self.env())
        return self.daemon

    def stop(self):
        code, err, _out = self.daemon.stop()
        self.daemon = None
        assert code == 0, err
        return err

    def state(self):
        f = self.tmp / "state/pocketarch/power-saver"
        return f.read_text() if f.exists() else ""

    def close(self):
        if self.daemon:
            self.stop()
        self.ctx.invoke_full(0, lambda: (self.conn.close_sync(None), self.loop.quit(), False)[-1])
        self.thread.join(10)
        self.bus.close()


@pytest.fixture
def phone(built, tmp_path):
    p = Phone(tmp_path, *built)
    yield p
    p.close()


AOD = ("org.plinius.display", "always-on-display")
AMBIENT = "org.plinius.ambient"


def live_background(p):
    return tuple(p.get(AMBIENT, k) for k in ("effect", "video-enabled", "panorama-enabled"))


def only(p, *options):
    for o in ("always-on-display-off", "live-background-off", "low-refresh-rate", "no-5g"):
        p.option(o, o in options)


# --- settings -------------------------------------------------------------------------------------------

def test_power_saver_switches_display_and_background_off_and_back(phone):
    phone.own(PROFILES)
    phone.set(*AOD, "true")
    phone.set(AMBIENT, "effect", "snow")
    phone.set(AMBIENT, "video-enabled", "true")
    phone.start()
    phone.set_profile("power-saver")
    poll(lambda: phone.get(*AOD) == "false", what="always-on display off")
    poll(lambda: live_background(phone) == ("'none'", "false", "false"), what="background still")
    phone.set_profile("balanced")
    poll(lambda: phone.get(*AOD) == "true", what="always-on display back")
    poll(lambda: live_background(phone) == ("'snow'", "true", "false"), what="background back")
    poll(lambda: "snow" not in phone.state() and "true" not in phone.state(), what="nothing kept")


def test_what_was_off_before_stays_off(phone):
    phone.own(PROFILES)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "always-on-display-off=true" in phone.state() and "live-background-off=true" in phone.state(),
         what="looked at")
    phone.set_profile("performance")
    poll(lambda: "=true" not in phone.state(), what="done")
    assert phone.get(*AOD) == "false" and live_background(phone)[0] == "'none'"


def test_a_choice_made_while_saving_stays(phone):
    phone.own(PROFILES)
    phone.set(AMBIENT, "effect", "snow")
    phone.set(*AOD, "true")
    phone.start()
    phone.set_profile("power-saver")
    poll(lambda: phone.get(AMBIENT, "effect") == "'none'" and phone.get(*AOD) == "false", what="off")
    phone.set(AMBIENT, "effect", "rain")
    phone.set(*AOD, "true")
    # Not switched off again by the next thing that happens
    phone.option("no-5g", True)
    phone.set_profile("power-saver")
    phone.set_profile("balanced")
    poll(lambda: "=true" not in phone.state(), what="done")
    assert phone.get(AMBIENT, "effect") == "'rain'" and phone.get(*AOD) == "true"


def test_options_apply_while_saving(phone):
    phone.own(PROFILES)
    phone.set(*AOD, "true")
    phone.option("always-on-display-off", False)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "live-background-off=true" in phone.state(), what="started")
    assert phone.get(*AOD) == "true"
    phone.option("always-on-display-off", True)
    poll(lambda: phone.get(*AOD) == "false", what="switched off with the option")
    phone.option("always-on-display-off", False)
    poll(lambda: phone.get(*AOD) == "true", what="back with the option")


def test_put_back_after_the_phone_was_off_meanwhile(phone):
    phone.own(PROFILES)
    phone.set(*AOD, "true")
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: phone.get(*AOD) == "false" and "always-on-display-off=true" in phone.state(), what="off")
    phone.stop()
    assert phone.get(*AOD) == "false"
    phone.profile = "balanced"
    phone.start()
    poll(lambda: phone.get(*AOD) == "true", what="back at the next start")


def test_put_back_when_the_service_ended_in_between(phone):
    # The value is kept, the change done, "applied" not written yet
    phone.own(PROFILES)
    f = phone.tmp / "state/pocketarch/power-saver"
    f.parent.mkdir(parents=True)
    f.write_text("[settings]\norg.plinius.display.always-on-display=true\n")
    phone.start()
    poll(lambda: phone.get(*AOD) == "true", what="back")


def test_profile_service_restarting_changes_nothing(phone):
    phone.own(PROFILES)
    phone.set(*AOD, "true")
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "live-background-off=true" in phone.state(), what="saving")
    phone.release(PROFILES)
    phone.lock(False)
    assert phone.get(*AOD) == "false"
    phone.profile = "balanced"
    phone.own(PROFILES)
    poll(lambda: phone.get(*AOD) == "true", what="back with the service")


def test_without_the_packages_that_have_the_settings(phone, tmp_path):
    schemas = tmp_path / "few"
    schemas.mkdir()
    (schemas / SCHEMAS[0].name).write_text(SCHEMAS[0].read_text())
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
    phone.schemas = schemas
    phone.own(PROFILES)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "live-background-off=true" in phone.state(), what="nothing to switch, no crash")


def test_no_bus_ends_with_an_error(phone):
    env = dict(phone.env(), DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent/bus")
    d = Daemon([phone.exe], env)
    d.wait_for("WARNING")
    assert d.proc.wait(20) == 1


@pytest.mark.parametrize("blocked, message", [("state/pocketarch", "Cannot create"),
                                              ("state/pocketarch/power-saver/dir", "Cannot save what to put back")])
def test_state_that_cannot_be_written(phone, blocked, message):
    """Said in the journal, and the settings are switched and put back all the same"""
    path = phone.tmp / blocked
    if path.name == "dir":
        path.mkdir(parents=True)
    else:
        path.parent.mkdir()
        path.write_text("")
    phone.own(PROFILES)
    phone.set(*AOD, "true")
    phone.start()
    phone.set_profile("power-saver")
    phone.daemon.wait_for(message)
    poll(lambda: phone.get(*AOD) == "false", what="always-on display off")
    phone.set_profile("balanced")
    poll(lambda: phone.get(*AOD) == "true", what="always-on display back")


# --- refresh rate ---------------------------------------------------------------------------------------

def test_display_at_60_hz_and_back(phone):
    only(phone, "low-refresh-rate")
    phone.own(PROFILES, DISPLAY)
    phone.start()
    phone.set_profile("power-saver")
    poll(lambda: phone.rates["DSI-1"] == "60", what="60 Hz")
    serial, method, logical, _p = phone.applied[0]
    # Persistent: Phosh acts on nothing else. Place, scale and primary as they were
    assert (serial, method) == (7, 2)
    assert logical == [(0, 0, 2.265625, 0, True, [("DSI-1", "60", {})])]
    phone.set_profile("balanced")
    poll(lambda: phone.rates["DSI-1"] == "120", what="120 Hz again")
    poll(lambda: "[display]" not in phone.state(), what="nothing kept")


def test_a_monitor_at_the_port_keeps_its_mode(phone):
    only(phone, "low-refresh-rate")
    phone.rates["HDMI-A-1"] = "tv"
    phone.own(PROFILES, DISPLAY)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: phone.applied, what="applied")
    assert phone.applied[0][2] == [(0, 0, 2.265625, 0, True, [("DSI-1", "60", {})]),
                                   (1080, 0, 1.0, 1, False, [("HDMI-A-1", "tv", {})])]


def test_a_monitor_without_a_mode_waits_for_the_next_change(phone):
    only(phone, "low-refresh-rate")
    phone.rates["HDMI-A-1"] = "none yet"
    phone.own(PROFILES, DISPLAY)
    phone.profile = "power-saver"
    phone.start().wait_for("HDMI-A-1 has no mode yet")
    assert not phone.applied
    phone.do(lambda: phone.rates.update({"HDMI-A-1": "tv"}))
    phone.emit("/org/gnome/Mutter/DisplayConfig", DISPLAY, "MonitorsChanged")
    poll(lambda: phone.rates["DSI-1"] == "60", what="60 Hz")


def refused(p, more_than):
    """Phosh refused at least once more, and nobody asks again by themselves: only the unlock can help"""
    poll(lambda: p.denied > more_than, what="refused while locked")
    while True:
        before = p.denied
        time.sleep(0.5)
        if p.denied == before:
            return before


def test_locked_screen_changes_at_the_unlock_both_ways(phone):
    only(phone, "low-refresh-rate")
    phone.own(PROFILES, DISPLAY, LOGIND)
    phone.start()
    phone.lock(True)
    phone.set_profile("power-saver")
    n = refused(phone, 0)
    assert phone.rates["DSI-1"] == "120"
    phone.lock(False)
    poll(lambda: phone.rates["DSI-1"] == "60", what="60 Hz at the unlock")
    phone.lock(True)
    phone.set_profile("balanced")
    n = refused(phone, n)
    # Locking (again) is no reason to try
    phone.lock(True)
    time.sleep(0.3)
    assert phone.denied == n and phone.rates["DSI-1"] == "60"
    phone.lock(False)
    poll(lambda: phone.rates["DSI-1"] == "120", what="120 Hz at the unlock")


def test_phone_display_off_beside_a_monitor(phone):
    """Only a monitor lit: it keeps its mode; the phone's own display follows once it is back"""
    only(phone, "low-refresh-rate")
    phone.rates["HDMI-A-1"] = "tv"
    phone.builtin = False
    phone.own(PROFILES, DISPLAY)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: phone.asked, what="asked")
    time.sleep(0.3)
    assert not phone.applied
    phone.do(lambda: setattr(phone, "builtin", True))
    phone.emit("/org/gnome/Mutter/DisplayConfig", DISPLAY, "MonitorsChanged")
    poll(lambda: phone.rates["DSI-1"] == "60", what="60 Hz")


def test_a_rate_no_longer_there_is_not_put_back(phone):
    only(phone, "low-refresh-rate")
    phone.own(PROFILES, DISPLAY)
    phone.start()
    phone.set_profile("power-saver")
    poll(lambda: "low-refresh-rate=true" in phone.state(), what="60 Hz")
    phone.do(lambda: phone.offered.remove("120"))
    phone.set_profile("balanced")
    poll(lambda: "[display]" not in phone.state(), what="forgotten")
    assert phone.rates["DSI-1"] == "60" and len(phone.applied) == 1


def test_saving_that_ends_before_the_unlock_changes_nothing(phone):
    only(phone, "low-refresh-rate")
    phone.own(PROFILES, DISPLAY, LOGIND)
    phone.locked = True
    phone.profile = "power-saver"
    phone.start().wait_for("not changed yet")
    phone.set_profile("balanced")
    poll(lambda: "[display]" not in phone.state(), what="forgotten")
    phone.lock(False)
    time.sleep(0.3)
    assert not phone.applied and phone.rates["DSI-1"] == "120"


@pytest.mark.parametrize("offered, rate", [(["60", "90", "120"], "60"), (["90", "120"], "120")])
def test_nothing_to_lower(phone, offered, rate):
    """Already at 60 Hz, or a display without such a mode of this size"""
    only(phone, "low-refresh-rate")
    phone.offered, phone.rates["DSI-1"] = offered, rate
    phone.own(PROFILES, DISPLAY)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "low-refresh-rate=true" in phone.state(), what="looked at")
    phone.set_profile("balanced")
    poll(lambda: "low-refresh-rate=true" not in phone.state(), what="done")
    assert not phone.applied


def test_a_rate_picked_while_saving_stays(phone):
    only(phone, "low-refresh-rate")
    phone.own(PROFILES, DISPLAY)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "low-refresh-rate=true" in phone.state(), what="60 Hz")
    phone.do(lambda: phone.rates.update({"DSI-1": "90"}))
    phone.set_profile("balanced")
    poll(lambda: "low-refresh-rate=true" not in phone.state(), what="done")
    assert phone.rates["DSI-1"] == "90" and len(phone.applied) == 1


def test_phosh_starting_later(phone):
    only(phone, "low-refresh-rate")
    phone.own(PROFILES)
    phone.profile = "power-saver"
    phone.start()
    phone.own(DISPLAY)
    poll(lambda: phone.rates["DSI-1"] == "60", what="60 Hz once Phosh is there")


# --- network mode ---------------------------------------------------------------------------------------

def test_lte_instead_of_5g_and_back(phone):
    only(phone, "no-5g")
    phone.modems[MODEM2] = {"modes": WITH_3G, "supported": ALL_MODES, "calls": []}
    phone.own(PROFILES, MM)
    phone.start()
    phone.set_profile("power-saver")
    poll(lambda: "Modem/2]\ndone=true" in phone.state() and phone.modems[MODEM1]["modes"] == WITH_LTE, what="LTE")
    phone.set_profile("balanced")
    poll(lambda: phone.modems[MODEM1]["modes"] == WITH_5G, what="5G again")
    # The other SIM, on 3G by choice, was not touched
    poll(lambda: "Modem" not in phone.state(), what="nothing kept")
    assert phone.set_modes == [(MODEM1, WITH_LTE), (MODEM1, WITH_5G)]


def test_not_during_a_call(phone):
    only(phone, "no-5g")
    phone.modems[MODEM1]["calls"] = [f"/{MM.replace('.', '/')}/Call/1"]
    phone.own(PROFILES, MM)
    phone.profile = "power-saver"
    phone.start()
    time.sleep(1.5)
    assert not phone.set_modes
    phone.do(lambda: phone.modems[MODEM1].update(calls=[]))
    poll(lambda: phone.set_modes == [(MODEM1, WITH_LTE)], what="LTE after the call")


def test_a_refused_or_late_modem_is_tried_again(phone):
    only(phone, "no-5g")
    phone.fail_modes = 1
    phone.modems[MODEM2] = {"modes": None, "supported": [], "calls": []}
    phone.own(PROFILES, MM)
    phone.profile = "power-saver"
    phone.start().wait_for("network mode not set")
    poll(lambda: phone.modems[MODEM1]["modes"] == WITH_LTE, what="LTE at the second try")
    phone.do(lambda: phone.modems[MODEM2].update(modes=WITH_5G, supported=ALL_MODES))
    poll(lambda: phone.modems[MODEM2]["modes"] == WITH_LTE, what="LTE on the late modem")


def test_a_modem_added_later(phone):
    from gi.repository import GLib
    only(phone, "no-5g")
    phone.own(PROFILES, MM)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: phone.modems[MODEM1]["modes"] == WITH_LTE, what="LTE")
    phone.do(lambda: phone.modems.update({MODEM2: {"modes": WITH_5G, "supported": ALL_MODES, "calls": []}}))
    phone.emit("/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager", "InterfacesAdded",
               GLib.Variant("(oa{sa{sv}})", (MODEM2, {})))
    poll(lambda: phone.modems[MODEM2]["modes"] == WITH_LTE, what="LTE on the added modem")


def test_a_modem_that_cannot_do_without_5g(phone):
    only(phone, "no-5g")
    phone.modems[MODEM1]["supported"] = [WITH_5G]
    phone.own(PROFILES, MM)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "done=true" in phone.state(), what="looked at")
    assert not phone.set_modes


def test_5g_back_when_the_modem_returns(phone):
    only(phone, "no-5g")
    phone.own(PROFILES, MM)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "done=true" in phone.state(), what="LTE")
    phone.release(MM)
    phone.set_profile("balanced")
    phone.own(MM)
    poll(lambda: phone.modems[MODEM1]["modes"] == WITH_5G, what="5G with the modem")


def test_network_mode_picked_while_saving_stays(phone):
    only(phone, "no-5g")
    phone.own(PROFILES, MM)
    phone.profile = "power-saver"
    phone.start()
    poll(lambda: "done=true" in phone.state(), what="LTE")
    phone.do(lambda: phone.modems[MODEM1].update(modes=WITH_3G))
    phone.set_profile("balanced")
    poll(lambda: "Modem" not in phone.state(), what="done")
    assert phone.modems[MODEM1]["modes"] == WITH_3G
