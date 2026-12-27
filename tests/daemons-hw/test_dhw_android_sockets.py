# pocketarch-android-sockets (lxc-android-halium): what the host gets of the Android container's
# sockets. The daemon's main() runs in a directory of tmp with the container's /dev/socket and the
# host's one in it. Android's init is a Unix socket that speaks bionic's property protocol and
# records what reaches it; the kernel's answer about the caller comes from the file "uid".

import os
import re
import signal
import socket
import stat
import struct
import subprocess
import threading
import time

import pytest

from dhw_harness import PKG, build_harness, sandboxed_source

SRC = PKG / "lxc-android-halium" / "pocketarch-android-sockets.c"
APP = 32011
SET, SET2 = 1, 0x00020001
SUCCESS, READ_DATA, DENIED, INVALID_CMD, SET_FAILED = 0, 0x08, 0x18, 0x1b, 0x24
AUDIO = "vendor.audiohal.recovery.mic_mute_on"

HARNESS = r"""
#define _GNU_SOURCE
#include <stdio.h>
#include <sys/socket.h>
static int fake_getsockopt(int fd, int level, int name, void *value, socklen_t *length)
{
	int r = getsockopt(fd, level, name, value, length);
	FILE *f = fopen("uid", "r");
	if (r == 0 && level == SOL_SOCKET && name == SO_PEERCRED && f &&
	    fscanf(f, "%u", &((struct ucred *)value)->uid) != 1)
		r = -1;
	if (f)
		fclose(f);
	return r;
}
#define getsockopt fake_getsockopt
#include "pocketarch-android-sockets.c"
"""


@pytest.fixture(scope="module")
def binary(tmp_path_factory):
    d = tmp_path_factory.mktemp("as")
    sandboxed_source(SRC, d, [('"/dev/halium/socket"', '"halium/socket"'),
                              ('"/dev/socket"', '"socket"'),
                              ('"/dev/halium/properties"', '"halium/properties"')])
    return build_harness(d, "android_sockets", HARNESS, pkgs=(),
                         flags=("-pthread", "-DREQUEST_MS=700", "-DANSWER_MS=3000", "-DMAX_OTHERS=4"))


