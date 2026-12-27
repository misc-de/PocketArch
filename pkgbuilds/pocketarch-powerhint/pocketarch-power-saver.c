// SPDX-License-Identifier: MIT
// pocketarch-power-saver: what the phone does without while it saves power. A service of the
// session: while the power profile "power-saver" is active (org.freedesktop.UPower.PowerProfiles),
// picked by the user or held by gsd-power at a low battery, it switches off what
// org.pocketarch.power-saver names, and puts everything back afterwards:
//
//   always-on-display-off  the always-on display (org.plinius.display)
//   live-background-off    effect, video and 360° photo behind the apps (org.plinius.ambient)
//   low-refresh-rate       the built-in display's highest refresh rate up to 60 Hz (Phosh's DisplayConfig)
//   no-5g                  each modem's network mode without 5G (ModemManager's API)
//
// Each is switched once when saving starts, never again while it lasts: whoever changes one of them
// meanwhile keeps what they chose, and afterwards only what still has the value set here goes back.
//
// What was there before is kept in STATE_FILE, not in memory: the session, the phone or this service
// may end while power is saved, and all four settings outlive that (Phosh writes a mode to phoc.ini,
// oFono keeps the network mode). A profile that cannot be read (the profile service restarts for an
// update) changes nothing.
//
// Some changes have to wait. Phosh refuses modes while the screen is locked: tried again at the
// unlock, which Phosh tells logind (LockedHint; its ScreenSaver signal only says that the screen is
// on, the lock screen included). A network mode is not changed during a call, and a modem may be missing or not ready:
// tried again every RETRY_S while something waits, for a modem that does not answer RETRIES times.
#include <errno.h>
#include <gio/gio.h>
#include <glib-unix.h>
#include <string.h>

#define PROFILES_NAME "org.freedesktop.UPower.PowerProfiles"
#define PROFILES_PATH "/org/freedesktop/UPower/PowerProfiles"
#define DISPLAY_NAME "org.gnome.Mutter.DisplayConfig"
#define DISPLAY_PATH "/org/gnome/Mutter/DisplayConfig"
#define LOGIND_NAME "org.freedesktop.login1"
#define LOGIND_SESSION LOGIND_NAME ".Session"
#define MM_NAME "org.freedesktop.ModemManager1"
#define MM_PATH "/org/freedesktop/ModemManager1"
#define MM_MODEM MM_NAME ".Modem"
#define MM_VOICE MM_MODEM ".Voice"
#define OBJECT_MANAGER "org.freedesktop.DBus.ObjectManager"
#define PROPERTIES "org.freedesktop.DBus.Properties"
#define SCHEMA "org.pocketarch.power-saver"

/* MMModemMode */
#define MODE_4G (1u << 3)
#define MODE_5G (1u << 4)

/* "60 Hz" modes come as 59.95 or 60.02 */
#define LOW_RATE 60.5
/* ApplyMonitorsConfig: Phosh acts on "persistent" only */
#define METHOD_PERSISTENT 2

#define CALL_TIMEOUT_MS 25000
#ifndef RETRY_S
#define RETRY_S 30
#endif
#define RETRIES 10

/* The groups of the state file besides these: a modem's object path */
#define GROUP_APPLIED "applied"
#define GROUP_SETTINGS "settings"
#define GROUP_DISPLAY "display"

/* Settings of other packages, off while saving. Values as g_variant_parse() reads them */
static const struct {
	const char *option, *schema, *key, *off;
} SETTINGS[] = {
	{"always-on-display-off", "org.plinius.display", "always-on-display", "false"},
	{"live-background-off", "org.plinius.ambient", "effect", "'none'"},
	{"live-background-off", "org.plinius.ambient", "video-enabled", "false"},
	{"live-background-off", "org.plinius.ambient", "panorama-enabled", "false"},
};

static struct {
	GMainLoop *loop;
	GDBusConnection *session, *system;
	GSettings *options;
	GDBusProxy *profiles;
	char *state_path;
	GKeyFile *state;
	guint retry;
	int retries;
} self;

/* ---- What was there before ---- */

static void save_state(void)
{
	g_autoptr(GError) error = NULL;
	g_autofree char *dir = g_path_get_dirname(self.state_path);

	if (g_mkdir_with_parents(dir, 0700) != 0)
		g_warning("Cannot create %s: %s", dir, g_strerror(errno));
	else if (!g_key_file_save_to_file(self.state, self.state_path, &error))
		g_warning("Cannot save what to put back: %s", error->message);
}

