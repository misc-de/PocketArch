# ctwo-display-config (ctwo-device): the two services of Qualcomm's display composer that
# Motorola's light sensor service needs on the Edge 50 Ultra. display.qservice speaks to the
# binder driver itself: its ioctls are faked here, print what the service writes and hand it
# scripted returns. dpmd's INwMgr, which cnd looks for, is a second name there. IDisplayConfig goes through libgbinder: fakes/ctwo-display/gbinder.h, with
# services that end and come back as new objects. The display's files, phoc's colour and setprop
# live in tmp.

import os
import struct

import pytest

from dhw_harness import FAKES, PKG, build_harness, kv, run, sandboxed_source

SRC = PKG / "ctwo-device" / "ctwo-display-config.c"
CTWO_FAKES = FAKES / "ctwo-display"

EXT = "vendor.moto_sensorext"
HAL = "vendor.sensors-hal-multihal"
TF_ONE_WAY, TF_STATUS_CODE, TF_ACCEPT_FDS = 0x01, 0x08, 0x10
UNKNOWN_TRANSACTION, PERMISSION_DENIED = -74, -1
MAGIC = 0x676D736D
PING, INTERFACE = 0x5F504E47, 0x5F4E5446
VERSION, HASH = 0xFFFFFF, 0xFFFFFE

HARNESS = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <glib.h>
#include <glib-unix.h>
#include <linux/android/binder.h>
#include <linux/dma-buf.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

static int harness_ioctl(int fd, unsigned long req, ...);
static void *harness_mmap(void *addr, size_t len, int prot, int flags, int fd, off_t off);
static int harness_usleep(useconds_t us);
static gboolean harness_spawn_sync(const gchar *wd, gchar **argv, gchar **envp, GSpawnFlags flags,
				   GSpawnChildSetupFunc setup, gpointer data, gchar **out, gchar **err, gint *status,
				   GError **error);
#define ioctl harness_ioctl
#define mmap harness_mmap
#define usleep harness_usleep
#define g_spawn_sync harness_spawn_sync
#define main real_main
#include "ctwo-display-config.c"
#undef main
#undef g_spawn_sync
#undef usleep
#undef mmap
#undef ioctl

/* ---- the binder driver ---- */
static int fake_version = BINDER_CURRENT_PROTOCOL_VERSION;
static int fake_version_fails, fake_rw_fails;
static GPtrArray *queue;   /* GByteArray: what each read returns */
static int queue_fifo = -1; /* one byte per queued read, so poll() sees it */
static char vnd_map[128 * 1024];

static void hex(const uint8_t *d, size_t n)
{
	for (size_t i = 0; i < n; i++)
		printf("%02x", d[i]);
}

static void log_writes(const uint8_t *p, size_t len)
{
	size_t i = 0;

	while (i + 4 <= len) {
		uint32_t cmd;

		memcpy(&cmd, p + i, 4);
		i += 4;
		switch (cmd) {
		case BC_ENTER_LOOPER:
			printf("bc=enter-looper\n");
			break;
		case BC_TRANSACTION:
		case BC_REPLY: {
			struct binder_transaction_data tr;

			memcpy(&tr, p + i, sizeof(tr));
			printf("bc=%s handle=%u code=%u flags=%u data=", cmd == BC_REPLY ? "reply" : "transaction",
			       tr.target.handle, tr.code, tr.flags);
			hex((const uint8_t *)(uintptr_t)tr.data.ptr.buffer, tr.data_size);
			printf(" offsets=");
			for (size_t o = 0; o < tr.offsets_size / sizeof(binder_size_t); o++)
				printf("%s%llu", o ? "," : "",
				       (unsigned long long)((const binder_size_t *)(uintptr_t)tr.data.ptr.offsets)[o]);
			printf("\n");
			break;
		}
		case BC_FREE_BUFFER: {
			binder_uintptr_t b;

			memcpy(&b, p + i, sizeof(b));
			printf("bc=free-buffer %llx\n", (unsigned long long)b);
			break;
		}
		case BC_INCREFS_DONE:
		case BC_ACQUIRE_DONE: {
			struct binder_ptr_cookie pc;

			memcpy(&pc, p + i, sizeof(pc));
			printf("bc=%s %llx %llx\n", cmd == BC_INCREFS_DONE ? "increfs-done" : "acquire-done",
			       (unsigned long long)pc.ptr, (unsigned long long)pc.cookie);
			break;
		}
		case BC_INCREFS:
		case BC_ACQUIRE: {
			uint32_t h;

			memcpy(&h, p + i, 4);
			printf("bc=%s %u\n", cmd == BC_INCREFS ? "increfs" : "acquire", h);
			break;
		}
		case BC_REQUEST_DEATH_NOTIFICATION: {
			struct binder_handle_cookie hc;

			memcpy(&hc, p + i, sizeof(hc));
			printf("bc=death-notice %u %llx\n", hc.handle, (unsigned long long)hc.cookie);
			break;
		}
		default:
			printf("bc=unknown %x\n", cmd);
			return;
		}
		i += _IOC_SIZE(cmd);
	}
}

static int harness_ioctl(int fd, unsigned long req, ...)
{
	va_list ap;
	void *arg;

	va_start(ap, req);
	arg = va_arg(ap, void *);
	va_end(ap);
	switch (req) {
	case BINDER_VERSION:
		if (fake_version_fails) {
			errno = EINVAL;
			return -1;
		}
		((struct binder_version *)arg)->protocol_version = fake_version;
		return 0;
	case BINDER_SET_MAX_THREADS:
		return 0;
	case DMA_BUF_IOCTL_SYNC:
		printf("dma-sync=%llu\n", (unsigned long long)((struct dma_buf_sync *)arg)->flags);
		return 0;
	case BINDER_WRITE_READ: {
		struct binder_write_read *bwr = arg;

		if (fake_rw_fails) {
			errno = EIO;
			return -1;
		}
		log_writes((const uint8_t *)(uintptr_t)bwr->write_buffer, bwr->write_size);
		bwr->write_consumed = bwr->write_size;
		bwr->read_consumed = 0;
		if (bwr->read_size && queue && queue->len) {
			GByteArray *b = g_ptr_array_steal_index(queue, 0);
			char c;

			memcpy((void *)(uintptr_t)bwr->read_buffer, b->data, MIN(b->len, bwr->read_size));
			bwr->read_consumed = MIN(b->len, bwr->read_size);
			g_byte_array_unref(b);
			if (queue_fifo >= 0 && read(queue_fifo, &c, 1) != 1)
				printf("fifo-read-failed\n");
		}
		return 0;
	}
	}
	errno = ENOTTY;
	return -1;
}

