// SPDX-License-Identifier: MIT
// CPU: five small programs, each on the fastest core alone and on all cores at once.
//
//   compress  an LZ77 coder packs and unpacks text-like data     MB/s
//   sort      quicksort of random numbers                        million numbers/s
//   hash      SHA-256 in plain C, without the crypto extensions  MB/s
//   matrix    product of float32 matrices (NEON by the compiler) GFLOPS
//   nbody     gravity between bodies in float64                  million pairs/s
#define _GNU_SOURCE
#include "bench.h"
#include "bench-util.h"

#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <string.h>

// --- cores -----------------------------------------------------------------------------------

#ifndef CPUFREQ_FORMAT
#define CPUFREQ_FORMAT "/sys/devices/system/cpu/cpu%d/cpufreq/cpuinfo_max_freq"
#endif

static long
max_frequency (int cpu)
{
	char path[128];
	long khz = 0;
	FILE *f;

	snprintf (path, sizeof path, CPUFREQ_FORMAT, cpu);
	f = fopen (path, "r");
	if (!f)
		return 0;
	if (fscanf (f, "%ld", &khz) != 1)
		khz = 0;
	fclose (f);
	return khz;
}

int
cpus_by_speed (int cpus[MAX_CPUS], int *fast)
{
	long khz[MAX_CPUS];
	cpu_set_t set;
	int n = 0;

	CPU_ZERO (&set);
	if (sched_getaffinity (0, sizeof set, &set) != 0)
		CPU_SET (0, &set);
	for (int cpu = MAX_CPUS - 1; cpu >= 0; cpu--) {
		long f;
		int at;

		if (!CPU_ISSET (cpu, &set))
			continue;
		f = max_frequency (cpu);
		for (at = n; at > 0 && khz[at - 1] < f; at--) {
			khz[at] = khz[at - 1];
			cpus[at] = cpus[at - 1];
		}
		khz[at] = f;
		cpus[at] = cpu;
		n++;
	}
	for (*fast = 0; *fast < n && khz[*fast] == khz[0]; (*fast)++)
		;
	return n;
}

int
run_on_cpus (const int *cpus, int n, int choice, void *(*fn) (void *), void *args, size_t size)
{
	pthread_t threads[MAX_CPUS];

	for (int i = 0; i < n; i++) {
		pthread_attr_t attr;
		cpu_set_t set;
		int failed;

		CPU_ZERO (&set);
		for (int k = 0; k < choice; k++)
			CPU_SET (cpus[i + k], &set);
		pthread_attr_init (&attr);
		pthread_attr_setaffinity_np (&attr, sizeof set, &set);
		failed = pthread_create (&threads[i], &attr, fn, (char *) args + i * size);
		pthread_attr_destroy (&attr);
		if (failed)
			return -1;
	}
	for (int i = 0; i < n; i++)
		pthread_join (threads[i], NULL);
	return 0;
}

// --- the programs ----------------------------------------------------------------------------

static uint32_t
xorshift (uint32_t *state)
{
	uint32_t x = *state;

	x ^= x << 13;
	x ^= x >> 17;
	x ^= x << 5;
	return *state = x;
}

#define TEXT_SIZE (256 * 1024)
#define SORT_COUNT (64 * 1024)
#define HASH_SIZE (64 * 1024)
#define MATRIX_N 128
#define BODIES 256

/* Everything a thread works on, its own copy, so that threads share no cache line */
typedef struct {
	uint8_t text[TEXT_SIZE];
	/* Worst case of lz_pack: every 127 literals cost one more byte */
	uint8_t packed[TEXT_SIZE + TEXT_SIZE / 127 + 16];
	uint8_t unpacked[TEXT_SIZE];
	uint32_t table[1 << 14];
	uint32_t numbers[SORT_COUNT];
	uint32_t sorted[SORT_COUNT];
	float a[MATRIX_N * MATRIX_N], b[MATRIX_N * MATRIX_N], c[MATRIX_N * MATRIX_N];
	double pos[BODIES][3], vel[BODIES][3], mass[BODIES];
	uint32_t digest[8];
} Work;

