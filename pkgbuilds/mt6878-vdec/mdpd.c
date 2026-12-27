/* SPDX-License-Identifier: MIT */
/*
 * plinius-vdec-mdpd: the MDP colour conversion of the hardware video decoder for every app, as a
 * user of its own (see mdp-proto.h for why and for the protocol).
 *
 * Socket-activated (plinius-vdec-mdpd.socket hands over fd 3), exits IDLE_EXIT seconds after the
 * last client left. Each connection gets a DpBlitStream of its own, created on its first
 * request; requests are served one at a time (one conversion takes about 3 ms).
 *
 * Any program may connect, so no client may hold up the others: the connections are non-blocking,
 * an answer that does not fit into the client's socket at once (a client that sends without
 * reading) ends its connection, and so does a request that is refused. With all MAX_CLIENTS
 * places taken, a new connection takes the place of the one idle the longest of the program that
 * holds the most; the plugin connects again when it finds its connection gone (mdp-client.c).
 *
 * What a client can make the MDP do is limited to converting between two dma-bufs it sends:
 * both must be dma-bufs, both large enough for the picture asked for (sizes from the buffers
 * themselves, not from the client), the picture within PV_MDP_MIN_SIZE..PV_MDP_MAX_SIZE.
 *
 * For tests: plinius-vdec-mdpd --listen PATH [--fake] (--fake answers without the MDP, for the
 * checks on a computer without libhybris).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include <glib.h>
#include <gio/gio.h>

#include "mdp.h"
#include "mdp-proto.h"

#define IDLE_EXIT   60 /* s */
#define MAX_CLIENTS 16

typedef struct {
	int fd; /* -1: free */
	PvMdp *mdp;
	struct ucred peer; /* the program that connected */
	gint64 used; /* connected or last asked, monotonic µs */
} Client;

static Client clients[MAX_CLIENTS];
static gboolean fake;

/* Size of a dma-buf, or -1 if @fd is none (only dma-bufs reach the MDP) */
static long long dmabuf_size(int fd)
{
	char path[64], target[64];
	ssize_t n;
	off_t size;

	snprintf(path, sizeof path, "/proc/self/fd/%d", fd);
	n = readlink(path, target, sizeof target - 1);
	if (n < 0)
		return -1;
	target[n] = '\0';
	if (strncmp(target, "/dmabuf:", 8) != 0)
		return -1;
	size = lseek(fd, 0, SEEK_END);
	return size < 0 ? -1 : (long long)size;
}

static gboolean reply(int fd, gboolean ok, const char *fmt, ...) G_GNUC_PRINTF(3, 4);

/* FALSE if the answer could not go out at once: the connection is closed then */
static gboolean reply(int fd, gboolean ok, const char *fmt, ...)
{
	PvMdpReply r = { .ok = ok };
	va_list args;

	if (fmt) {
		va_start(args, fmt);
		vsnprintf(r.message, sizeof r.message, fmt, args);
		va_end(args);
	}
	if (send(fd, &r, sizeof r, MSG_NOSIGNAL | MSG_DONTWAIT) < 0) {
		g_debug("reply: %s", g_strerror(errno));
		return FALSE;
	}
	return TRUE;
}

/* Checks one request and converts. FALSE: the connection is closed (a malformed or refused
 * request, an answer that could not be sent). */
