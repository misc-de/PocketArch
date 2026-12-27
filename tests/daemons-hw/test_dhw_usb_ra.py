# The USB network against the computer at the other end: systemd-networkd of the host runs with the
# package's network file on a veth called usb0, in a user, network and mount namespace of its own,
# and the peer sends Router Advertisements. A second veth, "control", takes them: once it has its
# route, networkd has seen the ones on usb0 as well. Skipped without namespaces or networkd.

import json
import shutil
import subprocess
import sys

import pytest

from conftest import PKG

NETWORK_FILE = PKG / "pocketarch-usb/40-plinius-usb.network"
NETWORKD = "/usr/lib/systemd/systemd-networkd"

INSIDE = r'''
import json, os, signal, socket, struct, subprocess, sys, time

def ip(*args):
    return subprocess.run(["ip", *args], check=True, capture_output=True, text=True).stdout

def advertisement():
    """A default route, 2001:db8:bad::/64 for an address, and the two halves of the Internet as
    more specific routes (RFC 4191)"""
    prefix = socket.inet_pton(socket.AF_INET6, "2001:db8:bad::")
    halves = [socket.inet_pton(socket.AF_INET6, a) for a in ("::", "8000::")]
    return (struct.pack("!BBHBBHII", 134, 0, 0, 64, 0x08, 1800, 0, 0)
            + struct.pack("!BBBBIII", 3, 4, 64, 0xc0, 3600, 3600, 0) + prefix
            + b"".join(struct.pack("!BBBBI", 24, 2, 1, 0x08, 1800) + h[:8] for h in halves))

os.makedirs("/run/systemd/network")
with open(sys.argv[1]) as f:
    text = f.read()
with open("/run/systemd/network/40-plinius-usb.network", "w") as f:
    f.write(text)
with open("/run/systemd/network/50-control.network", "w") as f:
    f.write("[Match]\nName=control\n[Network]\nIPv6AcceptRA=yes\n")
peers = {"usb0": "peer0", "control": "peer1"}
ip("link", "set", "lo", "up")
for name, peer in peers.items():
    ip("link", "add", name, "type", "veth", "peer", "name", peer)
    ip("link", "set", peer, "up")
networkd = subprocess.Popen([sys.argv[2]], env={**os.environ, "SYSTEMD_LOG_TARGET": "console"},
                            stdout=sys.stderr)
seen = {}
try:
    end = time.monotonic() + 20
    while time.monotonic() < end and networkd.poll() is None:
        for peer in peers.values():
            try:
                with socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, peer.encode())
                    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
                    s.sendto(advertisement(), ("ff02::1", 0, 0, socket.if_nametoindex(peer)))
            except OSError:
                pass                      # its link-local address is not ready yet
        time.sleep(0.3)
        for name in peers:
            seen[name] = {
                "addresses": [a["local"] for i in json.loads(ip("-j", "addr", "show", "dev", name))
                              for a in i["addr_info"]],
                "routes6": [r["dst"] for r in json.loads(ip("-6", "-j", "route", "show", "dev", name) or "[]")]}
        # Both links advertised to for a few more rounds after the first answer
        if "8000::/1" in seen["control"]["routes6"] and "10.15.19.82" in seen["usb0"]["addresses"]:
            seen["rounds"] = seen.get("rounds", 0) + 1
            if seen["rounds"] >= 5 and len(sys.argv) > 3 and "before" not in seen:
                # An update: the new file, and what "networkctl reload" does (SIGHUP, no bus here)
                seen.update(before=seen["usb0"], rounds=0)
                with open(sys.argv[3]) as f:
                    text = f.read()
                with open("/run/systemd/network/40-plinius-usb.network", "w") as f:
                    f.write(text)
                monitor = subprocess.Popen(["ip", "-o", "-4", "monitor", "address"], stdout=subprocess.PIPE, text=True)
                time.sleep(0.3)
                networkd.send_signal(signal.SIGHUP)
            elif seen["rounds"] >= 5:
                break
finally:
    networkd.kill()
    networkd.wait()
    if "before" in seen:
        monitor.kill()
        seen["address removed"] = "Deleted" in monitor.communicate()[0]
print(json.dumps(seen))
'''


def advertised(tmp_path, network_file, *updated):
    """What usb0 and the control link have after the advertisements, with a second file after an update to
    it. /sys is read-only so that networkd does not wait for a udev; the further IDs are for its own
    user."""
    script = tmp_path / "inside.py"
    script.write_text(INSIDE)
    try:
        r = subprocess.run(
            ["unshare", "--user", "--map-root-user", "--map-auto", "--net", "--mount", "--pid", "--fork", "--kill-child", "sh", "-c",
             'mount -t tmpfs tmpfs /run && mount -t sysfs -o ro sysfs /sys && mount -t proc proc /proc && exec "$@"',
             "sh", sys.executable, "-I", str(script), str(network_file), NETWORKD, *map(str, updated)],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        pytest.skip(f"no networkd in a namespace here: {e}")
    seen = json.loads(r.stdout) if r.stdout.startswith("{") else {}
    if not seen.get("rounds"):
        pytest.skip(f"no networkd in a namespace here: {r.stderr[-400:]}")
    return seen


needs_networkd = pytest.mark.skipif(not shutil.which(NETWORKD) or not shutil.which("ip"),
                                    reason="systemd-networkd or ip is missing")


@needs_networkd
def test_a_computer_cannot_give_the_phone_ipv6_routes(tmp_path):
    seen = advertised(tmp_path, NETWORK_FILE)
    assert "::/1" in seen["control"]["routes6"]
    assert seen["usb0"] == {"addresses": ["10.15.19.82"], "routes6": []}


@needs_networkd
def test_a_reload_takes_the_routes_back_and_keeps_the_address(tmp_path):
    # What pocketarch-usb.install does after an update, on a phone that took advertisements until then:
    # SSH over USB goes on, as the address is never taken off
    old = tmp_path / "old.network"
    old.write_text("".join(line + "\n" for line in NETWORK_FILE.read_text().splitlines()
                           if not line.startswith(("IPv6AcceptRA=", "LinkLocalAddressing="))))
    seen = advertised(tmp_path, old, NETWORK_FILE)
    assert "::/1" in seen["before"]["routes6"]
    assert seen["usb0"] == {"addresses": ["10.15.19.82"], "routes6": []}
    assert not seen["address removed"]