static void
work_fill (Work *w)
{
	static const char *const words[] = {
		"the ", "phone ", "and ", "of ", "battery ", "screen ", "in ", "a ", "network ",
		"camera ", "is ", "memory ", "to ", "message ", "for ", "silicon ",
	};
	uint32_t seed = 0x2545f491;
	size_t at = 0;

	while (at < TEXT_SIZE) {
		uint32_t r = xorshift (&seed);
		const char *word = words[r % 16];
		size_t n = strlen (word);

		if (n > TEXT_SIZE - at)
			n = TEXT_SIZE - at;
		memcpy (w->text + at, word, n);
		at += n;
		/* A number now and then, else the coder would only find matches */
		if ((r >> 8) % 4 == 0 && at < TEXT_SIZE)
			w->text[at++] = '0' + (r >> 16) % 10;
	}
	for (int i = 0; i < SORT_COUNT; i++)
		w->numbers[i] = xorshift (&seed);
	for (int i = 0; i < MATRIX_N * MATRIX_N; i++) {
		w->a[i] = (xorshift (&seed) % 1000) / 1000.0f;
		w->b[i] = (xorshift (&seed) % 1000) / 1000.0f;
	}
	for (int i = 0; i < BODIES; i++) {
		for (int k = 0; k < 3; k++) {
			w->pos[i][k] = (xorshift (&seed) % 10000) / 100.0;
			w->vel[i][k] = 0;
		}
		w->mass[i] = 1 + (xorshift (&seed) % 100) / 100.0;
	}
}

static uint32_t
load32 (const uint8_t *p)
{
	uint32_t v;

	memcpy (&v, p, 4);
	return v;
}

/* Tokens: 1..127 = that many literal bytes follow; 128 + n = copy n + 4 bytes (n 0..127) from a
 * distance in the next two bytes */
static size_t
lz_pack (const uint8_t *in, size_t size, uint8_t *out, uint32_t *table)
{
	size_t at = 0, literals = 0, o = 0;

	memset (table, 0xff, sizeof (uint32_t) << 14);
	while (at < size) {
		size_t length = 0, distance = 0;

		if (at + 4 <= size) {
			uint32_t h = (load32 (in + at) * 2654435761u) >> 18;
			size_t ref = table[h];

			table[h] = at;
			if (ref != UINT32_MAX && at - ref < 65536 && load32 (in + ref) == load32 (in + at)) {
				distance = at - ref;
				length = 4;
				while (length < 131 && at + length < size && in[ref + length] == in[at + length])
					length++;
			}
		}
		if (!length) {
			at++;
			literals++;
		}
		if (literals && (length || literals == 127 || at == size)) {
			out[o++] = literals;
			memcpy (out + o, in + at - literals, literals);
			o += literals;
			literals = 0;
		}
		if (length) {
			out[o++] = 128 + (length - 4);
			out[o++] = distance & 0xff;
			out[o++] = distance >> 8;
			at += length;
		}
	}
	return o;
}

static size_t
lz_unpack (const uint8_t *in, size_t size, uint8_t *out)
{
	size_t o = 0;

	for (size_t at = 0; at < size;) {
		uint8_t token = in[at++];

		if (token < 128) {
			memcpy (out + o, in + at, token);
			at += token;
			o += token;
		} else {
			size_t distance = in[at] | in[at + 1] << 8;

			at += 2;
			for (int n = token - 128 + 4; n > 0; n--, o++)
				out[o] = out[o - distance];
		}
	}
	return o;
}

