// ctwo-display-config [CONNECTOR [DPI]]: stands in for the two services of Qualcomm's display
// composer that Motorola's light sensor service needs, so the Edge 50 Ultra measures the room's
// light.
//
// The light sensor sits under the OLED panel and sees the panel's own light. Motorola's
// motorola.hardware.sensorext-service takes that light off each reading: it asks the composer for
// the display's size (display.qservice on /dev/vndbinder), has it copy the window of the screen
// over the sensor into a buffer (IDisplayConfig's concurrent writeback, CWB) and feeds the
// window's pixels, the panel's brightness and the sensor's channels to a model. phoc drives the
// display here and the vendor's composer is off (halium-composer.rc): the service logged
// "screenshot error, not report lux" for every reading, the sensors HAL then reported no light
// at all, and auto brightness stayed at its darkest (measured 2026-12-23).
//
// This answers both services the way the composer does. phoc reads the same part of the screen
// after each frame (pocketarch-phoc 0034, light-sensor in phoc.ini) and writes its average colour
// to the session's runtime directory; the window is filled with that colour. While the display is
// off it is black (the panel gives no light); without phoc's file it is a middle grey, which keeps
// the error small both ways.
//
// The light sensor service and the sensors HAL take the composer's services at their start:
// registered later, neither ever asked (measured). So once both are registered, this restarts
// the light sensor service and then the HAL, each time waiting for the old one's end and the new
// one's registration, and only then tells systemd it is ready; sensor-proxy-bridge starts after
// it. If a service manager goes away, the registrations go with it: this ends then, and systemd
// starts it again.
//
// As it already speaks to /dev/vndbinder, it also holds a name there that has nothing to do with
// the display: vendor.qti.data.nwmgr.INwMgr of Qualcomm's dpmd, which stays off
// (halium-android-off.rc). cnd, which calls over the Wi-Fi need, asked for it every second
// without end, and Android's init logged each try (measured 2026-12-27). cnd hands dpmd rules that
// mark packets (DSCP) through it, in four one-way calls that want no answer: they are taken, and
// nothing happens, as without dpmd before.
// SPDX-License-Identifier: MIT
#include <errno.h>
#include <fcntl.h>
#include <gbinder.h>
#include <glib-unix.h>
#include <glib.h>
#include <glob.h>
#include <linux/android/binder.h>
#include <linux/dma-buf.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <systemd/sd-daemon.h>
#include <unistd.h>

#define BINDER_DEVICE "/dev/binder"
#define VNDBINDER_DEVICE "/dev/vndbinder"
#define DRM_DIR "/sys/class/drm/"
// Written by pocketarch-phoc: the colour shown over the light sensor (the newest file counts)
#define ALS_FILE "/run/user/*/plinius-als-color"
#define SETPROP "/usr/bin/setprop"

/* ---- the display ---- */

struct panel {
	int width, height, refresh;
	float dpi;
};
static struct panel panel;
static char dpms_path[256];

// The first mode of a DRM connector's modes file, the one phoc takes: "1220x2712x144vid" from
// Qualcomm's driver, "1220x2712" from others (then 60 Hz). 0 if line is one.
static int parse_mode(const char *line, struct panel *p)
{
	int w, h, r = 60;

	if (sscanf(line, "%dx%dx%d", &w, &h, &r) < 2 || w <= 0 || h <= 0 || r <= 0 || r > 1000)
		return -1;
	p->width = w;
	p->height = h;
	p->refresh = r;
	return 0;
}

static int load_panel(const char *connector, float dpi)
{
	char path[256], line[64];
	FILE *f;
	int ok;

	snprintf(path, sizeof(path), DRM_DIR "%s/modes", connector);
	snprintf(dpms_path, sizeof(dpms_path), DRM_DIR "%s/dpms", connector);
	f = fopen(path, "re");
	if (!f) {
		fprintf(stderr, "ctwo-display-config: %s: %s\n", path, strerror(errno));
		return -1;
	}
	ok = fgets(line, sizeof(line), f) && parse_mode(line, &panel) == 0;
	fclose(f);
	if (!ok) {
		fprintf(stderr, "ctwo-display-config: no mode in %s\n", path);
		return -1;
	}
	panel.dpi = dpi;
	return 0;
}

/* ---- the colour over the sensor ---- */

#define GREY 128

// phoc's format, "A:255R:<r>G:<g>B:<b>" without a newline: 0 if text is one, rgb then set
static int parse_color(const char *text, int rgb[3])
{
	unsigned a, r, g, b;
	int end = -1;

	if (sscanf(text, "A:%3uR:%3uG:%3uB:%3u%n", &a, &r, &g, &b, &end) != 4 || end < 0 || text[end] ||
	    a > 255 || r > 255 || g > 255 || b > 255)
		return -1;
	rgb[0] = r;
	rgb[1] = g;
	rgb[2] = b;
	return 0;
}

