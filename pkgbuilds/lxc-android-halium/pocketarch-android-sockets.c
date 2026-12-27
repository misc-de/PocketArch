// The Android container's sockets for the programs of the host.
//
// Android's init lets everyone connect to its services' sockets and asks SELinux who may do what,
// which this kernel runs without. So the container keeps its /dev/socket in /dev/halium, which only
// root enters, and this service puts into the host's /dev/socket what programs outside need:
//
// - property_service, answered here: root sets any property (setprop, ctl.start and ctl.stop,
//   sys.powerctl), everyone else only those of AUDIO_PROPERTIES. What passes goes on to Android's
//   init, whose answer goes back.
// - logdw, Android's log, and cutback, where the audio HAL tells Motorola's radio HAL that the
//   earpiece plays (audio-hal-bridge): the sockets themselves, as hard links with Android's owner
//   and mode.
//
// Each appears once the container has made its own, and anew when the container starts again:
// lxc-android-ready and pocketarch-power-profiles wait for property_service.
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define CONTAINER_DIR "/dev/halium/socket"
#define PUBLIC_DIR "/dev/socket"
// Our own listening socket, in the directory only root enters; PUBLIC_DIR gets a link to it
#define LISTENER "/dev/halium/properties"
#define PROPERTY_SOCKET "property_service"

// bionic's property protocol. Version 2: command, name and value each as length and bytes, the
// answer one int32. Version 1: fixed fields, no answer, the caller waits for the end of the
// connection
#define PROP_MSG_SETPROP 1
#define PROP_MSG_SETPROP2 0x00020001
#define PROP_SUCCESS 0
#define PROP_ERROR_READ_DATA 0x08
#define PROP_ERROR_PERMISSION_DENIED 0x18
#define PROP_ERROR_INVALID_CMD 0x1b
#define PROP_ERROR_SET_FAILED 0x24
#define V1_NAME 32
#define V1_VALUE 92
#define MAX_NAME 255
#define MAX_VALUE 8191

// A caller has to send its request within this time
#ifndef REQUEST_MS
#define REQUEST_MS 2000
#endif
// Android's init may be busy while the phone starts
#ifndef ANSWER_MS
#define ANSWER_MS 30000
#endif
// Callers other than root at the same time; root is not counted
#ifndef MAX_OTHERS
#define MAX_OTHERS 32
#endif
#define MAX_REFUSALS_LOGGED 50

// What MediaTek's audio HAL (audio.primary.mt6878.so) keeps in properties and reads back: it runs
// in the session, in audio-hal-bridge. Names, not prefixes: a property once set stays, and the
// property area is small. Its *dump* properties stay out, they write calls and recordings to files
static const char *const AUDIO_PROPERTIES[] = {
	"persist.vendor.audiohal.asha_test",
	"persist.vendor.audiohal.audio_patch_fm",
	"persist.vendor.audiohal.besloudness_state",
	"persist.vendor.audiohal.bt_headset_nrec_on",
	"persist.vendor.audiohal.firstboot",
	"persist.vendor.audiohal.force_telephonytx",
	"persist.vendor.audiohal.hac_on",
	"persist.vendor.audiohal.modem.sph_enh_mask",
	"persist.vendor.audiohal.speech.pcm_mixer.index",
	"persist.vendor.audiohal.speech.pcm_mixer.log",
	"persist.vendor.audiohal.speech.pcm_mixer.no_sleep",
	"persist.vendor.audiohal.speech.pcm_mixer_blisrc.index",
	"persist.vendor.audiohal.vm_cfg",
	"persist.vendor.audiohal.vm_index",
	"persist.vendor.audiohal.vm_recycle_on",
	"persist.vendor.audiohal.voip.sph_enh_mask",
	"vendor.audiohal.all_dev_ble",
	"vendor.audiohal.asr_count",
	"vendor.audiohal.btcvsd_throttle_off",
	"vendor.audiohal.falcon_all_bt",
	"vendor.audiohal.filedelaytime",
	"vendor.audiohal.is_falcon_i2s",
	"vendor.audiohal.modem_1.epof",
	"vendor.audiohal.modem_1.headversion",
	"vendor.audiohal.modem_1.status",
	"vendor.audiohal.modem_1.version",
	"vendor.audiohal.phonecall.record.dl.position",
	"vendor.audiohal.recovery.dl_mute_on",
	"vendor.audiohal.recovery.dynamic_dl_mute_on",
	"vendor.audiohal.recovery.mic_mute_on",
	"vendor.audiohal.recovery.phone1.md",
	"vendor.audiohal.recovery.phone2.md",
	"vendor.audiohal.recovery.phone_id",
	"vendor.audiohal.recovery.ul_mute_on",
	"vendor.audiohal.resource.extdac.support",
	"vendor.audiohal.speech.init_custparam",
	"vendor.audiohal.speech.log.mask",
	"vendor.audiohal.speech.shm_init",
	"vendor.audiohal.speech.shm_usip",
	"vendor.audiohal.speech.shm_widx",
	"vendor.audiohal.telephonytx.type",
	"vendor.audiohal.timeString",
	"vendor.audiohal.wait.ack.msgid",
};