static void *harness_mmap(void *addr, size_t len, int prot, int flags, int fd, off_t off)
{
	if (fd >= 0 && fd == vnd_fd)
		return vnd_map;
	return mmap(addr, len, prot, flags, fd, off);
}

static int harness_usleep(useconds_t us)
{
	return 0;
}

/* setprop runs for real (a script in tmp); a restart it asked for then happens: the old object
 * ends (not for HARNESS_NO_DEATH), and a new one takes the name (not for HARNESS_NO_RETURN) */
static gboolean harness_spawn_sync(const gchar *wd, gchar **argv, gchar **envp, GSpawnFlags flags,
				   GSpawnChildSetupFunc setup, gpointer data, gchar **out, gchar **err, gint *status,
				   GError **error)
{
	gboolean ok = g_spawn_sync(wd, argv, envp, flags, setup, data, out, err, status, error);
	const char *no_death = g_getenv("HARNESS_NO_DEATH"), *no_return = g_getenv("HARNESS_NO_RETURN");

	if (!ok || !g_spawn_check_wait_status(*status, NULL))
		return ok;
	for (size_t i = 0; i < CHAIN_LEN; i++) {
		int st;
		GBinderRemoteObject *old;

		if (strcmp(chain[i].name, argv[2]) != 0)
			continue;
		old = gbinder_servicemanager_get_service_sync(&fake_gb_sm, chain[i].service, &st);
		if (!old)
			break;
		if (!no_death || strcmp(no_death, argv[2]) != 0)
			fake_gb_kill(old->id);
		if (!no_return || strcmp(no_return, argv[2]) != 0)
			fake_gb_set(chain[i].service, old->id + 1);
	}
	return ok;
}

/* ---- returns of the driver ---- */
static uint8_t tx_data[256];

static void append(GByteArray *b, const void *d, size_t n)
{
	g_byte_array_append(b, d, n);
}

static void append32(GByteArray *b, uint32_t v)
{
	append(b, &v, 4);
}

/* A request to display.qservice: token of iface (none for "-", cut for "short") and int args */
static size_t request(const char *iface, const int *args, int nargs, uint8_t *out)
{
	struct parcel p = {0};

	if (strcmp(iface, "-") != 0)
		put_token(&p, strcmp(iface, "huge") ? iface : QSERVICE_IFACE);
	if (strcmp(iface, "huge") == 0) {
		uint32_t n = 1000;

		memcpy(p.data + 12, &n, 4);
	}
	for (int i = 0; i < nargs; i++)
		put32(&p, args[i]);
	if (strcmp(iface, "short") == 0)
		p.len = 10;
	memcpy(out, p.data, p.len);
	return p.len;
}

static void append_returns(GByteArray *b, const char *tok)
{
	struct binder_ptr_cookie pc = {0x1111, 0x2222};
	struct binder_transaction_data tr = {0};

	if (!strcmp(tok, "noop"))
		append32(b, BR_NOOP);
	else if (!strcmp(tok, "complete"))
		append32(b, BR_TRANSACTION_COMPLETE);
	else if (!strcmp(tok, "spawn"))
		append32(b, BR_SPAWN_LOOPER);
	else if (!strcmp(tok, "ok"))
		append32(b, BR_OK);
	else if (!strcmp(tok, "spam"))
		append32(b, BR_ONEWAY_SPAM_SUSPECT);
	else if (!strcmp(tok, "incref") || !strcmp(tok, "acquire") || !strcmp(tok, "release") ||
		 !strcmp(tok, "decref")) {
		append32(b, !strcmp(tok, "incref")    ? BR_INCREFS
			    : !strcmp(tok, "acquire") ? BR_ACQUIRE
			    : !strcmp(tok, "release") ? BR_RELEASE
						      : BR_DECREFS);
		append(b, &pc, sizeof(pc));
	} else if (!strncmp(tok, "tx:", 3) || !strncmp(tok, "secctx:", 7)) {
		int args[2] = {0, 1};

		tr.code = atoi(strchr(tok, ':') + 1);
		tr.data_size = request(QSERVICE_IFACE, args, 2, tx_data);
		tr.data.ptr.buffer = (binder_uintptr_t)(uintptr_t)tx_data;
		if (tok[0] == 't') {
			append32(b, BR_TRANSACTION);
			append(b, &tr, sizeof(tr));
		} else {
			struct binder_transaction_data_secctx sc = {.transaction_data = tr, .secctx = 0};

			append32(b, BR_TRANSACTION_SEC_CTX);
			append(b, &sc, sizeof(sc));
		}
	} else if (!strncmp(tok, "reply:", 6) || !strcmp(tok, "empty-reply")) {
		int32_t v = tok[0] == 'r' ? atoi(tok + 6) : 0;

		/* Each queued reply its own buffer */
		uint8_t *reply_data = g_memdup2(&v, 4);
		tr.data_size = tok[0] == 'r' ? 4 : 0;
		tr.data.ptr.buffer = (binder_uintptr_t)(uintptr_t)reply_data;
		append32(b, BR_REPLY);
		append(b, &tr, sizeof(tr));
	} else if (!strcmp(tok, "dead-reply"))
		append32(b, BR_DEAD_REPLY);
	else if (!strcmp(tok, "failed-reply"))
		append32(b, BR_FAILED_REPLY);
	else if (!strcmp(tok, "frozen-reply"))
		append32(b, BR_FROZEN_REPLY);
	else if (!strcmp(tok, "dead-binder") || !strcmp(tok, "clear-done")) {
		binder_uintptr_t cookie = DEATH_COOKIE;

		append32(b, tok[0] == 'd' ? BR_DEAD_BINDER : BR_CLEAR_DEATH_NOTIFICATION_DONE);
		append(b, &cookie, sizeof(cookie));
	} else if (!strcmp(tok, "error")) {
		append32(b, BR_ERROR);
		append32(b, (uint32_t)-1);
	} else if (!strcmp(tok, "cut")) {
		/* A transaction without its data */
		append32(b, BR_TRANSACTION);
		append32(b, 0);
	}
}

static void queue_returns(char **toks, int n)
{
	for (int i = 0; i < n; i++) {
		GByteArray *b = g_byte_array_new();

		for (char **t = g_strsplit(toks[i], "+", -1), **p = t; *p; p++)
			append_returns(b, *p);
		g_ptr_array_add(queue, b);
		if (queue_fifo >= 0 && write(queue_fifo, "x", 1) != 1)
			printf("fifo-write-failed\n");
	}
}

/* ---- requests of IDisplayConfig: i<int> b<bool> o<object> f<fd> ---- */
static FakeGbValue vals[128];

