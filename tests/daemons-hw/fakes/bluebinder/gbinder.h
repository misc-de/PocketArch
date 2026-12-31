/*
 * Host stand-in for libgbinder, for the tests of bluebinder (test_dhw_bluebinder).
 *
 * Unlike fakes/gbinder.h its clients know the interface they speak for, so that the log shows by
 * which name and number each call goes out, and its HAL answers initialize through the callback
 * object. Data goes both ways as bytes: an AIDL byte[] or a HIDL vec<uint8_t>.
 */
#ifndef FAKE_BLUEBINDER_GBINDER_H
#define FAKE_BLUEBINDER_GBINDER_H

#include <glib.h>
#include <stdio.h>
#include <string.h>

enum { GBINDER_STATUS_OK = 0, GBINDER_STATUS_FAILED = -1 };
enum { GBINDER_STABILITY_VINTF = 0x3f };
#define GBINDER_DEFAULT_BINDER "/dev/binder"
#define GBINDER_FIRST_CALL_TRANSACTION 1
#define GBINDER_TX_FLAG_ONEWAY 0x01

typedef struct { char dev[32]; } GBinderServiceManager;
typedef struct { int refs; } GBinderRemoteObject;
typedef struct { const char *iface; } GBinderClient;
typedef struct { const char *iface; char kind; guint8 data[512]; gsize len; } GBinderLocalRequest;
typedef struct { const char *iface; gint32 status; const guint8 *data; gsize len; } GBinderRemoteRequest;
typedef struct { int unused; } GBinderLocalReply;
typedef struct { int unused; } GBinderRemoteReply;
typedef struct { GBinderLocalRequest *req; } GBinderWriter;
typedef struct { GBinderRemoteRequest *req; } GBinderReader;
typedef struct GBinderLocalObject GBinderLocalObject;
typedef GBinderLocalReply *(*GBinderLocalTransactFunc)(GBinderLocalObject *, GBinderRemoteRequest *, guint, guint,
							int *, void *);
struct GBinderLocalObject { GBinderLocalTransactFunc fn; void *user; };
typedef void (*GBinderRemoteObjectNotifyFunc)(GBinderRemoteObject *, void *);
typedef void (*GBinderClientReplyFunc)(GBinderClient *, GBinderRemoteReply *, int, void *);

static const char *fake_services;	/* the names the phone's HAL is registered under */
static const char *fake_callback;	/* the interface and number of its "initialization complete" */
static guint fake_callback_code;
static GBinderLocalObject fake_object;
static GBinderRemoteObject fake_remote;
static GBinderLocalReply fake_local_reply;
static GBinderRemoteReply fake_remote_reply;
static int fake_clients;		/* open ones */
static GBinderClientReplyFunc fake_reply_fn;	/* of the last call that waits for its reply */
static void *fake_reply_user;

static GBinderServiceManager *gbinder_servicemanager_new(const char *dev)
{
	GBinderServiceManager *sm = g_new0(GBinderServiceManager, 1);
	g_strlcpy(sm->dev, dev, sizeof(sm->dev));
	return sm;
}
static void gbinder_servicemanager_unref(GBinderServiceManager *sm) { g_free(sm); }
static GBinderRemoteObject *gbinder_servicemanager_get_service_sync(GBinderServiceManager *sm, const char *name,
								   int *status)
{
	gboolean there = strstr(fake_services, name) != NULL;
	printf("get %s %s: %s\n", strrchr(sm->dev, '/') + 1, name, there ? "yes" : "no");
	*status = GBINDER_STATUS_OK;
	return there ? &fake_remote : NULL;
}
static GBinderLocalObject *gbinder_servicemanager_new_local_object2(GBinderServiceManager *sm,
	const char *const *ifaces, GBinderLocalTransactFunc fn, void *user)
{
	printf("object");
	for (; *ifaces; ifaces++)
		printf(" %s", *ifaces);
	printf("\n");
	fake_object.fn = fn;
	fake_object.user = user;
	return &fake_object;
}
static void gbinder_local_object_set_stability(GBinderLocalObject *o, int stability) {}
static void gbinder_local_object_unref(GBinderLocalObject *o) {}
static GBinderRemoteObject *gbinder_remote_object_ref(GBinderRemoteObject *o) { return o; }
static void gbinder_remote_object_unref(GBinderRemoteObject *o) {}
static gulong gbinder_remote_object_add_death_handler(GBinderRemoteObject *o, GBinderRemoteObjectNotifyFunc fn,
						      void *user) { return 1; }
