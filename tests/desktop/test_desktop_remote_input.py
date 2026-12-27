# plinius-remote-input: the root helper that makes the virtual mouse and keyboard of plinius-remote
# --desktop, and the program's side of it (VirtualDevice). A program with /dev/uinput could answer the
# phone's questions itself, so the helper gives the device to Remote Input alone, by its AppArmor label.
# /dev/uinput is a pipe and its ioctls are recorded: nothing reaches the kernel's input layer.

import importlib.util
import os
import re
import shutil
import socket
import struct
import subprocess
import threading
from importlib.machinery import SourceFileLoader

import pytest

from conftest import PKG
from desktop_fakes import Proxy
from test_desktop_remote_local import ECODES
from test_desktop_remote_more import mod  # noqa: F401 (fixture)

REMOTE = PKG / "pocketarch-remote"
LABEL = b"plinius.remote (enforce)"
ME = 32011


@pytest.fixture
def helper():
    loader = SourceFileLoader("plinius_remote_input", str(REMOTE / "plinius-remote-input.py"))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(m)
    return m


@pytest.fixture
def uinput(helper, monkeypatch, tmp_path):
    """/dev/uinput: a pipe, its read end and the ioctls made on it."""
    node = tmp_path / "uinput"
    os.mkfifo(node)
    r = os.open(node, os.O_RDONLY | os.O_NONBLOCK)
    calls = []
    monkeypatch.setattr(helper, "UINPUT", str(node))
    monkeypatch.setattr(helper.fcntl, "ioctl", lambda fd, code, arg=None: calls.append((code, arg)))
    yield r, calls
    os.close(r)


# ----- who gets the device -----

@pytest.fixture
def at_the_screen(helper, monkeypatch):
    monkeypatch.setattr(helper, "uid_at_the_screen", lambda: ME)
    monkeypatch.setattr(helper, "own_user_namespace", lambda pid: pid != 100)


@pytest.mark.parametrize("pid, uid, label, why", [
    (100, ME, LABEL, None),
    (100, ME, b"plinius.remote (complain)", "not Remote Input"),   # it keeps nobody's code out
    (100, ME, b"plinius.remote", "not Remote Input"),
    (100, ME, b"plinius.remote2 (enforce)", "not Remote Input"),
    (100, ME, b"plinius.remote//&x (enforce)", "not Remote Input"),
    (100, ME, b"unconfined", "not Remote Input"),
    (100, ME, b"", "not Remote Input"),                            # a kernel without AppArmor
    (100, 0, b"unconfined", "not Remote Input"),
    (101, ME, LABEL, "user namespace"),                            # its own file over /usr/bin/plinius-remote
    (100, ME + 1, LABEL, "not at the screen"),                     # another account
])
def test_only_remote_input_gets_a_device(helper, at_the_screen, pid, uid, label, why):
    got = helper.refusal(pid, uid, label)
    assert got is None if why is None else why in got


def test_nobody_at_the_screen_nobody_gets_one(helper, at_the_screen, monkeypatch):
    monkeypatch.setattr(helper, "uid_at_the_screen", lambda: None)
    assert "not at the screen" in helper.refusal(100, ME, LABEL)


def test_the_account_at_the_screen_from_logind(helper, monkeypatch):
    class Lib:
        ret = 0

        def sd_seat_get_active(self, seat, session, uid):
            assert seat == b"seat0" and session is None
            uid._obj.value = ME
            return self.ret

    lib = Lib()
    monkeypatch.setattr(helper.ctypes, "CDLL", lambda name: {"libsystemd.so.0": lib}[name])
    assert helper.uid_at_the_screen() == ME
    lib.ret = -61                       # nobody
    assert helper.uid_at_the_screen() is None


def test_a_user_namespace_of_ones_own_shows(helper):
    if helper.own_user_namespace("self"):
        pytest.skip("the tests run in a user namespace")
    p = subprocess.Popen(["unshare", "-Ur", "sh", "-c", "echo; exec sleep 60"], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL)
    try:
        if not p.stdout.readline():
            pytest.skip("no user namespaces here")
        assert helper.own_user_namespace(p.pid) is True
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    assert helper.own_user_namespace(p.pid) is True      # gone: not known to be the system's


def test_the_peer_is_the_kernels_word(helper):
    a, b = socket.socketpair()
    with a, b:
        pid, uid, label = helper.peer(a)
    assert (pid, uid) == (os.getpid(), os.getuid())
    # Without AppArmor none, else the tests' own
    assert label in (b"", b"unconfined") or label.endswith(b")")