static int display_on(void)
{
	char state[16] = "";
	int fd = open(dpms_path, O_RDONLY | O_CLOEXEC);
	ssize_t n = fd >= 0 ? read(fd, state, sizeof(state) - 1) : -1;

	if (fd >= 0)
		close(fd);
	// Unknown counts as on: phoc's colour then still applies
	return n <= 0 || strncmp(state, "Off", 3) != 0;
}

// The colour the window gets: black with the display off, else the newest valid phoc file's
static void window_color(int rgb[3])
{
	struct timespec newest = {0, 0};
	glob_t g;

	rgb[0] = rgb[1] = rgb[2] = 0;
	if (!display_on())
		return;
	rgb[0] = rgb[1] = rgb[2] = GREY;
	if (glob(ALS_FILE, GLOB_NOSORT, NULL, &g) != 0)
		return;
	for (size_t i = 0; i < g.gl_pathc; i++) {
		char text[64];
		int color[3];
		struct stat st;
		ssize_t n;
		int fd = open(g.gl_pathv[i], O_RDONLY | O_CLOEXEC | O_NOFOLLOW);

		if (fd < 0)
			continue;
		n = fstat(fd, &st) == 0 && S_ISREG(st.st_mode) ? read(fd, text, sizeof(text) - 1) : -1;
		close(fd);
		if (n <= 0)
			continue;
		text[n] = 0;
		text[strcspn(text, "\n")] = 0;
		if ((st.st_mtim.tv_sec > newest.tv_sec ||
		     (st.st_mtim.tv_sec == newest.tv_sec && st.st_mtim.tv_nsec > newest.tv_nsec)) &&
		    parse_color(text, color) == 0) {
			memcpy(rgb, color, sizeof(color));
			newest = st.st_mtim;
		}
	}
	globfree(&g);
}

/* ---- display.qservice on /dev/vndbinder ---- */

/*
 * libgbinder writes the system's header into each request ('SYST'); the vendor's libbinder on
 * /dev/vndbinder wants 'VNDR' and refused it ("Mixing copies of libbinder?"). So this one service,
 * and dpmd's INwMgr with it, speaks to the binder driver itself: it only registers the names and
 * answers two calls.
 */
#define VNDR_HEADER 0x564e4452
#define QSERVICE_NAME "display.qservice"
#define QSERVICE_IFACE "android.display.IQService"
// The interface and, without an instance, its name
#define NWMGR_NAME "vendor.qti.data.nwmgr.INwMgr"
#define SERVICE_MANAGER_IFACE "android.os.IServiceManager"
enum { ADD_SERVICE = 3 };
// IQService's codes (Qualcomm's libqservice), the ones the light sensor service calls
enum { GET_ACTIVE_CONFIG = 26, GET_DISPLAY_ATTRIBUTES_FOR_CONFIG = 28 };
// INwMgr's codes, as the vendor's libcne.so sends them, each one-way: registerProcessDeath,
// addFilterRule, deleteFilterRule, deleteAllFilterRules
enum { NWMGR_FIRST = 1, NWMGR_LAST = 4 };
#define PING ('_' << 24 | 'P' << 16 | 'N' << 8 | 'G')
#define INTERFACE ('_' << 24 | 'N' << 16 | 'T' << 8 | 'F')
// libbinder's status_t values
#define UNKNOWN_TRANSACTION (-EBADMSG)
#define PERMISSION_DENIED (-EPERM)
// The cookies of our two binder nodes, and of the death notice of the service manager
#define NODE_COOKIE 0x51535643
#define NWMGR_COOKIE 0x4e574d47
#define DEATH_COOKIE 0x534d4744

struct parcel {
	uint8_t data[512];
	size_t len;
	binder_size_t offs[2];
	size_t noffs;
};

static int vnd_fd = -1;

static void put32(struct parcel *p, uint32_t v)
{
	if (p->len + 4 > sizeof(p->data))
		return;
	memcpy(p->data + p->len, &v, 4);
	p->len += 4;
}

static void put_string16(struct parcel *p, const char *s)
{
	size_t n = strlen(s);

	if (p->len + 4 + 2 * (n + 1) + 3 > sizeof(p->data))
		return;
	put32(p, n);
	for (size_t i = 0; i <= n; i++) {
		uint16_t c = (unsigned char)s[i];
		memcpy(p->data + p->len, &c, 2);
		p->len += 2;
	}
	p->len = (p->len + 3) & ~(size_t)3;
}

static void put_token(struct parcel *p, const char *iface)
{
	put32(p, 0x80000000); /* strict mode policy: STRICT_MODE_PENALTY_GATHER */
	put32(p, 0xffffffff); /* work source: unset */
	put32(p, VNDR_HEADER);
	put_string16(p, iface);
}

static void put_local_binder(struct parcel *p, binder_uintptr_t cookie)
{
	struct flat_binder_object o = {0};

	o.hdr.type = BINDER_TYPE_BINDER;
	o.flags = FLAT_BINDER_FLAG_ACCEPTS_FDS | 0x7f;
	o.binder = cookie;
	o.cookie = cookie;
	p->offs[p->noffs++] = p->len;
	memcpy(p->data + p->len, &o, sizeof(o));
	p->len += sizeof(o);
	/* Stability since Android 13: the level alone, VENDOR (0b000011); the form of Android 12
	 * (level << 24 | version 1) was refused with BAD_TYPE */
	put32(p, 0x03);
}

