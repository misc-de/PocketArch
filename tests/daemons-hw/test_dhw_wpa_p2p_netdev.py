# pocketarch-wpa_supplicant patch 0011: -n<ifname>:<netdev> makes an existing netdev the P2P
# Device of one interface, as the Plinius needs for p2p0, the P2P interface of MediaTek's driver
# (doc/hardware.md, Wi-Fi Direct).
#
# wpa_supplicant from the prepared tree (source cache, our patches) is built for the host with a
# small configuration: the "none" driver instead of nl80211 (the host lacks libnl), P2P and the
# control interface on. It is built once per change of the package, into
# build/test-cache/wpa_supplicant/<key>. A run gets a global control socket in tmp_path and is told
# over it which interfaces to add and remove, as NetworkManager does over D-Bus; the "none" driver
# touches no interface of the host. What it cannot show is that P2P then runs on the netdev only:
# that driver offers no P2P at all.

import fcntl
import hashlib
import os
import shutil
import socket
import subprocess
import time

import pytest

from conftest import PKG, REPO
from prepare_helper import SRCDEST, Unavailable, run_prepare

WPA = PKG / "pocketarch-wpa_supplicant"
CACHE = REPO / "build" / "test-cache" / "wpa_supplicant"
CONFIG = """\
CONFIG_DRIVER_NONE=y
CONFIG_L2_PACKET=none
CONFIG_CTRL_IFACE=y
CONFIG_BACKEND=file
CONFIG_TLS=openssl
CONFIG_AP=y
CONFIG_P2P=y
CONFIG_WPS=y
CONFIG_NO_RANDOM_POOL=y
CONFIG_GETRANDOM=y
"""
# Changes when the way the program is built changes (part of the cache key)
BUILD_STEPS = "make wpa_supplicant with CONFIG; v1"
USE = "P2P: Use p2p0 as the P2P Device of wlan0"

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")


def _key():
    h = hashlib.sha256(f"{BUILD_STEPS}\0{CONFIG}".encode())
    for path in sorted(WPA.iterdir()):
        if path.is_file():
            h.update(path.name.encode() + b"\0" + path.read_bytes())
    return h.hexdigest()[:16]


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    for tool in ("make", "cc", "pkg-config"):
        if shutil.which(tool) is None:
            pytest.skip(f"no {tool}")
    if subprocess.run(["pkg-config", "--exists", "libssl", "libcrypto"]).returncode:
        pytest.skip("missing on the host: OpenSSL")
    built = CACHE / _key() / "wpa_supplicant"
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if built.exists():
            return built
        # Only the newest build is kept
        for old in CACHE.iterdir():
            if old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
        work = tmp_path_factory.mktemp("wpa-build")
        try:
            r = run_prepare(WPA.name, work)
        except Unavailable as e:
            pytest.skip(str(e))
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        tree = work / "src" / "hostap" / "wpa_supplicant"
        (tree / ".config").write_text(CONFIG)
        r = subprocess.run(["make", f"-j{os.cpu_count() or 1}", "wpa_supplicant"], cwd=tree,
                           capture_output=True, text=True, timeout=600,
                           env={"PATH": "/usr/bin:/bin", "HOME": str(work), "LC_ALL": "C"})
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        built.parent.mkdir()
        shutil.copy2(tree / "wpa_supplicant", built)
        shutil.rmtree(work, ignore_errors=True)
    return built


