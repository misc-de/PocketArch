# plinius-auracast: the daemon behind Share Audio. Start writes the WirePlumber fragment (roles,
# broadcast settings, a new password unless public; 0600) and restarts WirePlumber, waits for the
# broadcast's output of the new WirePlumber and unmutes it; Stop removes the fragment, restarts
# WirePlumber and gives the output chosen before back. What receivers list (name, Broadcast ID,
# password, quality) is registered with BlueZ while WirePlumber is down, without the name, which
# follows once the broadcast runs. A broadcast that does not go out although something plays gets bluetoothd started anew once, then it ends. It also ends
# after five minutes without playing, when its output goes away and when Bluetooth goes off.
# Leftover fragments go at the daemon's start and before WirePlumber's first start (the clean
# unit). bluetoothd has its LE Audio options only while the broadcast runs (pocketarch-le-audio,
# whose start disconnects every device: they are connected again). The buses, pw-dump, wpctl,
# pw-metadata and systemctl are fakes; the files live in tmp_path.

import configparser
import json
import os
import re
import stat

import pytest
from gi.repository import Gio, GLib

from conftest import PKG, load_script
from desktop_mainrun import run_as_main

DIR = PKG / "pocketarch-auracast"
DAEMON = DIR / "plinius-auracast-daemon.py"
LE_AUDIO = "pocketarch-le-audio.service"
HEADSET, KEYBOARD, WATCH = (f"/org/bluez/hci0/dev_{i}" for i in ("AA", "BB", "CC"))


@pytest.fixture(scope="module")
def mod():
    return load_script(DAEMON, "plinius_auracast_daemon_under_test")


class Settings:
    def __init__(self, **values):
        self.values = dict({"public": False, "quality": "standard"}, **values)
        self.handlers = []

    def get_boolean(self, key):
        return self.values[key]

    get_string = get_boolean

    def set(self, key, value):
        self.values[key] = value
        for signal, handler in list(self.handlers):
            if signal == f"changed::{key}":
                handler(self, key)

    def connect(self, signal, handler):
        self.handlers.append((signal, handler))


