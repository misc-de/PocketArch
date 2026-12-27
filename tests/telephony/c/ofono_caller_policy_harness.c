/* oFono's caller policy as built (ofono-sailfish 0005, plugins/caller-policy.c): the plugin's code
 * comes from the patch (caller_policy_code.c, written by the test) and runs against stand-ins for
 * gdbus's method filter, oFono's log and error replies, and the bus's GetConnectionCredentials.
 * D-Bus messages are real libdbus messages, nothing goes onto a bus.
 *
 * Commands on stdin, one per line; what happens is printed:
 *
 *   init | exit                       the plugin starts or stops
 *   creds SENDER UID LABEL            the bus knows SENDER: its uid, its label ("-": none)
 *   creds SENDER nouid|error|string|oddtypes   no uid, an error, a string instead of the dict,
 *                                     a dict whose values have other types than expected
 *   call SENDER INTERFACE MEMBER [PROPERTY [CONTEXT]]
 *                                     a method call ("-": no sender or no interface);
 *                                     PROPERTY: its first argument (a SetProperty's name, with
 *                                     the value true; "#": a number; "-": no argument);
 *                                     CONTEXT: the type of the context the
 *                                     call is for (internet, mms, ims, ...), none: no object
 *   oom                               the next message the plugin builds finds no memory
 */

#include <dbus/dbus.h>
#include <glib.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ----- what the plugin includes: gdbus.h, ofono.h, ofono/plugin.h, ofono/log.h ----- */

#define VERSION "test"
#define OFONO_PLUGIN_PRIORITY_HIGH 100

typedef DBusMessage *(*GDBusMethodFilter)(DBusConnection *connection, DBusMessage *message,
					void *user_data);
static GDBusMethodFilter filter;
static void g_dbus_set_method_filter(GDBusMethodFilter f)
{
	filter = f;
	printf("filter %s\n", f ? "set" : "cleared");
}

/* ofono.h: in the harness the object of a ConnectionContext call is its type as a string */
typedef int ofono_bool_t;
static ofono_bool_t __ofono_gprs_context_object_is_mms(const void *object)
{
	printf("context %s\n", object ? (const char *) object : "none");
	return object != NULL && strcmp(object, "mms") == 0;
}

static void ofono_warn(const char *format, ...)
{
	va_list ap;
	va_start(ap, format);
	printf("warn ");
	vprintf(format, ap);
	printf("\n");
	va_end(ap);
}

static DBusMessage *__ofono_error_access_denied(DBusMessage *msg)
{
	return dbus_message_new_error(msg, "org.ofono.Error.AccessDenied",
					"Operation not permitted");
}

