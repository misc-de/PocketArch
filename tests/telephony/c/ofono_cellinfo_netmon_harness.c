/* oFono's NetworkMonitor driver as built (plugins/cellinfo-netmon.c with src/cell-info-control.c),
 * against stand-ins for its two sides:
 *
 * - the modem's cell list, which behaves like binder_cell_info.c of ofono-binder-plugin: switched
 *   off it keeps the cells to itself, switched on it shows them and reports the change at once,
 *   before the call returns;
 * - the core (src/netmon.c), which holds one pending D-Bus call and answers it once. An answer
 *   without a pending call aborts oFono (dbus_message_new_method_return(NULL)); here it is
 *   printed as "ABORT" and ends the program.
 *
 * Commands, one per argument:
 *   cell=RSRP,RSRQ   the modem reports one registered LTE cell (as in Android's LteSignalStrength)
 *   request          GetServingCellInformation
 *   wait=MS          the main loop runs that long
 *   modem-gone       the driver is removed
 */

#include "ofono.h"
#include <ofono/cell-info.h>
#include <ofono/log.h>
#include <ofono/netmon.h>
#include <ofono/sim-mnclength.h>
#include "cell-info-control.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ----- the modem's cell list ----- */

static const ofono_cell_ptr no_cells[] = { NULL };
static struct ofono_cell cell;
static const ofono_cell_ptr known_cells[] = { &cell, NULL };
static gboolean known, enabled;
static struct { unsigned long id; ofono_cell_info_cb_t cb; void *data; } handlers[4];
static unsigned long last_id;
static struct ofono_cell_info info;

static void changed(void)
{
	for (guint i = 0; i < G_N_ELEMENTS(handlers); i++)
		if (handlers[i].id)
			handlers[i].cb(&info, handlers[i].data);
}

static unsigned long add_handler(struct ofono_cell_info *ci, ofono_cell_info_cb_t cb, void *data)
{
	for (guint i = 0; i < G_N_ELEMENTS(handlers); i++)
		if (!handlers[i].id) {
			handlers[i].cb = cb;
			handlers[i].data = data;
			return handlers[i].id = ++last_id;
		}
	abort();
}

static void remove_handler(struct ofono_cell_info *ci, unsigned long id)
{
	for (guint i = 0; i < G_N_ELEMENTS(handlers); i++)
		if (handlers[i].id == id)
			memset(&handlers[i], 0, sizeof handlers[i]);
}

static void set_enabled(struct ofono_cell_info *ci, ofono_bool_t on)
{
	if (enabled == !!on)
		return;
	enabled = !!on;
	info.cells = enabled && known ? known_cells : no_cells;
	if (known)
		changed();
}

static const struct ofono_cell_info_proc proc = {
	.add_change_handler = add_handler,
	.remove_handler = remove_handler,
	.set_enabled = set_enabled,
};
static struct ofono_cell_info info = { &proc, no_cells };

static void report_cell(int rsrp, int rsrq)
{
	cell.type = OFONO_CELL_TYPE_LTE;
	cell.registered = TRUE;
	cell.info.lte = (struct ofono_cell_info_lte) {
		.mcc = 1, .mnc = 1, .ci = 1000, .pci = 1, .tac = 1, .earfcn = 6300,
		.signalStrength = 14, .rsrp = rsrp, .rsrq = rsrq,
		.rssnr = OFONO_CELL_INVALID_VALUE, .cqi = OFONO_CELL_INVALID_VALUE,
		.timingAdvance = OFONO_CELL_INVALID_VALUE,
	};
	known = TRUE;
	if (enabled) {
		info.cells = known_cells;
		changed();
	}
}

/* ----- the core ----- */

struct ofono_netmon { void *data; gboolean pending; GString *reply; };
static struct ofono_netmon netmon;
extern const struct ofono_netmon_driver cellinfo_netmon_driver;

void ofono_netmon_set_data(struct ofono_netmon *n, void *data) { n->data = data; }
void *ofono_netmon_get_data(struct ofono_netmon *n) { return n->data; }
void ofono_netmon_register(struct ofono_netmon *n) { }
int ofono_netmon_driver_register(const struct ofono_netmon_driver *d) { return 0; }
void ofono_netmon_driver_unregister(const struct ofono_netmon_driver *d) { }
const char *ofono_modem_get_path(struct ofono_modem *modem) { return "/ril_0"; }
void ofono_dbg(const struct ofono_debug_desc *desc, const char *format, ...) { }
int ofono_sim_mnclength_get_mnclength_mccmnc(int mcc, int mnc) { return 2; }

void ofono_netmon_serving_cell_notify(struct ofono_netmon *n, enum ofono_netmon_cell_type type,
				      int info_type, ...)
{
	va_list args;

	if (!n->pending)
		return;
	if (n->reply)
		g_string_free(n->reply, TRUE);
	n->reply = g_string_new("");
	va_start(args, info_type);
	for (int t = info_type; t != OFONO_NETMON_INFO_INVALID; t = va_arg(args, int)) {
		if (t == OFONO_NETMON_INFO_MCC || t == OFONO_NETMON_INFO_MNC) {
			(void) va_arg(args, char *);
			continue;
		}
		int value = va_arg(args, int);
		if (t == OFONO_NETMON_INFO_RSRP)
			g_string_append_printf(n->reply, " RSRP=%d", value);
		if (t == OFONO_NETMON_INFO_RSRQ)
			g_string_append_printf(n->reply, " RSRQ=%d", value);
		if (t == OFONO_NETMON_INFO_RSSI)
			g_string_append_printf(n->reply, " Strength=%d", value);
	}
	va_end(args);
}

static void answer(const struct ofono_error *error, void *data)
{
	if (!netmon.pending) {
		printf("ABORT\n");
		exit(0);
	}
	printf("reply%s\n", netmon.reply ? netmon.reply->str : " empty");
	if (netmon.reply)
		g_string_free(netmon.reply, TRUE);
	netmon.reply = NULL;
	netmon.pending = FALSE;
}

/* ----- commands ----- */

static gboolean stop(gpointer loop)
{
	g_main_loop_quit(loop);
	return G_SOURCE_REMOVE;
}

static void run(guint ms)
{
	GMainLoop *loop = g_main_loop_new(NULL, FALSE);

	g_timeout_add(ms, stop, loop);
	g_main_loop_run(loop);
	g_main_loop_unref(loop);
}

int main(int argc, char **argv)
{
	CellInfoControl *ctl = cell_info_control_get("/ril_0");
	int a, b;

	setvbuf(stdout, NULL, _IOLBF, 0);
	cell_info_control_set_cell_info(ctl, &info);
	cellinfo_netmon_driver.probe(&netmon, 0, NULL);
	run(1);
	for (int i = 1; i < argc; i++) {
		if (sscanf(argv[i], "cell=%d,%d", &a, &b) == 2) {
			report_cell(a, b);
		} else if (sscanf(argv[i], "wait=%d", &a) == 1) {
			run(a);
		} else if (!strcmp(argv[i], "request")) {
			if (netmon.pending) {
				printf("busy\n");
				continue;
			}
			netmon.pending = TRUE;
			cellinfo_netmon_driver.request_update(&netmon, answer, NULL);
		} else if (!strcmp(argv[i], "modem-gone")) {
			cellinfo_netmon_driver.remove(&netmon);
			printf("gone, %s\n", enabled ? "still enabled" : "disabled");
		} else {
			return 2;
		}
	}
	cell_info_control_unref(ctl);
	return 0;
}
