# plinius-charge: the charge limit (stop at 80 %, start again at 75 %), what it writes to the
# charger driver, fast charging, reverse charging through the Qi chip and the settings; on the
# Plinius's MediaTek charger and on the Edge 50 Ultra's Qualcomm charger with Motorola's switches
# (a limit switch that can only be written, reverse charging the firmware can end by itself) and on
# the Edge 50 Neo's MediaTek charger with only the driver's command file (two numbers). The
# drivers' sysfs files are files in tmp; the daemon's main() runs on a private dbus-daemon
# (dhw_daemon_bus) with a fake polkit: a change needs root or polkit, reading does not.

import functools
import shutil

import pytest

from dhw_daemon_bus import Daemon, FakeService, PrivateBus, sanitized_env
from dhw_harness import PKG, build_harness, kv, run, sandboxed_source

SRC = PKG / "pocketarch-charge" / "plinius-charge.c"

HARNESS = r"""
#include <glib.h>
#include <gio/gio.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static gboolean fake_emit_signal(GDBusConnection *c, const char *dest, const char *path, const char *iface,
				 const char *name, GVariant *params, GError **error)
{
	gchar *text = g_variant_print(g_variant_ref_sink(params), FALSE);
	printf("signal=%s\n", text);
	g_free(text);
	g_variant_unref(params);
	return TRUE;
}
/* FAKE_UID stands in for the bus's answer about the caller (root cannot be had in a test); the
 * daemon asks without blocking, so the fake answers through a GTask of its own */
static void fake_call(GDBusConnection *c, const char *dest, const char *path, const char *iface, const char *method,
		      GVariant *params, const GVariantType *reply, GDBusCallFlags flags, int timeout,
		      GCancellable *cancel, GAsyncReadyCallback callback, gpointer data)
{
	if (!strcmp(method, "GetConnectionUnixUser") && getenv("FAKE_UID")) {
		GTask *task = g_task_new(c, cancel, callback, data);

		g_task_set_source_tag(task, fake_call);
		g_variant_unref(g_variant_ref_sink(params));
		g_task_return_pointer(task, g_variant_ref_sink(g_variant_new("(u)", (guint32)atoi(getenv("FAKE_UID")))),
				      (GDestroyNotify)g_variant_unref);
		g_object_unref(task);
		return;
	}
	g_dbus_connection_call(c, dest, path, iface, method, params, reply, flags, timeout, cancel, callback, data);
}
static GVariant *fake_call_finish(GDBusConnection *c, GAsyncResult *result, GError **error)
{
	if (g_task_is_valid(result, c) && g_task_get_source_tag(G_TASK(result)) == fake_call)
		return g_task_propagate_pointer(G_TASK(result), error);
	return g_dbus_connection_call_finish(c, result, error);
}
#define g_dbus_connection_emit_signal fake_emit_signal
#define g_dbus_connection_call fake_call
#define g_dbus_connection_call_finish fake_call_finish
#define main real_main
#include "plinius-charge.c"
#undef main

static void put(const char *path, const char *text)
{
	g_file_set_contents(path, text, -1, NULL);
}

static void state(const char *label)
{
	const struct charger *c = charger();
	g_autofree char *disable = NULL, *fast = NULL;
	g_file_get_contents(c->disable, &disable, NULL, NULL);
	if (c->fast)
		g_file_get_contents(c->fast, &fast, NULL, NULL);
	printf("L %s stopped:%d disable:%s fast:%s\n", label, self.stopped, disable ? g_strstrip(disable) : "-",
	       fast ? g_strstrip(fast) : "-");
}

static void reverse_state(const char *label)
{
	g_autofree char *tx = NULL;
	if (charger()->reverse)
		g_file_get_contents(charger()->reverse, &tx, NULL, NULL);
	printf("R %s reverse:%d tx:%s check:%d\n", label, self.reverse, tx ? g_strstrip(tx) : "-",
	       self.check_source != 0);
}

/* What main() does before the main loop */
static void start(void)
{
	load_settings();
	read_stopped();
	reverse_off();
	apply_fast_charge();
	apply_limit();
}

int main(int argc, char **argv)
{
	/* The daemon itself, on the bus DBUS_SYSTEM_BUS_ADDRESS names (the test's own) */
	if (argc > 1 && !strcmp(argv[1], "main")) {
		setvbuf(stdout, NULL, _IOLBF, 0);
		return real_main();
	}
	for (int i = 1; i < argc; i++) {
		const char *a = argv[i];
		if (g_str_has_prefix(a, "cap=")) {
			if (!strcmp(a + 4, "none"))
				remove(BATTERY_CAPACITY);
			else
				put(BATTERY_CAPACITY, a + 4);
			check_level(NULL);
			state(a);
			reverse_state(a);
		} else if (!strcmp(a, "start")) {
			start();
			printf("limit=%d fastsetting=%d\n", self.limit, self.fast_charge);
			state("start");
			reverse_state("start");
		} else if (g_str_has_prefix(a, "tx=")) {
			/* The chip's reverse switch, as the firmware sets it: in place, as the daemon's
			 * watched descriptor sees it */
			g_file_set_contents_full(charger()->reverse, a + 3, -1, G_FILE_SET_CONTENTS_NONE, 0644, NULL);
		} else if (!strcmp(a, "qcom-up")) {
			/* Motorola's charger driver comes after the service */
			g_mkdir_with_parents(QCOM_CHARGER, 0755);
			put(QCOM_CHARGER "/force_charging_disable", "");
			put(QCOM_CHARGER "/tx_mode", "0\n");
		} else if (!strcmp(a, "notify")) {
			/* The firmware's sysfs_notify on the watched reverse switch */
			printf("watched=%d\n", self.reverse_fd >= 0);
			if (self.reverse_source)
				on_reverse_notified(self.reverse_fd, G_IO_PRI, NULL);
			reverse_state(a);
		} else if (!strcmp(a, "notify-unreadable")) {
			on_reverse_notified(-1, G_IO_PRI, NULL);
			reverse_state(a);
		} else if (!strcmp(a, "stop")) {
			/* main() after the loop */
			set_stopped(FALSE);
			reverse_off();
			state("stop");
			reverse_state("stop");
		} else if (g_str_has_prefix(a, "set:")) {
			/* set:<Property>:<0|1> */
			g_auto(GStrv) p = g_strsplit(a, ":", 3);
			GError *error = NULL;
			gboolean ok = on_set_property(NULL, NULL, NULL, NULL, p[1], g_variant_new_boolean(atoi(p[2])),
						      &error, NULL);
			printf("%s=%d\n", a, ok);
			if (error)
				printf("error=%s\n", error->message);
			g_clear_error(&error);
			state(a);
			reverse_state(a);
		} else if (g_str_has_prefix(a, "get:")) {
			GError *error = NULL;
			g_autoptr(GVariant) v = on_get_property(NULL, NULL, NULL, NULL, a + 4, &error, NULL);
			g_autofree char *text = v ? g_variant_print(v, TRUE) : g_strdup("error");
			printf("%s=%s\n", a, text);
			g_clear_error(&error);
		}
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("charge")
    sandboxed_source(SRC, d, [
        ("/sys/devices/platform/charger", d / "charger"),
        ("/sys/devices/platform/soc/soc:qcom,pmic_glink/soc:qcom,pmic_glink:qcom,battery_charger", d / "qcom"),
        ("/proc/mtk_battery_cmd/current_cmd", d / "current_cmd"),
        ("/sys/class/power_supply/battery/capacity", d / "capacity"),
        ("/sys/devices/platform/soc/11e00000.i2c/i2c-3/3-002b/enabletx", d / "enabletx"),
        ("/var/lib/plinius-charge/settings", d / "settings"),
    ])
    exe = build_harness(d, "charge", HARNESS, pkgs=("gio-unix-2.0",))
    return d, functools.partial(run, exe)


@pytest.fixture
def charge(built):
    d, binary = built
    shutil.rmtree(d / "qcom", ignore_errors=True)
    (d / "charger").mkdir(exist_ok=True)
    for f in ("charger/cmd_charge_disable", "charger/user_fast_charge_enabled", "capacity", "settings",
              "enabletx", "current_cmd"):
        (d / f).unlink(missing_ok=True)
    (d / "charger/cmd_charge_disable").write_text("0\n")
    (d / "charger/user_fast_charge_enabled").write_text("1\n")
    (d / "enabletx").write_text("0\n")
    return d, binary


def states(out):
    """The state after each cap=<level> step, in order"""
    return [line.split(" ", 2)[2] for line in out.splitlines() if line.startswith("L cap=")]


def state(out, label):
    return [line.split(" ", 2)[2] for line in out.splitlines() if line.startswith(f"L {label} ")][-1]


def reverse(out, label):
    """Reverse charging after a step: 'reverse:<0|1> tx:<enabletx> check:<level watched>'"""
    return [line.split(" ", 2)[2] for line in out.splitlines() if line.startswith(f"R {label} ")][-1]


def test_limit_hysteresis(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    out = binary("start", "cap=50", "cap=79", "cap=80", "cap=81", "cap=79", "cap=76", "cap=75",
                 "cap=76", "cap=79", "cap=80").stdout
    stopped = [s.split()[0] for s in states(out)]
    assert stopped == ["stopped:0", "stopped:0", "stopped:1", "stopped:1", "stopped:1", "stopped:1",
                       "stopped:0", "stopped:0", "stopped:0", "stopped:1"]
    # The driver file follows: 1 = charging disabled
    assert [s.split()[1] for s in states(out)][2] == "disable:1"
    assert [s.split()[1] for s in states(out)][6] == "disable:0"


def test_start_keeps_a_stop_of_the_previous_run(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    (d / "charger/cmd_charge_disable").write_text("1\n")
    (d / "capacity").write_text("78\n")
    out = binary("start").stdout
    # Between the levels: stays stopped, no charging up from 78 again
    assert state(out, "start").startswith("stopped:1 disable:1")


def test_start_without_limit_allows_charging(charge):
    d, binary = charge
    (d / "charger/cmd_charge_disable").write_text("1\n")
    (d / "capacity").write_text("90\n")
    out = binary("start").stdout
    # No settings: limit off, fast charging on; a stop left by an earlier run is lifted
    assert kv(out)["limit"] == "0 fastsetting=1"
    assert state(out, "start") == "stopped:0 disable:0 fast:1"


def test_unreadable_level_changes_nothing(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    out = binary("start", "cap=85", "cap=none", "cap=50").stdout
    assert [s.split()[0] for s in states(out)] == ["stopped:1", "stopped:1", "stopped:0"]


def test_stop_never_leaves_charging_disabled(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    out = binary("start", "cap=95", "stop").stdout
    assert states(out) == ["stopped:1 disable:1 fast:1"]
    assert state(out, "stop").startswith("stopped:0 disable:0")


def test_switching_the_limit_off_allows_charging_at_once(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    out = binary("start", "cap=85", "set:Limit:0").stdout
    assert state(out, "set:Limit:0").startswith("stopped:0 disable:0")
    assert "'Limit': <false>" in out
    assert "limit=false" in (d / "settings").read_text()


def test_switching_the_limit_on_checks_the_level_at_once(charge):
    d, binary = charge
    (d / "capacity").write_text("92\n")
    out = binary("start", "set:Limit:1").stdout
    assert state(out, "set:Limit:1").startswith("stopped:1 disable:1")


def test_fast_charge_setting(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nfast=false\n")
    out = binary("start", "set:FastCharge:1", "set:LimitStop:1").stdout
    assert state(out, "start").endswith("fast:0")
    assert state(out, "set:FastCharge:1").endswith("fast:1")
    # Read-only properties are refused
    assert "set:LimitStop:1=0" in out
    text = (d / "settings").read_text()
    assert "fast=true" in text


def test_fast_charge_left_alone_without_driver_file(charge):
    d, binary = charge
    (d / "charger/user_fast_charge_enabled").unlink()
    out = binary("start").stdout
    assert state(out, "start").endswith("fast:-")
    assert not (d / "charger/user_fast_charge_enabled").exists()


def test_properties(charge):
    d, binary = charge
    out = kv(binary("get:LimitStop", "get:LimitStart", "get:HasLimit", "get:HasFastCharge",
                    "get:Nothing").stdout)
    assert out["get:LimitStop"] == "uint32 80"
    assert out["get:LimitStart"] == "uint32 75"
    assert out["get:HasLimit"] == "true"
    assert out["get:Nothing"] == "error"


# ---- Reverse charging ----

def test_reverse_charging_is_off_at_start(charge):
    d, binary = charge
    # A previous run (or a crash) left the chip sending
    (d / "enabletx").write_text("1\n")
    (d / "capacity").write_text("80\n")
    out = binary("start", "get:ReverseCharge").stdout
    assert reverse(out, "start") == "reverse:0 tx:0 check:0"
    assert kv(out)["get:ReverseCharge"] == "false"


def test_reverse_charging_switches_the_chip_and_watches_the_level(charge):
    d, binary = charge
    (d / "capacity").write_text("80\n")
    out = binary("start", "set:ReverseCharge:1", "cap=50", "cap=31", "cap=30", "cap=60").stdout
    assert "set:ReverseCharge:1=1" in out
    assert reverse(out, "set:ReverseCharge:1") == "reverse:1 tx:1 check:1"
    assert reverse(out, "cap=31") == "reverse:1 tx:1 check:1"
    # At the stop level it ends by itself, and stays off when the level rises again
    assert reverse(out, "cap=30") == "reverse:0 tx:0 check:0"
    assert reverse(out, "cap=60") == "reverse:0 tx:0 check:0"
    assert out.index("'ReverseCharge': <true>") < out.index("'ReverseCharge': <false>")
    # Never saved: off at the next start
    assert not (d / "settings").exists()


def test_reverse_charging_on_a_low_battery_ends_at_once(charge):
    d, binary = charge
    (d / "capacity").write_text("25\n")
    out = binary("set:ReverseCharge:1").stdout
    assert "set:ReverseCharge:1=1" in out
    assert reverse(out, "set:ReverseCharge:1") == "reverse:0 tx:0 check:0"
    # The UI sees it go on and off again, so its switch follows
    signals = [line for line in out.splitlines() if "ReverseCharge" in line and line.startswith("signal=")]
    assert signals == ["signal=('org.plinius.Charge', {'ReverseCharge': <true>}, [])",
                       "signal=('org.plinius.Charge', {'ReverseCharge': <false>}, [])"]


def test_reverse_charging_keeps_the_level_watched_for_the_limit(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    (d / "capacity").write_text("60\n")
    out = binary("start", "set:ReverseCharge:1", "set:ReverseCharge:0", "set:Limit:0").stdout
    # Off again, the limit still needs the check; with both off it stops
    assert reverse(out, "set:ReverseCharge:0") == "reverse:0 tx:0 check:1"
    assert reverse(out, "set:Limit:0") == "reverse:0 tx:0 check:0"


def test_reverse_charging_without_the_chip(charge):
    d, binary = charge
    (d / "enabletx").unlink()
    r = binary("start", "get:HasReverseCharge", "set:ReverseCharge:1", "set:ReverseCharge:0")
    out = r.stdout
    assert kv(out)["get:HasReverseCharge"] == "false"
    # Refused with an error the UI can show, nothing switched
    assert "set:ReverseCharge:1=0" in out
    assert "error=Cannot switch reverse charging" in out
    assert reverse(out, "set:ReverseCharge:1") == "reverse:0 tx:- check:0"
    # Switching off what is off is fine
    assert "set:ReverseCharge:0=1" in out
    assert not (d / "enabletx").exists()


def test_reverse_charging_ends_with_the_service(charge):
    d, binary = charge
    (d / "capacity").write_text("70\n")
    out = binary("set:ReverseCharge:1", "stop").stdout
    assert reverse(out, "stop") == "reverse:0 tx:0 check:1"


def test_reverse_charging_properties(charge):
    d, binary = charge
    out = kv(binary("get:HasReverseCharge", "get:ReverseChargeStop").stdout)
    assert out["get:HasReverseCharge"] == "true"
    assert out["get:ReverseChargeStop"] == "uint32 30"


def test_driver_that_cannot_be_written_is_not_taken_as_stopped(charge):
    d, binary = charge
    shutil.rmtree(d / "charger")
    (d / "capacity").write_text("92\n")
    r = binary("set:Limit:1")
    # Still charging as far as the daemon knows, so the next check tries again
    assert state(r.stdout, "set:Limit:1").startswith("stopped:0 disable:-")
    assert "Cannot write" in r.stderr and "cmd_charge_disable" in r.stderr


def test_settings_that_cannot_be_saved_still_switch(charge):
    d, binary = charge
    (d / "settings").mkdir()
    try:
        r = binary("set:FastCharge:0")
        assert "set:FastCharge:0=1" in r.stdout
        assert state(r.stdout, "set:FastCharge:0").endswith("fast:0")
        assert "Cannot save the settings" in r.stderr
    finally:
        (d / "settings").rmdir()


def test_switch_and_limit_properties(charge):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\nfast=false\n")
    out = kv(binary("start", "get:Limit", "get:FastCharge").stdout)
    assert out["get:Limit"] == "true" and out["get:FastCharge"] == "false"


@pytest.mark.parametrize("prop,value", [("Limit", 0), ("FastCharge", 1)])
def test_setting_the_same_value_changes_nothing(charge, prop, value):
    d, binary = charge
    out = binary(f"set:{prop}:{value}").stdout
    assert f"set:{prop}:{value}=1" in out
    # Neither saved nor announced
    assert "signal=" not in out
    assert not (d / "settings").exists()


POLKIT_XML = """<node><interface name='org.freedesktop.PolicyKit1.Authority'>
<method name='CheckAuthorization'>
 <arg type='(sa{sv})' direction='in'/><arg type='s' direction='in'/><arg type='a{ss}' direction='in'/>
 <arg type='u' direction='in'/><arg type='s' direction='in'/><arg type='(bba{ss})' direction='out'/>
