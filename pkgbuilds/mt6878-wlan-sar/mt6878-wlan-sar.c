// SPDX-License-Identifier: MIT
// mt6878-wlan-sar: lower the Wi-Fi's transmit power while a body is near (SAR back-off).
//
// The manufacturer measured stages of transmit power for the phone and put them next to the Wi-Fi
// firmware (txpowerctrl.cfg, lines "MySAR;<stage>;..."). MediaTek's Wi-Fi driver loads them and
// applies the one it is told; on Android an app of the manufacturer does that, here this daemon. It
// watches two capacitive sensors at the antennas, calls, mobile data and the country, and follows
// the same rule as that app (doc/hardware.md, "Transmit power near the body").
//
//   mt6878-wlan-sar            daemon
//   mt6878-wlan-sar --stage N  apply stage N once and exit (0: no limit by stages)
//   SIGUSR1                    the daemon applies its current stage again
#include <errno.h>
#include <fcntl.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <linux/input.h>
#include <linux/netlink.h>
#include <linux/rtnetlink.h>
#include <linux/wireless.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#define CONFIG_FILE "/etc/mt6878-wlan-sar.conf"
#define INPUT_DIR "/sys/class/input"
#define SENSORS_DIR "/sys/class/sensors"
#define DEV_INPUT_DIR "/dev/input"

/* ---- The driver (gen4m, os/linux/include/gl_wext_priv.h) ---- */

#define IOCTL_SET_STRUCT_FOR_EM (SIOCIWFIRSTPRIV + 11)
#define PRIV_CMD_SET_PWR_CTRL 40

/* ---- Stages ---- */

enum {
	STAGE_NONE = 0,            /* as without this daemon */
	STAGE_DEFAULT_MOBILE = 1,  /* nobody near; "MOBILE": the modem transmits as well */
	STAGE_HAND = 3,
	STAGE_HAND_MOBILE = 5,
	STAGE_HOTSPOT_MOBILE = 7,
	STAGE_HEAD = 9,
	STAGE_HEAD_MOBILE = 11,
	STAGE_BODY = 13,
	STAGE_BODY_MOBILE = 15,
	STAGE_FCC = 50,            /* added for countries with the limits of the FCC */
	N_STAGES = 2 * STAGE_FCC,
};

static const int used_stages[] = {
	STAGE_DEFAULT_MOBILE, STAGE_HAND, STAGE_HAND_MOBILE, STAGE_HOTSPOT_MOBILE,
	STAGE_HEAD, STAGE_HEAD_MOBILE, STAGE_BODY, STAGE_BODY_MOBILE,
};

#define OFONO "org.ofono"
#define NM "org.freedesktop.NetworkManager"
#define NM_PATH "/org/freedesktop/NetworkManager"
#define WIFI_CALLING "org.plinius.WifiCalling"
#define WIFI_CALLING_PATH "/org/plinius/WifiCalling"
#define WIFI_CALLING_IFACE "org.plinius.WifiCalling1"
#define PROPERTIES "org.freedesktop.DBus.Properties"
#define CALL_TIMEOUT_MS 2000
#define RETRY_S 5

struct sensor {
	char *name;
	int fd;
	int value; /* the driver's ABS_DISTANCE: 0 nobody, 1 within 15 mm, 2 within 5 mm, -1 off */
	gboolean warned;
};

static struct {
	GMainLoop *loop;
	GDBusConnection *bus;
	/* configuration */
	char *interface;
	char *table;
	char **fcc_countries;
	guint raise_delay_ms;
	struct sensor body; /* at the lower end of the phone */
	struct sensor hand; /* at the Wi-Fi antennas */
	/* what the stage depends on */
	GHashTable *calls;     /* object paths of oFono's calls */
	gboolean call_on_wifi;
	gboolean mobile_data;  /* the phone's connection is the mobile one */
	gboolean fcc;
	/* the driver */
	int level[N_STAGES];   /* sum over the bands, the lower the less power; G_MAXINT: no limit */
	int stage;             /* applied; -1: none yet */
	unsigned link_flags;
	gboolean failing;
	guint raise_timer;
	guint retry_timer;
	guint sensor_timer;
} self = {
	.body = {.fd = -1, .value = -1},
	.hand = {.fd = -1, .value = -1},
	.stage = -1,
};

