#!/usr/bin/env python3
"""Turns the device nodes of a vendor ueventd.rc into udev rules for the host.

The Android container's ueventd cannot set owners and modes under Halium (no SELinux
labels), so vendor daemons such as wlan_assistant (uid wifi) cannot open their nodes.
Halium ports generate udev rules from ueventd.rc for this; this does the same, with
the Android IDs as host users aid_<name> (udev only takes names) and without the nodes
Linux itself uses (block devices, DRM, USB, hidraw, serial adapters, real-time clock).

Usage: tools/ueventd2udev.py [--group VENDOR-GROUP] VENDOR-UEVENTD.RC > pkgbuilds/<phone>-device/70-<phone>-android.rules
       tools/ueventd2udev.py --sysusers [--group VENDOR-GROUP] [VENDOR-UEVENTD.RC] > pkgbuilds/<phone>-device/<phone>-android.sysusers

With a ueventd.rc, --sysusers also lists the OEM IDs (oem_2900 ... oem_2999, oem_5000 ... oem_5999)
its nodes use: Qualcomm vendors give some nodes to them. --group reads the names a vendor gives to
IDs of those ranges (vendor/etc/group, "name::id:"; Motorola's vendor_bridge_rw is 5001 on the
Edge 50 Neo), so its ueventd.rc may use them as well.
"""
import sys

# AIDs from AOSP libcutils/include/private/android_filesystem_config.h (Android 14)
AIDS = {
    "root": 0, "system": 1000, "radio": 1001, "bluetooth": 1002, "graphics": 1003,
    "input": 1004, "audio": 1005, "camera": 1006, "log": 1007, "wifi": 1010,
    "media": 1013, "sdcard_rw": 1015, "vpn": 1016, "usb": 1018, "gps": 1021,
    "mtp": 1024, "drmrpc": 1026, "nfc": 1027, "secure_element": 1068, "uwb": 1083, "prng_seeder": 1092,
    "uhid": 3011,
}
# The ranges Android leaves to the vendor (AID_OEM_RESERVED_START ... _END, _2_START ... _2_END)
OEM_RANGES = ((2900, 2999), (5000, 5999))


# Names the vendor gives to OEM IDs (--group)
VENDOR = {}


def read_group(lines):
    """The vendor's named OEM IDs from its etc/group ("name:password:id:members")."""
    found = {}
    for line in lines:
        fields = line.strip().split(":")
        if not line.strip() or line.startswith("#"):
            continue
        if len(fields) != 4 or not fields[0] or not fields[2].isdigit():
            sys.exit(f"not a group line: {line.strip()}")
        name, number = fields[0], int(fields[2])
        if name in AIDS or not any(a <= number <= b for a, b in OEM_RANGES):
            sys.exit(f"vendor group outside the OEM ranges: {line.strip()}")
        found[name] = number
    return found


def aid(name):
    """The Android ID of a name in ueventd.rc, or None: a named one, a vendor's (--group), or
    oem_NNNN in an OEM range."""
    if name in AIDS:
        return AIDS[name]
    if name in VENDOR:
        return VENDOR[name]
    number = name[len("oem_"):]
    if name.startswith("oem_") and number.isdigit() and any(a <= int(number) <= b for a, b in OEM_RANGES):
        return int(number)
    return None


def user(name):
    return "root" if name == "root" else f"aid_{name}"


# Nodes the host manages itself: keep udev's/logind's defaults (the real-time clock belongs to
# systemd-timedated, -timesyncd and hwclock: root:clock as udev sets it, never Android's system)
SKIP_PREFIXES = ("block/", "dri/", "bus/usb/", "log/", "hidraw", "ttyUSB", "ttyACM", "rtc")
# Open to everyone under Android, where SELinux decides who may use them; on the host that would
# let every user start virtual machines on the hypervisor: owner and group only (Qualcomm's
# Gunyah and its HAB channels)
OWNER_GROUP_ONLY = {"gunyah", "hab"}


def rules(lines):
    for line in lines:
        fields = line.split()
        if len(fields) != 4 or not fields[0].startswith("/dev/"):
            continue
        path, mode, owner, group = fields
        node = path[len("/dev/"):]
        if node.startswith(SKIP_PREFIXES):
            continue
        if aid(owner) is None or aid(group) is None:
            sys.exit(f"unknown Android ID in: {line.strip()}")
        if node in OWNER_GROUP_ONLY:
            mode = mode[:-1] + "0"
        # udev matches the kernel name; nodes in a subdirectory also by subsystem
        subdir, _, name = node.rpartition("/")
        match = f'SUBSYSTEM=="{subdir}", KERNEL=="{name}"' if subdir else f'KERNEL=="{name}"'
        yield (f'ACTION=="add|change", {match}, OWNER="{user(owner)}", '
               f'GROUP="{user(group)}", MODE="{mode}"')


def oem_ids(lines):
    """The OEM IDs the device nodes of a ueventd.rc use, in order."""
    found = {}
    for line in lines:
        fields = line.split()
        if len(fields) == 4 and fields[0].startswith("/dev/"):
            for name in fields[2:]:
                if name not in AIDS and aid(name) is not None:
                    found[name] = aid(name)
    return sorted(found.items(), key=lambda item: item[1])


def sysusers(oem=()):
    print("# Android IDs as host users and groups for the device nodes of the Android container")
    print("# (tools/ueventd2udev.py; IDs from AOSP android_filesystem_config.h)")
    for name, number in [*AIDS.items(), *oem]:
        if number:
            print(f'u {user(name)} {number} "Android {name}" - -')


def main():
    args = sys.argv[1:]
    users = args[:1] == ["--sysusers"]
    if users:
        args = args[1:]
    if args[:1] == ["--group"]:
        if len(args) < 2:
            sys.exit(__doc__)
        with open(args[1]) as f:
            VENDOR.update(read_group(f))
        args = args[2:]
    if users and len(args) <= 1:
        if not args:
            return sysusers()
        with open(args[0]) as f:
            return sysusers(oem_ids(f))
    if users or len(args) != 1 or args[0].startswith("--"):
        sys.exit(__doc__)
    with open(args[0]) as f:
        out = list(dict.fromkeys(rules(f)))  # ueventd.rc repeats some nodes
    print("# Generated by tools/ueventd2udev.py from the vendor's ueventd.rc: owners and modes")
    print("# of the vendor device nodes; users aid_<name> come from the device package's sysusers.")
    print("\n".join(out))


if __name__ == "__main__":
    main()
