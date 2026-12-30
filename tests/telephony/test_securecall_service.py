# pocketarch-securecall as a service (service.cpp, main.cpp): on a bus of the test's own, where
# the test plays oFono (modems, SIM, the DatagramManager of ofono-sailfish 0004, SendDataMessage)
# and ModemManager as ofono2mm shows it (modems with their oFono path as Device, Voice, calls).
# libjami, the numbers and the address book are stand-ins (c/securecall_fake_platform.cpp): libjami
# prints what the service asks of it and takes its events from stdin. Who calls the service is a
# stand-in too: the test calls as GNOME Calls and as Settings, each from a connection of its own
# (how the real ones are known: test_securecall_callers.py).

import os
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest
from gi.repository import Gio, GLib

from app_bus import Bus, remote_error
from conftest import PKG, compile_c

HERE = Path(__file__).parent
SRC = PKG / "pocketarch-securecall"
SANITIZE = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-fno-sanitize-recover=undefined"]

NAME = "org.pocketarch.SecureCall1"
PATH = "/org/pocketarch/SecureCall1"
AGENT = "/org/pocketarch/SecureCall1/agent/ril_0"
MM_MODEM = "/org/freedesktop/ModemManager1/Modem/0"
CALL = "/org/freedesktop/ModemManager1/Call/1"
ME_ACCOUNT, ME_DEVICE = "11" * 20, "22" * 32
A_ACCOUNT, A_DEVICE = "aa" * 20, "bb" * 32
NONCE = "00112233445566778899aabbccddeeff"
T = 1797675961
MOBILE = "+4915550100"       # the fake numbers: +491… is mobile
FIXED = "+4930555010"
IMSI = "001010123456789"     # a test network's IMSI
KEY = f"pocketarch-key:1/{A_ACCOUNT}/{A_DEVICE}"
# What GNOME Calls may do; everything else, the properties too, is for Settings
PHONE = {"Answer", "Encrypt", "Hangup", "GetCall", "AcceptKey", "Compare", "Confirm", "GetSymbols"}

OFONO_XML = """<node>
 <interface name="org.ofono.Manager">
  <method name="GetModems"><arg type="a(oa{sv})" direction="out"/></method>
 </interface>
 <interface name="org.ofono.SimManager">
  <method name="GetProperties"><arg type="a{sv}" direction="out"/></method>
 </interface>
 <interface name="org.ofono.MessageManager">
  <method name="SendDataMessage">
   <arg type="s" direction="in"/><arg type="ay" direction="in"/><arg type="i" direction="in"/>
   <arg type="i" direction="in"/><arg type="u" direction="in"/><arg type="o" direction="out"/>
  </method>
 </interface>
 <interface name="org.pocketarch.ofono.DatagramManager">
  <method name="RegisterAgent"><arg type="o" direction="in"/><arg type="q" direction="in"/></method>
  <method name="UnregisterAgent"><arg type="o" direction="in"/><arg type="q" direction="in"/></method>
 </interface>
 <interface name="org.freedesktop.DBus.ObjectManager">
  <method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" direction="out"/></method>
 </interface>
 <interface name="org.freedesktop.ModemManager1.Call">
  <method name="Accept"/>
  <method name="Hangup"/>
  <property name="Number" type="s" access="read"/>
  <property name="Direction" type="i" access="read"/>
  <property name="State" type="i" access="read"/>
 </interface>
</node>"""
IFACES = {i.name: i for i in Gio.DBusNodeInfo.new_for_xml(OFONO_XML).interfaces}
OFONO_INTERFACES = ["org.ofono.SimManager", "org.ofono.MessageManager",
                    "org.pocketarch.ofono.DatagramManager"]


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    d = tmp_path_factory.mktemp("securecall-service")
    sources = [SRC / f for f in ("main.cpp", "service.cpp", "engine.cpp", "store.cpp",
                                 "guard.cpp", "offer.cpp", "sas.cpp")]
    return compile_c(d / "securecall", [*sources, HERE / "c" / "securecall_fake_platform.cpp"],
                     cc="c++", flags=["-std=c++20", "-Wextra", f"-I{SRC}", *SANITIZE],
                     pkgs=["gio-2.0", "sqlite3", "hogweed", "nettle"])


def offer(nonce=NONCE, time_=T, account=A_ACCOUNT, device=A_DEVICE, type_=1, flags=0):
    return (b"PA" + bytes([1, type_]) + bytes.fromhex(nonce) + time_.to_bytes(4, "big")
            + bytes.fromhex(account) + bytes.fromhex(device) + bytes([flags]))


def connect(bus):
    return Gio.DBusConnection.new_for_address_sync(
        bus.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
        Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)


class World:
    """oFono and ModemManager on the bus, as far as the service uses them. log: (method, path,
    args) of every call the service made."""

    def __init__(self, bus):
        self.bus, self.conn = bus, bus.conn
        self.log, self.notes, self.changed = [], [], []
        self.modems = {"/ril_0": OFONO_INTERFACES}
        self.imsi = {"/ril_0": IMSI}
        self.calls = {}
        self.fail = set()
        self.ids = []
        self.agent_owner = None
        self.conn.signal_subscribe(None, NAME, "Note", PATH, None, Gio.DBusSignalFlags.NONE,
                                   lambda *a: self.notes.append(a[5].unpack()))
        self.conn.signal_subscribe(None, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                   PATH, None, Gio.DBusSignalFlags.NONE,
                                   lambda *a: self.changed.append(a[5].unpack()[1]))
        self.serve("/", "org.ofono.Manager")
        self.serve("/ril_0", "org.ofono.SimManager", "org.ofono.MessageManager",
                   "org.pocketarch.ofono.DatagramManager")
        self.serve("/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager")
        self.own_ofono()
        self.own_mm()

    def serve(self, path, *names):
        for n in names:
            self.ids.append(self.conn.register_object(path, IFACES[n], self.on_call, None, None))

    def own(self, name):
        r = self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          "RequestName", GLib.Variant("(su)", (name, 4)))
        assert r[0] == 1

    def release(self, name):
        self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                      "ReleaseName", GLib.Variant("(s)", (name,)))

    def own_ofono(self):
        self.own("org.ofono")

    def own_mm(self):
        self.own("org.freedesktop.ModemManager1")

    def on_call(self, conn, sender, path, iface, method, params, inv):
        args = params.unpack()
        self.log.append((method, path, args))
        if method == "RegisterAgent":
            # The service's connection to the system bus, a bus of its own on the phone
            self.agent_owner = sender
        if method in self.fail:
            inv.return_dbus_error("org.ofono.Error.Busy", "busy")
        elif method == "GetModems":
            inv.return_value(GLib.Variant("(a(oa{sv}))", ([
                (p, {"Interfaces": GLib.Variant("as", i)}) for p, i in self.modems.items()],)))
        elif method == "GetProperties":
            props = {"Present": GLib.Variant("b", path in self.imsi)}
            if path in self.imsi:
                props["SubscriberIdentity"] = GLib.Variant("s", self.imsi[path])
            inv.return_value(GLib.Variant("(a{sv})", (props,)))
        elif method == "SendDataMessage":
            inv.return_value(GLib.Variant("(o)", ("/ril_0/message_1",)))
        elif method == "GetManagedObjects":
            inv.return_value(GLib.Variant("(a{oa{sa{sv}}})", ({
                MM_MODEM: {"org.freedesktop.ModemManager1.Modem": {
                    "Device": GLib.Variant("s", "/ril_0")}}},)))
        else:
            inv.return_value(None)

    def call_property(self, conn, sender, path, iface, prop):
        c = self.calls[path]
        return GLib.Variant("s" if prop == "Number" else "i", c[prop])

    def add_call(self, path, number, direction, state, announce=True):
        self.calls[path] = {"Number": number, "Direction": direction, "State": state}
        self.ids.append(self.conn.register_object(path, IFACES["org.freedesktop.ModemManager1.Call"],
                                                  self.on_call, self.call_property, None))
        if announce:
            self.emit(MM_MODEM, "org.freedesktop.ModemManager1.Modem.Voice", "CallAdded",
                      GLib.Variant("(o)", (path,)))

    def state(self, path, new, old=0):
        if path in self.calls:
            self.calls[path]["State"] = new
        self.emit(path, "org.freedesktop.ModemManager1.Call", "StateChanged",
                  GLib.Variant("(iiu)", (old, new, 0)))

    def emit(self, path, iface, signal, args):
        self.conn.emit_signal(None, path, iface, signal, args)
        self.conn.flush_sync(None)

    def calls_of(self, method):
        return [l for l in self.log if l[0] == method]


