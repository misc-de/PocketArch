// ctwo-netd: Android's netd interface for vendor daemons, android.system.net.netd.INetd/default
// (AIDL version 1), on the container's binder, for Qualcomm's nicmd on the Edge 50 Ultra.
//
// nicmd brings up the modem's data interfaces (rmnet_data*) for qcril's data calls and for IMS.
// Before anything else it waits for this interface of netd, which Halium does not run: until
// then qcril answered every data call with 4100 and imsd never got its data handle, so there was
// neither mobile data nor VoLTE (measured 2026-12-23). nicmd asks netd for an OEM network with
// its interfaces and routes; here NetworkManager routes the data connection (through ofono), so
// each call is answered the way netd answers it, and nothing else happens. The network IDs are
// netd's for OEM networks (1 to 50), the handle and the packet mark are built as netd builds them.
//
// Only Android's root, system and radio may call (nicmd runs as radio). When the container's
// service manager comes back, the interface is registered again.
//
// It also sees when nicmd hangs: then the connection of IMS over the Wi-Fi (r_rmnet_data*) never comes
// up, imsd gives it up after 120 seconds and starts over, without end, and the phone has neither
// VoLTE nor Wi-Fi calls. One such round is normal after boot; after HANGS of them in a row HANG_FILE
// is written, and ctwo-nicmd-renew.path has nicmd started anew.
// SPDX-License-Identifier: MIT
#include <errno.h>
#include <gbinder.h>
#include <glib-unix.h>
#include <glib.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#define BINDER_DEVICE "/dev/binder"
#define NETD_IFACE "android.system.net.netd.INetd"
#define NETD_NAME NETD_IFACE "/default"
#define NETD_VERSION 1
#define NETD_HASH "df6b978ed394ebbb7970a8d4110e4b29c9b8736b"

// The transactions of INetd version 1, as the vendor's android.system.net.netd-V1-ndk.so sends them
enum {
	ADD_INTERFACE = 1,
	ADD_ROUTE = 2,
	CREATE_NETWORK = 3,
	DESTROY_NETWORK = 4,
	REMOVE_INTERFACE = 5,
	REMOVE_ROUTE = 6,
	SET_FORWARDING = 7,
	SET_IP_FORWARD = 8,
};
#define GET_INTERFACE_VERSION 0x00ffffff
#define GET_INTERFACE_HASH 0x00fffffe
#define UNKNOWN_TRANSACTION (-EBADMSG)
enum { EX_NONE = 0, EX_SECURITY = -1, EX_SERVICE_SPECIFIC = -8 };

#define AID_ROOT 0
#define AID_SYSTEM 1000
#define AID_RADIO 1001

// netd's OEM networks: IDs 1 to 50, the handle as netd's netIdToNetHandle() makes it, the mark
// with the bits "explicitly selected" and "protected from VPN" as netd's Fwmark sets them.
// Android's libandroid_net checks the handle's lower half (android_setsocknetwork() and the like):
// with another one it returns EINVAL, and ims_rtp_daemon ended on that every few seconds
#define OEM_FIRST 1
#define OEM_LAST 50
#define HANDLE_MAGIC 0xcafed00d
#define MARK_BITS 0x30000

// imsd's 120 seconds, from the interface added to its removal, and the rounds in a row that count
#define IMS_PREFIX "r_rmnet_data"
#define HANG_MIN_S 110
#define HANG_MAX_S 135
#define HANGS 2
#define HANG_FILE "/run/ctwo-netd/ims-hangs"

static guint64 networks; // bit n: OEM network n is in use
static GMainLoop *loop;
static GBinderServiceManager *sm;
static GBinderLocalObject *netd;
static int exit_status;

// The interface of IMS over the Wi-Fi, when it was added, and how often it was given up in a row
static char ims_if[16];
static struct timespec ims_awake, ims_all;
static unsigned hangs;

static void quit(int status)
{
	exit_status = status;
	g_main_loop_quit(loop);
}

static gint64 network_handle(unsigned id)
{
	return ((gint64)id << 32) | HANDLE_MAGIC;
}

