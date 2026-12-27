// SPDX-License-Identifier: MIT
// pocketarch-power-profiles: the power profiles of GNOME Settings > Power (Power Saver, Balanced,
// Performance) on a phone whose hardware Android drives. It serves org.freedesktop.UPower.PowerProfiles
// as power-profiles-daemon does, so GNOME Settings, gsd-power and powerprofilesctl work unchanged.
//
// What a profile does on the phone comes from its device package: the files in PROFILES_DIR name
// Android system properties per profile (AndroidProperties=name=value;...), set through the Android
// container's property service. On the Motorola Edge 50 Ultra, Performance sets vendor.thermal.mode
// to perf: Motorola's thermal-engine then throttles from 45 °C on the back instead of 38 °C
// (measured: one core 31 %, the GPU 36 to 50 % faster under load). A property one profile names is
// set to "" (the vendor's default) in the profiles that do not name it.
//
// Power Saver and Balanced are always offered, as power-profiles-daemon's placeholder driver does:
// apps and gsd-power's automatic power saver follow them even where the phone has nothing to switch.
// Performance is offered only where a device package fills it in.
//
// Holds as in power-profiles-daemon: an app may ask for Performance or Power Saver while it needs it
// (the benchmark app while it measures, gsd-power at low battery). Power Saver wins over
// Performance; a hold ends with ReleaseProfile, when its app leaves the bus, or when the user picks
// a profile. Only the profile the user picked is kept across restarts. A caller has at most
// MAX_HOLDS_PER_CALLER holds and all together at most MAX_HOLDS (those waiting for polkit count),
// so no app can grow the service or the hold list without end; a hold's reason and app name are cut
// at MAX_TEXT characters, and changes of the list are announced together, HOLDS_SIGNAL_MS after the
// first, not one by one. The active profile is announced at once.
//
// polkit and the bus are asked without blocking: the service goes on answering while a check runs.
//
// While Performance is active, PerformanceDegraded says whether the phone holds its processor below
// the top clock all the same: a cpufreq policy whose scaling_max_freq is below cpuinfo_max_freq is
// held there by the vendor's thermal rules (nothing else lowers it on these phones). GNOME Settings
// then shows "Performance mode temporarily disabled due to high operating temperature". It is looked
// at every DEGRADED_S, and only while Performance is active.
//
// The container may start after this service and restart without it: when the property service's
// socket appears anew, the properties are set again; a set that fails is tried again every RETRY_S.
// When the service stops, the properties go back to the vendor's default.
#include <errno.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#define BUS_NAME "org.freedesktop.UPower.PowerProfiles"
#define OBJECT_PATH "/org/freedesktop/UPower/PowerProfiles"
#define INTERFACE BUS_NAME
#define PROFILES_DIR "/usr/share/pocketarch-power-profiles"
#define STATE_FILE "/var/lib/pocketarch-power-profiles/state"
/* The Android container's sockets, bound to the host's /dev/socket by lxc-android */
#define SOCKET_DIR "/dev/socket"
#define CPUFREQ_DIR "/sys/devices/system/cpu/cpufreq"
#define DEGRADED_TEMPERATURE "high-operating-temperature"
#define PROPERTY_SOCKET_NAME "property_service"
#define POLKIT_SWITCH "org.freedesktop.UPower.PowerProfiles.switch-profile"
#define POLKIT_HOLD "org.freedesktop.UPower.PowerProfiles.hold-profile"
#define DRIVER "pocketarch"
#define VERSION "0.2"
/* bionic's property protocol, version 2: command, name and value each as length and bytes, the
 * answer one int32 (0: set) */