class Service:
    def __init__(self, program, bus, world, d, identity=f"{ME_ACCOUNT} {ME_DEVICE}", **env):
        self.world = world
        self.out = queue.Queue()
        self.lines = []
        self.proc = subprocess.Popen(
            [str(program), str(d)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
            env={"PATH": "/usr/bin:/bin", "HOME": str(d), "DBUS_SESSION_BUS_ADDRESS": bus.address,
                 "DBUS_SYSTEM_BUS_ADDRESS": bus.address, "SECURECALL_FAKE_IDENTITY": identity,
                 "ASAN_OPTIONS": "detect_leaks=0", **env})
        threading.Thread(target=self.read, daemon=True).start()
        self.bus = bus

    def read(self):
        for line in self.proc.stdout:
            self.out.put(line.rstrip("\n"))

    def pump(self, until, timeout=10):
        deadline = time.monotonic() + timeout
        ctx = GLib.MainContext.default()
        while not until():
            while ctx.iteration(False):
                pass
            try:
                self.lines.append(self.out.get(timeout=0.01))
            except queue.Empty:
                pass
            if self.proc.poll() is not None and self.out.empty() and not until():
                raise AssertionError(f"the service ended: {self.proc.stderr.read()}")
            assert time.monotonic() < deadline, f"waited in vain; printed {self.lines}"

    def settle(self, seconds=0.2):
        end = time.monotonic() + seconds
        self.pump(lambda: time.monotonic() > end)

    def started(self):
        self.pump(lambda: self.bus.owned(NAME))
        self.phone, self.settings = connect(self.bus), connect(self.bus)
        self.send(f"caller {self.phone.get_unique_name()} phone", 0)
        self.send(f"caller {self.settings.get_unique_name()} settings", 0)
        self.settle()
        return self

    def send(self, line, settle=0.1):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        cmd = line.split()[0]
        self.pump(lambda: f"done {cmd}" in self.lines)
        self.lines.remove(f"done {cmd}")
        self.settle(settle)

    def call(self, method, args=None, conn=None, iface=NAME):
        """A call as the program that may make it, or over @conn."""
        conn = conn or (self.phone if method in PHONE else self.settings)
        result = []

        def done(conn, res):
            try:
                result.append(conn.call_finish(res).unpack())
            except GLib.Error as e:
                result.append(e)

        conn.call(NAME, PATH, iface, method, args, None, Gio.DBusCallFlags.NONE, 10000, None, done)
        self.pump(lambda: result)
        if isinstance(result[0], GLib.Error):
            raise result[0]
        self.settle(0.1)
        return result[0]

    def prop(self, name, value=None):
        if value is None:
            return self.call("Get", GLib.Variant("(ss)", (NAME, name)),
                             iface="org.freedesktop.DBus.Properties")[0]
        self.call("Set", GLib.Variant("(ssv)", (NAME, name, value)),
                  iface="org.freedesktop.DBus.Properties")

    def receive(self, data, sender=MOBILE, conn=None):
        conn = conn or self.bus.conn
        result = []
        conn.call(self.world.agent_owner, AGENT, "org.pocketarch.ofono.DatagramAgent", "Receive",
                  GLib.Variant("(aya{sv})", (data, {"Sender": GLib.Variant("s", sender)})),
                  None, Gio.DBusCallFlags.NONE, 10000, None,
                  lambda c, res: result.append(self.finish(c, res)))
        self.pump(lambda: result)
        self.settle(0.1)
        return result[0]

    @staticmethod
    def finish(conn, res):
        try:
            conn.call_finish(res)
            return "ok"
        except GLib.Error as e:
            return remote_error(e)

    def unique(self):
        return self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                             "GetNameOwner", GLib.Variant("(s)", (NAME,)))[0]

    def jami(self):
        """What libjami was asked to do so far."""
        return [l for l in self.lines if l.startswith("jami ")]

    def stop(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=10)
        err = self.proc.stderr.read()
        return err


@pytest.fixture
def world(tmp_path):
    bus = Bus(tmp_path)
    w = World(bus)
    yield w
    bus.stop()


@pytest.fixture
def service(program, world, tmp_path):
    started = []

    def start(**kw):
        s = Service(program, world.bus, world, tmp_path / "data", **kw).started()
        started.append(s)
        return s

    yield start
    for s in started:
        if s.proc.poll() is None:
            err = s.stop()
            assert "ERROR" not in err and "runtime error" not in err, err


def warnings(s):
    return [l for l in s.stop().splitlines() if "WARNING" in l or "Message" in l]


# ----- start -----

def test_first_start_makes_the_identity_once(service, tmp_path):
    s = service()
    assert s.jami() == ["jami create"]
    assert s.prop("MyKey") == f"pocketarch-key:1/{ME_ACCOUNT}/{ME_DEVICE}"
    identity = tmp_path / "data" / "identity"
    assert identity.read_text() == f"{ME_ACCOUNT} {ME_DEVICE}\n"
    assert identity.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "data").stat().st_mode & 0o777 == 0o700
    s.stop()
    again = service(identity="fail")
    assert again.jami() == []
    assert again.prop("MyKey") == f"pocketarch-key:1/{ME_ACCOUNT}/{ME_DEVICE}"


@pytest.mark.parametrize("identity", ["fail", "zz 22", f"{ME_ACCOUNT} 22", f"{'zz' * 20} {ME_DEVICE}",
                                      f"{ME_ACCOUNT} {'zz' * 32}"])
def test_without_an_identity_the_service_ends(program, world, tmp_path, identity):
    s = Service(program, world.bus, world, tmp_path / "data", identity=identity)
    assert s.proc.wait(timeout=10) == 69    # the unit does not start it again after this one
    assert "no Jami identity" in s.proc.stderr.read()
    assert not (tmp_path / "data" / "identity").exists()


def test_an_identity_that_cannot_be_kept_still_serves(service, tmp_path):
    (tmp_path / "data" / "identity").mkdir(parents=True)
    s = service()
    assert s.prop("MyKey") == f"pocketarch-key:1/{ME_ACCOUNT}/{ME_DEVICE}"
    assert any("identity" in l for l in warnings(s))