static void update(void);

/* ---- Configuration and the manufacturer's table ---- */

static gboolean load_config(const char *path)
{
	g_autoptr(GKeyFile) kf = g_key_file_new();
	g_autoptr(GError) error = NULL;
	const char *g = "SAR";

	if (!g_key_file_load_from_file(kf, path, G_KEY_FILE_NONE, &error) ||
	    !(self.interface = g_key_file_get_string(kf, g, "Interface", &error)) ||
	    !(self.table = g_key_file_get_string(kf, g, "Table", &error)) ||
	    !(self.body.name = g_key_file_get_string(kf, g, "BodySensor", &error)) ||
	    !(self.hand.name = g_key_file_get_string(kf, g, "HandSensor", &error)) ||
	    !(self.fcc_countries = g_key_file_get_string_list(kf, g, "FccCountries", NULL, &error))) {
		g_warning("%s: %s", path, error->message);
		return FALSE;
	}
	self.raise_delay_ms = MAX(0, g_key_file_get_integer(kf, g, "RaiseDelayMs", NULL));
	return TRUE;
}

/* "MySAR;15;2;1;[2G4,19][5GBAND1,13]...[6GBAND1,12]...<...>". The sum of 2.4 and 5 GHz compares two
 * stages; 6 GHz is left out, since there some FCC stages have no value of their own. */
static int line_level(const char *settings)
{
	int sum = 0;

	for (const char *p = settings; (p = strchr(p, '[')); p++)
		if (g_str_has_prefix(p, "[2G4,") || g_str_has_prefix(p, "[5GBAND"))
			sum += (int)g_ascii_strtoll(strchr(p, ',') + 1, NULL, 10);
	return sum;
}

/* Told a stage it does not know, the driver drops the one it had and transmits without a limit, and
 * reports no error. So every stage used here has to be in the table. */
static gboolean load_table(void)
{
	g_autofree char *text = NULL;
	g_autoptr(GError) error = NULL;

	if (!g_file_get_contents(self.table, &text, NULL, &error)) {
		g_warning("No stages of transmit power: %s", error->message);
		return FALSE;
	}
	memset(self.level, 0, sizeof(self.level));
	g_auto(GStrv) lines = g_strsplit_set(text, "\r\n", -1);
	for (char **l = lines; *l; l++) {
		g_auto(GStrv) f = g_strsplit(*l, ";", 5);
		guint64 n;

		if (g_strv_length(f) == 5 && g_str_equal(f[0], "MySAR") &&
		    g_ascii_string_to_unsigned(f[1], 10, 1, N_STAGES - 1, &n, NULL))
			self.level[n] = line_level(f[4]);
	}
	self.level[STAGE_NONE] = G_MAXINT;
	for (guint i = 0; i < G_N_ELEMENTS(used_stages); i++)
		for (int region = 0; region <= STAGE_FCC; region += STAGE_FCC)
			if (self.level[used_stages[i] + region] <= 0) {
				g_warning("%s has no stage %d", self.table, used_stages[i] + region);
				return FALSE;
			}
	return TRUE;
}

/* ---- The driver ---- */

static gboolean driver_set(int stage)
{
	g_autofree char *cmd = g_strdup_printf("set_pwr_ctrl MySAR %d", stage);
	struct iwreq req = {0};
	int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0), r, err;

	g_strlcpy(req.ifr_name, self.interface, sizeof(req.ifr_name));
	req.u.data.pointer = cmd;
	req.u.data.length = strlen(cmd);
	req.u.data.flags = PRIV_CMD_SET_PWR_CTRL;
	r = ioctl(fd, IOCTL_SET_STRUCT_FOR_EM, &req);
	err = errno;
	close(fd);
	errno = err;
	return r >= 0;
}

static gboolean on_retry(gpointer data)
{
	self.retry_timer = 0;
	update();
	return G_SOURCE_REMOVE;
}

