# pocketarch-wpa_supplicant patch 0011: -n<ifname>:<netdev> makes an existing netdev the P2P
# Device of one interface, as the Plinius needs for p2p0, the P2P interface of MediaTek's driver
# (doc/hardware.md, Wi-Fi Direct).
#
# wpa_supplicant is built for the host with the "none" driver (dhw_wpa.py) and told over its global
# control socket which interfaces to add and remove, as NetworkManager does over D-Bus. What this
# cannot show is that P2P then runs on the netdev only: that driver offers no P2P at all.

import subprocess

import pytest

from dhw_wpa import WPA, Supplicant, build, needs_sources

USE = "P2P: Use p2p0 as the P2P Device of wlan0"

pytestmark = needs_sources


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    return build(tmp_path_factory)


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