class System:
    """BlueZ on the system bus: the adapter's power and the devices (path -> [connected, UUIDs])."""

    def __init__(self, powered=True, fail=False):
        self.powered, self.fail = powered, fail
        self.devices = {}
        self.connects = []
        self.subscriptions = []
        self.goes_out = True        # what plays reaches the transport
        self.objects = {}           # registration -> (path, interface, get, set)
        self.registered = []        # the announcements, as BlueZ read them
        self.unregistered = 0
        self.instance, self.refuses = 1, False
        self.signals = []           # what the daemon told BlueZ: (path, parameters)
        self.on_register = lambda: None

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        assert name == "org.bluez"
        if self.fail:
            raise GLib.Error("no BlueZ")
        if method == "GetManagedObjects":
            assert path == "/"
            V = GLib.Variant
            objects = {"/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": V("b", self.powered)}}}
            objects.update({p: {"org.bluez.Device1": {"Connected": V("b", c), "UUIDs": V("as", u)}}
                            for p, (c, u) in self.devices.items()})
            objects["/org/bluez/hci0/pac_bcast0/fd0"] = {"org.bluez.MediaTransport1": {
                "State": V("s", "active" if self.goes_out else "idle")}}
            objects["/org/bluez/hci0/dev_AA/fd1"] = {"org.bluez.MediaTransport1": {"State": V("s", "active")}}
            return V("(a{oa{sa{sv}}})", (objects,))
        if method == "UnregisterAdvertisement":
            assert (path, iface) == ("/org/bluez/hci0", "org.bluez.LEAdvertisingManager1")
            assert params.unpack() == ("/org/plinius/Auracast/announcement",)
            self.unregistered += 1
            if self.unregistered > len(self.registered):
                raise GLib.Error("Does Not Exist")
            return None
        assert (path, method) == ("/org/bluez/hci0", "GetAll")
        return GLib.Variant("(a{sv})", ({"Powered": GLib.Variant("b", self.powered)},))

    def register_object(self, path, info, call, get, set_):
        self.objects[len(self.objects) + 1] = (path, info, call, get, set_)
        return len(self.objects)

    def unregister_object(self, registration):
        self.objects[registration] = None

    def register_advertisement(self, params, callback):
        """bluetoothd: reads the announcement, tells its advertising set, then answers. All of it in
        the caller's own main context: the default one could run other calls in between."""
        path, options = params.unpack()
        obj, info, _call, get, set_ = self.objects[max(self.objects)]
        assert (path, options, info.name) == (obj, {}, "org.bluez.LEAdvertisement1")
        context = GLib.MainContext.get_thread_default()
        assert context is not None and context != GLib.MainContext.default()

        def answer(*_):
            if not self.refuses:
                props = {p.name: get(None, None, None, None, p.name) for p in info.properties}
                assert {p.name: p.signature for p in info.properties} == {
                    n: v.get_type_string() for n, v in props.items()}
                self.registered.append({n: v.unpack() for n, v in props.items()})
                assert set_(None, None, None, None, "Instance", GLib.Variant("y", self.instance))
            callback(self, "result")
            return False
        self.on_register()
        source = GLib.idle_source_new()
        source.set_callback(answer)
        source.attach(context)

    def call_finish(self, result):
        assert result == "result"
        if self.refuses:
            raise GLib.Error("Not Supported")

    def call(self, name, path, iface, method, params, reply, flags, timeout, cancel, callback):
        if method == "RegisterAdvertisement":
            assert (name, path, iface) == ("org.bluez", "/org/bluez/hci0", "org.bluez.LEAdvertisingManager1")
            self.register_advertisement(params, callback)
            return
        assert (name, iface, method, callback) == ("org.bluez", "org.bluez.Device1", "Connect", None)
        self.connects.append(path)

    def signal_subscribe(self, *args):
        self.subscriptions.append(args)

    def emit_signal(self, dest, path, iface, name, params):
        assert (dest, iface, name) == (None, "org.freedesktop.DBus.Properties", "PropertiesChanged")
        self.signals.append((path, params.unpack()))

    def transport(self, state, path="/org/bluez/hci0/pac_bcast0/fd0"):
        """BlueZ tells a new state of a transport."""
        *_, bus_path, iface, _flags, handler = self.subscriptions[1]
        assert (bus_path, iface) == (None, "org.bluez.MediaTransport1")
        handler(None, "org.bluez", path, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (iface, {"State": GLib.Variant("s", state)}, [])))

    def changed(self, iface="org.bluez.Adapter1", **props):
        self.powered = props.get("Powered", self.powered)
        handler = self.subscriptions[0][-1]
        values = {k: GLib.Variant("b", v) for k, v in props.items()}
        handler(None, "org.bluez", "/org/bluez/hci0", "org.freedesktop.DBus.Properties", "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (iface, values, [])))


class Session:
    """The session bus: systemd's units and the signals the daemon emits. restarts: the starts of
    WirePlumber, alone or after a stop."""

    def __init__(self, world, fail=False):
        self.world, self.fail = world, fail
        self.restarts, self.signals, self.objects = 0, [], []

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        assert name == "org.freedesktop.systemd1" and method in ("RestartUnit", "StopUnit", "StartUnit")
        assert params.unpack() == ("wireplumber.service", "replace")
        if self.fail:
            raise GLib.Error("no systemd")
        if method == "StopUnit":
            self.world.stop()
            return GLib.Variant("(o)", ("/org/freedesktop/systemd1/job/1",))
        assert method == "RestartUnit" or not self.world.up
        self.restarts += 1
        self.world.restart()
        return GLib.Variant("(o)", ("/org/freedesktop/systemd1/job/1",))

    def emit_signal(self, dest, path, iface, name, params):
        self.signals.append(params.unpack())

    def register_object(self, path, info, call, get, set_):
        self.objects.append((path, info.name, call, get))
        return 7


class World:
    """PipeWire as pw-dump shows it, and the commands the daemon ran."""

    def __init__(self, fragment, comes=True):
        self.fragment, self.comes = fragment, comes
        self.serial, self.state = 100, "suspended"
        self.node = None
        self.metadata = True
        self.commands = []
        self.up, self.stops = True, True

    def stop(self):
        self.up, self.node = not self.stops, None

    def restart(self):
        self.up = True
        self.serial += 1
        self.node = self.serial if self.comes and os.path.exists(self.fragment) else None

    def dump(self):
        objs = [{"id": 30, "type": "PipeWire:Interface:Node", "info": {"state": "running", "props": {
            "node.name": "hal_output", "object.serial": 5}}}]
        if self.metadata:
            objs.append({"id": 31, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"}})
        if self.node:
            objs.append({"id": 40, "type": "PipeWire:Interface:Node", "info": {"state": self.state, "props": {
                "node.name": "bluez_output.00_00_00_00_00_00.2.1", "object.serial": self.node}}})
        return objs


@pytest.fixture
def env(mod, tmp_path, monkeypatch):
    fragment = tmp_path / "config/wireplumber/wireplumber.conf.d/90-plinius-auracast.conf"
    nodes = tmp_path / "state/wireplumber/default-nodes"
    nodes.parent.mkdir(parents=True)
    nodes.write_text("[default-nodes]\ndefault.configured.audio.sink=bluez_output.AA_BB.1\n"
                     "default.configured.audio.source=hal_headset_input\n")
    world = World(str(fragment))
    monkeypatch.setattr(mod, "FRAGMENT", str(fragment))
    monkeypatch.setattr(mod, "DEFAULT_NODES", str(nodes))
    monkeypatch.setattr(mod, "pw_dump", world.dump)
    e = type("Env", (), {})()
    e.bluetoothd, e.le_audio_fails, e.repairs = [], False, True

    def run(*args, timeout=15):
        if args[0] != "systemctl":
            world.commands.append(args)
            return None
        if args[1] == "--user":
            assert args == ("systemctl", "--user", "is-active", "wireplumber.service")
            return mod.subprocess.CompletedProcess(args, 0, "active\n" if world.up else "inactive\n", "")
        assert args[:3] == ("systemctl", "--system", "--no-ask-password") and args[4] == LE_AUDIO
        e.bluetoothd.append(args[3])
        # bluetoothd starts anew at the start, and at the end while nothing is connected
        if args[3] == "reload":
            # A controller reset with a broadcast running hangs: that is over
            assert not world.up
            e.system.goes_out = e.repairs
        if args[3] in ("start", "reload") or not any(d[0] for d in e.system.devices.values()):
            for device in e.system.devices.values():
                device[0] = False
        failed = args[3] in ("start", "reload") and e.le_audio_fails
        return mod.subprocess.CompletedProcess(args, int(failed), "", "no ISO socket" if failed else "")
    monkeypatch.setattr(mod, "run", run)
    monkeypatch.setattr(mod.GLib, "usleep", lambda us: None)
    timers = []
    monkeypatch.setattr(mod.GLib, "timeout_add_seconds", lambda s, f: timers.append((s, f)) or len(timers))

    def tick():
        """The timer that runs next, as GLib calls it: once"""
        assert timers[-1][1]() == GLib.SOURCE_REMOVE
    e.tick = tick
    removed = []
    monkeypatch.setattr(mod.GLib, "source_remove", removed.append)

    e.mod, e.world, e.fragment, e.nodes, e.timers, e.removed = mod, world, fragment, nodes, timers, removed
    e.settings, e.system = Settings(), System()
    e.session = Session(world)

    def make():
        e.daemon = mod.Auracast(e.session, e.system, e.settings)
        return e.daemon
    e.make = make
    return e


def call(daemon, method):
    """A D-Bus call through the daemon's handler: None or the error's (name, text)."""
    out = {}

    class Invocation:
        def return_value(self, value):
            out["ok"] = value

        def return_dbus_error(self, name, text):
            out["error"] = (name, text)

    daemon.on_call(None, ":1.5", daemon_path(daemon), "org.plinius.Auracast", method, None, Invocation())
    return out.get("error")


def daemon_path(_daemon):
    return "/org/plinius/Auracast"


def sections(text):
    """The fragment's sections, name -> value."""
    head, *parts = re.split(r"^(monitor\.\S+) = ", text, flags=re.M)
    assert head.startswith("# Written by plinius-auracast")
    return {name: json.loads(value) for name, value in zip(parts[::2], parts[1::2])}


def fragment_props(path):
    return sections(path.read_text())["monitor.bluez.properties"]


# --- pure helpers ---------------------------------------------------------------------------------

def test_codes_are_eight_unambiguous_characters(mod):
    codes = {mod.new_code() for _ in range(50)}
    assert len(codes) == 50
    for code in codes:
        assert re.fullmatch(r"[A-HJKMNP-Z2-9]{8}", code)
    # PipeWire takes a broadcast_code of at most 15 bytes
    assert mod.CODE_LENGTH < 16


@pytest.mark.parametrize("quality,preset,allocation", [
    ("standard", "24_2_1", 0), ("high", "48_4_1", 3), ("odd", "24_2_1", 0)])
def test_fragment_text(mod, quality, preset, allocation):
    props = sections(mod.fragment_text("ABCD2345", quality))["monitor.bluez.properties"]
    # The phone's roles stay (a fragment's array replaces the one of 50-plinius-audio.conf)
    assert props["bluez5.roles"] == ["a2dp_source", "hfp_ag", "hsp_ag", "bap_bcast_source"]
    big, = props["bluez5.bcast_source.config"]
    assert big == {"encryption": True, "broadcast_code": "ABCD2345", "sync_factor": 2,
                   "bis": [{"qos_preset": preset, "audio_channel_allocation": allocation}]}
    public = sections(mod.fragment_text("", quality))["monitor.bluez.properties"]["bluez5.bcast_source.config"][0]
    assert public["encryption"] is False and public["broadcast_code"] == ""


def test_the_output_goes_on_through_pauses(mod):
    # A suspended output ends the broadcast, and the kernel drops the announcement with it
    rule, = sections(mod.fragment_text("ABCD2345", "high"))["monitor.bluez.rules"]
    (match,), props = rule["matches"], rule["actions"]["update-props"]
    assert props == {"session.suspend-timeout-seconds": 0, "node.pause-on-idle": False}
    assert match["node.name"][0] == "~"
    pattern = match["node.name"][1:]
    assert re.fullmatch(pattern, "bluez_output.00_00_00_00_00_00.2.1")
    assert not re.fullmatch(pattern, "bluez_output.AA_BB_CC_DD_EE_FF.1")


@pytest.mark.parametrize("code,quality,features", [
    ("ABCD2345", "standard", 0b011), ("", "standard", 0b010), ("ABCD2345", "high", 0b101), ("", "high", 0b100)])
def test_announcement(mod, code, quality, features):
    props = {k: v.unpack() for k, v in mod.announcement(code, quality).items()}
    assert props["Type"] == "broadcast" and props["SecondaryChannel"] == "2M"
    services = {uuid[4:8]: bytes(data) for uuid, data in props["ServiceData"].items()}
    assert set(services) == {"1852", "1856"} and len(services["1852"]) == 3
    assert services["1856"] == bytes((features, 0))
    # Not before the broadcast runs: until then the set has the phone's own address, and a paired
    # device would call the phone by this name
    assert props["Data"] == {}
    other = mod.announcement(code, quality)["ServiceData"].unpack()
    assert other[mod.BROADCAST_AUDIO] != props["ServiceData"][mod.BROADCAST_AUDIO]


def test_roles_are_the_device_roles_and_the_broadcast_source(mod):
    conf = (PKG / "mt6878-device/50-plinius-audio.conf").read_text()
    roles = re.search(r"^\s*bluez5\.roles = \[ ([^\]]*) \]", conf, re.M).group(1).split()
    assert mod.ROLES == roles + ["bap_bcast_source"]


def test_write_private_and_remove(mod, tmp_path):
    path = tmp_path / "a/b/f.conf"
    mod.write_private(str(path), "x")
    assert path.read_text() == "x"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not (tmp_path / "a/b/f.conf.tmp").exists()
    assert mod.remove(str(path)) is True
    assert mod.remove(str(path)) is False


def test_configured_sink(mod, tmp_path):
    f = tmp_path / "default-nodes"
    assert mod.configured_sink(str(f)) is None
    f.write_text("[default-nodes]\ndefault.configured.audio.sink.0=old\n")
    assert mod.configured_sink(str(f)) is None
    f.write_text("[default-nodes]\ndefault.configured.audio.sink=hal_output\n")
    assert mod.configured_sink(str(f)) == "hal_output"


def test_broadcast_node_and_metadata(mod):
    assert mod.broadcast_node([]) is None
    node = {"id": 9, "type": "PipeWire:Interface:Node", "info": {"state": "idle", "props": {
        "node.name": "bluez_output.00_00_00_00_00_00.3.1", "object.serial": 77}}}
    other = {"id": 8, "type": "PipeWire:Interface:Port", "info": {"props": {
        "node.name": "bluez_output.00_00_00_00_00_00.3.1"}}}
    assert mod.broadcast_node([other, {"id": 1, "info": None}, node]) == (9, "idle", 77)
    assert not mod.has_default_metadata([node])
    assert mod.has_default_metadata([{"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"}}])
    assert not mod.has_default_metadata([{"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "x"}}])


def test_wait_until(mod, monkeypatch):
    monkeypatch.setattr(mod.GLib, "usleep", lambda us: None)
    values = iter([None, 0, "x"])
    assert mod.wait_until(lambda: next(values), 1) == "x"
    assert mod.wait_until(lambda: None, 1) is None


def test_pw_dump_and_run(mod, monkeypatch):
    class R:
        def __init__(self, code, out):
            self.returncode, self.stdout = code, out
    monkeypatch.setattr(mod, "run", lambda *a: R(0, '[{"id": 1}]'))
    assert mod.pw_dump() == [{"id": 1}]
    monkeypatch.setattr(mod, "run", lambda *a: R(1, ""))
    assert mod.pw_dump() == []
    monkeypatch.setattr(mod, "run", lambda *a: R(0, "not json"))
    assert mod.pw_dump() == []

    def missing(*a):
        raise FileNotFoundError("pw-dump")
    monkeypatch.setattr(mod, "run", missing)
    assert mod.pw_dump() == []


def test_run_has_a_timeout(mod, monkeypatch):
    seen = {}
    monkeypatch.setattr(mod.subprocess, "run", lambda args, **kw: seen.update(args=args, **kw) or "r")
    assert mod.run("wpctl", "status") == "r"
    assert seen == {"args": ("wpctl", "status"), "capture_output": True, "text": True, "timeout": 15}
    mod.run("systemctl", timeout=35)
    assert seen["timeout"] == 35


# --- the daemon -----------------------------------------------------------------------------------

def test_available_needs_power(env):
    # bluetoothd without its LE Audio options (its usual state) does not keep anyone from sharing
    assert env.make().available is True
    env.system = System(powered=False)
    assert env.make().available is False
    env.system = System(fail=True)
    assert env.make().available is False


def test_start_writes_the_fragment_and_unmutes_the_output(env):
    d = env.make()
    assert call(d, "Start") is None
    assert d.active is True and re.fullmatch(r"[A-Z2-9]{8}", d.code)
    props = fragment_props(env.fragment)
    big = props["bluez5.bcast_source.config"][0]
    assert big["encryption"] is True and big["broadcast_code"] == d.code
    assert stat.S_IMODE(env.fragment.stat().st_mode) == 0o600
    assert env.session.restarts == 1
    assert ("wpctl", "set-mute", "40", "0") in env.world.commands
    assert [t[0] for t in env.timers] == [env.mod.FIRST_CHECK]
    assert d.previous_sink == "bluez_output.AA_BB.1"
    changed = env.session.signals[-1][1]
    assert changed["Active"] is True and changed["Code"] == d.code
    # A second Start changes nothing
    code = d.code
    assert call(d, "Start") is None
    assert env.session.restarts == 1 and d.code == code
    assert env.bluetoothd == ["start"]


def test_bluetoothd_has_le_audio_only_while_sharing(env):
    d = env.make()
    assert env.bluetoothd == []
    call(d, "Start")
    call(d, "NewCode")
    env.settings.set("quality", "high")
    assert env.bluetoothd == ["start"]      # once, not with each restart of the broadcast
    call(d, "Stop")
    call(d, "Stop")
    assert env.bluetoothd == ["start", "stop"]


def test_devices_the_start_disconnected_come_back(env):
    env.system.devices = {
        HEADSET: [True, ["0000110b-0000-1000-8000-00805f9b34fb", "0000111e-0000-1000-8000-00805f9b34fb"]],
        KEYBOARD: [True, ["00001124-0000-1000-8000-00805f9b34fb"]],
        WATCH: [False, []]}
    d = env.make()
    call(d, "Start")
    # The keyboard at once; the headset would take the sound away from the broadcast
    assert env.system.connects == [KEYBOARD]
    call(d, "Stop")
    assert env.system.connects == [KEYBOARD, HEADSET]
    assert env.session.restarts == 2
    # A second broadcast knows only what was connected at its own start
    call(d, "Start")
    call(d, "Stop")
    assert env.system.connects == [KEYBOARD, HEADSET]


def test_devices_still_connected_are_left_alone(env, monkeypatch):
    # bluetoothd had its LE Audio options still: nothing was cut off
    env.system.devices = {KEYBOARD: [True, []], HEADSET: [True, ["0000110b-0000-1000-8000-00805f9b34fb"]]}
    d = env.make()
    monkeypatch.setattr(d, "le_audio", lambda on: True)
    call(d, "Start")
    call(d, "Stop")
    assert env.system.connects == []


def test_start_fails_without_le_audio_in_bluetoothd(env, capsys, monkeypatch):
    env.le_audio_fails = True
    env.system.devices = {HEADSET: [True, ["0000110b-0000-1000-8000-00805f9b34fb"]]}
    d = env.make()
    assert call(d, "Start") == ("org.plinius.Auracast.Error.Failed", "bluetoothd did not come with LE Audio")
    assert not env.fragment.exists() and env.session.restarts == 0 and not d.active
    assert env.bluetoothd == ["start", "stop"] and env.system.connects == [HEADSET]
    assert f"{LE_AUDIO}: no ISO socket" in capsys.readouterr().err
    # systemctl that does not come back
    def hangs(*args, timeout=15):
        raise env.mod.subprocess.TimeoutExpired(args, timeout)
    monkeypatch.setattr(env.mod, "run", hangs)
    assert d.le_audio("start") is False
    assert "timed out" in capsys.readouterr().err


def test_public_broadcast_has_no_password(env):
    env.settings.values["public"] = True
    d = env.make()
    call(d, "Start")
    assert d.active and d.code == ""
    big = fragment_props(env.fragment)["bluez5.bcast_source.config"][0]
    assert big["encryption"] is False
    # NewCode gives a public broadcast none
    call(d, "NewCode")
    assert env.session.restarts == 1


def test_stop_restores_the_chosen_output(env):
    d = env.make()
    call(d, "Start")
    assert call(d, "Stop") is None
    assert not env.fragment.exists()
    assert d.active is False and d.code == ""
    assert env.session.restarts == 2
    assert env.world.commands[-1] == ("pw-metadata", "-n", "default", "0", "default.configured.audio.sink",
                                      '{"name": "bluez_output.AA_BB.1"}', "Spa:String:JSON")
    assert env.removed == [1]
    # Stop again: nothing to do
    call(d, "Stop")
    assert env.session.restarts == 2


def test_stop_keeps_a_broadcast_as_chosen_output_out(env):
    env.nodes.write_text("[default-nodes]\ndefault.configured.audio.sink=bluez_output.00_00_00_00_00_00.2.1\n")
    d = env.make()
    call(d, "Start")
    n = len(env.world.commands)
    call(d, "Stop")
    assert not any(c[0] == "pw-metadata" for c in env.world.commands[n:])


def test_stop_without_wireplumber_back_sets_nothing(env):
    d = env.make()
    call(d, "Start")
    env.world.metadata = False
    n = len(env.world.commands)
    call(d, "Stop")
    assert not any(c[0] == "pw-metadata" for c in env.world.commands[n:])


def test_start_fails_without_bluetooth(env):
    env.system = System(powered=False)
    d = env.make()
    assert call(d, "Start") == ("org.plinius.Auracast.Error.Unavailable", "Bluetooth is off")
    assert not env.fragment.exists() and env.session.restarts == 0


def test_start_fails_when_no_output_comes(env):
    env.world.comes = False
    d = env.make()
    assert call(d, "Start") == ("org.plinius.Auracast.Error.Failed", "The broadcast did not start")
    assert not env.fragment.exists()
    assert d.active is False and d.code == ""
    # Started, then taken back
    assert env.session.restarts == 2 and env.bluetoothd == ["start", "stop"]


def test_start_fails_when_wireplumber_cannot_restart(env, capsys):
    env.session.fail = True
    d = env.make()
    assert call(d, "Start")[0] == "org.plinius.Auracast.Error.Failed"
    assert not env.fragment.exists()
    err = capsys.readouterr().err
    assert "Stop of WirePlumber failed" in err and "Restart of WirePlumber failed" in err


def test_start_fails_when_wireplumber_does_not_stop(env):
    env.world.stops = False
    d = env.make()
    assert call(d, "Start") == ("org.plinius.Auracast.Error.Failed", "The broadcast did not start")
    # The announcement needs the broadcast before to be over
    assert env.system.registered == [] and not d.active and env.world.up


def test_new_code_restarts_with_another_password(env):
    d = env.make()
    call(d, "Start")
    first = d.code
    serial = env.world.node
    call(d, "NewCode")
    assert d.code != first and len(d.code) == 8
    assert fragment_props(env.fragment)["bluez5.bcast_source.config"][0]["broadcast_code"] == d.code
    assert env.world.node != serial
    # The output chosen before the first start stays the one to give back
    assert d.previous_sink == "bluez_output.AA_BB.1"
    # NewCode while off does nothing
    call(d, "Stop")
    call(d, "NewCode")
    assert not d.active


def test_restart_waits_for_the_new_output(env, monkeypatch):
    d = env.make()
    call(d, "Start")
    # The new WirePlumber brings no output: the old one must not count
    env.world.comes = False
    old_serial = env.world.node

    def restart():
        env.world.serial += 1
        env.world.node = old_serial      # pw-dump still shows the old output
    monkeypatch.setattr(env.world, "restart", restart)
    assert call(d, "NewCode") == ("org.plinius.Auracast.Error.Failed", "The broadcast did not start")
    assert d.active is False


def test_quality_change_restarts_a_running_broadcast(env):
    d = env.make()
    env.settings.set("quality", "high")
    assert env.session.restarts == 0
    assert env.session.signals[-1][1] == {"Quality": "high"}
    call(d, "Start")
    code = d.code
    env.settings.set("quality", "standard")
    assert env.session.restarts == 2 and d.code == code
    assert fragment_props(env.fragment)["bluez5.bcast_source.config"][0]["bis"][0]["qos_preset"] == "24_2_1"


def test_public_change_restarts_a_running_broadcast(env):
    d = env.make()
    env.settings.set("public", True)
    assert env.session.restarts == 0
    call(d, "Start")
    env.settings.set("public", False)
    assert d.active and len(d.code) == 8
    env.settings.set("public", True)
    assert d.code == ""


def test_quality_outside_the_choices_reads_standard(env):
    env.settings.values["quality"] = "loud"
    assert env.make().quality() == "standard"


def test_silence_ends_the_broadcast(env):
    d = env.make()
    call(d, "Start")
    env.tick()
    assert d.silent == env.mod.FIRST_CHECK and env.timers[-1][0] == env.mod.CHECK
    env.world.state = "running"
    env.tick()
    assert d.silent == 0
    env.world.state = "idle"
    for _ in range(env.mod.SILENCE // env.mod.CHECK - 1):
        env.tick()
    assert d.active
    n = len(env.timers)
    env.tick()
    assert d.active is False and not env.fragment.exists() and len(env.timers) == n
    # The timer ended itself: it is not removed again
    assert env.removed == []


def test_lost_output_ends_the_broadcast(env):
    d = env.make()
    call(d, "Start")
    env.world.node = None
    env.tick()
    assert d.active is False


# --- the announcement -----------------------------------------------------------------------------

def test_the_announcement_comes_before_the_broadcast(env):
    seen = []
    env.system.on_register = lambda: seen.append((env.world.up, env.fragment.exists()))
    d = env.make()
    call(d, "Start")
    # The kernel takes the set as it finds it: WirePlumber is down while BlueZ makes it
    assert seen == [(False, True)] and env.world.up
    first, = env.system.registered
    assert first["ServiceData"][env.mod.PUBLIC_BROADCAST] == [0b011, 0]
    # A restart takes the old one back and announces what changed
    env.settings.set("quality", "high")
    assert env.system.unregistered == 1 and env.system.registered[1]["ServiceData"][
        env.mod.PUBLIC_BROADCAST] == [0b101, 0]
    env.settings.set("public", True)
    assert env.system.registered[2]["ServiceData"][env.mod.PUBLIC_BROADCAST] == [0b100, 0]
    call(d, "Stop")
    assert env.system.unregistered == 3 and d.announced == 0
    assert set(env.system.objects.values()) == {None}


def announced_name(env, d):
    """The name BlueZ reads now, and the one of each signal so far."""
    _path, _info, _call, get, _set = env.system.objects[d.announced]
    names = [get(None, None, None, None, "Data").unpack()]
    for path, (iface, changed, invalidated) in env.system.signals:
        assert (path, iface, invalidated) == ("/org/plinius/Auracast/announcement",
                                              "org.bluez.LEAdvertisement1", [])
        assert list(changed) == ["Data"]
        names.append(changed["Data"])
    return [{k: bytes(v) for k, v in n.items()} for n in names]


# Everyone in range reads the name: the project's, not the phone's or the person's
NAME = {0x30: b"PocketArch"}


def test_the_name_follows_once_the_broadcast_runs(env):
    # The Broadcast Name has 4 to 32 characters
    assert 4 <= len(env.mod.ANNOUNCED_NAME) <= 32
    d = env.make()
    env.system.transport("active")  # no announcement, nothing to name
    call(d, "Start")
    env.system.transport("pending")
    env.system.transport("active", "/org/bluez/hci0/dev_AA/fd1")  # a headset's
    assert announced_name(env, d) == [{}]
    env.system.transport("active")
    assert announced_name(env, d) == [NAME, NAME]
    # Once is enough
    env.system.transport("active")
    assert len(env.system.signals) == 1
    # A restart announces anew, first without the name again
    call(d, "NewCode")
    assert env.system.registered[1]["Data"] == {} and announced_name(env, d) == [{}, NAME]
    env.system.transport("active")
    assert announced_name(env, d) == [NAME, NAME, NAME]
    call(d, "Stop")
    env.system.transport("active")
    assert len(env.system.signals) == 2


def test_the_check_names_a_broadcast_whose_signal_was_missed(env):
    d = env.make()
    call(d, "Start")
    env.tick()                      # nothing plays
    assert announced_name(env, d) == [{}]
    env.world.state = "running"
    env.tick()
    env.tick()
    assert announced_name(env, d) == [NAME, NAME]


def test_bluez_may_release_the_announcement(env):
    d = env.make()
    call(d, "Start")
    _path, _info, method, _get, _set = env.system.objects[d.announced]
    answers = []
    invocation = type("Invocation", (), {"return_value": lambda self, value: answers.append(value)})()
    method(None, None, None, None, "Release", None, invocation)
    assert answers == [None]


def test_a_broadcast_goes_without_a_name_when_bluez_refuses(env, capsys):
    env.system.refuses = True
    d = env.make()
    assert call(d, "Start") is None and d.active and d.announced == 0
    assert set(env.system.objects.values()) == {None}
    assert "goes without a name: " in capsys.readouterr().err


def test_a_broadcast_goes_without_a_name_when_its_set_is_taken(env, capsys):
    env.system.instance = 2
    d = env.make()
    assert call(d, "Start") is None and d.active and d.announced == 0
    # Announced in a set of its own it would name a broadcast that is not there
    assert env.system.unregistered == 1
    assert "its advertising set is taken" in capsys.readouterr().err


# --- whether it goes out --------------------------------------------------------------------------

def test_a_broadcast_that_goes_out_is_left_alone(env):
    d = env.make()
    call(d, "Start")
    env.world.state = "running"
    for _ in range(3):
        env.tick()
    assert env.bluetoothd == ["start"] and env.session.restarts == 1 and d.active
    assert [t[0] for t in env.timers] == [env.mod.FIRST_CHECK] + 3 * [env.mod.CHECK]


def test_nothing_is_missing_while_nothing_plays(env):
    d = env.make()
    call(d, "Start")
    env.system.goes_out = False     # the transport starts with the first sound
    env.tick()
    assert env.bluetoothd == ["start"] and d.active


def test_the_transport_gets_a_moment(env, monkeypatch):
    d = env.make()
    call(d, "Start")
    env.world.state, env.system.goes_out = "running", False
    waits = []

    def usleep(us):
        waits.append(us)
        env.system.goes_out = len(waits) == 3
    monkeypatch.setattr(env.mod.GLib, "usleep", usleep)
    env.tick()
    assert len(waits) == 3 and env.bluetoothd == ["start"] and d.active


def test_a_broadcast_that_does_not_go_out_is_repaired(env, capsys):
    env.system.devices = {HEADSET: [True, ["0000110b-0000-1000-8000-00805f9b34fb"]]}
    d = env.make()
    call(d, "Start")
    code = d.code
    # Connected since: the repair cuts them off once more
    env.system.devices[HEADSET][0] = True
    env.system.devices[KEYBOARD] = [True, []]
    signals = len(env.session.signals)
    env.world.state, env.system.goes_out = "running", False
    env.tick()
    assert env.bluetoothd == ["start", "reload"]
    # The same broadcast for who listens, without the name in case that was the reason
    assert d.active and d.code == code and fragment_props(env.fragment)[
        "bluez5.bcast_source.config"][0]["broadcast_code"] == code
    assert len(env.system.registered) == 1 and d.announced == 0
    assert len(env.session.signals) == signals
    assert env.system.connects == [KEYBOARD]
    assert "bluetoothd starts anew" in capsys.readouterr().err
    env.system.transport("active")
    assert env.system.signals == []
    # It goes out again: a later failure gets its repair too
    assert env.timers[-1][0] == env.mod.FIRST_CHECK
    env.tick()
    assert d.active and d.repaired is False
    env.system.goes_out = False
    env.tick()
    assert env.bluetoothd == ["start", "reload", "reload"] and d.active
    call(d, "Stop")
    assert env.system.connects == [KEYBOARD, HEADSET]


def test_a_broadcast_that_stays_silent_ends(env, capsys):
    env.repairs = False
    d = env.make()
    call(d, "Start")
    env.world.state, env.system.goes_out = "running", False
    env.tick()
    assert d.active
    n = len(env.timers)
    env.tick()
    assert d.active is False and not env.fragment.exists() and len(env.timers) == n
    assert env.bluetoothd == ["start", "reload", "stop"]
    assert "still does not go out" in capsys.readouterr().err
    # The person starts it again: that has a repair of its own
    call(d, "Start")
    assert d.active and d.repaired is False


def test_a_repair_that_fails_ends_the_broadcast(env, capsys):
    d = env.make()
    call(d, "Start")
    env.le_audio_fails = True
    env.world.state, env.system.goes_out = "running", False
    env.tick()
    assert d.active is False and d.code == "" and not env.fragment.exists()
    assert env.bluetoothd == ["start", "reload", "stop"]
    # WirePlumber was stopped for the repair: it runs again, with the output chosen before
    assert env.world.up and env.world.commands[-1][0] == "pw-metadata"
    assert "The broadcast ends: bluetoothd did not come" in capsys.readouterr().err


def test_a_restart_is_checked_anew(env):
    d = env.make()
    call(d, "Start")
    env.tick()
    call(d, "NewCode")
    # The check that was due goes, one soon after the restart takes its place
    assert env.removed == [2] and env.timers[-1][0] == env.mod.FIRST_CHECK and d.check_id == 3


def test_bluez_gone_means_nothing_goes_out(env):
    d = env.make()
    call(d, "Start")
    env.world.state, env.system.fail = "running", True
    assert d.goes_out() is False
    env.world.state = "idle"
    assert d.goes_out() is None


def test_bluetooth_off_ends_the_broadcast(env):
    d = env.make()
    call(d, "Start")
    env.system.changed(iface="org.bluez.Device1", Powered=False)
    assert d.active
    env.system.changed(Powered=False)
    assert d.available is False and d.active is False
    assert env.bluetoothd == ["start", "stop"]
    assert env.session.signals[-2][1] == {"Available": False}
    env.system.changed(Powered=True)
    assert d.available is True
    # Other properties of the adapter change nothing
    n = len(env.session.signals)
    env.system.changed(Discovering=True)
    assert len(env.session.signals) == n


def test_leftover_fragment_goes_at_the_start(env):
    env.fragment.parent.mkdir(parents=True)
    env.fragment.write_text("old")
    env.make()
    assert not env.fragment.exists() and env.session.restarts == 1
    assert env.bluetoothd == ["stop"]
    env.make()
    assert env.session.restarts == 1


def test_properties_and_registration(env):
    d = env.make()
    d.register(env.session)
    path, iface, handler, getter = env.session.objects[0]
    assert (path, iface) == ("/org/plinius/Auracast", "org.plinius.Auracast")
    get = lambda p: getter(None, None, None, None, p).unpack()
    assert (get("Available"), get("Active"), get("Code"), get("Quality")) == (True, False, "", "standard")
    assert getter(None, None, None, None, "Other") is None
    info = Gio.DBusNodeInfo.new_for_xml(env.mod.XML).interfaces[0]
    assert {m.name for m in info.methods} == {"Start", "Stop", "NewCode"}
    assert all(p.flags == Gio.DBusPropertyInfoFlags.READABLE for p in info.properties)


def test_main(mod, monkeypatch, tmp_path):
    # The module runs anew: its paths must not reach the real home
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    leftover = tmp_path / "config/wireplumber/wireplumber.conf.d/90-plinius-auracast.conf"
    leftover.parent.mkdir(parents=True)
    leftover.write_text("old")
    events = []

    class Loop:
        def run(self):
            events.append("run")

        def quit(self):
            events.append("quit")

    class Namespace:
        """GLib with the main loop and the signal handlers replaced (GLib's overrides use the
        module itself, so everything else stays the real thing)."""
        MainLoop = Loop
        handlers = []

        def __getattr__(self, name):
            return getattr(GLib, name)

        def unix_signal_add(self, prio, sig, handler):
            self.handlers.append(handler)

    FakeGLib = Namespace()

    class GioNamespace:
        """Gio with the buses, the settings and the name replaced; PyGObject looks its types up
        in the module, so everything else stays the real thing."""
        world = World("/nonexistent/fragment")
        buses = {Gio.BusType.SESSION: Session(world), Gio.BusType.SYSTEM: System()}

        def __getattr__(self, name):
            return getattr(Gio, name)

        def bus_get_sync(self, kind, cancel):
            return self.buses[kind]

        class Settings:
            @staticmethod
            def new(schema):
                assert schema == "org.plinius.auracast"
                return Settings()

        def bus_own_name_on_connection(self, conn, name, flags, acquired, lost):
            assert name == "org.plinius.Auracast"
            events.append("own")

    FakeGio = GioNamespace()

    # The leftover fragment's options of bluetoothd go as well: a stand-in for systemctl
    calls = tmp_path / "systemctl.calls"
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/systemctl").write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\n')
    (tmp_path / "bin/systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    assert run_as_main(DAEMON, GLib=FakeGLib, Gio=FakeGio) == 0
    assert calls.read_text() == f"--system --no-ask-password stop {LE_AUDIO}\n"
    assert not leftover.exists() and FakeGio.buses[Gio.BusType.SESSION].restarts == 1
    assert events == ["own", "run"]
    assert len(FakeGLib.handlers) == 2
    assert FakeGLib.handlers[0]() is False
    assert events[-1] == "quit"


# --- the package ----------------------------------------------------------------------------------

def unit(name):
    class Lists(dict):
        """Several lines of a key (ExecStart=) as one text"""
        def __setitem__(self, key, value):
            if key in self and isinstance(value, list) and isinstance(self[key], list):
                value = self[key] + value
            super().__setitem__(key, value)
    parser = configparser.ConfigParser(strict=False, interpolation=None, dict_type=Lists)
    parser.optionxform = str
    parser.read(DIR / name)
    return parser


def test_units():
    service = unit("plinius-auracast.service")
    assert service["Service"]["Type"] == "dbus"
    assert service["Service"]["BusName"] == "org.plinius.Auracast"
    assert service["Service"]["ExecStart"] == "/usr/bin/python3 -I /usr/lib/plinius-auracast/plinius-auracast-daemon"
    # Started on demand only
    assert "Install" not in service
    clean = unit("plinius-auracast-clean.service")
    assert clean["Unit"]["Before"] == "wireplumber.service"
    assert clean["Service"]["RemainAfterExit"] == "yes"
    first, second = clean["Service"]["ExecStart"].split("\n")
    assert first == "/usr/bin/rm -f %h/.config/wireplumber/wireplumber.conf.d/90-plinius-auracast.conf"
    # bluetoothd's LE Audio options go as well, without holding up the login or failing it
    assert second.startswith("-/bin/sh -c ") and f"--no-ask-password --no-block stop {LE_AUDIO}" in second
    activation = unit("org.plinius.Auracast.service")["D-BUS Service"]
    assert activation["SystemdService"] == "plinius-auracast.service"
    pkgbuild = (DIR / "PKGBUILD").read_text()
    assert "wireplumber.service.wants/plinius-auracast-clean.service" in pkgbuild


def test_schema_choices_match_the_daemon(mod):
    schema = (DIR / "org.plinius.auracast.gschema.xml").read_text()
    assert set(re.findall(r'<choice value="(\w+)"/>', schema)) == set(mod.QUALITIES)
    assert "<default>'standard'</default>" in schema and "<default>false</default>" in schema