static void apply(int stage)
{
	if (driver_set(stage)) {
		g_message("Stage %d: body %d, hand %d, %u calls%s, mobile data %s, limits of the %s", stage,
			  self.body.value, self.hand.value, g_hash_table_size(self.calls),
			  self.call_on_wifi ? " (Wi-Fi)" : "", self.mobile_data ? "on" : "off",
			  self.fcc ? "FCC" : "CE");
		self.stage = stage;
		self.failing = FALSE;
		return;
	}
	self.stage = -1;
	/* Without the interface its link message tries again */
	if (errno == ENODEV)
		return;
	if (!self.failing)
		g_warning("The Wi-Fi driver refused stage %d: %s; trying again", stage, g_strerror(errno));
	self.failing = TRUE;
	if (!self.retry_timer)
		self.retry_timer = g_timeout_add_seconds(RETRY_S, on_retry, NULL);
}

/* ---- The rule ---- */

/* The manufacturer's order. AT_EAR is whether the call plays on the earpiece. */
static int stage_for(gboolean at_ear)
{
	/* A sensor that is off or missing counts as somebody near */
	gboolean body = self.body.value != 0, hand = self.hand.value != 0;
	gboolean mobile = self.mobile_data || (g_hash_table_size(self.calls) && !self.call_on_wifi);
	int stage;

	if (at_ear)
		stage = mobile ? STAGE_HEAD_MOBILE : STAGE_HEAD;
	else if (body)
		stage = mobile ? STAGE_BODY_MOBILE : STAGE_BODY;
	/* With the connection over mobile data the Wi-Fi is there for a hotspot, and its stage goes before
	 * the hand's. Outside of the FCC's countries the manufacturer sets no limit in it. */
	else if (self.mobile_data)
		stage = STAGE_HOTSPOT_MOBILE;
	else if (hand)
		stage = mobile ? STAGE_HAND_MOBILE : STAGE_HAND;
	else
		stage = mobile ? STAGE_DEFAULT_MOBILE : STAGE_NONE;
	return stage && self.fcc ? stage + STAGE_FCC : stage;
}

/* Where the call plays is not known here, so a call gets the lower of both */
static int current_stage(void)
{
	int stage = stage_for(FALSE);

	if (g_hash_table_size(self.calls)) {
		int ear = stage_for(TRUE);

		if (self.level[ear] < self.level[stage])
			stage = ear;
	}
	return stage;
}

static gboolean on_raise(gpointer data)
{
	self.raise_timer = 0;
	apply(current_stage());
	return G_SOURCE_REMOVE;
}

/* Down at once; up only when it stayed that way for a while, so a brief gap between hand and sensor
 * does not switch the power back and forth */
static void update(void)
{
	int stage = current_stage();

	if (self.stage >= 0 && self.level[stage] > self.level[self.stage]) {
		if (!self.raise_timer)
			self.raise_timer = g_timeout_add(self.raise_delay_ms, on_raise, NULL);
		return;
	}
	g_clear_handle_id(&self.raise_timer, g_source_remove);
	if (stage != self.stage)
		apply(stage);
}

/* ---- The sensors ---- */

static gboolean on_sensor_timer(gpointer data);

static void sensors_later(void)
{
	if (!self.sensor_timer)
		self.sensor_timer = g_timeout_add_seconds(RETRY_S, on_sensor_timer, NULL);
}

static void sensor_value(struct sensor *s, int value)
{
	s->value = value;
	/* Android's sensor service switches them off when it starts */
	if (value < 0)
		sensors_later();
	update();
}

static gboolean on_sensor(gint fd, GIOCondition cond, gpointer data)
{
	struct sensor *s = data;
	struct input_event ev[16];
	ssize_t n = read(fd, ev, sizeof(ev));

	if (n < 0 && (errno == EAGAIN || errno == EINTR))
		return G_SOURCE_CONTINUE;
	if (n <= 0) {
		g_warning("%s is gone", s->name);
		close(fd);
		s->fd = -1;
		sensor_value(s, -1);
		return G_SOURCE_REMOVE;
	}
	for (size_t i = 0; i < (size_t)n / sizeof(ev[0]); i++)
		if (ev[i].type == EV_ABS && ev[i].code == ABS_DISTANCE)
			sensor_value(s, ev[i].value);
	return G_SOURCE_CONTINUE;
}

