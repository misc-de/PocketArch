# mt6878-wlan-sar: which stage of the manufacturer's table the Wi-Fi driver gets, from the sensors at
# the antennas, calls, mobile data and the country. The daemon's real main runs on a private bus; the
# Wi-Fi driver, the sensors' ioctl and netlink are faked in the harness, the sensors are FIFOs.

import errno
import os
import signal
import socket
import struct
import subprocess
import time

import pytest

from dhw_daemon_bus import Daemon, FakeService, PrivateBus, poll, sanitized_env
from dhw_harness import PKG, build_harness, sandboxed_source

DIR = PKG / "mt6878-wlan-sar"
SRC = DIR / "mt6878-wlan-sar.c"

HARNESS = r"""
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static int fake_ioctl(int fd, unsigned long request, void *arg);

/* Netlink is a datagram socket of the test; the socket the driver is told over stays a real one */
static int fake_socket(int domain, int type, int protocol)
{
	if (domain != AF_NETLINK)
		return socket(domain, type, protocol);
	if (getenv("NO_NETLINK")) {
		errno = EPERM;
		return -1;
	}
	return socket(AF_UNIX, SOCK_DGRAM | (type & (SOCK_CLOEXEC | SOCK_NONBLOCK)), 0);
}

static int fake_bind(int fd, const struct sockaddr *addr, socklen_t len)
{
	struct sockaddr_un un = {.sun_family = AF_UNIX};
	strncpy(un.sun_path, getenv("NETLINK"), sizeof(un.sun_path) - 1);
	return bind(fd, (struct sockaddr *)&un, sizeof(un));
}

static ssize_t fake_recv(int fd, void *buf, size_t len, int flags)
{
	ssize_t n = recv(fd, buf, len, flags);
	if (n == 4 && !memcmp(buf, "LOST", 4)) {
		errno = ENOBUFS;
		return -1;
	}
	return n;
}

#define ioctl(fd, request, arg) fake_ioctl(fd, request, arg)
#define socket fake_socket
#define bind(fd, addr, len) fake_bind(fd, addr, len)
#define recv fake_recv
#define main real_main
#include "mt6878-wlan-sar.c"
#undef main
#undef ioctl

static int file_int(const char *name, int fallback)
{
	g_autofree char *path = g_build_filename(getenv("STATE"), name, NULL);
	g_autofree char *text = NULL;
	return g_file_get_contents(path, &text, NULL, NULL) ? atoi(text) : fallback;
}

static int fake_ioctl(int fd, unsigned long request, void *arg)
{
	if (request == EVIOCGABS(ABS_DISTANCE)) {
		char link[64], target[512] = "";
		snprintf(link, sizeof(link), "/proc/self/fd/%d", fd);
		(void)!readlink(link, target, sizeof(target) - 1);
		g_autofree char *name = g_strconcat(strrchr(target, '/') + 1, ".value", NULL);
		((struct input_absinfo *)arg)->value = file_int(name, 0);
		return 0;
	}
	struct iwreq *r = arg;
	g_assert_cmpuint(request, ==, 0x8BEB);
	g_assert_cmpuint(r->u.data.flags, ==, 40);
	int error = file_int("error", 0);
	g_autofree char *line = g_strdup_printf("%s %.*s%s\n", r->ifr_name, (int)r->u.data.length,
						(char *)r->u.data.pointer, error ? " refused" : "");
	g_autofree char *log = g_build_filename(getenv("STATE"), "driver", NULL);
	int out = open(log, O_WRONLY | O_APPEND | O_CREAT, 0600);
	(void)!write(out, line, strlen(line));
	close(out);
	errno = error;
	return error ? -1 : 0;
}

int main(int argc, char **argv)
{
	return real_main(argc, argv);
}
"""

