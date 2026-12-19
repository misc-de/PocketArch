/* Who may use oFono's eUICC channels (ofono-sailfish 0001, caller_is_lpa in src/sim-euicc.c): the
 * function comes from the patch (euicc_access_code.c, written by the test) and runs against
 * stand-ins for the bus's answer about the caller's user and for the user database.
 *
 *   harness SENDER UID LPA_UID
 *
 * SENDER "-" for a message without one; UID the user the bus names for SENDER, -1 when it cannot
 * tell; LPA_UID the user id of the LPA's system user, "none" when it does not exist. Prints
 * "allowed" or "denied", and every question asked on the way. */

#include <dbus/dbus.h>
#include <glib.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static unsigned long bus_uid;
static struct passwd lpa;
static gboolean lpa_exists;

static DBusConnection *ofono_dbus_get_connection(void)
{
	return NULL;
}

static unsigned long fake_get_unix_user(DBusConnection *conn, const char *name, DBusError *error)
{
	printf("bus asked for %s\n", name);
	return bus_uid;
}

static struct passwd *fake_getpwnam(const char *name)
{
	printf("user looked up: %s\n", name);
	return lpa_exists ? &lpa : NULL;
}

#define dbus_bus_get_unix_user fake_get_unix_user
#define getpwnam fake_getpwnam

#include "euicc_access_code.c"

int main(int argc, char **argv)
{
	DBusMessage *msg;

	if (argc != 4)
		return 2;

	bus_uid = strtol(argv[2], NULL, 10);
	lpa_exists = strcmp(argv[3], "none") != 0;
	lpa.pw_uid = lpa_exists ? strtoul(argv[3], NULL, 10) : 0;

	msg = dbus_message_new_method_call("org.ofono", "/ril_1",
				"org.plinius.ofono.EuiccChannel", "Open");
	if (strcmp(argv[1], "-"))
		dbus_message_set_sender(msg, argv[1]);

	printf("%s\n", caller_is_lpa(msg) ? "allowed" : "denied");
	dbus_message_unref(msg);
	return 0;
}
