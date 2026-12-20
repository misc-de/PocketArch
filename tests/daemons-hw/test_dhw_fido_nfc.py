# plinius-fido-nfc: a FIDO key at nfcd becomes a HID device. The daemon runs for real: its
# /dev/uhid is a socket pair handed over as systemd does, the test is the kernel and the program
# on one side (CTAPHID packets) and nfcd with a key (dhw_fido_nfc.py, real cryptography) on the
# other. Checked: what the device declares, both protocols through it, channels and errors, and
# above all what happens when the key is taken away, where a wrong step costs PIN attempts.

import socket
import struct
import subprocess
import time

import pytest

from conftest import PKG, compile_c
from dhw_daemon_bus import Daemon, PrivateBus, poll, sanitized_env
from dhw_harness import SANITIZE, sandboxed_source

pytest.importorskip("gi")
pytest.importorskip("cryptography")
from dhw_fido_nfc import FakeNfcd, Key, cbor, uncbor  # noqa: E402

SRC = PKG / "pocketarch-fido-nfc" / "plinius-fido-nfc.c"
DESTROY, OPEN, CLOSE, OUTPUT, GET_REPORT, GET_REPLY, CREATE2, INPUT2, SET_REPORT, SET_REPLY = \
    1, 4, 5, 6, 9, 10, 11, 12, 13, 14
PING, MSG, INIT, CBOR, CANCEL, KEEPALIVE, ERROR = 0x01, 0x03, 0x06, 0x10, 0x11, 0x3B, 0x3F
BROADCAST = 0xFFFFFFFF
KEEP_S = 2


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("fido")
    src = sandboxed_source(SRC, tmp, [("#define KEEP_S 60 ", f"#define KEEP_S {KEEP_S} "),
                                      ('"/dev/uhid"', f'"{tmp}/uhid"')])
    return compile_c(tmp / "plinius-fido-nfc", [src], flags=[*SANITIZE, "-Wall", "-Wextra", "-Werror"],
                     pkgs=("gio-2.0", "gio-unix-2.0", "libsystemd"))


class Unplugged(Exception):
    pass


class Host:
    """The kernel's side of /dev/uhid and a program that opened the device"""

    def __init__(self, sock):
        self.sock = sock
        self.plugged = False
        self.created = None
        self.plugs = 0
        self.keepalives = []
        self.cid = None

    def event(self, timeout=10):
        self.sock.settimeout(timeout)
        ev = self.sock.recv(8192)
        kind = struct.unpack("<I", ev[:4])[0]
        if kind == CREATE2:
            assert not self.plugged
            self.plugged, self.created = True, ev[4:]
            self.plugs += 1
        elif kind == DESTROY:
            assert self.plugged
            self.plugged, self.cid = False, None
        return kind, ev[4:]

    def wait_plug(self):
        while not self.plugged:
            self.event()
        return self

    def wait_unplug(self, timeout=10):
        while self.plugged:
            self.event(timeout)

    def quiet(self, seconds=0.25):
        """Nothing comes but keepalives"""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                kind, data = self.event(left)
            except TimeoutError:
                return
            assert kind == INPUT2 and data[6] == 0x80 | KEEPALIVE, (kind, data[:16])

    def kernel(self, kind, body=b""):
        self.sock.send(struct.pack("<I", kind) + body)

    def packet(self, p, number=b"\0"):
        p = number + p.ljust(64, b"\0")
        self.kernel(OUTPUT, p.ljust(4096, b"\0") + struct.pack("<HB", len(p), 1))

    def send(self, cmd, data=b"", cid=None, stop_after=None):
        cid = self.cid if cid is None else cid
        head = struct.pack(">I", cid)
        packets = [head + struct.pack(">BH", 0x80 | cmd, len(data)) + data[:57]]
        for seq, i in enumerate(range(57, len(data), 59)):
            packets.append(head + bytes([seq]) + data[i:i + 59])
        for p in packets[:stop_after]:
            self.packet(p)

    def read_packet(self):
        while True:
            kind, data = self.event()
            if kind == DESTROY:
                raise Unplugged
            if kind == INPUT2:
                assert struct.unpack("<H", data[:2])[0] == 64
                return data[2:66]

    def receive(self, cid=None, keepalives=True):
        """(command, data) of the next answer; keepalives are collected"""
        while True:
            p = self.read_packet()
            assert struct.unpack(">I", p[:4])[0] == (self.cid if cid is None else cid)
            cmd, n = p[4] & 0x7F, struct.unpack(">H", p[5:7])[0]
            data = p[7:]
            seq = 0
            while len(data) < n:
                p = self.read_packet()
                assert p[4] == seq
                seq += 1
                data += p[5:]
            if cmd == KEEPALIVE and keepalives:
                self.keepalives.append(data[0])
                continue
            return cmd, data[:n]

    def open(self):
        self.wait_plug()
        self.kernel(OPEN)
        self.cid, caps = self.channel()
        return caps

    def channel(self):
        self.send(INIT, b"12345678", BROADCAST)
        cmd, r = self.receive(BROADCAST)
        assert cmd == INIT and r[:8] == b"12345678" and r[12] == 2 and len(r) == 17
        return struct.unpack(">I", r[8:12])[0], r[16]

    def cbor(self, cmd, args=None):
        self.send(CBOR, bytes([cmd]) + (cbor(args) if args is not None else b""))
        return self.cbor_reply()

    def cbor_reply(self):
        cmd, r = self.receive()
        assert cmd == CBOR
        return r[0], uncbor(r[1:]) if len(r) > 1 else None


