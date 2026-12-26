/* The hands-free gateway's dummy call (sco_acquire_cb and sco_release_cb in
 * spa/plugins/bluez5/backend-native.c, with our patches) next to the modem's calls (set_call_setup,
 * set_call_active, as the ModemManager proxy reports them): the indicators a headset that rings
 * in-band is sent, without Bluetooth. The SCO socket and the loops are stand-ins; the rest of the
 * plugin is stubbed (hfp_plugin_stubs.h).
 *
 * Usage: hfp_dummy_call_harness EVENT...
 * EVENT: acquire, release (the SCO link of the headset's transport), setup=N (call setup:
 * 0 none, 1 incoming, 2 dialing, 3 alerting), active=0|1 (a call in progress), ring (the ring
 * timer's next second).
 * Prints "EVENT -> REPLY[|REPLY...]" per event. */

#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include <spa/support/log-impl.h>

#include "backend-native.c"

#include "hfp_plugin_stubs.h"

/* ----- the main loop (the SCO socket's source) and the ring timer ----- */

static struct spa_loop main_loop;
static struct spa_source ring_timer;

static int loop_add_source(void *object, struct spa_source *source)
{
	source->loop = &main_loop;
	return 0;
}

static int loop_remove_source(void *object, struct spa_source *source)
{
	source->loop = NULL;
	return 0;
}

static const struct spa_loop_methods loop_methods = {
	SPA_VERSION_LOOP_METHODS,
	.add_source = loop_add_source,
	.remove_source = loop_remove_source,
};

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

int main(int argc, char *argv[])
{
	SPA_LOG_IMPL(logger);
	struct spa_loop_utils utils = { SPA_INTERFACE_INIT(SPA_TYPE_INTERFACE_LoopUtils,
							    SPA_VERSION_LOOP_UTILS, &utils_methods, NULL) };
	static struct spa_bt_adapter adapter = { .bus_type = BUS_TYPE_OTHER };
	static struct spa_bt_device device = { .address = "00:11:22:33:44:55", .adapter = &adapter };
	struct impl backend = { 0 };
	struct rfcomm rfcomm = { 0 };
	struct transport_data td = { .rfcomm = &rfcomm };
	struct spa_bt_transport t = { 0 };
	int sv[2];

	main_loop = (struct spa_loop) { SPA_INTERFACE_INIT(SPA_TYPE_INTERFACE_Loop, SPA_VERSION_LOOP,
							   &loop_methods, NULL) };
	modem_present = true;
	if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv) < 0)
		return 1;

	backend.log = &logger.log;
	backend.main_loop = &main_loop;
	backend.loop_utils = &utils;
	backend.modem.network_has_service = true;
	spa_list_init(&backend.rfcomm_list);

	/* A headset after AT+CMER=3,0,0,1, ringing in-band */
	rfcomm.backend = &backend;
	rfcomm.device = &device;
	rfcomm.profile = SPA_BT_PROFILE_HFP_HF;
	rfcomm.source.fd = sv[0];
	rfcomm.slc_configured = true;
	rfcomm.cind_call_notify = true;
	rfcomm.in_band_ring = true;
	rfcomm.transport = &t;
	spa_list_init(&rfcomm.available_codec_list);
	spa_list_init(&rfcomm.cmd_send_queue);
	spa_list_append(&backend.rfcomm_list, &rfcomm.link);

	t.backend = &backend.this;
	t.path = "/transport";
	t.device = &device;
	t.user_data = &td;
	t.fd = -1;

	for (int i = 1; i < argc; i++) {
		const char *event = argv[i];

		if (strcmp(event, "acquire") == 0) {
			/* The socket BlueZ connected; sco_destroy_cb closes it */
			t.fd = open("/dev/null", O_RDWR);
			if (sco_acquire_cb(&t, false) < 0)
				return 1;
			t.state = SPA_BT_TRANSPORT_STATE_ACTIVE;
		} else if (strcmp(event, "release") == 0) {
			sco_release_cb(&t);
			t.state = SPA_BT_TRANSPORT_STATE_IDLE;
		} else if (strncmp(event, "setup=", 6) == 0) {
			set_call_setup(atoi(event + 6), &backend);
		} else if (strncmp(event, "active=", 7) == 0) {
			set_call_active(atoi(event + 7), &backend);
		} else if (strcmp(event, "ring") == 0) {
			ring_timer_event(&backend, 1);
		} else {
			fprintf(stderr, "unknown event %s\n", event);
			return 2;
		}
		print_replies(sv[1], event, true);
	}

	close(sv[0]);
	close(sv[1]);
	return 0;
}
