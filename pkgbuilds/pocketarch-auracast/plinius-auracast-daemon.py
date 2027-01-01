#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""plinius-auracast-daemon: Share Audio, the phone as an Auracast (Bluetooth LE Audio) broadcast.

Anyone nearby with an Auracast receiver (LE Audio earbuds, hearing aids, speakers) can listen to
what the phone plays, without pairing. The sound goes out as LC3 over BlueZ's broadcast source
(BAP), which PipeWire's Bluetooth monitor offers with the role bap_bcast_source and a
bluez5.bcast_source.config. Both are read only when WirePlumber starts: Start() writes them as a
WirePlumber fragment and restarts WirePlumber, Stop() removes the fragment and restarts it again.
The broadcast's output (bluez_output.00_00_00_00_00_00.*) becomes the default output, so what
plays goes there; it broadcasts only while something plays.

A broadcast has a password (Broadcast Code) by default: 8 characters, new at every start, never
stored. Without it ("public" in org.plinius.auracast) anyone in range hears along. The fragment
holds the password while the broadcast runs (0600); it is removed at Stop(), when this daemon
starts, and before WirePlumber starts at login (plinius-auracast-clean.service), so a broadcast
never comes back by itself.

bluetoothd offers a broadcast source only with its LE Audio options, which it has while a broadcast
runs: Start() has the system service pocketarch-le-audio start bluetoothd anew with them, Stop()
ends that service. The start ends every Bluetooth connection. What was connected is connected again,
a device for sound only after the broadcast (its output would take the sound).

What receivers list comes from the announcement, which the daemon registers with BlueZ before each
start: a Broadcast ID, the name "PocketArch" (never the phone's or the person's name: everyone in
range sees it) and the Public Broadcast Announcement (password, quality). The kernel sends the
broadcast in the same advertising set, from a random address; without one there it announces a bare
Broadcast ID. It drops the set with the broadcast, so the output goes on through pauses instead of
being suspended. The name follows once the broadcast runs: before, BlueZ's set has the phone's own
address, and a paired device would take the broadcast's name for the phone's.

A Bluetooth controller may refuse a broadcast after some restarts, and PipeWire's output plays on
into nothing. So the daemon looks a few seconds after each start, and then every 30 seconds, whether
what plays reaches BlueZ's transport. If not, bluetoothd starts anew, which resets the controller,
and the broadcast starts again, without the name, in case the announcement was the reason. If that
does not help, the broadcast ends instead of only seeming to run.

The broadcast ends with Stop(), after five minutes in which nothing played, and when Bluetooth is
switched off (airplane mode). After it, the output chosen before is the default again.