@pytest.fixture
def world(exe, tmp_path):
    bus = PrivateBus(tmp_path)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    nfcd = FakeNfcd(bus)
    env = sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=bus.address, LISTEN_FDS="1")
    # As systemd: the descriptor is number 3, LISTEN_PID the daemon's
    daemon = Daemon.__new__(Daemon)
    start = subprocess.Popen

    def popen(args, **kw):
        return start(["bash", "-c", f'exec 3<&{theirs.fileno()}; LISTEN_PID=$$ exec "$0"', *args],
                     pass_fds=[theirs.fileno()], **kw)
    subprocess.Popen = popen
    try:
        daemon.__init__([exe], env)
    finally:
        subprocess.Popen = start
    theirs.close()

    class World:
        pass
    w = World()
    w.bus, w.nfcd, w.daemon, w.host = bus, nfcd, daemon, Host(ours)
    yield w
    code, err, _ = daemon.stop()
    nfcd.close()
    bus.close()
    assert code == 0, err
    assert "ERROR" not in err and "runtime error" not in err, err
    assert nfcd.unlocked_apdus == 0


def idle(w):
    """The daemon let go of the tag: nfcd may check its presence"""
    poll(lambda: w.nfcd.lock and w.nfcd.lock[1] and not w.nfcd.waiters, what="shared lock")


def make_credential(host, **more):
    return host.cbor(1, {1: b"h" * 32, 2: {"id": "example.org", "name": "x"},
                         3: {"id": b"u", "name": "u" * 600}, 4: [{"alg": -7, "type": "public-key"}], **more})


# ---- The device ----

def test_a_key_looks_like_one_on_usb(world):
    world.nfcd.tap(Key())
    caps = world.host.open()
    c = world.host.created
    size, bus = struct.unpack("<HH", c[256:260])
    descriptor = c[276:276 + size]
    assert c[:128].rstrip(b"\0") == b"FIDO key (NFC)"
    assert bus == 3, "libfido2 takes only keys on USB"
    # What pocketarch-appaccess and udev's fido_id look for
    assert descriptor.startswith(bytes.fromhex("06d0f10901a101")) and descriptor.endswith(b"\xc0")
    assert caps == 0x04
    idle(world)


@pytest.mark.parametrize("key,caps", [
    (dict(u2f=False), 0x0C), (dict(ctap2=False), 0x00), (dict(), 0x04)])
def test_the_device_names_what_the_key_can(world, key, caps):
    world.nfcd.tap(Key(**key))
    assert world.host.open() == caps


