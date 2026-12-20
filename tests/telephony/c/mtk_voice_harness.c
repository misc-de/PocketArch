/*
 * Drives mtk_voice.c of ofono-binder-plugin-ext-mtk (patch 0001) the way the plugin does, with
 * the radio extension faked: what the code would send to the modem is printed instead.
 *
 * Commands come in on stdin, one per line, each answered with "done" when it is carried out:
 *
 *   new [SLOT]           create the voice domains of a slot (ril_0 without a number)
 *   caps L N W           what the modem will answer for LTE, 5G and Wi-Fi (1 allows, 0 refuses)
 *   answer               answer the open capability requests with those values
 *   fail                 answer them with an error instead
 *   norequest            from now on the radio extension takes no request at all
 *   ims on|off           oFono's IMS switch (mtk_voice_set_ims_allowed), on every slot
 *   run MS               let the main loop work for MS milliseconds (capability retries, and
 *                        the only time D-Bus calls are answered)
 *   free                 take the voice domains down again, every slot
 *   quit                 stop
 *
 * Everything the modem would see is printed as it happens:
 *
 *   feature ID NETWORK VALUE LAST   an IMS feature value (setImsCfgFeatureValue)
 *   vdp N                           the voice domain preference
 *   capability-request ID           the modem is asked what it allows
 *   cancel ID                       a request given up on
 *
 * The test compiles the file as shipped, with g_timeout_add_seconds shortened so the twelve
 * capability retries do not take two minutes, and the two config paths moved into tmp.
 */

#include "mtk_voice.h"
#include "mtk_radio_ext.h"

#include <glib.h>

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* The plugin only ever passes this on, so one of its own is enough */
struct mtk_radio_ext {
	int refs;
};

static struct mtk_radio_ext radio = { 1 };

typedef struct cap_request {
	guint id;
	guint32 feature;
	MtkRadioExtIntResultFunc complete;
	GDestroyNotify destroy;
	void *user_data;
} CapRequest;

static GSList *open_requests;      /* CapRequest*, in the order they came */
static guint next_request_id = 1;
static gboolean no_request;        /* the extension refuses every request */
static int cap_value[3] = { 1, 0, 1 };   /* LTE, 5G, Wi-Fi: what the modem allows */

/* Feature ids as mtk_voice.c knows them */
#define FEATURE_VOLTE   0
#define FEATURE_VOWIFI  2
#define FEATURE_VONR    6

void harness_log(const char *level, const char *format, ...)
{
	va_list args;

	printf("%s ", level);
	va_start(args, format);
	vprintf(format, args);
	va_end(args);
	putchar('\n');
}

static int value_of(guint32 feature)
{
	switch (feature) {
	case FEATURE_VOLTE:
		return cap_value[0];
	case FEATURE_VONR:
		return cap_value[1];
	default:
		return cap_value[2];
	}
}

/*==========================================================================*
 * The radio extension, faked
 *==========================================================================*/

MtkRadioExt *mtk_radio_ext_ref(MtkRadioExt *self)
{
	self->refs++;
	return self;
}

void mtk_radio_ext_unref(MtkRadioExt *self)
{
	self->refs--;
}

void mtk_radio_ext_cancel(MtkRadioExt *self, guint id)
{
	GSList *l;

	printf("cancel %u\n", id);
	for (l = open_requests; l; l = l->next) {
		CapRequest *r = l->data;

		if (r->id == id) {
			if (r->destroy)
				r->destroy(r->user_data);
			open_requests = g_slist_remove(open_requests, r);
			g_free(r);
			return;
		}
	}
}

guint mtk_radio_ext_set_ims_cfg_feature_value(MtkRadioExt *self, guint32 feature_id,
					      guint32 network, guint32 value, guint32 is_last,
					      MtkRadioExtResultFunc complete, GDestroyNotify destroy,
					      void *user_data)
{
	printf("feature %u %u %u %u\n", feature_id, network, value, is_last);
	if (destroy)
		destroy(user_data);
	return next_request_id++;
}

