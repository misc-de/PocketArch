// SPDX-License-Identifier: MIT
// Internal storage, through the file system and the encryption, as the apps see it:
//
//   write, read      one large file in blocks of 1 MiB, writing until it is on the storage   MB/s
//   random-read      blocks of 4 KiB from random places, eight at a time                     per second
//   random-write     the same, one at a time and each one safely on the storage before the
//                    next, as a database does it                                             per second
//
// The page cache must not answer the reads. O_DIRECT alone does not do it: with data=journal (the
// user data of the phone) ext4 takes the flag and reads through the cache all the same. So the
// file's pages are dropped before, and mincore() tells whether they are gone.
#define _GNU_SOURCE
#include "bench.h"
#include "bench-util.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/statvfs.h>
#include <unistd.h>

#define BLOCK (1 << 20)
#define SMALL 4096
#define READERS 8

typedef struct {
	int fd;
	uint64_t blocks;  /* of SMALL bytes */
	double seconds;
	int number;
	double rate;  /* result, negative on an I/O error */
} Reader;

static uint64_t
next_random (uint64_t *state)
{
	uint64_t x = *state;

	x ^= x << 13;
	x ^= x >> 7;
	x ^= x << 17;
	return *state = x;
}

/* Which part of the file is still in the page cache, 0..1 */
static double
cached_part (int fd, size_t size)
{
	size_t page = sysconf (_SC_PAGESIZE), pages = (size + page - 1) / page, in = 0;
	unsigned char *map = malloc (pages);
	void *p = mmap (NULL, size, PROT_READ, MAP_SHARED, fd, 0);

	if (map && p != MAP_FAILED && mincore (p, size, map) == 0)
		for (size_t i = 0; i < pages; i++)
			in += map[i] & 1;
	if (p != MAP_FAILED)
		munmap (p, size);
	free (map);
	return (double) in / pages;
}

/* Takes the file out of the page cache; pages the journal still holds go once it wrote them */
static int
drop_cache (int fd, size_t size)
{
	for (int i = 0; i < 10; i++) {
		if (i > 0)
			usleep (200000);
		if (fsync (fd) != 0 || syncfs (fd) != 0)
			return -1;
		posix_fadvise (fd, 0, 0, POSIX_FADV_DONTNEED);
		if (cached_part (fd, size) < 0.02)
			return 0;
	}
	return -1;
}

static void *
reader (void *data)
{
	Reader *self = data;
	double begin = now_s (), end = begin;
	/* Each reader has a part of the file, the largest power of two of blocks, and goes through it
	 * in the order of a generator of full period: random, but no block twice, as the second time
	 * the cache would answer */
	uint64_t part = self->blocks / READERS, blocks = 1, at = 0, done = 0;
	void *buffer;

	while (blocks * 2 <= part)
		blocks *= 2;
	self->rate = -1;
	if (posix_memalign (&buffer, SMALL, SMALL) != 0)
		return NULL;
	while (done < blocks && end - begin < self->seconds) {
		at = (at * 1664525 + 1013904223) % blocks;
		if (pread (self->fd, buffer, SMALL, (self->number * part + at) * SMALL) != SMALL) {
			free (buffer);
			return NULL;
		}
		done++;
		end = now_s ();
	}
	free (buffer);
	self->rate = done / (end - begin);
	return NULL;
}

static double
random_read (int fd, size_t size, double seconds)
{
	pthread_t threads[READERS];
	Reader readers[READERS];
	double sum = 0;
	int started = 0;

	for (; started < READERS; started++) {
		readers[started] = (Reader) { fd, size / SMALL, seconds, started, -1 };
		if (pthread_create (&threads[started], NULL, reader, &readers[started]) != 0)
			break;
	}
	for (int i = 0; i < started; i++) {
		pthread_join (threads[i], NULL);
		if (readers[i].rate < 0)
			return -1;
		sum += readers[i].rate;
	}
	return started == READERS ? sum : -1;
}

static double
random_write (int fd, size_t size, const void *data, double seconds)
{
	uint64_t seed = 1181783497276652981ull, done = 0;
	double begin = now_s (), end;

	do {
		uint64_t r = next_random (&seed);
		/* Other contents each time */
		const char *from = (const char *) data + (r >> 40) % (BLOCK / SMALL) * SMALL;

		if (pwrite (fd, from, SMALL, r % (size / SMALL) * SMALL) != SMALL || fdatasync (fd) != 0)
			return -1;
		done++;
		end = now_s ();
	} while (end - begin < seconds);
	return done / (end - begin);
}

/* All of the file in large blocks, MB/s; negative on an I/O error */
static double
sequential (int fd, size_t size, void *buffer, int write)
{
	double begin = now_s ();

	for (size_t at = 0; at < size; at += BLOCK) {
		ssize_t n;

		if (write)
			/* No two blocks alike, so that nothing on the way can save the writing */
			memcpy (buffer, &at, sizeof at);
		n = write ? pwrite (fd, buffer, BLOCK, at) : pread (fd, buffer, BLOCK, at);
		if (n != BLOCK)
			return -1;
	}
	if (write && fsync (fd) != 0)
		return -1;
	return size / (now_s () - begin) / 1e6;
}

static int
measure (int fd, size_t size, uint64_t *buffer, double seconds)
{
	static const char *const keys[] = { "storage-write", "storage-read", "storage-random-read",
					    "storage-random-write" };
	uint64_t seed = 88172645463325252ull;

	for (size_t i = 0; i < BLOCK / sizeof *buffer; i++)
		buffer[i] = next_random (&seed);
	for (int test = 0; test < 4; test++) {
		double rate;

		if (test == 1 || test == 2)
			if (drop_cache (fd, size) != 0) {
				error_line ("The storage cannot be read past the cache");
				return 1;
			}
		/* The random reads want single blocks, no reading ahead */
		posix_fadvise (fd, 0, 0, test == 1 ? POSIX_FADV_SEQUENTIAL : POSIX_FADV_RANDOM);
		switch (test) {
		case 0: rate = sequential (fd, size, buffer, 1); break;
		case 1: rate = sequential (fd, size, buffer, 0); break;
		case 2: rate = random_read (fd, size, seconds); break;
		default: rate = random_write (fd, size, buffer, seconds); break;
		}
		if (rate < 0) {
			error_line ("%s", strerror (errno));
			return 1;
		}
		result (keys[test], rate);
	}
	return 0;
}

int
bench_storage (const BenchOptions *options, const char *directory)
{
	size_t size = options->megabytes << 20;
	struct statvfs space;
	char path[4096];
	void *buffer;
	int fd, status;

	/* Leaves the storage half of what is free, at least */
	if (statvfs (directory, &space) != 0) {
		error_line ("%s: %s", directory, strerror (errno));
		return 1;
	}
	if ((double) space.f_bavail * space.f_frsize < 2.0 * size) {
		error_line ("Not enough free storage");
		return 1;
	}
	snprintf (path, sizeof path, "%s/benchmark-XXXXXX", directory);
	fd = mkostemp (path, O_CLOEXEC);
	if (fd < 0) {
		error_line ("%s: %s", directory, strerror (errno));
		return 1;
	}
	/* Without a name from the start: whatever happens, the file does not stay */
	unlink (path);
	if (posix_memalign (&buffer, SMALL, BLOCK) != 0) {
		error_line ("Not enough memory");
		close (fd);
		return 1;
	}
	status = measure (fd, size, buffer, options->seconds);
	free (buffer);
	close (fd);
	return status;
}