</method></interface></node>"""


class Polkit:
    def __init__(self, bus):
        self.answer = True
        self.service = FakeService(bus, "org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority",
                                   POLKIT_XML, {"CheckAuthorization": self.check})

    def check(self, params):
        from gi.repository import GLib
        return GLib.Variant("((bba{ss}))", ((self.answer, False, {}),))

    def calls(self):
        """(subject kind, action, flags) of each question"""
        return [(c[1][0][0], c[1][1], c[1][3]) for c in self.service.calls]


@pytest.fixture
def bus(tmp_path):
    b = PrivateBus(tmp_path)
    yield b
    b.close()


@pytest.fixture
def polkit(bus):
    pk = Polkit(bus)
    yield pk
    pk.service.close()


def daemon(built, bus_address, **env):
    d, binary = built
    return Daemon([binary.args[0], "main"], sanitized_env(DBUS_SYSTEM_BUS_ADDRESS=bus_address, **env))


def set_prop(bus, prop, on):
    from gi.repository import GLib
    bus.call("org.plinius.Charge", "/org/plinius/Charge", "org.freedesktop.DBus.Properties", "Set",
             GLib.Variant("(ssv)", ("org.plinius.Charge", prop, GLib.Variant("b", on))))


def get_prop(bus, prop):
    from gi.repository import GLib
    return bus.call("org.plinius.Charge", "/org/plinius/Charge", "org.freedesktop.DBus.Properties", "Get",
                    GLib.Variant("(ss)", ("org.plinius.Charge", prop)), "(v)")[0]


def denied(bus, prop, on):
    from gi.repository import GLib
    with pytest.raises(GLib.Error) as e:
        set_prop(bus, prop, on)
    return e.value.message


def test_daemon_changes_need_polkit(charge, bus, polkit):
    d, binary = charge
    (d / "capacity").write_text("60\n")
    polkit.answer = False
    p = daemon(charge, bus.address)
    bus.wait_name("org.plinius.Charge")
    # Another account, a session in the background, a system service: refused, nothing switched
    assert "Not allowed to change the charging options" in denied(bus, "ReverseCharge", True)
    assert "Not allowed" in denied(bus, "Limit", True)
    assert "Not allowed" in denied(bus, "FastCharge", False)
    assert (d / "enabletx").read_text() == "0\n"
    assert (d / "charger/user_fast_charge_enabled").read_text() == "1\n"
    assert not (d / "settings").exists()
    assert polkit.calls() == [("system-bus-name", "org.plinius.charge.set", 0)] * 3
    # Reading stays open
    assert get_prop(bus, "ReverseCharge") is False and get_prop(bus, "Limit") is False
    # The user of the active session: allowed
    polkit.answer = True
    set_prop(bus, "ReverseCharge", True)
    assert (d / "enabletx").read_text() == "1\n" and get_prop(bus, "ReverseCharge") is True
    # Errors of the change itself still reach the caller once allowed; read-only properties and
    # wrong types are refused by GDBus without a question to polkit
    from gi.repository import GLib
    set_prop(bus, "ReverseCharge", False)
    (d / "enabletx").unlink()
    assert "Cannot switch reverse charging" in denied(bus, "ReverseCharge", True)
    n = len(polkit.calls())
    assert "not writable" in denied(bus, "LimitStop", True)
    with pytest.raises(GLib.Error):
        bus.call("org.plinius.Charge", "/org/plinius/Charge", "org.freedesktop.DBus.Properties", "Set",
                 GLib.Variant("(ssv)", ("org.plinius.Charge", "Limit", GLib.Variant("s", "yes"))))
    assert len(polkit.calls()) == n
    p.stop()


def test_daemon_root_needs_no_polkit(charge, bus, polkit):
    d, binary = charge
    polkit.answer = False
    p = daemon(charge, bus.address, FAKE_UID="0")
    bus.wait_name("org.plinius.Charge")
    set_prop(bus, "FastCharge", False)
    assert (d / "charger/user_fast_charge_enabled").read_text() == "0\n"
    assert polkit.calls() == []
    p.stop()


def test_daemon_without_polkit_nobody_changes(charge, bus):
    d, binary = charge
    p = daemon(charge, bus.address)
    bus.wait_name("org.plinius.Charge")
    assert "Not allowed" in denied(bus, "Limit", True)
    assert not (d / "settings").exists()
    _code, err, _out = p.stop()
    assert "polkit: " in err


def test_policy_allows_only_the_active_session():
    import xml.etree.ElementTree as ET
    root = ET.parse(PKG / "pocketarch-charge" / "org.plinius.charge.policy").getroot()
    (action,) = root.findall("action")
    assert action.get("id") == "org.plinius.charge.set"
    defaults = {e.tag: e.text for e in action.find("defaults")}
    assert defaults == {"allow_any": "no", "allow_inactive": "no", "allow_active": "yes"}
    langs = {e.get("{http://www.w3.org/XML/1998/namespace}lang") for e in action.findall("message")}
    assert langs == {None, "de", "es", "fr", "it", "nl", "pl", "pt", "ru"}
    pkgbuild = (PKG / "pocketarch-charge" / "PKGBUILD").read_text()
    assert 'install -Dm644 org.plinius.charge.policy -t "$pkgdir/usr/share/polkit-1/actions"' in pkgbuild
    assert "polkit" in pkgbuild.split("depends=(")[1].split(")")[0]


def test_daemon_on_the_bus(charge, bus, polkit):
    from gi.repository import GLib
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    (d / "capacity").write_text("85\n")
    p = daemon(charge, bus.address)
    bus.wait_name("org.plinius.Charge")
    # At start the limit already stopped charging (85 % is above the stop level)
    assert (d / "charger/cmd_charge_disable").read_text() == "1\n"

    def get(prop):
        return bus.call("org.plinius.Charge", "/org/plinius/Charge", "org.freedesktop.DBus.Properties", "Get",
                        GLib.Variant("(ss)", ("org.plinius.Charge", prop)), "(v)")[0]

    assert (get("Limit"), get("FastCharge"), get("LimitStop"), get("LimitStart"), get("HasLimit")) == \
        (True, True, 80, 75, True)
    bus.call("org.plinius.Charge", "/org/plinius/Charge", "org.freedesktop.DBus.Properties", "Set",
             GLib.Variant("(ssv)", ("org.plinius.Charge", "Limit", GLib.Variant("b", False))))
    assert (d / "charger/cmd_charge_disable").read_text() == "0\n"
    assert get("Limit") is False
    bus.call("org.plinius.Charge", "/org/plinius/Charge", "org.freedesktop.DBus.Properties", "Set",
             GLib.Variant("(ssv)", ("org.plinius.Charge", "Limit", GLib.Variant("b", True))))
    assert (d / "charger/cmd_charge_disable").read_text() == "1\n"
    code, err, out = p.stop()
    assert code == 0
    # The changes were announced, and the stop never leaves the battery without charging
    assert "signal=('org.plinius.Charge', {'Limit': <false>}, [])" in out
    assert "signal=('org.plinius.Charge', {'Limit': <true>}, [])" in out
    assert (d / "charger/cmd_charge_disable").read_text() == "0\n"
    assert "limit=true" in (d / "settings").read_text()


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT"])
def test_daemon_signals_end_it(charge, bus, sig):
    import signal
    p = daemon(charge, bus.address)
    bus.wait_name("org.plinius.Charge")
    code, err, out = p.stop(getattr(signal, sig))
    assert code == 0


def test_daemon_without_its_name_stops_and_allows_charging(charge, bus):
    d, binary = charge
    (d / "charger/cmd_charge_disable").write_text("1\n")
    (d / "settings").write_text("[charge]\nlimit=true\n")
    (d / "capacity").write_text("78\n")
    first = daemon(charge, bus.address)
    bus.wait_name("org.plinius.Charge")
    second = daemon(charge, bus.address)
    # The second one ends by itself
    assert second.proc.wait(timeout=20) == 0
    err = second.stop()[1]
    assert "Lost or could not own org.plinius.Charge" in err
    first.stop()
    assert (d / "charger/cmd_charge_disable").read_text() == "0\n"


def test_daemon_without_a_bus(charge, tmp_path):
    d, binary = charge
    (d / "settings").write_text("[charge]\nlimit=true\n")
    (d / "capacity").write_text("95\n")
    p = daemon(charge, f"unix:path={tmp_path}/no-bus")
    code = p.proc.wait(timeout=20)
    assert code == 0
    assert "Lost or could not own" in p.stop()[1]
    # It stopped charging at start, but leaves the battery charging when it goes
    assert (d / "charger/cmd_charge_disable").read_text() == "0\n"


# ---- Qualcomm's charger with Motorola's switches (Edge 50 Ultra) ----

@pytest.fixture
def qcom(charge):
    """No MediaTek charger; Motorola's limit switch (write only on the phone) and tx_mode"""
    d, binary = charge
    shutil.rmtree(d / "charger")
    (d / "enabletx").unlink()
    (d / "qcom").mkdir()
    (d / "qcom/force_charging_disable").write_text("")
    (d / "qcom/tx_mode").write_text("0\n")
    return d, binary


