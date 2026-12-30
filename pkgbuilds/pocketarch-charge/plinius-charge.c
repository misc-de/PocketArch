// SPDX-License-Identifier: MIT
// plinius-charge: battery charging options, set in GNOME Settings > Power through org.plinius.Charge.
//
// Limit ("Preserve Battery Health"): charging stops at LIMIT_STOP and starts again at LIMIT_START,
// the levels UPower uses for batteries with charge_control_*_threshold. No phone's battery has such
// attributes, only a switch that stops charging while the charger keeps running the phone, so this
// service watches the level and switches it:
// - Volla Phone Plinius: cmd_charge_disable of MediaTek's charger driver.
// - Motorola Edge 50 Ultra: force_charging_disable of Motorola's mmi_charger (its vote MMI_USER),
//   a file that can only be written. Motorola's own limit (qpnp_adaptive_charge) is not used: in
//   its manual mode it cuts the charger off at the limit, so the phone runs from the battery down to
//   the lower level and then charges again.
// - Motorola Edge 50 Neo: MediaTek's charger driver without the Plinius's file; current_cmd in its
//   /proc directory does the same. The Neo has neither fast nor reverse charging to switch.
// Fast charging: user_fast_charge_enabled of MediaTek's driver (higher voltage and current).
// Reverse charging ("Share Battery"): the phone sends power from its back to earbuds or a watch.
// Plinius: enabletx of the Qi chip (MediaTek MT5706), the file LineageOS' powershare HAL switches.
// Ultra: tx_mode of Motorola's qti_glink_charger, which the charger firmware carries out; the
// firmware can also end it by itself and then notifies tx_mode, watched here. Off at every start,
// as on Android, and switched off here at REVERSE_STOP.
//
// When the service stops, charging is allowed again, so a stopped or crashed service never
// leaves the battery without charge (Restart=on-failure brings the limit back).
//
// Everyone may read the options. A change needs root or polkit's org.plinius.charge.set (the user
// of the active session, without a question): another account or a system service would otherwise
// drain the battery through the coil or switch the limit off for good. The bus and polkit are
// asked without blocking.
#include <errno.h>
#include <fcntl.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <string.h>
#include <unistd.h>

#define BUS_NAME "org.plinius.Charge"
#define OBJECT_PATH "/org/plinius/Charge"
#define INTERFACE "org.plinius.Charge"
#define SETTINGS_FILE "/var/lib/plinius-charge/settings"

#define BATTERY_CAPACITY "/sys/class/power_supply/battery/capacity"
/* MediaTek's charger driver (Plinius) */
#define MTK_CHARGER "/sys/devices/platform/charger"
/* Qualcomm's battery charger with Motorola's mmi_charger and qti_glink_charger (Edge 50 Ultra) */
#define QCOM_CHARGER "/sys/devices/platform/soc/soc:qcom,pmic_glink/soc:qcom,pmic_glink:qcom,battery_charger"

/* The command file of MediaTek's driver, for a phone whose driver lacks cmd_charge_disable (Edge 50 Neo) */
#define MTK_CURRENT_CMD "/proc/mtk_battery_cmd/current_cmd"

/* The switches of one kind of charger */
struct charger {
	/* 1 stops charging; the charger keeps running the phone */
	const char *disable;
	/* Whether reading disable tells its state (Motorola's can only be written) */
	gboolean disable_readable;
	/* Written before the value: disable takes two numbers, the value is the second; NULL: only the value */
	const char *disable_prefix;
	/* 1 charges fast; NULL: no such switch */
	const char *fast;
	/* 1 sends power from the back of the phone; NULL: none */
	const char *reverse;
	/* The firmware ends reverse charging by itself and notifies the file */
	gboolean reverse_ends_itself;
};

static const struct charger chargers[] = {
	{MTK_CHARGER "/cmd_charge_disable", TRUE, NULL, MTK_CHARGER "/user_fast_charge_enabled",
	 "/sys/devices/platform/soc/11e00000.i2c/i2c-3/3-002b/enabletx", FALSE},
	{QCOM_CHARGER "/force_charging_disable", FALSE, NULL, NULL, QCOM_CHARGER "/tx_mode", TRUE},
	/* After the Plinius's: its driver has this file too. The first number lifts the current limits
	 * (battery protection) and stays 0 */
	{MTK_CURRENT_CMD, TRUE, "0 ", NULL, NULL, FALSE},
};