static int write_cmds(const void *buf, size_t len)
{
	struct binder_write_read bwr = {0};

	bwr.write_buffer = (binder_uintptr_t)(uintptr_t)buf;
	bwr.write_size = len;
	return ioctl(vnd_fd, BINDER_WRITE_READ, &bwr);
}

static void send_transaction(uint32_t cmd, uint32_t handle, uint32_t code, uint32_t flags, const struct parcel *p)
{
	struct {
		uint32_t cmd;
		struct binder_transaction_data tr;
	} __attribute__((packed)) w = {0};

	w.cmd = cmd;
	w.tr.target.handle = handle;
	w.tr.code = code;
	w.tr.flags = flags;
	w.tr.data_size = p->len;
	w.tr.offsets_size = p->noffs * sizeof(binder_size_t);
	w.tr.data.ptr.buffer = (binder_uintptr_t)(uintptr_t)p->data;
	w.tr.data.ptr.offsets = (binder_uintptr_t)(uintptr_t)p->offs;
	if (write_cmds(&w, sizeof(w)) < 0)
		fprintf(stderr, "ctwo-display-config: vndbinder %s: %s\n", cmd == BC_REPLY ? "reply" : "transaction",
			strerror(errno));
}

static void free_buffer(binder_uintptr_t buf)
{
	struct {
		uint32_t cmd;
		binder_uintptr_t buf;
	} __attribute__((packed)) w = {BC_FREE_BUFFER, buf};

	write_cmds(&w, sizeof(w));
}

// The interface of a request (its token: strict mode, work source, header, String16) into
// iface; returns the offset of the arguments, past len if there is no whole token
static size_t read_token(const uint8_t *d, size_t len, char *iface, size_t isize)
{
	uint32_t n;
	size_t i;

	iface[0] = 0;
	if (len < 16)
		return len + 1;
	memcpy(&n, d + 12, 4);
	if (n > (len - 16) / 2)
		return len + 1;
	for (i = 0; i < n && i + 1 < isize; i++)
		iface[i] = d[16 + 2 * i];
	iface[i] = 0;
	return (16 + 2 * ((size_t)n + 1) + 3) & ~(size_t)3;
}

// What display.qservice answers to code with the arguments args: the reply into reply, or the
// status of a failed call (returned; 0 with a reply)
static int qservice_reply(uint32_t code, const char *iface, const uint8_t *args, size_t len, struct parcel *reply)
{
	int32_t a[2] = {0, 0};

	if (code == PING)
		return 0;
	if (code == INTERFACE) {
		put_string16(reply, QSERVICE_IFACE);
		return 0;
	}
	if (code != GET_ACTIVE_CONFIG && code != GET_DISPLAY_ATTRIBUTES_FOR_CONFIG)
		return UNKNOWN_TRANSACTION;
	if (strcmp(iface, QSERVICE_IFACE) != 0)
		return PERMISSION_DENIED;
	if (len)
		memcpy(a, args, len < sizeof(a) ? len : sizeof(a));
	if (code == GET_ACTIVE_CONFIG) {
		/* (dpy) -> the active mode's index: the one mode described below */
		put32(reply, 0);
	} else {
		/* (config, dpy) -> vsync period, size, dpi, panel type, YUV */
		uint32_t dpi;

		memcpy(&dpi, &panel.dpi, 4);
		put32(reply, 1000000000 / panel.refresh);
		put32(reply, panel.width);
		put32(reply, panel.height);
		put32(reply, dpi);
		put32(reply, dpi);
		put32(reply, 0);
		put32(reply, 0);
	}
	return 0;
}

// What INwMgr answers to code: nothing but to the two calls every binder object has
static int nwmgr_reply(uint32_t code, struct parcel *reply)
{
	if (code == INTERFACE)
		put_string16(reply, NWMGR_NAME);
	else if (code != PING && (code < NWMGR_FIRST || code > NWMGR_LAST))
		return UNKNOWN_TRANSACTION;
	return 0;
}

static GHashTable *unknown_codes; /* each logged once */

static void log_unknown(const char *service, uint32_t code)
{
	if (!unknown_codes)
		unknown_codes = g_hash_table_new(g_str_hash, g_str_equal);
	char *key = g_strdup_printf("%s %u", service, code);
	if (g_hash_table_contains(unknown_codes, key)) {
		g_free(key);
		return;
	}
	g_hash_table_add(unknown_codes, key);
	fprintf(stderr, "ctwo-display-config: %s: call %u not answered\n", service, code);
}

