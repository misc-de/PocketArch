// SPDX-License-Identifier: MIT
// What the measuring programs of pocketarch-benchmark share: the clock and the lines they print.
//
// Output, one line each, read by the app (pocketarch-benchmark.py):
//   result KEY VALUE     a measured value in the unit the app knows for KEY
//   info KEY TEXT        something to show next to the results (the GPU's name)
//   error TEXT           the test cannot run; the program ends with status 1
#ifndef BENCH_UTIL_H
#define BENCH_UTIL_H

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static inline double
now_s (void)
{
	struct timespec ts;

	clock_gettime (CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static inline void
result (const char *key, double value)
{
	printf ("result %s %.6g\n", key, value);
	fflush (stdout);
}

static inline void
info (const char *key, const char *text)
{
	printf ("info %s %s\n", key, text);
	fflush (stdout);
}

__attribute__ ((format (printf, 1, 2))) static inline void
error_line (const char *format, ...)
{
	va_list args;

	va_start (args, format);
	printf ("error ");
	vprintf (format, args);
	printf ("\n");
	fflush (stdout);
	va_end (args);
}

#endif