@pytest.mark.parametrize("what", ["bank card", "no ISO-DEP", "broken", "neither"])
def test_other_tags_are_left_alone(world, what):
    key = Key(fido=what != "bank card", u2f=False, ctap2=what != "neither")
    key.broken = 1 if what == "broken" else 0
    world.nfcd.isodep = what != "no ISO-DEP"
    world.nfcd.tap(key)
    world.host.quiet(0.5)
    assert world.nfcd.lock is None, "others can have the tag"
    # The next tag is looked at as usual
    world.nfcd.lift()
    world.nfcd.isodep = True
    world.nfcd.tap(Key())
    world.host.open()


def test_a_key_there_before_the_daemon(exe, world):
    """nfcd restarts with the key held to the phone, or the daemon starts after nfcd"""
    key = Key()
    world.nfcd.tap(key)
    world.host.open()
    world.nfcd.restart()
    world.nfcd.tap(key)
    assert world.host.cbor(4)[0] == 0
    assert world.host.plugs == 1


# ---- Requests ----

def test_ctap2_through_the_device(world):
    key = Key(extra=b"x" * 900)
    world.nfcd.tap(key)
    world.host.open()
    status, info = world.host.cbor(4)
    assert status == 0 and info[3] == b"plinius-testkey!" and len(info[2]) == 45
    status, cred = make_credential(world.host)
    assert status == 0 and cred[1] == "packed"
    assert key.max_part <= 240, "every key takes short APDUs"
    idle(world)


def test_u2f_through_the_device(world):
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    h.send(MSG, bytes.fromhex("00030000000000"))
    assert h.receive() == (MSG, b"U2F_V2\x90\x00")
    h.send(MSG, bytes.fromhex("00010000000040") + b"c" * 64 + b"\0\0")
    assert h.receive() == (MSG, b"registered" * 70 + b"\x90\x00")
    h.send(MSG, bytes.fromhex("0002070041") + b"k" * 65 + b"\0")
    assert h.receive() == (MSG, b"\x69\x85")
    h.send(MSG, bytes.fromhex("00030000"))
    assert h.receive() == (MSG, b"U2F_V2\x90\x00")
    assert key.commands[1:] == [("u2f", 3, 0, b""), ("u2f", 1, 0, b"c" * 64), ("u2f", 2, 7, b"k" * 65),
                                ("u2f", 3, 0, b"")]
    # Lengths that do not fit the APDU never reach the key
    for bad in ("000100000000", "00010000000040aabb", "0001000009aa"):
        h.send(MSG, bytes.fromhex(bad))
        assert h.receive() == (MSG, b"\x67\x00")
    assert len(key.commands) == 5


def test_a_key_that_needs_time_is_asked_again(world):
    key = Key()
    world.nfcd.tap(key)
    world.host.open()
    key.busy = 4
    assert make_credential(world.host)[0] == 0
    assert 2 in world.host.keepalives, "the program tells the user to touch the key"


def test_cancel_reaches_the_key(world):
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    key.busy, key.status = 1000, 1
    h.send(CBOR, b"\x02" + cbor({}))
    assert h.receive(keepalives=False) == (KEEPALIVE, b"\x01")
    h.send(CANCEL)
    assert h.cbor_reply() == (0x2D, None)
    assert key.cancelled
    assert h.cbor(4)[0] == 0


def test_errors_of_the_key(world):
    key = Key()
    world.nfcd.tap(key)
    world.host.open()
    assert world.host.cbor(2, {1: "a", 2: b"h" * 32}) == (0x2E, None)
    key.selected = False     # 6D00 as on a key that lost its application
    assert world.host.cbor(4) == (0x01, None)
    key.selected = True
    key.pending = None
    key.answer = lambda data: (b"", 0x6F00)
    assert world.host.cbor(4) == (0x7F, None)
    # A part of a long command that is refused ends it
    del key.answer
    whole = key.apdu
    key.apdu = lambda cla, *a: (b"", 0x6700) if cla & 0x10 else whole(cla, *a)
    assert make_credential(world.host) == (0x7F, None)


