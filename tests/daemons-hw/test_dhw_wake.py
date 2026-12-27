# plinius-wake: when a pick-up, a tilt out of lying flat or a double tap wakes the screen
# (screen state from DRM and the always-on display flag, hold time while flat), the wake key
# written to uinput, the touch chip's gesture mode (FocalTech's on the Plinius, Motorola's
# touchscreen_mmi with its "double-tap" input device on the Edge 50 Ultra) and the settings. The
# proximity check talks
# to sensor-proxy-bridge over D-Bus and is not run here (no sensors proxy: wakes at once).

import functools
import os
import shutil
import struct

import pytest

from dhw_harness import PKG, build_harness, kv, run, sandboxed_source

SRC = PKG / "pocketarch-wake" / "plinius-wake.c"

HARNESS = r"""
#define _GNU_SOURCE
#include <unistd.h>
#include <fcntl.h>
#include <glib.h>
#include <gio/gio.h>
#include <stdio.h>
#include <stdlib.h>
#include <linux/input.h>
static gint64 fake_now;
#define g_get_monotonic_time() (fake_now)
static gboolean fake_emit_signal(GDBusConnection *c, const char *dest, const char *path, const char *iface,
				 const char *name, GVariant *params, GError **error)
{
	gchar *text = g_variant_print(g_variant_ref_sink(params), FALSE);
	printf("signal=%s\n", text);
	g_free(text);
	g_variant_unref(params);
	return TRUE;
}
#define g_dbus_connection_emit_signal fake_emit_signal
#define main real_main
#include "plinius-wake.c"
#undef main

static int key_rd = -1;

static void keys(void)
{
	/* A wake is a press and a release of KEY_WAKEUP, each with its SYN_REPORT */
	struct input_event ev[2];
	int presses = 0, releases = 0;
	while (read(key_rd, ev, sizeof ev) == sizeof ev)
		if (ev[0].type == EV_KEY && ev[0].code == KEY_WAKEUP && ev[1].type == EV_SYN &&
		    ev[1].code == SYN_REPORT)
			ev[0].value ? presses++ : releases++;
	printf("wake-keys=%d\n", presses == releases ? presses : -1);
}

int main(int argc, char **argv)
{
	int p[2];
	if (pipe2(p, O_NONBLOCK) < 0)
		abort();
	key_rd = p[0];
	self.uinput_fd = p[1];
	self.watchers = g_hash_table_new(g_str_hash, g_str_equal);
	for (int i = 1; i < argc; i++) {
		g_auto(GStrv) a = g_strsplit(argv[i], ":", -1);
		if (!strcmp(a[0], "tilt-setting")) {
			self.tilt = atoi(a[1]);
		} else if (!strcmp(a[0], "brighten")) {
			self.brighten = atoi(a[1]);
		} else if (!strcmp(a[0], "claimed")) {
			self.accelerometer_claimed = atoi(a[1]);
		} else if (!strcmp(a[0], "picked-up")) {
			on_bridge_signal(NULL, NULL, "PickedUp", NULL, NULL);
			keys();
		} else if (!strcmp(a[0], "screen")) {
			printf("screen=%d\n", screen_on());
		} else if (!strcmp(a[0], "accel")) {
			/* accel:<ms>:<tilt>: AccelerometerTilt changed at that time */
			fake_now = g_ascii_strtoll(a[1], NULL, 10) * 1000;
			GVariantBuilder b;
			g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
			g_variant_builder_add(&b, "{sv}", "AccelerometerTilt", g_variant_new_string(a[2]));
			g_autoptr(GVariant) changed = g_variant_ref_sink(g_variant_builder_end(&b));
			on_sensors_properties_changed(NULL, changed, NULL, NULL);
			printf("at %s ", a[1]);
			keys();
		} else if (!strcmp(a[0], "double-tap")) {
			self.double_tap = atoi(a[1]);
			apply_double_tap();
			printf("tap: dir=%d fd=%d rescan=%d\n", self.touch_dir != NULL, self.tap_fd >= 0,
			       self.rescan_source != 0);
		} else if (!strcmp(a[0], "tap-event")) {
			on_double_tap(self.tap_fd, G_IO_PRI, NULL);
			keys();
		} else if (!strcmp(a[0], "mmi-event")) {
			/* Motorola's input device has events to read */
			on_mmi_event(self.tap_fd, G_IO_IN, NULL);
			keys();
		} else if (!strcmp(a[0], "mmi-gone")) {
			on_mmi_event(self.tap_fd, G_IO_HUP, NULL);
		} else if (!strcmp(a[0], "mmi-state")) {
			printf("mmi: input=%s fd=%d rescan=%d\n", self.mmi_input ? strrchr(self.mmi_input, '/') + 1 : "-",
			       self.tap_fd >= 0, self.rescan_source != 0);
		} else if (!strcmp(a[0], "load")) {
			load_settings();
			printf("settings=%d %d %d\n", self.double_tap, self.tilt, self.brighten);
		} else if (!strcmp(a[0], "set")) {
			GError *error = NULL;
			gboolean ok = on_set_property(NULL, NULL, NULL, NULL, a[1], g_variant_new_boolean(atoi(a[2])),
						      &error, NULL);
			printf("set %s=%d\n", a[1], ok);
			g_clear_error(&error);
		} else if (!strcmp(a[0], "get")) {
			GError *error = NULL;
			g_autoptr(GVariant) v = on_get_property(NULL, NULL, NULL, NULL, a[1], &error, NULL);
			g_autofree char *text = v ? g_variant_print(v, FALSE) : g_strdup("error");
			printf("get %s=%s\n", a[1], text);
			g_clear_error(&error);
		}
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("wake")
    sandboxed_source(SRC, d, [
        ("/var/lib/plinius-wake/settings", d / "settings"),
        ("/sys/bus/spi/devices", d / "spi"),
        ("/sys/class/drm", d / "drm"),
        ("/run/user/*", f"{d}/run-user/*"),
        ("/dev/uinput", d / "uinput"),
        ("/sys/class/touchscreen/primary", d / "mmi"),
        ("/sys/class/input", d / "input"),
        ("/dev/input", d / "devinput"),
    ])
    exe = build_harness(d, "wake", HARNESS, pkgs=("gio-unix-2.0",))
    return d, functools.partial(run, exe)


@pytest.fixture
def wake(built):
    d, binary = built
    for sub in ("spi", "drm", "run-user", "mmi", "input", "devinput"):
        shutil.rmtree(d / sub, ignore_errors=True)
    (d / "settings").unlink(missing_ok=True)
    (d / "drm/card0").mkdir(parents=True)          # no dpms: the card itself
    (d / "drm/card0-DSI-1").mkdir()
    (d / "run-user/1000").mkdir(parents=True)
    return d, binary


def screen(d, state):
    (d / "drm/card0-DSI-1/dpms").write_text(state + "\n")


def wake_keys(out):
    return [int(line.split("wake-keys=")[1]) for line in out.splitlines() if "wake-keys=" in line]


def test_screen_state(wake):
    d, binary = wake
    assert kv(binary("screen").stdout)["screen"] == "0"     # unknown counts as off
    screen(d, "On")
    assert kv(binary("screen").stdout)["screen"] == "1"
    (d / "run-user/1000/plinius-aod").write_text("")
    assert kv(binary("screen").stdout)["screen"] == "0"     # always-on display: off


@pytest.mark.parametrize("state,tilt,brighten,woken", [
    ("Off", 1, 0, 1),   # screen off: Tilt wakes
    ("Off", 0, 1, 0),   # PickUpBrighten does not switch the screen on
    ("On", 0, 1, 1),    # screen on (dimmed): the pick-up counts as activity
    ("On", 1, 0, 0),
    ("Off", 0, 0, 0),
])
def test_pick_up(wake, state, tilt, brighten, woken):
    d, binary = wake
    screen(d, state)
    assert wake_keys(binary(f"tilt-setting:{tilt}", f"brighten:{brighten}", "picked-up").stdout) == [woken]


@pytest.mark.parametrize("state", ["On", "Off"])
def test_pick_up_ends_the_always_on_display(wake, state):
    d, binary = wake
    # dpms goes Off and On with each new picture of the always-on display: either way it ends
    screen(d, state)
    (d / "run-user/1000/plinius-aod").write_text("")
    assert wake_keys(binary("tilt-setting:0", "brighten:1", "picked-up").stdout) == [1]
    assert wake_keys(binary("tilt-setting:1", "brighten:0", "picked-up").stdout) == [1]
    assert wake_keys(binary("tilt-setting:0", "brighten:0", "picked-up").stdout) == [0]


def test_tilt_fallback_hold_time(wake):
    d, binary = wake
    screen(d, "Off")
    out = binary("tilt-setting:1", "claimed:1",
                 "accel:1000:face-up", "accel:2000:vertical",            # flat only 1 s
                 "accel:3000:face-up", "accel:3500:face-up",            # still flat, since 3000
                 "accel:4600:tilted-up",                                # 1.6 s: wakes
                 "accel:5000:vertical").stdout                           # not flat before
    assert wake_keys(out) == [0, 0, 0, 0, 1, 0]


def test_tilt_fallback_only_while_claimed(wake):
    d, binary = wake
    screen(d, "Off")
    out = binary("tilt-setting:1", "claimed:0", "accel:0:face-up", "accel:5000:vertical").stdout
    assert wake_keys(out) == [0, 0]


def test_tilt_fallback_off_without_settings(wake):
    d, binary = wake
    screen(d, "Off")
    out = binary("claimed:1", "accel:0:face-up", "accel:5000:vertical").stdout
    assert wake_keys(out) == [0, 0]


def touch(d):
    t = d / "spi/spi0.0"
    t.mkdir(parents=True)
    (t / "fts_gesture_mode").write_text("0")
    (t / "double_tap_pressed").write_text("0")
    return t


def test_double_tap(wake):
    d, binary = wake
    t = touch(d)
    (d / "spi/spi1.0").mkdir()        # another SPI device without the attributes
    out = binary("double-tap:1", "tap-event").stdout
    assert "tap: dir=1 fd=1 rescan=0" in out
    assert wake_keys(out) == [0]
    assert (t / "fts_gesture_mode").read_text() == "1"
    (t / "double_tap_pressed").write_text("1")
    out = binary("double-tap:1", "tap-event", "double-tap:0").stdout
    assert wake_keys(out) == [1]
    assert "tap: dir=1 fd=0 rescan=0" in out
    # Switched off: the chip leaves gesture mode
    assert (t / "fts_gesture_mode").read_text() == "0"


def test_double_tap_without_touch_driver_rescans(wake):
    d, binary = wake
    out = binary("double-tap:1", "get:HasDoubleTap").stdout
    assert "tap: dir=0 fd=0 rescan=1" in out
    assert kv(out)["get HasDoubleTap"] == "false"


def mmi_touch(d, supported="07", events=b""):
    """Motorola's touch class device and its gesture input device (event9) among others"""
    (d / "mmi").mkdir()
    (d / "mmi/gesture").write_text(supported + "\n")
    for n, name in (("event2", "pmic_pwrkey"), ("event9", "double-tap"), ("event10", "goodix_ts")):
        (d / "input" / n / "device").mkdir(parents=True)
        (d / "input" / n / "device/name").write_text(name + "\n")
    (d / "input/mice").mkdir()
    (d / "devinput").mkdir()
    (d / "devinput/event9").write_bytes(events)


