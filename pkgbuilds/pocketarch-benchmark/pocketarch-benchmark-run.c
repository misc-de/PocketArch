// SPDX-License-Identifier: MIT
// pocketarch-benchmark-run: measures one part of the phone and prints the values (bench-util.h).
// The app runs it once per part, so a crash in a driver costs one part and not the window.
//
// Usage: pocketarch-benchmark-run [-s seconds] [-m megabytes] cpu | memory | storage DIRECTORY | gpu
//   -s  how long each single test runs (1.5)
//   -m  size of the memory blocks per core (64) or of the test file (512)
#include "bench.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int
main (int argc, char **argv)
{
	BenchOptions options = { 1.5, 0 };
	const char *part;
	int opt;

	while ((opt = getopt (argc, argv, "s:m:")) != -1) {
		switch (opt) {
		case 's': options.seconds = atof (optarg); break;
		case 'm': options.megabytes = strtoul (optarg, NULL, 10); break;
		default: return 2;
		}
	}
	part = optind < argc ? argv[optind] : "";
	if (!options.megabytes)
		options.megabytes = strcmp (part, "storage") == 0 ? 512 : 64;
	if (strcmp (part, "cpu") == 0)
		return bench_cpu (&options);
	if (strcmp (part, "memory") == 0)
		return bench_memory (&options);
	if (strcmp (part, "storage") == 0 && optind + 1 < argc)
		return bench_storage (&options, argv[optind + 1]);
	if (strcmp (part, "gpu") == 0)
		return bench_gpu (&options);
	fprintf (stderr, "usage: %s [-s seconds] [-m megabytes] cpu | memory | storage DIRECTORY | gpu\n", argv[0]);
	return 2;
}