struct ofono_plugin_desc {
	const char *name;
	const char *description;
	const char *version;
	int priority;
	int (*init)(void);
	void (*exit)(void);
};
#define OFONO_PLUGIN_DEFINE(name, description, version, priority, init, exit) \
	static struct ofono_plugin_desc plugin = { #name, description, version, priority, init, exit };

/* ----- the bus's answer to GetConnectionCredentials ----- */

struct creds {
	char *kind;		/* "ok", "nouid", "error", "string", "oddtypes" */
	dbus_uint32_t uid;
	char *label;		/* NULL: none */
};
static GHashTable *known;	/* sender → struct creds */

static void append_entry(DBusMessageIter *dict, const char *key, int type, const void *value)
{
	DBusMessageIter entry, var;
	char sig[2] = { (char) type, 0 };

	dbus_message_iter_open_container(dict, DBUS_TYPE_DICT_ENTRY, NULL, &entry);
	dbus_message_iter_append_basic(&entry, DBUS_TYPE_STRING, &key);
	dbus_message_iter_open_container(&entry, DBUS_TYPE_VARIANT, sig, &var);
	dbus_message_iter_append_basic(&var, type, value);
	dbus_message_iter_close_container(&entry, &var);
	dbus_message_iter_close_container(dict, &entry);
}

static void append_label(DBusMessageIter *dict, const char *label)
{
	DBusMessageIter entry, var, bytes;
	const char *key = "LinuxSecurityLabel";
	/* As the kernel gives it: with its NUL */
	int len = (int) strlen(label) + 1;

	dbus_message_iter_open_container(dict, DBUS_TYPE_DICT_ENTRY, NULL, &entry);
	dbus_message_iter_append_basic(&entry, DBUS_TYPE_STRING, &key);
	dbus_message_iter_open_container(&entry, DBUS_TYPE_VARIANT, "ay", &var);
	dbus_message_iter_open_container(&var, DBUS_TYPE_ARRAY, "y", &bytes);
	dbus_message_iter_append_fixed_array(&bytes, DBUS_TYPE_BYTE, &label, len);
	dbus_message_iter_close_container(&var, &bytes);
	dbus_message_iter_close_container(&entry, &var);
	dbus_message_iter_close_container(dict, &entry);
}

static DBusMessage *fake_send_with_reply_and_block(DBusConnection *conn, DBusMessage *msg,
						int timeout, DBusError *error)
{
	const char *sender = NULL;
	struct creds *c;
	DBusMessage *reply;
	DBusMessageIter iter, dict;

	(void) conn;
	(void) error;
	dbus_message_get_args(msg, NULL, DBUS_TYPE_STRING, &sender, DBUS_TYPE_INVALID);
	printf("bus %s.%s(%s) within %d ms\n", dbus_message_get_interface(msg),
		dbus_message_get_member(msg), sender, timeout);

	c = g_hash_table_lookup(known, sender);
	if (c == NULL || strcmp(c->kind, "error") == 0)
		return NULL;	/* libdbus gives no reply for an error answer */

	dbus_message_set_serial(msg, 1);
	reply = dbus_message_new_method_return(msg);
	dbus_message_iter_init_append(reply, &iter);

	if (strcmp(c->kind, "string") == 0) {
		const char *s = "no dict";
		dbus_message_iter_append_basic(&iter, DBUS_TYPE_STRING, &s);
		return reply;
	}

	dbus_message_iter_open_container(&iter, DBUS_TYPE_ARRAY, "{sv}", &dict);
	{
		dbus_uint32_t pid = 4242;
		append_entry(&dict, "ProcessID", DBUS_TYPE_UINT32, &pid);
	}
	if (strcmp(c->kind, "oddtypes") == 0) {
		const char *s = "1000";
		dbus_int32_t n = 7;
		append_entry(&dict, "UnixUserID", DBUS_TYPE_STRING, &s);
		append_entry(&dict, "LinuxSecurityLabel", DBUS_TYPE_INT32, &n);
	} else if (strcmp(c->kind, "ok") == 0) {
		append_entry(&dict, "UnixUserID", DBUS_TYPE_UINT32, &c->uid);
	}
	if (c->label != NULL)
		append_label(&dict, c->label);
	dbus_message_iter_close_container(&iter, &dict);
	return reply;
}
#define dbus_connection_send_with_reply_and_block fake_send_with_reply_and_block

static int out_of_memory;
static DBusMessage *fake_new_method_call(const char *dest, const char *path, const char *iface,
					const char *method)
{
	if (out_of_memory) {
		out_of_memory = 0;
		return NULL;
	}
	return dbus_message_new_method_call(dest, path, iface, method);
}
#define dbus_message_new_method_call fake_new_method_call

#include "caller_policy_code.c"

int main(void)
{
	char line[512];

	known = g_hash_table_new(g_str_hash, g_str_equal);

	while (fgets(line, sizeof line, stdin)) {
		char cmd[32] = "", a[128] = "", b[128] = "", c[256] = "", d[64] = "", e[64] = "";

		line[strcspn(line, "\n")] = 0;
		sscanf(line, "%31s %127s %127s %255s %63s %63s", cmd, a, b, c, d, e);

		if (strcmp(cmd, "init") == 0) {
			printf("plugin %s, priority %d: %d\n", plugin.name, plugin.priority,
				plugin.init());
		} else if (strcmp(cmd, "exit") == 0) {
			plugin.exit();
		} else if (strcmp(cmd, "oom") == 0) {
			out_of_memory = 1;
		} else if (strcmp(cmd, "creds") == 0) {
			struct creds *cr = g_new0(struct creds, 1);
			char *end;

			cr->uid = (dbus_uint32_t) strtoul(b, &end, 10);
			cr->kind = g_strdup(*end == 0 ? "ok" : b);
			cr->label = c[0] && strcmp(c, "-") != 0 ? g_strdup(c) : NULL;
			/* "LABEL (mode)" comes as two words */
			if (cr->label && strchr(line, '(')) {
				g_free(cr->label);
				cr->label = g_strdup(strstr(line, c));
			}
			g_hash_table_insert(known, g_strdup(a), cr);
		} else if (strcmp(cmd, "call") == 0) {
			int oom = out_of_memory;
			DBusMessage *msg;

			out_of_memory = 0;
			msg = dbus_message_new_method_call("org.ofono", "/ril_0",
					strcmp(b, "-") ? b : NULL, c);
			out_of_memory = oom;
			DBusMessage *reply;

			if (strcmp(a, "-") != 0)
				dbus_message_set_sender(msg, a);
			if (strcmp(d, "#") == 0) {
				dbus_int32_t n = 1;	/* "#": a number instead of a name */

				dbus_message_append_args(msg, DBUS_TYPE_INT32, &n, DBUS_TYPE_INVALID);
			} else if (d[0] && strcmp(d, "-") != 0) {
				const char *name = d;
				dbus_bool_t on = TRUE;
				DBusMessageIter iter, var;

				dbus_message_iter_init_append(msg, &iter);
				dbus_message_iter_append_basic(&iter, DBUS_TYPE_STRING, &name);
				dbus_message_iter_open_container(&iter, DBUS_TYPE_VARIANT, "b", &var);
				dbus_message_iter_append_basic(&var, DBUS_TYPE_BOOLEAN, &on);
				dbus_message_iter_close_container(&iter, &var);
			}
			dbus_message_set_serial(msg, 7);
			if (filter == NULL) {
				printf("no filter\n");
			} else if ((reply = filter(NULL, msg,
					e[0] && strcmp(e, "none") ? e : NULL)) == NULL) {
				printf("allowed\n");
			} else {
				printf("refused %s to serial %u\n", dbus_message_get_error_name(reply),
					dbus_message_get_reply_serial(reply));
				dbus_message_unref(reply);
			}
			dbus_message_unref(msg);
		} else {
			printf("unknown %s\n", cmd);
		}
		fflush(stdout);
	}
	return 0;
}