static void gbinder_remote_object_remove_handler(GBinderRemoteObject *o, gulong id) {}

static GBinderClient *gbinder_client_new(GBinderRemoteObject *o, const char *iface)
{
	GBinderClient *c = g_new0(GBinderClient, 1);
	c->iface = iface;
	fake_clients++;
	return c;
}
static void gbinder_client_unref(GBinderClient *c)
{
	if (c)
		fake_clients--;
	g_free(c);
}
static GBinderLocalRequest *gbinder_client_new_request(GBinderClient *c)
{
	GBinderLocalRequest *req = g_new0(GBinderLocalRequest, 1);
	req->iface = c->iface;
	return req;
}
static void gbinder_local_request_unref(GBinderLocalRequest *req) { g_free(req); }
static void gbinder_local_request_init_writer(GBinderLocalRequest *req, GBinderWriter *w) { w->req = req; }
static void fake_append(GBinderWriter *w, char kind, const void *data, gsize len)
{
	w->req->kind = kind;
	w->req->len = len;
	memcpy(w->req->data, data, len);
}
static void gbinder_writer_append_byte_array(GBinderWriter *w, const void *data, gsize len)
{
	fake_append(w, 'a', data, len);
}
static void gbinder_writer_append_hidl_vec(GBinderWriter *w, const void *data, guint n, guint size)
{
	fake_append(w, 'h', data, n * size);
}
static void gbinder_local_request_append_local_object(GBinderLocalRequest *req, GBinderLocalObject *o)
{
	req->kind = 'o';
}
/* The request's interface has to be its client's: the HAL checks it before the number */
static void fake_log_call(const char *how, GBinderClient *c, guint code, GBinderLocalRequest *req)
{
	gsize i;
	g_assert(!req || !strcmp(req->iface, c->iface));
	printf("%s %s %u", how, c->iface, code);
	if (req && req->kind == 'o')
		printf(" object");
	else if (req)
		for (printf(" %c:", req->kind), i = 0; i < req->len; i++)
			printf("%02x", req->data[i]);
	printf("\n");
}
static GBinderRemoteReply *gbinder_client_transact_sync_reply(GBinderClient *c, guint32 code,
							      GBinderLocalRequest *req, int *status)
{
	fake_log_call("call", c, code, req);
	*status = GBINDER_STATUS_OK;
	if (req && req->kind == 'o') {
		GBinderRemoteRequest up = { .iface = fake_callback };
		int st = 0;
		fake_object.fn(&fake_object, &up, fake_callback_code, 0, &st, fake_object.user);
	}
	return &fake_remote_reply;
}
static gulong gbinder_client_transact(GBinderClient *c, guint32 code, guint32 flags, GBinderLocalRequest *req,
				      GBinderClientReplyFunc reply, GDestroyNotify destroy, void *user)
{
	fake_log_call("send", c, code, req);
	fake_reply_fn = reply;
	fake_reply_user = user;
	return 1;
}
static void gbinder_remote_reply_unref(GBinderRemoteReply *r) {}

static const char *gbinder_remote_request_interface(GBinderRemoteRequest *req) { return req->iface; }
static gboolean gbinder_remote_request_read_int32(GBinderRemoteRequest *req, gint32 *v)
{
	*v = req->status;
	return TRUE;
}
static void gbinder_remote_request_init_reader(GBinderRemoteRequest *req, GBinderReader *r) { r->req = req; }
static const void *gbinder_reader_read_byte_array(GBinderReader *r, gsize *len)
{
	*len = r->req->len;
	return r->req->data;
}
static const void *gbinder_reader_read_hidl_vec(GBinderReader *r, gsize *n, gsize *size)
{
	*n = r->req->len;
	*size = 1;
	return r->req->data;
}
static GBinderLocalReply *gbinder_local_object_new_reply(GBinderLocalObject *o) { return &fake_local_reply; }
static GBinderLocalReply *gbinder_local_reply_append_int32(GBinderLocalReply *r, guint32 v) { return r; }

#endif
