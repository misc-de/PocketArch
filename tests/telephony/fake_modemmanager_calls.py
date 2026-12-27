# A stand-in for ModemManager on the test's session bus (DBUS_SESSION_BUS_ADDRESS) whose calls take
# their time, as ofono2mm's do: one registered modem, a call that is there from the start, and
# replies to CreateCall, Accept, Hangup and SendDtmf only after a while.
#
# Usage: python3 -I fake_modemmanager_calls.py SPEC.json
# SPEC: {"log": FILE, "call": STATE of the call (3 ringing in, 4 active) or null, "delay_ms": the
# replies' delay, "gone_ms": when the call goes away after a command for it (CallDeleted), or null}.
# Each of the four methods is appended to FILE as it arrives. Prints READY once the name is owned.

import json
import sys

from gi.repository import Gio, GLib

ROOT = "/org/freedesktop/ModemManager1"
MODEM_PATH, CALL_PATH = ROOT + "/Modem/0", ROOT + "/Call/1"
MM = "org.freedesktop.ModemManager1"
VOICE = MM + ".Modem.Voice"
XML = f"""<node>
<interface name="org.freedesktop.DBus.ObjectManager">
 <method name="GetManagedObjects"><arg type="a{{oa{{sa{{sv}}}}}}" direction="out"/></method>
</interface>
<interface name="{VOICE}">
 <method name="CreateCall"><arg type="a{{sv}}" direction="in"/><arg type="o" direction="out"/></method>
</interface>
<interface name="{MM}.Call">
 <method name="Accept"/><method name="Hangup"/><method name="SendDtmf"><arg type="s" direction="in"/></method>
 <property name="State" type="i" access="read"/><property name="Direction" type="i" access="read"/>
 <property name="Number" type="s" access="read"/>
</interface></node>"""

spec = json.load(open(sys.argv[1]))
loop = GLib.MainLoop()


def on_call(conn, _sender, _path, _iface, method, _params, invocation):
    if method == "GetManagedObjects":
        invocation.return_value(GLib.Variant("(a{oa{sa{sv}}})", ({MODEM_PATH: {
            MM + ".Modem": {"State": GLib.Variant("i", 8), "Device": GLib.Variant("s", "/ril_0"),
                            "SignalQuality": GLib.Variant("(ub)", (80, True))},
            MM + ".Modem.Modem3gpp": {"RegistrationState": GLib.Variant("u", 1)}}},)))
        if spec["call"] is not None:
            conn.emit_signal(None, MODEM_PATH, VOICE, "CallAdded", GLib.Variant("(o)", (CALL_PATH,)))
        return
    with open(spec["log"], "a") as fh:
        fh.write(method + "\n")
    value = GLib.Variant("(o)", (ROOT + "/Call/2",)) if method == "CreateCall" else None
    GLib.timeout_add(spec["delay_ms"], lambda: invocation.return_value(value) and False)
    if spec["gone_ms"] is not None and method != "CreateCall":
        GLib.timeout_add(spec["gone_ms"], lambda: conn.emit_signal(
            None, MODEM_PATH, VOICE, "CallDeleted", GLib.Variant("(o)", (CALL_PATH,))) and False)


def on_get(_conn, _sender, _path, _iface, prop):
    return {"State": GLib.Variant("i", spec["call"] or 0), "Direction": GLib.Variant("i", 1),
            "Number": GLib.Variant("s", "+12025550123")}[prop]


def on_bus(conn, _name):
    manager, voice, call = Gio.DBusNodeInfo.new_for_xml(XML).interfaces
    conn.register_object(ROOT, manager, on_call, None, None)
    conn.register_object(MODEM_PATH, voice, on_call, None, None)
    conn.register_object(CALL_PATH, call, on_call, on_get, None)


Gio.bus_own_name(Gio.BusType.SESSION, MM, Gio.BusNameOwnerFlags.NONE, on_bus,
                 lambda *_a: print("READY", flush=True), lambda *_a: loop.quit())
loop.run()
