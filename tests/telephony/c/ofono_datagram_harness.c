/* oFono's datagram agent as built (ofono-sailfish 0004, plugins/datagram-agent.c): the plugin's
 * code comes from the patch (datagram_agent_code.c, written by the test) and runs against
 * stand-ins for the parts of oFono it uses: the modem and its SMS atom, the datagram watches of
 * sms.c, the agents of smsagent.c, gdbus and the access rules. D-Bus messages are real libdbus
 * messages, nothing goes onto a bus.
 *
 * Commands on stdin, one per line; what happens is printed, one line per event:
 *
 *   init | exit                  the plugin starts (one modem /ril_0 exists) or stops
 *   sms up | sms down            the modem's SMS atom is registered or goes away
 *   allow | deny                 the access rule for SendDataMessage says yes or no
 *   register SENDER PATH PORT    RegisterAgent(PATH, PORT) from SENDER
 *   unregister SENDER PATH PORT  UnregisterAgent(PATH, PORT) from SENDER
 *   call SENDER METHOD           METHOD with no arguments at all
 *   leave SENDER                 SENDER leaves the bus (its agents' disconnect watches fire)
 *   deliver DST SRC LEN          sms.c dispatches a datagram of LEN bytes (0, 1, 2, ...)
 *   fail agent|watch|iface       the next sms_agent_new, watch or interface registration fails
 *   modem gone                   the modem watch reports a modem going away
 */

#include <dbus/dbus.h>
#include <glib.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ----- what the plugin includes: gdbus.h, ofono.h, ofono/*.h, smsagent.h ----- */

#define VERSION "test"
#define OFONO_PLUGIN_PRIORITY_DEFAULT 0
#define DBG(fmt, ...) do { if (0) printf(fmt, ##__VA_ARGS__); } while (0)

typedef void (*ofono_destroy_func)(void *data);
typedef int ofono_bool_t;

typedef DBusMessage *(*GDBusMethodFunction)(DBusConnection *conn, DBusMessage *msg, void *data);
typedef void (*GDBusDestroyFunction)(void *user_data);
typedef struct { const char *name; const char *signature; } GDBusArgInfo;
typedef struct {
	const char *name;
	GDBusMethodFunction function;
	const GDBusArgInfo *in_args;
	const GDBusArgInfo *out_args;
} GDBusMethodTable;
#define GDBUS_ARGS(args...) (const GDBusArgInfo[]) { args, { } }
#define GDBUS_METHOD(_name, _in_args, _out_args, _function) \
	.name = _name, .in_args = _in_args, .out_args = _out_args, .function = _function

struct ofono_modem { const char *path; };
struct ofono_sms { int unused; };
struct ofono_atom { struct ofono_sms *sms; };

enum ofono_atom_type { OFONO_ATOM_TYPE_SMS = 7 };
enum ofono_atom_watch_condition {
	OFONO_ATOM_WATCH_CONDITION_REGISTERED,
	OFONO_ATOM_WATCH_CONDITION_UNREGISTERED,
};
typedef void (*ofono_atom_watch_func)(struct ofono_atom *atom,
		enum ofono_atom_watch_condition cond, void *data);
typedef void (*ofono_modemwatch_cb_t)(struct ofono_modem *modem, gboolean added, void *data);
typedef void (*ofono_modem_foreach_func)(struct ofono_modem *modem, void *data);
typedef void (*ofono_sms_datagram_notify_cb_t)(const char *from, const struct tm *remote,
		const struct tm *local, int dst, int src, const unsigned char *buffer,
		unsigned int len, void *data);

enum ofono_dbus_access_intf { OFONO_DBUS_ACCESS_INTF_MESSAGEMGR = 3 };
enum { OFONO_DBUS_ACCESS_MESSAGEMGR_SEND_DATA_MESSAGE = 1 };

struct sms_agent;
typedef void (*sms_agent_dispatch_cb)(struct sms_agent *agent, int result, void *data);