def test_settings_that_cannot_be_kept_are_reported(service, tmp_path):
    (tmp_path / "data" / "settings.ini").mkdir(parents=True)
    s = service()
    s.prop("HideIp", GLib.Variant("b", False))
    assert s.prop("HideIp") is False
    assert any("settings.ini" in l for l in warnings(s))


def test_stopped_by_systemd_it_ends_cleanly(service):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    s.proc.terminate()
    assert s.proc.wait(timeout=10) == 0


def test_a_second_instance_ends(service, program, world, tmp_path):
    service()
    s = Service(program, world.bus, world, tmp_path / "data")
    assert s.proc.wait(timeout=10) == 1
    assert f"lost {NAME}" in s.proc.stderr.read()


def test_an_unusable_directory_ends_it(program, world, tmp_path):
    (tmp_path / "file").write_text("")
    s = Service(program, world.bus, world, tmp_path / "file" / "data")
    assert s.proc.wait(timeout=10) == 1
    assert "cannot use" in s.proc.stderr.read()


def test_without_a_bus_it_ends(program, tmp_path):
    r = subprocess.run([str(program), str(tmp_path / "d")], capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
                            "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={tmp_path}/none",
                            "ASAN_OPTIONS": "detect_leaks=0"}, timeout=30)
    assert r.returncode == 1 and "pocketarch-securecall:" in r.stderr


# ----- the port: closed until the feature is used -----

def test_the_port_stays_closed_by_default(service, world):
    s = service()
    assert world.calls_of("RegisterAgent") == []
    assert s.prop("Listening") is False
    # It asked oFono for the modems and the SIM all the same
    assert world.calls_of("GetModems") and world.calls_of("GetProperties")


def test_a_sim_switch_opens_the_port(service, world, tmp_path):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    assert world.calls_of("RegisterAgent") == [("RegisterAgent", "/ril_0", (AGENT, 16180))]
    assert s.prop("Listening") is True
    assert {"Listening": True} in world.changed
    assert s.call("GetSim", GLib.Variant("(s)", ("/ril_0",))) == (True, False)
    # By the IMSI's hash, not the IMSI
    text = (tmp_path / "data" / "settings.ini").read_text()
    assert IMSI not in text and "automatic=true" in text
    s.call("SetSim", GLib.Variant("(sbb)", (MM_MODEM, False, False)))
    assert world.calls_of("UnregisterAgent") == [("UnregisterAgent", "/ril_0", (AGENT, 16180))]
    assert s.prop("Listening") is False


def test_the_sim_setting_survives_a_restart(service, world):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, True)))
    s.stop()
    world.log.clear()
    s = service()
    assert s.call("GetSim", GLib.Variant("(s)", (MM_MODEM,))) == (True, True)
    assert world.calls_of("RegisterAgent")


def test_another_sim_starts_with_the_switch_off(service, world):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    world.emit("/ril_0", "org.ofono.SimManager", "PropertyChanged",
               GLib.Variant("(sv)", ("SubscriberIdentity", GLib.Variant("s", "001010999999999"))))
    s.settle()
    assert s.call("GetSim", GLib.Variant("(s)", ("/ril_0",))) == (False, False)
    assert world.calls_of("UnregisterAgent")


def test_the_sim_of_an_unknown_modem_is_ignored(service, world):
    s = service()
    world.emit("/ril_5", "org.ofono.SimManager", "PropertyChanged",
               GLib.Variant("(sv)", ("SubscriberIdentity", GLib.Variant("s", IMSI))))
    s.settle()
    with pytest.raises(GLib.Error):
        s.call("GetSim", GLib.Variant("(s)", ("/ril_5",)))


@pytest.mark.parametrize("modem", ["/ril_1", "/org/freedesktop/ModemManager1/Modem/7"])
def test_no_setting_without_a_sim(service, modem):
    s = service()
    with pytest.raises(GLib.Error) as e:
        s.call("GetSim", GLib.Variant("(s)", (modem,)))
    assert remote_error(e.value) == f"{NAME}.Error.NoSim"
    with pytest.raises(GLib.Error):
        s.call("SetSim", GLib.Variant("(sbb)", (modem, True, False)))


def test_a_sim_taken_out_closes_the_port(service, world):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    world.emit("/ril_0", "org.ofono.SimManager", "PropertyChanged",
               GLib.Variant("(sv)", ("Present", GLib.Variant("b", False))))
    s.settle()
    assert world.calls_of("UnregisterAgent")
    with pytest.raises(GLib.Error):
        s.call("GetSim", GLib.Variant("(s)", ("/ril_0",)))


def test_receive_off_closes_the_port_and_is_kept(service, world):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    s.prop("ReceiveOff", GLib.Variant("b", True))
    assert world.calls_of("UnregisterAgent")
    assert {"ReceiveOff": True} in world.changed and {"Listening": False} in world.changed
    s.stop()
    s = service()
    assert s.prop("ReceiveOff") is True and s.prop("Listening") is False


def test_hide_ip_is_on_by_default_and_kept(service):
    s = service()
    assert s.prop("HideIp") is True
    s.prop("HideIp", GLib.Variant("b", False))
    s.stop()
    assert service().prop("HideIp") is False


def test_a_refused_registration_is_not_repeated_in_a_loop(service, world):
    world.fail.add("RegisterAgent")
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    s.settle(0.5)
    assert len(world.calls_of("RegisterAgent")) == 1
    assert any("port 16180 on /ril_0" in l for l in warnings(s))


def test_the_agent_follows_the_modem(service, world):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    # The modem goes offline: oFono drops the interface and the agent with it
    world.emit("/ril_0", "org.ofono.Modem", "PropertyChanged",
               GLib.Variant("(sv)", ("Interfaces", GLib.Variant("as", ["org.ofono.SimManager"]))))
    s.settle()
    assert len(world.calls_of("RegisterAgent")) == 1
    world.emit("/ril_0", "org.ofono.Modem", "PropertyChanged",
               GLib.Variant("(sv)", ("Interfaces", GLib.Variant("as", OFONO_INTERFACES))))
    s.settle()
    assert len(world.calls_of("RegisterAgent")) == 2
    # Released by oFono: registered again within the next second
    s.bus.conn.call_sync(world.agent_owner, AGENT, "org.pocketarch.ofono.DatagramAgent", "Release", None,
                         None, Gio.DBusCallFlags.NONE, 5000, None)
    s.settle(1.5)
    assert len(world.calls_of("RegisterAgent")) == 3
    # Without its SIM the modem has no setting left
    world.emit("/ril_0", "org.ofono.Modem", "PropertyChanged",
               GLib.Variant("(sv)", ("Interfaces", GLib.Variant("as", ["org.pocketarch.ofono.DatagramManager"]))))
    s.settle()
    assert world.calls_of("UnregisterAgent")