static void on_vnd_transaction(const struct binder_transaction_data *tr)
{
	const uint8_t *d = (const uint8_t *)(uintptr_t)tr->data.ptr.buffer;
	size_t len = tr->data_size;
	char iface[64];
	/* A call without a whole token names no interface, and so not ours */
	size_t at = read_token(d, len, iface, sizeof(iface));
	struct parcel reply = {0};
	int nwmgr = tr->cookie == NWMGR_COOKIE;
	int status = nwmgr ? nwmgr_reply(tr->code, &reply)
			   : qservice_reply(tr->code, iface, d + (at < len ? at : 0), at < len ? len - at : 0, &reply);

	if (status == UNKNOWN_TRANSACTION)
		log_unknown(nwmgr ? NWMGR_NAME : QSERVICE_NAME, tr->code);
	if (!(tr->flags & TF_ONE_WAY)) {
		if (status) {
			reply.len = 0;
			put32(&reply, (uint32_t)status);
		}
		send_transaction(BC_REPLY, 0, 0, status ? TF_STATUS_CODE : 0, &reply);
	}
	free_buffer(tr->data.ptr.buffer);
}

enum { VND_NONE, VND_REPLY, VND_DEAD, VND_ERROR };
static int vnd_status; /* of the last reply to our own transaction */

// Handles what the driver returned
static int handle_read(const uint8_t *buf, size_t len)
{
	int got = VND_NONE;
	size_t i = 0;

	while (i + 4 <= len) {
		uint32_t cmd;

		memcpy(&cmd, buf + i, 4);
		i += 4;
		if (i + _IOC_SIZE(cmd) > len)
			return VND_ERROR;
		switch (cmd) {
		case BR_NOOP:
		case BR_TRANSACTION_COMPLETE:
		case BR_SPAWN_LOOPER:
		case BR_OK:
			break;
		case BR_INCREFS:
		case BR_ACQUIRE: {
			struct {
				uint32_t cmd;
				struct binder_ptr_cookie pc;
			} __attribute__((packed)) w;

			w.cmd = cmd == BR_INCREFS ? BC_INCREFS_DONE : BC_ACQUIRE_DONE;
			memcpy(&w.pc, buf + i, sizeof(w.pc));
			write_cmds(&w, sizeof(w));
			break;
		}
		case BR_RELEASE:
		case BR_DECREFS:
			break;
		case BR_TRANSACTION: {
			struct binder_transaction_data tr;

			memcpy(&tr, buf + i, sizeof(tr));
			on_vnd_transaction(&tr);
			break;
		}
		case BR_TRANSACTION_SEC_CTX: {
			struct binder_transaction_data_secctx tr;

			memcpy(&tr, buf + i, sizeof(tr));
			on_vnd_transaction(&tr.transaction_data);
			break;
		}
		case BR_REPLY: {
			struct binder_transaction_data tr;
			int32_t status = UNKNOWN_TRANSACTION;

			memcpy(&tr, buf + i, sizeof(tr));
			if (tr.data_size >= 4)
				memcpy(&status, (const void *)(uintptr_t)tr.data.ptr.buffer, 4);
			/* A status code, or the reply's exception (0: none) */
			vnd_status = status;
			free_buffer(tr.data.ptr.buffer);
			got = VND_REPLY;
			break;
		}
		case BR_DEAD_REPLY:
		case BR_FAILED_REPLY:
		case BR_FROZEN_REPLY:
			vnd_status = cmd == BR_DEAD_REPLY ? -EPIPE : -EIO;
			got = VND_REPLY;
			break;
		case BR_DEAD_BINDER:
			/* The one death notice: the service manager's */
			return VND_DEAD;
		case BR_ERROR:
			fprintf(stderr, "ctwo-display-config: vndbinder: error\n");
			return VND_ERROR;
		default:
			/* Notices of no concern here (BR_CLEAR_DEATH_NOTIFICATION_DONE and the like); the
			 * size of each is in its code */
			break;
		}
		i += _IOC_SIZE(cmd);
	}
	return got;
}

static int vnd_read(int timeout_ms)
{
	struct pollfd pfd = {vnd_fd, POLLIN, 0};
	uint8_t buf[2048];
	struct binder_write_read bwr = {0};

	if (poll(&pfd, 1, timeout_ms) <= 0)
		return VND_NONE;
	bwr.read_buffer = (binder_uintptr_t)(uintptr_t)buf;
	bwr.read_size = sizeof(buf);
	if (ioctl(vnd_fd, BINDER_WRITE_READ, &bwr) < 0) {
		fprintf(stderr, "ctwo-display-config: vndbinder: %s\n", strerror(errno));
		return VND_ERROR;
	}
	return handle_read(buf, bwr.read_consumed);
}

static int vnd_open(const char *device)
{
	struct binder_version v = {0};
	uint32_t zero = 0, enter = BC_ENTER_LOOPER;

	vnd_fd = open(device, O_RDWR | O_CLOEXEC);
	if (vnd_fd < 0 || ioctl(vnd_fd, BINDER_VERSION, &v) < 0 ||
	    mmap(NULL, 128 * 1024, PROT_READ, MAP_PRIVATE | MAP_NORESERVE, vnd_fd, 0) == MAP_FAILED) {
		fprintf(stderr, "ctwo-display-config: %s: %s\n", device, strerror(errno));
		return -1;
	}
	if (v.protocol_version != BINDER_CURRENT_PROTOCOL_VERSION) {
		fprintf(stderr, "ctwo-display-config: %s: binder protocol %d\n", device, v.protocol_version);
		return -1;
	}
	ioctl(vnd_fd, BINDER_SET_MAX_THREADS, &zero);
	write_cmds(&enter, sizeof(enter));
	return 0;
}

