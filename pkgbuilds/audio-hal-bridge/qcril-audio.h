// SPDX-License-Identifier: MIT
// qcril's call parameters for the audio HAL (Qualcomm), see qcril-audio.c
#ifndef QCRIL_AUDIO_H
#define QCRIL_AUDIO_H

#include <stdbool.h>

/* Hands a key=value list to the HAL's set_parameters(); returns its status (0: done) */
typedef int (*qcril_audio_set_fn)(void *data, const char *kv_pairs);
/* The HAL's get_parameters(): a string from malloc(), which the caller frees, or NULL */
typedef char *(*qcril_audio_get_fn)(void *data, const char *keys);

struct qcril_audio;

/* Registers with qcril's IQcRilAudio of every slot that is there, and with each one that comes
 * in the next two minutes or comes back after qcril restarts. Runs in the GLib main loop of the
 * default context. NULL without a service manager on the binder device. */
struct qcril_audio *qcril_audio_new(const char *device, qcril_audio_set_fn set, qcril_audio_get_fn get, void *data);
/* Registers anew with every slot it is connected to, in case another process took qcril's
 * interface meanwhile, and looks for the others */
void qcril_audio_renew(struct qcril_audio *q);
void qcril_audio_free(struct qcril_audio *q);

/* Whether the earpiece plays, for the transmit power at the head (Motorola); nothing on a phone
 * whose radio service does not ask for it */
void qcril_audio_earpiece(bool plays);

#endif
