// SPDX-License-Identifier: MIT
// The speaker's sound enhancement. Motorola's phones bring Dolby's audio processing (DAP) as an
// Android audio effect, libswdap.so, and with it a tuning for exactly these speakers
// (/vendor/etc/dolby). Android's audio server loads it; here the sound goes past that server
// straight to the audio HAL, so the phone played without its tuning. This file loads the effect
// through libhybris, as the bridge loads the HAL, and hands it the sound of the speaker.
//
// The effect has the interface of every Android effect (hardware/audio_effect.h). Its tuning comes
// from the vendor's service (vendor.dolby.dms, which runs in the Android container) over binder:
// the effect registers a callback there and gets its parameters through it. So this process needs
// binder threads; without them the effect runs, reports no error and leaves the sound as it is
// (measured on the Edge 50 Ultra, 2027-01-01). Android's settings app for it is not needed.
//
// A phone without that library gets our own filter (speaker-filter.c), if there is a tuning for its
// speaker. Android's property ro.product.vendor.device tells which phone this is.
//
// The library runs inside the bridge, which carries every sound of the phone. A mark in the
// user's runtime directory stands while it is loaded: if the bridge starts and finds it, the last
// one did not end properly, and the enhancement stays off until the next login.
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "enhance.h"
#include "speaker-filter.h"

#include <android-config.h>
#include <hardware/audio_effect.h>
#include <system/audio.h>

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <hybris/common/dlfcn.h>
#include <hybris/properties/properties.h>

#define RATE 48000
#define LIBRARY "/vendor/lib64/soundfx/libswdap.so"
#define SERVICE "vendor.dolby.dms.IDms/default"
#define MARK "audio-hal-bridge-enhance"
/* The library's delay, 25 ms: measured with a cross-correlation on the Edge 50 Ultra, 2027-01-01,
 * the same for every profile */
#define LIBRARY_DELAY 1216

#define PHONE "ro.product.vendor.device"
#ifndef PHONE_WAIT_MS /* for the tests */
#define PHONE_WAIT_MS 5000
#endif
#define PHONE_STEP_MS 100

/* The effect "dap" of the vendor's audio_effects.xml */
static const effect_uuid_t dap_uuid = {0x9d4921da, 0x8225, 0x4f29, 0xaefa, {0x39, 0x53, 0x7a, 0x04, 0xbc, 0xaa}};

/* The effect's own parameters: one call sets a value {id, 1, value} under PARAM_VALUES */
#define PARAM_VALUES 5
#define VALUE_ENABLE 0
#define VALUE_PROFILE 0x0A000000
#define PROFILE_MUSIC 2 /* of Dynamic, Movie, Music, ... in /vendor/etc/dolby/dax-default.xml */

struct enhance {
	struct speaker_filter *filter; /* our own, and then nothing of the rest */
	audio_effect_library_t *library;
	effect_handle_t effect;
	char mark[PATH_MAX]; /* "" without a runtime directory */
};

static const struct speaker_tuning *tuning; /* for this phone, set by enhance_available() */

/* The phone's code name. Android's container sets its properties early at the boot; should the
 * bridge be faster, it waits. */
static void phone_name(char *name)
{
	for (int waited = 0; property_get(PHONE, name, "") <= 0 && waited < PHONE_WAIT_MS; waited += PHONE_STEP_MS)
		usleep(PHONE_STEP_MS * 1000);
}

bool enhance_available(void)
{
	char phone[PROP_VALUE_MAX] = "";
	if (access(LIBRARY, R_OK) == 0)
		return true;
	phone_name(phone);
	tuning = speaker_filter_tuning(phone);
	return tuning != NULL;
}

/* A command that answers with a status. 0 if both the call and the status are. */
static int command(effect_handle_t effect, uint32_t code, uint32_t size, void *data)
{
	int32_t status = 0;
	uint32_t reply = sizeof(status);
	int ret = (*effect)->command(effect, code, size, data, &reply, &status);
	return ret ? ret : status;
}

static int set_value(effect_handle_t effect, int32_t id, int32_t value)
{
	struct {
		int32_t status;
		uint32_t psize, vsize;
		int32_t param;
		int32_t values[3];
	} p = {0, sizeof(int32_t), 3 * sizeof(int32_t), PARAM_VALUES, {id, 1, value}};
	return command(effect, EFFECT_CMD_SET_PARAM, sizeof(p), &p);
}

/* Binder threads for the effect's callback, and whether the vendor's service is there */
static bool service_ready(void)
{
	void *ndk = hybris_dlopen("libbinder_ndk.so", RTLD_NOW);
	if (!ndk)
		return false;
	void *(*check)(const char *) = hybris_dlsym(ndk, "AServiceManager_checkService");
	void (*release)(void *) = hybris_dlsym(ndk, "AIBinder_decStrong");
	void (*threads)(void) = hybris_dlsym(ndk, "ABinderProcess_startThreadPool");
	void *service = check && threads ? check(SERVICE) : NULL;
	if (!service)
		return false;
	if (release)
		release(service);
	threads(); /* once per process, further calls do nothing */
	return true;
}