def ev(kind, code, value):
    """struct input_event on a 64-bit system"""
    return struct.pack("llHHi", 0, 0, kind, code, value)


EV_SYN, EV_KEY, BTN_TRIGGER_HAPPY3, BTN_TRIGGER_HAPPY6 = 0, 1, 0x2c2, 0x2c5


def test_mmi_double_tap(wake):
    d, binary = wake
    # A single tap and a zero tap (other keys of the same device), then a double tap
    mmi_touch(d, events=ev(EV_KEY, BTN_TRIGGER_HAPPY3, 1) + ev(EV_SYN, 0, 0) + ev(EV_KEY, BTN_TRIGGER_HAPPY3, 0)
              + ev(EV_KEY, 0x2c3, 1) + ev(EV_KEY, BTN_TRIGGER_HAPPY6, 1) + ev(EV_SYN, 0, 0)
              + ev(EV_KEY, BTN_TRIGGER_HAPPY6, 0) + ev(EV_SYN, 0, 0))
    out = binary("get:HasDoubleTap", "double-tap:1", "mmi-state", "mmi-event").stdout
    assert kv(out)["get HasDoubleTap"] == "true"
    assert "mmi: input=event9 fd=1 rescan=0" in out
    # The driver's switch: 0x31, in decimal, before the display goes off
    assert (d / "mmi/gesture").read_text() == "49"
    assert wake_keys(out) == [1]
    # Read, the driver's file gives the supported gestures again, whatever was written
    (d / "mmi/gesture").write_text("07\n")
    out = binary("double-tap:1", "double-tap:0", "mmi-state").stdout
    assert "mmi: input=event9 fd=0 rescan=0" in out
    assert (d / "mmi/gesture").read_text() == "48"