static void
quicksort (uint32_t *v, long n)
{
	while (n > 16) {
		uint32_t a = v[0], b = v[n / 2], c = v[n - 1];
		uint32_t pivot = a < b ? (b < c ? b : a < c ? c : a) : (a < c ? a : b < c ? c : b);
		long i = -1, j = n;

		for (;;) {
			do i++; while (v[i] < pivot);
			do j--; while (v[j] > pivot);
			if (i >= j)
				break;
			uint32_t t = v[i];
			v[i] = v[j];
			v[j] = t;
		}
		/* The smaller part by recursion, so the stack stays shallow */
		if (j + 1 < n - j - 1) {
			quicksort (v, j + 1);
			v += j + 1;
			n -= j + 1;
		} else {
			quicksort (v + j + 1, n - j - 1);
			n = j + 1;
		}
	}
	for (long i = 1; i < n; i++) {
		uint32_t x = v[i];
		long j = i;

		for (; j > 0 && v[j - 1] > x; j--)
			v[j] = v[j - 1];
		v[j] = x;
	}
}

static uint32_t
rotr (uint32_t x, int n)
{
	return x >> n | x << (32 - n);
}

/* SHA-256 over whole 64-byte blocks, without the final padding: only its speed matters here */
static void
sha256_blocks (uint32_t h[8], const uint8_t *p, size_t blocks)
{
	static const uint32_t k[64] = {
		0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
		0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
		0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
		0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
		0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
		0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
		0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
		0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
	};

	for (; blocks; blocks--, p += 64) {
		uint32_t w[64], s[8];

		for (int i = 0; i < 16; i++)
			w[i] = __builtin_bswap32 (load32 (p + 4 * i));
		for (int i = 16; i < 64; i++)
			w[i] = w[i - 16] + w[i - 7]
			       + (rotr (w[i - 15], 7) ^ rotr (w[i - 15], 18) ^ w[i - 15] >> 3)
			       + (rotr (w[i - 2], 17) ^ rotr (w[i - 2], 19) ^ w[i - 2] >> 10);
		memcpy (s, h, sizeof s);
		for (int i = 0; i < 64; i++) {
			uint32_t t1 = s[7] + (rotr (s[4], 6) ^ rotr (s[4], 11) ^ rotr (s[4], 25))
				      + ((s[4] & s[5]) ^ (~s[4] & s[6])) + k[i] + w[i];
			uint32_t t2 = (rotr (s[0], 2) ^ rotr (s[0], 13) ^ rotr (s[0], 22))
				      + ((s[0] & s[1]) ^ (s[0] & s[2]) ^ (s[1] & s[2]));

			memmove (s + 1, s, 7 * sizeof *s);
			s[4] += t1;
			s[0] = t1 + t2;
		}
		for (int i = 0; i < 8; i++)
			h[i] += s[i];
	}
}

static void
matrix_multiply (const float *restrict a, const float *restrict b, float *restrict c)
{
	memset (c, 0, sizeof (float) * MATRIX_N * MATRIX_N);
	for (int i = 0; i < MATRIX_N; i++)
		for (int k = 0; k < MATRIX_N; k += 4)
			for (int j = 0; j < MATRIX_N; j++)
				c[i * MATRIX_N + j] += a[i * MATRIX_N + k] * b[k * MATRIX_N + j]
						       + a[i * MATRIX_N + k + 1] * b[(k + 1) * MATRIX_N + j]
						       + a[i * MATRIX_N + k + 2] * b[(k + 2) * MATRIX_N + j]
						       + a[i * MATRIX_N + k + 3] * b[(k + 3) * MATRIX_N + j];
}

static void
nbody_step (Work *w)
{
	const double dt = 1e-4;

	for (int i = 0; i < BODIES; i++)
		for (int j = i + 1; j < BODIES; j++) {
			double d[3], r2 = 0.01, f;

			for (int k = 0; k < 3; k++) {
				d[k] = w->pos[i][k] - w->pos[j][k];
				r2 += d[k] * d[k];
			}
			f = dt / (r2 * sqrt (r2));
			for (int k = 0; k < 3; k++) {
				w->vel[i][k] -= d[k] * w->mass[j] * f;
				w->vel[j][k] += d[k] * w->mass[i] * f;
			}
		}
	for (int i = 0; i < BODIES; i++)
		for (int k = 0; k < 3; k++)
			w->pos[i][k] += dt * w->vel[i][k];
}

/* One round of each program; they return the work done in the unit of the result, or a negative
 * number when the outcome is wrong */
