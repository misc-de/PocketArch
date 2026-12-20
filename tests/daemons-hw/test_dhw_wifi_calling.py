# wifi-calling-bridge: what the modem is told about the Wi-Fi so that calls can run over it.
# main() runs with libgbinder faked (fakes/gbinder.h logs what was sent to the radio extension) and
# every GDBus call scripted (the fake bus of the satellite tests); the main loop is the test's list
# of events: NetworkManager appearing with a Wi-Fi device, its properties changing, the modem's
# indications, timers firing. Checked are the four reports and their order, the connection state of
# 1 that the whole of Wi-Fi calling hangs on, what is not sent twice, and the network a call runs on.

import functools
import os

import pytest

from dhw_harness import PKG, build_harness, run, sandboxed_source
from test_dhw_satellite_bus import FAKEBUS, HARNESS_MAIN

SRC = PKG / "wifi-calling-bridge" / "wifi-calling-bridge.c"

# Real GLib keeps a timer that returns G_SOURCE_CONTINUE, as the signal poll does; the shared fake
# fires every timer once. The daemon also re-subscribes whenever NetworkManager swaps an object out,
# so the fake bus needs room for more than eight subscriptions and must forget an unsubscribed one.
FAKEBUS_PATCHED = FAKEBUS.replace(
    "\t\tt->fn(t->data);\n", "\t\tif (t->fn(t->data))\n\t\t\tg_array_append_val(timers, *t);\n").replace(
    "static Sub subs[8];", "static Sub subs[64];").replace(
    "		if ((!subs[i].sender || !strcmp(subs[i].sender, sender)) &&",
    "		if (subs[i].cb && (!subs[i].sender || !strcmp(subs[i].sender, sender)) &&")
assert FAKEBUS_PATCHED.count("subs[64]") == 1 and "if (subs[i].cb &&" in FAKEBUS_PATCHED
assert "g_array_append_val(timers, *t)" in FAKEBUS_PATCHED