def test_modems_come_and_go(service, world):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    world.emit("/", "org.ofono.Manager", "ModemRemoved", GLib.Variant("(o)", ("/ril_0",)))
    world.emit("/", "org.ofono.Manager", "ModemRemoved", GLib.Variant("(o)", ("/ril_9",)))
    s.settle()
    with pytest.raises(GLib.Error):
        s.call("GetSim", GLib.Variant("(s)", ("/ril_0",)))
    world.log.clear()
    world.emit("/", "org.ofono.Manager", "ModemAdded",
               GLib.Variant("(oa{sv})", ("/ril_0", {"Interfaces": GLib.Variant("as", OFONO_INTERFACES)})))
    s.settle()
    assert s.call("GetSim", GLib.Variant("(s)", ("/ril_0",))) == (True, False)
    assert world.calls_of("RegisterAgent")
    # A modem announced without its interfaces has nothing yet
    world.emit("/", "org.ofono.Manager", "ModemAdded", GLib.Variant("(oa{sv})", ("/ril_1", {})))
    s.settle()
    with pytest.raises(GLib.Error):
        s.call("GetSim", GLib.Variant("(s)", ("/ril_1",)))


def test_ofono_restarting(service, world):
    s = service()
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    world.release("org.ofono")
    s.settle()
    world.log.clear()
    world.own_ofono()
    s.settle()
    assert world.calls_of("GetModems") and world.calls_of("RegisterAgent")


def test_ofono_errors_are_reported(service, world):
    world.fail.update({"GetModems"})
    s = service()
    assert any("oFono modems" in l for l in warnings(s))


def test_a_sim_that_cannot_be_read_is_asked_again(service, world):
    world.fail.add("GetProperties")
    s = service()
    world.fail.clear()
    world.emit("/ril_0", "org.ofono.Modem", "PropertyChanged",
               GLib.Variant("(sv)", ("Interfaces", GLib.Variant("as", OFONO_INTERFACES))))
    s.settle()
    assert s.call("GetSim", GLib.Variant("(s)", ("/ril_0",))) == (False, False)
    assert len(world.calls_of("GetProperties")) == 2
    assert any("SIM of /ril_0" in l for l in warnings(s))


# ----- offers coming in -----

def listening(service, met=False, **env):
    """The SIM's switch is on; met: the key of the number is stored since an earlier call."""
    s = service(**env)
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", True, False)))
    if met:
        s.call("AddKey", GLib.Variant("(ssb)", (MOBILE, KEY, False)))
    return s


def test_an_offer_and_its_call_as_callee(service, world):
    s = listening(service)
    # The network gives the sender nationally, ModemManager internationally: one number
    assert s.receive(offer(), sender="015550100") == "ok"
    world.add_call(CALL, MOBILE, 1, 3)
    s.pump(lambda: s.jami() == ["jami create", "jami start hidden"])
    # An unknown key: answering answers the mobile call, the offer shows once it is up
    assert world.notes == []
    s.call("Answer", GLib.Variant("(o)", (CALL,)))
    assert world.calls_of("Accept") == [("Accept", CALL, ())]
    world.state(CALL, 4, 3)
    s.pump(lambda: world.notes == [("offer-for-call", CALL)])
    assert s.call("GetPeers") == ([],)
    assert s.call("Encrypt", GLib.Variant("(ob)", (CALL, True))) == (True,)
    assert s.jami()[-1] == f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay"
    s.send(f"connected j1 {A_ACCOUNT} {A_DEVICE}")
    assert world.notes[-2:] == [("connecting", CALL), ("replaced", CALL)]
    peers = s.call("GetPeers")[0]
    assert [(p["number"], p["account"], p["device"], p["trust"], p["origin"]) for p in peers] == [
        (MOBILE, A_ACCOUNT, A_DEVICE, "unverified", "call")]
    assert peers[0]["previous-account"] == "" and peers[0]["first-seen"] == T
    assert peers[0]["last-seen"] == T and peers[0]["verified-at"] == 0
    # The person hangs up the encrypted call in Calls
    assert s.call("Hangup", GLib.Variant("(o)", (CALL,))) == (True,)
    assert s.jami()[-1] == "jami hangup j1"
    s.send("ended j1")
    assert world.notes[-1] == ("ended", CALL)
    assert s.call("Hangup", GLib.Variant("(o)", (CALL,))) == (False,)


def test_calls_learns_kind_and_latest_note_of_a_call(service, world):
    # Calls may meet a call after its first note: GetCall tells it what it missed
    s = listening(service, met=True)
    get = lambda: s.call("GetCall", GLib.Variant("(o)", (CALL,)))
    assert get() == ("none", "")
    s.receive(offer())
    world.add_call(CALL, MOBILE, 1, 3)
    s.pump(lambda: world.notes)
    assert get() == ("mobile", "offer-for-call")
    s.call("Answer", GLib.Variant("(o)", (CALL,)))
    s.send(f"connected j1 {A_ACCOUNT} {A_DEVICE}")
    assert get() == ("mobile", "replaced")
    # The mobile call is gone, the encrypted one carries it on
    world.state(CALL, 7, 3)
    s.settle()
    assert get() == ("mobile", "replaced")
    s.send("ended j1")
    assert get() == ("none", "")


def test_calls_learns_that_a_landline_cannot_be_encrypted(service, world):
    s = service()
    world.add_call(CALL, FIXED, 1, 4)
    s.settle()
    get = lambda: s.call("GetCall", GLib.Variant("(o)", (CALL,)))
    assert get() == ("other", "")
    s.call("Encrypt", GLib.Variant("(ob)", (CALL, True)))
    assert get() == ("other", "not-possible")
    world.state(CALL, 7, 4)
    s.settle()
    assert get() == ("none", "")


def test_answering_in_calls_takes_the_offer(service, world):
    s = listening(service, met=True)
    s.receive(offer())
    world.add_call(CALL, MOBILE, 1, 3)
    s.settle()
    world.state(CALL, 4, 3)
    s.pump(lambda: ("connecting", CALL) in world.notes)
    # No connection within twenty seconds: the call goes on as it is, the Jami call is given up
    s.send("advance 21")
    assert s.jami()[-1] == f"jami cancel {NONCE}"
    assert world.notes[-1] == ("unencrypted", CALL)
    assert world.calls_of("Accept") == []


def test_answered_through_the_service_without_jami_answers_the_mobile_call(service, world):
    s = listening(service, met=True)
    s.receive(offer())
    world.add_call(CALL, MOBILE, 1, 3)
    s.settle()
    s.call("Answer", GLib.Variant("(o)", (CALL,)))
    s.send("advance 6")
    assert world.calls_of("Accept") == [("Accept", CALL, ())]
    # Calls goes on saying that the encrypted call is being set up
    assert world.notes[-1] == ("connecting", CALL)


def test_only_ofono_hands_over_sms(service, world):
    s = listening(service)
    stranger = connect(world.bus)
    assert s.receive(offer(), conn=stranger) == "org.freedesktop.DBus.Error.AccessDenied"
    world.add_call(CALL, MOBILE, 1, 3)
    s.settle()
    assert world.notes == []
    stranger.close_sync(None)


def test_an_sms_without_sender_is_dropped(service, world):
    s = listening(service)
    assert s.receive(offer(), sender="") == "ok"
    world.add_call(CALL, MOBILE, 1, 3)
    s.settle()
    assert world.notes == []


def test_refused_offers_are_counted_once_a_minute(service):
    s = listening(service)
    s.receive(b"PA\x01")
    for _ in range(60):
        s.send("advance 1")
    assert any("1 offer SMS refused" in l for l in warnings(s))


