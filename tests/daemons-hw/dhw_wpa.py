# Builds wpa_supplicant of pocketarch-wpa_supplicant for the host and runs it, for the tests of its
# patches (test_dhw_wpa_p2p_*.py).
#
# The prepared tree (source cache, our patches) is built with a small configuration: the "none"
# driver instead of nl80211 (the host lacks libnl), or a driver of the test in its place. It is
# built once per change of the package, into build/test-cache/<variant>/<key>. A run gets a global
# control socket in the directory of the test; no interface of the host is touched.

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

needs_sources = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")


def _key(config, driver):
    h = hashlib.sha256(f"{BUILD_STEPS}\0{config}".encode())
    if driver:
        h.update(driver.read_bytes())
    for path in sorted(WPA.iterdir()):
        if path.is_file():
            h.update(path.name.encode() + b"\0" + path.read_bytes())
    return h.hexdigest()[:16]


def build(tmp_path_factory, variant="wpa_supplicant", config=CONFIG, driver=None,
          libraries=("libssl", "libcrypto")):
    """The program; driver: a C file that takes the place of the "none" driver"""
    for tool in ("make", "cc", "pkg-config"):
        if shutil.which(tool) is None:
            pytest.skip(f"no {tool}")
    for library in libraries:
        if subprocess.run(["pkg-config", "--exists", library]).returncode:
            pytest.skip(f"missing on the host: {library}")
    cache = REPO / "build" / "test-cache" / variant
    built = cache / _key(config, driver) / "wpa_supplicant"
    cache.mkdir(parents=True, exist_ok=True)
    with open(cache / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if built.exists():
            return built
        # Only the newest build is kept
        for old in cache.iterdir():
            if old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
        work = tmp_path_factory.mktemp("wpa-build")
        try:
            r = run_prepare(WPA.name, work)
        except Unavailable as e:
            pytest.skip(str(e))
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        hostap = work / "src" / "hostap"
        tree = hostap / "wpa_supplicant"
        (tree / ".config").write_text(config)
        if driver:
            shutil.copyfile(driver, hostap / "src" / "drivers" / "driver_none.c")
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

    def __init__(self, program, d, *args, env=None):
        self.d = d
        self.log = open(d / "log", "w")
        self.proc = subprocess.Popen(
            [str(program), "-g", str(d / "global"), "-O", str(d / "run"), "-dd", *args],
            stdout=self.log, stderr=subprocess.STDOUT,
            env={"PATH": "/usr/bin:/bin", **(env or {})})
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