static gboolean is_applied(const char *option)
{
	return g_key_file_get_boolean(self.state, GROUP_APPLIED, option, NULL);
}

static void set_applied(const char *option, gboolean applied)
{
	if (applied)
		g_key_file_set_boolean(self.state, GROUP_APPLIED, option, TRUE);
	else
		g_key_file_remove_key(self.state, GROUP_APPLIED, option, NULL);
}

/* ---- Settings ---- */

/* NULL without the package that has the setting: g_settings_new() would end the program */
static GSettings *settings_with_key(const char *schema_id, const char *key)
{
	GSettingsSchemaSource *source = g_settings_schema_source_get_default();
	g_autoptr(GSettingsSchema) schema = source ? g_settings_schema_source_lookup(source, schema_id, TRUE) : NULL;

	return schema && g_settings_schema_has_key(schema, key) ? g_settings_new(schema_id) : NULL;
}

static void sync_setting(guint i, gboolean want)
{
	g_autoptr(GSettings) settings = settings_with_key(SETTINGS[i].schema, SETTINGS[i].key);
	g_autoptr(GVariant) current = NULL, off = NULL, before = NULL;
	g_autofree char *name = g_strconcat(SETTINGS[i].schema, ".", SETTINGS[i].key, NULL);
	g_autofree char *text = NULL;

	if (!settings)
		return;
	current = g_settings_get_value(settings, SETTINGS[i].key);
	off = g_variant_parse(g_variant_get_type(current), SETTINGS[i].off, NULL, NULL, NULL);
	if (want) {
		if (g_variant_equal(current, off))
			return;
		text = g_variant_print(current, FALSE);
		g_key_file_set_string(self.state, GROUP_SETTINGS, name, text);
		/* First what to put back, then the change: a crash in between loses nothing */
		save_state();
		g_settings_set_value(settings, SETTINGS[i].key, off);
		return;
	}
	text = g_key_file_get_string(self.state, GROUP_SETTINGS, name, NULL);
	if (!text)
		return;
	before = g_variant_parse(g_variant_get_type(current), text, NULL, NULL, NULL);
	if (before && g_variant_equal(current, off))
		g_settings_set_value(settings, SETTINGS[i].key, before);
	g_key_file_remove_key(self.state, GROUP_SETTINGS, name, NULL);
}

static void sync_settings(const char *option, gboolean want)
{
	/* Values kept without "applied": this service ended in between */
	if (want ? is_applied(option) : !is_applied(option) && !g_key_file_has_group(self.state, GROUP_SETTINGS))
		return;
	for (guint i = 0; i < G_N_ELEMENTS(SETTINGS); i++)
		if (!strcmp(SETTINGS[i].option, option))
			sync_setting(i, want);
	set_applied(option, want);
	g_settings_sync();
	save_state();
}

/* ---- The built-in display's refresh rate ---- */

/* The current mode of a monitor's modes (a(siiddada{sv})), NULL when it is off */
static GVariant *current_mode(GVariant *modes)
{
	for (gsize i = 0; i < g_variant_n_children(modes); i++) {
		g_autoptr(GVariant) mode = g_variant_get_child_value(modes, i);
		g_autoptr(GVariant) properties = g_variant_get_child_value(mode, 6);
		gboolean current = FALSE;

		if (g_variant_lookup(properties, "is-current", "b", &current) && current)
			return g_steal_pointer(&mode);
	}
	return NULL;
}

static double mode_rate(GVariant *mode)
{
	double rate;

	g_variant_get_child(mode, 3, "d", &rate);
	return rate;
}

static char *mode_id(GVariant *mode)
{
	char *id;

	g_variant_get_child(mode, 0, "s", &id);
	return id;
}

/* The mode of @current's size with the highest rate up to LOW_RATE, NULL without one */
static char *low_mode(GVariant *modes, GVariant *current)
{
	g_autoptr(GVariant) best = NULL;
	int width, height;

	g_variant_get_child(current, 1, "i", &width);
	g_variant_get_child(current, 2, "i", &height);
	for (gsize i = 0; i < g_variant_n_children(modes); i++) {
		g_autoptr(GVariant) mode = g_variant_get_child_value(modes, i);
		int w, h;

		g_variant_get_child(mode, 1, "i", &w);
		g_variant_get_child(mode, 2, "i", &h);
		if (w != width || h != height || mode_rate(mode) > LOW_RATE ||
		    (best && mode_rate(mode) <= mode_rate(best)))
			continue;
		g_clear_pointer(&best, g_variant_unref);
		best = g_steal_pointer(&mode);
	}
	return best ? mode_id(best) : NULL;
}

