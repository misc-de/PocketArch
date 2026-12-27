// SPDX-License-Identifier: MIT
// qcril-audio: qcril's call parameters for Qualcomm's audio HAL.
//
// Qualcomm's AudioReach HAL (audio.primary.<platform>.so, its AudioVoice) opens the voice path
// of a call only once it is told the call's state, as key=value pairs such as
// "vsid=297816064;call_state=2;call_type=LTE;crs_call=false" when a call on the first
// subscription (VSID 0x11C05000) becomes active, and call_state=1 when it ends. Call mode and
// routing alone leave a call silent both ways (Motorola Edge 50 Ultra, 2026-12-25). The pairs come
// from qcril: it serves vendor.qti.hardware.radio.am.IQcRilAudio/slotN, and on Android
// QtiTelephony registers there and hands what qcril sends to AudioManager.setParameters().
// Outside Android the bridge does it, with the HAL it holds, for every slot qcril serves. It looks
// for them at its start and for two minutes after, then again whenever a call begins; a slot whose
// qcril went away it looks for every two seconds until qcril is back. libgbinder's own watch for a
// name would list all services every two seconds for as long as the bridge runs, also on a phone
// without qcril (MediaTek), where nothing else happens.
//
// The interface is stable AIDL, version 1 (transaction codes from the vendor's
// vendor.qti.hardware.radio.am-V1-ndk.so, AudioError from QtiTelephony.apk):
//   IQcRilAudio (qcril):         1 setRequestInterface(IQcRilAudioRequest) -> IQcRilAudioResponse
//                                2 setError(AudioError), unused
//   IQcRilAudioRequest (here):   1 oneway queryParameters(int token, String keys)
//                                2 oneway setParameters(int token, String kvPairs)
//   IQcRilAudioResponse (qcril): 1 oneway queryParametersResponse(int token, String values)
//                                2 oneway setParametersResponse(int token, AudioError)
//   AudioError: 0 done, 1 failed, 2 the audio server died
//
// Motorola's part of qcril, which lowers the transmit power near the body (SAR), takes the use of
// the earpiece as the phone being at the head. Motorola's audio server tells it through the socket
// "cutback" of the radio service: a stream, two bytes a message, 1 (valid) and whether the
// earpiece plays. The bridge says so at every change of the route; other phones have no such
// socket.
#include <gbinder.h>
#include <glib.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <errno.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "qcril-audio.h"

#define AM_PACKAGE "vendor.qti.hardware.radio.am."
#define AUDIO_IFACE AM_PACKAGE "IQcRilAudio"
#define REQUEST_IFACE AM_PACKAGE "IQcRilAudioRequest"
#define RESPONSE_IFACE AM_PACKAGE "IQcRilAudioResponse"
#define AM_VERSION 1
#define AM_HASH "7807b67b5d557d9479da5c0f34c525bf48aaec90"
#define SLOTS 2
#define RETRY_S 2     /* between looks for a missing slot */
#define START_TRIES 60 /* looks after the start for slots never seen: two minutes */

#define SET_REQUEST_INTERFACE 1
#define QUERY_PARAMETERS 1
#define SET_PARAMETERS 2
#define QUERY_PARAMETERS_RESPONSE 1
#define SET_PARAMETERS_RESPONSE 2
/* The meta transactions every stable AIDL interface answers */
#define GET_INTERFACE_VERSION 0x00ffffff
#define GET_INTERFACE_HASH 0x00fffffe
#define AIDL_EX_NONE 0
#define AUDIO_ERROR_NONE 0
#define AUDIO_ERROR_FAILED 1

#define CUTBACK_SOCKET "/dev/socket/cutback"

struct slot {
	struct qcril_audio *q;
	char *name;   /* slot1, slot2 */
	char *fqname; /* qcril's service of it */
	bool known;   /* qcril served it once: it comes back */
	GBinderRemoteObject *remote; /* qcril's IQcRilAudio, while connected */
	gulong death_id;
	GBinderLocalObject *request; /* ours, the IQcRilAudioRequest qcril calls */
	GBinderRemoteObject *response_object;
	GBinderClient *response; /* qcril's IQcRilAudioResponse */
};

struct qcril_audio {
	GBinderServiceManager *sm;
	qcril_audio_set_fn set;
	qcril_audio_get_fn get;
	void *data;
	struct slot slots[SLOTS];
	guint retry;      /* the timer of the next look */
	unsigned tries;   /* looks since the start */
};

static void retry_schedule(struct qcril_audio *q);

static void response_drop(struct slot *s)
{
	if (s->response)
		gbinder_client_unref(s->response);
	if (s->response_object)
		gbinder_remote_object_unref(s->response_object);
	s->response = NULL;
	s->response_object = NULL;
}

static void slot_disconnect(struct slot *s)
{
	response_drop(s);
	if (s->request)
		gbinder_local_object_drop(s->request);
	s->request = NULL;
	if (s->remote) {
		gbinder_remote_object_remove_handler(s->remote, s->death_id);
		gbinder_remote_object_unref(s->remote);
	}
	s->remote = NULL;
	s->death_id = 0;
}