def test_qcom_limit_through_motorola_switch(qcom):
    d, binary = qcom
    (d / "settings").write_text("[charge]\nlimit=true\n")
    out = binary("start", "cap=50", "cap=79", "cap=80", "cap=81", "cap=76", "cap=75", "cap=80").stdout
    assert [s.split()[0] for s in states(out)] == ["stopped:0", "stopped:0", "stopped:1", "stopped:1",
                                                   "stopped:1", "stopped:0", "stopped:1"]
    assert [s.split()[1] for s in states(out)] == ["disable:0", "disable:0", "disable:1", "disable:1",
                                                   "disable:1", "disable:0", "disable:1"]
    # No fast charging switch on this charger
    assert state(out, "cap=50").endswith("fast:-")


def test_qcom_switch_is_never_read(qcom):
    d, binary = qcom
    # On the phone the file can only be written: a stop left by a crashed run is not seen, so the
    # start writes "allowed" without a limit
    f = d / "qcom/force_charging_disable"
    f.write_text("1\n")
    f.chmod(0o200)
    try:
        (d / "capacity").write_text("90\n")
        out = binary("start").stdout
        assert state(out, "start").startswith("stopped:0 disable:-")
    finally:
        f.chmod(0o644)
    assert f.read_text() == "0\n"