static int sensor_open(const struct sensor *s)
{
	g_autoptr(GDir) dir = g_dir_open(INPUT_DIR, 0, NULL);
	const char *entry;

	while (dir && (entry = g_dir_read_name(dir))) {
		g_autofree char *file = g_build_filename(INPUT_DIR, entry, "device", "name", NULL);
		g_autofree char *name = NULL;

		if (!g_str_has_prefix(entry, "event") || !g_file_get_contents(file, &name, NULL, NULL) ||
		    !g_str_equal(g_strchomp(name), s->name))
			continue;
		g_autofree char *node = g_build_filename(DEV_INPUT_DIR, entry, NULL);
		return open(node, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
	}
	return -1;
}

/* Switched on once and left on, also when this daemon ends: the driver takes what is there when a
 * sensor is switched on for free space, and a hand that is already there would go unnoticed. In
 * standby the driver puts the sensors to sleep by itself. */
static gboolean sensor_enable(const struct sensor *s)
{
	g_autofree char *path = g_build_filename(SENSORS_DIR, s->name, "enable", NULL);
	g_autofree char *state = NULL;
	gboolean ok;
	int fd;

	if (g_file_get_contents(path, &state, NULL, NULL) && atoi(state) == 1)
		return TRUE;
	fd = open(path, O_WRONLY | O_CLOEXEC);
	ok = fd >= 0 && write(fd, "1", 1) == 1;
	if (fd >= 0)
		close(fd);
	return ok;
}

static void sensor_later(struct sensor *s, const char *what)
{
	if (!s->warned)
		g_warning("%s %s; somebody counts as near", s->name, what);
	s->warned = TRUE;
	sensors_later();
}

static void sensor_start(struct sensor *s)
{
	struct input_absinfo abs = {.value = -1};

	if (s->fd < 0) {
		s->fd = sensor_open(s);
		if (s->fd < 0) {
			sensor_later(s, "is not there");
			return;
		}
		g_unix_fd_add(s->fd, G_IO_IN, on_sensor, s);
	}
	if (s->value >= 0)
		return;
	if (!sensor_enable(s) || ioctl(s->fd, EVIOCGABS(ABS_DISTANCE), &abs) < 0 || abs.value < 0) {
		sensor_later(s, "does not switch on");
		return;
	}
	g_message("%s on", s->name);
	s->warned = FALSE;
	sensor_value(s, abs.value);
}

static gboolean on_sensor_timer(gpointer data)
{
	self.sensor_timer = 0;
	sensor_start(&self.body);
	sensor_start(&self.hand);
	return G_SOURCE_REMOVE;
}

/* ---- The Wi-Fi interface ---- */

/* The driver forgets the stage when it starts over: again whenever the interface comes up or gets a
 * connection */
static void link_message(const struct nlmsghdr *h)
{
	const struct ifinfomsg *ifi = NLMSG_DATA(h);
	const char *name = NULL;
	unsigned flags;
	int len;

	if (h->nlmsg_type != RTM_NEWLINK && h->nlmsg_type != RTM_DELLINK)
		return;
	len = IFLA_PAYLOAD(h);
	for (const struct rtattr *a = IFLA_RTA(ifi); RTA_OK(a, len); a = RTA_NEXT(a, len))
		if (a->rta_type == IFLA_IFNAME)
			name = RTA_DATA(a);
	if (g_strcmp0(name, self.interface))
		return;
	flags = h->nlmsg_type == RTM_NEWLINK ? ifi->ifi_flags & (IFF_UP | IFF_LOWER_UP) : 0;
	if (flags & ~self.link_flags) {
		self.stage = -1;
		update();
	}
	self.link_flags = flags;
}

static gboolean on_link(gint fd, GIOCondition cond, gpointer data)
{
	char buf[16384] __attribute__((aligned(NLMSG_ALIGNTO)));
	int n = recv(fd, buf, sizeof(buf), 0);

	/* Messages were lost (ENOBUFS): one of them may have been ours */
	if (n < 0 && errno == ENOBUFS) {
		self.stage = -1;
		update();
	}
	for (const struct nlmsghdr *h = (const void *)buf; n > 0 && NLMSG_OK(h, (unsigned)n); h = NLMSG_NEXT(h, n))
		link_message(h);
	return G_SOURCE_CONTINUE;
}

static gboolean link_watch(void)
{
	struct sockaddr_nl addr = {.nl_family = AF_NETLINK, .nl_groups = RTMGRP_LINK};
	int fd = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC | SOCK_NONBLOCK, NETLINK_ROUTE);

	if (fd < 0 || bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
		g_warning("Cannot watch the Wi-Fi interface: %s", g_strerror(errno));
		return FALSE;
	}
	g_unix_fd_add(fd, G_IO_IN, on_link, NULL);
	return TRUE;
}