def test_a_slow_address_book_keeps_nothing_waiting(service, world):
    # No answer of the address book when the person answers: the service goes on answering Calls,
    # the encrypted call is set up at once and has its five seconds
    s = listening(service, met=True, SECURECALL_FAKE_SLOW_BOOK="1")
    s.receive(offer())
    world.add_call(CALL, MOBILE, 1, 3)
    s.pump(lambda: world.notes == [("offer-for-call", CALL)])
    s.call("Answer", GLib.Variant("(o)", (CALL,)))
    assert s.jami()[-1] == f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay"
    assert s.call("GetCall", GLib.Variant("(o)", (CALL,))) == ("mobile", "connecting")
    s.send("advance 4")
    assert s.lines.count(f"book asked {MOBILE}") == 1
    s.send(f"book {MOBILE} yes")
    s.send(f"connected j1 {A_ACCOUNT} {A_DEVICE}")
    assert world.notes[-1] == ("replaced", CALL)


# ----- offers going out -----

def test_a_call_out_offers_and_is_replaced(service, world):
    s = listening(service)
    world.add_call(CALL, "015550100", 2, 1)
    s.pump(lambda: world.calls_of("SendDataMessage"))
    (_, path, (to, data, dst, src, flags)), = world.calls_of("SendDataMessage")
    assert (path, to, dst, src, flags) == ("/ril_0", MOBILE, 16180, 16180, 0)
    sms = bytes(data)
    assert len(sms) == 77 and sms[:4] == b"PA\x01\x01" and sms[24:76].hex() == ME_ACCOUNT + ME_DEVICE
    assert int.from_bytes(sms[20:24], "big") == T and sms[76] == 1
    assert world.notes == [("trying", CALL)]
    s.send(f"incoming j1 {A_ACCOUNT} {A_DEVICE} {sms[4:20].hex()}")
    assert s.jami()[-1] == "jami accept j1"
    assert world.calls_of("Hangup") == [("Hangup", CALL, ())]
    assert world.notes[-1] == ("replaced", CALL)


def test_contacts_get_no_relay_flag(service, world):
    s = listening(service)
    s.stop()
    s = service(SECURECALL_FAKE_CONTACTS=f"+4915550199,{MOBILE}")
    world.add_call(CALL, MOBILE, 2, 1)
    s.pump(lambda: world.calls_of("SendDataMessage"))
    assert bytes(world.calls_of("SendDataMessage")[0][2][1])[76] == 0


def test_the_offer_goes_out_with_the_address_books_answer(service, world):
    s = listening(service, SECURECALL_FAKE_SLOW_BOOK="1")
    world.add_call(CALL, MOBILE, 2, 1)
    s.pump(lambda: f"book asked {MOBILE}" in s.lines)
    s.settle()
    assert world.calls_of("SendDataMessage") == []
    s.send(f"book {MOBILE} yes")
    s.pump(lambda: world.calls_of("SendDataMessage"))
    assert bytes(world.calls_of("SendDataMessage")[0][2][1])[76] == 0


def test_a_call_sends_three_offers_at_most(service, world):
    s = service()
    world.add_call(CALL, MOBILE, 2, 4)
    s.settle()
    done = [s.call("Encrypt", GLib.Variant("(ob)", (CALL, on))) for _ in range(5) for on in (True, False)]
    assert done[::2] == [(True,)] * 3 + [(False,)] * 2
    assert len(world.calls_of("SendDataMessage")) == 3


def test_encrypt_in_a_call_without_the_switch(service, world):
    s = service()
    world.add_call(CALL, MOBILE, 2, 4)
    s.settle()
    assert world.calls_of("SendDataMessage") == []
    assert s.call("Encrypt", GLib.Variant("(ob)", (CALL, True))) == (True,)
    assert len(world.calls_of("SendDataMessage")) == 1
    assert s.call("Encrypt", GLib.Variant("(ob)", (CALL, False))) == (True,)


def test_encrypt_is_not_possible_with_a_landline(service, world):
    s = service()
    world.add_call(CALL, FIXED, 1, 4)
    s.settle()
    assert s.call("Encrypt", GLib.Variant("(ob)", (CALL, True))) == (False,)
    assert world.notes == [("not-possible", CALL)]
    assert world.calls_of("SendDataMessage") == []


def test_no_offer_without_ofono(service, world):
    s = listening(service)
    world.release("org.ofono")
    s.settle()
    world.add_call(CALL, MOBILE, 2, 1)
    s.settle()
    assert world.calls_of("SendDataMessage") == [] and world.notes == []


def test_failing_sms_and_hangup_are_reported(service, world):
    world.fail.update({"SendDataMessage", "Hangup"})
    s = listening(service)
    world.add_call(CALL, MOBILE, 2, 1)
    s.pump(lambda: world.calls_of("SendDataMessage"))
    sms = bytes(world.calls_of("SendDataMessage")[0][2][1])
    s.send(f"incoming j1 {A_ACCOUNT} {A_DEVICE} {sms[4:20].hex()}")
    out = warnings(s)
    assert any("offer SMS" in l for l in out) and any("hanging up the mobile call" in l for l in out)


# ----- the mobile calls as ModemManager tells them -----

def test_a_change_before_the_properties_counts(service, world):
    s = listening(service, met=True)
    s.receive(offer())
    # Answered before the service had read the call: it is active, not ringing
    world.add_call(CALL, MOBILE, 1, 3)
    world.state(CALL, 4, 3)
    s.pump(lambda: ("connecting", CALL) in world.notes)


def test_a_call_deleted_before_its_properties_came(service, world):
    s = listening(service)
    s.receive(offer())
    world.add_call(CALL, MOBILE, 1, 3)
    world.emit(MM_MODEM, "org.freedesktop.ModemManager1.Modem.Voice", "CallDeleted",
               GLib.Variant("(o)", (CALL,)))
    s.settle()
    assert world.notes == []


@pytest.mark.parametrize("number,direction,state", [("", 1, 3), (MOBILE, 1, 7), (MOBILE, 0, 3),
                                                    (MOBILE, 1, 1)])
def test_calls_without_use_are_left_alone(service, world, number, direction, state):
    s = listening(service)
    s.receive(offer())
    world.add_call(CALL, number, direction, state)
    s.settle()
    assert world.notes == []
    # ... also once they change
    world.state(CALL, 4)
    s.settle()
    assert world.notes == []


def test_a_call_that_ends_gives_up_its_offer(service, world):
    s = listening(service)
    world.add_call(CALL, MOBILE, 2, 1)
    s.pump(lambda: world.notes)
    world.state(CALL, 7, 1)
    s.settle()
    world.state(CALL, 4, 7)
    world.emit(MM_MODEM, "org.freedesktop.ModemManager1.Modem.Voice", "CallDeleted",
               GLib.Variant("(o)", (CALL,)))
    s.settle()
    # Nobody called back: libjami stops 30 s after
    s.send("advance 31")
    s.send("advance 1")
    assert s.jami()[-1] == "jami stop"


def test_a_call_that_cannot_be_read_is_dropped(service, world):
    s = listening(service)
    world.emit(MM_MODEM, "org.freedesktop.ModemManager1.Modem.Voice", "CallAdded",
               GLib.Variant("(o)", ("/org/freedesktop/ModemManager1/Call/9",)))
    s.settle()
    assert any("call /org/freedesktop/ModemManager1/Call/9" in l for l in warnings(s))