def poll(check, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


def stat_of(path):
    """None while there is nothing: the daemon takes a name away before it makes it anew"""
    try:
        return path.stat()
    except FileNotFoundError:
        return None


def same_socket(path, container):
    st = stat_of(path)
    return st is not None and os.path.samestat(st, container.stat())


class AndroidInit:
    """Android's property service in the container's directory"""

    def __init__(self, path, listen=True, answer=SUCCESS):
        path.unlink(missing_ok=True)
        self.got, self.answer = [], answer
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        if listen:
            self.listen()

    def listen(self):
        self.sock.listen(8)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _a = self.sock.accept()
            except OSError:
                return
            with c, c.makefile("rb") as f:
                command, n = struct.unpack("<II", f.read(8))
                name = f.read(n)
                value = f.read(struct.unpack("<I", f.read(4))[0])
                self.got.append((command, name.decode(), value.decode()))
                c.sendall(struct.pack("<i", self.answer))

    def stop(self):
        # shutdown wakes the accept() of the thread; close alone would leave it waiting
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Sockets:
    def __init__(self, binary, d):
        self.dir, self.binary = d, binary
        self.container, self.public = d / "halium" / "socket", d / "socket"
        self.container.mkdir(parents=True)
        self.public.mkdir()
        self.properties = self.public / "property_service"
        self.inits, self.log, self.proc = [], d / "log", None
        self.caller(APP)

    def caller(self, uid):
        (self.dir / "uid").write_text(str(uid))

    def start(self):
        ready = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        ready.bind(str(self.dir / "ready"))
        ready.settimeout(10)
        with open(self.log, "w") as log:
            self.proc = subprocess.Popen([self.binary], cwd=self.dir, stderr=log,
                                         env={**os.environ, "NOTIFY_SOCKET": str(self.dir / "ready")})
        with ready:
            assert ready.recv(100) == b"READY=1"
        (self.dir / "ready").unlink()

    def init(self, **kwargs):
        """Android's init starts (again); waits for the host's socket to follow"""
        before = stat_of(self.properties)
        self.inits.append(AndroidInit(self.container / "property_service", **kwargs))
        if self.proc:
            assert poll(lambda: (now := stat_of(self.properties)) is not None and
                        (before is None or now.st_ctime_ns != before.st_ctime_ns))
        return self.inits[-1]

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect(str(self.properties))
        return s

    def send(self, data):
        with self.connect() as s:
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            with s.makefile("rb") as f:
                return f.read()

    def set(self, name, value, command=SET2):
        name, value = (t if isinstance(t, bytes) else t.encode() for t in (name, value))
        if command == SET:
            return self.send(struct.pack("<I32s92s", SET, name, value))
        answer = self.send(struct.pack("<II", SET2, len(name)) + name + struct.pack("<I", len(value)) + value)
        return struct.unpack("<i", answer)[0]

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait(10)
        for i in self.inits:
            i.stop()


@pytest.fixture
def world(binary, tmp_path):
    w = Sockets(binary, tmp_path)
    yield w
    w.stop()
    log = w.log.read_text() if w.log.exists() else ""
    assert "Sanitizer" not in log and "runtime error" not in log, log


@pytest.fixture
def sockets(world):
    world.start()
    return world


@pytest.mark.parametrize("name,value", [("ctl.start", "bootanim"), ("sys.powerctl", "reboot"),
                                        ("persist.sys.locale", ""), ("ro.x", "v" * 300), (AUDIO, "1")])
def test_root_sets_every_property(sockets, name, value):
    init = sockets.init()
    sockets.caller(0)
    assert sockets.set(name, value) == SUCCESS
    assert init.got == [(SET2, name, value)]


def test_the_answer_of_androids_init_comes_back(sockets):
    sockets.init(answer=0x0b)
    sockets.caller(0)
    assert sockets.set("ro.hardware", "x") == 0x0b


def test_a_program_of_the_session_sets_the_audio_hals_properties(sockets):
    init = sockets.init()
    names = re.findall(r'^\t"([\w.]+)",$', SRC.read_text(), re.M)
    assert AUDIO in names
    for name in names:
        assert sockets.set(name, "1") == SUCCESS, name
    assert init.got == [(SET2, n, "1") for n in names]


@pytest.mark.parametrize("name", [
    "sys.powerctl", "ctl.start", "ctl.stop", "ctl.restart", "persist.sys.usb.config", "sys.usb.config",
    "debug.x", "vendor.audiohal", "vendor.audiohal.", "vendor.audiohal.new", AUDIO + ".x", AUDIO.upper(),
    "vendor.audiohal.speech.vm_dump", "persist.vendor.audiohal.", ""])
def test_a_program_of_the_session_sets_no_other_property(sockets, name):
    init = sockets.init()
    assert sockets.set(name, "1") == DENIED
    assert sockets.set(name, "1", command=SET) == b""
    # Still served afterwards; the refusals never reached Android's init
    assert sockets.set(AUDIO, "0") == SUCCESS
    assert init.got == [(SET2, AUDIO, "0")]
    assert sockets.log.read_text().splitlines()[0] == f"Property {name} refused to user {APP}"


def test_a_name_with_a_zero_byte_is_no_name(sockets):
    """Android's init reads a name by its length: what is compared here must be what it gets"""
    init = sockets.init()
    for uid in (APP, 0):
        sockets.caller(uid)
        assert sockets.set(AUDIO.encode() + b"\0ctl.start", "x") == READ_DATA
    assert init.got == []


def test_version_1_of_the_protocol(sockets):
    """libhybris' and older libraries' property_set: fixed fields, the end of the connection as
    the answer. It goes on in version 2, whatever stood behind the fields' ends."""
    init = sockets.init()
    assert sockets.set(AUDIO.encode()[:31], "1", command=SET) == b""  # 31 bytes: another name
    assert init.got == []
    assert sockets.set(b"vendor.audiohal.timeString\0junk", b"12\0junk", command=SET) == b""
    sockets.caller(0)
    assert sockets.set("ctl.stop", "bootanim", command=SET) == b""
    assert sockets.set("n" * 32, "v" * 92, command=SET) == b""
    assert init.got == [(SET2, "vendor.audiohal.timeString", "12"), (SET2, "ctl.stop", "bootanim"),
                        (SET2, "n" * 31, "v" * 91)]


@pytest.mark.parametrize("data,answer", [
    (struct.pack("<I", 2) + b"x" * 124, INVALID_CMD), (struct.pack("<I", 0xffffffff), INVALID_CMD),
    (struct.pack("<II", SET2, 256) + b"n" * 256, READ_DATA), (struct.pack("<II", SET2, 0xffffffff), READ_DATA),
    (struct.pack("<IIcI", SET2, 1, b"n", 8192) + b"v" * 8192, READ_DATA),
    (struct.pack("<II", SET2, 9) + b"n", READ_DATA), (b"\1", READ_DATA)])
def test_requests_that_are_none(sockets, data, answer):
    init = sockets.init()
    sockets.caller(0)
    # A short one for a command never named (b"\1") gets an answer as well: it is not version 1
    try:
        got = sockets.send(data)
    except ConnectionResetError:  # closed with bytes left to read
        got = b""
    assert got in (struct.pack("<i", answer), b"")
    assert sockets.set("a.b", "c") == SUCCESS
    assert init.got == [(SET2, "a.b", "c")]


def test_the_hosts_sockets_follow_the_containers(sockets):
    assert os.listdir(sockets.public) == []
    sockets.init()
    mode = sockets.properties.stat()
    assert stat.S_ISSOCK(mode.st_mode) and stat.S_IMODE(mode.st_mode) == 0o666
    # Ours, not Android's own
    assert mode.st_ino != (sockets.container / "property_service").stat().st_ino
    for name, bits in (("logdw", 0o222), ("cutback", 0o660)):
        for _start in range(2):  # Android's init removes the old one at a restart
            (sockets.container / name).unlink(missing_ok=True)
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as theirs:
                theirs.bind(str(sockets.container / name))
                (sockets.container / name).chmod(bits)
                assert poll(lambda: same_socket(sockets.public / name, sockets.container / name))
                assert stat.S_IMODE((sockets.public / name).stat().st_mode) == bits
                (sockets.public / name).chmod(0o600)  # Python's test user has to be able to write
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as ours:
                    ours.connect(str(sockets.public / name))
                    ours.send(b"hello")
                assert theirs.recv(10) == b"hello"


def test_no_other_socket_of_the_container(sockets):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as rild:
        rild.bind(str(sockets.container / "rild-atci"))
        # A name of ours that is no socket is nothing to share either
        (sockets.container / "logdw").write_text("")
        sockets.init()
    assert os.listdir(sockets.public) == ["property_service"]


def test_a_restarted_container_is_seen_and_served(sockets):
    """lxc-android-ready and pocketarch-power-profiles wait for a new property_service"""
    first = sockets.init()
    sockets.caller(0)
    assert sockets.set("a", "1") == SUCCESS
    first.stop()
    assert sockets.set("a", "2") == SET_FAILED
    second = sockets.init()  # waits for the host's name to be made anew
    assert sockets.set("a", "3") == SUCCESS
    assert (first.got, second.got) == ([(SET2, "a", "1")], [(SET2, "a", "3")])


def test_started_next_to_a_running_container(world):
    """A restart of the service: what is there is shared at once, what a container of the past
    left goes"""
    init = world.init()
    for name in ("logdw", "property_service"):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.bind(str(world.public / name))
    world.start()
    assert os.listdir(world.public) == ["property_service"]
    assert world.set(AUDIO, "1") == SUCCESS and init.got == [(SET2, AUDIO, "1")]


def test_androids_socket_is_there_before_init_listens(sockets):
    init = sockets.init(listen=False)
    sockets.caller(0)
    threading.Timer(0.15, init.listen).start()
    assert sockets.set("a", "1") == SUCCESS


def test_programs_that_say_nothing_hold_up_nobody(sockets):
    init = sockets.init()
    idle = [sockets.connect() for _i in range(4)]  # MAX_OTHERS
    time.sleep(0.1)
    # One more of them is turned away at once, root is served
    start = time.monotonic()
    with sockets.connect() as s:
        assert s.recv(4) == b""
    sockets.caller(0)
    assert sockets.set("a", "1") == SUCCESS
    assert time.monotonic() - start < 0.5
    # Bytes that trickle in do not prolong the time a caller has
    sockets.caller(APP)
    for _i in range(6):
        for s in idle:
            try:
                s.send(b"\1")
            except OSError:
                pass
        time.sleep(0.15)
    assert sockets.set(AUDIO, "1") == SUCCESS
    for s in idle:
        s.close()
    assert init.got == [(SET2, "a", "1"), (SET2, AUDIO, "1")]


def test_refusals_do_not_fill_the_journal(sockets):
    sockets.init()
    assert sockets.set("evil\nname\x1b", "1") == DENIED
    for i in range(70):
        assert sockets.set(f"x{i}", "1") == DENIED
    lines = sockets.log.read_text().splitlines()
    assert len(lines) == 50
    assert lines[0] == f"Property evil?name? refused to user {APP}"
    assert lines[-1].endswith("(no more of these are logged)")


def test_ends_without_the_containers_directory(world):
    world.start()
    (world.container).rmdir()
    assert world.proc.wait(5) == 1
    r = subprocess.run([world.binary], cwd=world.dir, capture_output=True, text=True, timeout=10)
    assert r.returncode == 1 and "halium/socket" in r.stderr


def test_the_audio_hals_names_only():
    names = re.findall(r'^\t"([\w.]+)",$', SRC.read_text(), re.M)
    assert names == sorted(set(names), key=lambda n: n.replace("_", "~")) and len(names) == 43
    for name in names:
        assert name.startswith(("vendor.audiohal.", "persist.vendor.audiohal.")) and "dump" not in name
        # Longer than version 1 of the protocol carries is fine, longer than the daemon reads is not
        assert len(name) < 255