class Supplicant:
    """wpa_supplicant with a global control socket in d, its debug output in d/log"""

    def __init__(self, program, d, *args):
        self.d = d
        self.log = open(d / "log", "w")
        self.proc = subprocess.Popen(
            [str(program), "-g", str(d / "global"), "-O", str(d / "run"), "-dd", *args],
            stdout=self.log, stderr=subprocess.STDOUT, env={"PATH": "/usr/bin:/bin"})
        deadline = time.monotonic() + 10
        while not (d / "global").exists():
            assert self.proc.poll() is None, self.output()
            assert time.monotonic() < deadline, self.output()
            time.sleep(0.02)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.bind(str(d / "client"))
        self.sock.connect(str(d / "global"))
        self.sock.settimeout(5)

    def ask(self, command):
        self.sock.send(command.encode())
        return self.sock.recv(4096).decode()

    def add(self, ifname):
        # ifname, configuration file (none), driver: as NetworkManager's CreateInterface
        assert self.ask(f"INTERFACE_ADD {ifname}\t\tnone") == "OK\n", self.output()

    def remove(self, ifname):
        assert self.ask(f"INTERFACE_REMOVE {ifname}") == "OK\n", self.output()

    def interfaces(self):
        return sorted(self.ask("INTERFACES").split())

    def output(self):
        self.log.flush()
        return (self.d / "log").read_text()

    def stop(self):
        if self.proc.poll() is None:
            try:
                self.ask("TERMINATE")
                self.proc.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait()
        self.sock.close()
        self.log.close()


@pytest.fixture
def start(program, tmp_path):
    running = []

    def start(*args):
        running.append(Supplicant(program, tmp_path, *args))
        return running[-1]

    yield start
    for supplicant in running:
        supplicant.stop()


def test_the_help_names_the_option(program):
    r = subprocess.run([str(program), "-h"], capture_output=True, text=True, timeout=10)
    assert "[-n<ifname>:<P2P Device netdev>]" in r.stdout
    assert "-n = existing netdev as the P2P Device of an interface" in r.stdout


@pytest.mark.parametrize("spec", ["wlan0", "wlan0:", ":p2p0", "wlan0:wlan0", "wlan0:p2p0:p2p1",
                                  "a" * 16 + ":p2p0", "wlan0:" + "b" * 16])
def test_a_wrong_netdev_spec_stops_the_start(program, tmp_path, spec):
    r = subprocess.run([str(program), "-g", str(tmp_path / "global"), f"-n{spec}"],
                       capture_output=True, text=True, timeout=10)
    assert r.returncode != 0
    assert f"-n{spec}: expected <ifname>:<netdev>, two different interface names" in r.stderr
    assert not (tmp_path / "global").exists()


def test_the_longest_interface_names_are_taken(start):
    s = start("-n" + "a" * 15 + ":" + "b" * 15)
    assert s.interfaces() == []


def test_the_netdev_becomes_the_p2p_device_of_its_interface_only(start):
    s = start("-nwlan0:p2p0")
    s.add("wlan0")
    assert s.interfaces() == ["p2p0", "wlan0"]
    # The hotspot interface gets no P2P device of its own
    s.add("ap0")
    assert s.interfaces() == ["ap0", "p2p0", "wlan0"]
    out = s.output()
    assert out.count(USE) == 1
    # p2p0 itself does not ask for a P2P device either (p2p-dev-p2p0, a driver call MediaTek's
    # driver does not know)
    assert "Failed to create P2P Device interface" not in out and "p2p-dev-" not in out
    # It goes with wlan0, and comes back with it
    s.remove("wlan0")
    assert s.interfaces() == ["ap0"]
    s.add("wlan0")
    assert s.interfaces() == ["ap0", "p2p0", "wlan0"]
    assert s.output().count(USE) == 2


def test_without_the_option_no_netdev_is_taken(start):
    s = start()
    s.add("wlan0")
    s.add("p2p0")
    assert s.interfaces() == ["p2p0", "wlan0"]
    s.remove("wlan0")
    # p2p0 was an interface of its own here, not wlan0's
    assert s.interfaces() == ["p2p0"]
    assert "as the P2P Device of" not in s.output()


def test_the_package_applies_the_patch():
    pkgbuild = (WPA / "PKGBUILD").read_text()
    (patch,) = WPA.glob("0011-*.patch")
    assert f"\t{patch.name}\n" in pkgbuild