def test_calls_of_unknown_modems_are_ignored(service, world):
    s = listening(service)
    world.calls[CALL] = {"Number": MOBILE, "Direction": 2, "State": 1}
    world.emit("/org/freedesktop/ModemManager1/Modem/5", "org.freedesktop.ModemManager1.Modem.Voice",
               "CallAdded", GLib.Variant("(o)", (CALL,)))
    s.settle()
    assert world.calls_of("SendDataMessage") == []


def test_modems_announced_later_and_removed(service, world):
    s = listening(service)
    other = "/org/freedesktop/ModemManager1/Modem/1"
    world.emit("/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager",
               "InterfacesAdded", GLib.Variant("(oa{sa{sv}})", (other, {
                   "org.freedesktop.ModemManager1.Modem": {"Device": GLib.Variant("s", "/ril_0")}})))
    world.emit("/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager",
               "InterfacesAdded", GLib.Variant("(oa{sa{sv}})", ("/org/freedesktop/ModemManager1/SIM/0", {
                   "org.freedesktop.ModemManager1.Sim": {}})))
    s.settle()
    assert s.call("GetSim", GLib.Variant("(s)", (other,))) == (True, False)
    world.emit("/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager",
               "InterfacesRemoved", GLib.Variant("(oas)", (other, ["org.freedesktop.ModemManager1.Modem.Voice",
                                                                    "org.freedesktop.ModemManager1.Modem"])))
    s.settle()
    with pytest.raises(GLib.Error):
        s.call("GetSim", GLib.Variant("(s)", (other,)))


def test_modemmanager_going_away_ends_its_calls(service, world):
    s = listening(service)
    world.add_call(CALL, MOBILE, 2, 1)
    s.pump(lambda: world.notes)
    world.release("org.freedesktop.ModemManager1")
    s.settle()
    s.send("advance 31")
    s.send("advance 1")
    assert s.jami()[-1] == "jami stop"
    world.fail.add("GetManagedObjects")
    world.own_mm()
    s.settle()
    assert any("ModemManager modems" in l for l in warnings(s))


# ----- trust -----

def test_verify_distrust_forget(service, world):
    s = listening(service)
    world.add_call(CALL, MOBILE, 2, 1)
    s.pump(lambda: world.calls_of("SendDataMessage"))
    sms = bytes(world.calls_of("SendDataMessage")[0][2][1])
    s.send(f"incoming j1 {A_ACCOUNT} {A_DEVICE} {sms[4:20].hex()}")
    assert s.call("Verify", GLib.Variant("(s)", ("015550100",))) == (True,)
    p, = s.call("GetPeers")[0]
    assert p["trust"] == "verified" and p["verified-at"] == T
    assert s.call("Distrust", GLib.Variant("(s)", (MOBILE,))) == (True,)
    assert s.call("GetPeers")[0][0]["trust"] == "untrusted"
    assert s.call("Forget", GLib.Variant("(s)", (MOBILE,))) == (True,)
    assert s.call("GetPeers") == ([],)
    assert s.call("Verify", GLib.Variant("(s)", (MOBILE,))) == (False,)
    # A known key keeps the port open by itself
    s.call("SetSim", GLib.Variant("(sbb)", ("/ril_0", False, False)))
    assert s.prop("Listening") is False


def test_a_key_offer_is_noted_without_number(service, world):
    s = listening(service)
    s.receive(offer(type_=2))
    s.pump(lambda: world.notes)
    assert world.notes == [("key-offer", "/")]


def test_notes_carry_no_number(service, world):
    s = listening(service)
    world.add_call(CALL, MOBILE, 2, 1)
    s.pump(lambda: world.notes)
    assert all(MOBILE not in str(n) for n in world.notes)


def test_a_changed_key_is_told(service, world):
    s = listening(service)
    for n, account in enumerate((A_ACCOUNT, "cc" * 20), 1):
        call = f"/org/freedesktop/ModemManager1/Call/{n}"
        world.add_call(call, MOBILE, 2, 1)
        s.pump(lambda: len(world.calls_of("SendDataMessage")) == n)
        sms = bytes(world.calls_of("SendDataMessage")[-1][2][1])
        s.send(f"incoming j{n} {account} {A_DEVICE} {sms[4:20].hex()}")
    # Not encrypted: the other key waits for the person, the stored one stays
    second = "/org/freedesktop/ModemManager1/Call/2"
    s.pump(lambda: world.notes[-1] == ("key-changed", second))
    p, = s.call("GetPeers")[0]
    assert p["trust"] == "unverified" and p["account"] == A_ACCOUNT
    assert s.call("AcceptKey", GLib.Variant("(o)", (second,))) == (True,)
    s.pump(lambda: len(world.calls_of("SendDataMessage")) == 3)
    sms = bytes(world.calls_of("SendDataMessage")[-1][2][1])
    s.send(f"incoming j3 {'cc' * 20} {A_DEVICE} {sms[4:20].hex()}")
    s.pump(lambda: world.notes[-1] == ("replaced", second))
    p, = s.call("GetPeers")[0]
    assert p["trust"] == "changed" and p["previous-account"] == A_ACCOUNT
    assert s.call("AcceptKey", GLib.Variant("(o)", (second,))) == (False,)


def test_the_mobile_call_gone_and_no_jami_call_failed(service, world):
    s = listening(service, met=True)
    s.receive(offer())
    world.add_call(CALL, MOBILE, 1, 3)
    s.settle()
    s.call("Answer", GLib.Variant("(o)", (CALL,)))
    world.emit(MM_MODEM, "org.freedesktop.ModemManager1.Modem.Voice", "CallDeleted",
               GLib.Variant("(o)", (CALL,)))
    s.settle()
    s.send("advance 6")
    assert world.notes[-1] == ("failed", CALL)


# ----- keys by hand, comparing symbols -----

def test_a_key_added_by_hand(service, world):
    s = service()
    assert s.prop("Listening") is False
    key = f"pocketarch-key:1/{A_ACCOUNT.upper()}/{A_DEVICE}"
    assert s.call("AddKey", GLib.Variant("(ssb)", ("015550100", key, True))) == ()
    p, = s.call("GetPeers")[0]
    assert (p["number"], p["account"], p["trust"], p["origin"]) == (MOBILE, A_ACCOUNT, "verified",
                                                                    "stored")
    # A stored key is enough to take offers
    assert s.prop("Listening") is True
    s.call("AddKey", GLib.Variant("(ssb)", (MOBILE, key, False)))
    assert s.call("GetPeers")[0][0]["trust"] == "unverified"


@pytest.mark.parametrize("number,key,error", [
    (MOBILE, f"pocketarch-key:1/{A_ACCOUNT}", "BadKey"),
    (MOBILE, f"pocketarch-key:2/{A_ACCOUNT}/{A_DEVICE}", "BadKey"),
    (MOBILE, f"pocketarch-key:1/{A_ACCOUNT}-{A_DEVICE}", "BadKey"),
    (MOBILE, f"pocketarch-key:1/{'zz' * 20}/{A_DEVICE}", "BadKey"),
    (MOBILE, f"pocketarch-key:1/{A_ACCOUNT}/{'zz' * 32}", "BadKey"),
    (MOBILE, f"pocketarch-key:1/{ME_ACCOUNT}/{ME_DEVICE}", "OwnKey"),
    ("+49301234567", f"pocketarch-key:1/{A_ACCOUNT}/{A_DEVICE}", "NotMobile"),
    ("110", f"pocketarch-key:1/{A_ACCOUNT}/{A_DEVICE}", "NotMobile"),
])
def test_a_key_by_hand_that_is_refused(service, world, number, key, error):
    s = service()
    with pytest.raises(GLib.Error, match=f"Error.{error}"):
        s.call("AddKey", GLib.Variant("(ssb)", (number, key, True)))
    assert s.call("GetPeers") == ([],)