def test_mmi_panel_without_double_tap(wake):
    d, binary = wake
    mmi_touch(d, supported="03")
    out = binary("get:HasDoubleTap", "double-tap:1", "mmi-state").stdout
    assert kv(out)["get HasDoubleTap"] == "false"
    assert "mmi: input=- fd=0 rescan=1" in out
    assert (d / "mmi/gesture").read_text() == "03\n"


def test_mmi_switch_not_writable_yet_rescans(wake):
    d, binary = wake
    mmi_touch(d)
    (d / "mmi/gesture").chmod(0o444)
    try:
        r = binary("double-tap:1", "mmi-state")
    finally:
        (d / "mmi/gesture").chmod(0o644)
    # Until the container's init gives it back to root: tried again
    assert "mmi: input=event9 fd=0 rescan=1" in r.stdout
    assert "Cannot write" in r.stderr


def test_mmi_input_device_that_cannot_be_opened(wake):
    d, binary = wake
    mmi_touch(d)
    (d / "devinput/event9").unlink()
    r = binary("double-tap:1", "mmi-state")
    assert "mmi: input=event9 fd=0 rescan=1" in r.stdout
    assert "Cannot open" in r.stderr


def test_mmi_input_device_gone_with_the_touch_module(wake):
    d, binary = wake
    mmi_touch(d)
    r = binary("double-tap:1", "mmi-gone", "mmi-state")
    # Looked for again, under whatever number it comes back
    assert "mmi: input=- fd=0 rescan=1" in r.stdout
    assert "is gone" in r.stderr


def test_focaltech_comes_first(wake):
    d, binary = wake
    t = touch(d)
    mmi_touch(d)
    out = binary("double-tap:1", "mmi-state").stdout
    assert "tap: dir=1 fd=1 rescan=0" in out and "mmi: input=- fd=1 rescan=0" in out
    assert (t / "fts_gesture_mode").read_text() == "1"
    assert (d / "mmi/gesture").read_text() == "07\n"


def test_settings(wake):
    d, binary = wake
    touch(d)
    out = binary("set:Tilt:1", "set:PickUpBrighten:1", "set:HasTilt:1").stdout
    k = kv(out)
    assert k["set Tilt"] == "1" and k["set PickUpBrighten"] == "1"
    assert k["set HasTilt"] == "0"          # read-only
    assert "'Tilt': <true>" in out
    text = (d / "settings").read_text()
    assert "tilt=true" in text and "pick-up-brighten=true" in text and "double-tap=false" in text
    assert kv(binary("load").stdout)["settings"] == "0 1 1"
    assert kv(binary("get:HasDoubleTap").stdout)["get HasDoubleTap"] == "true"


# ---- The service as it runs: main(), its D-Bus object, sensor-proxy-bridge behind proxies ----
#
# fakes/dhw_scripted_gdbus.h stands in for the bus and the proxies of net.hadess.SensorProxy and
# org.plinius.SensorProxyBridge; the main loop runs the script after "--". The uinput device is a
# plain file: its ioctls are printed and succeed (unless scripted to fail), the wake keys land in
# the file, so a test counts them there.