guint mtk_radio_ext_set_voice_domain_preference(MtkRadioExt *self, guint32 vdp,
						MtkRadioExtResultFunc complete,
						GDestroyNotify destroy, void *user_data)
{
	printf("vdp %u\n", vdp);
	if (destroy)
		destroy(user_data);
	return next_request_id++;
}

guint mtk_radio_ext_set_wfc_profile(MtkRadioExt *self, guint32 profile,
				    MtkRadioExtResultFunc complete,
				    GDestroyNotify destroy, void *user_data)
{
	printf("wfc-profile %u\n", profile);
	if (destroy)
		destroy(user_data);
	return next_request_id++;
}

guint mtk_radio_ext_get_ims_cfg_resource_cap_value(MtkRadioExt *self, guint32 feature_id,
						   MtkRadioExtIntResultFunc complete,
						   GDestroyNotify destroy, void *user_data)
{
	CapRequest *r;

	if (no_request) {
		if (destroy)
			destroy(user_data);
		return 0;
	}
	r = g_new0(CapRequest, 1);
	r->id = next_request_id++;
	r->feature = feature_id;
	r->complete = complete;
	r->destroy = destroy;
	r->user_data = user_data;
	open_requests = g_slist_append(open_requests, r);
	printf("capability-request %u\n", r->id);
	return r->id;
}

static void answer_requests(int result)
{
	GSList *answering = open_requests;
	GSList *l;

	open_requests = NULL;
	for (l = answering; l; l = l->next) {
		CapRequest *r = l->data;

		if (r->complete)
			r->complete(&radio, result, result ? 0 : value_of(r->feature), r->user_data);
		if (r->destroy)
			r->destroy(r->user_data);
		g_free(r);
	}
	g_slist_free(answering);
}

/*==========================================================================*
 * Commands
 *==========================================================================*/

static gboolean stop_loop(gpointer loop)
{
	g_main_loop_quit(loop);
	return G_SOURCE_REMOVE;
}

static void run_for(int ms)
{
	GMainLoop *loop = g_main_loop_new(NULL, FALSE);

	g_timeout_add(ms, stop_loop, loop);
	g_main_loop_run(loop);
	g_main_loop_unref(loop);
}

#define SLOTS 2

int main(void)
{
	char line[256];
	MtkVoice *voice[SLOTS] = { NULL, NULL };
	int i;

	setvbuf(stdout, NULL, _IOLBF, 0);
	while (fgets(line, sizeof line, stdin)) {
		g_strchomp(line);
		if (!strcmp(line, "quit")) {
			break;
		} else if (!strncmp(line, "new", 3)) {
			int slot = line[3] ? atoi(line + 4) : 0;

			if (slot < 0 || slot >= SLOTS)
				printf("unknown slot %d\n", slot);
			else
				voice[slot] = mtk_voice_new(slot, &radio);
		} else if (!strncmp(line, "caps ", 5)) {
			sscanf(line + 5, "%d %d %d", &cap_value[0], &cap_value[1], &cap_value[2]);
		} else if (!strcmp(line, "answer")) {
			answer_requests(0);
		} else if (!strcmp(line, "fail")) {
			answer_requests(-1);
		} else if (!strcmp(line, "norequest")) {
			no_request = TRUE;
		} else if (!strncmp(line, "ims ", 4)) {
			for (i = 0; i < SLOTS; i++)
				mtk_voice_set_ims_allowed(voice[i], !strcmp(line + 4, "on"));
		} else if (!strncmp(line, "run ", 4)) {
			run_for(atoi(line + 4));
		} else if (!strcmp(line, "free")) {
			for (i = 0; i < SLOTS; i++) {
				mtk_voice_free(voice[i]);
				voice[i] = NULL;
			}
		} else {
			printf("unknown %s\n", line);
		}
		puts("done");
	}
	for (i = 0; i < SLOTS; i++)
		mtk_voice_free(voice[i]);
	return 0;
}