# Motorola's values of 2.4 GHz and the four 5 GHz bands (txpowerctrl.cfg of the Edge 50 Neo)
LEVELS = {
    1: (37, 35, 35, 34, 35), 3: (37, 31, 31, 30, 30), 5: (19, 13, 13, 12, 12), 7: (44, 44, 44, 44, 44),
    9: (37, 31, 31, 30, 35), 11: (23, 19, 19, 18, 23), 13: (37, 31, 31, 30, 30), 15: (19, 13, 12, 12, 12),
    51: (37, 34, 35, 34, 35), 53: (44, 34, 35, 32, 33), 55: (30, 25, 25, 22, 23), 57: (26, 23, 44, 44, 14),
    59: (29, 28, 28, 25, 26), 61: (19, 19, 19, 16, 17), 63: (34, 28, 28, 25, 26), 65: (25, 18, 18, 15, 16),
}
BODY, HAND = "event6", "event9"
NM, NM_PATH = "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager"
VOICE, VOICE_PATH = "org.plinius.WifiCalling", "/org/plinius/WifiCalling"
PROPERTIES = "org.freedesktop.DBus.Properties"
PROPERTIES_XML = f"""<node><interface name='{PROPERTIES}'><method name='Get'>
  <arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='v' direction='out'/>
</method></interface></node>"""
UP, LOWER_UP = 0x1, 0x10000


def table(levels=LEVELS, eol="\r\n"):
    lines = ["# a comment", "", "CEScenario;1;2;1;[2G4,HE,21,21]"]
    for n, (g2, *g5) in levels.items():
        bands = "".join(f"[5GBAND{i},{v}]" for i, v in enumerate(g5, 1))
        lines.append(f"MySAR;{n};2;1;[2G4,{g2}]{bands}[6GBAND1,44]<ALL_T,0,0>")
    return eol.join(lines) + eol


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    d = tmp_path_factory.mktemp("wlansar")
    sandboxed_source(SRC, d, [
        ("/etc/mt6878-wlan-sar.conf", d / "default.conf"),
        ("/sys/class/input", d / "input"),
        ("/sys/class/sensors", d / "sensors"),
        ("/dev/input", d / "dev"),
    ])
    return d, build_harness(d, "wlansar", HARNESS, pkgs=("gio-unix-2.0",), fakes=False)


class Phone:
    def __init__(self, root, exe, tmp):
        self.root, self.exe, self.tmp = root, exe, tmp
        self.services, self.daemon, self.fds = [], None, {}
        self.bus = PrivateBus(tmp)
        self.table = tmp / "txpowerctrl.cfg"
        self.table.write_text(table())
        self.conf = tmp / "sar.conf"
        self.conf.write_text((DIR / "mt6878-wlan-sar.conf").read_text().replace(
            "/android/vendor/firmware/txpowerctrl.cfg", str(self.table)).replace(
            "RaiseDelayMs=1000", "RaiseDelayMs=150"))
        self.netlink = tmp / "nl"
        for name in ("input", "sensors", "dev"):
            subprocess.run(["rm", "-rf", root / name], check=True)
            (root / name).mkdir()
        self.add_input("event2", "dt-gesture")
        self.add_input("mouse0", "Moto CapSense Ch0")
        self.add_sensor(BODY, "Moto CapSense Ch0")
        self.add_sensor(HAND, "Moto CapSense Ch3")

    def add_input(self, event, name):
        d = self.root / "input" / event / "device"
        d.mkdir(parents=True)
        (d / "name").write_text(name + "\n")

    def add_sensor(self, event, name, value=0):
        self.add_input(event, name)
        os.mkfifo(self.root / "dev" / event)
        self.fds[event] = os.open(self.root / "dev" / event, os.O_RDWR)
        (self.tmp / f"{event}.value").write_text(str(value))
        (self.root / "sensors" / name).mkdir()
        (self.root / "sensors" / name / "enable").write_text("0")

    def enabled(self, name):
        return (self.root / "sensors" / name / "enable").read_text()

    def env(self, **extra):
        return sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=self.bus.address, STATE=self.tmp, NETLINK=self.netlink,
                             G_MESSAGES_DEBUG="all", **extra)

    def run(self, *args, **extra):
        return subprocess.run([self.exe, "-c", self.conf, *args], env=self.env(**extra), capture_output=True,
                              text=True, timeout=60)

    def start(self):
        self.daemon = Daemon([self.exe, "-c", self.conf], self.env())
        return self

    def serve(self, name, path, xml, methods):
        self.services.append(FakeService(self.bus, name, path, xml, methods))
        return self.services[-1]

    def told(self):
        """The stages the driver was told"""
        log = self.tmp / "driver"
        lines = log.read_text().splitlines() if log.exists() else []
        assert all(line.startswith("wlan0 set_pwr_ctrl MySAR ") for line in lines)
        return [line.split(" ", 3)[3] for line in lines]

    def wait(self, stage):
        poll(lambda: self.told()[-1:] == [str(stage)], what=f"stage {stage} (told {self.told()})")

    def touch(self, event, value, code=25):
        os.write(self.fds[event], struct.pack("qqHHi", 0, 0, 3, code, value) + struct.pack("qqHHi", 0, 0, 0, 0, 0))

    def link(self, flags, name="wlan0", kind=16):
        attr = struct.pack("HH", 4 + len(name) + 1, 3) + name.encode() + b"\0"
        attr += b"\0" * (-len(attr) % 4)
        body = struct.pack("BxHiII", 0, 1, 7, flags, 0) + attr
        self.raw(struct.pack("IHHII", 16 + len(body), kind, 0, 0, 0) + body)

    def raw(self, data):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(data, str(self.netlink))

    def close(self):
        if self.daemon:
            code, err, _ = self.daemon.stop()
            assert code in (0, 1), err
        for s in self.services:
            s.close()
        for fd in self.fds.values():
            os.close(fd)
        self.bus.close()