/* An answer to qcril, with the token of its request: a text, or an AudioError if text is NULL */
static void respond(struct slot *s, guint32 code, gint32 token, const char *text, gint32 error)
{
	GBinderLocalRequest *req;
	GBinderWriter w;
	int status;

	if (!s->response)
		return;
	req = gbinder_client_new_request2(s->response, code);
	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_append_int32(&w, token);
	if (text)
		gbinder_writer_append_string16(&w, text);
	else
		gbinder_writer_append_int32(&w, error);
	status = gbinder_client_transact_sync_oneway(s->response, code, req);
	gbinder_local_request_unref(req);
	if (status != GBINDER_STATUS_OK)
		fprintf(stderr, "audio-hal-bridge: %s: qcril took no answer (%d)\n", s->name, status);
}

static void query_parameters(struct slot *s, gint32 token, const char *keys)
{
	char *values = keys ? s->q->get(s->q->data, keys) : NULL;
	fprintf(stderr, "audio-hal-bridge: %s: qcril asks for %s: %s\n", s->name, keys ? keys : "nothing",
		values ? values : "");
	respond(s, QUERY_PARAMETERS_RESPONSE, token, values ? values : "", 0);
	free(values);
}

static void set_parameters(struct slot *s, gint32 token, const char *kv_pairs)
{
	int ret = kv_pairs ? s->q->set(s->q->data, kv_pairs) : -1;
	fprintf(stderr, "audio-hal-bridge: %s: call parameters %s%s\n", s->name, kv_pairs ? kv_pairs : "missing",
		ret ? ", refused" : "");
	respond(s, SET_PARAMETERS_RESPONSE, token, NULL, ret ? AUDIO_ERROR_FAILED : AUDIO_ERROR_NONE);
}

/* A reply: the status header of AIDL, then the value of a meta transaction (or none) */
static GBinderLocalReply *reply_new(GBinderLocalObject *obj, const char *text, gint32 number, gboolean has_number)
{
	GBinderLocalReply *reply = gbinder_local_object_new_reply(obj);
	GBinderWriter w;
	gbinder_local_reply_init_writer(reply, &w);
	gbinder_writer_append_int32(&w, AIDL_EX_NONE);
	if (text)
		gbinder_writer_append_string16(&w, text);
	else if (has_number)
		gbinder_writer_append_int32(&w, number);
	return reply;
}

/* qcril's calls of our IQcRilAudioRequest */
static GBinderLocalReply *on_request(GBinderLocalObject *obj, GBinderRemoteRequest *req, guint code, guint flags,
				     int *status, void *user_data)
{
	struct slot *s = user_data;
	GBinderReader r;
	gint32 token = 0;
	char *text;

	*status = GBINDER_STATUS_OK;
	if (g_strcmp0(gbinder_remote_request_interface(req), REQUEST_IFACE)) {
		*status = GBINDER_STATUS_FAILED;
		return NULL;
	}
	switch (code) {
	case QUERY_PARAMETERS:
	case SET_PARAMETERS:
		gbinder_remote_request_init_reader(req, &r);
		gbinder_reader_read_int32(&r, &token);
		text = gbinder_reader_read_string16(&r);
		if (code == QUERY_PARAMETERS)
			query_parameters(s, token, text);
		else
			set_parameters(s, token, text);
		g_free(text);
		return flags & GBINDER_TX_FLAG_ONEWAY ? NULL : reply_new(obj, NULL, 0, FALSE);
	case GET_INTERFACE_VERSION:
		return reply_new(obj, NULL, AM_VERSION, TRUE);
	case GET_INTERFACE_HASH:
		return reply_new(obj, AM_HASH, 0, FALSE);
	default:
		*status = GBINDER_STATUS_FAILED;
		return NULL;
	}
}

/* Hands qcril our request interface; its reply is the response interface. FALSE if refused. */
static gboolean set_request_interface(struct slot *s)
{
	GBinderClient *client = gbinder_client_new(s->remote, AUDIO_IFACE);
	GBinderLocalRequest *req = gbinder_client_new_request2(client, SET_REQUEST_INTERFACE);
	GBinderRemoteObject *response = NULL;
	GBinderRemoteReply *reply;
	GBinderWriter w;
	GBinderReader r;
	gint32 exception = -1;
	int status = GBINDER_STATUS_FAILED;

	gbinder_local_request_init_writer(req, &w);
	gbinder_writer_append_local_object(&w, s->request);
	reply = gbinder_client_transact_sync_reply(client, SET_REQUEST_INTERFACE, req, &status);
	gbinder_local_request_unref(req);
	if (reply && status == GBINDER_STATUS_OK) {
		gbinder_remote_reply_init_reader(reply, &r);
		if (gbinder_reader_read_int32(&r, &exception) && exception == AIDL_EX_NONE)
			response = gbinder_reader_read_object(&r);
	}
	if (reply)
		gbinder_remote_reply_unref(reply);
	gbinder_client_unref(client);
	if (!response) {
		fprintf(stderr, "audio-hal-bridge: %s: qcril refused us (%d, exception %d)\n", s->name, status, exception);
		return FALSE;
	}
	response_drop(s);
	s->response_object = response;
	s->response = gbinder_client_new(response, RESPONSE_IFACE);
	return TRUE;
}