struct harness_plugin {
	const char *name;
	int (*init)(void);
	void (*exit)(void);
};
#define OFONO_PLUGIN_DEFINE(name, description, version, priority, init, exit) \
	static struct harness_plugin harness_plugin = { #name, init, exit };

static void say(const char *format, ...)
{
	va_list args;

	va_start(args, format);
	vprintf(format, args);
	va_end(args);
	putchar('\n');
	fflush(stdout);
}

static void ofono_info(const char *format, ...)
{
	va_list args;

	printf("info: ");
	va_start(args, format);
	vprintf(format, args);
	va_end(args);
	putchar('\n');
	fflush(stdout);
}

static void ofono_error(const char *format, ...)
{
	va_list args;

	printf("error: ");
	va_start(args, format);
	vprintf(format, args);
	va_end(args);
	putchar('\n');
	fflush(stdout);
}

/* ----- stand-ins ----- */

static struct ofono_modem modem = { "/ril_0" };
static struct ofono_sms sms;
static struct ofono_atom atom = { &sms };
static gboolean access_allowed = TRUE;
static gboolean fail_agent, fail_watch, fail_iface;

static DBusConnection *ofono_dbus_get_connection(void)
{
	return NULL;
}

static ofono_bool_t ofono_dbus_access_method_allowed(const char *sender,
		enum ofono_dbus_access_intf iface, int method, const char *arg)
{
	say("access %s %s", sender,
		iface == OFONO_DBUS_ACCESS_INTF_MESSAGEMGR &&
		method == OFONO_DBUS_ACCESS_MESSAGEMGR_SEND_DATA_MESSAGE && arg == NULL ?
		"SendDataMessage" : "other");
	return access_allowed;
}

static DBusMessage *error(DBusMessage *msg, const char *name)
{
	return dbus_message_new_error(msg, name, name);
}

static DBusMessage *__ofono_error_access_denied(DBusMessage *msg)
{
	return error(msg, "org.ofono.Error.AccessDenied");
}

static DBusMessage *__ofono_error_invalid_args(DBusMessage *msg)
{
	return error(msg, "org.ofono.Error.InvalidArguments");
}

static DBusMessage *__ofono_error_invalid_format(DBusMessage *msg)
{
	return error(msg, "org.ofono.Error.InvalidFormat");
}

static DBusMessage *__ofono_error_busy(DBusMessage *msg)
{
	return error(msg, "org.ofono.Error.InProgress");
}

static DBusMessage *__ofono_error_failed(DBusMessage *msg)
{
	return error(msg, "org.ofono.Error.Failed");
}

static const char *ofono_modem_get_path(struct ofono_modem *m)
{
	return m->path;
}

static void ofono_modem_add_interface(struct ofono_modem *m, const char *iface)
{
	say("interface add %s %s", m->path, iface);
}

static void ofono_modem_remove_interface(struct ofono_modem *m, const char *iface)
{
	say("interface remove %s %s", m->path, iface);
}

static void *__ofono_atom_get_data(struct ofono_atom *a)
{
	return a->sms;
}

/* The modem watch and the atom watch of the one modem */
static ofono_modemwatch_cb_t modemwatch_cb;
static ofono_atom_watch_func atom_cb;
static void *atom_data;
static ofono_destroy_func atom_destroy;

static unsigned int __ofono_modemwatch_add(ofono_modemwatch_cb_t cb, void *user,
						ofono_destroy_func destroy)
{
	modemwatch_cb = cb;
	return 42;
}

static gboolean __ofono_modemwatch_remove(unsigned int id)
{
	say("modemwatch remove %u", id);
	modemwatch_cb = NULL;
	return TRUE;
}

static void __ofono_modem_foreach(ofono_modem_foreach_func cb, void *user)
{
	cb(&modem, user);
}

static unsigned int __ofono_modem_add_atom_watch(struct ofono_modem *m, enum ofono_atom_type type,
		ofono_atom_watch_func cb, void *data, ofono_destroy_func destroy)
{
	say("atom watch %s %s", m->path, type == OFONO_ATOM_TYPE_SMS ? "sms" : "other");
	atom_cb = cb;
	atom_data = data;
	atom_destroy = destroy;
	return 1;
}

/* gdbus: one interface object at a time is enough here */
static const GDBusMethodTable *iface_methods;
static void *iface_data;
static GDBusDestroyFunction iface_destroy;

static gboolean g_dbus_register_interface(DBusConnection *conn, const char *path,
		const char *name, const GDBusMethodTable *methods, const void *signals,
		const void *properties, void *user_data, GDBusDestroyFunction destroy)
{
	const GDBusMethodTable *m;

	if (fail_iface) {
		fail_iface = FALSE;
		say("register interface failed");
		return FALSE;
	}

	for (m = methods; m->name; m++) {
		GString *in = g_string_new(NULL);
		const GDBusArgInfo *a;

		for (a = m->in_args; a && a->name; a++)
			g_string_append(in, a->signature);
		say("method %s.%s(%s)%s", name, m->name, in->str,
			m->out_args ? " returns" : "");
		g_string_free(in, TRUE);
	}

	iface_methods = methods;
	iface_data = user_data;
	iface_destroy = destroy;
	return TRUE;
}

static gboolean g_dbus_unregister_interface(DBusConnection *conn, const char *path,
						const char *name)
{
	say("unregister interface %s %s", path, name);
	if (iface_destroy)
		iface_destroy(iface_data);
	iface_methods = NULL;
	iface_destroy = NULL;
	return TRUE;
}

/* sms.c's datagram watches */
struct watch {
	unsigned int id;
	ofono_sms_datagram_notify_cb_t cb;
	int dst, src;
	void *data;
};
static GSList *watches;
static unsigned int next_watch = 1;

static unsigned int __ofono_sms_datagram_watch_add(struct ofono_sms *s,
		ofono_sms_datagram_notify_cb_t cb, int dst, int src, void *data,
		ofono_destroy_func destroy)
{
	struct watch *w;

	if (fail_watch) {
		fail_watch = FALSE;
		say("watch add failed");
		return 0;
	}

	w = g_new0(struct watch, 1);
	w->id = next_watch++;
	w->cb = cb;
	w->dst = dst;
	w->src = src;
	w->data = data;
	watches = g_slist_append(watches, w);
	say("watch add dst %d src %d", dst, src);
	return w->id;
}

static gboolean __ofono_sms_datagram_watch_remove(struct ofono_sms *s, unsigned int id)
{
	GSList *l;

	for (l = watches; l; l = l->next) {
		struct watch *w = l->data;

		if (w->id == id) {
			say("watch remove dst %d", w->dst);
			watches = g_slist_remove(watches, w);
			g_free(w);
			return TRUE;
		}
	}

	say("watch remove unknown %u", id);
	return FALSE;
}

/* The atom goes away: sms.c drops its watches without asking anyone */
static void watches_drop(void)
{
	g_slist_free_full(watches, g_free);
	watches = NULL;
}

/* smsagent.c */
struct sms_agent {
	char *interface, *service, *path;
	ofono_destroy_func removed;
	void *removed_data;
	gboolean connected;
};
static GSList *agents;

static struct sms_agent *sms_agent_new(const char *interface, const char *service,
					const char *path)
{
	struct sms_agent *a;

	if (fail_agent) {
		fail_agent = FALSE;
		say("agent new failed");
		return NULL;
	}

	a = g_new0(struct sms_agent, 1);
	a->interface = g_strdup(interface);
	a->service = g_strdup(service);
	a->path = g_strdup(path);
	a->connected = TRUE;
	agents = g_slist_append(agents, a);
	say("agent new %s %s %s", interface, service, path);
	return a;
}

static void sms_agent_set_removed_notify(struct sms_agent *a, ofono_destroy_func destroy,
						void *data)
{
	a->removed = destroy;
	a->removed_data = data;
}

static ofono_bool_t sms_agent_matches(struct sms_agent *a, const char *service,
					const char *path)
{
	return !g_strcmp0(a->service, service) && !g_strcmp0(a->path, path);
}

static void sms_agent_free(struct sms_agent *a)
{
	if (a == NULL)
		return;

	if (a->connected)
		say("release %s %s", a->service, a->path);

	if (a->removed)
		a->removed(a->removed_data);

	agents = g_slist_remove(agents, a);
	g_free(a->interface);
	g_free(a->service);
	g_free(a->path);
	g_free(a);
}

static int sms_agent_dispatch_datagram(struct sms_agent *a, const char *method,
		const char *from, const struct tm *remote, const struct tm *local,
		const unsigned char *content, unsigned int len, sms_agent_dispatch_cb cb,
		void *data, ofono_destroy_func destroy)
{
	GString *bytes = g_string_new(NULL);
	unsigned int i;

	for (i = 0; i < len && i < 4; i++)
		g_string_append_printf(bytes, "%02x", content[i]);
	say("dispatch %s.%s to %s %s from %s len %u starts %s", a->interface, method,
		a->service, a->path, from, len, bytes->str);
	g_string_free(bytes, TRUE);
	return 0;
}

/* ----- the plugin ----- */

#include "datagram_agent_code.c"

/* ----- commands ----- */

static dbus_uint32_t serial;

static void call_method(const char *sender, const char *method, const char *path, int port)
{
	const GDBusMethodTable *m;
	DBusMessage *msg, *reply;

	if (iface_methods == NULL) {
		say("no interface");
		return;
	}

	msg = dbus_message_new_method_call("org.ofono", modem.path,
				"org.pocketarch.ofono.DatagramManager", method);
	/* What the bus does on the way: a serial (a reply needs it) and the sender */
	dbus_message_set_serial(msg, ++serial);
	dbus_message_set_sender(msg, sender);
	if (path) {
		dbus_uint16_t p = port;

		dbus_message_append_args(msg, DBUS_TYPE_OBJECT_PATH, &path,
					DBUS_TYPE_UINT16, &p, DBUS_TYPE_INVALID);
	}

	for (m = iface_methods; m->name; m++)
		if (!strcmp(m->name, method))
			break;

	if (m->name == NULL) {
		say("no method %s", method);
		dbus_message_unref(msg);
		return;
	}

	reply = m->function(NULL, msg, iface_data);
	if (dbus_message_get_type(reply) == DBUS_MESSAGE_TYPE_ERROR)
		say("reply %s", dbus_message_get_error_name(reply));
	else
		say("reply ok");

	dbus_message_unref(reply);
	dbus_message_unref(msg);
}

static void leave(const char *sender)
{
	GSList *l = agents;

	while (l) {
		struct sms_agent *a = l->data;

		l = l->next;
		if (!strcmp(a->service, sender)) {
			/* smsagent.c's disconnect callback: no Release to a peer that is gone */
			a->connected = FALSE;
			sms_agent_free(a);
		}
	}
}

static void deliver(int dst, int src, unsigned int len)
{
	unsigned char *buf = g_malloc(len ? len : 1);
	struct tm remote = { 0 }, local = { 0 };
	gboolean any = FALSE;
	GSList *l = watches;
	unsigned int i;

	for (i = 0; i < len; i++)
		buf[i] = i;

	while (l) {
		struct watch *w = l->data;

		l = l->next;
		/* port_equal() of sms.c: -1 expected matches every port */
		if ((w->dst == -1 || w->dst == dst) && (w->src == -1 || w->src == src)) {
			any = TRUE;
			w->cb("+15550100", &remote, &local, dst, src, buf, len, w->data);
		}
	}

	if (!any)
		say("not delivered %d", dst);
	g_free(buf);
}

int main(void)
{
	char line[256], a[64], b[128], c[64];
	int port, dst, src, len;

	while (fgets(line, sizeof(line), stdin)) {
		line[strcspn(line, "\n")] = 0;
		if (!*line)
			continue;
		say("> %s", line);

		if (!strcmp(line, "init")) {
			harness_plugin.init();
		} else if (!strcmp(line, "exit")) {
			harness_plugin.exit();
		} else if (!strcmp(line, "sms up")) {
			atom_cb(&atom, OFONO_ATOM_WATCH_CONDITION_REGISTERED, atom_data);
		} else if (!strcmp(line, "sms down")) {
			atom_cb(&atom, OFONO_ATOM_WATCH_CONDITION_UNREGISTERED, atom_data);
			watches_drop();
		} else if (!strcmp(line, "modem gone")) {
			modemwatch_cb(&modem, FALSE, NULL);
		} else if (!strcmp(line, "allow")) {
			access_allowed = TRUE;
		} else if (!strcmp(line, "deny")) {
			access_allowed = FALSE;
		} else if (!strcmp(line, "fail agent")) {
			fail_agent = TRUE;
		} else if (!strcmp(line, "fail watch")) {
			fail_watch = TRUE;
		} else if (!strcmp(line, "fail iface")) {
			fail_iface = TRUE;
		} else if (sscanf(line, "register %63s %127s %d", a, b, &port) == 3) {
			call_method(a, "RegisterAgent", b, port);
		} else if (sscanf(line, "unregister %63s %127s %d", a, b, &port) == 3) {
			call_method(a, "UnregisterAgent", b, port);
		} else if (sscanf(line, "call %63s %63s", a, c) == 2) {
			call_method(a, c, NULL, 0);
		} else if (sscanf(line, "leave %63s", a) == 1) {
			leave(a);
		} else if (sscanf(line, "deliver %d %d %d", &dst, &src, &len) == 3) {
			deliver(dst, src, len);
		} else {
			say("unknown command");
		}
	}

	say("end of input");
	/* The modem goes away for good: its SMS atom first, then the atom watch */
	if (iface_methods)
		g_dbus_unregister_interface(NULL, modem.path,
					"org.pocketarch.ofono.DatagramManager");
	if (atom_destroy)
		atom_destroy(atom_data);
	g_slist_free_full(watches, g_free);
	return 0;
}
