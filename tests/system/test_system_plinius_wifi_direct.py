# Wi-Fi Direct on the Plinius (plinius-device): wpa_supplicant runs P2P on p2p0, the MediaTek
# driver's own P2P interface, as the P2P device of wlan0 (-n, patch 0011 of
# pocketarch-wpa_supplicant) with the values of Android's p2p_supplicant_overlay.conf (-m), and
# NetworkManager manages what it makes for wlan0 (doc/hardware.md, Wi-Fi Direct). These tests keep
# the three files consistent with each other and with the packages they rely on; the option itself
# is tested on wpa_supplicant as built (daemons-hw/test_dhw_wpa_p2p_netdev.py).

import re
import shlex

from conftest import PKG
from system_helpers import left_alone, nm_unmanaged

DEVICE = PKG / "plinius-device"
WPA = PKG / "pocketarch-wpa_supplicant"
APPARMOR = PKG / "pocketarch-apparmor" / "plinius.wpa_supplicant"
BASE_NM = PKG / "pocketarch-base" / "50-plinius-nm.conf"
NM = DEVICE / "60-plinius-wifi-direct.conf"
DROPIN = DEVICE / "wpa_supplicant-wifi-direct.conf"
P2P0 = DEVICE / "wpa_supplicant-p2p0.conf"
UNIT = "wpa_supplicant/systemd/wpa_supplicant.service.in"


def settings(path):
    """The key=value lines of a wpa_supplicant configuration file, comments left out"""
    pairs = [line.split("=", 1) for line in path.read_text().splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    assert all(len(pair) == 2 for pair in pairs), pairs
    names = [name for name, _ in pairs]
    assert len(names) == len(set(names)), names
    return dict(pairs)


def added_lines(patches, path, prefix):
    """The lines starting with prefix that the patches add to path, in the order they apply"""
    found = []
    for patch in patches:
        current = None
        for line in patch.read_text().splitlines():
            if line.startswith("+++ "):
                current = line[4:].removeprefix("b/")
            elif current == path and line.startswith("+" + prefix):
                found.append(line[1:])
    return found


def test_networkmanager_manages_wifi_direct_through_wlan0():
    specs = nm_unmanaged(BASE_NM, NM)
    # The P2P device NetworkManager makes for wlan0 searches; a group gets an interface named
    # after p2p0, where wpa_supplicant runs P2P (p2p-p2p0-0, p2p-p2p0-1, ...)
    for interface in ("wlan0", "ap0", "p2p-dev-wlan0", "p2p-p2p0-0", "p2p-p2p0-1"):
        assert not left_alone(specs, interface), interface
    # p2p0 is wpa_supplicant's, as wlan0's P2P device; ap0 does no P2P (-n)
    for interface in ("usb0", "p2p0", "p2p-dev-ap0"):
        assert left_alone(specs, interface), interface
    # -= takes an entry out only as the base file spells it
    assert "interface-name:p2p*" in nm_unmanaged(BASE_NM)
    # Both lie in the same directory, where NetworkManager reads them in name order
    assert sorted([NM.name, BASE_NM.name]) == [BASE_NM.name, NM.name]
    assert ('install -Dm644 60-plinius-wifi-direct.conf -t "$pkgdir/usr/lib/NetworkManager/conf.d"'
            in (DEVICE / "PKGBUILD").read_text())


def test_wpa_supplicant_keeps_its_command_line_and_gets_p2p0_for_wlan0():
    patches = sorted(WPA.glob("0*.patch"))
    # The command line of the unit as the package's patches leave it
    (base,) = added_lines(patches, UNIT, "ExecStart=")[-1:]
    base = shlex.split(base.removeprefix("ExecStart=").replace("@BINDIR@", "/usr/bin"))
    lines = DROPIN.read_text().splitlines()
    assert "[Service]" in lines
    starts = [line.removeprefix("ExecStart=") for line in lines if line.startswith("ExecStart=")]
    # The first one empties the unit's list, so only the drop-in's command runs
    assert starts[0] == "" and len(starts) == 2
    command = shlex.split(starts[1])
    assert command[:len(base)] == base
    assert command[len(base):] == ["-m", "/usr/lib/plinius/wpa_supplicant-p2p0.conf",
                                   "-n", "wlan0:p2p0"]
    pkgbuild = (DEVICE / "PKGBUILD").read_text()
    # -m names the file where the package puts it
    assert 'install -Dm644 wpa_supplicant-p2p0.conf -t "$pkgdir/usr/lib/plinius"' in pkgbuild
    assert ('"$pkgdir/usr/lib/systemd/system/wpa_supplicant.service.d/60-plinius-wifi-direct.conf"'
            in pkgbuild)
    # NetworkManager starts wpa_supplicant over D-Bus, which hands that to this unit
    assert "SystemdService=wpa_supplicant.service" in \
        (WPA / "0004-Tweak-D-Bus-systemd-service-activation-configuration.patch").read_text()


def test_the_sandbox_lets_wpa_supplicant_read_the_p2p0_file():
    sandbox = WPA / "10-plinius-sandbox.conf"
    # The sandbox drop-in comes first and leaves the command line alone
    assert sorted([sandbox.name, "60-plinius-wifi-direct.conf"])[0] == sandbox.name
    rules = [line for line in sandbox.read_text().splitlines() if not line.startswith("#")]
    assert not [line for line in rules if line.startswith("ExecStart")]
    # /usr stays readable: nothing in the sandbox hides it
    assert "ProtectSystem=strict" in rules
    assert not [line for line in rules if line.startswith(
        ("InaccessiblePaths=", "TemporaryFileSystem=", "RootDirectory=", "RootImage="))]
    # AppArmor: the base abstraction reads /usr/lib/** (the profile has no rule of its own)
    assert "include <abstractions/base>" in APPARMOR.read_text()


def test_p2p0_takes_androids_values_but_not_its_wake_setting():
    values = settings(P2P0)
    assert values == {
        # A group gets an interface of its own, as on Android: the nl80211 driver makes one only
        # with use_p2p_group_interface=1 (P2P_CONCURRENT)
        "p2p_no_group_iface": "0",
        "driver_param": "use_p2p_group_interface=1",
        "p2p_search_delay": "50",
        "p2p_go_he": "1",
        "bss_expiration_scan_count": "1",
    }
    # The driver has one wake setting for the whole chip: the one NetworkManager sets on wlan0
    assert "wowlan_triggers" not in values
    assert re.search(r"^wifi\.wake-on-wlan=2$", BASE_NM.read_text(), re.M)


def test_the_device_package_needs_the_wpa_supplicant_with_the_option():
    def parts(epoch, pkgver, pkgrel):
        return int(epoch), tuple(map(int, pkgver.split("."))), int(pkgrel)

    pkgbuild = (DEVICE / "PKGBUILD").read_text()
    (needed,) = re.findall(r"'pocketarch-wpa_supplicant>=([^']+)'", pkgbuild)
    needed = parts(*re.fullmatch(r"(\d+):([\d.]+)-(\d+)", needed).groups())
    wpa = (WPA / "PKGBUILD").read_text()
    current = parts(*(re.search(rf"^{name}=(\S+)$", wpa, re.M).group(1)
                      for name in ("epoch", "pkgver", "pkgrel")))
    # 2:2.12.2-8 brought -n in: an older one would not start wpa_supplicant, and the tree's
    # version must still meet the dependency
    assert parts(2, "2.12.2", 8) <= needed <= current
    (patch,) = WPA.glob("0011-*.patch")
    assert patch.name in wpa
    assert "-n<ifname>:<P2P Device netdev>" in patch.read_text()