#define PROP_MSG_SETPROP2 0x00020001
#ifndef PROPERTY_TIMEOUT_S
#define PROPERTY_TIMEOUT_S 2
#endif
#ifndef RETRY_S
#define RETRY_S 5
#endif
#ifndef DEGRADED_S
#define DEGRADED_S 5
#endif
#ifndef MAX_HOLDS_PER_CALLER
#define MAX_HOLDS_PER_CALLER 4
#endif
#ifndef MAX_HOLDS
#define MAX_HOLDS 32
#endif
/* Of a hold's reason and app name; both go to everyone with each change of the holds */
#define MAX_TEXT 200
#ifndef HOLDS_SIGNAL_MS
#define HOLDS_SIGNAL_MS 100
#endif
/* How long an answer of the bus or polkit may take */
#define CALL_TIMEOUT_MS 5000

enum { SAVER, BALANCED, PERFORMANCE, N_PROFILES };
static const char *const PROFILE_NAMES[N_PROFILES] = {"power-saver", "balanced", "performance"};

typedef struct {
	guint cookie;
	int profile;
	char *reason;
	char *app_id;
	char *sender;
	guint watch;
} Hold;

/* A HoldProfile or a Set of ActiveProfile waiting for polkit */
typedef struct {
	GDBusMethodInvocation *invocation;
	int profile;
	char *reason;
	char *app_id;
	char *sender;
} Request;

static const char introspection[] =
	"<node>"
	" <interface name='" INTERFACE "'>"
	"  <method name='HoldProfile'>"
	"   <arg name='profile' type='s' direction='in'/>"
	"   <arg name='reason' type='s' direction='in'/>"
	"   <arg name='application_id' type='s' direction='in'/>"
	"   <arg name='cookie' type='u' direction='out'/>"
	"  </method>"
	"  <method name='ReleaseProfile'>"
	"   <arg name='cookie' type='u' direction='in'/>"
	"  </method>"
	"  <signal name='ProfileReleased'>"
	"   <arg name='cookie' type='u'/>"
	"  </signal>"
	"  <property name='ActiveProfile' type='s' access='readwrite'/>"
	"  <property name='PerformanceInhibited' type='s' access='read'/>"
	"  <property name='PerformanceDegraded' type='s' access='read'/>"
	"  <property name='Profiles' type='aa{sv}' access='read'/>"
	"  <property name='Actions' type='as' access='read'/>"
	"  <property name='ActionsInfo' type='aa{sv}' access='read'/>"
	"  <property name='ActiveProfileHolds' type='aa{sv}' access='read'/>"
	"  <property name='BatteryAware' type='b' access='read'/>"
	"  <property name='Version' type='s' access='read'/>"
	" </interface>"
	"</node>";

static struct {
	GMainLoop *loop;
	GDBusConnection *bus;
	gboolean offered[N_PROFILES];
	/* Per profile: property name -> value */
	GHashTable *properties[N_PROFILES];
	/* Every property any profile names, in the order of the files */
	GPtrArray *names;
	int selected;
	int active;
	/* The profile whose properties are set; -1: none yet, or the container started anew */
	int applied;
	GList *holds;
	/* A change of the holds waits to be announced */
	guint holds_signal;
	/* HoldProfile and Set calls waiting for polkit (Request) */
	GList *pending;
	guint next_cookie;
	guint retry;
	GFileMonitor *monitor;
	/* PerformanceDegraded: "" or DEGRADED_TEMPERATURE */
	const char *degraded;
	guint degraded_check;
} self = {
	.selected = BALANCED,
	.active = BALANCED,
	.applied = -1,
	.degraded = "",
};

static int profile_index(const char *name)
{
	for (int i = 0; i < N_PROFILES; i++)
		if (!g_strcmp0(name, PROFILE_NAMES[i]))
			return i;
	return -1;
}

/* ---- The device's profiles ---- */