def test_qcom_unknown_switch_is_written_at_the_end(qcom):
    d, binary = qcom
    # Between the levels nothing is decided at start; the end still allows charging
    (d / "settings").write_text("[charge]\nlimit=true\n")
    (d / "capacity").write_text("78\n")
    out = binary("start", "stop").stdout
    assert state(out, "start") == "stopped:0 disable: fast:-"
    assert state(out, "stop").startswith("stopped:0 disable:0")


def test_qcom_properties(qcom):
    d, binary = qcom
    out = kv(binary("get:HasLimit", "get:HasFastCharge", "get:HasReverseCharge").stdout)
    assert (out["get:HasLimit"], out["get:HasFastCharge"], out["get:HasReverseCharge"]) == \
        ("true", "false", "true")


def test_qcom_reverse_charging_is_off_at_start(qcom):
    d, binary = qcom
    (d / "qcom/tx_mode").write_text("1\n")
    (d / "capacity").write_text("80\n")
    out = binary("start").stdout
    assert reverse(out, "start") == "reverse:0 tx:0 check:0"


def test_qcom_reverse_charging_ended_by_the_firmware(qcom):
    d, binary = qcom
    (d / "capacity").write_text("80\n")
    out = binary("start", "set:ReverseCharge:1", "notify", "tx=0\n", "notify").stdout
    assert reverse(out, "set:ReverseCharge:1") == "reverse:1 tx:1 check:1"
    # Watched while on; a notification with the chip still sending changes nothing
    lines = out.splitlines()
    first = lines.index("watched=1")
    assert [line for line in lines[first:] if line.startswith("R notify ")][0] == \
        "R notify reverse:1 tx:1 check:1"
    # The firmware ended it: off here too, announced, no longer watched
    assert reverse(out, "notify") == "reverse:0 tx:0 check:0"
    assert out.index("'ReverseCharge': <true>") < out.index("'ReverseCharge': <false>")


