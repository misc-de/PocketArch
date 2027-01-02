/* SPDX-License-Identifier: MIT
 * The speaker's sound enhancement: the vendor's own effect library, with its tuning for this
 * phone's speakers, or a filter of our own (see enhance.c). */
#ifndef ENHANCE_H
#define ENHANCE_H

#include <stdbool.h>
#include <stddef.h>

struct enhance;

/* Whether this phone has such a library or a filter for its speaker (neither is loaded). May wait
 * some seconds for Android's properties. */
bool enhance_available(void);

/* Loads the library and sets the effect up for the speaker at 48 kHz, stereo, float, for
 * transfers of `frames`. NULL if that failed; *again then tells whether it is worth trying again
 * later (the vendor's service is not up yet). Slow (some 20 ms): not in the playback thread. */
struct enhance *enhance_new(size_t frames, bool *again);

/* What goes in comes out this much later, in frames at 48 kHz */
size_t enhance_delay(const struct enhance *e);

/* Playback thread: the effect begins with empty buffers; one transfer (in and out must not be
 * the same memory), false if the effect failed; the effect ends */
bool enhance_start(struct enhance *e);
bool enhance_process(struct enhance *e, float *in, float *out, size_t frames);
void enhance_stop(struct enhance *e);

void enhance_free(struct enhance *e);

#endif