static void load_file(const char *path)
{
	g_autoptr(GKeyFile) file = g_key_file_new();
	g_autoptr(GError) error = NULL;

	if (!g_key_file_load_from_file(file, path, G_KEY_FILE_NONE, &error)) {
		g_warning("Cannot read %s: %s", path, error->message);
		return;
	}
	for (int p = 0; p < N_PROFILES; p++) {
		g_auto(GStrv) entries = NULL;

		if (!g_key_file_has_group(file, PROFILE_NAMES[p]))
			continue;
		self.offered[p] = TRUE;
		entries = g_key_file_get_string_list(file, PROFILE_NAMES[p], "AndroidProperties", NULL, NULL);
		for (char **e = entries; e && *e; e++) {
			char *equals = strchr(*e, '=');
			g_autofree char *name = NULL;

			if (!equals || equals == *e) {
				g_warning("%s: [%s] AndroidProperties: no name=value: %s", path, PROFILE_NAMES[p], *e);
				continue;
			}
			name = g_strndup(*e, equals - *e);
			if (!g_ptr_array_find_with_equal_func(self.names, name, g_str_equal, NULL))
				g_ptr_array_add(self.names, g_strdup(name));
			g_hash_table_replace(self.properties[p], g_steal_pointer(&name), g_strdup(equals + 1));
		}
	}
}

/* Every *.conf of PROFILES_DIR in the order of their names; Power Saver and Balanced always */
static void load_profiles(void)
{
	g_autoptr(GDir) dir = g_dir_open(PROFILES_DIR, 0, NULL);
	g_autoptr(GPtrArray) files = g_ptr_array_new_with_free_func(g_free);
	const char *name;

	self.names = g_ptr_array_new_with_free_func(g_free);
	for (int p = 0; p < N_PROFILES; p++)
		self.properties[p] = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
	while (dir && (name = g_dir_read_name(dir)))
		if (g_str_has_suffix(name, ".conf"))
			g_ptr_array_add(files, g_build_filename(PROFILES_DIR, name, NULL));
	g_ptr_array_sort_values(files, (GCompareFunc)g_strcmp0);
	for (guint i = 0; i < files->len; i++)
		load_file(files->pdata[i]);
	self.offered[SAVER] = self.offered[BALANCED] = TRUE;
}

static void load_state(void)
{
	g_autoptr(GKeyFile) file = g_key_file_new();
	g_autofree char *name = NULL;
	int p;

	if (!g_key_file_load_from_file(file, STATE_FILE, G_KEY_FILE_NONE, NULL))
		return;
	name = g_key_file_get_string(file, "state", "profile", NULL);
	p = profile_index(name);
	/* A profile this phone does not offer (any more) falls back to Balanced */
	self.selected = p >= 0 && self.offered[p] ? p : BALANCED;
}

static void save_state(void)
{
	g_autoptr(GKeyFile) file = g_key_file_new();
	g_autoptr(GError) error = NULL;

	g_key_file_set_string(file, "state", "profile", PROFILE_NAMES[self.selected]);
	if (!g_key_file_save_to_file(file, STATE_FILE, &error))
		g_warning("Cannot save the profile: %s", error->message);
}

/* ---- Android's property service ---- */

static gboolean send_all(int fd, const void *data, size_t length)
{
	const char *p = data;

	while (length) {
		ssize_t n = send(fd, p, length, MSG_NOSIGNAL);

		if (n < 0 && errno == EINTR)
			continue;
		if (n <= 0)
			return FALSE;
		p += n;
		length -= n;
	}
	return TRUE;
}

static gboolean send_string(int fd, const char *text)
{
	guint32 length = strlen(text);

	return send_all(fd, &length, sizeof length) && send_all(fd, text, length);
}

/* What setprop does: one connection per property, the answer says whether init took it */
static gboolean set_android_property(const char *name, const char *value)
{
	struct sockaddr_un address = {.sun_family = AF_UNIX};
	struct timeval timeout = {.tv_sec = PROPERTY_TIMEOUT_S};
	guint32 command = PROP_MSG_SETPROP2;
	gint32 result = -1;
	gboolean ok = FALSE;
	int fd;

	g_snprintf(address.sun_path, sizeof address.sun_path, "%s", SOCKET_DIR "/" PROPERTY_SOCKET_NAME);
	fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
	if (fd < 0)
		return FALSE;
	setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout);
	setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof timeout);
	if (connect(fd, (struct sockaddr *)&address, sizeof address) == 0 && send_all(fd, &command, sizeof command) &&
	    send_string(fd, name) && send_string(fd, value) && recv(fd, &result, sizeof result, MSG_WAITALL) == sizeof result)
		ok = result == 0;
	close(fd);
	if (!ok)
		g_warning("Cannot set %s to \"%s\" (answer %d)", name, value, result);
	return ok;
}