On the session bus as org.plinius.Auracast: Start(), Stop(), NewCode() (a new password, which
restarts a running broadcast), the properties Available (Bluetooth on), Active, Code and Quality,
and PropertiesChanged.
"""

import json
import os
import secrets
import signal
import subprocess
import sys

from gi.repository import Gio, GLib

NAME, PATH, IFACE = "org.plinius.Auracast", "/org/plinius/Auracast", "org.plinius.Auracast"
SCHEMA = "org.plinius.auracast"
ERROR = "org.plinius.Auracast.Error"
CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
STATE_HOME = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
FRAGMENT = os.path.join(CONFIG_HOME, "wireplumber", "wireplumber.conf.d", "90-plinius-auracast.conf")
DEFAULT_NODES = os.path.join(STATE_HOME, "wireplumber", "default-nodes")
# bluetoothd with the LE Audio options (a system service, 60-pocketarch-le-audio.rules)
LE_AUDIO = "pocketarch-le-audio.service"
ADAPTER = "/org/bluez/hci0"
BROADCAST_TRANSPORT = ADAPTER + "/pac_bcast"  # the start of the path of its org.bluez.MediaTransport1
# Bluetooth services of devices that take the phone's sound: A2DP sink, HFP hands-free, HSP headset
SOUND_UUIDS = ("0000110b", "0000111e", "00001108")
NODE_PREFIX = "bluez_output.00_00_00_00_00_00."
# The roles of the phones' audio configuration (50-*-audio.conf) and the broadcast source: an array of
# a fragment replaces the one before
ROLES = ["a2dp_source", "hfp_ag", "hsp_ag", "bap_bcast_source"]
# Public Broadcast Profile: standard quality (24 kHz) every receiver plays, mono so that both
# earbuds of a pair play it; high quality is 48 kHz stereo, in one BIS (6.1 makes one BIS per BIG)
QUALITIES = {
    "standard": {"qos_preset": "24_2_1", "audio_channel_allocation": 0},
    "high": {"qos_preset": "48_4_1", "audio_channel_allocation": 3},
}
# Without ambiguous characters (0/O, 1/I/L), to type on a receiver's app
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
# What receivers list. Service data: Broadcast Audio Announcement (the Broadcast ID), Public Broadcast
# Announcement (features: encrypted, standard quality, high quality; no metadata). Data: Broadcast Name
ANNOUNCED_NAME = "PocketArch"
BROADCAST_AUDIO, PUBLIC_BROADCAST = (f"0000{u}-0000-1000-8000-00805f9b34fb" for u in ("1852", "1856"))
AD_BROADCAST_NAME = 0x30
ENCRYPTED, STANDARD, HIGH = 1, 2, 4
ANNOUNCEMENT = "/org/plinius/Auracast/announcement"
ADV_MANAGER, ADV_IFACE = "org.bluez.LEAdvertisingManager1", "org.bluez.LEAdvertisement1"
INTERVAL = 150  # ms between two announcements
BROADCAST_SET = 1  # the advertising set in which the kernel sends the first broadcast
SILENCE = 300  # seconds without playing before the broadcast ends
CHECK = 30  # seconds between the checks of the output
FIRST_CHECK = 5  # seconds from a start to its first check
SEND_WAIT = 5  # seconds for what plays to reach the transport
NODE_WAIT = 10  # seconds for WirePlumber to bring the output

XML = """
<node>
  <interface name='org.plinius.Auracast'>
    <method name='Start'/>
    <method name='Stop'/>
    <method name='NewCode'/>
    <property name='Available' type='b' access='read'/>
    <property name='Active' type='b' access='read'/>
    <property name='Code' type='s' access='read'/>
    <property name='Quality' type='s' access='read'/>
  </interface>
</node>
"""

ADV_XML = """
<node>
  <interface name='org.bluez.LEAdvertisement1'>
    <method name='Release'/>
    <property name='Type' type='s' access='read'/>
    <property name='ServiceData' type='a{sv}' access='read'/>
    <property name='Data' type='a{yv}' access='read'/>
    <property name='SecondaryChannel' type='s' access='read'/>
    <property name='MinInterval' type='u' access='read'/>
    <property name='MaxInterval' type='u' access='read'/>
    <property name='Instance' type='y' access='readwrite'/>
  </interface>
</node>
"""


class Failure(Exception):
    """A method call that fails, with the D-Bus error name's last part."""

    def __init__(self, name, text):
        super().__init__(text)
        self.name = name


def new_code():
    return "".join(secrets.choice(CODE_CHARS) for _ in range(CODE_LENGTH))


def fragment_text(code, quality):
    """The WirePlumber fragment of a broadcast (SPA-JSON, which takes JSON)."""
    big = {"encryption": bool(code), "broadcast_code": code, "sync_factor": 2,
           "bis": [dict(QUALITIES.get(quality, QUALITIES["standard"]))]}
    props = {"bluez5.roles": ROLES, "bluez5.bcast_source.config": [big]}
    # Pauses are broadcast too: a suspended output ends the broadcast and its announcement
    rule = {"matches": [{"node.name": "~" + NODE_PREFIX.replace(".", "[.]") + ".*"}],
            "actions": {"update-props": {"session.suspend-timeout-seconds": 0, "node.pause-on-idle": False}}}
    return ("# Written by plinius-auracast while audio is shared; removed when it stops\n"
            "monitor.bluez.properties = " + json.dumps(props, indent=2) + "\n"
            "monitor.bluez.rules = " + json.dumps([rule], indent=2) + "\n")


def announcement(code, quality):
    """The properties of a broadcast's org.bluez.LEAdvertisement1."""
    features = (ENCRYPTED if code else 0) | (HIGH if quality == "high" else STANDARD)
    return {
        "Type": GLib.Variant("s", "broadcast"),
        "ServiceData": GLib.Variant("a{sv}", {
            BROADCAST_AUDIO: GLib.Variant("ay", secrets.token_bytes(3)),
            PUBLIC_BROADCAST: GLib.Variant("ay", bytes((features, 0)))}),
        "Data": GLib.Variant("a{yv}", {}),  # the name, once the broadcast runs: name_broadcast()
        "SecondaryChannel": GLib.Variant("s", "2M"),
        "MinInterval": GLib.Variant("u", INTERVAL),
        "MaxInterval": GLib.Variant("u", INTERVAL),
        "Instance": GLib.Variant("y", 0),
    }