def encrypted_call(service, world):
    s = listening(service, met=True)
    s.receive(offer())
    world.add_call(CALL, MOBILE, 1, 3)
    s.pump(lambda: world.notes)
    s.call("Answer", GLib.Variant("(o)", (CALL,)))
    s.send(f"connected j1 {A_ACCOUNT} {A_DEVICE}")
    return s


def sent(s, what):
    lines = [l for l in s.jami() if l.startswith(f"jami message {A_ACCOUNT} {what} ")]
    return bytes.fromhex(lines[-1].split()[-1]) if lines else None


def test_comparing_symbols_end_to_end(service, world):
    from test_securecall_engine import (THEIR_SECRET, commitment, derive, mac, x_pub,
                                        x_shared)
    s = encrypted_call(service, world)
    me = (bytes.fromhex(ME_ACCOUNT), bytes.fromhex(ME_DEVICE))
    them = (bytes.fromhex(A_ACCOUNT), bytes.fromhex(A_DEVICE))
    assert s.call("GetSymbols", GLib.Variant("(o)", (CALL,))) == ([],)
    assert s.call("Compare", GLib.Variant("(o)", (CALL,))) == (True,)
    s.pump(lambda: sent(s, "commit"))
    commit = sent(s, "commit")
    theirs = x_pub(THEIR_SECRET)
    s.send(f"message {A_ACCOUNT} key {theirs.hex()}")
    s.pump(lambda: world.notes[-1] == ("symbols", CALL))
    mine = sent(s, "reveal")
    # The key revealed is the one this phone committed to before it saw ours
    assert commitment(mine) == commit
    symbols, key = derive(x_shared(THEIR_SECRET, mine), me, them, mine, theirs)
    assert s.call("GetSymbols", GLib.Variant("(o)", (CALL,))) == (symbols,)
    assert s.call("GetCall", GLib.Variant("(o)", (CALL,))) == ("mobile", "symbols")
    assert s.call("Confirm", GLib.Variant("(ob)", (CALL, True))) == (True,)
    s.pump(lambda: sent(s, "mac"))
    assert sent(s, "mac").hex() == mac(key, True, me)
    s.send(f"message {A_ACCOUNT} mac {mac(key, False, them)}")
    s.pump(lambda: world.notes[-1] == ("verified", CALL))
    assert s.call("GetPeers")[0][0]["trust"] == "verified"
    assert s.call("Confirm", GLib.Variant("(ob)", (CALL, True))) == (False,)


def test_a_changed_key_or_a_mismatch_through_the_bus(service, world):
    from test_securecall_engine import THEIR_SECRET, x_pub
    s = encrypted_call(service, world)
    assert s.call("AcceptKey", GLib.Variant("(o)", (CALL,))) == (False,)
    s.call("Compare", GLib.Variant("(o)", (CALL,)))
    s.send(f"message {A_ACCOUNT} key {x_pub(THEIR_SECRET).hex()}")
    s.pump(lambda: world.notes[-1] == ("symbols", CALL))
    assert s.call("Confirm", GLib.Variant("(ob)", (CALL, False))) == (True,)
    assert s.jami()[-1] == f"jami message {A_ACCOUNT} cancel mismatch"
    assert world.notes[-1] == ("mismatch", CALL)
    assert s.call("GetPeers")[0][0]["trust"] == "untrusted"


# ----- who calls -----

CALLS = {
    "Answer": ("(o)", (CALL,)), "Encrypt": ("(ob)", (CALL, True)), "Hangup": ("(o)", (CALL,)),
    "GetCall": ("(o)", (CALL,)), "AcceptKey": ("(o)", (CALL,)), "Compare": ("(o)", (CALL,)),
    "Confirm": ("(ob)", (CALL, True)), "GetSymbols": ("(o)", (CALL,)),
    "AddKey": ("(ssb)", (MOBILE, f"pocketarch-key:1/{'cc' * 20}/{A_DEVICE}", True)),
    "GetSim": ("(s)", ("/ril_0",)), "SetSim": ("(sbb)", ("/ril_0", False, True)), "GetPeers": None,
    "Verify": ("(s)", (MOBILE,)), "Distrust": ("(s)", (MOBILE,)), "Forget": ("(s)", (MOBILE,)),
}
PROPERTIES = "org.freedesktop.DBus.Properties"


def test_every_method_is_listed_here():
    text = (SRC / "service.cpp").read_text()
    api = text[text.index('kApi = R"('):text.index(')";')]
    assert set(re.findall(r'<method name="(\w+)"', api)) == set(CALLS)
    phone = re.search(r"kPhoneMethods\[\] = \{(.*?)\}", text, re.S).group(1)
    assert set(re.findall(r'"(\w+)"', phone)) == PHONE


def test_only_phone_and_settings_each_their_part(service, world, tmp_path):
    s = listening(service, met=True)
    world.add_call(CALL, MOBILE, 1, 4)
    s.settle()
    before = (s.call("GetPeers"), s.call("GetSim", GLib.Variant("(s)", ("/ril_0",))))
    ini = (tmp_path / "data" / "settings.ini").read_text()
    stranger = connect(world.bus)

    def refused(conn, method, args, iface=NAME):
        with pytest.raises(GLib.Error) as e:
            s.call(method, args, conn=conn, iface=iface)
        # Not one of the refusals of the method itself, and no number in it
        assert remote_error(e.value) == f"{NAME}.Error.NotAllowed", method
        assert MOBILE not in e.value.message

    for method, args in CALLS.items():
        args = GLib.Variant(*args) if args else None
        wrong = s.settings if method in PHONE else s.phone
        for conn in (stranger, wrong):
            refused(conn, method, args)
    for conn in (stranger, s.phone):
        for name in ("MyKey", "Listening", "ReceiveOff", "HideIp"):
            refused(conn, "Get", GLib.Variant("(ss)", (NAME, name)), PROPERTIES)
        refused(conn, "GetAll", GLib.Variant("(s)", (NAME,)), PROPERTIES)
        for name in ("ReceiveOff", "HideIp"):
            refused(conn, "Set", GLib.Variant("(ssv)", (NAME, name, GLib.Variant("b", False))), PROPERTIES)
    # Nothing happened for any of them
    assert world.calls_of("SendDataMessage") == [] and world.calls_of("Accept") == []
    assert world.notes == []
    assert (s.call("GetPeers"), s.call("GetSim", GLib.Variant("(s)", ("/ril_0",)))) == before
    assert (tmp_path / "data" / "settings.ini").read_text() == ini
    stranger.close_sync(None)