static gboolean on_retry(gpointer user_data);

/* Sets the properties of the active profile unless they are set already */
static void apply(void)
{
	int p = self.active;

	if (p == self.applied)
		return;
	g_clear_handle_id(&self.retry, g_source_remove);
	for (guint i = 0; i < self.names->len; i++) {
		const char *name = self.names->pdata[i];
		const char *value = g_hash_table_lookup(self.properties[p], name);

		if (!set_android_property(name, value ? value : "")) {
			/* All again later: an earlier one may have reached a container that restarted */
			self.retry = g_timeout_add_seconds(RETRY_S, on_retry, NULL);
			return;
		}
	}
	self.applied = p;
	g_message("Power profile %s", PROFILE_NAMES[p]);
}

static gboolean on_retry(gpointer user_data)
{
	self.retry = 0;
	apply();
	return G_SOURCE_REMOVE;
}

/* The container (re)started: its properties are the vendor's again */
static void on_socket_dir(GFileMonitor *monitor, GFile *file, GFile *other, GFileMonitorEvent event, gpointer data)
{
	g_autofree char *name = g_file_get_basename(file);

	if (event != G_FILE_MONITOR_EVENT_CREATED || g_strcmp0(name, PROPERTY_SOCKET_NAME))
		return;
	self.applied = -1;
	apply();
}

static void watch_container(void)
{
	g_autoptr(GFile) dir = g_file_new_for_path(SOCKET_DIR);
	g_autoptr(GError) error = NULL;

	/* Without properties to set the container does not matter */
	if (!self.names->len)
		return;
	self.monitor = g_file_monitor_directory(dir, G_FILE_MONITOR_NONE, NULL, &error);
	if (!self.monitor) {
		g_warning("Cannot watch %s: %s", SOCKET_DIR, error->message);
		return;
	}
	g_signal_connect(self.monitor, "changed", G_CALLBACK(on_socket_dir), NULL);
}

/* ---- Profiles and holds ---- */

/* Power Saver held wins, then Performance held, then the user's choice */
static int effective(void)
{
	gboolean performance = FALSE;

	for (GList *l = self.holds; l; l = l->next) {
		Hold *h = l->data;

		if (h->profile == SAVER)
			return SAVER;
		performance |= h->profile == PERFORMANCE;
	}
	return performance ? PERFORMANCE : self.selected;
}

static GVariant *holds_variant(void)
{
	GVariantBuilder holds;

	g_variant_builder_init(&holds, G_VARIANT_TYPE("aa{sv}"));
	for (GList *l = self.holds; l; l = l->next) {
		Hold *h = l->data;

		g_variant_builder_open(&holds, G_VARIANT_TYPE("a{sv}"));
		g_variant_builder_add(&holds, "{sv}", "Profile", g_variant_new_string(PROFILE_NAMES[h->profile]));
		g_variant_builder_add(&holds, "{sv}", "Reason", g_variant_new_string(h->reason));
		g_variant_builder_add(&holds, "{sv}", "ApplicationId", g_variant_new_string(h->app_id));
		g_variant_builder_close(&holds);
	}
	return g_variant_builder_end(&holds);
}

static void emit_property(const char *name, GVariant *value)
{
	GVariantBuilder changed;

	g_variant_builder_init(&changed, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&changed, "{sv}", name, value);
	g_dbus_connection_emit_signal(self.bus, NULL, OBJECT_PATH, "org.freedesktop.DBus.Properties",
				      "PropertiesChanged", g_variant_new("(sa{sv}as)", INTERFACE, &changed, NULL),
				      NULL);
}

static gboolean on_holds_signal(gpointer user_data)
{
	self.holds_signal = 0;
	if (self.bus)
		emit_property("ActiveProfileHolds", holds_variant());
	return G_SOURCE_REMOVE;
}