HARNESS = FAKEBUS_PATCHED + r"""
static void fake_unsubscribe(GDBusConnection *c, guint id)
{
	printf("unsubscribe %u\n", id);
	if (id >= 1 && id <= (guint)n_subs)
		subs[id - 1].cb = NULL;
}
#define g_dbus_connection_signal_unsubscribe fake_unsubscribe

static const GDBusInterfaceVTable *vtable_registered;
static gboolean register_fails;
static guint fake_register(GDBusConnection *c, const char *path, GDBusInterfaceInfo *info,
			   const GDBusInterfaceVTable *vt, gpointer data, GDestroyNotify free_data, GError **error)
{
	printf("register %s %s", path, info->name);
	for (GDBusPropertyInfo **p = info->properties; p && *p; p++)
		printf(" property:%s:%s", (*p)->name, (*p)->signature);
	printf("\n");
	if (register_fails) {
		g_set_error(error, G_IO_ERROR, G_IO_ERROR_EXISTS, "fake: taken");
		return 0;
	}
	vtable_registered = vt;
	return 1;
}
#define g_dbus_connection_register_object fake_register

static gboolean emit_fails;
static gboolean fake_emit_or_fail(GDBusConnection *c, const char *dest, const char *path, const char *iface,
				  const char *name, GVariant *params, GError **error)
{
	if (!emit_fails)
		return fake_emit_signal(c, dest, path, iface, name, params, error);
	g_variant_unref(g_variant_ref_sink(params));
	g_set_error(error, G_IO_ERROR, G_IO_ERROR_CLOSED, "fake: closed");
	return FALSE;
}
#undef g_dbus_connection_emit_signal
#define g_dbus_connection_emit_signal fake_emit_or_fail

static GBusNameAppearedCallback nm_appeared, ofono_appeared;
static GBusNameVanishedCallback nm_vanished, ofono_vanished;
static guint fake_watch(GDBusConnection *c, const char *name, GBusNameWatcherFlags flags,
			GBusNameAppearedCallback appeared, GBusNameVanishedCallback vanished, gpointer data,
			GDestroyNotify free_data)
{
	printf("watch %s\n", name);
	/* Two names are watched, so the callbacks are kept apart by the name */
	if (!strcmp(name, "org.ofono")) {
		ofono_appeared = appeared;
		ofono_vanished = vanished;
	} else {
		nm_appeared = appeared;
		nm_vanished = vanished;
	}
	return 1;
}
#define g_bus_watch_name_on_connection fake_watch
static GBusNameLostCallback name_lost;
static guint fake_own(GDBusConnection *c, const char *name, GBusNameOwnerFlags flags, GBusNameAcquiredCallback acq,
		      GBusNameLostCallback lost, gpointer data, GDestroyNotify free_data)
{
	printf("own %s\n", name);
	name_lost = lost;
	return 1;
}
#define g_bus_own_name_on_connection fake_own

/* The binder side: the fake logs every transaction; this one can also not be there at all */
#include <gbinder.h>
static gboolean no_binder;
static GBinderServiceManager *fake_sm_new(const char *dev)
{
	printf("servicemanager %s\n", dev);
	return no_binder ? NULL : &fake_gb_instance;
}
#define gbinder_servicemanager_new fake_sm_new

#define main real_main
#include "wifi-calling-bridge.c"
#undef main

static struct slot *nth_slot(int n)
{
	g_assert(self.slots && (guint)n < self.slots->len);
	return g_ptr_array_index(self.slots, n);
}

static void flush_gb(void)
{
	printf("gb=%s\n", fake_gb_log ? g_strdelimit(fake_gb_log->str, "\n", ';') : "");
	if (fake_gb_log)
		g_string_truncate(fake_gb_log, 0);
}

/* The payload of an indication or an answer, as the HAL would write it */
static void scripted_values(const FakeGbValue *v, int n)
{
	fake_gb_request_vals = v;
	fake_gb_request_n = n;
}
""" + HARNESS_MAIN.replace('printf("rc=%d\\n", rc);',
                           '/* What a daemon that is stopping still tells the modem */\n'
                           '\tprintf("rc=%d\\n", rc);\n\tflush_gb();') + r"""
static gboolean command(char **a)
{
	if (!strcmp(a[0], "reply")) {
		set_response(a[1], a[2]);
	} else if (!strcmp(a[0], "no-binder")) {
		no_binder = TRUE;
	} else if (!strcmp(a[0], "no-service")) {
		fake_gb_no_service = atoi(a[1]);
	} else if (!strcmp(a[0], "emit-fails")) {
		emit_fails = TRUE;
	} else if (!strcmp(a[0], "register-fails")) {
		register_fails = TRUE;
	} else if (!strcmp(a[0], "tx-status")) {
		fake_gb_status = atoi(a[1]);
	} else if (!strcmp(a[0], "transact-fails")) {
		fake_gb_transact_fails = TRUE;
	} else if (!strcmp(a[0], "nm-up")) {
		/* Without a bus there is no watch to fire, but the daemon still looks */
		if (nm_appeared)
			nm_appeared(NULL, NM_SERVICE, ":1.5", NULL);
		else
			on_nm_appeared(NULL, NM_SERVICE, ":1.5", NULL);
	} else if (!strcmp(a[0], "nm-down")) {
		nm_vanished(NULL, NM_SERVICE, NULL);
	} else if (!strcmp(a[0], "changed")) {
		/* changed|path: PropertiesChanged from NetworkManager; "device" and "ip4" mean
		 * whichever object the daemon follows now */
		g_autofree char *path = g_strdup(a[1]);
		if (!strcmp(a[1], "device"))
			path = (g_free(path), g_strdup(self.device_path));
		else if (!strcmp(a[1], "ip4"))
			path = (g_free(path), g_strdup(self.ip4_path));
		/* A copy: the daemon frees its own ip4_path inside the handler, and the fake bus
		 * keeps reading the path while it looks for further subscriptions */
		deliver(NM_SERVICE, path, PROPERTIES_IFACE, "PropertiesChanged",
			"('org.freedesktop.NetworkManager.Device', @a{sv} {}, @as [])");
	} else if (!strcmp(a[0], "fire")) {
		fire_timers(a[1] ? atoi(a[1]) : 0);
	} else if (!strcmp(a[0], "ind")) {
		/* ind|slot|code|v0,v1,…|count: the payload is a RadioIndicationType, the count of
		 * the vector and then its values; the count may be more than the values given */
		g_auto(GStrv) t = g_strsplit(a[3], ",", -1);
		FakeGbValue v[6] = { { 'i', 1, 0, NULL }, { 'i', 0, 0, NULL } };
		int n = 0;
		int status = -1;

		if (*a[3])
			for (; t[n] && n < 4; n++)
				v[n + 2] = (FakeGbValue){ 'i', atoi(t[n]), 0, NULL };
		v[1].i = a[4] ? atoi(a[4]) : n;
		scripted_values(v, n + 2);
		on_indication(NULL, NULL, atoi(a[2]), 0, &status, nth_slot(atoi(a[1])));
		scripted_values(NULL, 0);
	} else if (!strcmp(a[0], "str-ind")) {
		/* str-ind|slot|code|s0,s1: the payload onWifiPdnOOS really carries */
		g_auto(GStrv) t = g_strsplit(a[3], ",", -1);
		FakeGbValue v[6] = { { 'i', 1, 0, NULL }, { 'i', 0, 0, NULL } };
		int n = 0;
		int status = -1;

		for (; t[n] && n < 4; n++)
			v[n + 2] = (FakeGbValue){ 's', 0, 0, t[n] };
		v[1].i = n;
		scripted_values(v, n + 2);
		on_indication(NULL, NULL, atoi(a[2]), 0, &status, nth_slot(atoi(a[1])));
		scripted_values(NULL, 0);
	} else if (!strcmp(a[0], "ofono")) {
		/* ofono|property|value as oFono announces it: PropertyChanged(name, value) */
		g_autofree char *params = g_strdup_printf("('%s', <%s>)", a[1], a[2]);

		deliver("org.ofono", "/ril_0", "org.ofono.NetworkRegistration", "PropertyChanged", params);
	} else if (!strcmp(a[0], "ofono-up")) {
		ofono_appeared(NULL, "org.ofono", ":1.6", NULL);
	} else if (!strcmp(a[0], "ofono-down")) {
		ofono_vanished(NULL, "org.ofono", NULL);
	} else if (!strcmp(a[0], "short-ind")) {
		/* short-ind|n: an indication cut off after n ints, none at all by default */
		FakeGbValue v[1] = { { 'i', 1, 0, NULL } };
		int n = a[1] ? atoi(a[1]) : 0;
		int status = -1;

		scripted_values(n ? v : NULL, n);
		on_indication(NULL, NULL, IND_WFC_PDN_STATE_CHANGED, 0, &status, nth_slot(0));
		scripted_values(NULL, 0);
	} else if (!strcmp(a[0], "answer")) {
		/* answer|code|error */
		FakeGbValue v[5] = {
			{ 'i', 1, 0, NULL }, { 'i', 20, 0, NULL }, { 'i', 0, 0, NULL },
			{ 'i', nth_slot(0)->serial, 0, NULL }, { 'i', atoi(a[2]), 0, NULL },
		};
		int status = -1;

		scripted_values(v, G_N_ELEMENTS(v));
		on_response(NULL, NULL, atoi(a[1]), 0, &status, nth_slot(0));
		scripted_values(NULL, 0);
	} else if (!strcmp(a[0], "short-answer")) {
		int status = -1;

		scripted_values(NULL, 0);
		on_response(NULL, NULL, REQ_SET_WIFI_ASSOCIATED, 0, &status, nth_slot(0));
	} else if (!strcmp(a[0], "died")) {
		on_slot_died(NULL, nth_slot(atoi(a[1])));
	} else if (!strcmp(a[0], "get")) {
		g_autoptr(GError) error = NULL;
		g_autoptr(GVariant) v = vtable_registered->get_property(NULL, ":1.9", VOICE_PATH, VOICE_IFACE,
									a[1], &error, NULL);
		if (v) {
			g_autofree char *text = g_variant_print(g_variant_ref_sink(v), FALSE);
			printf("property %s=%s\n", a[1], text);
		} else {
			printf("property %s error=%s\n", a[1], error->message);
		}
	} else if (!strcmp(a[0], "gb")) {
		flush_gb();
	} else if (!strcmp(a[0], "state")) {
		printf("state wifi=%d if=%s ssid=%s bssid=%s mac=%s ip=%s/%u gw=%s dns=%s n=%u mtu=%u"
		       " rssi=%d snr=%d access=%s\n",
		       self.have_wifi, self.ifname ?: "-", self.ssid ?: "-", self.bssid ?: "-", self.mac ?: "-",
		       self.ipv4 ?: "-", self.prefix, self.gateway ?: "-", self.dns ?: "-", self.dns_count,
		       self.mtu, self.rssi, self.snr, self.access && *self.access ? self.access : "-");
	} else if (!strcmp(a[0], "slots")) {
		for (guint i = 0; self.slots && i < self.slots->len; i++) {
			struct slot *s = nth_slot(i);

			printf("slot %s connected=%d associated=%d address=%d pdn=%d\n", s->name,
			       s->client != NULL, s->sent.associated, s->sent.address_sent, s->wifi_pdn_up);
		}
	} else if (!strcmp(a[0], "mcc")) {
		/* mcc|code: the country the daemon makes of a mobile country code */
		printf("mcc %s=%s\n", a[1] ?: "-", mcc_country(a[1]) ?: "-");
	} else if (!strcmp(a[0], "name-lost")) {
		name_lost(NULL, VOICE_SERVICE, NULL);
	} else if (!strcmp(a[0], "sigterm")) {
		unix_handlers[SIGTERM](NULL);
	} else {
		return FALSE;
	}
	return TRUE;
}
"""