@pytest.fixture
def phone(exe, tmp_path):
    p = Phone(*exe, tmp_path)
    yield p
    p.close()


def variant(kind, value):
    from gi.repository import GLib
    return GLib.Variant(kind, value)


def network_manager(phone, kind):
    return phone.serve(NM, NM_PATH, PROPERTIES_XML, {"Get": lambda p: variant("(v)", (variant("s", kind),))})


def connection(service, kind):
    service.emit(NM_PATH, PROPERTIES, "PropertiesChanged",
                 variant("(sa{sv}as)", (NM, {"PrimaryConnectionType": variant("s", kind)}, [])))


OFONO_XML = {
    "/": """<node><interface name='org.ofono.Manager'><method name='GetModems'>
        <arg type='a(oa{sv})' direction='out'/></method></interface></node>""",
    "/ril_0": """<node><interface name='org.ofono.VoiceCallManager'><method name='GetCalls'>
        <arg type='a(oa{sv})' direction='out'/></method></interface></node>""",
}


class Ofono:
    """oFono with one modem: FakeService takes one interface, the other two are registered here"""

    def __init__(self, phone, calls=(), mcc=None):
        from gi.repository import Gio
        ready = []
        self.service = phone.serve("org.example.Ofono", "/", OFONO_XML["/"], {
            "GetModems": lambda p: variant("(a(oa{sv}))", ([("/ril_0", {})],))})
        net_xml = """<node><interface name='org.ofono.NetworkRegistration'><method name='GetProperties'>
            <arg type='a{sv}' direction='out'/></method></interface></node>"""
        answers = {"GetCalls": variant("(a(oa{sv}))", ([(c, {}) for c in calls],)),
                   "GetProperties": variant("(a{sv})", ({"MobileCountryCode": variant("s", mcc)} if mcc else {},))}

        def add():
            for xml in (OFONO_XML["/ril_0"], net_xml):
                self.service.conn.register_object(
                    "/ril_0", Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0],
                    lambda conn, sender, obj, iface, method, params, inv: inv.return_value(answers[method]), None, None)
            # The name last, when everything answers
            self.service.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                        "RequestName", variant("(su)", ("org.ofono", 0)), None,
                                        Gio.DBusCallFlags.NONE, 5000, None)
            ready.append(True)
            return False

        self.service.ctx.invoke_full(0, add)
        poll(lambda: ready, what="oFono")

    def added(self, call):
        self.service.emit("/ril_0", "org.ofono.VoiceCallManager", "CallAdded", variant("(oa{sv})", (call, {})))

    def removed(self, call):
        self.service.emit("/ril_0", "org.ofono.VoiceCallManager", "CallRemoved", variant("(o)", (call,)))

    def property(self, name, value):
        self.service.emit("/ril_0", "org.ofono.NetworkRegistration", "PropertyChanged",
                          variant("(sv)", (name, value)))