static gboolean serve(Client *c)
{
	PvMdpRequest req;
	char control[CMSG_SPACE(2 * sizeof(int))];
	struct iovec iov = { .iov_base = &req, .iov_len = sizeof req };
	struct msghdr msg = { .msg_iov = &iov, .msg_iovlen = 1,
		.msg_control = control, .msg_controllen = sizeof control };
	int fds[2] = { -1, -1 }, nfds = 0;
	g_autoptr(GError) error = NULL;
	long long src, dst;
	gboolean keep = TRUE;
	ssize_t n;

	n = recvmsg(c->fd, &msg, MSG_CMSG_CLOEXEC | MSG_DONTWAIT);
	if (n <= 0)
		return FALSE;
	c->used = g_get_monotonic_time();
	for (struct cmsghdr *cm = CMSG_FIRSTHDR(&msg); cm; cm = CMSG_NXTHDR(&msg, cm)) {
		if (cm->cmsg_level != SOL_SOCKET || cm->cmsg_type != SCM_RIGHTS)
			continue;
		int count = (cm->cmsg_len - CMSG_LEN(0)) / sizeof(int);
		for (int i = 0; i < count; i++) {
			int fd;
			memcpy(&fd, CMSG_DATA(cm) + i * sizeof(int), sizeof fd);
			if (nfds < 2)
				fds[nfds] = fd;
			else
				close(fd);
			nfds++;
		}
	}

	if (n != sizeof req || req.magic != PV_MDP_MAGIC || nfds != 2 || (msg.msg_flags & MSG_CTRUNC)) {
		reply(c->fd, FALSE, "malformed request");
		keep = FALSE;
		goto out;
	}
	/* Refused from here on: answered, then the connection ends (the plugin gives up on a refused
	 * picture anyway) */
	keep = FALSE;

	if (req.width < PV_MDP_MIN_SIZE || req.width > PV_MDP_MAX_SIZE || req.width % 2 ||
	    req.height < PV_MDP_MIN_SIZE || req.height > PV_MDP_MAX_SIZE || req.height % 2 ||
	    req.coded_width < req.width || req.coded_width > PV_MDP_MAX_SIZE ||
	    req.dst_pitch < req.coded_width || req.dst_pitch > PV_MDP_MAX_PITCH) {
		reply(c->fd, FALSE, "picture %ux%u (coded width %u, pitch %u) out of range",
			req.width, req.height, req.coded_width, req.dst_pitch);
		goto out;
	}
	src = dmabuf_size(fds[0]);
	dst = dmabuf_size(fds[1]);
	if (src < 0 || dst < 0) {
		reply(c->fd, FALSE, "both buffers must be dma-bufs");
		goto out;
	}
	if ((unsigned long long)src < pv_mdp_src_bytes(req.coded_width, req.height) ||
	    (unsigned long long)dst < pv_mdp_dst_bytes(req.dst_pitch, req.height)) {
		reply(c->fd, FALSE, "buffers of %lld and %lld bytes are too small for %ux%u",
			src, dst, req.width, req.height);
		goto out;
	}

	/* A request that passed: the MDP's own failures leave the connection open */
	if (fake) {
		keep = reply(c->fd, TRUE, NULL);
		goto out;
	}

	if (!c->mdp && !(c->mdp = pv_mdp_new(&error))) {
		keep = reply(c->fd, FALSE, "%s", error->message);
		goto out;
	}
	/* The checked size, never more than the buffer holds */
	if (pv_mdp_hyfbc_to_nv12(c->mdp, fds[0], (guint)MIN(src, (long long)G_MAXUINT),
		req.coded_width, req.width, req.height, fds[1], req.dst_pitch, &error))
		keep = reply(c->fd, TRUE, NULL);
	else
		keep = reply(c->fd, FALSE, "%s", error->message);

out:
	for (int i = 0; i < 2; i++)
		if (fds[i] >= 0)
			close(fds[i]);
	return keep;
}

static void drop(Client *c)
{
	close(c->fd);
	if (c->mdp)
		pv_mdp_free(c->mdp);
	c->fd = -1;
	c->mdp = NULL;
}

/* The place for a new connection of @peer: a free one, else one let go. Of the user holding the
 * most and of its program holding the most, both with the new connection counted, the one idle
 * the longest goes: a program that takes many places loses its own, not those of the others. */
static Client *place(const struct ucred *peer)
{
	Client *goes = NULL;
	int most_user = 0, most_program = 0;

	for (int i = 0; i < MAX_CLIENTS; i++) {
		Client *c = &clients[i];
		int user = c->peer.uid == peer->uid, program = c->peer.pid == peer->pid;

		if (c->fd < 0)
			return c;
		for (int j = 0; j < MAX_CLIENTS && clients[j].fd >= 0; j++) {
			user += clients[j].peer.uid == c->peer.uid;
			program += clients[j].peer.pid == c->peer.pid;
		}
		if (!goes || user > most_user ||
		    (user == most_user && (program > most_program ||
		     (program == most_program && c->used < goes->used)))) {
			goes = c;
			most_user = user;
			most_program = program;
		}
	}
	g_debug("all %d places taken: letting go of an idle connection of process %d",
		MAX_CLIENTS, (int)goes->peer.pid);
	drop(goes);
	return goes;
}

