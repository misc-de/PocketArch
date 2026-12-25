/* The clock of a ramdisk that runs in 1970, as the Motorola Edge 50 Ultra's does: preloaded into
 * a shell and every program it starts (date, e2fsck, resize2fs), the wall clock reads
 * PLINIUS_TEST_CLOCK seconds after the epoch. The clocks that count since the start stay real. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <sys/time.h>
#include <time.h>

static time_t now(void)
{
    const char *s = getenv("PLINIUS_TEST_CLOCK");
    return s ? (time_t)strtoll(s, NULL, 10) : 0;
}

time_t time(time_t *t)
{
    time_t n = now();
    if (t)
        *t = n;
    return n;
}

int clock_gettime(clockid_t c, struct timespec *ts)
{
    static int (*real)(clockid_t, struct timespec *);
    if (c == CLOCK_REALTIME || c == CLOCK_REALTIME_COARSE) {
        ts->tv_sec = now();
        ts->tv_nsec = 0;
        return 0;
    }
    if (!real)
        real = (int (*)(clockid_t, struct timespec *))dlsym(RTLD_NEXT, "clock_gettime");
    return real(c, ts);
}

int gettimeofday(struct timeval *tv, void *tz)
{
    (void)tz;
    tv->tv_sec = now();
    tv->tv_usec = 0;
    return 0;
}