#define POLKIT_SET "org.plinius.charge.set"
/* How long an answer of the bus or polkit may take */
#define CALL_TIMEOUT_MS 5000

/* Same levels as UPower's default charge thresholds */
#define LIMIT_STOP 80
#define LIMIT_START 75
/* Reverse charging ends at this level, so the phone itself keeps enough for the day */
#define REVERSE_STOP 30
/* How often the level is checked while the limit or reverse charging is on; at most about 1 % per
 * minute when charging fast, so it never goes far beyond LIMIT_STOP */
#define CHECK_INTERVAL_S 60

static const char introspection[] =
	"<node>"
	" <interface name='" INTERFACE "'>"
	"  <property name='Limit' type='b' access='readwrite'/>"
	"  <property name='FastCharge' type='b' access='readwrite'/>"
	"  <property name='HasLimit' type='b' access='read'/>"
	"  <property name='HasFastCharge' type='b' access='read'/>"
	"  <property name='ReverseCharge' type='b' access='readwrite'/>"
	"  <property name='HasReverseCharge' type='b' access='read'/>"
	"  <property name='ReverseChargeStop' type='u' access='read'/>"
	"  <property name='LimitStop' type='u' access='read'/>"
	"  <property name='LimitStart' type='u' access='read'/>"
	" </interface>"
	"</node>";

static struct {
	GMainLoop *loop;
	GDBusConnection *bus;
	/* The phone's charger, once one was found */
	const struct charger *charger;
	gboolean limit;
	gboolean fast_charge;
	/* Charging stopped by the limit (the disable switch is 1); stopped_known while the switch's
	 * state is what this service wrote or read */
	gboolean stopped;
	gboolean stopped_known;
	/* Reverse charging on (its switch is 1) */
	gboolean reverse;
	guint check_source;
	/* The reverse switch, watched for the firmware's notification */
	int reverse_fd;
	guint reverse_source;
} self = {
	.fast_charge = TRUE,
	.reverse_fd = -1,
};

/* ---- Charger driver ---- */

static gboolean exists(const char *path)
{
	return path && g_file_test(path, G_FILE_TEST_EXISTS);
}

/* The first charger whose switches are there; the driver may come after this service, so until
 * one is found it is looked for again each time (the first one stands in) */
static const struct charger *charger(void)
{
	if (self.charger)
		return self.charger;
	for (gsize i = 0; i < G_N_ELEMENTS(chargers); i++) {
		if (exists(chargers[i].disable) || exists(chargers[i].reverse)) {
			self.charger = &chargers[i];
			return self.charger;
		}
	}
	return &chargers[0];
}

/* Opened for writing only: Motorola's force_charging_disable cannot be read, and
 * g_file_set_contents() opens for reading as well */
static gboolean write_prefixed(const char *path, const char *prefix, int value)
{
	char text[16];
	int len = g_snprintf(text, sizeof(text), "%s%d\n", prefix ? prefix : "", value);
	int fd = open(path, O_WRONLY | O_TRUNC | O_CLOEXEC);
	gboolean ok = fd >= 0 && write(fd, text, len) == len;
	int error = errno;

	if (fd >= 0)
		close(fd);
	if (!ok)
		g_warning("Cannot write %s: %s", path, g_strerror(error));
	return ok;
}

static gboolean write_sysfs(const char *path, int value)
{
	return write_prefixed(path, NULL, value);
}

static int read_sysfs(const char *path)
{
	g_autofree char *text = NULL;

	if (!g_file_get_contents(path, &text, NULL, NULL))
		return -1;
	return (int)g_ascii_strtoll(text, NULL, 10);
}

/* 1 while the driver has charging stopped, -1 when it cannot be read */
static int read_disable(const struct charger *c)
{
	g_autofree char *text = NULL;
	const char *value;

	if (!c->disable_prefix)
		return read_sysfs(c->disable);
	if (!g_file_get_contents(c->disable, &text, NULL, NULL) || !(value = strchr(text, ' ')))
		return -1;
	return (int)g_ascii_strtoll(value, NULL, 10);
}

static void set_stopped(gboolean stopped)
{
	if (self.stopped_known && stopped == self.stopped)
		return;
	if (write_prefixed(charger()->disable, charger()->disable_prefix, stopped)) {
		self.stopped = stopped;
		self.stopped_known = TRUE;
		g_message("Charging %s", stopped ? "stopped at the limit" : "allowed");
	}
}

