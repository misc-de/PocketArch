#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""pocketarch-le-audio on|anew|off|off-later: bluetoothd with LE Audio while audio is shared (root).

BlueZ offers a broadcast source only with its experimental interfaces and the kernel's ISO socket,
both chosen when bluetoothd starts. They bring parsers any device in range can reach, so bluetoothd
has them only while Share Audio needs them: a link in /run makes bluetooth.service read the options
of bluetoothd-le-audio.env (bluetooth-le-audio.conf), and bluetoothd starts anew. That ends every
Bluetooth connection, so:

on         (pocketarch-le-audio.service, started by plinius-auracast-daemon) starts it anew unless
           it runs with LE Audio already, and waits until its adapter has the ISO socket.
anew       (when that service is reloaded) starts it anew in any case, which resets the controller:
           for a broadcast that does not go out.
off        (when that service stops) starts it anew at once if no device is connected; else
           pocketarch-le-audio-off.service waits for that (off-later) and nothing is cut off.
"""

import os
import subprocess
import sys
import time

from gi.repository import Gio, GLib

OPTIONS = "/usr/lib/pocketarch-auracast/bluetoothd-le-audio.env"
LINK = "/run/pocketarch-le-audio/bluetoothd.env"
OFF_LATER = "pocketarch-le-audio-off.service"
ISO_SOCKET = "6fbaf188-05e0-496a-9885-d6ddfdb4e03e"
ADAPTER, ADAPTER_IFACE, DEVICE_IFACE = "/org/bluez/hci0", "org.bluez.Adapter1", "org.bluez.Device1"
WAIT = 10  # seconds for bluetoothd to bring the adapter back
CHECK = 30  # seconds between the looks at the connections


def bluez_objects(bus):
    """BlueZ's objects (path -> interface -> properties), {} without it."""
    try:
        reply = bus.call_sync("org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None,
                              GLib.VariantType("(a{oa{sa{sv}}})"), Gio.DBusCallFlags.NO_AUTO_START, 5000, None)
    except GLib.Error:
        return {}
    return reply.unpack()[0]


def adapter(bus):
    return bluez_objects(bus).get(ADAPTER, {}).get(ADAPTER_IFACE, {})


def connected(bus):
    return any(ifaces.get(DEVICE_IFACE, {}).get("Connected") for ifaces in bluez_objects(bus).values())


def systemctl(*args):
    return subprocess.run(["/usr/bin/systemctl", *args], stdout=subprocess.PIPE, text=True).stdout.strip()


def has_le_audio():
    """Whether the running bluetoothd was started with the options."""
    pid = systemctl("show", "--property=MainPID", "--value", "bluetooth.service")
    try:
        with open(f"/proc/{int(pid or 0)}/cmdline") as f:
            return any(ISO_SOCKET in arg for arg in f.read().split("\0"))
    except (OSError, ValueError):
        return False


def wait_until(test):
    end = time.monotonic() + WAIT
    while not test():
        if time.monotonic() > end:
            return False
        time.sleep(0.2)
    return True


def switch_on(bus, anew=False):
    if not os.path.islink(LINK):
        os.symlink(OPTIONS, LINK)
    if anew or not has_le_audio():
        systemctl("restart", "bluetooth.service")
    # The adapter reports the kernel's features once bluetoothd has set them
    if wait_until(lambda: (lambda a: a.get("Powered") and ISO_SOCKET in a.get("ExperimentalFeatures", []))(
            adapter(bus))):
        return 0
    print("bluetoothd did not come with the ISO socket", file=sys.stderr)
    return 1


def restart_without(bus):
    powered = adapter(bus).get("Powered")
    systemctl("restart", "bluetooth.service")
    if powered is not False:
        return
    # bluetoothd switches the adapter on as it starts, unless airplane mode blocks it: off stays off
    wait_until(lambda: (lambda a: a.get("Powered") or a.get("PowerState") == "off-blocked")(adapter(bus)))
    if adapter(bus).get("Powered"):
        bus.call_sync("org.bluez", ADAPTER, "org.freedesktop.DBus.Properties", "Set",
                      GLib.Variant("(ssv)", (ADAPTER_IFACE, "Powered", GLib.Variant("b", False))), None,
                      Gio.DBusCallFlags.NO_AUTO_START, 5000, None)


def switch_off(bus, wait):
    if os.path.lexists(LINK):
        os.unlink(LINK)
    if not has_le_audio():
        return 0
    if connected(bus) and not wait:
        systemctl("start", "--no-block", OFF_LATER)
        return 0
    while connected(bus):
        time.sleep(CHECK)
    # Started anew by someone else meanwhile (an update): nothing left to do
    if has_le_audio():
        restart_without(bus)
    return 0


def main(argv):
    if len(argv) != 2 or argv[1] not in ("on", "anew", "off", "off-later"):
        print("usage: pocketarch-le-audio on|anew|off|off-later", file=sys.stderr)
        return 2
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    if argv[1] in ("on", "anew"):
        return switch_on(bus, anew=argv[1] == "anew")
    return switch_off(bus, wait=argv[1] == "off-later")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