NM = "/org/freedesktop/NetworkManager"
DEV = "/org/freedesktop/NetworkManager/Devices/1"
AP0 = "/org/freedesktop/NetworkManager/Devices/0"
AP = "/org/freedesktop/NetworkManager/AccessPoints/7"
IP4 = "/org/freedesktop/NetworkManager/IP4Config/3"
WPA = "/fi/w1/wpa_supplicant1"
WPA_IF = WPA + "/Interfaces/0"

NM_I = "org.freedesktop.NetworkManager"
DEV_I = "org.freedesktop.NetworkManager.Device"
WL_I = "org.freedesktop.NetworkManager.Device.Wireless"
AP_I = "org.freedesktop.NetworkManager.AccessPoint"
IP4_I = "org.freedesktop.NetworkManager.IP4Config"


def prop(path, iface, name, value):
    """A property NetworkManager (or oFono) answers; the reply of Properties.Get is a variant"""
    return f"reply|Get {path} {iface} {name}|(<{value}>,)"


def ssid(name):
    """An SSID as NetworkManager hands it out: the bytes on the air, with no trailing nul"""
    return "[" + ", ".join(f"{'byte ' if i == 0 else ''}0x{b:02x}"
                           for i, b in enumerate(name.encode())) + "]"


def signal_level(rssi, noise=-95):
    value = "{'rssi': <int32 %d>, 'noise': <int32 %d>}" % (rssi, noise) if noise \
        else "{'rssi': <int32 %d>}" % rssi
    return f"reply|SignalPoll {WPA_IF} fi.w1.wpa_supplicant1.Interface|({value},)"


def wifi(*, state=100, mode=2, mtu=1500, name="Example", ap=AP, ip4=IP4, prefix=24, devices=(DEV,),
         dns=("192.0.2.1", "192.0.2.9")):
    """Everything the daemon reads for a phone on a Wi-Fi, as replies of the fake bus"""
    paths = ", ".join(f"objectpath '{d}'" for d in devices)
    servers = ", ".join("{'address': <'%s'>}" % d for d in dns)
    return [
        prop(NM, NM_I, "Devices", f"[{paths}]"),
        prop(DEV, WL_I, "Mode", f"uint32 {mode}"),
        prop(DEV, DEV_I, "Interface", "'wlan0'"),
        prop(DEV, DEV_I, "State", f"uint32 {state}"),
        prop(DEV, DEV_I, "HwAddress", "'02:00:00:00:00:01'"),
        prop(DEV, DEV_I, "Mtu", f"uint32 {mtu}"),
        prop(DEV, WL_I, "ActiveAccessPoint", f"objectpath '{ap}'"),
        prop(AP, AP_I, "Ssid", ssid(name) if name else "@ay []"),
        prop(AP, AP_I, "HwAddress", "'02:00:00:00:00:99'"),
        prop(DEV, DEV_I, "Ip4Config", f"objectpath '{ip4}'"),
        prop(ip4, IP4_I, "AddressData",
             "[{'address': <'192.0.2.2'>, 'prefix': <uint32 %u>}]" % prefix),
        prop(ip4, IP4_I, "NameserverData", f"[{servers}]" if servers else "@aa{sv} []"),
        prop(ip4, IP4_I, "Gateway", "'192.0.2.1'"),
        f"reply|GetInterface {WPA} fi.w1.wpa_supplicant1|(objectpath '{WPA_IF}',)",
        signal_level(-55),
    ]


def cellular(tech, registered="true", path="/ril_0"):
    """oFono answers no Properties.Get at all: every interface of it has GetProperties only,
    and it hands the whole dictionary over at once (checked on the phone)."""
    return [f"reply|GetProperties {path} org.ofono.NetworkRegistration|"
            f"({{'Status': <'registered'>, 'Technology': <'{tech}'>}},)",
            f"reply|GetProperties {path} org.ofono.IpMultimediaSystem|"
            f"({{'Registered': <{registered}>}},)"]


@pytest.fixture(scope="module")
def bridge(tmp_path_factory):
    d = tmp_path_factory.mktemp("wificalling")
    sandboxed_source(SRC, d, [], allow=("/dev/binder",))
    exe = build_harness(d, "wifi-calling", HARNESS, pkgs=("gio-unix-2.0",))
    return functools.partial(run, exe)


def gb_lines(out):
    """What went to the modem between two 'gb' commands"""
    return [line[3:] for line in out.splitlines() if line.startswith("gb=")]


def reports(line):
    """The reports in one of those, without the noise of connecting to the radio extension"""
    return [p for p in line.split(";") if p.startswith("request ") and p != "request 59"]


def state(out):
    return [line for line in out.splitlines() if line.startswith("state ")][-1]


def states(out):
    return [line for line in out.splitlines() if line.startswith("state ")]


def test_it_reports_the_wifi_in_the_order_the_modem_needs(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "state", "gb")
    assert "wifi=1 if=wlan0 ssid=Example bssid=02:00:00:00:00:99 mac=02:00:00:00:00:01" in state(r.stdout)
    assert "ip=192.0.2.2/24 gw=192.0.2.1" in state(r.stdout)
    assert 'dns="192.0.2.1","192.0.2.9" n=2 mtu=1500 rssi=-55 snr=40' in state(r.stdout)

    gb = gb_lines(r.stdout)[0]
    # The switch, then the association, then the address, then the level: the modem drops an
    # address that arrives before the association
    assert gb.index("request 53") < gb.index("request 52") < gb.index("request 54") < gb.index("request 56")
    # Both slots are told
    assert gb.count("tx-oneway 52") == 2


def test_the_connection_state_it_sends_is_one(bridge):
    """The field the whole of Wi-Fi calling hung on: with anything but 1 the modem leaves its
    Wi-Fi proxy device down and refuses the hand-over with cause 2015."""
    r = bridge(*wifi(), "main", "--", "nm-up", "gb")
    assert ("request 52;i32 2;i32 7;s16 wlan0;s16 1;s16 Example;s16 02:00:00:00:00:99;s16 1500;"
            "s16 02:00:00:00:00:01;s16 1;i32 1;tx-oneway 52;") in gb_lines(r.stdout)[0]