SERVICE = r"""
#define G_DISABLE_CAST_CHECKS
#include <errno.h>
#include <fcntl.h>
#include <glib.h>
#include <gio/gio.h>
#include <linux/uinput.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <unistd.h>
#include "dhw_scripted_gdbus.h"

static gint64 fake_now;
#define g_get_monotonic_time() (fake_now)

static void script_loop(GMainLoop *loop);
#define g_main_loop_run script_loop

/* uinput: printed; fails for the request named in ioctl_fails */
static unsigned long ioctl_fails;
static int fake_ioctl(int fd, unsigned long request, ...)
{
	const char *name = request == UI_SET_EVBIT ? "UI_SET_EVBIT" : request == UI_SET_KEYBIT ? "UI_SET_KEYBIT"
			 : request == UI_DEV_SETUP ? "UI_DEV_SETUP" : request == UI_DEV_CREATE ? "UI_DEV_CREATE"
			 : request == UI_DEV_DESTROY ? "UI_DEV_DESTROY" : "?";
	printf("ioctl %s\n", name);
	if (request == ioctl_fails) {
		errno = ENOTTY;
		return -1;
	}
	return 0;
}
#define ioctl fake_ioctl

/* The always-on display's flag: a monitor that cannot be had */
static gboolean monitor_fails;
static GFileMonitor *fake_file_monitor(GFile *file, GFileMonitorFlags flags, GCancellable *cancellable,
				       GError **error)
{
	if (monitor_fails) {
		g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED, "not supported");
		return NULL;
	}
	return g_file_monitor_file(file, flags, cancellable, error);
}
#define g_file_monitor_file fake_file_monitor

#define main real_main
#include "plinius-wake.c"
#undef main
#undef g_main_loop_run
#undef ioctl
#undef g_file_monitor_file

static char **script;
static const char *uinput_path;
static long keys_seen;

static gboolean quit_loop(gpointer loop)
{
	g_main_loop_quit(loop);
	return G_SOURCE_REMOVE;
}

static void run_for(unsigned ms)
{
	GMainLoop *loop = g_main_loop_new(NULL, FALSE);
	g_timeout_add(ms, quit_loop, loop);
	g_main_loop_run(loop);
	g_main_loop_unref(loop);
}

/* Wake keys written since the last look: presses with their release and SYN_REPORTs */
static void keys(void)
{
	g_autofree char *data = NULL;
	gsize len = 0;
	g_file_get_contents(uinput_path, &data, &len, NULL);
	const struct input_event *ev = (const struct input_event *)data;
	long n = len / sizeof *ev, presses = 0, releases = 0, bad = 0;
	for (long i = keys_seen; i + 1 < n; i += 2) {
		if (ev[i].type != EV_KEY || ev[i].code != KEY_WAKEUP || ev[i + 1].type != EV_SYN)
			bad++;
		else
			ev[i].value ? presses++ : releases++;
	}
	keys_seen = n;
	printf("wake-keys=%ld\n", bad || presses != releases ? -1 : presses);
}

static const char *state_word = "state";
static void print_state(void)
{
	printf("%s tap=%d fd=%d rescan=%d accel=%d pickup=%d display=%d proximity=%d\n", state_word, self.double_tap,
	       self.tap_fd >= 0, self.rescan_source != 0, self.accelerometer_claimed, self.pick_up_claimed,
	       self.display_on, self.proximity_source != 0);
}

static gboolean lose_name(gpointer data)
{
	sg_lose_name();
	return G_SOURCE_REMOVE;
}

#define SENSORS "net.hadess.SensorProxy"
#define BRIDGE "org.plinius.SensorProxyBridge"

static const char *iface_of(const char *s)
{
	return !strcmp(s, "bridge") ? BRIDGE : SENSORS;
}

static void command(const char *a)
{
	g_auto(GStrv) w = g_strsplit(a, ":", 3);
	if (!strcmp(w[0], "reply")) {
		g_auto(GStrv) kv = g_strsplit(a + 6, "=", 2);
		sg_reply(kv[0], kv[1]);
	} else if (!strcmp(w[0], "prop") || !strcmp(w[0], "changed")) {
		/* prop:<sensors|bridge>:<Name>=<value> */
		g_auto(GStrv) kv = g_strsplit(w[2], "=", 2);
		if (!strcmp(w[0], "prop"))
			sg_proxy_prop(iface_of(w[1]), kv[0], kv[1]);
		else
			sg_proxy_changed(iface_of(w[1]), kv[0], kv[1]);
	} else if (!strcmp(w[0], "owner")) {
		sg_proxy_owner(iface_of(w[1]), strcmp(w[2], "-") ? w[2] : NULL);
		print_state();
	} else if (!strcmp(w[0], "proxy-fail")) {
		sg_proxy_fails = g_strdup(iface_of(w[1]));
	} else if (!strcmp(w[0], "picked-up")) {
		sg_proxy_signal(BRIDGE, "PickedUp");
	} else if (!strcmp(w[0], "now")) {
		fake_now = g_ascii_strtoll(w[1], NULL, 10) * 1000;
	} else if (!strcmp(w[0], "display")) {
		g_autofree char *params = g_strdup_printf("(%s,)", w[1]);
		sg_invoke("/org/plinius/Wake", "org.plinius.Wake", ":1.3", "SetDisplay", params);
		print_state();
	} else if (!strcmp(w[0], "watch")) {
		/* watch:<unique name without its colon>:<true|false> */
		g_autofree char *sender = g_strconcat(":", w[1], NULL);
		g_autofree char *params = g_strdup_printf("(%s,)", w[2]);
		sg_invoke("/org/plinius/Wake", "org.plinius.Wake", sender, "WatchPickUp", params);
		print_state();
	} else if (!strcmp(w[0], "vanish")) {
		g_autofree char *sender = g_strconcat(":", w[1], NULL);
		sg_vanish(sender);
		print_state();
	} else if (!strcmp(w[0], "covered")) {
		sg_invoke("/org/plinius/Wake", "org.plinius.Wake", ":1.4", "IsCovered", NULL);
	} else if (!strcmp(w[0], "get")) {
		sg_get("/org/plinius/Wake", "org.plinius.Wake", w[1]);
	} else if (!strcmp(w[0], "set")) {
		g_auto(GStrv) kv = g_strsplit(w[1], "=", 2);
		sg_set("/org/plinius/Wake", "org.plinius.Wake", kv[0], kv[1]);
		print_state();
	} else if (!strcmp(w[0], "run")) {
		run_for(atoi(w[1]));
	} else if (!strcmp(w[0], "keys")) {
		keys();
	} else if (!strcmp(w[0], "state")) {
		print_state();
	} else if (!strcmp(w[0], "lose-name")) {
		/* From the running loop, as GDBus calls it: the loop ends */
		g_idle_add(lose_name, NULL);
		g_main_loop_run(self.loop);
		printf("loop quit\n");
	} else if (!strcmp(w[0], "sigterm")) {
		raise(SIGTERM);
		g_main_loop_run(self.loop);
		printf("loop quit\n");
	} else if (!strcmp(w[0], "rescan")) {
		printf("rescan=%s\n", rescan_touch(NULL) ? "continue" : "remove");
	} else if (!strcmp(w[0], "touch")) {
		/* touch:<dir>: the touch module came, with its attributes */
		g_mkdir_with_parents(w[1], 0755);
		g_autofree char *mode = g_build_filename(w[1], "fts_gesture_mode", NULL);
		g_autofree char *tap = g_build_filename(w[1], "double_tap_pressed", NULL);
		g_file_set_contents(mode, "0", -1, NULL);
		g_file_set_contents(tap, "0", -1, NULL);
	} else if (!strcmp(w[0], "tap-event")) {
		on_double_tap(self.tap_fd, G_IO_PRI, NULL);
		keys();
	} else if (!strcmp(w[0], "glove-file") || !strcmp(w[0], "glove-reset")) {
		/* glove-file:<dir>: what the driver holds; glove-reset:<dir>: the chip forgot it */
		g_autofree char *path = g_build_filename(w[1], "fts_glove_mode", NULL);
		g_autofree char *text = NULL;
		if (!strcmp(w[0], "glove-reset"))
			g_file_set_contents(path, "0", -1, NULL);
		printf("glove-file=%s\n", g_file_get_contents(path, &text, NULL, NULL) ? text : "-");
	} else if (!strcmp(w[0], "tap-fd-bad")) {
		/* The attribute went away under the open fd: reads fail */
		dup2(open("/dev/null", O_WRONLY), self.tap_fd);
		on_double_tap(self.tap_fd, G_IO_PRI, NULL);
	} else if (!strcmp(w[0], "uinput-bad")) {
		close(self.uinput_fd);
	} else if (!strcmp(w[0], "monitor-fails")) {
		monitor_fails = TRUE;
	} else if (!strcmp(w[0], "mkdir")) {
		g_mkdir_with_parents(w[1], 0700);
	} else if (!strcmp(w[0], "file")) {
		g_file_set_contents(w[1], "", 0, NULL);
	} else if (!strcmp(w[0], "rm")) {
		g_unlink(w[1]);
	} else {
		g_error("unknown command %s", a);
	}
	fflush(stdout);
}

static void script_loop(GMainLoop *loop)
{
	while (g_main_context_iteration(NULL, FALSE))
		;
	print_state();
	for (; script && *script; script++)
		command(*script);
}

int main(int argc, char **argv)
{
	uinput_path = argv[1];
	if (argv[2] && g_str_has_prefix(argv[2], "ioctl-fails:"))
		ioctl_fails = !strcmp(argv[2] + 12, "UI_DEV_CREATE") ? UI_DEV_CREATE : UI_SET_EVBIT;
	script = argv + 2;
	if (ioctl_fails)
		script++;
	while (*script && strcmp(*script, "start")) {
		command(*script);
		script++;
	}
	if (*script)
		script++;
	int r = real_main();
	state_word = "final";
	print_state();
	return r;
}
"""