#define VND_WAIT_MS 2000

// Registers a name for the node with this cookie: 0 once vndservicemanager took it
static int vnd_add_service(const char *name, binder_uintptr_t cookie)
{
	struct parcel p = {0};
	int got = VND_NONE;

	put_token(&p, SERVICE_MANAGER_IFACE);
	put_string16(&p, name);
	put_local_binder(&p, cookie);
	put32(&p, 0); /* allowIsolated */
	put32(&p, 8); /* dumpPriority: DUMP_FLAG_PRIORITY_DEFAULT */
	send_transaction(BC_TRANSACTION, 0, ADD_SERVICE, TF_ACCEPT_FDS, &p);
	for (int waited = 0; got == VND_NONE && waited < VND_WAIT_MS; waited += 100)
		got = vnd_read(100);
	return got == VND_REPLY && vnd_status == 0 ? 0 : -1;
}

// The service manager's end, reported as BR_DEAD_BINDER
static void vnd_watch_service_manager(void)
{
	struct {
		uint32_t incref, increfs_handle, acquire, acquire_handle, cmd;
		struct binder_handle_cookie hc;
	} __attribute__((packed)) w = {BC_INCREFS, 0, BC_ACQUIRE, 0, BC_REQUEST_DEATH_NOTIFICATION, {0, DEATH_COOKIE}};

	write_cmds(&w, sizeof(w));
}

/* ---- IDisplayConfig on /dev/binder ---- */

#define CONFIG_IFACE "vendor.qti.hardware.display.config.IDisplayConfig"
#define CONFIG_NAME CONFIG_IFACE "/default"
#define CALLBACK_IFACE "vendor.qti.hardware.display.config.IDisplayConfigCallback"
// The version the vendor's manifest names (vendor.qti.hardware.display.composer-service.xml)
#define CONFIG_VERSION 11
#define CONFIG_HASH "3294b8395dc4f9a93622e5fba556987e31565d1a"
// AIDL codes of IDisplayConfig (the same in versions 7 and 11) and of its callback
enum {
	SET_CWB_OUTPUT_BUFFER = 38,
	REGISTER_CALLBACK = 51,
	UNREGISTER_CALLBACK = 52,
	GET_INTERFACE_HASH = 0xfffffe,
	GET_INTERFACE_VERSION = 0xffffff,
};
enum { NOTIFY_CWB_BUFFER_DONE = 1 };
// AIDL exceptions
enum { EX_NONE = 0, EX_ILLEGAL_ARGUMENT = -3 };

// Qualcomm's gralloc handle (private_handle_t) as a NativeHandle's ints
enum { H_MAGIC, H_FLAGS, H_WIDTH, H_HEIGHT, H_UNALIGNED_WIDTH, H_UNALIGNED_HEIGHT, H_FORMAT, H_SIZE = 13, H_OFFSET };
#define HANDLE_MAGIC 0x676d736d /* 'gmsm' */
// android.hardware.graphics.common.PixelFormat
enum { RGBA_8888 = 1, RGBX_8888 = 2, BGRA_8888 = 5 };

#define MAX_FDS 4
#define MAX_INTS 64

struct cwb {
	GBinderRemoteObject *callback;
	int rect[4]; /* left, top, right, bottom */
	int fds[MAX_FDS];
	int nfds;
	gint32 ints[MAX_INTS];
	int nints;
	int error;
};

static void cwb_free(struct cwb *c)
{
	for (int i = 0; i < c->nfds; i++)
		close(c->fds[i]);
	if (c->callback)
		gbinder_remote_object_unref(c->callback);
	g_free(c);
}

// setCWBOutputBuffer(in IDisplayConfigCallback callback, int dispId, in Rect rect,
// boolean postProcessed, in NativeHandle buffer): NULL without a callback or a whole buffer
static struct cwb *cwb_read(GBinderReader *r)
{
	struct cwb *c = g_new0(struct cwb, 1);
	gint32 dpy, present = 0, size, n = 0;
	gboolean post;