static gboolean has_mode(GVariant *modes, const char *id)
{
	for (gsize i = 0; i < g_variant_n_children(modes); i++) {
		g_autoptr(GVariant) mode = g_variant_get_child_value(modes, i);
		g_autofree char *other = mode_id(mode);

		if (!strcmp(other, id))
			return TRUE;
	}
	return FALSE;
}

/* The connected monitor @connector of GetCurrentState's monitors; NULL for @connector: the built-in one */
static GVariant *find_monitor(GVariant *monitors, const char *connector)
{
	for (gsize i = 0; i < g_variant_n_children(monitors); i++) {
		g_autoptr(GVariant) monitor = g_variant_get_child_value(monitors, i);
		g_autoptr(GVariant) properties = g_variant_get_child_value(monitor, 2);
		const char *name;
		gboolean builtin = FALSE;

		g_variant_get(monitor, "((&s&s&s&s)@a(siiddada{sv})@a{sv})", &name, NULL, NULL, NULL, NULL, NULL);
		g_variant_lookup(properties, "is-builtin", "b", &builtin);
		if (connector ? !strcmp(name, connector) : builtin)
			return g_steal_pointer(&monitor);
	}
	return NULL;
}

/* The configuration as it is, with mode @id on @connector */
static gboolean apply_mode(GVariant *state, const char *connector, const char *id)
{
	g_autoptr(GVariant) monitors = g_variant_get_child_value(state, 1);
	g_autoptr(GVariant) logical = g_variant_get_child_value(state, 2);
	g_autoptr(GVariant) reply = NULL;
	g_autoptr(GError) error = NULL;
	GVariantBuilder configs;
	guint32 serial;

	g_variant_get_child(state, 0, "u", &serial);
	g_variant_builder_init(&configs, G_VARIANT_TYPE("a(iiduba(ssa{sv}))"));
	for (gsize i = 0; i < g_variant_n_children(logical); i++) {
		g_autoptr(GVariant) specs = NULL;
		GVariantBuilder outputs;
		int x, y;
		double scale;
		guint32 transform;
		gboolean primary;

		g_variant_get_child(logical, i, "(iidub@a(ssss)a{sv})", &x, &y, &scale, &transform, &primary, &specs,
				    NULL);
		g_variant_builder_init(&outputs, G_VARIANT_TYPE("a(ssa{sv})"));
		for (gsize k = 0; k < g_variant_n_children(specs); k++) {
			g_autoptr(GVariant) monitor = NULL, modes = NULL, mode = NULL;
			g_autofree char *kept = NULL;
			const char *name;

			g_variant_get_child(specs, k, "(&s&s&s&s)", &name, NULL, NULL, NULL);
			if (strcmp(name, connector)) {
				monitor = find_monitor(monitors, name);
				modes = monitor ? g_variant_get_child_value(monitor, 1) : NULL;
				mode = modes ? current_mode(modes) : NULL;
				if (!mode) {
					g_message("Refresh rate: %s has no mode yet", name);
					g_variant_builder_clear(&outputs);
					g_variant_builder_clear(&configs);
					return FALSE;
				}
				kept = mode_id(mode);
			}
			g_variant_builder_add(&outputs, "(ssa{sv})", name, kept ? kept : id, NULL);
		}
		g_variant_builder_add(&configs, "(iiduba(ssa{sv}))", x, y, scale, transform, primary, &outputs);
	}
	reply = g_dbus_connection_call_sync(self.session, DISPLAY_NAME, DISPLAY_PATH, DISPLAY_NAME,
					    "ApplyMonitorsConfig",
					    g_variant_new("(uua(iiduba(ssa{sv}))a{sv})", serial, METHOD_PERSISTENT,
							  &configs, NULL),
					    NULL, G_DBUS_CALL_FLAGS_NO_AUTO_START, CALL_TIMEOUT_MS, NULL, &error);
	if (!reply) {
		/* Locked, or the configuration changed meanwhile: the unlock or MonitorsChanged tries again */
		g_message("Refresh rate not changed yet: %s", error->message);
		return FALSE;
	}
	g_message("Display %s: %s", connector, id);
	return TRUE;
}