@pytest.fixture(scope="module")
def service_built(tmp_path_factory):
    d = tmp_path_factory.mktemp("wake-service")
    sandboxed_source(SRC, d, [
        ("/var/lib/plinius-wake/settings", d / "settings"),
        ("/sys/bus/spi/devices", d / "spi"),
        ("/sys/class/drm", d / "drm"),
        ("/run/user/*", f"{d}/run-user/*"),
        ("/dev/uinput", d / "uinput"),
        ("/sys/class/touchscreen/primary", d / "mmi"),
        ("/sys/class/input", d / "input"),
        ("/dev/input", d / "devinput"),
    ])
    exe = build_harness(d, "wake_service", SERVICE, pkgs=("gio-unix-2.0",))
    return d, lambda *args, **kw: run(exe, d / "uinput", *args, **kw)


@pytest.fixture
def service(service_built):
    d, binary = service_built
    for sub in ("spi", "drm", "run-user", "mmi", "input", "devinput"):
        shutil.rmtree(d / sub, ignore_errors=True)
    (d / "settings").unlink(missing_ok=True)
    (d / "uinput").write_bytes(b"")
    (d / "drm/card0-DSI-1").mkdir(parents=True)
    (d / "drm/card0-DSI-1/dpms").write_text("Off\n")
    (d / "run-user/1000").mkdir(parents=True)
    return d, binary


def state_lines(out):
    return [dict(x.split("=") for x in line.split()[1:]) for line in out.splitlines() if line.startswith("state ")]


PICKUP = ("prop:bridge:HasPickUp=true",)
ACCEL = ("prop:sensors:HasAccelerometer=true",)
CLAIMS_OK = ("reply:ClaimPickUp=()", "reply:ReleasePickUp=()", "reply:ClaimAccelerometer=()",
             "reply:ReleaseAccelerometer=()")


def test_service_start_and_stop(service):
    d, binary = service
    (d / "settings").write_text("[wake]\ndouble-tap=false\ntilt=true\npick-up-brighten=false\n")
    r = binary(*PICKUP, *CLAIMS_OK, "start", "sigterm")
    out = r.stdout
    # The uinput device with KEY_WAKEUP, the object and both proxies on the bridge's name
    assert out.index("ioctl UI_SET_EVBIT") < out.index("ioctl UI_SET_KEYBIT") < out.index("ioctl UI_DEV_CREATE")
    assert "own-name system org.plinius.Wake" in out
    assert "register /org/plinius/Wake org.plinius.Wake" in out
    assert "proxy net.hadess.SensorProxy /net/hadess/SensorProxy net.hadess.SensorProxy" in out
    assert "proxy net.hadess.SensorProxy /net/hadess/SensorProxy org.plinius.SensorProxyBridge" in out
    # Tilt on from the settings: the pick-up gesture is claimed (not the accelerometer)
    first = state_lines(out)[0]
    assert first["pickup"] == "1" and first["accel"] == "0" and first["display"] == "0"
    assert "Pick-up detection on (PickUp)" in r.stderr
    # SIGTERM: the loop ends, the gesture is released, the device destroyed
    assert out.index("proxy-call-sync org.plinius.SensorProxyBridge ReleasePickUp") > out.index("ClaimPickUp")
    final = [line for line in out.splitlines() if line.startswith("final ")]
    assert "pickup=0" in final[0]
    assert "unown-name 7" in out and out.rstrip().splitlines()[-2] == "ioctl UI_DEV_DESTROY"
    assert r.returncode == 0


def test_service_name_lost_ends_the_loop(service):
    d, binary = service
    r = binary("start", "lose-name")
    assert "Lost or could not own org.plinius.Wake" in r.stderr
    assert "loop quit" in r.stdout
    assert "ioctl UI_DEV_DESTROY" in r.stdout


@pytest.mark.parametrize("failing", ["UI_SET_EVBIT", "UI_DEV_CREATE"])
def test_service_without_uinput(service, failing):
    d, binary = service
    r = binary(f"ioctl-fails:{failing}", "start", check=False)
    assert r.returncode == 1
    assert "Cannot create the uinput device" in r.stderr
    assert "own-name" not in r.stdout


def test_service_without_uinput_node(service):
    d, binary = service
    (d / "uinput").unlink()
    r = binary("start", check=False)
    assert r.returncode == 1
    assert "Cannot create the uinput device: No such file or directory" in r.stderr


def test_pick_up_with_proximity_free(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, "prop:sensors:HasProximity=true", "prop:sensors:ProximityNear=false",
               "reply:ClaimProximity=()", "start", "set:Tilt=true", "picked-up", "state", "picked-up", "keys",
               "run:450", "keys")
    out = r.stdout
    # The proximity sensor is claimed and gets 300 ms; a second pick-up meanwhile is not a second check
    assert out.count("proxy-call-sync net.hadess.SensorProxy ClaimProximity") == 1
    assert state_lines(out)[-1]["proximity"] == "1"
    assert [line for line in out.splitlines() if line.startswith("wake-keys=")] == ["wake-keys=0", "wake-keys=1"]
    assert "proxy-call net.hadess.SensorProxy ReleaseProximity" in out
    assert "Waking the screen (pick-up)" in r.stderr


def test_pick_up_in_a_pocket(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, "prop:sensors:HasProximity=true", "prop:sensors:ProximityNear=true",
               "reply:ClaimProximity=()", "start", "set:Tilt=true", "picked-up", "run:450", "keys")
    assert "wake-keys=0" in r.stdout
    assert "pick-up ignored: proximity sensor covered" in r.stderr
    assert "proxy-call net.hadess.SensorProxy ReleaseProximity" in r.stdout


def test_pick_up_when_proximity_cannot_be_claimed(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, "prop:sensors:HasProximity=true", "reply:ClaimProximity=!busy",
               "start", "set:Tilt=true", "picked-up", "keys")
    # Better woken than not at all
    assert "wake-keys=1" in r.stdout
    assert "Cannot claim the proximity sensor: busy" in r.stderr