static void emit_changed(gboolean active, gboolean holds)
{
	if (self.bus && active)
		emit_property("ActiveProfile", g_variant_new_string(PROFILE_NAMES[self.active]));
	if (holds && !self.holds_signal)
		self.holds_signal = g_timeout_add(HOLDS_SIGNAL_MS, on_holds_signal, NULL);
}

/* ---- Throttling ---- */

static guint64 read_number(const char *dir, const char *name)
{
	g_autofree char *path = g_build_filename(dir, name, NULL);
	g_autofree char *text = NULL;

	if (!g_file_get_contents(path, &text, NULL, NULL))
		return 0;
	return g_ascii_strtoull(text, NULL, 10);
}

/* Whether a policy of the processor is held below its top clock */
static gboolean cpu_held_down(void)
{
	g_autoptr(GDir) dir = g_dir_open(CPUFREQ_DIR, 0, NULL);
	const char *name;

	while (dir && (name = g_dir_read_name(dir))) {
		g_autofree char *policy = NULL;
		guint64 top, allowed;

		if (!g_str_has_prefix(name, "policy"))
			continue;
		policy = g_build_filename(CPUFREQ_DIR, name, NULL);
		top = read_number(policy, "cpuinfo_max_freq");
		allowed = read_number(policy, "scaling_max_freq");
		if (top && allowed && allowed < top)
			return TRUE;
	}
	return FALSE;
}

static void set_degraded(const char *degraded)
{
	if (!strcmp(degraded, self.degraded))
		return;
	self.degraded = degraded;
	g_message("Performance %s", *degraded ? "held down by the phone's temperature" : "at full clock again");
	if (self.bus)
		emit_property("PerformanceDegraded", g_variant_new_string(degraded));
}

static gboolean on_degraded_check(gpointer user_data)
{
	set_degraded(cpu_held_down() ? DEGRADED_TEMPERATURE : "");
	return G_SOURCE_CONTINUE;
}

/* Looked at only while Performance is active; in the other profiles throttling is what they are for */
static void watch_degraded(void)
{
	if (self.active == PERFORMANCE && !self.degraded_check) {
		self.degraded_check = g_timeout_add_seconds(DEGRADED_S, on_degraded_check, NULL);
		on_degraded_check(NULL);
	} else if (self.active != PERFORMANCE && self.degraded_check) {
		g_clear_handle_id(&self.degraded_check, g_source_remove);
		set_degraded("");
	}
}

/* After a change of the choice or the holds: the profile that counts now, announced and set */
static void update(gboolean holds_changed)
{
	int p = effective();
	gboolean changed = p != self.active;

	self.active = p;
	emit_changed(changed, holds_changed);
	apply();
	watch_degraded();
}

static void free_hold(Hold *h)
{
	if (h->watch)
		g_bus_unwatch_name(h->watch);
	g_free(h->reason);
	g_free(h->app_id);
	g_free(h->sender);
	g_free(h);
}

/* Ends a hold and says so to its app; update() follows by the caller */
static void end_hold(Hold *h)
{
	self.holds = g_list_remove(self.holds, h);
	g_message("Hold %u of %s (%s) ended", h->cookie, h->app_id, PROFILE_NAMES[h->profile]);
	if (self.bus)
		g_dbus_connection_emit_signal(self.bus, NULL, OBJECT_PATH, INTERFACE, "ProfileReleased",
					      g_variant_new("(u)", h->cookie), NULL);
	free_hold(h);
}

static void on_holder_vanished(GDBusConnection *bus, const char *name, gpointer data)
{
	guint cookie = GPOINTER_TO_UINT(data);

	for (GList *l = self.holds; l; l = l->next) {
		Hold *h = l->data;

		if (h->cookie == cookie) {
			end_hold(h);
			update(TRUE);
			return;
		}
	}
}

/* ---- D-Bus ---- */

/* root may; everyone else as polkit says, without asking (allowed in the active session). Both
 * questions go out without waiting; done() gets the answer later from the main loop. */
