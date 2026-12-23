/*
 * Host stand-in for libgbinder, for the tests of ctwo-display-config (test_dhw_ctwo_display_config).
 *
 * Unlike fakes/gbinder.h it knows several remote objects: a service can end and come back as a
 * new object, the way the light sensor service and the sensors HAL do at a restart. Readers take
 * scripted values; replies and writers log what they would have sent, a writer also counting its
 * bytes the way libgbinder does (4 per int32, 24 per file descriptor object).
 */
#ifndef FAKE_CTWO_GBINDER_H
#define FAKE_CTWO_GBINDER_H

#include <fcntl.h>
#include <glib.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

enum { GBINDER_STATUS_OK = 0, GBINDER_STATUS_FAILED = -1 };
enum { GBINDER_STABILITY_VINTF = 0x3f };

typedef struct fake_gb_remote {
	int id;
	int refs;
	gboolean dead;
	void (*on_death)(struct fake_gb_remote *, void *);
	void *death_user;
} GBinderRemoteObject;

typedef struct {
	int unused;
} GBinderServiceManager, GBinderLocalObject, GBinderClient, GBinderRemoteRequest;

typedef struct {
	GString *log;
} GBinderLocalReply;

/* One scripted value: 'i' int32, 'b' bool, 'o' object (fake_gb_objects[i], -1: none), 'f' a
 * file descriptor to duplicate (-1: a broken one) */
typedef struct {
	char kind;
	gint64 i;
} FakeGbValue;

typedef struct {
	const FakeGbValue *v;
	int n;
	int pos;
} GBinderReader;

typedef struct {
	GString *log;
	gsize bytes;
	/* int32 values at their byte offsets, for overwrite_int32 */
	GArray *ints;
} GBinderLocalRequest;

typedef struct {
	GBinderLocalRequest *req;
} GBinderWriter;

typedef GBinderLocalReply *(*GBinderLocalTransactFunc)(GBinderLocalObject *, GBinderRemoteRequest *, guint, guint,
							int *, void *);
typedef void (*GBinderRemoteObjectNotifyFunc)(GBinderRemoteObject *, void *);
typedef void (*GBinderServiceManagerFunc)(GBinderServiceManager *, void *);
typedef void (*GBinderServiceManagerAddServiceFunc)(GBinderServiceManager *, int, void *);

#define FAKE_GB_OBJECTS 8
static GBinderRemoteObject fake_gb_objects[FAKE_GB_OBJECTS] = {{0}, {1}, {2}, {3}, {4}, {5}, {6}, {7}};
static GBinderServiceManager fake_gb_sm;
static GBinderLocalObject fake_gb_local;
static GBinderClient fake_gb_client;
static GBinderRemoteRequest fake_gb_request;

/* The scripted request */
static const FakeGbValue *fake_gb_request_vals;
static int fake_gb_request_n;

/* Which object each name stands for now: -1 none (two names at most) */
static const char *fake_gb_names[2];
static int fake_gb_current[2] = {-1, -1};
static int fake_gb_lookups; /* get_service_sync calls */
static gboolean fake_gb_sm_present = TRUE;
static gboolean fake_gb_sm_waits = TRUE; /* gbinder_servicemanager_wait succeeds */
static gboolean fake_gb_sm_none;          /* gbinder_servicemanager_new fails */
static int fake_gb_add_status;
static int fake_gb_oneway_status;
static GBinderServiceManagerFunc fake_gb_presence_fn;
static GBinderLocalTransactFunc fake_gb_handler;
static int fake_gb_stability;

static void fake_gb_set(const char *name, int object)
{
	for (int i = 0; i < 2; i++)
		if (!fake_gb_names[i] || strcmp(fake_gb_names[i], name) == 0) {
			fake_gb_names[i] = name;
			fake_gb_current[i] = object;
			return;
		}
}

/* The object ends: its death handler runs, its name is gone */
static void fake_gb_kill(int object)
{
	GBinderRemoteObject *o = &fake_gb_objects[object];

	o->dead = TRUE;
	for (int i = 0; i < 2; i++)
		if (fake_gb_current[i] == object)
			fake_gb_current[i] = -1;
	if (o->on_death)
		o->on_death(o, o->death_user);
}