PROXIMITY = ("prop:sensors:HasProximity=true", "reply:ClaimProximity=()")
FREE, COVERED = "prop:sensors:ProximityNear=false", "prop:sensors:ProximityNear=true"
PICKED_UP = "org.plinius.Wake PickedUp"


def signals(out):
    return [line for line in out.splitlines() if line.startswith("signal ") and PICKED_UP in line]


def test_watched_pick_up_with_the_screen_off(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, *PROXIMITY, FREE, "start", "watch:1.5:true", "watch:1.5:true", "picked-up",
               "run:450", "keys", "watch:1.6:true", "watch:1.5:false", "vanish:1.6")
    out = r.stdout
    s = state_lines(out)
    # The sensor runs from the first watcher to the last, whether it says so or is gone
    assert [x["pickup"] for x in s] == ["0", "1", "1", "1", "1", "0"]
    # Phosh hears of it once the proximity sensor is known to be free; the screen stays off
    assert len(signals(out)) == 1
    assert out.index("ReleaseProximity") < out.index(PICKED_UP)
    assert "wake-keys=0" in out


def test_watched_pick_up_in_a_pocket(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, *PROXIMITY, COVERED, "start", "watch:1.5:true", "picked-up", "run:450")
    assert not signals(r.stdout)
    assert "pick-up ignored: proximity sensor covered" in r.stderr


def test_watched_pick_up_that_wakes_or_needs_nothing(service):
    d, binary = service
    # Tilt wakes the screen: nothing to tell
    r = binary(*PICKUP, *CLAIMS_OK, "start", "set:Tilt=true", "watch:1.5:true", "picked-up", "keys")
    assert "wake-keys=1" in r.stdout and not signals(r.stdout)
    # Without Tilt and PickUpBrighten: not with the screen on, nor with the always-on display shown
    (d / "settings").unlink()
    (d / "uinput").write_bytes(b"")
    screen(d, "On")
    r = binary(*PICKUP, *CLAIMS_OK, "start", "watch:1.5:true", "picked-up", "keys")
    assert "wake-keys=0" in r.stdout and not signals(r.stdout)
    (d / "run-user/1000/plinius-aod").write_text("")
    r = binary(*PICKUP, *CLAIMS_OK, "start", "watch:1.5:true", "picked-up", "keys")
    assert "wake-keys=0" in r.stdout and not signals(r.stdout)


def test_watched_tilt_without_the_pick_up_gesture(service):
    d, binary = service
    r = binary(*ACCEL, *CLAIMS_OK, "start", "watch:1.5:true", "now:0",
               "changed:sensors:AccelerometerTilt='face-up'", "now:2000",
               "changed:sensors:AccelerometerTilt='vertical'", "keys")
    assert state_lines(r.stdout)[-1]["accel"] == "1"
    assert len(signals(r.stdout)) == 1 and "wake-keys=0" in r.stdout


@pytest.mark.parametrize("near,answer", [(FREE, "false"), (COVERED, "true")])
def test_is_covered(service, near, answer):
    d, binary = service
    r = binary(*PROXIMITY, near, "start", "covered", "covered", "state", "run:450")
    out = r.stdout
    # Two callers, one look at the sensor
    assert out.count("ClaimProximity") == 1
    assert "reply IsCovered" not in out[:out.rindex("state ")]
    assert out.count(f"reply IsCovered ok ({answer},)") == 2
    assert not signals(out) and "ignored" not in r.stderr


def test_is_covered_without_a_proximity_sensor(service):
    d, binary = service
    assert "reply IsCovered ok (false,)" in binary("start", "covered").stdout
    r = binary("prop:sensors:HasProximity=true", "reply:ClaimProximity=!busy", "start", "covered")
    assert "reply IsCovered ok (false,)" in r.stdout


def test_pick_up_while_phosh_asks_wakes(service):
    d, binary = service
    # A look at the sensor for Phosh already runs when the pick-up wakes: one look for both
    r = binary(*PICKUP, *CLAIMS_OK, *PROXIMITY, FREE, "start", "set:Tilt=true", "covered", "picked-up", "run:450",
               "keys")
    assert r.stdout.count("ClaimProximity") == 1
    assert "reply IsCovered ok (false,)" in r.stdout and "wake-keys=1" in r.stdout


def test_bus_policy():
    """Everyone may ask as Phosh does; the display state comes from root alone"""
    import xml.etree.ElementTree as ET
    conf = ET.parse(PKG / "pocketarch-wake/org.plinius.Wake.conf").getroot()
    rules = {p.get("user") or p.get("context"): p.findall("allow") for p in conf.findall("policy")}
    allowed = [(a.get("send_interface"), a.get("send_member")) for a in rules["default"]]
    assert ("org.plinius.Wake", "WatchPickUp") in allowed and ("org.plinius.Wake", "IsCovered") in allowed
    assert ("org.plinius.Wake", None) not in allowed and ("org.plinius.Wake", "SetDisplay") not in allowed
    assert ("org.plinius.Wake", None) in [(a.get("send_interface"), a.get("send_member")) for a in rules["root"]]


def test_wake_key_write_failure_is_logged(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, "start", "set:Tilt=true", "uinput-bad", "picked-up")
    assert "Writing the wake key failed: Bad file descriptor" in r.stderr


def test_display_hook_claims_for_brighten(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, "start", "set:PickUpBrighten=true", "display:true", "display:true",
               "display:false")
    out = r.stdout
    s = state_lines(out)
    # PickUpBrighten needs the sensor only while the screen is on
    set_state, on, again, off = s[-4:]
    assert set_state["pickup"] == "0"
    assert on["pickup"] == "1" and on["display"] == "1"
    assert again == on
    assert off["pickup"] == "0" and off["display"] == "0"
    assert out.count("reply SetDisplay ok ()") == 3
    assert out.count("ClaimPickUp") == 1 and out.count("ReleasePickUp") == 1


def test_always_on_display_claims_for_brighten(service):
    d, binary = service
    flag = d / "run-user/1000/plinius-aod"
    r = binary(*PICKUP, *CLAIMS_OK, "start", "set:PickUpBrighten=true", "display:true",
               f"file:{flag}", "display:false", "picked-up", "keys",
               f"rm:{flag}", "run:300", "state", f"file:{flag}", "run:300", "state")
    out = r.stdout
    s = state_lines(out)
    on, aod, gone, again = s[-4:]
    # The hook reports the always-on display as off; PickUpBrighten keeps the sensor and ends it
    assert on["pickup"] == "1"
    assert aod["pickup"] == "1" and aod["display"] == "0"
    assert "wake-keys=1" in out
    assert "Waking the screen (pick-up)" in r.stderr
    # Over without the screen coming on (a call): released; shown again: claimed again
    assert gone["pickup"] == "0" and again["pickup"] == "1"
    running = out[:out.rindex("\nstate ")]  # without the release at the end
    assert running.count("ClaimPickUp") == 2 and running.count("ReleasePickUp") == 1


