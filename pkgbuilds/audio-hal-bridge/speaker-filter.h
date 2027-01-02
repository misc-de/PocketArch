/* SPDX-License-Identifier: MIT
 * A sound processing of our own for the speaker of a phone whose vendor brings none (see
 * speaker-filter.c). */
#ifndef SPEAKER_FILTER_H
#define SPEAKER_FILTER_H

#include <stddef.h>

/* What goes in comes out this much later, in frames at 48 kHz: 2 ms, what the limiter looks ahead */
#define SPEAKER_FILTER_DELAY 96

struct speaker_tuning;
struct speaker_filter;

/* The tuning for the phone with this code name (ro.product.vendor.device), NULL: there is none */
const struct speaker_tuning *speaker_filter_tuning(const char *phone);

struct speaker_filter *speaker_filter_new(const struct speaker_tuning *tuning);
/* As new: nothing of an earlier sound is left */
void speaker_filter_reset(struct speaker_filter *s);
/* Stereo float at 48 kHz, any number of frames; in and out may be the same memory */
void speaker_filter_process(struct speaker_filter *s, const float *in, float *out, size_t frames);
void speaker_filter_free(struct speaker_filter *s);

#endif
