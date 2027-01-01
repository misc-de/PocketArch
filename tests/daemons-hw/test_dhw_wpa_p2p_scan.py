# pocketarch-wpa_supplicant patches 0012 to 0014, for phones where P2P runs on wlan0 (Motorola Edge
# 50 Ultra). Without 0012 or 0013 a Miracast receiver was never asked to connect.
#
# 0012: a Wi-Fi scan requested while a P2P scan is running no longer takes over its results. The
# P2P scan never ended for wpa_supplicant then: no scan and no P2P frame got its turn anymore.
# 0013: P2P follows an address change of wlan0. NetworkManager gives it a random address until it
# connects; P2P kept that one, and the kernel refused its frames.
# 0014: a scan that the firmware cut short does not end the search for the group that the receiver
# has opened. Nothing else asked for the next scan, and the connection failed after 15 seconds.
#
# wpa_supplicant runs with a driver of the test (c/wpa_p2p_scan_driver.c), whose scans end when the
# test says so, on a bus of the test. The scan comes as NetworkManager requests it (D-Bus Scan,
# active, AllowRoam=false) or over the control interface (SCAN TYPE=ONLY).

import time
from pathlib import Path

import pytest

from dhw_daemon_bus import PrivateBus
from dhw_wpa import CONFIG, WPA, Supplicant, build, needs_sources

NAME = "fi.w1.wpa_supplicant1"
ROOT = "/fi/w1/wpa_supplicant1"
PEER = "02:00:00:00:00:02"
GO_NEG_REQUEST = f"FAKE: P2P frame 0 to {PEER} on 2462 MHz"

pytestmark = needs_sources


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    return build(tmp_path_factory, "wpa_supplicant-p2p-scan",
                 CONFIG + "CONFIG_CTRL_IFACE_DBUS_NEW=y\n",
                 Path(__file__).parent / "c" / "wpa_p2p_scan_driver.c",
                 ("libssl", "libcrypto", "dbus-1"))


class Phone(Supplicant):
    """wpa_supplicant on a bus of its own, with wlan0"""

    def __init__(self, program, d, bus):
        super().__init__(program, d, "-u", env={"DBUS_SYSTEM_BUS_ADDRESS": bus.address,
                                                "FAKE_DRIVER_DIR": str(d)})
        self.bus = bus
        bus.wait_name(NAME)
        self.add("wlan0")

    def wlan0(self, command):
        return self.ask(f"IFNAME=wlan0 {command}")

    def wait_log(self, text, count=1):
        end = time.monotonic() + 10
        while self.output().count(text) < count:
            assert time.monotonic() < end, f"never logged: {text}\n{self.output()[-6000:]}"
            time.sleep(0.01)

    def finish_scan(self, number):
        (self.d / "finish").touch()
        self.wait_log(f"FAKE: scan {number} finished")

    def started(self):
        """Types of the radio works in progress"""
        return [line.split("@")[0] for line in self.wlan0("RADIO_WORK show").splitlines()
                if line.split(":")[2] == "1"]


@pytest.fixture
def phone(program, tmp_path):
    bus = PrivateBus(tmp_path)
    p = Phone(program, tmp_path, bus)
    yield p
    p.stop()
    bus.close()


def dbus_scan(phone):
    from gi.repository import GLib
    (path,) = phone.bus.call(NAME, ROOT, NAME, "GetInterface", GLib.Variant("(s)", ("wlan0",)), "(o)")
    args = {"Type": GLib.Variant("s", "active"), "AllowRoam": GLib.Variant("b", False)}
    phone.bus.call(NAME, path, f"{NAME}.Interface", "Scan", GLib.Variant("(a{sv})", (args,)))


def control_scan(phone):
    assert phone.wlan0("SCAN TYPE=ONLY") == "OK\n"


@pytest.mark.parametrize("scan", [dbus_scan, control_scan])
@pytest.mark.parametrize("results", [True, False])
def test_a_scan_during_a_p2p_scan_leaves_the_radio_free(phone, scan, results):
    assert phone.wlan0("P2P_FIND 60") == "OK\n"
    phone.wait_log("FAKE: scan 1 started")
    assert phone.started() == ["p2p-scan"]
    if not results:
        (phone.d / "no-results").touch()
    scan(phone)
    phone.finish_scan(1)
    # The requested scan has its turn next
    phone.wait_log("FAKE: scan 2 started")
    assert phone.started() == ["scan"]
    (phone.d / "no-results").unlink(missing_ok=True)
    phone.finish_scan(2)
    # Its results are its own: nothing but a list (no roaming)
    phone.wait_log("Scan-only results received")
    assert phone.output().count("Scan-only results received") == 1
    # The P2P search goes on
    phone.wait_log("FAKE: scan 3 started")
    assert phone.started() == ["p2p-scan"]
    phone.finish_scan(3)
    phone.wait_log("P2P: Scan results received (1 BSS)", 2 if results else 1)
    assert "Reject scan trigger" not in phone.output()


