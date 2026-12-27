#!/usr/bin/python3 -I
# SPDX-License-Identifier: MIT
"""Sends NFC Lab's raw frames and APDUs to the tag held to the phone.

nfcd takes them only from root and the group nfc-tags: with them a program could make a FIDO key
sign or read a payment card while it is held to the phone. NFC Lab runs this once per window with
pkexec, as the user pocketarch-nfc-lab, after the person confirmed it with the PIN. The two speak
over a socket, which no other program can open; it ends with NFC Lab.

One request per line, "METHOD PATH ARGUMENTS", the arguments as GVariant text; one answer per
line, "ok RESULT" or "error MESSAGE".
"""

import re
import sys

from gi.repository import Gio, GLib

NFCD = "org.sailfishos.nfc.daemon"
METHODS = {
    "Transceive": ("org.sailfishos.nfc.Tag", "(ay)", "(ay)"),
    "Transmit": ("org.sailfishos.nfc.IsoDep", "(yyyyayu)", "(ayyy)"),
}
TAG_PATH = re.compile(r"/[A-Za-z0-9_]+/[A-Za-z0-9_]+", re.ASCII)


def answer(bus, line):
    method, path, args = (line.strip().split(" ", 2) + ["", ""])[:3]
    if method not in METHODS or not TAG_PATH.fullmatch(path):
        return "error not a request"
    iface, takes, gives = METHODS[method]
    try:
        params = GLib.Variant.parse(GLib.VariantType(takes), args, None, None)
        result = bus.call_sync(NFCD, path, iface, method, params, GLib.VariantType(gives),
                               Gio.DBusCallFlags.NO_AUTO_START, 10000, None)
    except GLib.Error as e:
        return "error " + " ".join(e.message.split())
    return "ok " + result.print_(False)


def main():
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    for line in sys.stdin:
        print(answer(bus, line), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