def test_the_address_carries_the_prefix_and_the_servers_as_one_list(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb")
    assert ('request 54;i32 3;i32 9;s16 wlan0;s16 192.0.2.2;s16 ;s16 24;s16 ;s16 192.0.2.1;s16 ;'
            's16 2;s16 "192.0.2.1","192.0.2.9";i32 1;tx-oneway 54;') in gb_lines(r.stdout)[0]


def test_the_switch_and_the_level_are_sent_as_numbers(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb")
    gb = gb_lines(r.stdout)[0]
    assert "request 53;i32 1;s16 wlan0;i32 1;i32 0;i32 1;tx-oneway 53;" in gb
    assert "request 56;i32 4;i32 -55;i32 40;i32 1;tx-oneway 56;" in gb


def test_nothing_is_sent_twice(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb", "changed|device", "gb")
    assert "request 52" in gb_lines(r.stdout)[0]
    assert reports(gb_lines(r.stdout)[1]) == [], "an unchanged Wi-Fi is not reported again"


def test_a_wifi_that_goes_away_is_withdrawn(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb", "nm-down", "gb", "state", "slots")
    gb = gb_lines(r.stdout)[1]
    # Only the association is taken back, with a connection state of 0, and no address follows
    assert "request 52;i32 5;i32 7;s16 wlan0;s16 0;s16 ;s16 ;s16 1500;s16 ;s16 0;i32 1;" in gb
    assert "request 54" not in gb
    assert "wifi=0" in state(r.stdout)
    assert "slot slot1 connected=1 associated=0 address=0" in r.stdout


def test_leaving_withdraws_the_wifi_too(bridge):
    """A daemon that stops with a Wi-Fi still reported leaves the modem offering an access
    that is gone."""
    r = bridge(*wifi(), "main", "--", "nm-up", "gb", "sigterm")
    assert "quit" in r.stdout
    # The last flush is the one after main() returned
    assert "request 52" in gb_lines(r.stdout)[-1]
    assert "s16 0;i32 1;tx-oneway 52" in gb_lines(r.stdout)[-1]


def test_the_hotspot_interface_is_not_the_one_reported(bridge):
    """ap0 carries the hotspot, and NetworkManager may well list it first."""
    r = bridge(*wifi(devices=(AP0, DEV)),
               prop(AP0, WL_I, "Mode", "uint32 3"), prop(AP0, DEV_I, "Interface", "'ap0'"),
               "main", "--", "nm-up", "state")
    assert "if=wlan0" in state(r.stdout)


def test_a_wireless_device_without_a_name_is_skipped(bridge):
    r = bridge(*wifi(devices=(AP0, DEV)), prop(AP0, WL_I, "Mode", "uint32 2"),
               "main", "--", "nm-up", "state")
    assert "if=wlan0" in state(r.stdout)


def test_the_activated_device_wins_over_the_idle_one(bridge):
    """While the hotspot is down ap0 is in station mode too, so the mode alone does not tell
    them apart: NetworkManager lists it first and only wlan0 carries a network."""
    r = bridge(*wifi(devices=(AP0, DEV)), prop(AP0, WL_I, "Mode", "uint32 2"),
               prop(AP0, DEV_I, "Interface", "'ap0'"), prop(AP0, DEV_I, "State", "uint32 30"),
               "main", "--", "nm-up", "state", "gb")
    assert "wifi=1 if=wlan0" in state(r.stdout)
    assert "request 52" in gb_lines(r.stdout)[0]


def test_the_first_idle_device_is_kept_and_watched_while_none_is_up(bridge):
    """The Wi-Fi may come up on it in a moment, and then its own change says so; a second
    idle one does not take the watch away from the first."""
    r = bridge(*wifi(devices=(AP0, DEV), state=30), prop(AP0, WL_I, "Mode", "uint32 2"),
               prop(AP0, DEV_I, "Interface", "'ap0'"), prop(AP0, DEV_I, "State", "uint32 30"),
               "main", "--", "nm-up", "state")
    assert "wifi=0 if=ap0" in state(r.stdout)


def test_a_device_that_is_not_activated_is_not_reported(bridge):
    r = bridge(*wifi(state=30), "main", "--", "nm-up", "state", "gb")
    assert "wifi=0 if=wlan0" in state(r.stdout)
    assert reports(gb_lines(r.stdout)[0]) == []


def test_without_a_prefix_the_modem_is_told_nothing(bridge):
    """The modem leaves its device down for a prefix of 0, so an address without one is no address."""
    r = bridge(*wifi(prefix=0), "main", "--", "nm-up", "state", "gb")
    assert "wifi=0" in state(r.stdout)
    assert reports(gb_lines(r.stdout)[0]) == []


def test_a_name_that_is_not_text_is_refused(bridge):
    r = bridge(*wifi(), prop(AP, AP_I, "Ssid", "[byte 0xff, 0xfe, 0x41]"),
               "main", "--", "nm-up", "state")
    assert "wifi=0 if=wlan0 ssid=-" in state(r.stdout)
    assert "not text" in r.stderr


def test_a_network_with_no_name_at_all(bridge):
    r = bridge(*wifi(name=""), "main", "--", "nm-up", "state")
    assert "ssid=-" in state(r.stdout)


def test_no_access_point_yet(bridge):
    r = bridge(*wifi(ap="/"), "main", "--", "nm-up", "state")
    assert "wifi=0 if=wlan0 ssid=- bssid=-" in state(r.stdout)


def test_no_address_object_yet(bridge):
    r = bridge(*wifi(ip4="/"), "main", "--", "nm-up", "state")
    assert "ip=-/0" in state(r.stdout)


def test_a_device_without_a_size_takes_the_usual_one(bridge):
    r = bridge(*wifi(mtu=0), "main", "--", "nm-up", "state")
    assert "mtu=1500" in state(r.stdout)


def test_a_wifi_without_servers(bridge):
    r = bridge(*wifi(dns=()), "main", "--", "nm-up", "state", "gb")
    assert 'dns="" n=0' in state(r.stdout)
    assert 's16 0;s16 "";i32 1;tx-oneway 54' in gb_lines(r.stdout)[0]


def test_no_wifi_device_at_all(bridge):
    r = bridge(prop(NM, NM_I, "Devices", "@ao []"), "main", "--", "nm-up", "state", "gb")
    assert "wifi=0 if=-" in state(r.stdout)
    assert "No Wi-Fi device" in r.stderr
    assert reports(gb_lines(r.stdout)[0]) == []


def test_networkmanager_that_answers_nothing(bridge):
    r = bridge("main", "--", "nm-up", "state")
    assert "wifi=0 if=-" in state(r.stdout)


def test_a_new_address_object_is_followed(bridge):
    """NetworkManager replaces the IP4Config on a renewal instead of changing it."""
    new = "/org/freedesktop/NetworkManager/IP4Config/4"
    r = bridge(*wifi(), "main", "--", "nm-up", "gb",
               prop(DEV, DEV_I, "Ip4Config", f"objectpath '{new}'"),
               prop(new, IP4_I, "AddressData", "[{'address': <'192.0.2.77'>, 'prefix': <uint32 24>}]"),
               prop(new, IP4_I, "NameserverData", "@aa{sv} []"),
               prop(new, IP4_I, "Gateway", "'192.0.2.254'"),
               "changed|device", "state", "gb")
    assert "ip=192.0.2.77/24 gw=192.0.2.254" in state(r.stdout)
    assert "request 54" in gb_lines(r.stdout)[1], "the modem hears the new address"
    assert f"member=PropertiesChanged path={new}" in r.stdout


def test_the_address_object_is_let_go_when_the_device_goes_down(bridge):
    """NetworkManager destroys that object with the connection, so keeping it subscribed
    would leave the daemon listening to something that is gone."""
    r = bridge(*wifi(), "main", "--", "nm-up", prop(DEV, DEV_I, "State", "uint32 30"),
               "changed|device", "state")
    assert "wifi=0" in state(r.stdout)
    assert "unsubscribe" in r.stdout


def test_a_change_on_the_address_object_is_read_again(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb",
               prop(IP4, IP4_I, "Gateway", "'192.0.2.9'"), "changed|ip4", "state", "gb")
    assert "gw=192.0.2.9" in state(r.stdout)
    assert "request 54" in gb_lines(r.stdout)[1]


def test_another_device_takes_over(bridge):
    other = "/org/freedesktop/NetworkManager/Devices/2"
    r = bridge(*wifi(), "main", "--", "nm-up", "gb",
               prop(NM, NM_I, "Devices", f"[objectpath '{other}']"),
               prop(other, WL_I, "Mode", "uint32 2"), prop(other, DEV_I, "Interface", "'wlan1'"),
               prop(other, DEV_I, "State", "uint32 100"),
               prop(other, DEV_I, "HwAddress", "'02:00:00:00:00:02'"),
               prop(other, DEV_I, "Mtu", "uint32 1500"),
               prop(other, WL_I, "ActiveAccessPoint", f"objectpath '{AP}'"),
               prop(other, DEV_I, "Ip4Config", f"objectpath '{IP4}'"),
               "changed|/org/freedesktop/NetworkManager", "state", "gb")
    assert "if=wlan1 ssid=Example bssid=02:00:00:00:00:99 mac=02:00:00:00:00:02" in state(r.stdout)
    assert "request 52" in gb_lines(r.stdout)[1], "the new interface is reported"


def test_the_same_device_after_a_devices_change_is_not_reported_again(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb",
               "changed|/org/freedesktop/NetworkManager", "gb")
    assert gb_lines(r.stdout)[1] == ""


def test_the_level_is_polled_and_only_a_real_change_is_sent(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb",
               "fire|20000", "gb",
               signal_level(-56), "fire|20000", "gb",
               signal_level(-70), "fire|20000", "gb", "state")
    assert "timer+ 20000ms" in r.stdout
    assert reports(gb_lines(r.stdout)[1]) == [], "the same level is not sent again"
    assert reports(gb_lines(r.stdout)[2]) == [], "one dB is not worth a word to the modem"
    assert "request 56" in gb_lines(r.stdout)[3]
    assert "rssi=-70 snr=25" in state(r.stdout)


def test_the_level_is_not_polled_without_a_wifi(bridge):
    r = bridge("main", "--", "nm-up", "fire|20000", "gb")
    assert reports(gb_lines(r.stdout)[0]) == []


def test_without_a_noise_floor_there_is_no_ratio(bridge):
    r = bridge(*wifi(), signal_level(-60, noise=0), "main", "--", "nm-up", "state")
    assert "rssi=-60 snr=0" in state(r.stdout)


def test_a_poll_that_answers_without_a_level_at_all(bridge):
    r = bridge(*wifi(), f"reply|SignalPoll {WPA_IF} fi.w1.wpa_supplicant1.Interface|"
                        "({'noise': <int32 -95>},)", "main", "--", "nm-up", "state", "gb")
    assert "rssi=0 snr=0" in state(r.stdout)
    assert "request 56" not in gb_lines(r.stdout)[0]


def test_a_level_packed_into_a_variant_is_read_as_well(bridge):
    """What wpa_supplicant answers on this phone: the dictionary inside a variant, where its
    own interface promises the dictionary itself. Demanding the promised type read no level at
    all, so the modem never heard how good the Wi-Fi is."""
    r = bridge(*[x for x in wifi() if "SignalPoll" not in x],
               f"reply|SignalPoll {WPA_IF} fi.w1.wpa_supplicant1.Interface|"
               "(<{'rssi': <int32 -51>, 'noise': <int32 -95>}>,)",
               "main", "--", "nm-up", "state", "gb")
    assert "rssi=-51 snr=44" in state(r.stdout)
    assert "request 56" in gb_lines(r.stdout)[0], "the modem is told the level"


def test_a_poll_that_answers_with_no_value_at_all(bridge):
    r = bridge(*[x for x in wifi() if "SignalPoll" not in x],
               f"reply|SignalPoll {WPA_IF} fi.w1.wpa_supplicant1.Interface|()",
               "main", "--", "nm-up", "state", "gb")
    assert "rssi=0 snr=0" in state(r.stdout)
    assert "request 56" not in gb_lines(r.stdout)[0]


def test_a_poll_that_answers_with_something_else_entirely(bridge):
    r = bridge(*[x for x in wifi() if "SignalPoll" not in x],
               f"reply|SignalPoll {WPA_IF} fi.w1.wpa_supplicant1.Interface|('no level here',)",
               "main", "--", "nm-up", "state", "gb")
    assert "rssi=0 snr=0" in state(r.stdout)
    assert "request 56" not in gb_lines(r.stdout)[0]


def test_a_wifi_wpa_supplicant_does_not_know(bridge):
    """0 dBm sits far above every threshold the modem has, so an unread level is left unsaid."""
    replies = [x for x in wifi() if "GetInterface" not in x and "SignalPoll" not in x]
    r = bridge(*replies, "main", "--", "nm-up", "state", "gb")
    assert "rssi=0 snr=0" in state(r.stdout)
    assert "request 52" in gb_lines(r.stdout)[0], "the association is still reported"
    assert "request 56" not in gb_lines(r.stdout)[0]


def test_a_level_that_only_arrives_later_is_sent_when_it_does(bridge):
    """wpa_supplicant may be slower than NetworkManager, or may have restarted since."""
    replies = [x for x in wifi() if "SignalPoll" not in x]
    r = bridge(*replies, "main", "--", "nm-up", "gb", signal_level(-61), "fire|20000", "gb", "state")
    assert "request 56" not in gb_lines(r.stdout)[0]
    assert "request 56" in gb_lines(r.stdout)[1]
    assert "rssi=-61" in state(r.stdout)


def test_a_wpa_supplicant_that_restarted_is_looked_up_again(bridge):
    """Its interface gets a new path, and the old one answers nothing."""
    other = WPA + "/Interfaces/4"
    replies = [x for x in wifi() if "SignalPoll" not in x]
    r = bridge(*replies, "main", "--", "nm-up",
               f"reply|GetInterface {WPA} fi.w1.wpa_supplicant1|(objectpath '{other}',)",
               f"reply|SignalPoll {other} fi.w1.wpa_supplicant1.Interface|"
               "({'rssi': <int32 -48>, 'noise': <int32 -95>},)",
               "fire|20000", "state", "gb")
    assert "rssi=-48 snr=47" in state(r.stdout)
    assert "request 56" in gb_lines(r.stdout)[0]


def test_the_network_of_a_call_is_wifi_once_the_tunnel_carries_it(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|5|1,0", "state", "get|Access", "slots")
    assert "access=wifi" in state(r.stdout)
    assert "property Access='wifi'" in r.stdout
    assert "'Access': <'wifi'>" in r.stdout, "the call screen hears it over PropertiesChanged"
    assert "slot slot1 connected=1 associated=1 address=1 pdn=1" in r.stdout


def test_the_tunnel_going_out_of_service_takes_wifi_back(bridge):
    """onWifiPdnOOS is the one of these indications that carries strings, so nothing in it may
    be read as an int: a daemon that tries would stop at the first field and keep the tunnel."""
    r = bridge(*wifi(), *cellular("lte"), "main", "--",
               "nm-up", "ind|0|5|1,0", "state", "str-ind|0|9|wlan0,ims", "state")
    assert "access=wifi" in states(r.stdout)[0]
    assert "access=lte" in states(r.stdout)[1]
    assert "no longer run over Wi-Fi" in r.stderr


def test_the_activation_of_the_wifi_connection_names_it_too(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|8|1,0", "state")
    assert "access=wifi" in state(r.stdout)


def test_a_refused_handover_is_named_and_takes_wifi_back(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|5|1,0", "ind|0|4|0,2015", "state")
    # Which element carries the cause was never recorded, so the whole vector is printed
    assert "refused the hand-over to Wi-Fi (0 2015 0 0)" in r.stderr
    assert "access=-" in state(r.stdout)


def test_a_handover_and_an_unknown_indication_are_only_noted(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "gb", "ind|0|3|0,1,0,0", "ind|0|77|0,0",
               "state", "gb")
    assert "access=-" in state(r.stdout)
    assert reports(gb_lines(r.stdout)[1]) == []


def test_an_indication_that_is_cut_off_is_dropped(bridge):
    """Neither a payload that ends before the type nor one that ends before the count may take
    a running tunnel away."""
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|5|1,0", "short-ind", "short-ind|1", "state")
    assert "access=wifi" in state(r.stdout)


def test_an_indication_without_a_single_value_is_not_read_as_a_zero(bridge):
    """An empty vector says nothing; reading it as 0 would take a running tunnel away."""
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|5|1,0", "ind|0|5||0", "state")
    assert "came without a value" in r.stderr
    assert "access=wifi" in state(r.stdout)


def test_a_vector_shorter_than_it_says_is_still_read(bridge):
    """The count is the modem's; what is really there decides."""
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|8|1|4", "state")
    assert "access=wifi" in state(r.stdout)


def test_the_mobile_network_names_volte_and_vonr(bridge):
    assert "access=lte" in state(bridge(*cellular("lte"), "main", "--", "nm-up", "state").stdout)
    assert "access=nr" in state(bridge(*cellular("nr"), "main", "--", "nm-up", "state").stdout)


def test_a_modem_without_a_technology_is_passed_over(bridge):
    """A slot with no SIM answers, but says nothing about a network."""
    r = bridge("reply|GetProperties /ril_0 org.ofono.NetworkRegistration|({'Status': <'unregistered'>},)",
               *cellular("lte", path="/ril_1"), "main", "--", "nm-up", "state")
    assert "access=lte" in state(r.stdout)


def test_a_mobile_network_that_carries_no_voice_over_ip_is_not_named(bridge):
    r = bridge(*cellular("umts"), "main", "--", "nm-up", "state")
    assert "access=-" in state(r.stdout)


def test_without_an_ims_registration_a_call_is_a_plain_one(bridge):
    assert "access=gsm" in state(bridge(*cellular("gsm", registered="false"),
                                        "main", "--", "nm-up", "state").stdout)
    assert "access=gsm" in state(bridge(*cellular("edge", registered="false"),
                                        "main", "--", "nm-up", "state").stdout)
    assert "access=-" in state(bridge(*cellular("lte", registered="false"),
                                      "main", "--", "nm-up", "state").stdout)


def test_a_network_change_is_followed(bridge):
    """oFono says what carries a call, and the phone keeps changing networks: without
    following it the line in the call screen would show whatever was true at boot."""
    r = bridge(*cellular("lte"), "main", "--", "nm-up", "state",
               *cellular("nr"), "ofono|Technology|'nr'", "state")
    assert "access=lte" in states(r.stdout)[0]
    assert "access=nr" in states(r.stdout)[1]


def test_a_signal_strength_is_not_worth_a_new_look(bridge):
    """oFono announces the strength the same way, several times a minute."""
    r = bridge(*cellular("lte"), "main", "--", "nm-up", *cellular("nr"),
               "ofono|Strength|byte 60", "state")
    assert "access=lte" in state(r.stdout), "the network was not read again"


def test_an_ims_registration_that_arrives_later_is_followed(bridge):
    r = bridge(*cellular("lte", registered="false"), "main", "--", "nm-up", "state",
               *cellular("lte"), "ofono|Registered|true", "state")
    assert "access=-" in states(r.stdout)[0]
    assert "access=lte" in states(r.stdout)[1]


def test_an_ofono_that_starts_later_or_stops_is_followed(bridge):
    r = bridge("main", "--", "nm-up", "state", *cellular("lte"), "ofono-up", "state",
               "reply|GetProperties /ril_0 org.ofono.NetworkRegistration|!gone",
               "ofono-down", "state")
    assert "access=-" in states(r.stdout)[0]
    assert "access=lte" in states(r.stdout)[1]
    assert "access=-" in states(r.stdout)[2], "without oFono nothing carries a call"


def test_the_second_slot_answers_when_the_first_has_no_sim(bridge):
    r = bridge(*cellular("lte", path="/ril_1"), "main", "--", "nm-up", "state")
    assert "access=lte" in state(r.stdout)


def test_an_ims_registration_that_is_not_a_boolean(bridge):
    r = bridge(*cellular("lte", registered="'yes'"), "main", "--", "nm-up", "state")
    assert "access=-" in state(r.stdout)


def test_wifi_beats_the_mobile_network(bridge):
    r = bridge(*wifi(), *cellular("lte"), "main", "--", "nm-up", "ind|1|5|1,0", "state")
    assert "access=wifi" in state(r.stdout), "a tunnel on either slot carries the call"


def test_a_property_the_interface_does_not_have(bridge):
    r = bridge("main", "--", "get|Nonsense")
    assert "property Nonsense error=No property Nonsense" in r.stdout


def test_what_it_offers_on_the_bus(bridge):
    r = bridge("main", "--", "state")
    assert "register /org/plinius/WifiCalling org.plinius.WifiCalling1 property:Access:s" in r.stdout
    assert "own org.plinius.WifiCalling" in r.stdout
    assert "watch org.freedesktop.NetworkManager" in r.stdout
    assert "watch org.ofono" in r.stdout
    assert "subscribe sender=org.ofono iface=org.ofono.NetworkRegistration member=PropertyChanged" in r.stdout
    assert "subscribe sender=org.ofono iface=org.ofono.IpMultimediaSystem member=PropertyChanged" in r.stdout


def test_a_name_it_cannot_offer(bridge):
    r = bridge("register-fails", "main", "--", "state")
    assert "Could not offer" in r.stderr
    assert "own org.plinius.WifiCalling" not in r.stdout


def test_without_a_system_bus_it_gives_up(bridge):
    """Everything it reports comes over that bus, so a daemon without one is a daemon that can
    only pretend: it ends and systemd tries again."""
    r = bridge("main", "--", env={**os.environ, "FAKE_NO_SYSTEM_BUS": "1"})
    assert "No system bus" in r.stderr
    assert "rc=1" in r.stdout
    assert "servicemanager /dev/binder" not in r.stdout, "it does not even look for the modem"


def test_without_a_binder_it_gives_up(bridge):
    r = bridge("no-binder", "main", "--")
    assert "rc=1" in r.stdout
    assert "No binder service manager" in r.stderr


def test_a_radio_extension_that_is_not_there_yet_is_waited_for(bridge):
    """The Android container may still be starting, or the RIL may have restarted."""
    r = bridge("no-service|1", *wifi(), "main", "--", "slots", "gb",
               "no-service|0", "fire|5000", "slots", "nm-up", "gb")
    assert "slot slot1 connected=0" in r.stdout
    assert "timer+ 5000ms" in r.stdout
    assert "slot slot1 connected=1" in r.stdout
    assert "request 52" in gb_lines(r.stdout)[1]


def test_a_channel_that_refuses_us(bridge):
    r = bridge("tx-status|-1", "main", "--", "slots")
    assert "refused us" in r.stderr
    assert "slot slot1 connected=0" in r.stdout


def test_a_radio_extension_that_dies_is_waited_for(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|5|1,0", "died|0", "slots", "state",
               "fire|2000", "slots")
    assert "radio extension gone" in r.stderr
    assert "slot slot1 connected=0 associated=0 address=0 pdn=0" in r.stdout
    assert "access=-" in state(r.stdout), "a dead extension carries no call"
    assert "slot slot1 connected=1" in r.stdout


def test_the_modem_refusing_a_report_is_said_plainly(bridge):
    """An answer comes on the response channel, which counts its codes itself: the answer to
    request 52 is code 7, so naming it after the request would name the wrong report."""
    r = bridge(*wifi(), "main", "--", "nm-up", "answer|7|2", "answer|8|1", "answer|9|6",
               "answer|11|44", "answer|1|3")
    assert "refused the association: GENERIC_FAILURE (2)" in r.stderr
    assert "refused the Wi-Fi switch: RADIO_NOT_AVAILABLE (1)" in r.stderr
    assert "refused the address: REQUEST_NOT_SUPPORTED (6)" in r.stderr
    assert "refused the signal level: INVALID_ARGUMENTS (44)" in r.stderr
    assert "refused a report: error (3)" in r.stderr


def test_an_accepted_report_is_quiet(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "answer|7|0")
    assert "refused" not in r.stderr


def test_a_report_the_binder_will_not_take_is_said(bridge):
    r = bridge(*wifi(), "transact-fails", "main", "--", "nm-up")
    assert "could not send the Wi-Fi switch (-1)" in r.stderr


def test_an_answer_that_is_cut_off(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "short-answer")
    assert "unreadable answer" in r.stderr


def test_monitor_watches_and_tells_the_modem_nothing(bridge):
    r = bridge(*wifi(), "main", "--monitor", "--", "nm-up", "state")
    assert "wifi=1" in state(r.stdout)
    assert "Wi-Fi up: ssid Example" in r.stderr
    assert "servicemanager" not in r.stdout, "no binder at all in monitor mode"
    assert "register /org/plinius/WifiCalling" not in r.stdout


def test_an_option_it_does_not_know(bridge):
    r = bridge("main", "--nonsense", "--")
    assert "rc=2" in r.stdout


def test_only_root_owns_the_name_and_anyone_may_read_it():
    import xml.etree.ElementTree as ET

    conf = (PKG / "wifi-calling-bridge" / "org.plinius.WifiCalling.conf").read_text()
    policies = ET.fromstring(conf).findall("policy")
    assert [p.attrib for p in policies] == [{"user": "root"}, {"context": "default"}]
    assert [a.attrib for a in policies[0]] == [{"own": "org.plinius.WifiCalling"}]
    # Everyone may ask what carries a call; no policy lets anyone own or answer for the name
    assert all("send_destination" in a.attrib for a in policies[1])
    assert "own" not in conf.split("context=\"default\"")[1]


def test_the_service_runs_from_the_start_in_its_own_sandbox():
    pkgbuild = (PKG / "wifi-calling-bridge" / "PKGBUILD").read_text()
    assert "multi-user.target.wants" in pkgbuild, "the modem has to know before anyone logs in"
    assert "usr/share/dbus-1/system.d/wifi-calling-bridge.conf" in pkgbuild

    unit = (PKG / "wifi-calling-bridge" / "wifi-calling-bridge.service").read_text()
    assert "Wants=NetworkManager.service" in unit and "After=ofono.service" in unit
    assert "DevicePolicy=closed" in unit and "DeviceAllow=/dev/binder rw" in unit
    assert "CapabilityBoundingSet=\n" in unit, "it needs no capability at all"
    assert "PrivateNetwork=yes" in unit, "it reads no interface, only the bus"
    assert "RestrictAddressFamilies=AF_UNIX" in unit

    # The call screen asks for the name without starting the service, so systemd must know that
    # the name belongs to it: it counts as started once the name is there, not before
    assert "Type=dbus" in unit and "BusName=org.plinius.WifiCalling\n" in unit
    assert "After=dbus.service" in unit


def test_properties_of_the_wrong_kind_are_ignored(bridge):
    """A property of another type than NetworkManager's own is no value at all."""
    r = bridge(*wifi(), prop(DEV, WL_I, "ActiveAccessPoint", "'/not/a/path'"),
               prop(AP, AP_I, "Ssid", "'Example'"), "main", "--", "nm-up", "state")
    assert "wifi=0 if=wlan0 ssid=- bssid=-" in state(r.stdout)


def test_a_state_of_the_wrong_kind_counts_as_not_activated(bridge):
    r = bridge(*wifi(), prop(DEV, DEV_I, "State", "'activated'"), "main", "--", "nm-up", "state")
    assert "wifi=0 if=wlan0 ssid=-" in state(r.stdout)


def test_a_name_of_the_wrong_kind_is_no_name(bridge):
    r = bridge(*wifi(), prop(AP, AP_I, "Ssid", "'Example'"), "main", "--", "nm-up", "state")
    assert "ssid=- bssid=02:00:00:00:00:99" in state(r.stdout)


def test_an_address_object_that_holds_nothing(bridge):
    replies = [x for x in wifi() if "NameserverData" not in x]
    r = bridge(*replies, prop(IP4, IP4_I, "AddressData", "@aa{sv} []"), "main", "--", "nm-up", "state")
    assert "ip=-/0 gw=192.0.2.1 dns=-" in state(r.stdout)


def test_a_server_entry_without_an_address(bridge):
    r = bridge(*wifi(), prop(IP4, IP4_I, "NameserverData",
                            "[{'family': <uint32 2>}, {'address': <'192.0.2.1'>}]"),
               "main", "--", "nm-up", "state")
    assert 'dns="192.0.2.1" n=1' in state(r.stdout)


def test_a_wifi_whose_level_cannot_be_read(bridge):
    """wpa_supplicant knows the interface but answers nothing: the rest is still reported,
    and the level the modem keeps is the one from the association."""
    replies = [x for x in wifi() if "SignalPoll" not in x]
    r = bridge(*replies, "main", "--", "nm-up", "state", "gb")
    assert "rssi=0 snr=0" in state(r.stdout)
    assert "request 54" in gb_lines(r.stdout)[0]
    assert "request 56" not in gb_lines(r.stdout)[0]


def test_the_same_tunnel_state_twice_is_said_once(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|5|1,0", "ind|0|5|1,0", "state")
    assert "access=wifi" in state(r.stdout)
    assert r.stderr.count("now run over Wi-Fi") == 1
    assert r.stdout.count("'Access': <'wifi'>") == 1


def test_a_bus_that_closed_under_us(bridge):
    r = bridge("emit-fails", *wifi(), "main", "--", "nm-up", "ind|0|5|1,0", "get|Access")
    assert "property Access='wifi'" in r.stdout, "the property still answers"


def test_the_switch_is_sent_again_after_the_radio_extension_came_back(bridge):
    """A restarted RIL knows nothing of the Wi-Fi: the switch has to precede the association,
    so everything a slot was told must be forgotten when it dies."""
    r = bridge(*wifi(), "main", "--", "nm-up", "gb", "died|0", "fire|2000", "gb")
    assert reports(gb_lines(r.stdout)[0])[0] == "request 53"
    assert reports(gb_lines(r.stdout)[1])[:2] == ["request 53", "request 52"]


def test_the_other_slot_is_asked_when_the_first_has_no_ims(bridge):
    """A phone with two SIMs has the data one registered on neither IMS nor voice."""
    r = bridge(*cellular("umts", registered="false"), *cellular("lte", path="/ril_1"),
               "main", "--", "nm-up", "state")
    assert "access=lte" in state(r.stdout)


def test_a_plain_call_on_the_first_slot_still_counts_when_the_second_says_nothing(bridge):
    r = bridge(*cellular("gsm", registered="false"), "main", "--", "nm-up", "state")
    assert "access=gsm" in state(r.stdout)


def test_the_device_is_not_reported_anew_on_every_change_of_networkmanager(bridge):
    """NetworkManager announces its own properties several times a minute; following the same
    device again would drop the subscription, take it anew and say so every time."""
    r = bridge(*wifi(), "main", "--", "nm-up",
               "changed|/org/freedesktop/NetworkManager", "changed|/org/freedesktop/NetworkManager")
    assert r.stderr.count("Reporting wlan0 to the modem") == 1
    assert r.stdout.count("unsubscribe") == 0


def test_a_bus_name_that_is_taken_away_ends_the_daemon(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "name-lost")
    assert "Lost the bus name org.plinius.WifiCalling" in r.stderr
    assert "quit" in r.stdout


# ---- the modem's location request ----

def registered_in(mcc, path="/ril_0"):
    """oFono's registration with the mobile country code of the network the slot is on"""
    return [f"reply|GetProperties {path} org.ofono.NetworkRegistration|"
            f"({{'Status': <'registered'>, 'Technology': <'lte'>, 'MobileCountryCode': <'{mcc}'>}},)"]


def location_answer(account, country):
    """setLocationInfo as it has to look: sixteen strings, the account first, no coordinates"""
    fields = [account, "0"] + [""] * 7 + [country] + [""] * 6
    return "i32 16;" + "".join(f"s16 {f};" for f in fields) + "i32 1;tx-oneway 49;"


def test_the_location_request_is_answered_with_the_country(bridge):
    """The modem asks right after the association and waits on the answer; it gets the account
    id it asked with and the country of the network, nothing that would need the GPS."""
    r = bridge(*wifi(), *registered_in("262"), "main", "--", "nm-up", "gb",
               "str-ind|0|1|100,0,0", "gb")
    gb = gb_lines(r.stdout)[1]
    assert reports(gb) == ["request 49"]
    assert location_answer("100", "DE") in gb
    assert "slot1: told the modem the country, DE" in r.stderr


def test_each_slot_names_the_network_it_is_on(bridge):
    r = bridge(*wifi(), *registered_in("262"), *registered_in("208", path="/ril_1"),
               "main", "--", "nm-up", "gb", "str-ind|1|1|7", "gb")
    assert location_answer("7", "FR") in gb_lines(r.stdout)[1]


def test_without_a_network_the_country_stays_empty(bridge):
    """Without a registration there is no country to name, and the modem still gets its answer."""
    r = bridge(*wifi(), "main", "--", "nm-up", "gb", "str-ind|0|1|100", "gb")
    assert location_answer("100", "") in gb_lines(r.stdout)[1]
    assert "told the modem the country, not known" in r.stderr


def test_a_location_request_without_an_account_is_not_answered(bridge):
    """The answer has to name the request it belongs to; without one it would name none."""
    r = bridge(*wifi(), "main", "--", "nm-up", "gb", "str-ind|0|1|", "gb")
    assert reports(gb_lines(r.stdout)[1]) == []
    assert "slot1: a location request without an account" in r.stderr


def test_a_slot_without_the_radio_extension_answers_nothing(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "died|0", "gb", "str-ind|0|1|100", "gb")
    assert "request 49" not in gb_lines(r.stdout)[1]


def test_a_refused_location_is_named_as_such(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "answer|4|2")
    assert "the modem refused the location: GENERIC_FAILURE (2)" in r.stderr


def test_a_location_that_cannot_be_sent_is_named_as_such(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "transact-fails", "str-ind|0|1|100")
    assert "slot1: could not send the location (-1)" in r.stderr


@pytest.mark.parametrize("code,country", [
    ("262", "DE"), ("202", "GR"), ("234", "GB"), ("250", "RU"), ("310", "US"),
    ("999", "-"), ("26", "-"), ("2620", "-"), ("abc", "-"), ("", "-"), (None, "-")])
def test_a_mobile_country_code_becomes_a_country(bridge, code, country):
    """234 is GB with GG, IM and JE, 250 RU with networks of UG listed under it: the code names
    the country most of its networks are in. Anything that is no code names none."""
    r = bridge("main", "--", f"mcc|{code}" if code is not None else "mcc")
    assert f"={country}" in [line for line in r.stdout.splitlines() if line.startswith("mcc ")][0]


def test_the_country_table_is_sorted_for_the_binary_search():
    source = SRC.read_text()
    table = source.split("mcc_countries[] = {", 1)[1].split("};", 1)[0]
    codes = [int(c) for c in __import__("re").findall(r"\{ (\d+), \"[A-Z]{2}\" \}", table)]
    assert len(codes) > 100
    assert codes == sorted(set(codes)), "bsearch needs every code once, in order"


def test_the_deactivation_of_the_wifi_connection_says_so(bridge):
    r = bridge(*wifi(), "main", "--", "nm-up", "ind|0|8|1,0", "ind|0|8|0,0")
    assert "calls no longer run over Wi-Fi (the modem deactivated the connection)" in r.stderr