def test_always_on_display_after_the_hook(service):
    d, binary = service
    flag = d / "run-user/1000/plinius-aod"
    # The flag comes after the hook's "off": its creation claims the sensor
    r = binary(*PICKUP, *CLAIMS_OK, "start", "set:PickUpBrighten=true", "display:true", "display:false",
               f"file:{flag}", "run:300", "state")
    s = state_lines(r.stdout)
    assert s[-2]["pickup"] == "0" and s[-1]["pickup"] == "1"


def test_always_on_display_of_a_later_session(service):
    d, binary = service
    shutil.rmtree(d / "run-user/1000")
    user = d / "run-user/1000"
    # No session at the start; its directory is watched from the next report of the hook on
    r = binary(*PICKUP, *CLAIMS_OK, "start", "set:PickUpBrighten=true", f"mkdir:{user}",
               "display:false", f"file:{user}/plinius-aod", "run:300", "state")
    assert state_lines(r.stdout)[-1]["pickup"] == "1"


def test_always_on_display_unwatched(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, "monitor-fails", "start", "set:PickUpBrighten=true", "display:false",
               f"file:{d}/run-user/1000/plinius-aod", "run:300", "state")
    assert f"Cannot watch {d}/run-user/1000/plinius-aod: not supported" in r.stderr
    # Without the monitor only the next report of the hook sees it
    assert state_lines(r.stdout)[-1]["pickup"] == "0"


def test_accelerometer_fallback_and_tilt_signal(service):
    d, binary = service
    r = binary(*ACCEL, *CLAIMS_OK, "start", "set:Tilt=true", "now:0", "changed:sensors:AccelerometerTilt='face-up'",
               "now:2000", "changed:sensors:AccelerometerTilt='vertical'", "keys",
               "changed:sensors:HasProximity=false", "keys")
    s = state_lines(r.stdout)
    # No pick-up gesture: the accelerometer, and its tilt out of lying flat wakes
    assert s[-1]["accel"] == "1" and s[-1]["pickup"] == "0"
    assert "Pick-up detection on (Accelerometer)" in r.stderr
    assert [line for line in r.stdout.splitlines() if line.startswith("wake-keys=")] == ["wake-keys=1",
                                                                                          "wake-keys=0"]


def test_claim_failure_leaves_it_unclaimed(service):
    d, binary = service
    r = binary(*PICKUP, "reply:ClaimPickUp=!no such sensor", "start", "set:Tilt=true")
    assert state_lines(r.stdout)[-1]["pickup"] == "0"
    assert "Cannot claim the PickUp sensor: no such sensor" in r.stderr


def test_release_failure_still_counts_as_released(service):
    d, binary = service
    r = binary(*PICKUP, "reply:ClaimPickUp=()", "start", "set:Tilt=true", "set:Tilt=false")
    # A bridge that does not answer has no claim to keep either
    assert state_lines(r.stdout)[-1]["pickup"] == "0"


def test_bridge_restart_claims_again(service):
    d, binary = service
    r = binary(*PICKUP, *CLAIMS_OK, "start", "set:Tilt=true", "owner:bridge:-", "owner:bridge::1.77")
    out = r.stdout
    gone, back = state_lines(out)[-2:]
    # Gone: its claims went with it, and without an owner there is no pick-up sensor (nor the
    # accelerometer of the same service, which has one); back: claimed again
    assert gone["pickup"] == "0"
    assert back["pickup"] == "1"
    assert out.count("proxy-call-sync org.plinius.SensorProxyBridge ClaimPickUp") == 2


def test_properties(service):
    d, binary = service
    t = d / "spi/spi0.0"
    t.mkdir(parents=True)
    (t / "fts_gesture_mode").write_text("0")
    (t / "double_tap_pressed").write_text("0")
    r = binary(*ACCEL, *CLAIMS_OK, "start", "get:DoubleTap", "get:Tilt", "get:PickUpBrighten", "get:HasDoubleTap",
               "get:HasTilt", "get:Nonsense", "set:DoubleTap=true", "set:DoubleTap=true", "get:DoubleTap",
               "set:Tilt=false", "set:PickUpBrighten=false", "set:HasTilt=true")
    k = kv(r.stdout)
    assert k["get DoubleTap"] == "true"
    assert (k["get Tilt"], k["get PickUpBrighten"]) == ("false", "false")
    assert k["get HasDoubleTap"] == "true" and k["get HasTilt"] == "true"
    assert "get Nonsense error Unknown property Nonsense" in r.stdout
    # Unchanged values are accepted without a signal or a save
    assert r.stdout.count("PropertiesChanged") == 1
    assert "signal * /org/plinius/Wake org.freedesktop.DBus.Properties PropertiesChanged" \
           "('org.plinius.Wake', {'DoubleTap': <true>}, [])" in r.stdout
    assert "set HasTilt=0 Property HasTilt is read-only" in r.stdout
    assert "double-tap=true" in (d / "settings").read_text()
    assert "Double tap to wake on" in r.stderr
    # At the exit the chip leaves gesture mode again, as the driver had it
    assert (t / "fts_gesture_mode").read_text() == "0"


def test_settings_that_cannot_be_saved(service):
    d, binary = service
    (d / "settings").mkdir()
    try:
        r = binary(*PICKUP, *CLAIMS_OK, "start", "set:Tilt=true")
    finally:
        (d / "settings").rmdir()
    assert "Cannot save the settings" in r.stderr
    # Still applied for this run
    assert state_lines(r.stdout)[-1]["pickup"] == "1"


def test_without_sensor_proxies(service):
    d, binary = service
    r = binary("proxy-fail:sensors", "start", "set:Tilt=true", "get:HasTilt", "picked-up")
    assert "No sensors: fake bus: no proxy for net.hadess.SensorProxy" in r.stderr
    assert kv(r.stdout)["get HasTilt"] == "false"
    r = binary("proxy-fail:bridge", "start", "get:HasTilt")
    assert "No sensor-proxy-bridge: fake bus: no proxy for org.plinius.SensorProxyBridge" in r.stderr