def test_phone_without_its_label_only_hangs_up(service, world):
    """Its profile on Learning or Off: the end of a call in Phone ends the encrypted one too, or it
    would go on unseen; nothing else is done for it."""
    s = encrypted_call(service, world)
    phone = connect(world.bus)
    s.send(f"caller {phone.get_unique_name()} file")
    before, notes = s.call("GetPeers"), list(world.notes)
    for method, args in CALLS.items():
        if method == "Hangup":
            continue
        with pytest.raises(GLib.Error) as e:
            s.call(method, GLib.Variant(*args) if args else None, conn=phone)
        assert remote_error(e.value) == f"{NAME}.Error.NotAllowed", method
    # Settings' part has nothing named Hangup, the properties are none of Phone's either
    with pytest.raises(GLib.Error) as e:
        s.call("GetAll", GLib.Variant("(s)", (NAME,)), conn=phone, iface=PROPERTIES)
    assert remote_error(e.value) == f"{NAME}.Error.NotAllowed"
    assert s.call("GetPeers") == before and world.notes == notes
    assert s.call("Hangup", GLib.Variant("(o)", (CALL,)), conn=phone) == (True,)
    assert s.jami()[-1].startswith("jami hangup ")
    phone.close_sync(None)


def test_settings_reads_all_properties_at_once(service):
    s = service()
    assert s.call("GetAll", GLib.Variant("(s)", (NAME,)), iface=PROPERTIES) == ({
        "MyKey": f"pocketarch-key:1/{ME_ACCOUNT}/{ME_DEVICE}", "Listening": False,
        "ReceiveOff": False, "HideIp": True},)
    # A property that is not to be written, a type that is not its own: refused before anything
    for name, value in (("MyKey", GLib.Variant("s", "x")), ("HideIp", GLib.Variant("s", "x"))):
        with pytest.raises(GLib.Error):
            s.prop(name, value)
    assert s.prop("HideIp") is True


def test_a_call_waits_until_its_caller_is_known(service, world):
    s = service(SECURECALL_FAKE_SLOW_CALLERS="1")
    result = []
    s.settings.call(NAME, PATH, NAME, "GetPeers", None, None, Gio.DBusCallFlags.NONE, 10000, None,
                    lambda c, res: result.append(c.call_finish(res).unpack()))
    s.settle(0.3)
    assert result == []
    s.send("answer callers")
    s.pump(lambda: result)
    assert result == [([],)]


# ----- the package -----

def pkgbuild_sources():
    text = (SRC / "PKGBUILD").read_text()
    return text[text.index("source=(") + 8:text.index(")", text.index("source=("))].split()


def test_the_package_carries_every_source():
    own = {p.name for p in SRC.iterdir() if p.suffix in (".cpp", ".h", ".service")} | {"LICENSE"}
    assert set(pkgbuild_sources()) == own


def test_the_build_compiles_every_cpp_file():
    text = (SRC / "PKGBUILD").read_text()
    build = text[text.index("build() {"):text.index("package() {")]
    assert {p.name for p in SRC.glob("*.cpp")} == {w for w in build.split() if w.endswith(".cpp")}


def test_unit_bus_name_and_activation_agree():
    unit = (SRC / "pocketarch-securecall.service").read_text()
    activation = (SRC / "org.pocketarch.SecureCall1.service").read_text()
    assert f"BusName={NAME}" in unit and f"Name={NAME}" in activation
    assert "SystemdService=pocketarch-securecall.service" in activation
    assert "ExecStart=/usr/lib/pocketarch-securecall/pocketarch-securecall\n" in unit
    pkgbuild = (SRC / "PKGBUILD").read_text()
    assert "install -Dm755 pocketarch-securecall pocketarch-securecall-jami \\\n" \
        "\t\t-t \"$pkgdir/usr/lib/pocketarch-securecall\"" in pkgbuild
    # The helper where the service starts it; only the helper links libjami
    assert '"/usr/lib/pocketarch-securecall/pocketarch-securecall-jami"' in \
        (SRC / "platform.cpp").read_text()
    assert pkgbuild.count("-ljami") == 1 and "-o pocketarch-securecall-jami jami-helper.cpp" in pkgbuild


def test_the_unit_gives_up_when_starting_does_not_help():
    lines = (SRC / "pocketarch-securecall.service").read_text().splitlines()
    service = lines.index("[Service]")
    # In [Unit]; the window is longer than five starts that each run libjami for a minute
    assert "StartLimitIntervalSec=15min" in lines[:service] and "StartLimitBurst=5" in lines[:service]
    assert "constexpr int kCreateWait = 60;" in (SRC / "jami-helper.cpp").read_text()
    assert "RestartSec=10" in lines and 5 * (60 + 10) < 15 * 60
    code = re.search(r"kNoIdentity = (\d+);", (SRC / "main.cpp").read_text()).group(1)
    assert f"RestartPreventExitStatus={code}" in lines[service:]


def test_the_label_ofono_trusts_is_the_programs_profile():
    profile = (PKG / "pocketarch-apparmor" / "plinius.securecall").read_text()
    assert "profile plinius.securecall /usr/lib/pocketarch-securecall/pocketarch-securecall " in profile
    # The rules that make a label trustworthy (doc/confinement.md)
    for rule in ("deny /{home,media,mnt,root,run,tmp,userdata,var}/** m,", "deny /dev/shm/** m,",
                 "/** pux,"):
        assert rule in profile
    assert "complain" not in profile.split("profile plinius.securecall")[1].split("{")[0]
    # The unit sets NoNewPrivileges: the kernel refuses the step from a profile to none (pux),
    # so the service's own helper keeps the label, by its exact path, and nothing else does
    assert "NoNewPrivileges=yes" in (SRC / "pocketarch-securecall.service").read_text()
    ix = re.findall(r"^\s*(\S+) ix,$", profile, re.M)
    assert ix == ["/usr/lib/pocketarch-securecall/pocketarch-securecall-jami"]
    rules = "\n".join(l for l in profile.splitlines() if not l.lstrip().startswith("#"))
    assert not re.search(r"\b[pc]?ix\b|\bi[xX]\b", rules.replace(ix[0] + " ix,", ""))
    assert "change_profile" not in profile
    apparmor = (PKG / "pocketarch-apparmor" / "PKGBUILD").read_text()
    assert " securecall " in apparmor[apparmor.index("_profiles=("):]
    assert "plinius.securecall" in (PKG / "pocketarch-apparmor" / "expected").read_text().split()
    policy = next((PKG / "ofono-sailfish").glob("0005-*.patch")).read_text()
    grants = re.findall(r'\{ "([\w.]+)", "(\w+)",\s*\+?\s*"([\w.]+)"', policy)
    assert {(i, m) for i, m, label in grants if label == "plinius.securecall"} == {
        ("org.ofono.MessageManager", "SendDataMessage"),
        ("org.pocketarch.ofono.DatagramManager", "RegisterAgent"),
        ("org.pocketarch.ofono.DatagramManager", "UnregisterAgent")}


def test_the_service_talks_to_what_ofono_offers():
    # Port and interface names as ofono-sailfish 0004 has them
    patch = next((PKG / "ofono-sailfish").glob("0004-*.patch")).read_text()
    service = (SRC / "service.cpp").read_text()
    for name in ("org.pocketarch.ofono.DatagramManager", "org.pocketarch.ofono.DatagramAgent"):
        assert name in patch and name in service
    assert "constexpr std::uint16_t kPort = 16180;" in (SRC / "service.h").read_text()