/* ---- Calls and country (oFono) ---- */

static GVariant *bus_call(const char *dest, const char *path, const char *iface, const char *method, GVariant *params,
			  const char *type)
{
	g_autoptr(GError) error = NULL;
	GVariant *r = g_dbus_connection_call_sync(self.bus, dest, path, iface, method, params, G_VARIANT_TYPE(type),
						  G_DBUS_CALL_FLAGS_NO_AUTO_START, CALL_TIMEOUT_MS, NULL, &error);

	if (!r)
		g_debug("%s %s.%s: %s", path, iface, method, error->message);
	return r;
}

/* Without a network the last country stays */
static void set_country(const char *mcc)
{
	if (mcc && *mcc)
		self.fcc = g_strv_contains((const char *const *)self.fcc_countries, mcc);
}

static void on_call_signal(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			   const char *signal, GVariant *params, gpointer data)
{
	const char *call;

	g_variant_get_child(params, 0, "&o", &call);
	if (g_str_equal(signal, "CallAdded"))
		g_hash_table_add(self.calls, g_strdup(call));
	else if (g_str_equal(signal, "CallRemoved"))
		g_hash_table_remove(self.calls, call);
	update();
}

static void on_network_signal(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			      const char *signal, GVariant *params, gpointer data)
{
	g_autoptr(GVariant) value = NULL;
	const char *name;

	g_variant_get(params, "(&sv)", &name, &value);
	if (!g_str_equal(name, "MobileCountryCode"))
		return;
	set_country(g_variant_get_string(value, NULL));
	update();
}

static void on_ofono_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer data)
{
	g_autoptr(GVariant) modems = bus_call(OFONO, "/", OFONO ".Manager", "GetModems", NULL, "(a(oa{sv}))");
	g_autoptr(GVariantIter) it = NULL;
	const char *modem, *call, *mcc;

	if (modems)
		g_variant_get(modems, "(a(oa{sv}))", &it);
	while (it && g_variant_iter_next(it, "(&o@a{sv})", &modem, NULL)) {
		g_autoptr(GVariant) calls = bus_call(OFONO, modem, OFONO ".VoiceCallManager", "GetCalls", NULL, "(a(oa{sv}))");
		g_autoptr(GVariant) net = bus_call(OFONO, modem, OFONO ".NetworkRegistration", "GetProperties", NULL, "(a{sv})");
		g_autoptr(GVariantIter) ci = NULL;

		if (calls)
			g_variant_get(calls, "(a(oa{sv}))", &ci);
		while (ci && g_variant_iter_next(ci, "(&o@a{sv})", &call, NULL))
			g_hash_table_add(self.calls, g_strdup(call));
		if (net) {
			g_autoptr(GVariant) props = g_variant_get_child_value(net, 0);

			if (g_variant_lookup(props, "MobileCountryCode", "&s", &mcc))
				set_country(mcc);
		}
	}
	update();
}

static void on_ofono_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	g_hash_table_remove_all(self.calls);
	update();
}

/* ---- Mobile data (NetworkManager), calls over Wi-Fi (wifi-calling-bridge) ---- */

static void set_property(const char *iface, GVariant *value)
{
	const char *s = value ? g_variant_get_string(value, NULL) : "";

	if (g_str_equal(iface, NM))
		self.mobile_data = g_str_equal(s, "gsm");
	else
		self.call_on_wifi = g_str_equal(s, "wifi");
	update();
}

static const char *watched_property(const char *iface)
{
	return g_str_equal(iface, NM) ? "PrimaryConnectionType" : "Access";
}

static void on_properties_changed(GDBusConnection *bus, const char *sender, const char *path, const char *signal_iface,
				  const char *signal, GVariant *params, gpointer data)
{
	const char *iface = data;
	g_autoptr(GVariant) changed = g_variant_get_child_value(params, 1);
	g_autoptr(GVariant) value = g_variant_lookup_value(changed, watched_property(iface), G_VARIANT_TYPE_STRING);

	if (value)
		set_property(iface, value);
}