// name in CONTAINER_DIR -> what PUBLIC_DIR gets under the same name
static const struct {
	const char *name;
	const char *source;
} SHARED[] = {
	{PROPERTY_SOCKET, LISTENER},
	{"logdw", CONTAINER_DIR "/logdw"},
	{"cutback", CONTAINER_DIR "/cutback"},
};
#define N_SHARED (sizeof SHARED / sizeof *SHARED)

typedef struct {
	int fd;
	uid_t uid;
} Caller;

typedef struct {
	uint32_t command;
	uint32_t name_length;
	uint32_t value_length;
	char name[MAX_NAME + 1];
	char value[MAX_VALUE + 1];
} Request;

static atomic_int others;
static atomic_int refusals;

static int64_t now_ms(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

// Until the deadline, however slowly the bytes come
static bool wait_for(int fd, short events, int64_t deadline)
{
	for (;;) {
		struct pollfd p = {.fd = fd, .events = events};
		int64_t left = deadline - now_ms();
		int n;

		if (left <= 0)
			return false;
		n = poll(&p, 1, (int)left);
		if (n > 0)
			return true;
		if (n == 0 || errno != EINTR)
			return false;
	}
}

static bool receive(int fd, void *data, size_t length, int64_t deadline)
{
	char *p = data;

	while (length) {
		ssize_t n;

		if (!wait_for(fd, POLLIN, deadline))
			return false;
		n = recv(fd, p, length, MSG_DONTWAIT);
		if (n < 0 && (errno == EINTR || errno == EAGAIN))
			continue;
		if (n <= 0)
			return false;
		p += n;
		length -= (size_t)n;
	}
	return true;
}

static bool send_all(int fd, const void *data, size_t length, int64_t deadline)
{
	const char *p = data;

	while (length) {
		ssize_t n;

		if (!wait_for(fd, POLLOUT, deadline))
			return false;
		n = send(fd, p, length, MSG_NOSIGNAL | MSG_DONTWAIT);
		if (n < 0 && (errno == EINTR || errno == EAGAIN))
			continue;
		if (n <= 0)
			return false;
		p += n;
		length -= (size_t)n;
	}
	return true;
}

static bool receive_string(int fd, char *text, uint32_t *length, uint32_t max, int64_t deadline)
{
	if (!receive(fd, length, sizeof *length, deadline) || *length > max)
		return false;
	return receive(fd, text, *length, deadline);
}

// 0, or the code the caller gets
static int32_t read_request(int fd, Request *r, int64_t deadline)
{
	if (!receive(fd, &r->command, sizeof r->command, deadline))
		return PROP_ERROR_READ_DATA;
	switch (r->command) {
	case PROP_MSG_SETPROP: {
		char fields[V1_NAME + V1_VALUE];

		if (!receive(fd, fields, sizeof fields, deadline))
			return PROP_ERROR_READ_DATA;
		// As Android's init: the last byte of each field ends it
		r->name_length = (uint32_t)strnlen(fields, V1_NAME - 1);
		r->value_length = (uint32_t)strnlen(fields + V1_NAME, V1_VALUE - 1);
		memcpy(r->name, fields, r->name_length);
		memcpy(r->value, fields + V1_NAME, r->value_length);
		break;
	}
	case PROP_MSG_SETPROP2:
		if (!receive_string(fd, r->name, &r->name_length, MAX_NAME, deadline) ||
		    !receive_string(fd, r->value, &r->value_length, MAX_VALUE, deadline))
			return PROP_ERROR_READ_DATA;
		break;
	default:
		return PROP_ERROR_INVALID_CMD;
	}
	r->name[r->name_length] = r->value[r->value_length] = '\0';
	// What is compared here has to be what Android's init gets
	return strlen(r->name) == r->name_length ? PROP_SUCCESS : PROP_ERROR_READ_DATA;
}

static bool may_set(uid_t uid, const char *name)
{
	if (uid == 0)
		return true;
	for (size_t i = 0; i < sizeof AUDIO_PROPERTIES / sizeof *AUDIO_PROPERTIES; i++)
		if (!strcmp(name, AUDIO_PROPERTIES[i]))
			return true;
	return false;
}

static void log_refusal(uid_t uid, char *name)
{
	int n = atomic_fetch_add(&refusals, 1);

	if (n >= MAX_REFUSALS_LOGGED) {
		// Never near the end of the counter's range
		atomic_store(&refusals, MAX_REFUSALS_LOGGED);
		return;
	}
	for (char *c = name; *c; c++)
		if (*c <= ' ' || *c > '~')
			*c = '?';
	fprintf(stderr, "Property %s refused to user %u%s\n", name, (unsigned)uid,
		n == MAX_REFUSALS_LOGGED - 1 ? " (no more of these are logged)" : "");
}

static int connect_container(int64_t deadline)
{
	struct sockaddr_un address = {.sun_family = AF_UNIX, .sun_path = CONTAINER_DIR "/" PROPERTY_SOCKET};

	for (int attempt = 0;; attempt++) {
		int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
		int error;

		if (fd < 0)
			return -1;
		if (connect(fd, (struct sockaddr *)&address, sizeof address) == 0)
			return fd;
		error = errno;
		close(fd);
		// The socket is there a moment before init listens on it
		if (error != ECONNREFUSED || attempt == 10 || now_ms() > deadline)
			return -1;
		usleep(50000);
	}
}

// Sends the request to Android's init, written anew from what was read
static int32_t relay(const Request *r)
{
	int64_t deadline = now_ms() + ANSWER_MS;
	uint32_t command = PROP_MSG_SETPROP2;
	int32_t answer = PROP_ERROR_SET_FAILED;
	int fd = connect_container(deadline);

	if (fd < 0)
		return answer;
	if (!send_all(fd, &command, sizeof command, deadline) ||
	    !send_all(fd, &r->name_length, sizeof r->name_length, deadline) ||
	    !send_all(fd, r->name, r->name_length, deadline) ||
	    !send_all(fd, &r->value_length, sizeof r->value_length, deadline) ||
	    !send_all(fd, r->value, r->value_length, deadline) || !receive(fd, &answer, sizeof answer, deadline))
		answer = PROP_ERROR_SET_FAILED;
	close(fd);
	return answer;
}

static void *serve(void *data)
{
	Caller *caller = data;
	Request *r = calloc(1, sizeof *r);

	if (r) {
		int32_t answer = read_request(caller->fd, r, now_ms() + REQUEST_MS);

		if (answer == PROP_SUCCESS) {
			if (may_set(caller->uid, r->name)) {
				answer = relay(r);
			} else {
				answer = PROP_ERROR_PERMISSION_DENIED;
				log_refusal(caller->uid, r->name);
			}
		}
		if (r->command != PROP_MSG_SETPROP)
			send_all(caller->fd, &answer, sizeof answer, now_ms() + REQUEST_MS);
	}
	free(r);
	close(caller->fd);
	if (caller->uid)
		atomic_fetch_sub(&others, 1);
	free(caller);
	return NULL;
}

static void accept_caller(int listener, const pthread_attr_t *attributes)
{
	struct ucred peer;
	socklen_t length = sizeof peer;
	pthread_t thread;
	Caller *caller;
	int fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC);

	if (fd < 0) {
		// Out of files or memory: the connection stays in the queue, the loop must not spin
		if (errno != EAGAIN && errno != ECONNABORTED && errno != EINTR)
			usleep(100000);
		return;
	}
	if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &length)) {
		close(fd);
		return;
	}
	if (peer.uid && atomic_fetch_add(&others, 1) >= MAX_OTHERS) {
		atomic_fetch_sub(&others, 1);
		close(fd);
		return;
	}
	caller = malloc(sizeof *caller);
	if (caller) {
		*caller = (Caller){.fd = fd, .uid = peer.uid};
		if (pthread_create(&thread, attributes, serve, caller) == 0)
			return;
		free(caller);
	}
	if (peer.uid)
		atomic_fetch_sub(&others, 1);
	close(fd);
}