def test_the_label_as_the_kernel_hands_it_over(helper):
    class Sock:
        def __init__(self, label):
            self.label = label

        def getsockopt(self, level, option, size):
            assert level == socket.SOL_SOCKET
            if option == socket.SO_PEERCRED:
                return struct.pack("3i", 100, ME, ME)
            assert option == 31         # SO_PEERSEC
            if self.label is None:
                raise OSError(92, "Protocol not available")
            return self.label

    assert helper.peer(Sock(LABEL + b"\0")) == helper.peer(Sock(LABEL)) == (100, ME, LABEL)
    assert helper.peer(Sock(None)) == (100, ME, b"")


# ----- the device -----

def test_the_device_has_every_key_button_and_axis(helper, mod, uinput):  # noqa: F811
    _r, calls = uinput
    os.close(helper.make_device())
    e = ECODES
    arg = {}
    for code, value in calls:
        arg.setdefault(code, []).append(value)
    assert arg[helper.UI_SET_EVBIT] == [e.EV_KEY, e.EV_REL, e.EV_ABS]
    # Exactly the keys and buttons the program sends
    assert arg[helper.UI_SET_KEYBIT] == sorted(
        {k for k in mod.HID_TO_EVDEV if k} | {getattr(e, n) for n in mod.MOUSE_BUTTONS}
        | {getattr(e, n) for n in mod.CONSUMER_KEYS.values()})
    # An absolute pointer (it stays on the desktop's screen), a relative wheel
    assert arg[helper.UI_SET_RELBIT] == [e.REL_WHEEL, e.REL_HWHEEL]
    assert arg[helper.UI_SET_ABSBIT] == [e.ABS_X, e.ABS_Y]
    assert [struct.unpack("=HH6i", a) for a in arg[helper.UI_ABS_SETUP]] == [
        (axis, 0, 0, 0, mod.ABS_MAX, 0, 0, 0) for axis in (e.ABS_X, e.ABS_Y)]
    (setup,) = arg[helper.UI_DEV_SETUP]
    bus, vendor, product, version, name, effects = struct.unpack("=4H80sI", setup)
    assert (bus, vendor, product, version, effects) == (3, 1, 1, 1, 0)
    assert name.rstrip(b"\0") == b"Plinius Remote Input"
    assert calls[-2:] == [(helper.UI_DEV_SETUP, setup), (helper.UI_DEV_CREATE, None)]


@pytest.mark.skipif(shutil.which("cc") is None, reason="no C compiler")
def test_the_ioctls_are_the_kernels(helper, tmp_path):
    names = ["UI_SET_EVBIT", "UI_SET_KEYBIT", "UI_SET_RELBIT", "UI_SET_ABSBIT", "UI_DEV_SETUP", "UI_ABS_SETUP",
             "UI_DEV_CREATE"]
    src = tmp_path / "x.c"
    src.write_text("#include <linux/uinput.h>\n#include <stdio.h>\nint main(void) {\n" + "".join(
        f'printf("{n} %lu\\n", (unsigned long)({n}));\n' for n in names)
        + 'printf("EVENT %zu\\n", sizeof(struct input_event));\nreturn 0;\n}\n')
    subprocess.run(["cc", "-o", tmp_path / "x", src], check=True)
    out = dict(line.split() for line in
               subprocess.run([tmp_path / "x"], check=True, capture_output=True, text=True).stdout.splitlines())
    assert out.pop("EVENT") == str(struct.calcsize("@llHHi"))
    assert out == {n: str(getattr(helper, n)) for n in names}


# ----- both ends -----

@pytest.fixture
def served(helper, monkeypatch, tmp_path):
    """The socket as systemd serves it: main() with the connection as its stdin."""
    path = str(tmp_path / "s")
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen()

    def serve():
        conn, _ = server.accept()
        with conn:
            stdin = os.dup(conn.fileno())
            monkeypatch.setattr(helper, "os", Proxy(os, dup=lambda fd: {0: stdin}[fd]))
            helper.main()

    monkeypatch.setattr(helper, "uid_at_the_screen", lambda: os.getuid())
    monkeypatch.setattr(helper, "own_user_namespace", lambda pid: pid != os.getpid())
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield path, thread
    thread.join(10)
    server.close()


