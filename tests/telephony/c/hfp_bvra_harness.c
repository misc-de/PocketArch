/* The hands-free gateway's AT command parser (rfcomm_hfp_ag in spa/plugins/bluez5/backend-native.c,
 * with our patches) as a headset meets it, without Bluetooth: the replies it writes to the RFCOMM
 * socket, and the VoiceRecognition signal it sends the voice assistant on the session bus
 * (DBUS_SESSION_BUS_ADDRESS). The rest of the plugin (devices, transports, the ModemManager
 * proxy, the telephony service) is stubbed.
 *
 * Usage: hfp_bvra_harness MODEM NETWORK COMMAND...
 * MODEM 0|1: whether a modem is there (mm_is_available), NETWORK 0|1: whether it has service.
 * Prints "COMMAND -> REPLY[|REPLY...]" per command, "unhandled" when the parser leaves it to its
 * caller (which answers ERROR). */

#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>

#include <spa/support/log-impl.h>

#include "backend-native.c"

#include "hfp_plugin_stubs.h"

/* ----- spa_dbus: the session bus of the test ----- */

static DBusConnection *session;

static void *session_get(struct spa_dbus_connection *conn) { return session; }
static void session_destroy(struct spa_dbus_connection *conn) {}
static struct spa_dbus_connection session_wrapper = {
	.version = SPA_VERSION_DBUS_CONNECTION,
	.get = session_get,
	.destroy = session_destroy,
};

static struct spa_dbus_connection *get_connection(void *object, enum spa_dbus_type type)
{
	return type == SPA_DBUS_TYPE_SESSION && session ? &session_wrapper : NULL;
}

static const struct spa_dbus_methods dbus_methods = {
	.version = SPA_VERSION_DBUS_METHODS,
	.get_connection = get_connection,
};

int main(int argc, char *argv[])
{
	SPA_LOG_IMPL(logger);
	struct spa_dbus dbus = { SPA_INTERFACE_INIT(SPA_TYPE_INTERFACE_DBus, SPA_VERSION_DBUS,
						    &dbus_methods, NULL) };
	static struct spa_bt_device device = { .address = "00:11:22:33:44:55" };
	struct impl backend = { 0 };
	struct rfcomm rfcomm = { 0 };
	DBusError err;
	int sv[2];

	if (argc < 3)
		return 2;
	modem_present = atoi(argv[1]);

	dbus_error_init(&err);
	if (getenv("DBUS_SESSION_BUS_ADDRESS")) {
		session = dbus_bus_get_private(DBUS_BUS_SESSION, &err);
		if (session == NULL) {
			fprintf(stderr, "no session bus: %s\n", err.message);
			return 1;
		}
		dbus_connection_set_exit_on_disconnect(session, false);
	}
	if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) < 0)
		return 1;

	backend.log = &logger.log;
	backend.dbus = &dbus;
	backend.modem.network_has_service = atoi(argv[2]);
	rfcomm.backend = &backend;
	rfcomm.device = &device;
	rfcomm.source.fd = sv[0];
	rfcomm.slc_configured = true;	/* AT+BRSF, CIND, CMER done */
	spa_list_init(&rfcomm.available_codec_list);
	spa_list_init(&rfcomm.cmd_send_queue);

	for (int i = 3; i < argc; i++) {
		char command[RFCOMM_MESSAGE_MAX_LENGTH + 1];
		bool handled;

		snprintf(command, sizeof(command), "%s", argv[i]);
		handled = rfcomm_hfp_ag(&rfcomm, command);
		print_replies(sv[1], argv[i], handled);
	}

	if (session) {
		dbus_connection_flush(session);
		dbus_connection_close(session);
		dbus_connection_unref(session);
	}
	close(sv[0]);
	close(sv[1]);
	return 0;
}