/* At start, from the driver: a previous instance may have stopped charging. A switch that cannot be
 * read counts as unknown, so the next decision is written in any case */
static void read_stopped(void)
{
	const struct charger *c = charger();

	self.stopped = c->disable_readable && read_disable(c) == 1;
	self.stopped_known = c->disable_readable;
}

static void emit_changed(const char *property, GVariant *value);
static void update_check(void);
static gboolean set_reverse(gboolean on);

static void unwatch_reverse(void)
{
	g_clear_handle_id(&self.reverse_source, g_source_remove);
	if (self.reverse_fd >= 0) {
		close(self.reverse_fd);
		self.reverse_fd = -1;
	}
}

/* Reverse charging is on here but the chip says off: the firmware ended it. Switched off here too,
 * so the switch and the chip agree even if the chip only said so for a moment */
static void reverse_ended(void)
{
	g_message("Reverse charging ended by the charger");
	set_reverse(FALSE);
}

/* The firmware notified the reverse switch; reading from the start re-arms the notification */
static gboolean on_reverse_notified(int fd, GIOCondition condition, gpointer user_data)
{
	char value = '0';

	if (lseek(fd, 0, SEEK_SET) < 0 || read(fd, &value, 1) < 1) {
		g_warning("Reading %s failed: %s", charger()->reverse, g_strerror(errno));
		return G_SOURCE_CONTINUE;
	}
	if (value == '0' && self.reverse) {
		/* set_reverse() removes this source; returning REMOVE as well would remove it twice */
		self.reverse_source = 0;
		reverse_ended();
		return G_SOURCE_REMOVE;
	}
	return G_SOURCE_CONTINUE;
}

/* While reverse charging is on: the notification of a firmware that ends it by itself */
static void watch_reverse(void)
{
	const struct charger *c = charger();
	char value;

	if (!c->reverse_ends_itself || self.reverse_fd >= 0)
		return;
	self.reverse_fd = open(c->reverse, O_RDONLY | O_CLOEXEC);
	if (self.reverse_fd < 0) {
		g_warning("Cannot open %s: %s", c->reverse, g_strerror(errno));
		return;
	}
	/* A first read, otherwise poll() reports at once */
	if (read(self.reverse_fd, &value, 1) < 0)
		g_warning("Reading %s failed: %s", c->reverse, g_strerror(errno));
	self.reverse_source = g_unix_fd_add(self.reverse_fd, G_IO_PRI | G_IO_ERR, on_reverse_notified, NULL);
}

/* Switches reverse charging and announces it; FALSE when the chip cannot be switched */
static gboolean set_reverse(gboolean on)
{
	const char *path = charger()->reverse;

	if (on == self.reverse)
		return TRUE;
	if (!exists(path) || !write_sysfs(path, on))
		return FALSE;
	self.reverse = on;
	if (on)
		watch_reverse();
	else
		unwatch_reverse();
	g_message("Reverse charging %s", on ? "on" : "off");
	emit_changed("ReverseCharge", g_variant_new_boolean(on));
	update_check();
	return TRUE;
}

/* Hysteresis between LIMIT_START and LIMIT_STOP, so charging does not toggle at every percent;
 * reverse charging ends at REVERSE_STOP. A firmware that ends reverse charging is asked here too,
 * in case its notification got lost */
static gboolean check_level(gpointer user_data)
{
	int capacity;

	if (self.reverse && charger()->reverse_ends_itself && read_sysfs(charger()->reverse) == 0)
		reverse_ended();
	capacity = read_sysfs(BATTERY_CAPACITY);
	if (capacity < 0)
		return G_SOURCE_CONTINUE;
	if (self.limit) {
		if (capacity >= LIMIT_STOP)
			set_stopped(TRUE);
		else if (capacity <= LIMIT_START)
			set_stopped(FALSE);
	}
	if (self.reverse && capacity <= REVERSE_STOP)
		set_reverse(FALSE);
	return G_SOURCE_CONTINUE;
}

/* The level is watched while the limit or reverse charging needs it */
static void update_check(void)
{
	if (self.limit || self.reverse) {
		if (!self.check_source)
			self.check_source = g_timeout_add_seconds(CHECK_INTERVAL_S, check_level, NULL);
	} else {
		g_clear_handle_id(&self.check_source, g_source_remove);
	}
}