static void sync_refresh_rate(gboolean want)
{
	const char *option = "low-refresh-rate";
	g_autoptr(GVariant) state = NULL, monitors = NULL, monitor = NULL, modes = NULL, mode = NULL;
	g_autofree char *connector = NULL, *current = NULL, *before = NULL, *set = NULL;

	if (want ? is_applied(option) : !is_applied(option) && !g_key_file_has_group(self.state, GROUP_DISPLAY))
		return;
	/* Kept from before while not applied: refused so far, or this service ended in between */
	if (g_key_file_has_group(self.state, GROUP_DISPLAY)) {
		connector = g_key_file_get_string(self.state, GROUP_DISPLAY, "connector", NULL);
		before = g_key_file_get_string(self.state, GROUP_DISPLAY, "before", NULL);
		set = g_key_file_get_string(self.state, GROUP_DISPLAY, "set", NULL);
	}
	if (want || connector) {
		/* Without Phosh on the bus (yet) this fails; its name appearing tries again */
		state = g_dbus_connection_call_sync(self.session, DISPLAY_NAME, DISPLAY_PATH, DISPLAY_NAME,
						    "GetCurrentState", NULL,
						    G_VARIANT_TYPE("(ua((ssss)a(siiddada{sv})a{sv})"
								   "a(iiduba(ssss)a{sv})a{sv})"),
						    G_DBUS_CALL_FLAGS_NO_AUTO_START, CALL_TIMEOUT_MS, NULL, NULL);
		monitors = state ? g_variant_get_child_value(state, 1) : NULL;
		monitor = monitors ? find_monitor(monitors, connector) : NULL;
		modes = monitor ? g_variant_get_child_value(monitor, 1) : NULL;
		mode = modes ? current_mode(modes) : NULL;
		if (!mode)
			return;
		current = mode_id(mode);
	}
	if (want && mode_rate(mode) > LOW_RATE) {
		g_free(set);
		set = low_mode(modes, mode);
	}
	if (want && mode_rate(mode) > LOW_RATE && set) {
		if (!connector)
			g_variant_get_child(monitor, 0, "(ssss)", &connector, NULL, NULL, NULL);
		g_key_file_set_string(self.state, GROUP_DISPLAY, "connector", connector);
		g_key_file_set_string(self.state, GROUP_DISPLAY, "before", current);
		g_key_file_set_string(self.state, GROUP_DISPLAY, "set", set);
		save_state();
		if (!apply_mode(state, connector, set))
			return;
	} else if (!want) {
		if (current && !g_strcmp0(current, set) && before && has_mode(modes, before) &&
		    !apply_mode(state, connector, before))
			return;
		g_key_file_remove_group(self.state, GROUP_DISPLAY, NULL);
	}
	set_applied(option, want);
	save_state();
}

/* ---- The modems' network mode ---- */

static gboolean set_modes(const char *path, guint32 allowed, guint32 preferred)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_sync(
		self.system, MM_NAME, path, MM_MODEM, "SetCurrentModes",
		g_variant_new("((uu))", allowed, preferred), NULL, G_DBUS_CALL_FLAGS_NO_AUTO_START, CALL_TIMEOUT_MS,
		NULL, &error);

	if (!reply)
		g_warning("%s: network mode not set: %s", path, error->message);
	else
		g_message("%s: %s", path, allowed & MODE_5G ? "5G again" : "LTE instead of 5G");
	return reply != NULL;
}

/* A supported mode with LTE and without 5G */
static gboolean mode_without_5g(GVariant *modem, guint32 *allowed, guint32 *preferred)
{
	g_autoptr(GVariant) supported = g_variant_lookup_value(modem, "SupportedModes", G_VARIANT_TYPE("a(uu)"));

	for (gsize i = 0; supported && i < g_variant_n_children(supported); i++) {
		g_variant_get_child(supported, i, "(uu)", allowed, preferred);
		if ((*allowed & MODE_4G) && !(*allowed & MODE_5G))
			return TRUE;
	}
	return FALSE;
}

enum { DONE, WAIT_CALL, WAIT_MODEM };