	c->callback = gbinder_reader_read_object(r);
	if (!c->callback || !gbinder_reader_read_int32(r, &dpy) || !gbinder_reader_read_int32(r, &present) || !present ||
	    !gbinder_reader_read_int32(r, &size))
		goto bad;
	for (int i = 0; i < 4; i++)
		if (!gbinder_reader_read_int32(r, &c->rect[i]))
			goto bad;
	present = 0;
	if (!gbinder_reader_read_bool(r, &post) || !gbinder_reader_read_int32(r, &present) || !present ||
	    !gbinder_reader_read_int32(r, &size) || !gbinder_reader_read_int32(r, &n) || n < 1 || n > MAX_FDS)
		goto bad;
	for (int i = 0; i < n; i++) {
		gint32 nonnull, channel;
		int fd;

		if (!gbinder_reader_read_int32(r, &nonnull) || !gbinder_reader_read_int32(r, &channel) ||
		    (fd = gbinder_reader_read_dup_fd(r)) < 0)
			goto bad;
		c->fds[c->nfds++] = fd;
	}
	if (!gbinder_reader_read_int32(r, &n) || n <= H_OFFSET || n > MAX_INTS)
		goto bad;
	for (int i = 0; i < n; i++)
		if (!gbinder_reader_read_int32(r, &c->ints[c->nints++]))
			goto bad;
	return c;
bad:
	cwb_free(c);
	return NULL;
}

// Fills the window of the buffer with rgb as the composer would have copied it: 0, or the
// error notifyCWBBufferDone reports
static int cwb_fill(const struct cwb *c, const int rgb[3])
{
	const gint32 *h = c->ints;
	guint64 stride = (guint64)(guint32)h[H_WIDTH] * 4, offset = (guint32)h[H_OFFSET];
	guint64 len = offset + (guint32)h[H_SIZE];
	int left = c->rect[0], top = c->rect[1], right = c->rect[2], bottom = c->rect[3];
	int r, b;
	guint8 *px;
	struct dma_buf_sync sync = {DMA_BUF_SYNC_START | DMA_BUF_SYNC_RW};

	switch (h[H_FORMAT]) {
	case RGBA_8888:
	case RGBX_8888:
		r = 0, b = 2;
		break;
	case BGRA_8888:
		r = 2, b = 0;
		break;
	default:
		return -EINVAL;
	}
	if ((guint32)h[H_MAGIC] != HANDLE_MAGIC || h[H_WIDTH] <= 0 || h[H_HEIGHT] <= 0 || left < 0 || top < 0 ||
	    left >= right || top >= bottom || right > h[H_UNALIGNED_WIDTH] || bottom > h[H_UNALIGNED_HEIGHT] ||
	    h[H_UNALIGNED_WIDTH] > h[H_WIDTH] || h[H_UNALIGNED_HEIGHT] > h[H_HEIGHT] ||
	    stride * (guint32)h[H_HEIGHT] > (guint32)h[H_SIZE])
		return -EINVAL;
	px = mmap(NULL, len, PROT_READ | PROT_WRITE, MAP_SHARED, c->fds[0], 0);
	if (px == MAP_FAILED)
		return -errno;
	/* Not every buffer is a dma-buf that needs it */
	ioctl(c->fds[0], DMA_BUF_IOCTL_SYNC, &sync);
	for (int y = top; y < bottom; y++) {
		guint8 *row = px + offset + (guint64)y * stride;

		for (int x = left; x < right; x++) {
			guint8 *p = row + (guint64)x * 4;

			p[r] = rgb[0];
			p[1] = rgb[1];
			p[b] = rgb[2];
			p[3] = 255;
		}
	}
	sync.flags = DMA_BUF_SYNC_END | DMA_BUF_SYNC_RW;
	ioctl(c->fds[0], DMA_BUF_IOCTL_SYNC, &sync);
	munmap(px, len);
	return 0;
}

// notifyCWBBufferDone(int error, in NativeHandle buffer), the buffer handed back
static gboolean cwb_done(gpointer data)
{
	struct cwb *c = data;
	GBinderClient *client = gbinder_client_new(c->callback, CALLBACK_IFACE);
	GBinderLocalRequest *req = gbinder_client_new_request(client);
	GBinderWriter w;
	gsize start;

	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_append_int32(&w, c->error);
	gbinder_writer_append_int32(&w, 1); /* the NativeHandle is there */
	start = gbinder_writer_bytes_written(&w);
	gbinder_writer_append_int32(&w, 0); /* its size, set below */
	gbinder_writer_append_int32(&w, c->nfds);
	for (int i = 0; i < c->nfds; i++) {
		gbinder_writer_append_int32(&w, 1); /* the ParcelFileDescriptor is there */
		gbinder_writer_append_int32(&w, 0); /* without a comm channel */
		gbinder_writer_append_fd(&w, c->fds[i]);
	}
	gbinder_writer_append_int32(&w, c->nints);
	for (int i = 0; i < c->nints; i++)
		gbinder_writer_append_int32(&w, c->ints[i]);
	gbinder_writer_overwrite_int32(&w, start, gbinder_writer_bytes_written(&w) - start);
	if (gbinder_client_transact_sync_oneway(client, NOTIFY_CWB_BUFFER_DONE, req) != GBINDER_STATUS_OK)
		fprintf(stderr, "ctwo-display-config: notifyCWBBufferDone not delivered\n");
	gbinder_local_request_unref(req);
	gbinder_client_unref(client);
	cwb_free(c);
	return G_SOURCE_REMOVE;
}