static void apply_limit(void)
{
	if (self.limit)
		check_level(NULL);
	else
		set_stopped(FALSE);
	update_check();
}

/* At start and at the end: reverse charging off, also when a previous run left it on */
static void reverse_off(void)
{
	const char *path = charger()->reverse;

	unwatch_reverse();
	if (path && read_sysfs(path) > 0)
		write_sysfs(path, 0);
	self.reverse = FALSE;
}

static void apply_fast_charge(void)
{
	if (exists(charger()->fast))
		write_sysfs(charger()->fast, self.fast_charge);
}

/* ---- Settings and D-Bus ---- */

static void load_settings(void)
{
	g_autoptr(GKeyFile) file = g_key_file_new();
	g_autoptr(GError) error = NULL;
	gboolean fast;

	if (!g_key_file_load_from_file(file, SETTINGS_FILE, G_KEY_FILE_NONE, NULL))
		return;
	self.limit = g_key_file_get_boolean(file, "charge", "limit", NULL);
	/* Fast charging is on unless switched off */
	fast = g_key_file_get_boolean(file, "charge", "fast", &error);
	self.fast_charge = error ? TRUE : fast;
}

static void save_settings(void)
{
	g_autoptr(GKeyFile) file = g_key_file_new();
	g_autoptr(GError) error = NULL;

	g_key_file_set_boolean(file, "charge", "limit", self.limit);
	g_key_file_set_boolean(file, "charge", "fast", self.fast_charge);
	if (!g_key_file_save_to_file(file, SETTINGS_FILE, &error))
		g_warning("Cannot save the settings: %s", error->message);
}

static GVariant *on_get_property(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
				 const char *property, GError **error, gpointer user_data)
{
	if (!strcmp(property, "Limit"))
		return g_variant_new_boolean(self.limit);
	if (!strcmp(property, "FastCharge"))
		return g_variant_new_boolean(self.fast_charge);
	if (!strcmp(property, "HasLimit"))
		return g_variant_new_boolean(exists(charger()->disable));
	if (!strcmp(property, "HasFastCharge"))
		return g_variant_new_boolean(exists(charger()->fast));
	if (!strcmp(property, "LimitStop"))
		return g_variant_new_uint32(LIMIT_STOP);
	if (!strcmp(property, "LimitStart"))
		return g_variant_new_uint32(LIMIT_START);
	if (!strcmp(property, "ReverseCharge"))
		return g_variant_new_boolean(self.reverse);
	if (!strcmp(property, "HasReverseCharge"))
		return g_variant_new_boolean(exists(charger()->reverse));
	if (!strcmp(property, "ReverseChargeStop"))
		return g_variant_new_uint32(REVERSE_STOP);
	g_set_error(error, G_DBUS_ERROR, G_DBUS_ERROR_UNKNOWN_PROPERTY, "Unknown property %s", property);
	return NULL;
}

static void emit_changed(const char *property, GVariant *value)
{
	GVariantBuilder changed;

	g_variant_builder_init(&changed, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&changed, "{sv}", property, value);
	g_dbus_connection_emit_signal(self.bus, NULL, OBJECT_PATH, "org.freedesktop.DBus.Properties",
				      "PropertiesChanged", g_variant_new("(sa{sv}as)", INTERFACE, &changed, NULL),
				      NULL);
}

/* A change, once allowed (set_authorized) */
static gboolean on_set_property(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
				const char *property, GVariant *value, GError **error, gpointer user_data)
{
	gboolean on = g_variant_get_boolean(value);

	/* Not saved: off at every start. set_reverse() announces it; a battery at or below
	 * REVERSE_STOP switches it off again at once (and announces that) */
	if (!strcmp(property, "ReverseCharge")) {
		if (!set_reverse(on)) {
			g_set_error(error, G_DBUS_ERROR, G_DBUS_ERROR_FAILED, "Cannot switch reverse charging");
			return FALSE;
		}
		if (on)
			check_level(NULL);
		return TRUE;
	}
	if (!strcmp(property, "Limit")) {
		if (on == self.limit)
			return TRUE;
		self.limit = on;
		apply_limit();
	} else if (!strcmp(property, "FastCharge")) {
		if (on == self.fast_charge)
			return TRUE;
		self.fast_charge = on;
		apply_fast_charge();
	} else {
		g_set_error(error, G_DBUS_ERROR, G_DBUS_ERROR_PROPERTY_READ_ONLY, "Property %s is read-only",
			    property);
		return FALSE;
	}
	save_settings();
	emit_changed(property, g_variant_new_boolean(on));
	return TRUE;
}