static void fail(const char *what)
{
	fprintf(stderr, "%s: %s\n", what, strerror(errno));
	exit(1);
}

static int open_listener(void)
{
	struct sockaddr_un address = {.sun_family = AF_UNIX, .sun_path = LISTENER};
	int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);

	if (fd < 0)
		fail("socket");
	if (unlink(LISTENER) && errno != ENOENT)
		fail(LISTENER);
	if (bind(fd, (struct sockaddr *)&address, sizeof address) || chmod(LISTENER, 0666) || listen(fd, SOMAXCONN))
		fail(LISTENER);
	return fd;
}

// The name of PUBLIC_DIR as the container has it now: gone, or a link to the source
static void publish(size_t i)
{
	char container[PATH_MAX], public[PATH_MAX];
	struct stat st;

	snprintf(container, sizeof container, "%s/%s", CONTAINER_DIR, SHARED[i].name);
	snprintf(public, sizeof public, "%s/%s", PUBLIC_DIR, SHARED[i].name);
	if (unlink(public) && errno != ENOENT)
		fprintf(stderr, "%s: %s\n", public, strerror(errno));
	if (lstat(container, &st) || !S_ISSOCK(st.st_mode))
		return;
	// ENOENT: the container took it away in between; its next one comes with an event of its own
	if (link(SHARED[i].source, public) && errno != ENOENT)
		fprintf(stderr, "Cannot link %s: %s\n", public, strerror(errno));
}

