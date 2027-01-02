// SPDX-License-Identifier: MIT
// A sound processing of our own for the speaker of a phone whose vendor brings none. In order:
//
//  1. An equalizer: what the speaker cannot play goes (it would only take room from the rest),
//     the lower middle and the treble come up, the sharp range around 3 kHz goes down a little.
//  2. Harmonics of the bass. A small speaker plays nothing of a bass tone, but the ear puts a
//     missing low tone together from its harmonics. The bass, bent on one side, gives them; they
//     lie where the speaker plays.
//  3. Two bands, split at 1 kHz, each evened out in level: quiet passages come up, loud ones stay.
//  4. A limiter that looks 2 ms ahead, so the sum never clips.
//
// The values are per phone (tunings[]), chosen by ear. The gains are worked out once per block of
// 32 frames and go from one value to the next in a straight line.
#include "speaker-filter.h"

#include <math.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

#define RATE 48000
#define BLOCK 32
#define AHEAD (SPEAKER_FILTER_DELAY / BLOCK)
#define SPLIT 1000
#define CEILING 0.89f	/* -1 dBFS, where the limiter begins */
#define HISS_TOP -55.0f /* dBFS: below this a level comes up less, 10 dB further down not at all */

struct peak {
	float hz, q, db;
};
/* A level below pivot (dBFS) comes up by ratio of what it lacks, at most max dB */
struct evening {
	float pivot, ratio, max;
};
struct speaker_tuning {
	const char *phone;
	float cut;	   /* Hz: nothing below it */
	struct peak body, sharp;
	struct peak treble; /* a shelf */
	float bass_low, bass_high, harmonics_low, harmonics_high, harmonics; /* Hz, and how much of them */
	struct evening low, high;
};

static const struct speaker_tuning tunings[] = {
	/* Volla Phone Plinius: MediaTek's tuning only cuts its speaker below 300 Hz. Compared on the
	 * phone on 2027-01-02. */
	{.phone = "ansuz",
	 .cut = 200,
	 .body = {450, 0.8f, 4},
	 .sharp = {2800, 1.0f, -2},
	 .treble = {8000, 0.7f, 3},
	 .bass_low = 60,
	 .bass_high = 250,
	 .harmonics_low = 300,
	 .harmonics_high = 1100,
	 .harmonics = 1.5f,
	 .low = {-12, 0.5f, 12},
	 .high = {-16, 0.45f, 10}},
};

/* Second order filters, two channels */
struct biquad {
	float b0, b1, b2, a1, a2;
	float z1[2], z2[2];
};
enum { CUT, BODY, SHARP, TREBLE, LOW1, LOW2, HIGH1, HIGH2, BASS_LOW, BASS_HIGH, HARMONICS_LOW, HARMONICS_HIGH, FILTERS };

struct band {
	float sum;	/* of the squares in this block so far */
	float power;	/* smoothed over 50 ms */
	float db;	/* the gain */
	float from, to; /* the same as factors: where this block begins and ends */
};

struct speaker_filter {
	const struct speaker_tuning *tuning;
	struct biquad f[FILTERS];
	struct band low, high;
	float held[AHEAD][BLOCK][2]; /* what waits for the limiter */
	unsigned block, frame;
	float peak;			  /* of the block that comes in */
	float allowed[2];		  /* the gain the last two blocks allow */
	float eased[2];			  /* the limiter's gain, before it is averaged */
	float limit_from, limit_to;	  /* as in a band, for the block that goes out */
};

static struct biquad design(float b0, float b1, float b2, float a0, float a1, float a2)
{
	return (struct biquad){.b0 = b0 / a0, .b1 = b1 / a0, .b2 = b2 / a0, .a1 = a1 / a0, .a2 = a2 / a0};
}

/* The usual formulas (R. Bristow-Johnson, Audio EQ Cookbook) */
static struct biquad pass(double hz, bool high)
{
	double w = 2 * M_PI * hz / RATE, c = cos(w), alpha = sin(w) * M_SQRT1_2, s = high ? 1 + c : 1 - c;
	return design(s / 2, high ? -s : s, s / 2, 1 + alpha, -2 * c, 1 - alpha);
}

static struct biquad peaking(struct peak p)
{
	double w = 2 * M_PI * p.hz / RATE, c = cos(w), alpha = sin(w) / (2 * p.q), a = pow(10, p.db / 40);
	return design(1 + alpha * a, -2 * c, 1 - alpha * a, 1 + alpha / a, -2 * c, 1 - alpha / a);
}

static struct biquad shelf(struct peak p)
{
	double w = 2 * M_PI * p.hz / RATE, c = cos(w), a = pow(10, p.db / 40), r = sqrt(a) * sin(w) / p.q;
	return design(a * (a + 1 + (a - 1) * c + r), -2 * a * (a - 1 + (a + 1) * c), a * (a + 1 + (a - 1) * c - r),
		      a + 1 - (a - 1) * c + r, 2 * (a - 1 - (a + 1) * c), a + 1 - (a - 1) * c - r);
}

static inline float run(struct biquad *b, int ch, float x)
{
	float y = b->b0 * x + b->z1[ch];
	b->z1[ch] = b->b1 * x - b->a1 * y + b->z2[ch];
	b->z2[ch] = b->b2 * x - b->a2 * y;
	return y;
}