static int sync_modem(const char *path, GVariant *interfaces, gboolean want)
{
	g_autoptr(GVariant) modem = g_variant_lookup_value(interfaces, MM_MODEM, G_VARIANT_TYPE_VARDICT);
	g_autoptr(GVariant) voice = g_variant_lookup_value(interfaces, MM_VOICE, G_VARIANT_TYPE_VARDICT);
	g_autoptr(GVariant) calls = voice ? g_variant_lookup_value(voice, "Calls", G_VARIANT_TYPE("ao")) : NULL;
	guint32 allowed = 0, preferred = 0, to_allowed = 0, to_preferred = 0;
	/* The group is there from right before the change, "done" from after it */
	gboolean known = g_key_file_has_group(self.state, path);
	guint32 set = g_key_file_get_uint64(self.state, path, "set", NULL);
	gboolean change;

	if (!modem || (want ? g_key_file_get_boolean(self.state, path, "done", NULL) : !known))
		return DONE;
	/* No mode until oFono has the radio settings (no SIM, modem starting) */
	if (!g_variant_lookup(modem, "CurrentModes", "(uu)", &allowed, &preferred) || !allowed)
		return WAIT_MODEM;
	if (want) {
		change = (allowed & MODE_5G) && mode_without_5g(modem, &to_allowed, &to_preferred);
	} else {
		to_allowed = g_key_file_get_uint64(self.state, path, "allowed", NULL);
		to_preferred = g_key_file_get_uint64(self.state, path, "preferred", NULL);
		change = set && set == allowed && to_allowed;
	}
	if (change && calls && g_variant_n_children(calls))
		return WAIT_CALL;
	if (want && change) {
		g_key_file_set_uint64(self.state, path, "set", to_allowed);
		g_key_file_set_uint64(self.state, path, "allowed", allowed);
		g_key_file_set_uint64(self.state, path, "preferred", preferred);
		save_state();
	}
	if (change && !set_modes(path, to_allowed, to_preferred))
		return WAIT_MODEM;
	/* Also for a modem with nothing to change: not looked at again while saving */
	if (want)
		g_key_file_set_boolean(self.state, path, "done", TRUE);
	else
		g_key_file_remove_group(self.state, path, NULL);
	save_state();
	return DONE;
}

static gboolean modems_to_restore(void)
{
	g_auto(GStrv) groups = g_key_file_get_groups(self.state, NULL);

	for (char **g = groups; *g; g++)
		if (**g == '/')
			return TRUE;
	return FALSE;
}

static gboolean on_retry(gpointer user_data);

static void sync_modems(gboolean want)
{
	g_autoptr(GVariant) reply = NULL, objects = NULL;
	gboolean call = FALSE, modem = FALSE;

	g_clear_handle_id(&self.retry, g_source_remove);
	if (!want && !modems_to_restore())
		return;
	/* Without ModemManager on the bus this fails; its name appearing tries again */
	reply = g_dbus_connection_call_sync(self.system, MM_NAME, MM_PATH, OBJECT_MANAGER, "GetManagedObjects", NULL,
					    G_VARIANT_TYPE("(a{oa{sa{sv}}})"), G_DBUS_CALL_FLAGS_NO_AUTO_START,
					    CALL_TIMEOUT_MS, NULL, NULL);
	if (!reply)
		return;
	objects = g_variant_get_child_value(reply, 0);
	for (gsize i = 0; i < g_variant_n_children(objects); i++) {
		g_autoptr(GVariant) interfaces = NULL;
		const char *path;
		int result;

		g_variant_get_child(objects, i, "{&o@a{sa{sv}}}", &path, &interfaces);
		result = sync_modem(path, interfaces, want);
		call |= result == WAIT_CALL;
		modem |= result == WAIT_MODEM;
	}
	if (call || (modem && ++self.retries < RETRIES))
		self.retry = g_timeout_add_seconds(RETRY_S, on_retry, NULL);
}

/* ---- The profile ---- */

/* Whether power is saved now; FALSE as the result when the profile is not known */
static gboolean saving(gboolean *yes)
{
	g_autoptr(GVariant) profile = g_dbus_proxy_get_cached_property(self.profiles, "ActiveProfile");

	if (!profile || !g_variant_is_of_type(profile, G_VARIANT_TYPE_STRING))
		return FALSE;
	*yes = !strcmp(g_variant_get_string(profile, NULL), "power-saver");
	return TRUE;
}