typedef void (*AuthDone)(gboolean allowed, Request *request);

typedef struct {
	GDBusConnection *bus;
	const char *action;
	AuthDone done;
	Request *request;
} Auth;

static void auth_end(Auth *a, gboolean allowed)
{
	a->done(allowed, a->request);
	g_object_unref(a->bus);
	g_free(a);
}

static void on_polkit_answer(GObject *source, GAsyncResult *result, gpointer data)
{
	Auth *a = data;
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, &error);
	gboolean yes = FALSE, challenge = FALSE;

	if (reply)
		g_variant_get(reply, "((bb@a{ss}))", &yes, &challenge, NULL);
	else
		g_warning("polkit: %s", error->message);
	auth_end(a, yes);
}

static void on_caller_uid(GObject *source, GAsyncResult *result, gpointer data)
{
	Auth *a = data;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), result, NULL);
	GVariantBuilder subject;
	guint uid = G_MAXUINT;

	if (reply)
		g_variant_get(reply, "(u)", &uid);
	if (uid == 0) {
		auth_end(a, TRUE);
		return;
	}
	g_variant_builder_init(&subject, G_VARIANT_TYPE("a{sv}"));
	g_variant_builder_add(&subject, "{sv}", "name", g_variant_new_string(a->request->sender));
	g_dbus_connection_call(a->bus, "org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority",
			       "org.freedesktop.PolicyKit1.Authority", "CheckAuthorization",
			       g_variant_new("((sa{sv})sa{ss}us)", "system-bus-name", &subject, a->action, NULL, 0, ""),
			       G_VARIANT_TYPE("((bba{ss}))"), G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT_MS, NULL,
			       on_polkit_answer, a);
}

static void authorize(GDBusConnection *bus, const char *action, Request *request, AuthDone done)
{
	Auth *a = g_new0(Auth, 1);

	a->bus = g_object_ref(bus);
	a->action = action;
	a->done = done;
	a->request = request;
	g_dbus_connection_call(bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
			       "GetConnectionUnixUser", g_variant_new("(s)", request->sender), G_VARIANT_TYPE("(u)"),
			       G_DBUS_CALL_FLAGS_NONE, CALL_TIMEOUT_MS, NULL, on_caller_uid, a);
}

static Request *request_new(GDBusMethodInvocation *invocation, const char *sender, int profile)
{
	Request *r = g_new0(Request, 1);

	r->invocation = invocation;
	r->sender = g_strdup(sender);
	r->profile = profile;
	return r;
}

static void request_free(Request *r)
{
	g_free(r->reason);
	g_free(r->app_id);
	g_free(r->sender);
	g_free(r);
}

static GVariant *profiles_variant(void)
{
	GVariantBuilder profiles;

	g_variant_builder_init(&profiles, G_VARIANT_TYPE("aa{sv}"));
	for (int p = 0; p < N_PROFILES; p++) {
		if (!self.offered[p])
			continue;
		g_variant_builder_open(&profiles, G_VARIANT_TYPE("a{sv}"));
		g_variant_builder_add(&profiles, "{sv}", "Profile", g_variant_new_string(PROFILE_NAMES[p]));
		g_variant_builder_add(&profiles, "{sv}", "Driver", g_variant_new_string(DRIVER));
		g_variant_builder_add(&profiles, "{sv}", "PlatformDriver", g_variant_new_string(DRIVER));
		g_variant_builder_close(&profiles);
	}
	return g_variant_builder_end(&profiles);
}