static void script(char **toks, int n)
{
	for (int i = 0; i < n; i++) {
		vals[i].kind = toks[i][0];
		vals[i].i = g_ascii_strtoll(toks[i] + 1, NULL, 0);
	}
	fake_gb_request_vals = vals;
	fake_gb_request_n = n;
}

static void call_config(guint code)
{
	int status = 99;
	GBinderLocalReply *reply = on_config(&fake_gb_local, &fake_gb_request, code, 0, &status, NULL);

	printf("status=%d\nreply=%s\n", status, reply ? reply->log->str : "none");
}

static gboolean sm_gone(gpointer data)
{
	fake_gb_sm_present = FALSE;
	fake_gb_presence_fn(&fake_gb_sm, NULL);
	return G_SOURCE_REMOVE;
}

static gboolean sm_still_there(gpointer data)
{
	fake_gb_presence_fn(&fake_gb_sm, NULL);
	return G_SOURCE_REMOVE;
}

int main(int argc, char **argv)
{
	const char *cmd = argv[1];

	setvbuf(stdout, NULL, _IOLBF, 0);
	queue = g_ptr_array_new();
	panel = (struct panel){1220, 2712, 144, 449};
	if (!strcmp(cmd, "mode")) {
		struct panel p = {0};
		int rc = parse_mode(argv[2], &p);

		printf("rc=%d\nmode=%d %d %d\n", rc, p.width, p.height, p.refresh);
	} else if (!strcmp(cmd, "panel")) {
		int rc = load_panel(argv[2], atof(argv[3]));

		printf("rc=%d\npanel=%d %d %d %.1f\ndpms=%s\n", rc, panel.width, panel.height, panel.refresh, panel.dpi,
		       dpms_path);
	} else if (!strcmp(cmd, "color")) {
		int rgb[3];

		load_panel(argv[2], 449);
		window_color(rgb);
		printf("rgb=%d %d %d\n", rgb[0], rgb[1], rgb[2]);
	} else if (!strcmp(cmd, "qservice") || !strcmp(cmd, "nwmgr")) {
		/* CODE IFACE ONEWAY ARGS... for each request, separated by "," */
		fake_rw_fails = g_getenv("HARNESS_RW_FAILS") != NULL;
		for (int i = 2; i < argc;) {
			int args[8], n = 0;
			uint8_t data[256];
			struct binder_transaction_data tr = {0};

			tr.code = (uint32_t)g_ascii_strtoull(argv[i], NULL, 0);
			const char *iface = argv[i + 1];
			tr.flags = atoi(argv[i + 2]) ? TF_ONE_WAY : 0;
			tr.cookie = cmd[0] == 'n' ? NWMGR_COOKIE : NODE_COOKIE;
			for (i += 3; i < argc && strcmp(argv[i], ","); i++)
				args[n++] = atoi(argv[i]);
			i++;
			tr.data_size = request(iface, args, n, data);
			tr.data.ptr.buffer = (binder_uintptr_t)(uintptr_t)data;
			on_vnd_transaction(&tr);
		}
	} else if (!strcmp(cmd, "parcel-full")) {
		struct parcel p = {0};

		while (p.len + 4 <= sizeof(p.data))
			put32(&p, 1);
		put32(&p, 2);
		size_t full = p.len;
		p.len -= 8;
		put_string16(&p, "longer than what is left");
		printf("full=%zu\nafter=%zu\n", full, p.len);
	} else if (!strcmp(cmd, "read")) {
		GByteArray *b = g_byte_array_new();

		for (int i = 2; i < argc; i++)
			append_returns(b, argv[i]);
		vnd_status = 12345;
		int got = handle_read(b->data, b->len);
		printf("got=%d\nvnd_status=%d\n", got, vnd_status);
	} else if (!strcmp(cmd, "open")) {
		fake_version = atoi(argv[3]);
		fake_version_fails = atoi(argv[4]);
		printf("rc=%d\n", vnd_open(argv[2]));
	} else if (!strcmp(cmd, "add-service")) {
		/* DEVICE RETURNS...: each a read, its returns joined by "+" */
		if (vnd_open(argv[2]) < 0)
			return 1;
		queue_fifo = open(argv[2], O_RDWR | O_CLOEXEC);
		queue_returns(argv + 3, argc - 3);
		printf("rc=%d\nvnd_status=%d\n", vnd_add_service(QSERVICE_NAME, NODE_COOKIE), vnd_status);
		vnd_watch_service_manager();
	} else if (!strcmp(cmd, "vnd-read")) {
		if (vnd_open(argv[2]) < 0)
			return 1;
		queue_fifo = open(argv[2], O_RDWR | O_CLOEXEC);
		queue_returns(argv + 4, argc - 4);
		fake_rw_fails = atoi(argv[3]);
		printf("got=%d\n", vnd_read(0));
	} else if (!strcmp(cmd, "config")) {
		/* CODE VALUES... for each call, separated by "," */
		for (int i = 2; i < argc;) {
			guint code = (guint)g_ascii_strtoull(argv[i], NULL, 0);
			int start = ++i;

			while (i < argc && strcmp(argv[i], ","))
				i++;
			script(argv + start, i - start);
			call_config(code);
			i++;
		}
	} else if (!strcmp(cmd, "cwb")) {
		/* CONNECTOR SIZE FORMAT MAGIC LEFT TOP RIGHT BOTTOM [NFDS [NINTS [OPTION]]] */
		gint32 size = atoi(argv[3]), nfds = argc > 10 ? atoi(argv[10]) : 2, nints = argc > 11 ? atoi(argv[11]) : 26;
		const char *option = argc > 12 ? argv[12] : "";
		gint32 ints[26] = {(gint32)g_ascii_strtoull(argv[5], NULL, 0), 0x228, 1280, 2712, 1220, 2712, atoi(argv[4]), 0,
				   1, 77, 0, 0x33, 0, size, 0};
		int fd = !strcmp(option, "pipe") ? -1 : memfd_create("buffer", MFD_CLOEXEC), meta = memfd_create("meta", 0);
		int p[2];
		static char *toks[128];
		char **t = toks;

		if (!strcmp(option, "pipe")) {
			if (pipe(p) < 0)
				return 1;
			fd = p[0];
		} else if (ftruncate(fd, size) < 0)
			return 1;
		load_panel(argv[2], 449);
		fake_gb_oneway_status = !strcmp(option, "undelivered") ? -1 : 0;
		*t++ = g_strdup(!strcmp(option, "no-callback") ? "o-1" : "o1");
		*t++ = "i1";
		*t++ = "i1";
		*t++ = "i20";
		for (int i = 6; i <= 9; i++)
			*t++ = g_strdup_printf("i%s", argv[i]);
		*t++ = "b1";
		*t++ = "i1";
		*t++ = "i180";
		*t++ = g_strdup_printf("i%d", nfds);
		for (int i = 0; i < nfds && i < 6; i++) {
			*t++ = "i1";
			*t++ = "i0";
			*t++ = g_strdup_printf("f%d", !strcmp(option, "bad-fd") ? -1 : i ? meta : fd);
		}
		*t++ = g_strdup_printf("i%d", nints);
		for (int i = 0; i < nints && i < 26; i++)
			*t++ = g_strdup_printf("i%d", ints[i]);
		if (!strcmp(option, "cut"))
			t--;
		if (!strcmp(option, "cut-rect"))
			t = toks + 6;
		script(toks, t - toks);
		call_config(SET_CWB_OUTPUT_BUFFER);
		/* The buffer goes back after a frame */
		while (g_main_context_pending(NULL) || fake_gb_objects[1].refs > 0)
			g_main_context_iteration(NULL, TRUE);
		printf("callback-refs=%d\n", fake_gb_objects[1].refs);
		if (strcmp(option, "pipe")) {
			guint8 *px = mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0);
			int at[][2] = {{669, 73}, {772, 176}, {668, 73}, {773, 73}, {669, 72}, {669, 177}};

			for (size_t i = 0; i < G_N_ELEMENTS(at); i++) {
				const guint8 *q = px + ((gsize)at[i][1] * 1280 + at[i][0]) * 4;

				printf("px %d,%d=%d %d %d %d\n", at[i][0], at[i][1], q[0], q[1], q[2], q[3]);
			}
		}
	} else if (!strcmp(cmd, "restart")) {
		/* LATE: the light sensor service registers only at this poll (0: from the start) */
		int late = atoi(argv[2]), polls = 0;

		sm = &fake_gb_sm;
		fake_gb_set(chain[0].service, late ? -1 : 1);
		if (strcmp(argv[3], "no-hal"))
			fake_gb_set(chain[1].service, 3);
		step = 0;
		phase = FIND;
		chain[0].waited_ms = 0;
		while (polls < 5000) {
			if (late && polls == late)
				fake_gb_set(chain[0].service, 1);
			polls++;
			if (restart_poll(NULL) == G_SOURCE_REMOVE)
				break;
		}
		printf("polls=%d\n", polls);
		for (int i = 1; i <= 4; i++)
			printf("object%d=refs %d handler %d dead %d\n", i, fake_gb_objects[i].refs,
			       fake_gb_objects[i].on_death != NULL, fake_gb_objects[i].dead);
	} else if (!strcmp(cmd, "main")) {
		/* SCENARIO [ARGS...] for the real main */
		const char *scenario = argv[2];
		char *margv[4] = {"ctwo-display-config", NULL, NULL, NULL};
		int margc = 1;

		for (int i = 3; i < argc && margc < 3; i++)
			margv[margc++] = argv[i];
		fake_gb_set(chain[0].service, 1);
		fake_gb_set(chain[1].service, 3);
		fake_sd_stop_when_ready = !strcmp(scenario, "ok") || !strcmp(scenario, "sm-there") ||
					  !strcmp(scenario, "vnd-noop") || !strcmp(scenario, "nwmgr-refused");
		fake_gb_sm_none = !strcmp(scenario, "no-sm");
		fake_gb_sm_waits = strcmp(scenario, "sm-waits");
		fake_gb_add_status = !strcmp(scenario, "add-fails") ? -1 : 0;
		queue_fifo = open(g_getenv("HARNESS_VND"), O_RDWR | O_CLOEXEC);
		if (!strcmp(scenario, "refused")) {
			for (int i = 0; i < 20; i++) {
				char *tok = "dead-reply";

				queue_returns(&tok, 1);
			}
		} else {
			/* The answers to both registrations, then what the driver returns */
			char *toks[] = {"noop+reply:0", !strcmp(scenario, "nwmgr-refused") ? "reply:-1" : "noop+reply:0",
					!strcmp(scenario, "vnd-dead") ? "dead-binder" : "noop"};

			queue_returns(toks, !strcmp(scenario, "vnd-dead") || !strcmp(scenario, "vnd-noop") ? 3 : 2);
		}
		if (!strcmp(scenario, "sm-gone"))
			g_idle_add(sm_gone, NULL);
		if (!strcmp(scenario, "sm-there"))
			g_idle_add(sm_still_there, NULL);
		printf("exit=%d\n", real_main(margc, margv));
	}
	fflush(stdout);
	return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    out = tmp_path_factory.mktemp("ctwo-display-config")
    src = sandboxed_source(SRC, out, [
        ('"/dev/binder"', f'"{out}/binder"'),
        ('"/dev/vndbinder"', f'"{out}/vndbinder"'),
        ('"/sys/class/drm/"', f'"{out}/drm/"'),
        ('"/run/user/*/plinius-als-color"', f'"{out}/run/user/*/plinius-als-color"'),
        ('"/usr/bin/setprop"', f'"{out}/setprop"'),
    ])
    assert src.exists()
    binary = build_harness(out, "ctwo_display_config", HARNESS, flags=[f"-I{CTWO_FAKES}"], fakes=False)
    return out, binary


