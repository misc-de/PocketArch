/*
 * plinius-netlogd as a program of its own, for its real main(): options, database, bus name, main
 * loop, the end on a signal. Only the kernel's side is replaced, since BPF programs load as root
 * alone: the object, its programs and the ring buffer. Events come out of the FIFO
 * NETLOG_TEST_EVENTS instead (each a struct netlog_event), and every one the daemon took prints
 * "event" on stdout. A BPF object that does not exist is still opened by libbpf itself.
 *
 * NETLOG_TEST_FAIL: "load", "ring" or the name of a program that cannot be attached.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <bpf/libbpf.h>

#include "netlog.h"

static const char *const programs[] = { "connect4", "connect6", "sendmsg4", "sendmsg6" };
static ring_buffer_sample_fn ring_event;
static int ring_fd = -1;

static int
fails (const char *what)
{
    const char *f = getenv ("NETLOG_TEST_FAIL");

    return f && strcmp (f, what) == 0;
}

static struct bpf_object *
fake_open_file (const char *file, const struct bpf_object_open_opts *opts)
{
    if (access (file, F_OK) != 0)
        return bpf_object__open_file (file, opts);
    return (struct bpf_object *) programs;
}

static int
fake_load (struct bpf_object *obj)
{
    (void) obj;
    return fails ("load") ? -EPERM : 0;
}

static struct bpf_program *
fake_next_program (const struct bpf_object *obj, struct bpf_program *prev)
{
    const char *const *p = prev ? (const char *const *) prev + 1 : programs;

    (void) obj;
    return p < programs + 4 ? (struct bpf_program *) p : NULL;
}

static const char *
fake_program_name (const struct bpf_program *prog)
{
    return *(const char *const *) prog;
}

static struct bpf_link *
fake_attach_cgroup (const struct bpf_program *prog, int cgroup_fd)
{
    if (fcntl (cgroup_fd, F_GETFD) < 0)
        return NULL;
    if (fails (fake_program_name (prog))) {
        errno = EPERM;
        return NULL;
    }
    return (struct bpf_link *) prog;
}

static int
fake_find_map (const struct bpf_object *obj, const char *name)
{
    (void) obj;
    return strcmp (name, "events") == 0 ? 1000 : -ENOENT;
}

static struct ring_buffer *
fake_ring_new (int map_fd, ring_buffer_sample_fn fn, void *ctx, const struct ring_buffer_opts *opts)
{
    (void) ctx;
    (void) opts;
    if (map_fd != 1000 || fails ("ring"))
        return NULL;
    ring_event = fn;
    /* Both ends open: the FIFO never reads as closed */
    ring_fd = open (getenv ("NETLOG_TEST_EVENTS"), O_RDWR | O_NONBLOCK | O_CLOEXEC);
    return ring_fd >= 0 ? (struct ring_buffer *) &ring_fd : NULL;
}

static int
fake_ring_fd (const struct ring_buffer *rb)
{
    return *(const int *) rb;
}

static int
fake_ring_consume (struct ring_buffer *rb)
{
    struct netlog_event ev;
    int n = 0;

    while (read (*(int *) rb, &ev, sizeof ev) == sizeof ev) {
        ring_event (NULL, &ev, sizeof ev);
        puts ("event");
        fflush (stdout);
        n++;
    }
    return n;
}

#define bpf_object__open_file fake_open_file
#define bpf_object__load fake_load
#define bpf_object__next_program fake_next_program
#define bpf_object__find_map_fd_by_name fake_find_map
#define bpf_program__name fake_program_name
#define bpf_program__attach_cgroup fake_attach_cgroup
#define ring_buffer__new fake_ring_new
#define ring_buffer__epoll_fd fake_ring_fd
#define ring_buffer__consume fake_ring_consume
#include "pocketarch-netlog/plinius-netlogd.c"