def test_remote_input_gets_the_device_and_its_events_reach_it(helper, mod, monkeypatch, uinput, served):  # noqa: F811
    path, thread = served
    monkeypatch.setattr(helper, "peer", lambda sock: (os.getpid(), os.getuid(), LABEL))
    dev = mod.VirtualDevice(path)
    thread.join(10)
    assert not os.get_inheritable(dev.fd)               # no program it starts gets it too
    dev.write(ECODES.EV_KEY, ECODES.KEY_A, 1)
    dev.syn()
    r, _calls = uinput
    size = struct.calcsize("@llHHi")
    data = os.read(r, 4096)
    assert [struct.unpack("@llHHi", data[i:i + size])[2:] for i in range(0, len(data), size)] == [
        (1, 30, 1), (0, 0, 0)]
    dev.close()
    assert os.read(r, 1) == b""                         # the last open file: the device is gone


def test_another_program_gets_nothing(helper, mod, uinput, served, capfd):  # noqa: F811
    # This test itself, without the label
    path, thread = served
    with pytest.raises(PermissionError):
        mod.VirtualDevice(path)
    thread.join(10)
    assert uinput[1] == []                              # no device was made
    assert f"no mouse and keyboard for process {os.getpid()}" in capfd.readouterr().err


# ----- the package -----

def package(tmp_path):
    src, root = tmp_path / "src", tmp_path / "pkg"
    shutil.copytree(REMOTE, src, ignore=shutil.ignore_patterns("src", "pkg", "*.pkg.tar*"))
    subprocess.run(["bash", "-c", f'set -e; source PKGBUILD; srcdir="{src}"; pkgdir="{root}"; build; package'],
                   cwd=src, check=True, env={"PATH": "/usr/bin:/bin"})
    return root


def test_no_account_may_open_uinput(tmp_path):
    root = package(tmp_path)
    assert not (root / "usr/lib/udev").exists()
    # Nor through any other package of ours
    rules = [f for d in PKG.iterdir() if d.is_dir() for f in d.glob("*.rules")]
    assert rules
    for f in rules:
        lines = [x for x in f.read_text().splitlines() if not x.startswith("#")]
        assert not [x for x in lines if re.search(r'"uinput"|"uhid"', x)], f


def test_the_helper_and_its_socket(tmp_path):
    root = package(tmp_path)
    units = root / "usr/lib/systemd/system"
    link = units / "sockets.target.wants/plinius-remote-input.socket"
    assert link.is_symlink() and link.resolve() == units / "plinius-remote-input.socket"
    assert (root / "usr/lib/plinius-remote/plinius-remote-input").stat().st_mode & 0o777 == 0o755
    service = (units / "plinius-remote-input@.service").read_text()
    assert "\nExecStart=/usr/lib/plinius-remote/plinius-remote-input\n" in service
    assert "\nStandardInput=socket\n" in service and "\nCapabilityBoundingSet=\n" in service
    assert re.findall(r"^DeviceAllow=(.*)$", service, re.M) == ["/dev/uinput rw"]
    sock = (units / "plinius-remote-input.socket").read_text()
    assert "\nAccept=yes\n" in sock and "\nListenStream=/run/plinius-remote-input.sock\n" in sock


def test_the_programs_path_is_the_labels(tmp_path, mod):  # noqa: F811
    """AppArmor finds the profile by the program's path, a compiled one that runs the Python program
    (test_desktop_label_launcher.py). The root helper is a script of systemd's own start."""
    root = package(tmp_path)
    assert (root / "usr/bin/plinius-remote").read_bytes().startswith(b"\x7fELF")
    assert (root / "usr/lib/plinius-remote/plinius-remote-input").read_text().splitlines()[0] == "#!/usr/bin/python3 -I"
    profile = (PKG / "pocketarch-apparmor" / "plinius.remote").read_text()
    assert re.search(r"^profile plinius\.remote /usr/bin/plinius-remote flags=\(attach_disconnected, ", profile, re.M)
    assert mod.INPUT_SOCKET == "/run/plinius-remote-input.sock"


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="no systemd-analyze")
def test_the_units_parse(tmp_path):
    for f in ("plinius-remote-input.socket", "plinius-remote-input@.service"):
        text = (REMOTE / f).read_text().replace("/usr/lib/plinius-remote/plinius-remote-input", "/usr/bin/true")
        (tmp_path / f).write_text(text)
    r = subprocess.run(["systemd-analyze", "verify", "--man=no", "--recursive-errors=no",
                        tmp_path / "plinius-remote-input.socket", tmp_path / "plinius-remote-input@.service"],
                       capture_output=True, text=True)
    assert "plinius-remote-input" not in r.stderr, r.stderr