// The OEM network a handle names, or 0
static unsigned network_id(gint64 handle)
{
	guint64 id = (guint64)handle >> 32;

	if ((handle & 0xffffffff) != HANDLE_MAGIC || id < OEM_FIRST || id > OEM_LAST ||
	    !(networks & (G_GUINT64_CONSTANT(1) << id)))
		return 0;
	return id;
}

static gboolean given_up(clockid_t clock, const struct timespec *since)
{
	struct timespec now;

	clock_gettime(clock, &now);
	return now.tv_sec - since->tv_sec >= HANG_MIN_S && now.tv_sec - since->tv_sec <= HANG_MAX_S;
}

static void ims_added(const char *ifname)
{
	if (!g_str_has_prefix(ifname, IMS_PREFIX))
		return;
	g_strlcpy(ims_if, ifname, sizeof(ims_if));
	clock_gettime(CLOCK_MONOTONIC, &ims_awake);
	clock_gettime(CLOCK_BOOTTIME, &ims_all);
}

static void ims_removed(const char *ifname)
{
	FILE *f;

	if (!*ims_if || strcmp(ifname, ims_if))
		return;
	*ims_if = 0;
	// imsd's timer with or without the time asleep
	if (!given_up(CLOCK_MONOTONIC, &ims_awake) && !given_up(CLOCK_BOOTTIME, &ims_all)) {
		hangs = 0;
		return;
	}
	if (++hangs < HANGS)
		return;
	hangs = 0;
	fprintf(stderr, "ctwo-netd: IMS over the Wi-Fi given up %u times in a row\n", HANGS);
	f = fopen(HANG_FILE, "w");
	if (!f || fclose(f))
		fprintf(stderr, "ctwo-netd: %s: %s\n", HANG_FILE, g_strerror(errno));
}

// netd's lowest free OEM network ID, or 0
static unsigned network_new(void)
{
	for (unsigned id = OEM_FIRST; id <= OEM_LAST; id++)
		if (!(networks & (G_GUINT64_CONSTANT(1) << id))) {
			networks |= G_GUINT64_CONSTANT(1) << id;
			return id;
		}
	return 0;
}

// A Status: the exception, and for one other than EX_NONE its message, the size of the remote
// stack trace and, for a service-specific one, its error (an errno, as netd sends it)
static void write_status(GBinderWriter *w, gint32 code, const char *message, gint32 error)
{
	gbinder_writer_append_int32(w, code);
	if (code == EX_NONE)
		return;
	gbinder_writer_append_string16(w, message);
	gbinder_writer_append_int32(w, 0);
	if (code == EX_SERVICE_SPECIFIC)
		gbinder_writer_append_int32(w, error);
}