/* ---- service manager ---- */
static GBinderServiceManager *gbinder_servicemanager_new(const char *dev)
{
	printf("servicemanager=%s\n", dev);
	return fake_gb_sm_none ? NULL : &fake_gb_sm;
}
static gboolean gbinder_servicemanager_wait(GBinderServiceManager *sm, long ms)
{
	return fake_gb_sm_waits;
}
static gboolean gbinder_servicemanager_is_present(GBinderServiceManager *sm)
{
	return fake_gb_sm_present;
}
static gulong gbinder_servicemanager_add_presence_handler(GBinderServiceManager *sm, GBinderServiceManagerFunc fn,
							   void *user)
{
	fake_gb_presence_fn = fn;
	return 1;
}
static GBinderLocalObject *gbinder_servicemanager_new_local_object(GBinderServiceManager *sm, const char *iface,
								  GBinderLocalTransactFunc fn, void *user)
{
	printf("local-object=%s\n", iface);
	fake_gb_handler = fn;
	return &fake_gb_local;
}
static void gbinder_local_object_set_stability(GBinderLocalObject *o, int stability)
{
	fake_gb_stability = stability;
}
/* The result comes from the main loop, as libgbinder's */
static GBinderServiceManagerAddServiceFunc fake_gb_added_fn;
static void *fake_gb_added_user;
static gboolean fake_gb_added(gpointer data)
{
	fake_gb_added_fn(&fake_gb_sm, fake_gb_add_status, fake_gb_added_user);
	return G_SOURCE_REMOVE;
}
static gulong gbinder_servicemanager_add_service(GBinderServiceManager *sm, const char *name, GBinderLocalObject *o,
						 GBinderServiceManagerAddServiceFunc fn, void *user)
{
	printf("add-service=%s stability %d\n", name, fake_gb_stability);
	fake_gb_added_fn = fn;
	fake_gb_added_user = user;
	g_idle_add(fake_gb_added, NULL);
	return 1;
}
static GBinderRemoteObject *gbinder_servicemanager_get_service_sync(GBinderServiceManager *sm, const char *name,
								   int *status)
{
	fake_gb_lookups++;
	*status = 0;
	for (int i = 0; i < 2; i++)
		if (fake_gb_names[i] && strcmp(fake_gb_names[i], name) == 0)
			return fake_gb_current[i] >= 0 ? &fake_gb_objects[fake_gb_current[i]] : NULL;
	return NULL;
}

/* ---- remote objects ---- */
static GBinderRemoteObject *gbinder_remote_object_ref(GBinderRemoteObject *o)
{
	o->refs++;
	return o;
}
static void gbinder_remote_object_unref(GBinderRemoteObject *o)
{
	o->refs--;
}
static gulong gbinder_remote_object_add_death_handler(GBinderRemoteObject *o, GBinderRemoteObjectNotifyFunc fn,
						      void *user)
{
	o->on_death = fn;
	o->death_user = user;
	return 7;
}
static void gbinder_remote_object_remove_handler(GBinderRemoteObject *o, gulong id)
{
	if (id == 7)
		o->on_death = NULL;
}

/* ---- the request read ---- */
static void gbinder_remote_request_init_reader(GBinderRemoteRequest *req, GBinderReader *r)
{
	r->v = fake_gb_request_vals;
	r->n = fake_gb_request_n;
	r->pos = 0;
}
static const FakeGbValue *fake_gb_next(GBinderReader *r, char kind)
{
	if (r->pos >= r->n || r->v[r->pos].kind != kind)
		return NULL;
	return &r->v[r->pos++];
}
static gboolean gbinder_reader_read_int32(GBinderReader *r, gint32 *out)
{
	const FakeGbValue *v = fake_gb_next(r, 'i');

	if (v)
		*out = (gint32)v->i;
	return v != NULL;
}
static gboolean gbinder_reader_read_bool(GBinderReader *r, gboolean *out)
{
	const FakeGbValue *v = fake_gb_next(r, 'b');

	if (v)
		*out = v->i != 0;
	return v != NULL;
}
/* A new reference, as libgbinder's */
static GBinderRemoteObject *gbinder_reader_read_object(GBinderReader *r)
{
	const FakeGbValue *v = fake_gb_next(r, 'o');

	return v && v->i >= 0 ? gbinder_remote_object_ref(&fake_gb_objects[v->i]) : NULL;
}
static int gbinder_reader_read_dup_fd(GBinderReader *r)
{
	const FakeGbValue *v = fake_gb_next(r, 'f');

	return v && v->i >= 0 ? dup((int)v->i) : -1;
}