# --- The configuration and the table ---------------------------------------------------------


def test_the_manufacturers_table_is_checked_before_anything_is_told(phone):
    # An unknown stage makes the driver drop the limit it had, without an error
    phone.table.write_text(table({n: v for n, v in LEVELS.items() if n != 65}))
    r = phone.run()
    assert r.returncode == 1 and "has no stage 65" in r.stderr
    phone.table.unlink()
    r = phone.run()
    assert r.returncode == 1 and "No stages of transmit power" in r.stderr
    assert phone.told() == []


@pytest.mark.parametrize("key", ["Interface", "Table", "BodySensor", "HandSensor", "FccCountries"])
def test_a_missing_setting_is_named(phone, key):
    phone.conf.write_text("\n".join(line for line in phone.conf.read_text().splitlines()
                                    if not line.startswith(key + "=")))
    r = phone.run()
    assert r.returncode == 1 and key in r.stderr


def test_no_configuration(phone):
    r = subprocess.run([phone.exe], env=phone.env(), capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "default.conf" in r.stderr


def test_one_stage_by_hand(phone):
    assert phone.run("--stage", "15").returncode == 0
    assert phone.run("--stage", "0").returncode == 0
    assert phone.told() == ["15", "0"]
    r = phone.run("--stage", "16")
    assert r.returncode == 2 and "has no stage 16" in r.stderr
    assert phone.run("--stage", "100").returncode == 2
    (phone.tmp / "error").write_text(str(errno.EFAULT))
    r = phone.run("--stage", "15")
    assert r.returncode == 1 and "refused stage 15" in r.stderr


def test_unknown_option(phone):
    assert phone.run("--nonsense").returncode == 2


def test_no_bus_no_netlink(phone):
    env = {**phone.env(), "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent/bus"}
    r = subprocess.run([phone.exe, "-c", phone.conf], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "No system bus" in r.stderr
    r = phone.run(NO_NETLINK=1)
    assert r.returncode == 1 and "Cannot watch the Wi-Fi interface" in r.stderr


# --- The sensors -----------------------------------------------------------------------------


def test_down_at_once_up_after_a_while(phone):
    phone.start().wait(0)
    # Until the sensors are on somebody counts as near
    assert phone.told()[0] == "13"
    assert phone.enabled("Moto CapSense Ch0") == phone.enabled("Moto CapSense Ch3") == "1"
    phone.touch(HAND, 1)
    phone.wait(3)
    count = len(phone.told())
    # A gap shorter than the delay changes nothing
    phone.touch(HAND, 0)
    phone.touch(HAND, 2)
    time.sleep(0.4)
    assert len(phone.told()) == count
    phone.touch(BODY, 2)
    phone.wait(13)
    phone.touch(HAND, 0)
    phone.touch(BODY, 0)
    phone.wait(0)


def test_other_events_are_no_distance(phone):
    phone.start().wait(0)
    count = len(phone.told())
    phone.touch(HAND, 1, code=24)
    time.sleep(0.3)
    assert len(phone.told()) == count


def test_a_sensor_that_was_on_is_not_switched_on_again(phone):
    # Switching on calibrates: the hand that is there would become the new free space
    (phone.root / "sensors" / "Moto CapSense Ch3" / "enable").write_text("1\n")
    (phone.tmp / f"{HAND}.value").write_text("2")
    phone.start().wait(3)
    assert phone.enabled("Moto CapSense Ch3") == "1\n"


def test_sensor_switched_off_by_android_counts_as_near_and_comes_back(phone):
    phone.start().wait(0)
    (phone.root / "sensors" / "Moto CapSense Ch0" / "enable").write_text("0")
    phone.touch(BODY, -1)
    phone.wait(13)
    phone.wait(0)
    assert phone.enabled("Moto CapSense Ch0") == "1"


def test_a_missing_sensor_counts_as_near(phone):
    (phone.root / "input" / BODY / "device" / "name").write_text("other\n")
    phone.start().wait(13)
    phone.daemon.wait_for("Moto CapSense Ch0 is not there")
    (phone.root / "input" / BODY / "device" / "name").write_text("Moto CapSense Ch0\n")
    phone.wait(0)


def test_a_sensor_that_does_not_switch_on_counts_as_near(phone):
    (phone.root / "sensors" / "Moto CapSense Ch0" / "enable").unlink()
    phone.start().wait(13)
    phone.daemon.wait_for("Moto CapSense Ch0 does not switch on")
    time.sleep(0.4)
    assert phone.told() == ["13"]
    (phone.root / "sensors" / "Moto CapSense Ch0" / "enable").write_text("0")
    phone.wait(0)


def test_a_sensor_that_goes_away(phone):
    phone.start().wait(0)
    os.close(phone.fds.pop(HAND))
    phone.daemon.wait_for("Moto CapSense Ch3 is gone")
    phone.wait(3)


# --- Calls, mobile data, country ---------------------------------------------------------------


def test_mobile_data(phone):
    nm = network_manager(phone, "gsm")
    # The Wi-Fi is a hotspot then: its stage goes before the hand's, but not before the body's
    phone.start().wait(7)
    count = len(phone.told())
    phone.touch(HAND, 2)
    time.sleep(0.4)
    assert len(phone.told()) == count
    phone.touch(BODY, 1)
    phone.wait(15)
    # Something else that changes says nothing about the connection
    nm.emit(NM_PATH, PROPERTIES, "PropertiesChanged", variant("(sa{sv}as)", (NM, {"State": variant("u", 70)}, [])))
    connection(nm, "802-11-wireless")
    phone.wait(13)
    connection(nm, "gsm")
    phone.wait(15)
    nm.close()
    phone.services.remove(nm)
    phone.wait(13)


def test_a_call_gets_the_lower_of_ear_and_hand(phone):
    phone.start().wait(0)
    ofono = Ofono(phone)
    ofono.added("/ril_0/voicecall01")
    phone.wait(11)
    phone.touch(HAND, 1)
    phone.wait(5)
    phone.touch(HAND, 0)
    phone.wait(11)
    ofono.added("/ril_0/voicecall02")
    ofono.removed("/ril_0/voicecall01")
    time.sleep(0.3)
    assert phone.told()[-1] == "11"
    ofono.removed("/ril_0/voicecall02")
    phone.wait(0)


def test_a_call_during_a_hotspot_is_at_the_ear(phone):
    network_manager(phone, "gsm")
    phone.start().wait(7)
    Ofono(phone).added("/ril_0/voicecall01")
    phone.wait(11)


def test_a_call_over_wifi_leaves_the_modem_silent(phone):
    access = ["wifi"]
    voice = phone.serve(VOICE, VOICE_PATH, PROPERTIES_XML, {"Get": lambda p: variant("(v)", (variant("s", access[0]),))})
    Ofono(phone, calls=["/ril_0/voicecall01"])
    phone.start().wait(9)
    voice.emit(VOICE_PATH, PROPERTIES, "PropertiesChanged",
               variant("(sa{sv}as)", ("org.plinius.WifiCalling1", {"Access": variant("s", "lte")}, [])))
    phone.wait(11)


def test_a_call_that_was_there_ends_with_ofono(phone):
    ofono = Ofono(phone, calls=["/ril_0/voicecall01"])
    phone.start().wait(11)
    ofono.service.close()
    phone.services.remove(ofono.service)
    phone.wait(0)


def test_countries_of_the_fcc(phone):
    nm = network_manager(phone, "802-11-wireless")
    ofono = Ofono(phone, mcc="310")
    phone.start().wait(0)
    phone.touch(BODY, 1)
    phone.wait(63)
    # There the stage at the head is the lower one, also in the hand
    ofono.added("/ril_0/voicecall01")
    phone.wait(61)
    ofono.removed("/ril_0/voicecall01")
    phone.wait(63)
    phone.touch(BODY, 0)
    phone.wait(0)
    # Mobile data: the Wi-Fi is a hotspot
    connection(nm, "gsm")
    phone.wait(57)
    # No network: the country stays. A property that is none of ours: nothing
    ofono.property("MobileCountryCode", variant("s", ""))
    ofono.property("Strength", variant("y", 50))
    ofono.property("MobileCountryCode", variant("s", "262"))
    phone.wait(7)
    assert "51" not in phone.told()


# --- The Wi-Fi driver ----------------------------------------------------------------------------


def test_the_stage_is_told_again_when_the_interface_comes_up(phone):
    phone.start().wait(0)
    count = len(phone.told())
    phone.link(UP, name="ap0")
    phone.link(UP, kind=20)
    phone.link(UP)
    poll(lambda: len(phone.told()) == count + 1, what="told after up")
    phone.link(UP)
    phone.link(UP | LOWER_UP)
    poll(lambda: len(phone.told()) == count + 2, what="told after the connection")
    phone.link(0, kind=17)
    phone.link(UP)
    poll(lambda: len(phone.told()) == count + 3, what="told after the interface came back")
    phone.raw(b"LOST")
    poll(lambda: len(phone.told()) == count + 4, what="told after lost messages")
    phone.daemon.proc.send_signal(signal.SIGUSR1)
    poll(lambda: len(phone.told()) == count + 5, what="told after SIGUSR1")
    assert set(phone.told()[count:]) == {"0"}


def test_a_refusal_is_tried_again(phone):
    (phone.tmp / "error").write_text(str(errno.EFAULT))
    phone.start().daemon.wait_for("refused stage 13")
    (phone.tmp / "error").unlink()
    phone.wait(0)
    _, err, _ = phone.daemon.stop()
    assert err.count("refused stage") == 1


def test_without_the_interface_its_link_message_tries_again(phone):
    (phone.tmp / "error").write_text(str(errno.ENODEV))
    phone.start().daemon.wait_for("Moto CapSense Ch3 on")
    (phone.tmp / "error").unlink()
    phone.link(UP)
    phone.wait(0)
    _, err, _ = phone.daemon.stop()
    assert "refused" not in err


def test_the_end_lifts_the_limit_and_leaves_the_sensors_on(phone):
    phone.start().wait(0)
    phone.touch(HAND, 1)
    phone.wait(3)
    assert phone.daemon.stop()[0] == 0
    assert phone.told()[-1] == "0"
    assert phone.enabled("Moto CapSense Ch3") == "1"


# --- The package ---------------------------------------------------------------------------------


def test_only_the_neo_gets_it():
    root = PKG.parent
    lists = {p.parent.name for p in (root / "devices").glob("*/packages")
             if "mt6878-wlan-sar" in p.read_text().split("\n")}
    assert lists == {"vienna"}


def test_the_unit_reaches_the_sensors_and_the_driver():
    unit = (DIR / "mt6878-wlan-sar.service").read_text().splitlines()
    assert "DeviceAllow=char-input r" in unit
    assert "ReadWritePaths=-/sys/devices/virtual/input" in unit
    assert "RestrictAddressFamilies=AF_UNIX AF_NETLINK AF_INET" in unit
    # A network of its own would hide wlan0
    assert not any(line.startswith("PrivateNetwork=") for line in unit)