def test_an_endless_answer_is_cut(world):
    key = Key()
    world.nfcd.tap(key)
    world.host.open()
    key.part = lambda: (b"x" * 256, 0x6100)
    world.host.send(CBOR, b"\x04")
    poll(lambda: world.nfcd.deactivated == 1)


# ---- CTAPHID ----

def test_ping_and_channels(world):
    world.nfcd.tap(Key())
    h = world.host
    h.open()
    h.send(PING, bytes(range(256)) * 5)
    assert h.receive() == (PING, bytes(range(256)) * 5)
    h.send(PING)
    assert h.receive() == (PING, b"")
    h.packet(struct.pack(">IBH", h.cid, 0x80 | PING, 1) + b"a", number=b"")
    assert h.receive() == (PING, b"a")
    other, _ = h.channel()
    assert other != h.cid
    # A channel nobody was given
    h.send(PING, b"a", cid=h.cid ^ 0x5A5A0000)
    assert h.receive(h.cid ^ 0x5A5A0000) == (ERROR, b"\x0b")


def test_wrong_packets(world):
    world.nfcd.tap(Key())
    h = world.host
    h.open()

    def wrong(send, code):
        send()
        assert h.receive() == (ERROR, bytes([code]))

    wrong(lambda: h.send(0x08), 0x01)                            # wink: not offered
    wrong(lambda: h.send(CBOR), 0x03)
    wrong(lambda: h.send(MSG, b"abc"), 0x03)
    wrong(lambda: h.send(INIT, b"short"), 0x03)
    wrong(lambda: h.packet(struct.pack(">IBH", h.cid, 0x80 | PING, 7610)), 0x03)
    # A packet out of order, a request in the middle of another
    h.send(PING, b"x" * 200, stop_after=1)
    wrong(lambda: h.packet(struct.pack(">IB", h.cid, 1)), 0x04)
    h.send(PING, b"x" * 200, stop_after=2)
    wrong(lambda: h.send(PING, b"y"), 0x04)
    # The rest never comes
    h.send(PING, b"x" * 200, stop_after=2)
    assert h.receive() == (ERROR, b"\x05")
    # Stray packets and reports of another size are ignored
    h.packet(struct.pack(">IB", h.cid, 0))
    h.kernel(OUTPUT, bytes(4096) + struct.pack("<HB", 10, 1))
    h.send(CANCEL)
    h.quiet()
    h.send(PING, b"still fine")
    assert h.receive() == (PING, b"still fine")


def test_missing_protocols_are_refused(world):
    world.nfcd.tap(Key(u2f=False))
    world.host.open()
    world.host.send(MSG, bytes(7))
    assert world.host.receive() == (ERROR, b"\x01")
    world.nfcd.lift()
    world.nfcd.tap(Key(ctap2=False))
    world.host.wait_unplug()
    world.host.open()
    world.host.send(CBOR, b"\x04")
    assert world.host.receive() == (ERROR, b"\x01")


def test_one_request_at_a_time(world):
    world.nfcd.tap(Key())
    h = world.host
    h.open()
    other, _ = h.channel()
    world.nfcd.hold = True
    h.send(CBOR, b"\x04")
    h.send(PING, b"a", cid=other)
    while True:
        p = h.read_packet()
        if p[4] != 0x80 | KEEPALIVE:
            break
    assert struct.unpack(">I", p[:4])[0] == other and p[4:8] == bytes([0x80 | ERROR, 0, 1, 6])
    world.nfcd.release_held()
    assert h.cbor_reply()[0] == 0


def test_starting_over_drops_the_old_request(world):
    """INIT on the own channel: the old answer must not arrive as that of the next request"""
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    world.nfcd.hold = True
    h.send(CBOR, b"\x04")
    poll(lambda: world.nfcd.held)
    h.send(INIT, b"abcdefgh")
    assert h.receive()[1][:12] == b"abcdefgh" + struct.pack(">I", h.cid)
    h.send(CBOR, b"\x02" + cbor({1: "a", 2: b"h" * 32}))
    world.nfcd.release_held()
    assert h.cbor_reply() == (0x2E, None)
    h.quiet()