static void sync_all(void)
{
	gboolean yes;

	if (!saving(&yes))
		return;
	sync_settings("always-on-display-off", yes && g_settings_get_boolean(self.options, "always-on-display-off"));
	sync_settings("live-background-off", yes && g_settings_get_boolean(self.options, "live-background-off"));
	sync_refresh_rate(yes && g_settings_get_boolean(self.options, "low-refresh-rate"));
	sync_modems(yes && g_settings_get_boolean(self.options, "no-5g"));
}

static gboolean on_retry(gpointer user_data)
{
	self.retry = 0;
	sync_all();
	return G_SOURCE_REMOVE;
}

/* Something changed that may let a waiting change through: the modems get their tries again */
static void sync_anew(void)
{
	self.retries = 0;
	sync_all();
}

static void on_profiles_changed(GDBusProxy *proxy, GVariant *changed, GStrv invalidated, gpointer user_data)
{
	/* PerformanceDegraded comes and goes with the temperature */
	if (g_variant_lookup(changed, "ActiveProfile", "s", NULL))
		sync_anew();
}

static void on_name_appeared(GDBusConnection *bus, const char *name, const char *owner, gpointer user_data)
{
	sync_anew();
}

static void on_signal_received(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			       const char *signal, GVariant *parameters, gpointer user_data)
{
	sync_anew();
}

/* Phosh tells logind once the screen is unlocked */
static void on_session_changed(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			       const char *signal, GVariant *parameters, gpointer user_data)
{
	g_autoptr(GVariant) changed = g_variant_get_child_value(parameters, 1);
	gboolean locked = TRUE;

	if (g_variant_lookup(changed, "LockedHint", "b", &locked) && !locked)
		sync_anew();
}

static gboolean on_quit(gpointer user_data)
{
	g_main_loop_quit(self.loop);
	return G_SOURCE_REMOVE;
}

int main(void)
{
	g_autoptr(GError) error = NULL;

	/* From here on a stop waits for the loop: it never cuts a change off halfway */
	self.loop = g_main_loop_new(NULL, FALSE);
	g_unix_signal_add(SIGTERM, on_quit, NULL);
	g_unix_signal_add(SIGINT, on_quit, NULL);

	self.session = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, &error);
	self.system = self.session ? g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, &error) : NULL;
	if (self.system)
		self.profiles = g_dbus_proxy_new_sync(self.system, G_DBUS_PROXY_FLAGS_NONE, NULL, PROFILES_NAME,
						      PROFILES_PATH, PROFILES_NAME, NULL, &error);
	if (!self.profiles) {
		g_warning("%s", error->message);
		return 1;
	}
	self.options = g_settings_new(SCHEMA);
	self.state_path = g_build_filename(g_get_user_state_dir(), "pocketarch", "power-saver", NULL);
	self.state = g_key_file_new();
	g_key_file_load_from_file(self.state, self.state_path, G_KEY_FILE_NONE, NULL);

	g_signal_connect(self.profiles, "g-properties-changed", G_CALLBACK(on_profiles_changed), NULL);
	g_signal_connect(self.profiles, "notify::g-name-owner", G_CALLBACK(sync_anew), NULL);
	g_signal_connect(self.options, "changed", G_CALLBACK(sync_anew), NULL);
	sync_all();

	g_bus_watch_name_on_connection(self.session, DISPLAY_NAME, G_BUS_NAME_WATCHER_FLAGS_NONE, on_name_appeared,
				       NULL, NULL, NULL);
	g_bus_watch_name_on_connection(self.system, MM_NAME, G_BUS_NAME_WATCHER_FLAGS_NONE, on_name_appeared, NULL,
				       NULL, NULL);
	g_dbus_connection_signal_subscribe(self.session, DISPLAY_NAME, DISPLAY_NAME, "MonitorsChanged", DISPLAY_PATH,
					   NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_signal_received, NULL, NULL);
	g_dbus_connection_signal_subscribe(self.system, LOGIND_NAME, PROPERTIES, "PropertiesChanged", NULL,
					   LOGIND_SESSION, G_DBUS_SIGNAL_FLAGS_NONE, on_session_changed, NULL, NULL);
	g_dbus_connection_signal_subscribe(self.system, MM_NAME, OBJECT_MANAGER, "InterfacesAdded", MM_PATH, NULL,
					   G_DBUS_SIGNAL_FLAGS_NONE, on_signal_received, NULL, NULL);

	g_main_loop_run(self.loop);
	/* What is switched off stays so: the next start finds it in the state file */
	return 0;
}
