// SPDX-License-Identifier: MIT
// pocketarch-benchmark-run: one file per part of the phone, each with one entry point.
#ifndef BENCH_H
#define BENCH_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
	double seconds;    /* how long each single test runs */
	uint64_t megabytes;  /* size of the memory blocks (per thread) and of the test file */
} BenchOptions;

/* Each prints its results and returns the exit status */
int bench_cpu (const BenchOptions *options);
int bench_memory (const BenchOptions *options);
int bench_storage (const BenchOptions *options, const char *directory);
int bench_gpu (const BenchOptions *options);

/* The CPUs this process may use, fastest first (highest cpufreq maximum, then highest number);
 * returns how many, *fast is how many of them share the highest maximum. */
#define MAX_CPUS 64
int cpus_by_speed (int cpus[MAX_CPUS], int *fast);

/* Runs fn (args + i * size) in n threads and waits for all of them. Thread i runs on cpus[i]; with
 * choice > 1 on any of the choice CPUs from there, so that one thread finds an idle core. Returns
 * 0, or -1 when a thread could not be started: the others may still wait for it at a barrier then,
 * so the program has to end. */
int run_on_cpus (const int *cpus, int n, int choice, void *(*fn) (void *), void *args, size_t size);

#endif