def test_closing_the_device_drops_the_request(world):
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    old = h.cid
    key.busy = 1000
    h.send(CBOR, b"\x02" + cbor({}))
    assert h.receive(keepalives=False)[0] == KEEPALIVE
    h.kernel(CLOSE)
    poll(lambda: key.cancelled, what="the key told to stop")
    idle(world)
    h.open()
    h.send(PING, cid=old)
    assert h.receive(old) == (ERROR, b"\x0b")


def test_closing_before_the_lock_is_ours(world):
    """Another program has the tag: the request waits, and may be given up meanwhile"""
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    idle(world)
    done = []

    class Other:
        @staticmethod
        def return_value(_):
            done.append(1)
    world.nfcd.do(lambda: world.nfcd.waiters.append(["other", False, Other]))
    n = len(key.commands)
    h.send(CBOR, b"\x04")
    poll(lambda: done)
    assert h.receive(keepalives=False) == (KEEPALIVE, b"\x01")
    h.kernel(CLOSE)
    h.sock.send(struct.pack("<I", OPEN))
    time.sleep(0.2)
    world.nfcd.do(lambda: (setattr(world.nfcd, "lock", None), world.nfcd.grant()))
    idle(world)
    assert len(key.commands) == n


def test_reports_over_the_control_channel_are_refused(world):
    world.nfcd.tap(Key())
    h = world.host
    h.open()
    for kind, reply in ((GET_REPORT, GET_REPLY), (SET_REPORT, SET_REPLY)):
        h.kernel(kind, struct.pack("<I", 77) + bytes(20))
        got, body = h.event()
        assert got == reply and struct.unpack("<IH", body[:6]) == (77, 5)


# ---- Taking the key away ----

def test_a_request_waits_for_the_key(world):
    """Only the info was read: the PIN can be typed with the key in the hand"""
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    h.cbor(4)
    world.nfcd.lift()
    h.quiet()
    h.send(CBOR, b"\x02" + cbor({1: "a", 2: b"h" * 32}))
    assert h.receive(keepalives=False) == (KEEPALIVE, b"\x02"), "touch the key"
    world.nfcd.tap(key)
    assert h.cbor_reply() == (0x2E, None)
    assert h.plugs == 1


def test_taken_away_in_the_middle(world):
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    world.nfcd.hold = True
    h.send(CBOR, b"\x02" + cbor({1: "a", 2: b"h" * 32}))
    poll(lambda: world.nfcd.held)
    world.nfcd.lift()
    world.nfcd.hold = False
    world.nfcd.tap(key)
    assert h.cbor_reply() == (0x2E, None)
    assert h.plugs == 1


def test_an_apdu_without_answer_finds_the_key_anew(world):
    key = Key()
    world.nfcd.tap(key)
    world.host.open()
    key.broken = 1
    assert world.host.cbor(4)[0] == 0
    world.host.send(MSG, bytes(7)[:1] + b"\x03" + bytes(5))
    assert world.host.receive()[1] == b"U2F_V2\x90\x00"
    key.broken = 1
    world.host.send(MSG, bytes(1) + b"\x03" + bytes(5))
    assert world.host.receive()[1] == b"U2F_V2\x90\x00"
    assert world.nfcd.deactivated == 2 and world.host.plugs == 1


def test_after_the_pin_began_the_device_goes_with_the_key(world):
    """A program keeps the key agreement; with the next one of the key its PIN would be a wrong one"""
    key = Key()
    world.nfcd.tap(key)
    world.host.open()
    assert world.host.cbor(6, {1: 1, 2: 2})[0] == 0
    # Back at once, before the time a device waits for its key is over
    world.nfcd.lift()
    world.nfcd.tap(key)
    world.host.wait_unplug()
    world.host.open()
    assert world.host.plugs == 2 and key.retries == 8
    # Not for good: without a word about the PIN this time, it waits again
    world.nfcd.lift()
    world.host.quiet()