/* ---- replies ---- */
static GBinderLocalReply *gbinder_local_object_new_reply(GBinderLocalObject *obj)
{
	GBinderLocalReply *reply = g_new0(GBinderLocalReply, 1);

	reply->log = g_string_new(NULL);
	return reply;
}
static void gbinder_local_reply_append_int32(GBinderLocalReply *reply, guint32 v)
{
	g_string_append_printf(reply->log, " i%d", (gint32)v);
}
static void gbinder_local_reply_append_int64(GBinderLocalReply *reply, guint64 v)
{
	g_string_append_printf(reply->log, " l%" G_GINT64_FORMAT, (gint64)v);
}
static void gbinder_local_reply_append_string16(GBinderLocalReply *reply, const char *s)
{
	g_string_append_printf(reply->log, " s%s", s ? s : "(null)");
}

/* ---- outgoing transactions ---- */
static GBinderClient *gbinder_client_new(GBinderRemoteObject *o, const char *iface)
{
	printf("client=%d %s\n", o->id, iface);
	return &fake_gb_client;
}
static void gbinder_client_unref(GBinderClient *c) {}
static GBinderLocalRequest *gbinder_client_new_request(GBinderClient *c)
{
	GBinderLocalRequest *req = g_new0(GBinderLocalRequest, 1);

	req->log = g_string_new(NULL);
	req->ints = g_array_new(FALSE, TRUE, sizeof(gint64));
	return req;
}
static void gbinder_local_request_init_writer(GBinderLocalRequest *req, GBinderWriter *w)
{
	w->req = req;
}
static void gbinder_local_request_unref(GBinderLocalRequest *req)
{
	g_string_free(req->log, TRUE);
	g_array_free(req->ints, TRUE);
	g_free(req);
}
static void gbinder_writer_append_int32(GBinderWriter *w, guint32 v)
{
	gint64 entry = ((gint64)w->req->bytes << 32) | v;

	g_array_append_val(w->req->ints, entry);
	w->req->bytes += 4;
}
static void gbinder_writer_append_fd(GBinderWriter *w, int fd)
{
	/* The fd's place: -1 in the list, so the log shows it */
	gint64 entry = ((gint64)w->req->bytes << 32) | 0xfdfdfdfdu;

	g_array_append_val(w->req->ints, entry);
	w->req->bytes += 24;
	if (fcntl(fd, F_GETFD) < 0)
		printf("closed-fd-appended\n");
}
static gsize gbinder_writer_bytes_written(GBinderWriter *w)
{
	return w->req->bytes;
}
static void gbinder_writer_overwrite_int32(GBinderWriter *w, gsize offset, guint32 v)
{
	for (guint i = 0; i < w->req->ints->len; i++) {
		gint64 *e = &g_array_index(w->req->ints, gint64, i);

		if ((gsize)(*e >> 32) == offset)
			*e = ((gint64)offset << 32) | v;
	}
}
static int gbinder_client_transact_sync_oneway(GBinderClient *c, guint32 code, GBinderLocalRequest *req)
{
	printf("oneway=%u", code);
	for (guint i = 0; i < req->ints->len; i++) {
		guint32 v = (guint32)g_array_index(req->ints, gint64, i);

		if (v == 0xfdfdfdfdu)
			printf(" fd");
		else
			printf(" %d", (gint32)v);
	}
	printf("\n");
	return fake_gb_oneway_status;
}

#endif
