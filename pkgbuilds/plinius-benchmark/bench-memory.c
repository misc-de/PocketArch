// SPDX-License-Identifier: MIT
// RAM: how fast the fast cores together read, write and copy blocks far larger than the caches
// (GB/s, a copy counted once), and how long one access to a random place takes (ns).
#define _GNU_SOURCE
#include "bench.h"
#include "bench-util.h"

#include <pthread.h>
#include <string.h>
#include <sys/mman.h>

typedef enum { READ, WRITE, COPY } Mode;

typedef struct {
	Mode mode;
	size_t bytes;
	double seconds;
	pthread_barrier_t *start;
	double rate;  /* result in GB/s, negative without memory */
	uint64_t sink;
} Worker;

static void *
map_block (size_t bytes)
{
	void *p = mmap (NULL, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);

	if (p == MAP_FAILED)
		return NULL;
	memset (p, 1, bytes);
	return p;
}

static uint64_t
read_block (const uint64_t *p, size_t words)
{
	uint64_t sum[8] = { 0 };

	for (size_t i = 0; i + 8 <= words; i += 8)
		for (int k = 0; k < 8; k++)
			sum[k] ^= p[i + k];
	return sum[0] ^ sum[1] ^ sum[2] ^ sum[3] ^ sum[4] ^ sum[5] ^ sum[6] ^ sum[7];
}

static void *
worker (void *data)
{
	Worker *self = data;
	/* A copy goes from one half to the other */
	size_t moved = self->mode == COPY ? self->bytes / 2 : self->bytes;
	char *block = map_block (self->bytes);
	double begin, end, done = 0;
	int round = 0;

	self->rate = -1;
	pthread_barrier_wait (self->start);
	if (!block)
		return NULL;
	begin = now_s ();
	do {
		round++;
		switch (self->mode) {
		case READ: self->sink ^= read_block ((uint64_t *) block, self->bytes / 8) + round; break;
		case WRITE: memset (block, round | 1, self->bytes); break;
		case COPY: memcpy (block + (round & 1 ? moved : 0), block + (round & 1 ? 0 : moved), moved); break;
		}
		/* The compiler must take the block as used */
		__asm__ volatile ("" : : "r" (block) : "memory");
		done += moved;
		end = now_s ();
	} while (end - begin < self->seconds);
	self->rate = done / (end - begin) / 1e9;
	munmap (block, self->bytes);
	return NULL;
}

static double
bandwidth (Mode mode, const int *cpus, int n, const BenchOptions *options)
{
	Worker workers[MAX_CPUS];
	pthread_barrier_t start;
	double sum = 0;

	pthread_barrier_init (&start, NULL, n);
	for (int i = 0; i < n; i++)
		workers[i] = (Worker) { mode, options->megabytes << 20, options->seconds, &start, -1, 0 };
	if (run_on_cpus (cpus, n, 1, worker, workers, sizeof *workers) != 0)
		return -1;
	pthread_barrier_destroy (&start);
	for (int i = 0; i < n; i++) {
		if (workers[i].rate < 0)
			return -1;
		sum += workers[i].rate;
	}
	return sum;
}

#define LINE 64

static void *
latency (void *data)
{
	Worker *self = data;
	size_t lines = self->bytes / LINE, steps = 0;
	char *block = map_block (self->bytes);
	uint64_t seed = 88172645463325252ull;
	double begin, end;
	size_t at = 0;

	self->rate = -1;
	if (!block)
		return NULL;
	/* One cycle through all lines in random order (Sattolo): every load needs the one before, so
	 * neither the prefetcher nor the out-of-order window can hide the wait */
	for (size_t i = 0; i < lines; i++)
		*(size_t *) (block + i * LINE) = i;
	for (size_t i = lines - 1; i > 0; i--) {
		size_t j, t;

		seed ^= seed << 13;
		seed ^= seed >> 7;
		seed ^= seed << 17;
		j = seed % i;
		t = *(size_t *) (block + i * LINE);
		*(size_t *) (block + i * LINE) = *(size_t *) (block + j * LINE);
		*(size_t *) (block + j * LINE) = t;
	}
	begin = now_s ();
	do {
		for (int i = 0; i < 10000; i++)
			at = *(volatile size_t *) (block + at * LINE);
		steps += 10000;
		end = now_s ();
	} while (end - begin < self->seconds);
	self->sink = at;
	self->rate = (end - begin) / steps * 1e9;
	munmap (block, self->bytes);
	return NULL;
}

int
bench_memory (const BenchOptions *options)
{
	static const char *const keys[] = { "memory-read", "memory-write", "memory-copy" };
	Worker single = { READ, options->megabytes << 20, options->seconds, NULL, -1, 0 };
	int cpus[MAX_CPUS], fast;

	cpus_by_speed (cpus, &fast);
	for (Mode mode = READ; mode <= COPY; mode++) {
		double rate = bandwidth (mode, cpus, fast, options);

		if (rate < 0) {
			error_line ("Not enough memory");
			return 1;
		}
		result (keys[mode], rate);
	}
	if (run_on_cpus (cpus, 1, fast, latency, &single, sizeof single) != 0 || single.rate < 0) {
		error_line ("Not enough memory");
		return 1;
	}
	result ("memory-latency", single.rate);
	return 0;
}