static gint64 next_callback_id = 1;

static GBinderLocalReply *on_config(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code, guint flags,
				    int *status, void *user_data)
{
	GBinderLocalReply *reply;
	GBinderReader r;

	gbinder_remote_request_init_reader(req, &r);
	*status = GBINDER_STATUS_OK;
	switch (code) {
	case GET_INTERFACE_VERSION:
		reply = gbinder_local_object_new_reply(obj);
		gbinder_local_reply_append_int32(reply, EX_NONE);
		gbinder_local_reply_append_int32(reply, CONFIG_VERSION);
		return reply;
	case GET_INTERFACE_HASH:
		reply = gbinder_local_object_new_reply(obj);
		gbinder_local_reply_append_int32(reply, EX_NONE);
		gbinder_local_reply_append_string16(reply, CONFIG_HASH);
		return reply;
	case REGISTER_CALLBACK:
		/* Nothing is ever reported to it but through the writeback's own callback */
		reply = gbinder_local_object_new_reply(obj);
		gbinder_local_reply_append_int32(reply, EX_NONE);
		gbinder_local_reply_append_int64(reply, next_callback_id++);
		return reply;
	case UNREGISTER_CALLBACK:
		reply = gbinder_local_object_new_reply(obj);
		gbinder_local_reply_append_int32(reply, EX_NONE);
		return reply;
	case SET_CWB_OUTPUT_BUFFER: {
		struct cwb *c = cwb_read(&r);
		int rgb[3];

		reply = gbinder_local_object_new_reply(obj);
		if (!c) {
			/* A Status: exception, message, size of the remote stack trace */
			gbinder_local_reply_append_int32(reply, EX_ILLEGAL_ARGUMENT);
			gbinder_local_reply_append_string16(reply, NULL);
			gbinder_local_reply_append_int32(reply, 0);
			return reply;
		}
		window_color(rgb);
		c->error = cwb_fill(c, rgb);
		/* The composer hands the buffer back after the next frame, never before its reply */
		g_timeout_add(1000 / panel.refresh + 1, cwb_done, c);
		gbinder_local_reply_append_int32(reply, EX_NONE);
		return reply;
	}
	default:
		log_unknown(CONFIG_NAME, code);
		*status = UNKNOWN_TRANSACTION;
		return NULL;
	}
}

/* ---- the services that take ours at their start ---- */

struct restart {
	const char *name;    /* Android's init service */
	const char *service; /* its binder service */
	GBinderRemoteObject *old;
	gulong death;
	gboolean died;
	int waited_ms;
};

static struct restart chain[] = {
	{.name = "vendor.moto_sensorext", .service = "motorola.hardware.sensors.ISensorExt/default"},
	{.name = "vendor.sensors-hal-multihal", .service = "android.hardware.sensors.ISensors/default"},
};
#define CHAIN_LEN (sizeof(chain) / sizeof(chain[0]))

#define POLL_MS 100
// At boot the light sensor service may still be starting
#define FIND_MS 20000
#define RESTART_MS 10000

static GBinderServiceManager *sm;
static GMainLoop *loop;
static int exit_status;
static size_t step;
static enum { FIND, END, BACK } phase;

static void on_died(GBinderRemoteObject *obj, void *user_data)
{
	((struct restart *)user_data)->died = TRUE;
}

static void ready(void)
{
	sd_notify(0, "READY=1");
	fprintf(stderr, "ctwo-display-config: ready\n");
}

static void next_step(void)
{
	struct restart *s = &chain[step];

	if (s->old) {
		gbinder_remote_object_remove_handler(s->old, s->death);
		gbinder_remote_object_unref(s->old);
		s->old = NULL;
	}
	step++;
	phase = FIND;
	if (step < CHAIN_LEN)
		chain[step].waited_ms = 0;
}

static int setprop_restart(const char *name)
{
	char *argv[] = {SETPROP, "ctl.restart", (char *)name, NULL};
	GError *err = NULL;
	int st = -1;

	if (!g_spawn_sync(NULL, argv, NULL, G_SPAWN_STDOUT_TO_DEV_NULL, NULL, NULL, NULL, NULL, &st, &err) ||
	    !g_spawn_check_wait_status(st, NULL)) {
		fprintf(stderr, "ctwo-display-config: %s not restarted%s%s\n", name, err ? ": " : "",
			err ? err->message : "");
		g_clear_error(&err);
		return -1;
	}
	return 0;
}