def test_qcom_reverse_charging_end_found_by_the_level_check(qcom):
    d, binary = qcom
    (d / "capacity").write_text("80\n")
    out = binary("set:ReverseCharge:1", "tx=0\n", "cap=70", "notify").stdout
    # A lost notification: the minute's check notices it
    assert reverse(out, "cap=70") == "reverse:0 tx:0 check:0"
    assert "watched=0" in out


def test_qcom_reverse_watch_without_a_readable_switch(qcom):
    d, binary = qcom
    (d / "capacity").write_text("80\n")
    (d / "qcom/tx_mode").chmod(0o200)
    try:
        r = binary("set:ReverseCharge:1", "notify")
    finally:
        (d / "qcom/tx_mode").chmod(0o644)
    # Switched on all the same, only not watched; the level check still covers it
    assert reverse(r.stdout, "set:ReverseCharge:1").startswith("reverse:1")
    assert "watched=0" in r.stdout
    assert "Cannot open" in r.stderr


def test_qcom_unreadable_notification_changes_nothing(qcom):
    d, binary = qcom
    (d / "capacity").write_text("80\n")
    r = binary("set:ReverseCharge:1", "notify-unreadable")
    assert reverse(r.stdout, "notify-unreadable") == "reverse:1 tx:1 check:1"
    assert "Reading" in r.stderr and "tx_mode failed" in r.stderr