static int configure(effect_handle_t effect, size_t frames)
{
	effect_config_t config = {0};
	config.inputCfg.buffer.frameCount = frames;
	config.inputCfg.samplingRate = RATE;
	config.inputCfg.channels = AUDIO_CHANNEL_OUT_STEREO;
	config.inputCfg.format = AUDIO_FORMAT_PCM_FLOAT;
	config.inputCfg.mask = EFFECT_CONFIG_ALL;
	config.outputCfg = config.inputCfg;
	config.inputCfg.accessMode = EFFECT_BUFFER_ACCESS_READ;
	config.outputCfg.accessMode = EFFECT_BUFFER_ACCESS_WRITE;
	uint32_t device = AUDIO_DEVICE_OUT_SPEAKER;
	int ret = command(effect, EFFECT_CMD_INIT, 0, NULL);
	if (!ret)
		ret = command(effect, EFFECT_CMD_SET_CONFIG, sizeof(config), &config);
	/* This one gives no status */
	if (!ret)
		ret = (*effect)->command(effect, EFFECT_CMD_SET_DEVICE, sizeof(device), &device, NULL, NULL);
	if (!ret)
		ret = set_value(effect, VALUE_ENABLE, 1);
	if (!ret)
		ret = set_value(effect, VALUE_PROFILE, PROFILE_MUSIC);
	return ret;
}

struct enhance *enhance_new(size_t frames, bool *again)
{
	*again = false;
	struct enhance *e = calloc(1, sizeof(*e));
	if (!e)
		return NULL;
	if (tuning) {
		e->filter = speaker_filter_new(tuning);
		if (e->filter)
			return e;
		free(e);
		return NULL;
	}
	const char *dir = getenv("XDG_RUNTIME_DIR");
	if (dir && *dir && snprintf(e->mark, sizeof(e->mark), "%s/" MARK, dir) < (int)sizeof(e->mark)) {
		int fd = open(e->mark, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
		if (fd < 0 && errno == EEXIST) {
			fprintf(stderr, "audio-hal-bridge: the bridge ended unexpectedly with the speaker's "
					"enhancement loaded: it stays off until the next login\n");
			free(e); /* the mark stays */
			return NULL;
		}
		if (fd >= 0)
			close(fd);
	} else {
		e->mark[0] = 0;
	}
	if (!service_ready()) {
		*again = true;
		goto fail;
	}
	void *handle = hybris_dlopen(LIBRARY, RTLD_NOW);
	e->library = handle ? hybris_dlsym(handle, AUDIO_EFFECT_LIBRARY_INFO_SYM_AS_STR) : NULL;
	if (!e->library || e->library->tag != AUDIO_EFFECT_LIBRARY_TAG) {
		const char *error = handle ? NULL : hybris_dlerror();
		fprintf(stderr, "audio-hal-bridge: no effect in " LIBRARY "%s%s\n", error ? ": " : "", error ? error : "");
		goto fail;
	}
	/* Session 0: the effect of the whole output, as Android uses it */
	int ret = e->library->create_effect(&dap_uuid, 0, 0, &e->effect);
	if (ret || !e->effect) {
		fprintf(stderr, "audio-hal-bridge: the speaker's enhancement cannot be created (%d)\n", ret);
		e->effect = NULL;
		goto fail;
	}
	ret = configure(e->effect, frames);
	if (ret) {
		fprintf(stderr, "audio-hal-bridge: the speaker's enhancement cannot be set up (%d)\n", ret);
		goto fail;
	}
	return e;
fail:
	enhance_free(e);
	return NULL;
}

size_t enhance_delay(const struct enhance *e)
{
	return e->filter ? SPEAKER_FILTER_DELAY : LIBRARY_DELAY;
}

bool enhance_start(struct enhance *e)
{
	if (e->filter) {
		speaker_filter_reset(e->filter);
		return true;
	}
	return !command(e->effect, EFFECT_CMD_RESET, 0, NULL) && !command(e->effect, EFFECT_CMD_ENABLE, 0, NULL);
}

bool enhance_process(struct enhance *e, float *in, float *out, size_t frames)
{
	if (e->filter) {
		speaker_filter_process(e->filter, in, out, frames);
		return true;
	}
	audio_buffer_t from = {.frameCount = frames}, to = {.frameCount = frames};
	from.f32 = in;
	to.f32 = out;
	return (*e->effect)->process(e->effect, &from, &to) == 0;
}

void enhance_stop(struct enhance *e)
{
	if (!e->filter)
		command(e->effect, EFFECT_CMD_DISABLE, 0, NULL);
}

void enhance_free(struct enhance *e)
{
	if (!e)
		return;
	speaker_filter_free(e->filter);
	if (e->effect)
		e->library->release_effect(e->effect);
	if (e->mark[0])
		unlink(e->mark);
	free(e); /* the libraries stay loaded: bionic's do not unload safely */
}