def test_a_reset_is_not_repeated(world):
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    world.nfcd.hold = True
    h.send(CBOR, b"\x07")
    poll(lambda: world.nfcd.held)
    world.nfcd.lift()
    world.nfcd.hold = False
    world.nfcd.tap(key)
    h.wait_unplug()
    h.open()
    h.quiet()
    assert 7 not in key.commands and h.plugs == 2


def test_another_key_is_another_device(world):
    world.nfcd.tap(Key())
    h = world.host
    h.open()
    world.nfcd.lift()
    h.send(CBOR, b"\x04")
    world.nfcd.tap(Key(aaguid=b"somebody-elses-k"))
    h.wait_unplug()
    h.open()
    assert h.cbor(4)[1][3] == b"somebody-elses-k"


def test_the_device_does_not_wait_for_ever(world):
    world.nfcd.tap(Key())
    h = world.host
    h.open()
    world.nfcd.lift()
    h.send(CBOR, b"\x02" + cbor({}))
    assert h.cbor_reply() == (0x2F, None)
    h.wait_unplug()


def test_u2f_without_the_key_asks_for_a_touch(world):
    world.nfcd.tap(Key())
    h = world.host
    h.open()
    world.nfcd.lift()
    h.send(MSG, bytes(1) + b"\x03" + bytes(5))
    assert h.receive() == (MSG, b"\x69\x85")


def test_cancel_while_the_key_is_away(world):
    key = Key()
    world.nfcd.tap(key)
    h = world.host
    h.open()
    world.nfcd.lift()
    h.quiet()
    h.send(CBOR, b"\x04")
    assert h.receive(keepalives=False) == (KEEPALIVE, b"\x02")
    h.send(CANCEL)
    assert h.cbor_reply() == (0x2D, None)
    # Cancelled, then taken away before the key could answer
    world.nfcd.tap(key)
    idle(world)
    world.nfcd.hold = True
    h.send(CBOR, b"\x04")
    poll(lambda: world.nfcd.held)
    h.send(CANCEL)
    h.send(PING)   # answered "busy" once the cancel was read
    assert h.receive() == (ERROR, b"\x06")
    world.nfcd.lift()
    assert h.cbor_reply() == (0x2D, None)


# ---- Start and end ----

def test_without_uhid_or_bus_it_says_so(exe, tmp_path):
    r = subprocess.run([exe], env=sanitized_env(), capture_output=True, text=True, timeout=20)
    assert r.returncode == 1 and "uhid" in r.stderr
    (exe.parent / "uhid").write_text("")
    r = subprocess.run([exe], env=sanitized_env(), capture_output=True, text=True, timeout=20)
    (exe.parent / "uhid").unlink()
    assert r.returncode == 1 and r.stderr


def test_it_ends_with_uhid(world):
    world.nfcd.tap(Key())
    world.host.open()
    world.host.sock.close()
    assert world.daemon.proc.wait(timeout=10) == 0


def test_the_service_waits_for_uhid_instead_of_restarting():
    # systemd opens every OpenFile= before the program runs; a missing one fails the start, and
    # Restart=on-failure would repeat that every few seconds on a system without /dev/uhid
    unit = (PKG / "pocketarch-fido-nfc" / "plinius-fido-nfc.service").read_text().splitlines()
    opened = [l.split("=", 1)[1].split(":")[0] for l in unit if l.startswith("OpenFile=")]
    conditions = {l.split("=", 1)[1] for l in unit if l.startswith("ConditionPathExists=")}
    assert opened == ["/dev/uhid"] and set(opened) <= conditions


def test_the_device_policy_lets_systemd_open_uhid():
    # OpenFile= is opened in the unit's device cgroup: DevicePolicy=closed without an exception
    # for /dev/uhid fails the start with 202/FDS where the kernel enforces it
    unit = (PKG / "pocketarch-fido-nfc" / "plinius-fido-nfc.service").read_text().splitlines()
    assert "DevicePolicy=closed" in unit and "PrivateDevices=yes" in unit
    assert "DeviceAllow=/dev/uhid rw" in unit