@pytest.fixture
def h(harness):
    """The harness with a fresh tree: the panel's files, no colour, a setprop that logs"""
    out, binary = harness
    for sub in ("drm", "run"):
        _rmtree(out / sub)
    for name in ("vndbinder", "setprop.log"):
        if (out / name).exists() or (out / name).is_symlink():
            (out / name).unlink()
    connector = out / "drm" / "card0-DSI-1"
    connector.mkdir(parents=True)
    (connector / "modes").write_text("1220x2712x144vid\n1220x2712x120vid\n1220x2712x90vid\n1220x2712x60vid\n")
    (connector / "dpms").write_text("On\n")
    setprop = out / "setprop"
    setprop.write_text(f'#!/bin/sh\necho "$@" >> {out}/setprop.log\n'
                       'case "$2" in "$SETPROP_FAILS") exit 1;; esac\nexit 0\n')
    setprop.chmod(0o755)
    os.mkfifo(out / "vndbinder")
    return Harness(out, binary)


def _rmtree(path):
    if not path.exists():
        return
    for p in sorted(path.rglob("*"), key=lambda p: -len(p.parts)):
        if p.is_dir() and not p.is_symlink():
            p.rmdir()
        else:
            p.unlink()
    path.rmdir()


class Harness:
    def __init__(self, out, binary):
        self.out, self.binary = out, binary

    def run(self, *args, env=None, timeout=20):
        e = dict(os.environ)
        e["HARNESS_VND"] = str(self.out / "vndbinder")
        e.update(env or {})
        return run(self.binary, *args, env=e, timeout=timeout)

    def colour(self, uid, text, mtime=None):
        d = self.out / "run" / "user" / str(uid)
        d.mkdir(parents=True, exist_ok=True)
        f = d / "plinius-als-color"
        f.write_text(text)
        if mtime is not None:
            os.utime(f, (mtime, mtime))
        return f

    def setprops(self):
        log = self.out / "setprop.log"
        return log.read_text().splitlines() if log.exists() else []