def test_double_tap_touch_module_comes_later(service):
    d, binary = service
    (d / "settings").write_text("[wake]\ndouble-tap=true\n")
    t = d / "spi/spi0.0"
    r = binary("start", "state", "rescan", f"touch:{t}", "rescan", "rescan")
    s = state_lines(r.stdout)
    # Not there at start: looked for again every 5 s until the touch module is loaded
    assert s[0]["rescan"] == "1" and s[0]["fd"] == "0"
    assert [line for line in r.stdout.splitlines() if line.startswith("rescan=")] == [
        "rescan=continue", "rescan=remove", "rescan=remove"]
    assert "Double tap to wake on" in r.stderr


def touch_with_glove(d):
    t = d / "spi/spi0.0"
    t.mkdir(parents=True)
    for name in ("fts_gesture_mode", "double_tap_pressed", "fts_glove_mode"):
        (t / name).write_text("0")
    return t


def glove_files(out):
    return [line.split("=", 1)[1] for line in out.splitlines() if line.startswith("glove-file=")]


def test_glove_mode(service):
    d, binary = service
    t = touch_with_glove(d)
    r = binary("start", f"glove-file:{t}", "get:HasGloveMode", "get:GloveMode", "set:GloveMode=true",
               f"glove-file:{t}", "display:true", f"glove-reset:{t}", "display:false", "display:true",
               f"glove-file:{t}", "set:GloveMode=true")
    k = kv(r.stdout)
    assert k["get HasGloveMode"] == "true" and k["get GloveMode"] == "false"
    # Off at start: the driver is left alone; on: written, saved, announced once
    assert glove_files(r.stdout) == ["0", "1", "0", "1"]
    assert r.stdout.count("{'GloveMode': <true>}") == 1
    assert "glove=true" in (d / "settings").read_text()
    # The service ends: the chip back as the driver had it
    assert (t / "fts_glove_mode").read_text() == "0"


def test_glove_mode_off_writes_the_driver(service):
    d, binary = service
    t = touch_with_glove(d)
    (d / "settings").write_text("[touch]\nglove=true\n")
    r = binary("start", f"glove-file:{t}", "set:GloveMode=false", f"glove-file:{t}")
    assert glove_files(r.stdout) == ["1", "0"]
    assert "glove=false" in (d / "settings").read_text()


def test_glove_mode_waits_for_the_touch_driver(service):
    d, binary = service
    (d / "settings").write_text("[touch]\nglove=true\n")
    t = d / "spi/spi0.0"
    r = binary("start", "state", "rescan", f"touch:{t}", f"glove-reset:{t}", "rescan", f"glove-file:{t}")
    # Not there at start: looked for again until the touch module is loaded, then written
    assert state_lines(r.stdout)[0]["rescan"] == "1"
    assert [line for line in r.stdout.splitlines() if line.startswith("rescan=")] == [
        "rescan=continue", "rescan=remove"]
    assert glove_files(r.stdout)[-1] == "1"


def test_touch_driver_without_glove_mode(service):
    d, binary = service
    t = d / "spi/spi0.0"
    t.mkdir(parents=True)
    (t / "fts_gesture_mode").write_text("0")
    (t / "double_tap_pressed").write_text("0")
    r = binary("start", "get:HasGloveMode", "set:GloveMode=true", "state")
    assert kv(r.stdout)["get HasGloveMode"] == "false"
    # Nothing to wait for and nothing written
    assert state_lines(r.stdout)[-1]["rescan"] == "0"
    assert not (t / "fts_glove_mode").exists()


def test_rescan_stops_when_double_tap_is_switched_off(service):
    d, binary = service
    (d / "settings").write_text("[wake]\ndouble-tap=true\n")
    r = binary("start", "set:DoubleTap=false", "rescan")
    assert state_lines(r.stdout)[-1]["rescan"] == "0"
    assert "rescan=remove" in r.stdout


def test_double_tap_attribute_problems(service):
    d, binary = service
    t = d / "spi/spi0.0"
    t.mkdir(parents=True)
    (t / "fts_gesture_mode").mkdir()            # cannot be written
    (t / "double_tap_pressed").write_text("0")
    r = binary("start", "set:DoubleTap=true")
    assert "Cannot write" in r.stderr and "fts_gesture_mode" in r.stderr
    assert state_lines(r.stdout)[-1]["fd"] == "0" and state_lines(r.stdout)[-1]["rescan"] == "1"
    (t / "fts_gesture_mode").rmdir()
    (t / "fts_gesture_mode").write_text("0")
    (t / "double_tap_pressed").unlink()
    (t / "double_tap_pressed").mkdir()          # opens, but cannot be read
    r = binary("start", "set:DoubleTap=true", "tap-event")
    assert "Reading" in r.stderr and "double_tap_pressed failed: Is a directory" in r.stderr
    assert "wake-keys=0" in r.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens an unreadable file all the same")
def test_double_tap_attribute_unreadable(service):
    d, binary = service
    t = d / "spi/spi0.0"
    t.mkdir(parents=True)
    (t / "fts_gesture_mode").write_text("0")
    (t / "double_tap_pressed").write_text("0")
    (t / "double_tap_pressed").chmod(0)
    try:
        r = binary("start", "set:DoubleTap=true")
    finally:
        (t / "double_tap_pressed").chmod(0o644)
    assert "Cannot open" in r.stderr and "Permission denied" in r.stderr
    assert state_lines(r.stdout)[-1]["rescan"] == "1"


def test_double_tap_read_error_keeps_watching(service):
    d, binary = service
    t = d / "spi/spi0.0"
    t.mkdir(parents=True)
    (t / "fts_gesture_mode").write_text("0")
    (t / "double_tap_pressed").write_text("1")
    r = binary("start", "set:DoubleTap=true", "tap-fd-bad", "keys")
    assert "Reading double_tap_pressed failed: Bad file descriptor" in r.stderr
    assert "wake-keys=0" in r.stdout


def test_proxy_owner_is_not_leaked(service):
    import subprocess
    d, binary = service
    env = dict(os.environ, ASAN_OPTIONS="detect_leaks=1:exitcode=86", LSAN_OPTIONS="exitcode=0",
               G_DEBUG="", LC_ALL="C")
    r = subprocess.run([str(d / "wake_service"), str(d / "uinput"), *PICKUP, *CLAIMS_OK, "start",
                        "set:PickUpBrighten=true", "display:true", "display:false", "display:true"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    leaks = [block for block in r.stderr.split("\n\n") if "leak of" in block]
    assert not [block for block in leaks if " in proxy_has " in block]