static void on_container_sockets(int inotify)
{
	char buffer[16 * (sizeof(struct inotify_event) + NAME_MAX + 1)]
		__attribute__((aligned(__alignof__(struct inotify_event))));
	ssize_t n = read(inotify, buffer, sizeof buffer);

	for (char *p = buffer; n > 0 && p < buffer + n;) {
		const struct inotify_event *event = (const struct inotify_event *)p;

		// The directory itself is gone: nothing to serve any more, systemd starts anew
		if (event->mask & IN_IGNORED) {
			fputs(CONTAINER_DIR " is gone\n", stderr);
			exit(1);
		}
		for (size_t i = 0; i < N_SHARED; i++)
			if (event->mask & IN_Q_OVERFLOW || (event->len && !strcmp(event->name, SHARED[i].name)))
				publish(i);
		p += sizeof *event + event->len;
	}
}

static void notify_ready(void)
{
	const char *path = getenv("NOTIFY_SOCKET");
	struct sockaddr_un address = {.sun_family = AF_UNIX};
	size_t length = path ? strlen(path) : 0;
	int fd;

	if (!length || length >= sizeof address.sun_path)
		return;
	memcpy(address.sun_path, path, length);
	if (path[0] == '@')
		address.sun_path[0] = '\0';
	fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (fd < 0)
		return;
	if (sendto(fd, "READY=1", 7, MSG_NOSIGNAL, (struct sockaddr *)&address,
		   (socklen_t)(offsetof(struct sockaddr_un, sun_path) + length)) < 0)
		perror("NOTIFY_SOCKET");
	close(fd);
}

int main(void)
{
	pthread_attr_t attributes;
	int listener, inotify;

	signal(SIGPIPE, SIG_IGN);
	pthread_attr_init(&attributes);
	pthread_attr_setdetachstate(&attributes, PTHREAD_CREATE_DETACHED);
	pthread_attr_setstacksize(&attributes, 256 * 1024);
	listener = open_listener();
	inotify = inotify_init1(IN_CLOEXEC | IN_NONBLOCK);
	if (inotify < 0 || inotify_add_watch(inotify, CONTAINER_DIR, IN_CREATE | IN_MOVED_TO | IN_ONLYDIR) < 0)
		fail(CONTAINER_DIR);
	// After the watch, so that nothing is missed in between
	for (size_t i = 0; i < N_SHARED; i++)
		publish(i);
	notify_ready();
	for (;;) {
		struct pollfd p[] = {{.fd = inotify, .events = POLLIN}, {.fd = listener, .events = POLLIN}};

		if (poll(p, 2, -1) < 0) {
			if (errno == EINTR)
				continue;
			fail("poll");
		}
		if (p[0].revents)
			on_container_sockets(inotify);
		if (p[1].revents)
			accept_caller(listener, &attributes);
	}
}