static void on_service_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer data)
{
	const char *iface = data;
	g_autoptr(GVariant) reply = bus_call(name, g_str_equal(iface, NM) ? NM_PATH : WIFI_CALLING_PATH, PROPERTIES, "Get",
					     g_variant_new("(ss)", iface, watched_property(iface)), "(v)");
	g_autoptr(GVariant) value = NULL;

	if (reply)
		g_variant_get(reply, "(v)", &value);
	set_property(iface, value);
}

static void on_service_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	set_property(data, NULL);
}

static void watch_service(const char *name, const char *path, const char *iface)
{
	g_dbus_connection_signal_subscribe(self.bus, name, PROPERTIES, "PropertiesChanged", path, iface,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_properties_changed, (gpointer)iface, NULL);
	g_bus_watch_name_on_connection(self.bus, name, G_BUS_NAME_WATCHER_FLAGS_NONE, on_service_appeared,
				       on_service_vanished, (gpointer)iface, NULL);
}

static gboolean bus_watch(void)
{
	g_autoptr(GError) error = NULL;

	self.bus = g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, &error);
	if (!self.bus) {
		g_warning("No system bus: %s", error->message);
		return FALSE;
	}
	g_dbus_connection_signal_subscribe(self.bus, OFONO, OFONO ".VoiceCallManager", "CallAdded", NULL, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_call_signal, NULL, NULL);
	g_dbus_connection_signal_subscribe(self.bus, OFONO, OFONO ".VoiceCallManager", "CallRemoved", NULL, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_call_signal, NULL, NULL);
	g_dbus_connection_signal_subscribe(self.bus, OFONO, OFONO ".NetworkRegistration", "PropertyChanged", NULL, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_network_signal, NULL, NULL);
	g_bus_watch_name_on_connection(self.bus, OFONO, G_BUS_NAME_WATCHER_FLAGS_NONE, on_ofono_appeared,
				       on_ofono_vanished, NULL, NULL);
	watch_service(NM, NM_PATH, NM);
	watch_service(WIFI_CALLING, WIFI_CALLING_PATH, WIFI_CALLING_IFACE);
	return TRUE;
}

/* ---- Main ---- */

static gboolean on_signal(gpointer data)
{
	g_main_loop_quit(self.loop);
	return G_SOURCE_CONTINUE;
}

static gboolean on_again(gpointer data)
{
	self.stage = -1;
	update();
	return G_SOURCE_CONTINUE;
}

int main(int argc, char **argv)
{
	g_autofree char *config = NULL;
	int stage = -1;
	GOptionEntry entries[] = {
		{"stage", 's', 0, G_OPTION_ARG_INT, &stage, "Apply this stage once and exit (0: no limit by stages)", "N"},
		{"config", 'c', 0, G_OPTION_ARG_FILENAME, &config, "Configuration file (default " CONFIG_FILE ")", "FILE"},
		{NULL},
	};
	g_autoptr(GOptionContext) ctx = g_option_context_new("- SAR back-off of the Wi-Fi's transmit power");
	g_autoptr(GError) error = NULL;

	g_option_context_add_main_entries(ctx, entries, NULL);
	if (!g_option_context_parse(ctx, &argc, &argv, &error)) {
		g_printerr("%s\n", error->message);
		return 2;
	}
	self.calls = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
	if (!load_config(config ?: CONFIG_FILE) || !load_table())
		return 1;
	if (stage >= 0) {
		if (stage >= N_STAGES || !self.level[stage]) {
			g_printerr("%s has no stage %d\n", self.table, stage);
			return 2;
		}
		if (!driver_set(stage)) {
			g_printerr("The Wi-Fi driver refused stage %d: %s\n", stage, g_strerror(errno));
			return 1;
		}
		return 0;
	}
	self.loop = g_main_loop_new(NULL, FALSE);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGUSR1, on_again, NULL);
	if (!link_watch() || !bus_watch())
		return 1;
	/* Somebody counts as near until the sensors are on */
	update();
	on_sensor_timer(NULL);
	g_main_loop_run(self.loop);
	/* Nobody is left to raise it again */
	driver_set(STAGE_NONE);
	return 0;
}