def test_mediatek_reverse_charging_is_not_taken_as_ended(charge):
    d, binary = charge
    # The Qi chip of the Plinius does not end it by itself: what it reads is not taken as an end
    (d / "capacity").write_text("80\n")
    out = binary("set:ReverseCharge:1", "tx=0\n", "cap=70", "notify").stdout
    assert reverse(out, "cap=70") == "reverse:1 tx:0 check:1"
    assert "watched=0" in out


def test_charger_driver_that_comes_late(charge):
    d, binary = charge
    shutil.rmtree(d / "charger")
    (d / "enabletx").unlink()
    out = kv(binary("get:HasLimit", "qcom-up", "get:HasReverseCharge").stdout)
    # Nothing at first, Motorola's charger once its driver is there
    assert out["get:HasLimit"] == "false"
    assert out["get:HasReverseCharge"] == "true"


def test_qcom_daemon_on_the_bus(qcom, bus):
    d, binary = qcom
    (d / "settings").write_text("[charge]\nlimit=true\n")
    (d / "capacity").write_text("85\n")
    p = daemon(qcom, bus.address)
    bus.wait_name("org.plinius.Charge")
    assert (d / "qcom/force_charging_disable").read_text() == "1\n"
    code, err, out = p.stop()
    assert code == 0
    assert (d / "qcom/force_charging_disable").read_text() == "0\n"