const struct speaker_tuning *speaker_filter_tuning(const char *phone)
{
	for (size_t i = 0; i < sizeof(tunings) / sizeof(tunings[0]); i++)
		if (!strcmp(phone, tunings[i].phone))
			return &tunings[i];
	return NULL;
}

struct speaker_filter *speaker_filter_new(const struct speaker_tuning *tuning)
{
	struct speaker_filter *s = calloc(1, sizeof(*s));
	if (!s)
		return NULL;
	s->tuning = tuning;
	speaker_filter_reset(s);
	return s;
}

void speaker_filter_reset(struct speaker_filter *s)
{
	const struct speaker_tuning *t = s->tuning;
	*s = (struct speaker_filter){
		.tuning = t,
		.f = {[CUT] = pass(t->cut, true),
		      [BODY] = peaking(t->body),
		      [SHARP] = peaking(t->sharp),
		      [TREBLE] = shelf(t->treble),
		      [LOW1] = pass(SPLIT, false),
		      [LOW2] = pass(SPLIT, false),
		      [HIGH1] = pass(SPLIT, true),
		      [HIGH2] = pass(SPLIT, true),
		      [BASS_LOW] = pass(t->bass_low, true),
		      [BASS_HIGH] = pass(t->bass_high, false),
		      [HARMONICS_LOW] = pass(t->harmonics_low, true),
		      [HARMONICS_HIGH] = pass(t->harmonics_high, false)},
		.low = {.from = 1, .to = 1},
		.high = {.from = 1, .to = 1},
		.allowed = {1, 1},
		.eased = {1, 1},
		.limit_from = 1,
		.limit_to = 1,
	};
}

/* Share of the way to a new value within one block, for a time constant in seconds */
static float per_block(float seconds)
{
	return 1 - expf(-BLOCK / (seconds * RATE));
}

static void even_out(struct band *b, const struct evening *e)
{
	b->power += (b->sum / (2 * BLOCK) - b->power) * per_block(0.05f);
	b->sum = 0;
	float level = 10 * log10f(b->power + 1e-12f);
	float want = fminf(fmaxf((e->pivot - level) * e->ratio, 0), e->max);
	want *= fminf(fmaxf((level - (HISS_TOP - 10)) / 10, 0), 1);
	b->db += (want - b->db) * per_block(want < b->db ? 0.01f : 0.4f);
	b->from = b->to;
	b->to = powf(10, b->db / 20);
}

/* A block is complete: the limiter's gain for the one that goes out next. Each block's gain is
 * held for two blocks and averaged over two, so it is down when the peak leaves, without a step. */
static void limit(struct speaker_filter *s)
{
	float allows = s->peak > CEILING ? CEILING / s->peak : 1;
	float held = fminf(fminf(s->allowed[0], s->allowed[1]), allows);
	s->allowed[0] = s->allowed[1];
	s->allowed[1] = allows;
	s->eased[0] = s->eased[1];
	s->eased[1] = fminf(held, s->eased[1] + (1 - s->eased[1]) * per_block(0.08f));
	s->limit_from = s->limit_to;
	s->limit_to = (s->eased[0] + s->eased[1]) / 2;
	s->peak = 0;
}

void speaker_filter_process(struct speaker_filter *s, const float *in, float *out, size_t frames)
{
	struct biquad *f = s->f;
	for (size_t i = 0; i < frames; i++, in += 2, out += 2) {
		float t = (float)s->frame / BLOCK;
		float low_gain = s->low.from + (s->low.to - s->low.from) * t;
		float high_gain = s->high.from + (s->high.to - s->high.from) * t;
		float limit_gain = s->limit_from + (s->limit_to - s->limit_from) * t;
		float bass = run(&f[BASS_HIGH], 0, run(&f[BASS_LOW], 0, (in[0] + in[1]) / 2));
		bass = run(&f[HARMONICS_HIGH], 0, run(&f[HARMONICS_LOW], 0, bass > 0 ? 2 * bass : 0.3f * bass));
		float *held = s->held[s->block][s->frame];
		for (int ch = 0; ch < 2; ch++) {
			float x = run(&f[TREBLE], ch, run(&f[SHARP], ch, run(&f[BODY], ch, run(&f[CUT], ch, in[ch]))));
			x += bass * s->tuning->harmonics;
			float low = run(&f[LOW2], ch, run(&f[LOW1], ch, x));
			float high = run(&f[HIGH2], ch, run(&f[HIGH1], ch, x));
			s->low.sum += low * low;
			s->high.sum += high * high;
			x = low * low_gain + high * high_gain;
			s->peak = fmaxf(s->peak, fabsf(x));
			out[ch] = held[ch] * limit_gain;
			held[ch] = x;
		}
		if (++s->frame < BLOCK)
			continue;
		s->frame = 0;
		s->block = (s->block + 1) % AHEAD;
		even_out(&s->low, &s->tuning->low);
		even_out(&s->high, &s->tuning->high);
		limit(s);
	}
}

void speaker_filter_free(struct speaker_filter *s)
{
	free(s);
}