static GBinderLocalReply *on_netd(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code, guint flags,
				  int *status, void *user_data)
{
	uid_t caller = gbinder_remote_request_sender_euid(req);
	GBinderLocalReply *reply;
	GBinderReader r;
	GBinderWriter w;
	gint64 handle = 0;
	unsigned id;
	g_autofree char *ifname = NULL;

	*status = GBINDER_STATUS_OK;
	if (code != GET_INTERFACE_VERSION && code != GET_INTERFACE_HASH && (code < ADD_INTERFACE || code > SET_IP_FORWARD)) {
		fprintf(stderr, "ctwo-netd: unknown call %u\n", code);
		*status = UNKNOWN_TRANSACTION;
		return NULL;
	}
	reply = gbinder_local_object_new_reply(obj);
	gbinder_local_reply_init_writer(reply, &w);
	if (caller != AID_ROOT && caller != AID_SYSTEM && caller != AID_RADIO) {
		fprintf(stderr, "ctwo-netd: call %u from uid %u refused\n", code, (unsigned)caller);
		write_status(&w, EX_SECURITY, "Caller not allowed", 0);
		return reply;
	}
	gbinder_remote_request_init_reader(req, &r);
	switch (code) {
	case GET_INTERFACE_VERSION:
		write_status(&w, EX_NONE, NULL, 0);
		gbinder_writer_append_int32(&w, NETD_VERSION);
		break;
	case GET_INTERFACE_HASH:
		write_status(&w, EX_NONE, NULL, 0);
		gbinder_writer_append_string16(&w, NETD_HASH);
		break;
	case CREATE_NETWORK:
		id = network_new();
		if (!id) {
			write_status(&w, EX_SERVICE_SPECIFIC, "No free OEM network", EBUSY);
			break;
		}
		fprintf(stderr, "ctwo-netd: OEM network %u created\n", id);
		// OemNetwork: there, its size with this field, networkHandle, packetMark
		write_status(&w, EX_NONE, NULL, 0);
		gbinder_writer_append_int32(&w, 1);
		gbinder_writer_append_int32(&w, 16);
		gbinder_writer_append_int64(&w, network_handle(id));
		gbinder_writer_append_int32(&w, id | MARK_BITS);
		break;
	case SET_FORWARDING:
	case SET_IP_FORWARD:
		// Forwarding is the Linux side's (tethering through NetworkManager)
		write_status(&w, EX_NONE, NULL, 0);
		break;
	default:
		// DESTROY_NETWORK, ADD_INTERFACE, REMOVE_INTERFACE, ADD_ROUTE, REMOVE_ROUTE: a network first
		gbinder_reader_read_int64(&r, &handle);
		id = network_id(handle);
		if (!id) {
			write_status(&w, EX_SERVICE_SPECIFIC, "No such OEM network", ENONET);
			break;
		}
		if (code == DESTROY_NETWORK) {
			networks &= ~(G_GUINT64_CONSTANT(1) << id);
			fprintf(stderr, "ctwo-netd: OEM network %u destroyed\n", id);
		} else if (code == ADD_INTERFACE || code == REMOVE_INTERFACE) {
			ifname = gbinder_reader_read_string16(&r);
			fprintf(stderr, "ctwo-netd: %s %s OEM network %u\n", ifname ? ifname : "(none)",
				code == ADD_INTERFACE ? "added to" : "removed from", id);
			if (ifname && code == ADD_INTERFACE)
				ims_added(ifname);
			else if (ifname)
				ims_removed(ifname);
		}
		write_status(&w, EX_NONE, NULL, 0);
		break;
	}
	return reply;
}

static void on_added(GBinderServiceManager *m, int status, void *user_data)
{
	if (status != GBINDER_STATUS_OK) {
		fprintf(stderr, "ctwo-netd: %s not registered: %d\n", NETD_NAME, status);
		quit(1);
		return;
	}
	fprintf(stderr, "ctwo-netd: %s registered\n", NETD_NAME);
}

static void add(void)
{
	gbinder_servicemanager_add_service(sm, NETD_NAME, netd, on_added, NULL);
}

// The service manager comes with every start of the container, and the registration with it;
// nicmd's networks went with the old container
static void on_presence(GBinderServiceManager *m, void *user_data)
{
	if (gbinder_servicemanager_is_present(m)) {
		add();
	} else {
		fprintf(stderr, "ctwo-netd: servicemanager ended\n");
		networks = 0;
		*ims_if = 0;
		hangs = 0;
	}
}

static gboolean on_signal(gpointer user_data)
{
	quit(0);
	return G_SOURCE_CONTINUE;
}

int main(void)
{
	setvbuf(stderr, NULL, _IOLBF, 0);
	loop = g_main_loop_new(NULL, FALSE);
	sm = gbinder_servicemanager_new(BINDER_DEVICE);
	if (!sm) {
		fprintf(stderr, "ctwo-netd: no %s\n", BINDER_DEVICE);
		return 1;
	}
	netd = gbinder_servicemanager_new_local_object(sm, NETD_IFACE, on_netd, NULL);
	// Vendor stability: the system's VINTF manifest declares only netd's HIDL interface, so the
	// service manager refuses a VINTF object of this name, and nicmd refuses a system one
	gbinder_local_object_set_stability(netd, GBINDER_STABILITY_VENDOR);
	gbinder_servicemanager_add_presence_handler(sm, on_presence, NULL);
	if (gbinder_servicemanager_is_present(sm))
		add();
	g_unix_signal_add(SIGTERM, on_signal, NULL);
	g_unix_signal_add(SIGINT, on_signal, NULL);
	g_main_loop_run(loop);
	gbinder_local_object_unref(netd);
	gbinder_servicemanager_unref(sm);
	g_main_loop_unref(loop);
	return exit_status;
}
