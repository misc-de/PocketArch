/* A hands-free unit whose link drops while ModemManager still has its AT command: the RFCOMM part
 * of spa/plugins/bluez5/backend-native.c together with modemmanager.c (with our patches), on the
 * test's own session bus with fake_modemmanager_calls.py. The link is a socket pair and its events
 * are handed over by hand; the rest of the plugin is stubbed (hfp_plugin_stubs.h). Meant to be
 * built with AddressSanitizer: the freed struct rfcomm must not be touched again.
 *
 * Usage: hfp_disconnect_harness STEP...
 * STEP: connect (a unit with a finished service level connection), drop (its link is lost),
 * calls=N (runs the bus until the gateway knows N calls), run=MILLISECONDS, anything else: sent
 * as one packet of the unit, "/" stands for the end of a command.
 * Prints "STEP -> REPLY[|REPLY...]" per step. */

#define HFP_REAL_MODEMMANAGER

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include <spa/support/log-impl.h>

#include "backend-native.c"

#include "hfp_plugin_stubs.h"

/* ----- the ring timer of an incoming call: never fires here ----- */

static struct spa_source ring_timer;

static struct spa_source *utils_add_timer(void *object, spa_source_timer_func_t func, void *data)
{
	return &ring_timer;
}

static int utils_update_timer(void *object, struct spa_source *source, struct timespec *value,
			      struct timespec *interval, bool absolute)
{
	return 0;
}

static const struct spa_loop_utils_methods utils_methods = {
	SPA_VERSION_LOOP_UTILS_METHODS,
	.add_timer = utils_add_timer,
	.update_timer = utils_update_timer,
};

static struct impl backend;
static struct rfcomm *unit;
static int remote = -1;

static long now_ms(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void run_ms(long ms)
{
	for (long end = now_ms() + ms; now_ms() < end;)
		dbus_connection_read_write_dispatch(backend.conn, 10);
}

static int calls_known(void)
{
	struct call *call;
	int n = 0;

	spa_list_for_each(call, mm_get_calls(backend.modemmanager), link)
		n += call->number != NULL;    /* its properties were read */
	return n;
}

static void connect_unit(void)
{
	static struct spa_bt_device device = { .address = "02:00:00:00:00:01" };
	int sv[2];

	if (remote >= 0)
		close(remote);
	if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) < 0)
		exit(1);
	remote = sv[1];
	unit = calloc(1, sizeof(*unit));
	unit->backend = &backend;
	unit->device = &device;
	unit->profile = SPA_BT_PROFILE_HFP_HF;
	unit->source.data = unit;
	unit->source.fd = sv[0];
	unit->slc_configured = true;
	spa_list_init(&unit->available_codec_list);
	spa_list_init(&unit->supported_codec_list);
	spa_list_init(&unit->updated_call_list);
	spa_list_init(&unit->cmd_send_queue);
	spa_hook_list_init(&device.listener_list);
	spa_bt_device_add_listener(&device, &unit->device_listener, &device_events, unit);
	spa_list_append(&backend.rfcomm_list, &unit->link);
}

int main(int argc, char *argv[])
{
	SPA_LOG_IMPL(logger);
	static const struct spa_dict_item items[] = {
		{ "bluez5.hfphsp-backend-native-modem", "any" },
	};
	const struct spa_dict info = SPA_DICT_INIT_ARRAY(items);
	struct spa_loop_utils utils = { SPA_INTERFACE_INIT(SPA_TYPE_INTERFACE_LoopUtils,
							    SPA_VERSION_LOOP_UTILS, &utils_methods, NULL) };
	DBusError err;

	dbus_error_init(&err);
	backend.conn = dbus_bus_get_private(DBUS_BUS_SESSION, &err);
	if (backend.conn == NULL) {
		fprintf(stderr, "no session bus: %s\n", err.message);
		return 1;
	}
	dbus_connection_set_exit_on_disconnect(backend.conn, false);
	backend.log = &logger.log;
	backend.loop_utils = &utils;
	spa_list_init(&backend.rfcomm_list);
	backend.modemmanager = mm_register(backend.log, backend.conn, &info, &mm_ops, &backend);
	if (backend.modemmanager == NULL)
		return 1;
	for (long end = now_ms() + 10000; !backend.modem.network_has_service;) {
		if (now_ms() > end)
			return 1;
		run_ms(10);
	}

	for (int i = 1; i < argc; i++) {
		const char *step = argv[i];

		if (strcmp(step, "connect") == 0) {
			connect_unit();
		} else if (strcmp(step, "drop") == 0) {
			unit->source.rmask = SPA_IO_HUP;
			rfcomm_event(&unit->source);
		} else if (strncmp(step, "calls=", 6) == 0) {
			for (long end = now_ms() + 10000; calls_known() != atoi(step + 6);) {
				if (now_ms() > end)
					return 3;
				run_ms(10);
			}
		} else if (strncmp(step, "run=", 4) == 0) {
			run_ms(atol(step + 4));
		} else {
			char packet[128];
			char *end;

			snprintf(packet, sizeof(packet), "%s/", step);
			while ((end = strchr(packet, '/')))
				*end = '\r';
			if (send(remote, packet, strlen(packet), 0) < 0)
				return 1;
			unit->source.rmask = SPA_IO_IN;
			rfcomm_event(&unit->source);
			dbus_connection_flush(backend.conn);
		}
		print_replies(remote, step, true);
	}

	mm_unregister(backend.modemmanager);
	backend.modemmanager = NULL;
	if (!spa_list_is_empty(&backend.rfcomm_list))
		rfcomm_free(unit);
	free(backend.modem.operator_name);
	dbus_connection_close(backend.conn);
	dbus_connection_unref(backend.conn);
	close(remote);
	return 0;
}