static void on_died(GBinderRemoteObject *obj, void *user_data)
{
	struct slot *s = user_data;
	fprintf(stderr, "audio-hal-bridge: %s: qcril gone, waiting for it\n", s->name);
	slot_disconnect(s);
	retry_schedule(s->q);
}

static void slot_connect(struct slot *s, GBinderRemoteObject *remote)
{
	s->remote = gbinder_remote_object_ref(remote);
	s->death_id = gbinder_remote_object_add_death_handler(s->remote, on_died, s);
	s->request = gbinder_servicemanager_new_local_object(s->q->sm, REQUEST_IFACE, on_request, s);
	/* As QtiTelephony's: the interface is VINTF-stable, which qcril on the vendor side accepts */
	gbinder_local_object_set_stability(s->request, GBINDER_STABILITY_VINTF);
	if (set_request_interface(s)) {
		s->known = true;
		fprintf(stderr, "audio-hal-bridge: %s: qcril hands its call parameters to the HAL here\n", s->name);
	} else {
		slot_disconnect(s);
	}
}

/* Connects to qcril's service of a slot not connected, if it is there */
static void slot_check(struct slot *s)
{
	int status = 0;
	GBinderRemoteObject *remote = gbinder_servicemanager_get_service_sync(s->q->sm, s->fqname, &status);
	if (remote)
		slot_connect(s, remote);
}

/* Whether to look again: for a slot that qcril served before, always; for one never seen, only
 * in the first minutes */
static bool slots_missing(struct qcril_audio *q)
{
	for (int i = 0; i < SLOTS; i++) {
		const struct slot *s = &q->slots[i];
		if (!s->remote && (s->known || q->tries < START_TRIES))
			return true;
	}
	return false;
}

static gboolean on_retry(gpointer data)
{
	struct qcril_audio *q = data;
	q->retry = 0;
	if (q->tries < START_TRIES)
		q->tries++;
	for (int i = 0; i < SLOTS; i++)
		if (!q->slots[i].remote)
			slot_check(&q->slots[i]);
	retry_schedule(q);
	return G_SOURCE_REMOVE;
}

static void retry_schedule(struct qcril_audio *q)
{
	if (!q->retry && slots_missing(q))
		q->retry = g_timeout_add_seconds(RETRY_S, on_retry, q);
}

struct qcril_audio *qcril_audio_new(const char *device, qcril_audio_set_fn set, qcril_audio_get_fn get, void *data)
{
	GBinderServiceManager *sm = gbinder_servicemanager_new(device);
	struct qcril_audio *q;

	if (!sm)
		return NULL;
	q = g_new0(struct qcril_audio, 1);
	q->sm = sm;
	q->set = set;
	q->get = get;
	q->data = data;
	for (int i = 0; i < SLOTS; i++) {
		struct slot *s = &q->slots[i];
		s->q = q;
		s->name = g_strdup_printf("slot%d", i + 1);
		s->fqname = g_strconcat(AUDIO_IFACE, "/", s->name, NULL);
		slot_check(s);
	}
	retry_schedule(q);
	return q;
}

void qcril_audio_renew(struct qcril_audio *q)
{
	if (!q)
		return;
	for (int i = 0; i < SLOTS; i++) {
		struct slot *s = &q->slots[i];
		if (s->remote)
			set_request_interface(s);
		else
			slot_check(s);
	}
}

void qcril_audio_free(struct qcril_audio *q)
{
	if (!q)
		return;
	if (q->retry)
		g_source_remove(q->retry);
	for (int i = 0; i < SLOTS; i++) {
		struct slot *s = &q->slots[i];
		slot_disconnect(s);
		g_free(s->name);
		g_free(s->fqname);
	}
	gbinder_servicemanager_unref(q->sm);
	g_free(q);
}

void qcril_audio_earpiece(bool plays)
{
	static int told; /* the last failure in the log, not again for every route */
	const guint8 message[2] = {1, plays};
	const struct sockaddr_un address = {.sun_family = AF_UNIX, .sun_path = CUTBACK_SOCKET};
	int error = 0;
	/* A connection for each: the radio service may have restarted since. Never waits */
	const int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
	if (fd < 0 || connect(fd, (const struct sockaddr *)&address, sizeof(address)) < 0 ||
	    send(fd, message, sizeof(message), MSG_NOSIGNAL) != sizeof(message))
		error = errno;
	if (fd >= 0)
		close(fd);
	if (error && error != ENOENT && error != told)
		fprintf(stderr, "audio-hal-bridge: the radio service does not hear about the earpiece: %s\n",
			strerror(error));
	told = error;
}