static GVariant *on_get_property(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
				 const char *property, GError **error, gpointer user_data)
{
	if (!strcmp(property, "ActiveProfile"))
		return g_variant_new_string(PROFILE_NAMES[self.active]);
	if (!strcmp(property, "PerformanceDegraded"))
		return g_variant_new_string(self.degraded);
	if (!strcmp(property, "PerformanceInhibited"))
		return g_variant_new_string("");
	if (!strcmp(property, "Profiles"))
		return profiles_variant();
	if (!strcmp(property, "Actions"))
		return g_variant_new_strv(NULL, 0);
	if (!strcmp(property, "ActionsInfo"))
		return g_variant_new_array(G_VARIANT_TYPE("a{sv}"), NULL, 0);
	if (!strcmp(property, "ActiveProfileHolds"))
		return holds_variant();
	if (!strcmp(property, "BatteryAware"))
		return g_variant_new_boolean(FALSE);
	/* GDBus answers for properties the interface does not have */
	return g_variant_new_string(VERSION);
}

/* Requests of a caller that wait for polkit */
static guint waiting_of(const char *sender)
{
	guint n = 0;

	for (GList *l = self.pending; l; l = l->next)
		n += !g_strcmp0(((Request *)l->data)->sender, sender);
	return n;
}

/* Holds of a caller, with those still waiting for polkit */
static guint holds_of(const char *sender)
{
	guint n = waiting_of(sender);

	for (GList *l = self.holds; l; l = l->next)
		n += !g_strcmp0(((Hold *)l->data)->sender, sender);
	return n;
}

/* The user picks a profile: holds end, as in power-profiles-daemon */
static void on_switch_authorized(gboolean allowed, Request *r)
{
	gboolean had_holds = self.holds != NULL;

	self.pending = g_list_remove(self.pending, r);
	if (!allowed) {
		g_dbus_method_invocation_return_error(r->invocation, G_DBUS_ERROR, G_DBUS_ERROR_ACCESS_DENIED,
						      "Not allowed to switch the profile");
	} else {
		while (self.holds)
			end_hold(self.holds->data);
		self.selected = r->profile;
		save_state();
		update(had_holds);
		g_dbus_method_invocation_return_value(r->invocation, NULL);
	}
	request_free(r);
}

/* Properties.Set comes here (no set_property in the vtable), so polkit is asked without blocking.
 * ActiveProfile is the only writable property; GDBus refuses the others and wrong types. */
static void set_profile(GDBusConnection *bus, const char *sender, GVariant *parameters,
			GDBusMethodInvocation *invocation)
{
	g_autoptr(GVariant) value = NULL;
	const char *name;
	Request *r;
	int p;

	g_variant_get(parameters, "(&s&sv)", NULL, NULL, &value);
	name = g_variant_is_of_type(value, G_VARIANT_TYPE_STRING) ? g_variant_get_string(value, NULL) : "";
	p = profile_index(name);
	if (p < 0 || !self.offered[p]) {
		g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_INVALID_ARGS, "No profile %s",
						      name);
		return;
	}
	/* As many questions to polkit at a time as holds; those of others do not count, so no one keeps
	 * the user from picking a profile */
	if (waiting_of(sender) >= MAX_HOLDS_PER_CALLER) {
		g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_LIMITS_EXCEEDED,
						      "Too many changes at once");
		return;
	}
	r = request_new(invocation, sender, p);
	self.pending = g_list_append(self.pending, r);
	authorize(bus, POLKIT_SWITCH, r, on_switch_authorized);
}

/* At most MAX_TEXT characters of a text from the bus (valid UTF-8) */
static char *short_text(const char *text)
{
	return g_utf8_strlen(text, -1) > MAX_TEXT ? g_utf8_substring(text, 0, MAX_TEXT) : g_strdup(text);
}