static int listen_on(const char *path)
{
	struct sockaddr_un addr = { .sun_family = AF_UNIX };
	int fd;

	if (strlen(path) >= sizeof addr.sun_path) {
		errno = ENAMETOOLONG; /* main() names errno as the reason */
		return -1;
	}
	strcpy(addr.sun_path, path);
	fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
	if (fd < 0)
		return -1;
	unlink(path);
	if (bind(fd, (struct sockaddr *)&addr, sizeof addr) < 0 || listen(fd, 16) < 0) {
		int saved = errno;

		close(fd);
		errno = saved;
		return -1;
	}
	return fd;
}

int main(int argc, char **argv)
{
	const char *listen_path = NULL, *pid, *fds;
	int listen_fd;

	for (int i = 1; i < argc; i++) {
		if (strcmp(argv[i], "--listen") == 0 && i + 1 < argc)
			listen_path = argv[++i];
		else if (strcmp(argv[i], "--fake") == 0)
			fake = TRUE;
		else {
			fprintf(stderr, "Usage: plinius-vdec-mdpd [--listen PATH [--fake]]\n");
			return 2;
		}
	}
	signal(SIGPIPE, SIG_IGN);

	if (listen_path) {
		listen_fd = listen_on(listen_path);
		if (listen_fd < 0) {
			fprintf(stderr, "plinius-vdec-mdpd: cannot listen on %s: %s\n", listen_path, g_strerror(errno));
			return 1;
		}
	} else {
		pid = getenv("LISTEN_PID");
		fds = getenv("LISTEN_FDS");
		if (!pid || !fds || atol(pid) != getpid() || atoi(fds) != 1) {
			fprintf(stderr, "plinius-vdec-mdpd: start through plinius-vdec-mdpd.socket or with --listen\n");
			return 1;
		}
		listen_fd = 3;
		fcntl(listen_fd, F_SETFD, FD_CLOEXEC);
	}

	for (int i = 0; i < MAX_CLIENTS; i++)
		clients[i].fd = -1;

	for (;;) {
		struct pollfd pfds[MAX_CLIENTS + 1];
		Client *polled[MAX_CLIENTS + 1];
		int n = 0, active = 0, r;

		/* The listening socket last: requests already there are served before a new connection
		 * may take the place of an idle one */
		for (int i = 0; i < MAX_CLIENTS; i++) {
			if (clients[i].fd < 0)
				continue;
			pfds[n] = (struct pollfd){ .fd = clients[i].fd, .events = POLLIN };
			polled[n++] = &clients[i];
			active++;
		}
		pfds[n] = (struct pollfd){ .fd = listen_fd, .events = POLLIN };
		polled[n++] = NULL;

		r = poll(pfds, n, active || listen_path ? -1 : IDLE_EXIT * 1000);
		if (r == 0)
			return 0;
		if (r < 0) {
			if (errno == EINTR)
				continue;
			return 1;
		}

		for (int i = 0; i < n; i++) {
			if (!pfds[i].revents)
				continue;
			if (!polled[i]) {
				int fd = accept4(listen_fd, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
				if (fd < 0)
					continue;
				struct ucred peer = { .uid = (uid_t)-1 };
				socklen_t len = sizeof peer;
				getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &len);
				Client *c = place(&peer);
				c->fd = fd;
				c->peer = peer;
				c->used = g_get_monotonic_time();
			} else if ((pfds[i].revents & (POLLHUP | POLLERR)) && !(pfds[i].revents & POLLIN)) {
				drop(polled[i]);
			} else if (!serve(polled[i])) {
				drop(polled[i]);
			}
		}
	}
}