def lines(out, prefix):
    return [l[len(prefix):] for l in out.splitlines() if l.startswith(prefix)]


def words(hexdata):
    data = bytes.fromhex(hexdata)
    return list(struct.unpack(f"<{len(data) // 4}i", data[:len(data) // 4 * 4]))


def bc(out, kind):
    """The parcels written with one BC_ command: (fields, data)"""
    found = []
    for line in lines(out, f"bc={kind} "):
        fields = dict(f.split("=", 1) for f in line.split())
        found.append((fields, bytes.fromhex(fields["data"])))
    return found


def string16(data, at):
    (n,) = struct.unpack_from("<i", data, at)
    text = data[at + 4:at + 4 + 2 * n].decode("utf-16-le")
    end = at + 4 + 2 * (n + 1)
    return text, (end + 3) & ~3


# ---- the display ----

@pytest.mark.parametrize("line,expected", [
    ("1220x2712x144vid", "0 1220 2712 144"),
    ("1220x2712x120vid\n", "0 1220 2712 120"),
    # Other drivers name no refresh rate
    ("1080x2400", "0 1080 2400 60"),
])
def test_first_mode_of_the_connector(h, line, expected):
    r = kv(h.run("mode", line).stdout)
    assert f"{r['rc']} {r['mode']}" == expected


@pytest.mark.parametrize("line", ["", "vid", "0x2712x60", "1220x-1", "1220x2712x0", "1220x2712x5000"])
def test_no_mode_in_a_bad_line(h, line):
    assert kv(h.run("mode", line).stdout)["rc"] == "-1"


def test_panel_from_the_connectors_files(h):
    r = kv(h.run("panel", "card0-DSI-1", "449").stdout)
    assert r["rc"] == "0"
    # The first mode, the one phoc takes
    assert r["panel"] == "1220 2712 144 449.0"
    assert r["dpms"] == f"{h.out}/drm/card0-DSI-1/dpms"


def test_panel_without_its_connector_fails(h):
    res = h.run("panel", "card0-DSI-9", "449")
    assert kv(res.stdout)["rc"] == "-1"
    assert "card0-DSI-9/modes" in res.stderr


def test_panel_with_an_empty_modes_file_fails(h):
    (h.out / "drm" / "card0-DSI-1" / "modes").write_text("")
    res = h.run("panel", "card0-DSI-1", "449")
    assert kv(res.stdout)["rc"] == "-1"
    assert "no mode in" in res.stderr


# ---- the colour over the sensor ----

def colour(h):
    return kv(h.run("color", "card0-DSI-1").stdout)["rgb"]


def test_middle_grey_without_phocs_colour(h):
    assert colour(h) == "128 128 128"


def test_phocs_colour_fills_the_window(h):
    h.colour(1000, "A:255R:200G:100B:50")
    assert colour(h) == "200 100 50"


def test_black_while_the_display_is_off(h):
    # The panel gives no light then, whatever phoc showed last
    h.colour(1000, "A:255R:255G:255B:255")
    (h.out / "drm" / "card0-DSI-1" / "dpms").write_text("Off\n")
    assert colour(h) == "0 0 0"


def test_display_state_unknown_counts_as_on(h):
    h.colour(1000, "A:255R:10G:20B:30")
    (h.out / "drm" / "card0-DSI-1" / "dpms").unlink()
    assert colour(h) == "10 20 30"


def test_newest_session_counts(h):
    h.colour(1000, "A:255R:1G:2B:3", mtime=1000)
    h.colour(1001, "A:255R:4G:5B:6", mtime=2000)
    h.colour(1002, "A:255R:7G:8B:9", mtime=1500)
    assert colour(h) == "4 5 6"


def test_newer_but_broken_files_do_not_count(h):
    h.colour(1000, "A:255R:1G:2B:3", mtime=1000)
    h.colour(1001, "A:255R:256G:0B:0", mtime=3000)
    h.colour(1002, "R:9G:9B:9", mtime=3000)
    h.colour(1003, "A:255R:9G:9B:9 trailing", mtime=3000)
    h.colour(1004, "", mtime=3000)
    assert colour(h) == "1 2 3"


def test_a_newline_after_the_colour_is_taken(h):
    h.colour(1000, "A:255R:11G:22B:33\n")
    assert colour(h) == "11 22 33"


def test_links_and_directories_are_not_read(h):
    target = h.out / "elsewhere"
    target.write_text("A:255R:9G:9B:9")
    d = h.out / "run" / "user" / "1000"
    d.mkdir(parents=True)
    (d / "plinius-als-color").symlink_to(target)
    (h.out / "run" / "user" / "1001" / "plinius-als-color").mkdir(parents=True)
    try:
        assert colour(h) == "128 128 128"
    finally:
        target.unlink()


def test_same_second_newer_nanoseconds_win(h):
    a = h.colour(1000, "A:255R:1G:1B:1")
    b = h.colour(1001, "A:255R:2G:2B:2")
    os.utime(a, ns=(5_000_000_100, 5_000_000_100))
    os.utime(b, ns=(5_000_000_200, 5_000_000_200))
    assert colour(h) == "2 2 2"


# ---- display.qservice ----

def qservice(h, *requests):
    args = []
    for r in requests:
        args += [*map(str, r), ","]
    return h.run("qservice", *args[:-1])


def test_active_config_is_the_one_mode(h):
    res = qservice(h, (26, "android.display.IQService", 0, 0))
    ((fields, data),) = bc(res.stdout, "reply")
    assert fields["flags"] == "0" and words(data.hex()) == [0]
    # The request's buffer goes back after the reply
    out = res.stdout.splitlines()
    assert out.index(next(l for l in out if l.startswith("bc=reply"))) < out.index(
        next(l for l in out if l.startswith("bc=free-buffer")))


def test_display_attributes_of_the_panel(h):
    res = qservice(h, (28, "android.display.IQService", 0, 0, 0))
    ((fields, data),) = bc(res.stdout, "reply")
    vsync, w, hgt, xdpi, ydpi, panel_type, yuv = struct.unpack("<3i2f2i", data)
    assert fields["flags"] == "0"
    assert (vsync, w, hgt) == (1_000_000_000 // 144, 1220, 2712)
    assert (xdpi, ydpi, panel_type, yuv) == (449.0, 449.0, 0, 0)


def test_ping_and_interface_as_libbinder_answers_them(h):
    res = qservice(h, (PING, "-", 0), (INTERFACE, "-", 0))
    (ping, iface) = bc(res.stdout, "reply")
    assert ping[0]["flags"] == "0" and ping[1] == b""
    assert string16(iface[1], 0)[0] == "android.display.IQService"


def test_unknown_calls_get_unknown_transaction_logged_once(h):
    res = qservice(h, (5, "android.display.IQService", 0), (5, "android.display.IQService", 0),
                   (9, "android.display.IQService", 0))
    replies = bc(res.stdout, "reply")
    assert [(f["flags"], words(d.hex())) for f, d in replies] == [(str(TF_STATUS_CODE), [UNKNOWN_TRANSACTION])] * 3
    assert res.stderr.count("display.qservice: call 5 not answered") == 1
    assert "display.qservice: call 9 not answered" in res.stderr


@pytest.mark.parametrize("iface", ["android.os.IServiceManager", "-", "short", "huge"])
def test_other_interfaces_are_refused(h, iface):
    res = qservice(h, (26, iface, 0, 0))
    ((fields, data),) = bc(res.stdout, "reply")
    assert fields["flags"] == str(TF_STATUS_CODE) and words(data.hex()) == [PERMISSION_DENIED]


def test_failed_reply_logged(h):
    res = h.run("qservice", "26", "android.display.IQService", "0", "0", env={"HARNESS_RW_FAILS": "1"})
    assert "vndbinder reply: Input/output error" in res.stderr


def test_parcel_never_written_past_its_end(h):
    r = kv(h.run("parcel-full").stdout)
    assert r["full"] == "512"
    # Nothing of a string that does not fit
    assert r["after"] == "504"


def test_one_way_calls_get_no_reply_but_free_their_buffer(h):
    res = qservice(h, (26, "android.display.IQService", 1, 0))
    assert bc(res.stdout, "reply") == []
    assert len(lines(res.stdout, "bc=free-buffer ")) == 1


# ---- dpmd's INwMgr, which cnd looks for ----

NWMGR = "vendor.qti.data.nwmgr.INwMgr"


def nwmgr(h, *requests):
    args = []
    for r in requests:
        args += [*map(str, r), ","]
    return h.run("nwmgr", *args[:-1])


@pytest.mark.parametrize("code", [1, 2, 3, 4])
def test_cnds_one_way_calls_are_taken(h, code):
    res = nwmgr(h, (code, NWMGR, 1, 7))
    assert bc(res.stdout, "reply") == [] and res.stderr == ""
    assert len(lines(res.stdout, "bc=free-buffer ")) == 1


def test_nwmgr_ping_and_interface(h):
    ping, iface = bc(nwmgr(h, (PING, "-", 0), (INTERFACE, "-", 0)).stdout, "reply")
    assert ping[0]["flags"] == "0" and ping[1] == b""
    assert string16(iface[1], 0)[0] == NWMGR


# The display's calls (26) are not this name's
@pytest.mark.parametrize("code", [0, 5, 26])
def test_other_calls_to_nwmgr_are_unknown(h, code):
    res = nwmgr(h, (code, "android.display.IQService", 0, 0))
    ((fields, data),) = bc(res.stdout, "reply")
    assert fields["flags"] == str(TF_STATUS_CODE) and words(data.hex()) == [UNKNOWN_TRANSACTION]
    assert f"{NWMGR}: call {code} not answered" in res.stderr


# ---- what the driver returns ----

def returns(h, *toks):
    res = h.run("read", *toks)
    return kv(res.stdout), res


VND_NONE, VND_REPLY, VND_DEAD, VND_ERROR = "0", "1", "2", "3"


def test_references_acknowledged_with_their_cookies(h):
    r, res = returns(h, "incref", "acquire", "release", "decref")
    assert r["got"] == VND_NONE
    assert lines(res.stdout, "bc=") == ["increfs-done 1111 2222", "acquire-done 1111 2222"]


def test_notices_of_no_concern_are_skipped(h):
    r, res = returns(h, "noop", "complete", "spawn", "ok", "spam", "clear-done", "noop")
    assert r["got"] == VND_NONE and lines(res.stdout, "bc=") == []


@pytest.mark.parametrize("tok", ["tx:26", "secctx:28"])
def test_calls_answered_from_the_read(h, tok):
    r, res = returns(h, "noop", tok)
    assert r["got"] == VND_NONE
    assert len(bc(res.stdout, "reply")) == 1 and len(lines(res.stdout, "bc=free-buffer ")) == 1


@pytest.mark.parametrize("toks,status", [
    (["reply:0"], 0),
    (["complete", "reply:-22"], -22),
    # No data: no exception to read
    (["empty-reply"], UNKNOWN_TRANSACTION),
    (["dead-reply"], -32),
    (["failed-reply"], -5),
    (["frozen-reply"], -5),
])
def test_reply_to_our_transaction(h, toks, status):
    r, res = returns(h, *toks)
    assert r["got"] == VND_REPLY and int(r["vnd_status"]) == status
    if toks[-1].startswith("reply") or toks[-1] == "empty-reply":
        assert len(lines(res.stdout, "bc=free-buffer ")) == 1


def test_service_managers_end_reported(h):
    assert returns(h, "noop", "dead-binder", "reply:0")[0]["got"] == VND_DEAD


@pytest.mark.parametrize("toks", [["error"], ["noop", "cut"]])
def test_driver_errors_and_cut_returns(h, toks):
    r, res = returns(h, *toks)
    assert r["got"] == VND_ERROR


def test_driver_error_logged(h):
    assert "vndbinder: error" in returns(h, "error")[1].stderr


# ---- registering display.qservice ----

def test_open_enters_the_looper(h):
    res = h.run("open", h.out / "vndbinder", "8", "0")
    assert kv(res.stdout)["rc"] == "0"
    assert lines(res.stdout, "bc=") == ["enter-looper"]


@pytest.mark.parametrize("version,fails,message", [("7", "0", "binder protocol 7"), ("8", "1", "Invalid argument")])
def test_open_refuses_another_binder(h, version, fails, message):
    res = h.run("open", h.out / "vndbinder", version, fails)
    assert kv(res.stdout)["rc"] == "-1" and message in res.stderr


def test_open_without_the_device_fails(h):
    res = h.run("open", h.out / "nothing", "8", "0")
    assert kv(res.stdout)["rc"] == "-1" and "No such file" in res.stderr


def test_add_service_parcel(h):
    res = h.run("add-service", h.out / "vndbinder", "noop+reply:0")
    r = kv(res.stdout)
    assert r["rc"] == "0" and r["vnd_status"] == "0"
    ((fields, data),) = bc(res.stdout, "transaction")
    assert fields["handle"] == "0" and fields["code"] == "3" and fields["flags"] == str(TF_ACCEPT_FDS)
    # The token as the vendor's libbinder writes it: strict mode, work source, 'VNDR'
    assert struct.unpack_from("<3I", data) == (0x80000000, 0xFFFFFFFF, 0x564E4452)
    iface, at = string16(data, 12)
    name, at = string16(data, at)
    assert (iface, name) == ("android.os.IServiceManager", "display.qservice")
    assert fields["offsets"] == str(at)
    kind, flags, binder, cookie = struct.unpack_from("<IIQQ", data, at)
    assert kind == 0x73622A85  # BINDER_TYPE_BINDER
    assert flags == 0x17F and binder == cookie == 0x51535643
    # Stability VENDOR, the form since Android 13; allowIsolated; dumpPriority DEFAULT
    assert struct.unpack_from("<3i", data, at + 24) == (3, 0, 8)
    assert len(data) == at + 24 + 12
    # Then the service manager's end is watched
    assert lines(res.stdout, "bc=")[-3:] == ["increfs 0", "acquire 0", "death-notice 0 534d4744"]


@pytest.mark.parametrize("toks", [["reply:-22"], ["dead-reply"], []])
def test_add_service_refused_or_unanswered(h, toks):
    r = kv(h.run("add-service", h.out / "vndbinder", *toks).stdout)
    assert r["rc"] == "-1"


@pytest.mark.parametrize("fails,expected", [("0", VND_NONE), ("1", VND_ERROR)])
def test_vnd_read(h, fails, expected):
    res = h.run("vnd-read", h.out / "vndbinder", fails, "noop")
    assert kv(res.stdout)["got"] == expected
    if fails == "1":
        assert "vndbinder: Input/output error" in res.stderr


# ---- IDisplayConfig ----

def config(h, *calls):
    args = []
    for code, *vals in calls:
        args += [str(code), *vals, ","]
    res = h.run("config", *args[:-1])
    return list(zip(lines(res.stdout, "status="), lines(res.stdout, "reply="))), res


def test_version_and_hash_of_the_vendors_manifest(h):
    replies, _ = config(h, (VERSION,), (HASH,))
    assert replies == [("0", " i0 i11"), ("0", " i0 s3294b8395dc4f9a93622e5fba556987e31565d1a")]


def test_callbacks_registered_with_their_own_ids(h):
    replies, _ = config(h, (51, "o2"), (51, "o2"), (52, "l1"))
    assert replies == [("0", " i0 l1"), ("0", " i0 l2"), ("0", " i0")]


def test_unknown_calls_answered_as_unknown(h):
    replies, res = config(h, (7,), (7,), (1,))
    assert replies == [(str(UNKNOWN_TRANSACTION), "none")] * 3
    assert res.stderr.count("IDisplayConfig/default: call 7 not answered") == 1


# ---- the writeback ----

SIZE = 1280 * 2712 * 4


def cwb(h, size=SIZE, fmt=1, magic=MAGIC, rect=(669, 73, 773, 177), nfds=2, nints=26, option=""):
    res = h.run("cwb", "card0-DSI-1", size, fmt, hex(magic), *rect, nfds, nints, option)
    px = {k: tuple(map(int, v.split())) for k, v in (l.split("=") for l in lines(res.stdout, "px "))}
    return res, px


def done(res):
    (line,) = lines(res.stdout, "oneway=")
    return line.split()


def test_window_filled_and_the_buffer_handed_back(h):
    h.colour(1000, "A:255R:200G:100B:50")
    res, px = cwb(h)
    assert lines(res.stdout, "reply=") == [" i0"]
    # RGBA in memory, inside the window only
    assert px["669,73"] == px["772,176"] == (200, 100, 50, 255)
    assert px["668,73"] == px["773,73"] == px["669,72"] == px["669,177"] == (0, 0, 0, 0)
    # notifyCWBBufferDone(error 0, the NativeHandle): its size is 180 bytes, as the composer's
    msg = done(res)
    assert msg[0] == "1" and msg[1:5] == ["0", "1", "180", "2"]
    assert msg[5:11] == ["1", "0", "fd", "1", "0", "fd"]
    assert msg[11] == "26" and int(msg[12]) == MAGIC and msg[12 + 13] == str(SIZE)
    assert lines(res.stdout, "client=") == ["1 vendor.qti.hardware.display.config.IDisplayConfigCallback"]
    # The buffer's caches around the write; the callback's reference given up
    assert lines(res.stdout, "dma-sync=") == ["3", "7"]
    assert kv(res.stdout)["callback-refs"] == "0"
    assert "closed-fd-appended" not in res.stdout


def test_bgra_buffers_filled_blue_first(h):
    h.colour(1000, "A:255R:200G:100B:50")
    _, px = cwb(h, fmt=5)
    assert px["669,73"] == (50, 100, 200, 255)


def test_rgbx_buffers_as_rgba(h):
    h.colour(1000, "A:255R:1G:2B:3")
    _, px = cwb(h, fmt=2)
    assert px["669,73"] == (1, 2, 3, 255)


def test_black_window_with_the_display_off(h):
    h.colour(1000, "A:255R:200G:100B:50")
    (h.out / "drm" / "card0-DSI-1" / "dpms").write_text("Off")
    _, px = cwb(h)
    assert px["669,73"] == (0, 0, 0, 255)


@pytest.mark.parametrize("kwargs", [
    {"magic": 0x12345678},
    {"fmt": 3},
    {"rect": (669, 73, 1300, 177)},
    {"rect": (669, 73, 669, 177)},
    {"rect": (-1, 73, 773, 177)},
    {"rect": (669, 73, 773, 2800)},
    {"size": SIZE - 4},
])
def test_unusable_buffers_reported_as_errors(h, kwargs):
    res, px = cwb(h, **kwargs)
    assert lines(res.stdout, "reply=") == [" i0"]
    assert done(res)[1] == "-22"
    assert px["669,73"] == (0, 0, 0, 0)
    assert kv(res.stdout)["callback-refs"] == "0"


def test_buffer_that_cannot_be_mapped(h):
    res, _ = cwb(h, option="pipe")
    # mmap's own error, not the one of a request that cannot be filled
    assert int(done(res)[1]) < 0 and done(res)[1] != "-22"


@pytest.mark.parametrize("kwargs", [
    {"option": "no-callback"},
    {"option": "bad-fd"},
    {"option": "cut"},
    {"option": "cut-rect"},
    {"nfds": 0},
    {"nfds": 5},
    {"nints": 10},
])
def test_requests_without_a_whole_buffer_refused(h, kwargs):
    res, px = cwb(h, **kwargs)
    # Status EX_ILLEGAL_ARGUMENT, no message, no stack trace
    assert lines(res.stdout, "reply=") == [" i-3 s(null) i0"]
    assert lines(res.stdout, "oneway=") == []
    assert kv(res.stdout)["callback-refs"] == "0"
    assert px["669,73"] == (0, 0, 0, 0)


def test_undelivered_buffer_logged(h):
    res, _ = cwb(h, option="undelivered")
    assert "notifyCWBBufferDone not delivered" in res.stderr


# ---- restarting the services that take ours at their start ----

def restart(h, late=0, hal="hal", env=None):
    res = h.run("restart", late, hal, env=env)
    return kv(res.stdout), res


def objects(r):
    return {i: r[f"object{i}"] for i in range(1, 5)}


def test_light_sensor_service_then_the_hal_restarted(h):
    r, res = restart(h)
    assert h.setprops() == [f"ctl.restart {EXT}", f"ctl.restart {HAL}"]
    assert lines(res.stderr, "ctwo-display-config: ") == [f"{EXT} restarted", f"{HAL} restarted", "ready"]
    assert lines(res.stdout, "notify=") == ["READY=1"]
    # Old ones ended, references and death handlers given back
    assert objects(r) == {1: "refs 0 handler 0 dead 1", 2: "refs 0 handler 0 dead 0",
                          3: "refs 0 handler 0 dead 1", 4: "refs 0 handler 0 dead 0"}


def test_waits_for_the_light_sensor_service_at_boot(h):
    r, res = restart(h, late=30)
    assert h.setprops() == [f"ctl.restart {EXT}", f"ctl.restart {HAL}"]
    assert int(r["polls"]) > 30
    assert "ready" in res.stderr


def test_without_the_light_sensor_service_nothing_restarted(h):
    r, res = restart(h, late=4000)
    assert h.setprops() == []
    assert f"motorola.hardware.sensors.ISensorExt/default is not there" in res.stderr
    # 20 s of polls, then ready all the same
    assert int(r["polls"]) == 200
    assert lines(res.stdout, "notify=") == ["READY=1"]


def test_failed_setprop_moves_on(h):
    r, res = restart(h, env={"SETPROP_FAILS": EXT})
    assert h.setprops() == [f"ctl.restart {EXT}", f"ctl.restart {HAL}"]
    assert f"{EXT} not restarted" in res.stderr and f"{HAL} restarted" in res.stderr
    assert objects(r)[1] == "refs 0 handler 0 dead 0"


def test_old_service_that_never_ends(h):
    r, res = restart(h, env={"HARNESS_NO_DEATH": EXT})
    assert f"{EXT} did not end" in res.stderr and f"{EXT} restarted" in res.stderr
    assert "ready" in res.stderr


def test_service_that_never_comes_back(h):
    r, res = restart(h, env={"HARNESS_NO_RETURN": HAL})
    assert f"{HAL} did not come back" in res.stderr
    assert lines(res.stdout, "notify=") == ["READY=1"]
    assert objects(r)[3] == "refs 0 handler 0 dead 1"


def test_hal_missing_after_the_light_sensor_service(h):
    r, res = restart(h, hal="no-hal")
    assert h.setprops() == [f"ctl.restart {EXT}"]
    assert "android.hardware.sensors.ISensors/default is not there" in res.stderr


# ---- the whole program ----

def main(h, scenario, *args, timeout=20):
    res = h.run("main", scenario, *args, timeout=timeout)
    return kv(res.stdout).get("exit"), res


def test_registers_both_restarts_and_is_ready(h):
    status, res = main(h, "ok", "card0-DSI-1", "449")
    assert status == "0"
    assert lines(res.stdout, "add-service=") == [
        "vendor.qti.hardware.display.config.IDisplayConfig/default stability 63"]
    assert lines(res.stdout, "servicemanager=") == [f"{h.out}/binder"]
    assert h.setprops() == [f"ctl.restart {EXT}", f"ctl.restart {HAL}"]
    # On the vendor's binder: display.qservice and dpmd's INwMgr, each with its own node
    registered = []
    for _, data in bc(res.stdout, "transaction"):
        name, at = string16(data, string16(data, 12)[1])
        registered.append((name, struct.unpack_from("<Q", data, at + 16)[0]))
    assert registered == [("display.qservice", 0x51535643), (NWMGR, 0x4E574D47)]


def test_light_sensor_works_without_nwmgr(h):
    status, res = main(h, "nwmgr-refused", "card0-DSI-1", "449")
    assert status == "0" and f"{NWMGR} not registered: -1" in res.stderr
    assert h.setprops() == [f"ctl.restart {EXT}", f"ctl.restart {HAL}"]


def test_defaults_are_the_ultras_panel(h):
    status, res = main(h, "ok")
    assert status == "0"
    status, res = main(h, "ok", "card0-DSI-1", "0")
    assert status == "0"


def test_ends_with_vndservicemanager(h):
    status, res = main(h, "vnd-dead", "card0-DSI-1", "449")
    assert status == "1" and "vndservicemanager ended" in res.stderr


def test_ends_with_servicemanager(h):
    status, res = main(h, "sm-gone", "card0-DSI-1", "449")
    assert status == "1" and "servicemanager ended" in res.stderr


def test_reads_of_no_concern_while_running(h):
    status, res = main(h, "vnd-noop", "card0-DSI-1", "449")
    assert status == "0" and "vndservicemanager" not in res.stderr


def test_servicemanager_still_there_changes_nothing(h):
    status, res = main(h, "sm-there", "card0-DSI-1", "449")
    assert status == "0" and "servicemanager ended" not in res.stderr


@pytest.mark.parametrize("scenario,message", [
    ("add-fails", "IDisplayConfig/default not registered: -1"),
    ("no-sm", "no servicemanager on"),
    ("sm-waits", "no servicemanager on"),
    ("refused", "display.qservice not registered: -32"),
])
def test_fails_without_its_registrations(h, scenario, message):
    status, res = main(h, scenario, "card0-DSI-1", "449")
    assert status == "1" and message in res.stderr
    assert h.setprops() == []


def test_fails_without_the_panel(h):
    status, res = main(h, "ok", "card0-DSI-9", "449")
    assert status == "1"


def test_fails_without_vndbinder(h):
    (h.out / "vndbinder").unlink()
    status, res = main(h, "ok", "card0-DSI-1", "449")
    assert status == "1" and "vndbinder: No such file" in res.stderr