static void on_hold_authorized(gboolean allowed, Request *r)
{
	Hold *h;

	self.pending = g_list_remove(self.pending, r);
	if (!allowed) {
		g_dbus_method_invocation_return_error(r->invocation, G_DBUS_ERROR, G_DBUS_ERROR_ACCESS_DENIED,
						      "Not allowed to hold a profile");
		request_free(r);
		return;
	}
	h = g_new0(Hold, 1);
	h->cookie = ++self.next_cookie;
	h->profile = r->profile;
	h->reason = g_steal_pointer(&r->reason);
	h->app_id = g_steal_pointer(&r->app_id);
	h->sender = g_steal_pointer(&r->sender);
	self.holds = g_list_append(self.holds, h);
	g_message("Hold %u of %s (%s): %s", h->cookie, h->app_id, PROFILE_NAMES[h->profile], h->reason);
	/* A caller already gone is reported at once, and its hold ends right away */
	h->watch = g_bus_watch_name_on_connection(g_dbus_method_invocation_get_connection(r->invocation), h->sender,
						  G_BUS_NAME_WATCHER_FLAGS_NONE, NULL, on_holder_vanished,
						  GUINT_TO_POINTER(h->cookie), NULL);
	/* Returning hands the invocation back to GDBus */
	g_dbus_method_invocation_return_value(r->invocation, g_variant_new("(u)", h->cookie));
	request_free(r);
	update(TRUE);
}

static void hold_profile(GDBusConnection *bus, const char *sender, GVariant *parameters,
			 GDBusMethodInvocation *invocation)
{
	const char *profile, *reason, *app_id;
	Request *r;
	int p;

	g_variant_get(parameters, "(&s&s&s)", &profile, &reason, &app_id);
	p = profile_index(profile);
	if (p == BALANCED || p < 0 || !self.offered[p]) {
		g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_INVALID_ARGS,
						      "Cannot hold profile %s", profile);
		return;
	}
	if (holds_of(sender) >= MAX_HOLDS_PER_CALLER) {
		g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_LIMITS_EXCEEDED,
						      "At most %d holds per caller", MAX_HOLDS_PER_CALLER);
		return;
	}
	if (g_list_length(self.holds) + g_list_length(self.pending) >= MAX_HOLDS) {
		g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_LIMITS_EXCEEDED,
						      "At most %d holds", MAX_HOLDS);
		return;
	}
	r = request_new(invocation, sender, p);
	r->reason = short_text(reason);
	r->app_id = short_text(app_id);
	self.pending = g_list_append(self.pending, r);
	authorize(bus, POLKIT_HOLD, r, on_hold_authorized);
}

/* Only the app that holds may release */
static void release_profile(const char *sender, GVariant *parameters, GDBusMethodInvocation *invocation)
{
	guint cookie;

	g_variant_get(parameters, "(u)", &cookie);
	for (GList *l = self.holds; l; l = l->next) {
		Hold *h = l->data;

		if (h->cookie == cookie && !g_strcmp0(h->sender, sender)) {
			end_hold(h);
			g_dbus_method_invocation_return_value(invocation, NULL);
			update(TRUE);
			return;
		}
	}
	g_dbus_method_invocation_return_error(invocation, G_DBUS_ERROR, G_DBUS_ERROR_INVALID_ARGS, "No hold %u",
					      cookie);
}

static void on_method_call(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			   const char *method, GVariant *parameters, GDBusMethodInvocation *invocation,
			   gpointer user_data)
{
	if (!strcmp(iface, "org.freedesktop.DBus.Properties"))
		set_profile(bus, sender, parameters, invocation);
	else if (!strcmp(method, "HoldProfile"))
		hold_profile(bus, sender, parameters, invocation);
	else
		release_profile(sender, parameters, invocation);
}

/* No set_property: GDBus hands Properties.Set to on_method_call, which answers once polkit has */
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

	load_profiles();
	load_state();
	self.active = effective();
	watch_container();
	apply();
	watch_degraded();

	self.loop = g_main_loop_new(NULL, FALSE);
	owner = g_bus_own_name(G_BUS_TYPE_SYSTEM, BUS_NAME, G_BUS_NAME_OWNER_FLAGS_NONE, on_bus_acquired, NULL,
			       on_name_lost, NULL, NULL);
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_main_loop_run(self.loop);

	/* The vendor's default again: no higher temperatures without the service */
	g_bus_unown_name(owner);
	self.active = BALANCED;
	if (self.applied != BALANCED)
		apply();
	g_clear_handle_id(&self.retry, g_source_remove);
	g_clear_handle_id(&self.degraded_check, g_source_remove);
	g_clear_handle_id(&self.holds_signal, g_source_remove);
	return 0;
}