def test_the_receiver_is_asked_to_connect_after_such_a_scan(phone):
    phone.wlan0("P2P_FIND 60")
    phone.wait_log("FAKE: scan 1 started")
    dbus_scan(phone)
    phone.finish_scan(1)
    phone.wait_log(f"P2P-DEVICE-FOUND {PEER}")
    phone.wait_log("FAKE: scan 2 started")
    phone.finish_scan(2)
    assert phone.wlan0(f"P2P_CONNECT {PEER} pbc") == "OK\n"
    (phone.d / "finish").touch()         # a P2P scan that may just have begun
    phone.wait_log(GO_NEG_REQUEST)


def test_a_stopped_search_ends_with_the_scan_it_was_in(phone):
    phone.wlan0("P2P_FIND 60")
    phone.wait_log("FAKE: scan 1 started")
    dbus_scan(phone)
    assert phone.wlan0("P2P_STOP_FIND") == "OK\n"
    phone.finish_scan(1)
    phone.wait_log("FAKE: scan 2 started")
    phone.finish_scan(2)
    phone.wait_log("Scan-only results received")
    assert phone.wlan0("RADIO_WORK show") == ""
    assert phone.wlan0("P2P_FIND 60") == "OK\n"
    phone.wait_log("FAKE: scan 3 started")


def test_without_another_scan_the_search_works_as_before(phone):
    phone.wlan0("P2P_FIND 60")
    for number in (1, 2, 3):
        phone.wait_log(f"FAKE: scan {number} started")
        phone.finish_scan(number)
    phone.wait_log("P2P: Scan results received (1 BSS)", 3)
    assert "Another scan was requested" not in phone.output()


@pytest.mark.parametrize("change", ["address", "address-down"])
def test_p2p_sends_from_the_new_address_of_the_interface(phone, change):
    assert "p2p_device_address=02:00:00:00:00:01\n" in phone.wlan0("STATUS")
    (phone.d / change).touch()
    phone.wait_log("FAKE: new address")
    status = phone.wlan0("STATUS")
    assert "\naddress=02:00:00:00:00:03\n" in status
    assert "p2p_device_address=02:00:00:00:00:03\n" in status
    phone.wlan0("P2P_FIND 60")
    phone.wait_log("FAKE: scan 1 started")
    phone.finish_scan(1)
    phone.wait_log(f"P2P-DEVICE-FOUND {PEER}")
    assert phone.wlan0(f"P2P_CONNECT {PEER} pbc") == "OK\n"
    (phone.d / "finish").touch()
    phone.wait_log(GO_NEG_REQUEST)
    assert "refused" not in phone.output()


def join_group(phone):
    """Looks for the group DIRECT-tv, as after the negotiation with its owner"""
    assert phone.wlan0("SET p2p_no_group_iface 1") == "OK\n"
    assert phone.wlan0("ADD_NETWORK") == "0\n"
    for name, value in (("ssid", '"DIRECT-tv"'), ("psk", '"01234567"'), ("bssid", PEER),
                        ("disabled", "2")):
        assert phone.wlan0(f"SET_NETWORK 0 {name} {value}") == "OK\n"
    assert phone.wlan0("P2P_GROUP_ADD persistent=0") == "OK\n", phone.output()[-3000:]


def test_the_search_for_a_group_goes_on_after_an_aborted_scan(phone):
    (phone.d / "aborted").touch()
    join_group(phone)
    for number in (1, 2, 3):
        phone.wait_log(f"FAKE: scan {number} started")
        assert phone.started() == ["scan"]
        phone.finish_scan(number)
    phone.wait_log("FAKE: scan 4 started")


@pytest.mark.parametrize("aborted", [True, False])
def test_a_group_found_is_joined(phone, aborted):
    if aborted:
        (phone.d / "aborted").touch()
    join_group(phone)
    phone.wait_log("FAKE: scan 1 started")
    (phone.d / "group").touch()          # opened only now: not among the results known before
    phone.finish_scan(1)
    phone.wait_log(f"Trying to associate with {PEER} (SSID='DIRECT-tv'")


def test_an_aborted_scan_for_any_other_network_is_not_used(phone):
    (phone.d / "aborted").touch()
    (phone.d / "group").touch()
    phone.wlan0("ADD_NETWORK")
    phone.wlan0('SET_NETWORK 0 ssid "DIRECT-tv"')
    phone.wlan0('SET_NETWORK 0 psk "01234567"')
    assert phone.wlan0("SELECT_NETWORK 0") == "OK\n"
    phone.wait_log("FAKE: scan 1 started")
    phone.finish_scan(1)
    phone.wait_log("do not use the incomplete scan results")
    assert phone.wlan0("RADIO_WORK show") == ""
    assert "Trying to associate" not in phone.output()


@pytest.mark.parametrize("number", ["0012", "0013", "0014"])
def test_the_package_applies_the_patch(number):
    pkgbuild = (WPA / "PKGBUILD").read_text()
    (patch,) = WPA.glob(f"{number}-*.patch")
    assert f"\t{patch.name}\n" in pkgbuild