static double
round_compress (Work *w)
{
	size_t packed = lz_pack (w->text, TEXT_SIZE, w->packed, w->table);

	if (lz_unpack (w->packed, packed, w->unpacked) != TEXT_SIZE
	    || memcmp (w->text, w->unpacked, TEXT_SIZE) != 0)
		return -1;
	return TEXT_SIZE / 1e6;
}

static double
round_sort (Work *w)
{
	memcpy (w->sorted, w->numbers, sizeof w->sorted);
	quicksort (w->sorted, SORT_COUNT);
	return w->sorted[0] <= w->sorted[SORT_COUNT - 1] ? SORT_COUNT / 1e6 : -1;
}

static double
round_hash (Work *w)
{
	sha256_blocks (w->digest, w->text, HASH_SIZE / 64);
	return HASH_SIZE / 1e6;
}

static double
round_matrix (Work *w)
{
	matrix_multiply (w->a, w->b, w->c);
	/* Keeps the compiler from dropping the product, and the next one from being the same */
	w->a[0] = w->c[0] / MATRIX_N;
	return 2.0 * MATRIX_N * MATRIX_N * MATRIX_N / 1e9;
}

static double
round_nbody (Work *w)
{
	nbody_step (w);
	return BODIES * (BODIES - 1) / 2 / 1e6;
}

// --- measuring -------------------------------------------------------------------------------

typedef double (*Round) (Work *w);

typedef struct {
	Round round;
	double seconds;
	pthread_barrier_t *start;
	double rate;  /* result; negative: wrong outcome or no memory */
} Worker;

static void *
worker (void *data)
{
	Worker *self = data;
	Work *w = malloc (sizeof *w);
	double begin, end, done = 0;

	self->rate = -1;
	if (w) {
		memset (w, 0, sizeof *w);
		work_fill (w);
		/* Brings the core up to its clock and the data into the caches */
		for (end = now_s () + self->seconds / 4; now_s () < end;)
			self->round (w);
	}
	/* All threads measure at the same time */
	pthread_barrier_wait (self->start);
	if (!w)
		return NULL;
	begin = now_s ();
	do {
		double units = self->round (w);

		if (units < 0) {
			free (w);
			return NULL;
		}
		done += units;
		end = now_s ();
	} while (end - begin < self->seconds);
	self->rate = done / (end - begin);
	free (w);
	return NULL;
}

/* The rate of round on the first n of cpus together, or (n 1) on one of the first choice of them;
 * negative on failure */
static double
measure (Round round, const int *cpus, int n, int choice, double seconds)
{
	Worker workers[MAX_CPUS];
	pthread_barrier_t start;
	double sum = 0;

	pthread_barrier_init (&start, NULL, n);
	for (int i = 0; i < n; i++)
		workers[i] = (Worker) { round, seconds, &start, -1 };
	if (run_on_cpus (cpus, n, choice, worker, workers, sizeof *workers) != 0)
		return -1;
	pthread_barrier_destroy (&start);
	for (int i = 0; i < n; i++) {
		if (workers[i].rate < 0)
			return -1;
		sum += workers[i].rate;
	}
	return sum;
}

int
bench_cpu (const BenchOptions *options)
{
	static const struct {
		const char *name;
		Round round;
	} programs[] = {
		{ "compress", round_compress }, { "sort", round_sort }, { "hash", round_hash },
		{ "matrix", round_matrix }, { "nbody", round_nbody },
	};
	int cpus[MAX_CPUS], fast, n = cpus_by_speed (cpus, &fast);

	for (int all = 0; all < 2; all++)
		for (size_t i = 0; i < sizeof programs / sizeof *programs; i++) {
			char key[32];
			double rate = measure (programs[i].round, cpus, all ? n : 1, all ? 1 : fast,
					       options->seconds);

			if (rate < 0) {
				error_line ("The test “%s” failed", programs[i].name);
				return 1;
			}
			snprintf (key, sizeof key, "cpu-%s-%s", all ? "multi" : "single", programs[i].name);
			result (key, rate);
		}
	return 0;
}