# ---- MediaTek's charger with only the command file (Edge 50 Neo) ----

@pytest.fixture
def neo(charge):
    """MediaTek's driver without cmd_charge_disable: current_cmd holds "<current limits lifted> <stopped>\""""
    d, binary = charge
    shutil.rmtree(d / "charger")
    (d / "enabletx").unlink()
    (d / "current_cmd").write_text("0 0\n")
    return d, binary


def test_neo_limit_through_the_command_file(neo):
    d, binary = neo
    (d / "settings").write_text("[charge]\nlimit=true\n")
    out = binary("start", "cap=50", "cap=80", "cap=76", "cap=75", "cap=80", "stop").stdout
    # The first number, which lifts the current limits, stays 0
    assert states(out) == ["stopped:0 disable:0 0 fast:-", "stopped:1 disable:0 1 fast:-",
                           "stopped:1 disable:0 1 fast:-", "stopped:0 disable:0 0 fast:-",
                           "stopped:1 disable:0 1 fast:-"]
    assert state(out, "stop") == "stopped:0 disable:0 0 fast:-"


@pytest.mark.parametrize("before,limit,after", [
    ("0 1\n", "true", "stopped:1 disable:0 1"),   # a stop of the previous run is kept between the levels
    ("0 1\n", "false", "stopped:0 disable:0 0"),  # and lifted without a limit
    ("1 0\n", "true", "stopped:0 disable:1 0"),   # the first number is not the stop
    ("1\n", "true", "stopped:0 disable:1"),       # not the driver's format: not taken as a stop
])
def test_neo_state_read_at_start(neo, before, limit, after):
    d, binary = neo
    (d / "settings").write_text(f"[charge]\nlimit={limit}\n")
    (d / "current_cmd").write_text(before)
    (d / "capacity").write_text("78\n")
    assert state(binary("start").stdout, "start") == after + " fast:-"


def test_neo_properties(neo):
    d, binary = neo
    out = binary("get:HasLimit", "get:HasFastCharge", "get:HasReverseCharge", "set:ReverseCharge:1").stdout
    values = kv(out)
    assert (values["get:HasLimit"], values["get:HasFastCharge"], values["get:HasReverseCharge"]) == \
        ("true", "false", "false")
    assert "set:ReverseCharge:1=0" in out


def test_plinius_keeps_its_own_switch(charge):
    d, binary = charge
    # Its driver has the command file as well: left alone
    (d / "current_cmd").write_text("0 0\n")
    (d / "settings").write_text("[charge]\nlimit=true\n")
    out = binary("start", "cap=85").stdout
    assert states(out) == ["stopped:1 disable:1 fast:1"]
    assert (d / "current_cmd").read_text() == "0 0\n"