// One poll of the restarts: G_SOURCE_REMOVE once all are done
static gboolean restart_poll(gpointer data)
{
	struct restart *s;
	GBinderRemoteObject *cur;
	int status;

	if (step >= CHAIN_LEN) {
		ready();
		return G_SOURCE_REMOVE;
	}
	s = &chain[step];
	s->waited_ms += POLL_MS;
	cur = gbinder_servicemanager_get_service_sync(sm, s->service, &status);
	switch (phase) {
	case FIND:
		if (!cur) {
			if (s->waited_ms < FIND_MS)
				return G_SOURCE_CONTINUE;
			fprintf(stderr, "ctwo-display-config: %s is not there\n", s->service);
			/* The rest only matters after the first: without it, nothing waits for us */
			step = CHAIN_LEN;
			return restart_poll(NULL);
		}
		s->old = gbinder_remote_object_ref(cur);
		s->died = FALSE;
		s->death = gbinder_remote_object_add_death_handler(s->old, on_died, s);
		if (setprop_restart(s->name) < 0) {
			next_step();
			return G_SOURCE_CONTINUE;
		}
		s->waited_ms = 0;
		phase = END;
		return G_SOURCE_CONTINUE;
	case END:
		if (!s->died && s->waited_ms < RESTART_MS)
			return G_SOURCE_CONTINUE;
		if (!s->died)
			fprintf(stderr, "ctwo-display-config: %s did not end\n", s->name);
		s->waited_ms = 0;
		phase = BACK;
		return G_SOURCE_CONTINUE;
	default: /* BACK */
		if ((!cur || cur == s->old) && s->waited_ms < RESTART_MS)
			return G_SOURCE_CONTINUE;
		fprintf(stderr, "ctwo-display-config: %s %s\n", s->name,
			cur && cur != s->old ? "restarted" : "did not come back");
		next_step();
		return G_SOURCE_CONTINUE;
	}
}

/* ---- the process ---- */

static void quit(int status)
{
	exit_status = status;
	g_main_loop_quit(loop);
}

static gboolean on_vnd_ready(gint fd, GIOCondition cond, gpointer user_data)
{
	int got = vnd_read(0);

	if (got == VND_DEAD || got == VND_ERROR || (cond & (G_IO_ERR | G_IO_HUP))) {
		fprintf(stderr, "ctwo-display-config: vndservicemanager %s\n", got == VND_DEAD ? "ended" : "failed");
		quit(1);
		return G_SOURCE_REMOVE;
	}
	return G_SOURCE_CONTINUE;
}

static void on_sm_presence(GBinderServiceManager *m, void *user_data)
{
	if (!gbinder_servicemanager_is_present(m)) {
		fprintf(stderr, "ctwo-display-config: servicemanager ended\n");
		quit(1);
	}
}

static void on_config_added(GBinderServiceManager *m, int status, void *user_data)
{
	if (status != GBINDER_STATUS_OK) {
		fprintf(stderr, "ctwo-display-config: %s not registered: %d\n", CONFIG_NAME, status);
		quit(1);
		return;
	}
	step = 0;
	phase = FIND;
	chain[0].waited_ms = 0;
	g_timeout_add(POLL_MS, restart_poll, NULL);
}

static gboolean on_signal(gpointer user_data)
{
	quit(0);
	return G_SOURCE_REMOVE;
}

#define SM_WAIT_MS 30000

int main(int argc, char **argv)
{
	const char *connector = argc > 1 ? argv[1] : "card0-DSI-1";
	float dpi = argc > 2 ? g_ascii_strtod(argv[2], NULL) : 449;
	GBinderLocalObject *config;
	int tries = 0;

	setvbuf(stderr, NULL, _IOLBF, 0);
	if (load_panel(connector, dpi > 0 ? dpi : 449) < 0 || vnd_open(VNDBINDER_DEVICE) < 0)
		return 1;
	/* vndservicemanager may still be starting */
	while (vnd_add_service(QSERVICE_NAME, NODE_COOKIE) < 0) {
		if (++tries * VND_WAIT_MS >= SM_WAIT_MS) {
			fprintf(stderr, "ctwo-display-config: %s not registered: %d\n", QSERVICE_NAME, vnd_status);
			return 1;
		}
		usleep(500 * 1000);
	}
	/* The light sensor does not need this one: refused, it is only logged */
	if (vnd_add_service(NWMGR_NAME, NWMGR_COOKIE) < 0)
		fprintf(stderr, "ctwo-display-config: %s not registered: %d\n", NWMGR_NAME, vnd_status);
	vnd_watch_service_manager();

	loop = g_main_loop_new(NULL, FALSE);
	sm = gbinder_servicemanager_new(BINDER_DEVICE);
	if (!sm || !gbinder_servicemanager_wait(sm, SM_WAIT_MS)) {
		fprintf(stderr, "ctwo-display-config: no servicemanager on %s\n", BINDER_DEVICE);
		return 1;
	}
	gbinder_servicemanager_add_presence_handler(sm, on_sm_presence, NULL);
	config = gbinder_servicemanager_new_local_object(sm, CONFIG_IFACE, on_config, NULL);
	/* The vendor's manifest declares it: a VINTF service, as the composer's */
	gbinder_local_object_set_stability(config, GBINDER_STABILITY_VINTF);
	g_unix_fd_add(vnd_fd, G_IO_IN | G_IO_ERR | G_IO_HUP, on_vnd_ready, NULL);
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	gbinder_servicemanager_add_service(sm, CONFIG_NAME, config, on_config_added, NULL);
	g_main_loop_run(loop);
	return exit_status;
}