def write_private(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def remove(path):
    """True when there was a file to remove."""
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def configured_sink(path=None):
    """The output chosen as default before (WirePlumber's state), or None."""
    try:
        with open(path or DEFAULT_NODES) as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key == "default.configured.audio.sink" and value:
                    return value
    except OSError:
        pass
    return None


def broadcast_node(dump):
    """(id, state, serial) of the broadcast's output in pw-dump's objects, or None. The serial
    tells a new output from the one of the WirePlumber before (ids are taken again)."""
    for obj in dump:
        info = obj.get("info") or {}
        props = info.get("props") or {}
        name = props.get("node.name") or ""
        if obj.get("type") == "PipeWire:Interface:Node" and name.startswith(NODE_PREFIX):
            return obj.get("id"), info.get("state"), props.get("object.serial")
    return None


def has_default_metadata(dump):
    """WirePlumber is up: its metadata "default" is there."""
    return any(obj.get("type") == "PipeWire:Interface:Metadata"
               and ((obj.get("props") or {}).get("metadata.name") == "default") for obj in dump)


def wait_until(test, timeout):
    """The first true result of test() within timeout seconds, else None."""
    for _ in range(int(timeout * 4)):
        result = test()
        if result:
            return result
        GLib.usleep(250000)
    return None


def run(*args, timeout=15):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def pw_dump():
    try:
        r = run("pw-dump")
        return json.loads(r.stdout) if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


class Auracast:
    def __init__(self, session, system, settings, loop=None):
        self.session, self.system, self.settings, self.loop = session, system, settings, loop
        self.active = False
        self.code = ""
        self.previous_sink = None
        self.lost_sound = []  # devices for sound the start of the broadcast disconnected
        self.silent = 0
        self.check_id = 0
        self.interval = 0  # seconds the running check timer waits
        self.repaired = False  # bluetoothd started anew for the broadcast, not seen to go out since
        self.announced = 0  # the announcement's registration on the system bus
        self.announcement = {}  # its properties
        self.named = False  # the announcement has its name
        self.available = self.read_available()
        self.registration = 0
        system.signal_subscribe("org.bluez", "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                ADAPTER, None, Gio.DBusSignalFlags.NONE, self.on_adapter)
        system.signal_subscribe("org.bluez", "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                None, "org.bluez.MediaTransport1", Gio.DBusSignalFlags.NONE, self.on_transport)
        settings.connect("changed::quality", self.on_quality)
        settings.connect("changed::public", self.on_public)
        # A fragment left behind (a crash): no broadcast without a Start()
        if remove(FRAGMENT):
            self.restart_wireplumber()
            self.le_audio("stop")

    # --- state -------------------------------------------------------------------------------

    def read_available(self):
        try:
            reply = self.system.call_sync(
                "org.bluez", ADAPTER, "org.freedesktop.DBus.Properties", "GetAll",
                GLib.Variant("(s)", ("org.bluez.Adapter1",)), GLib.VariantType("(a{sv})"),
                Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error:
            return False
        return bool(reply.unpack()[0].get("Powered"))

    def on_adapter(self, _conn, _sender, _path, _iface, _signal, params):
        iface, changed, _ = params.unpack()
        if iface != "org.bluez.Adapter1":
            return
        if "Powered" in changed:
            self.set_available(self.read_available())

    def set_available(self, available):
        if available != self.available:
            self.available = available
            self.emit({"Available": GLib.Variant("b", available)})
        if not available and self.active:
            self.stop()

    def quality(self):
        value = self.settings.get_string("quality")
        return value if value in QUALITIES else "standard"

    def on_quality(self, _settings, _key):
        self.emit({"Quality": GLib.Variant("s", self.quality())})
        # A running broadcast takes the new quality at once
        if self.active:
            self.start(self.code)

    def on_public(self, _settings, _key):
        # A running broadcast gets a password or loses it at once
        if self.active:
            self.start()

    # --- bluetoothd --------------------------------------------------------------------------

    def le_audio(self, verb):
        """bluetoothd with (start) or without (stop) its LE Audio options, or anew with them (reload);
        False when it did not come."""
        try:
            r = run("systemctl", "--system", "--no-ask-password", verb, LE_AUDIO, timeout=35)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"{LE_AUDIO}: {e}", file=sys.stderr)
            return False
        if r.returncode:
            print(f"{LE_AUDIO}: {r.stderr.strip()}", file=sys.stderr)
        return r.returncode == 0

    def bluez_objects(self, iface):
        """[(path, properties)] of BlueZ's objects with this interface."""
        try:
            objects = self.system.call_sync(
                "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None,
                GLib.VariantType("(a{oa{sa{sv}}})"), Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
        except GLib.Error:
            return []
        return [(path, ifaces[iface]) for path, ifaces in objects.items() if iface in ifaces]

    def connected_devices(self):
        """[(path, whether it takes sound)] of the connected Bluetooth devices."""
        devices = self.bluez_objects("org.bluez.Device1")
        return [(path, any(u.startswith(SOUND_UUIDS) for u in device.get("UUIDs") or []))
                for path, device in devices if device.get("Connected")]

    def reconnect(self, paths):
        """Connects devices again, without waiting: one that is out of reach just stays away."""
        for path in paths:
            self.system.call("org.bluez", path, "org.bluez.Device1", "Connect", None, None,
                             Gio.DBusCallFlags.NONE, 30000, None, None)

    # --- the announcement --------------------------------------------------------------------

    def announce(self, code, quality):
        """Registers the announcement; False when the broadcast goes without its name."""
        # BlueZ reads the announcement before it answers: a context of its own takes both, so that no
        # other call (Stop) comes in between
        context = GLib.MainContext.new()
        context.push_thread_default()
        done = []
        props = self.announcement = announcement(code, quality)
        self.named = False

        def set_property(_conn, _sender, _path, _iface, prop, value):
            props[prop] = value
            return True

        try:
            iface = Gio.DBusNodeInfo.new_for_xml(ADV_XML).interfaces[0]
            self.announced = self.system.register_object(
                ANNOUNCEMENT, iface, lambda *call: call[-1].return_value(None),
                lambda _conn, _sender, _path, _iface, prop: props[prop], set_property)
            self.system.call("org.bluez", ADAPTER, ADV_MANAGER, "RegisterAdvertisement",
                             GLib.Variant("(oa{sv})", (ANNOUNCEMENT, {})), None, Gio.DBusCallFlags.NONE, 5000,
                             None, lambda conn, result: done.append(result))
            while not done:
                context.iteration(True)
            self.system.call_finish(done[0])
        except GLib.Error as e:
            print(f"The broadcast goes without a name: {e.message}", file=sys.stderr)
            self.unannounce()
            return False
        finally:
            context.pop_thread_default()
        if props["Instance"].unpack() != BROADCAST_SET:
            # Another program's advertisement is in the kernel's set for the broadcast
            print("The broadcast goes without a name: its advertising set is taken", file=sys.stderr)
            self.unannounce()
            return False
        return True

    def on_transport(self, _conn, _sender, path, _iface, _signal, params):
        """The broadcast goes out: the kernel sends it from the announcement's set."""
        _, changed, _ = params.unpack()
        if path.startswith(BROADCAST_TRANSPORT) and changed.get("State") == "active":
            self.name_broadcast()

    def name_broadcast(self):
        """Gives the announcement its name. BlueZ passes it on at once; the kernel changes only the
        data of a set that broadcasts."""
        if not self.announced or self.named:
            return
        self.named = True
        self.announcement["Data"] = GLib.Variant("a{yv}", {
            AD_BROADCAST_NAME: GLib.Variant("ay", ANNOUNCED_NAME.encode())})
        self.system.emit_signal(None, ANNOUNCEMENT, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                GLib.Variant("(sa{sv}as)", (ADV_IFACE, {"Data": self.announcement["Data"]}, [])))

    def unannounce(self):
        if not self.announced:
            return
        try:
            self.system.call_sync("org.bluez", ADAPTER, ADV_MANAGER, "UnregisterAdvertisement",
                                  GLib.Variant("(o)", (ANNOUNCEMENT,)), None, Gio.DBusCallFlags.NONE, 5000, None)
        except GLib.Error:
            pass  # not registered (any more): bluetoothd started anew
        self.system.unregister_object(self.announced)
        self.announced = 0

    # --- WirePlumber -------------------------------------------------------------------------

    def wireplumber(self, verb):
        try:
            self.session.call_sync(
                "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
                verb + "Unit", GLib.Variant("(ss)", ("wireplumber.service", "replace")),
                GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, 10000, None)
            return True
        except GLib.Error as e:
            print(f"{verb} of WirePlumber failed: {e.message}", file=sys.stderr)
            return False

    def restart_wireplumber(self):
        return self.wireplumber("Restart")

    def stop_wireplumber(self):
        """True once it is down, and with it the broadcast before."""
        return self.wireplumber("Stop") and bool(wait_until(
            lambda: run("systemctl", "--user", "is-active", "wireplumber.service").stdout.strip()
            in ("inactive", "failed"), NODE_WAIT))

    def start_broadcast(self, code, named):
        """WirePlumber anew with the broadcast. In between, with the broadcast before over, the
        announcement: the kernel takes the advertising set as it finds it."""
        if not self.stop_wireplumber():
            return False
        self.unannounce()
        if named:
            self.announce(code, self.quality())
        return self.wireplumber("Start")

    def wait_for_node(self, old=None):
        """The broadcast's output of the new WirePlumber, unmuted (it comes muted); None after
        NODE_WAIT seconds. old: the output before the restart."""
        def new():
            node = broadcast_node(pw_dump())
            return node if node and (old is None or node[2] != old[2]) else None
        node = wait_until(new, NODE_WAIT)
        if node:
            run("wpctl", "set-mute", str(node[0]), "0")
        return node

    def restore_sink(self):
        """The output chosen before the broadcast, once the WirePlumber without it is up (the
        broadcast's output took its place in WirePlumber's state)."""
        name = self.previous_sink
        self.previous_sink = None
        if not name or name.startswith(NODE_PREFIX):
            return
        def ready():
            dump = pw_dump()
            return broadcast_node(dump) is None and has_default_metadata(dump)
        if wait_until(ready, NODE_WAIT):
            run("pw-metadata", "-n", "default", "0", "default.configured.audio.sink",
                json.dumps({"name": name}), "Spa:String:JSON")

    # --- the broadcast -----------------------------------------------------------------------

    def start(self, code=None, repair=False):
        """code: keep this password (a restart); None: a new one, or none when public.
        repair: bluetoothd anew first, and the broadcast without its name."""
        if not self.available:
            raise Failure("Unavailable", "Bluetooth is off")
        if code is None:
            code = "" if self.settings.get_boolean("public") else new_code()
        old, others = None, []
        if self.active:
            old = broadcast_node(pw_dump())
        else:
            self.previous_sink = configured_sink()
        if repair:
            # First the broadcast, then bluetoothd: a controller reset with one running hangs
            self.stop_wireplumber()
        if repair or not self.active:
            before = self.connected_devices()
            came = self.le_audio("reload" if repair else "start")
            gone = self.gone(before)
            self.lost_sound += [path for path, sound in before
                                if sound and path in gone and path not in self.lost_sound]
            others = [path for path in gone if path not in self.lost_sound]
            if not came:
                self.give_up(others, restart=self.active)
                raise Failure("Failed", "bluetoothd did not come with LE Audio")
        write_private(FRAGMENT, fragment_text(code, self.quality()))
        if not self.start_broadcast(code, named=not repair) or self.wait_for_node(old) is None:
            self.give_up(others)
            raise Failure("Failed", "The broadcast did not start")
        self.reconnect(others)
        self.silent = 0
        self.repaired = repair
        self.check_in(FIRST_CHECK)
        self.set_active(True, code)

    def give_up(self, others, restart=True):
        """After a start that failed; restart: WirePlumber was stopped for it."""
        self.check_in(0)
        if restart:
            self.end_broadcast()
        else:
            self.le_audio("stop")
            self.reconnect(self.lost_sound)
            self.lost_sound = []
        self.reconnect(others)
        self.set_active(False, "")

    def gone(self, before):
        """The devices of before that are no longer connected."""
        still = [path for path, _sound in self.connected_devices()]
        return [path for path, _sound in before if path not in still]

    def end_broadcast(self):
        """WirePlumber and bluetoothd without the broadcast, the sound where it was before."""
        remove(FRAGMENT)
        self.restart_wireplumber()
        self.unannounce()
        # Before the headset comes back: bluetoothd only starts anew while nothing is connected
        self.le_audio("stop")
        self.reconnect(self.lost_sound)
        self.lost_sound = []
        self.restore_sink()

    def stop(self):
        self.check_in(0)
        if self.active or os.path.exists(FRAGMENT):
            self.end_broadcast()
        self.set_active(False, "")

    def check_in(self, seconds):
        """The next check in so many seconds, in place of the one before; 0: none."""
        if self.check_id:
            GLib.source_remove(self.check_id)
        self.interval = seconds
        self.check_id = GLib.timeout_add_seconds(seconds, self.check) if seconds else 0

    def goes_out(self):
        """Whether what plays reaches BlueZ's transport of the broadcast, within SEND_WAIT seconds;
        None while nothing plays."""
        def look():
            node = broadcast_node(pw_dump())
            if node is None or node[1] != "running":
                return "silent"
            return any(path.startswith(BROADCAST_TRANSPORT) and transport.get("State") == "active"
                       for path, transport in self.bluez_objects("org.bluez.MediaTransport1"))
        result = wait_until(look, SEND_WAIT)
        return None if result == "silent" else bool(result)

    def repair(self):
        """Once for a broadcast that does not go out; the end of it when that did not help."""
        if self.repaired:
            print("The broadcast still does not go out: it ends", file=sys.stderr)
            self.stop()
            return
        print("The broadcast does not go out: bluetoothd starts anew", file=sys.stderr)
        try:
            self.start(self.code, repair=True)
        except Failure as e:
            print(f"The broadcast ends: {e}", file=sys.stderr)
            self.stop()

    def check(self):
        """While active: whether the broadcast goes out, and the end after SILENCE seconds without
        playing."""
        self.check_id = 0  # over with this call
        node = broadcast_node(pw_dump())
        if node is None:
            # WirePlumber lost it (a crash): nothing broadcasts any more
            self.stop()
            return GLib.SOURCE_REMOVE
        goes_out = self.goes_out()
        if goes_out is False:
            self.repair()
            return GLib.SOURCE_REMOVE
        if goes_out:
            self.repaired = False
            self.name_broadcast()  # on_transport() has done it, unless it missed the signal
        self.silent = 0 if goes_out else self.silent + self.interval
        if self.silent >= SILENCE:
            self.stop()
        else:
            self.check_in(CHECK)
        return GLib.SOURCE_REMOVE

    def set_active(self, active, code):
        changed = {}
        if active != self.active:
            self.active = active
            changed["Active"] = GLib.Variant("b", active)
        if code != self.code:
            self.code = code
            changed["Code"] = GLib.Variant("s", code)
        if changed:
            self.emit(changed)

    # --- D-Bus -------------------------------------------------------------------------------

    def register(self, conn):
        node = Gio.DBusNodeInfo.new_for_xml(XML)
        self.registration = conn.register_object(PATH, node.interfaces[0], self.on_call, self.on_get, None)

    def emit(self, changed):
        self.session.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                 GLib.Variant("(sa{sv}as)", (IFACE, changed, [])))

    def on_get(self, _conn, _sender, _path, _iface, prop):
        return {
            "Available": GLib.Variant("b", self.available),
            "Active": GLib.Variant("b", self.active),
            "Code": GLib.Variant("s", self.code),
            "Quality": GLib.Variant("s", self.quality()),
        }.get(prop)

    def on_call(self, _conn, _sender, _path, _iface, method, _params, invocation):
        try:
            if method == "Start":
                if not self.active:
                    self.start()
            elif method == "Stop":
                self.stop()
            elif method == "NewCode":
                # Only a broadcast with a password gets a new one
                if self.active and self.code:
                    self.start()
            invocation.return_value(None)
        except Failure as e:
            invocation.return_dbus_error(f"{ERROR}.{e.name}", str(e))


def main():
    loop = GLib.MainLoop()
    session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    daemon = Auracast(session, system, Gio.Settings.new(SCHEMA), loop)
    daemon.register(session)

    def quit_():
        daemon.stop()
        loop.quit()
        return GLib.SOURCE_REMOVE

    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, quit_)
    Gio.bus_own_name_on_connection(session, NAME, Gio.BusNameOwnerFlags.NONE, None, lambda *_: loop.quit())
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
