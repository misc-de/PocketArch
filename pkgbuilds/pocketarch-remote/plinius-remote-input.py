#!/usr/bin/python3 -I
# SPDX-License-Identifier: MIT
"""plinius-remote-input: the virtual mouse and keyboard of plinius-remote --desktop.

A program that may open /dev/uinput can click and type anywhere on the phone, also on the question
whether it may send an SMS or use the camera. So no account may open it: this root helper makes the one
device Remote Input needs for the phone's desktop on a TV or over VNC, and hands out its open file.

plinius-remote-input.socket starts one instance per connection (its stdin). The device goes to the program
at the other end only if

- its AppArmor label is LABEL, enforced (SO_PEERSEC, taken by the kernel when it connected). Without that
  label (the profile not loaded, or in complain mode) nobody gets a device;
- it runs in the system's user namespace. In one of its own a program can mount its own file over
  /usr/bin/plinius-remote and gets the label for it: AppArmor finds a program's profile by the path as the
  program's mount namespace shows it;
- its account is the one at the phone's screen.

The answer is OK with the file, or the end of the connection. The device lives as long as the file is open:
it goes when Remote Input ends. The helper reads nothing from the connection.
"""

import ctypes
import fcntl
import os
import socket
import struct
import sys

LABEL = b"plinius.remote (enforce)"
UINPUT = "/dev/uinput"
NAME = b"Plinius Remote Input"
OK = b"ok"
SO_PEERSEC = 31

# linux/uinput.h
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT, UI_SET_ABSBIT = 0x40045564, 0x40045565, 0x40045566, 0x40045567
UI_DEV_SETUP, UI_ABS_SETUP, UI_DEV_CREATE = 0x405C5503, 0x401C5504, 0x5501
EV_KEY, EV_REL, EV_ABS = 1, 2, 3
BUS_USB = 3

# The keys and buttons Remote Input sends (its tables HID_TO_EVDEV, MOUSE_BUTTONS and CONSUMER_KEYS), as
# ranges from the first to the last
KEYS = ((1, 83), (85, 100), (102, 111), (113, 117), (119, 119), (121, 138), (140, 140), (142, 142), (150, 150),
        (152, 152), (158, 159), (161, 161), (163, 166), (172, 173), (176, 180), (183, 194), (272, 276))
AXES = (0, 1)     # ABS_X, ABS_Y
WHEELS = (8, 6)   # REL_WHEEL, REL_HWHEEL
ABS_MAX = 32767   # as Remote Input's ABS_MAX


def peer(sock):
    """(pid, uid, label) of the program at the other end when it connected."""
    pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    try:
        label = sock.getsockopt(socket.SOL_SOCKET, SO_PEERSEC, 256).rstrip(b"\0\n")
    except OSError:  # no AppArmor, or a label longer than any of ours
        label = b""
    return pid, uid, label


def own_user_namespace(pid):
    """Whether a process runs in a user namespace other than the system's: only there does the map of ids
    cover less than all of them (an account may map no more than itself and its range of /etc/subuid)."""
    try:
        with open(f"/proc/{pid}/uid_map") as f:
            return f.read().split() != ["0", "0", "4294967295"]
    except OSError:
        return True


def uid_at_the_screen():
    """The account of the session in front on the phone's screen, None without one."""
    uid = ctypes.c_uint32()
    if ctypes.CDLL("libsystemd.so.0").sd_seat_get_active(b"seat0", None, ctypes.byref(uid)) < 0:
        return None
    return uid.value


def refusal(pid, uid, label):
    """Why this program gets no device, None if it does."""
    if label != LABEL:
        return "it is not Remote Input"
    if own_user_namespace(pid):
        return "it runs in a user namespace of its own"
    if uid != uid_at_the_screen():
        return "its account is not at the screen"
    return None


def make_device():
    """The open file of a new mouse and keyboard: an absolute pointer, a wheel, all keys."""
    fd = os.open(UINPUT, os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    for kind in (EV_KEY, EV_REL, EV_ABS):
        fcntl.ioctl(fd, UI_SET_EVBIT, kind)
    for first, last in KEYS:
        for code in range(first, last + 1):
            fcntl.ioctl(fd, UI_SET_KEYBIT, code)
    for code in WHEELS:
        fcntl.ioctl(fd, UI_SET_RELBIT, code)
    for code in AXES:
        fcntl.ioctl(fd, UI_SET_ABSBIT, code)
        # struct uinput_abs_setup: the axis, its value, minimum, maximum, fuzz, flat, resolution
        fcntl.ioctl(fd, UI_ABS_SETUP, struct.pack("=H2x6i", code, 0, 0, ABS_MAX, 0, 0, 0))
    # struct uinput_setup: bus, vendor, product, version, name, force feedback effects
    fcntl.ioctl(fd, UI_DEV_SETUP, struct.pack("=4H80sI", BUS_USB, 1, 1, 1, NAME, 0))
    fcntl.ioctl(fd, UI_DEV_CREATE)
    return fd


def main():
    with socket.socket(fileno=os.dup(0)) as sock:
        pid, uid, label = peer(sock)
        why = refusal(pid, uid, label)
        if why:
            print(f"no mouse and keyboard for process {pid} of {uid} ({label.decode('utf-8', 'replace')}): {why}",
                  file=sys.stderr)
            return 0
        device = make_device()
        socket.send_fds(sock, [OK], [device])
        os.close(device)  # only this copy: the device stays while the other end has its own
    return 0


if __name__ == "__main__":
    sys.exit(main())