/* ---- Who may change the options ---- */

static void set_authorized(GDBusMethodInvocation *invocation, gboolean allowed)
{
	GError *error = NULL;
	const char *property;
	g_autoptr(GVariant) value = NULL;

	if (!allowed) {
		g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_ACCESS_DENIED,
						      "Not allowed to change the charging options");
		return;
	}
	g_variant_get(g_dbus_method_invocation_get_parameters(invocation), "(&s&sv)", NULL, &property, &value);
	if (on_set_property(NULL, NULL, NULL, NULL, property, value, &error, NULL))
		g_dbus_method_invocation_return_value(invocation, NULL);
	else
		g_dbus_method_invocation_return_gerror(invocation, error);
	g_clear_error(&error);
}

static void on_polkit_answer(GObject *source, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, &error);
	gboolean yes = FALSE, challenge = FALSE;

	if (reply)
		g_variant_get(reply, "((bb@a{ss}))", &yes, &challenge, NULL);
	else
		g_warning("polkit: %s", error->message);
	set_authorized(data, yes);
}

/* root may; everyone else as polkit says, without asking */
static void on_caller_uid(GObject *source, GAsyncResult *result, gpointer data)
{
	GDBusMethodInvocation *invocation = data;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, NULL);
	GVariantBuilder subject;
	guint uid = G_MAXUINT;

	if (reply)
		g_variant_get(reply, "(u)", &uid);
	if (uid == 0) {
		set_authorized(invocation, TRUE);
		return;
	}
	g_variant_builder_init(&subject, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&subject, "{sv}", "name",
			      g_variant_new_string(g_dbus_method_invocation_get_sender(invocation)));
	g_dbus_connection_call(G_DBUS_CONNECTION(source), "org.freedesktop.PolicyKit1",
			       "/org/freedesktop/PolicyKit1/Authority", "org.freedesktop.PolicyKit1.Authority",
			       "CheckAuthorization",
			       g_variant_new("((sa{sv})sa{ss}us)", "system-bus-name", &subject, POLKIT_SET, NULL, 0, ""),
			       G_VARIANT_TYPE("((bba{ss}))"), G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT_MS, NULL,
			       on_polkit_answer, invocation);
}

/* Properties.Set comes here (no set_property in the vtable), so the answer can wait for polkit;
 * GDBus has refused read-only properties and wrong types already */
static void on_method_call(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			   const char *method, GVariant *parameters, GDBusMethodInvocation *invocation,
			   gpointer user_data)
{
	g_dbus_connection_call(bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
			       "GetConnectionUnixUser", g_variant_new("(s)", sender), G_VARIANT_TYPE("(u)"),
			       G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT_MS, NULL, on_caller_uid, invocation);
}

static const GDBusInterfaceVTable vtable = {on_method_call, on_get_property, NULL, {0}};

static void on_bus_acquired(GDBusConnection *bus, const char *name, gpointer user_data)
{
	GDBusNodeInfo *info = g_dbus_node_info_new_for_xml(introspection, NULL);

	self.bus = bus;
	g_dbus_connection_register_object(bus, OBJECT_PATH, info->interfaces[0], &vtable, NULL, NULL, NULL);
	g_dbus_node_info_unref(info);
}

static void on_name_lost(GDBusConnection *bus, const char *name, gpointer user_data)
{
	g_warning("Lost or could not own %s", name);
	g_main_loop_quit(self.loop);
}

static gboolean on_signal(gpointer user_data)
{
	g_main_loop_quit(self.loop);
	return G_SOURCE_REMOVE;
}

int main(void)
{
	guint owner;

	load_settings();
	read_stopped();
	reverse_off();
	apply_fast_charge();
	apply_limit();

	self.loop = g_main_loop_new(NULL, FALSE);
	owner = g_bus_own_name(G_BUS_TYPE_SYSTEM, BUS_NAME, G_BUS_NAME_OWNER_FLAGS_NONE, on_bus_acquired, NULL,
			       on_name_lost, NULL, NULL);
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_main_loop_run(self.loop);

	/* Never leave the battery without charging, nor sharing it */
	set_stopped(FALSE);
	reverse_off();
	g_bus_unown_name(owner);
	return 0;
}
