// plinius-backlight-wake [CONNECTOR [LED [AOD_LEVEL]]]: sets the backlight again whenever the display is
// switched on. LED names an LED (the Plinius's lcd-backlight) or, if there is no such LED, a
// backlight device (Qualcomm's panel0-backlight). On the Plinius the MediaTek panel driver leaves
// the backlight dark when the display comes back from power-off; under Android its lights HAL sets
// it again.
// No event reports the switch to user space: the compositor's output power control belongs to
// Phosh alone, Phosh does not publish it (PowerSaveMode only follows explicit requests), and the
// kernel sends no uevent. So this reads the DRM connector's dpms attribute four times a second
// (one open file, no processes) and, on the change from Off to On, sets the LED to its value minus
// one and back: the LED core skips writes of an unchanged value.
// A kernel module on MediaTek's display notifier would do this without polling (docs/HARDWARE.md).
// Since it knows the display state anyway, it also runs the programs in HOOK_DIR on each change,
// with the argument "on" or "off" (in name order, one after the other; they must be quick), and
// once at start with the current state. The device package uses this to power NFC with the display.
// While Phosh shows the always-on display ($XDG_RUNTIME_DIR/plinius-aod exists), the display counts
// as off: the panel dozes, and its CRTC comes on for a moment each minute for the clock. The panel
// also needs its backlight set again after that. An always-on display can be over in less than two
// polls (240 ms measured with quick presses of the power key), so inotify reports the flag.
// On the Plinius the panel dozes at a low level of its own. A panel whose driver knows no such mode
// (Edge 50 Neo) would show the clock at the screen's brightness: AOD_LEVEL is the LED's level for the
// always-on display there. The level from before comes back with its end.
// The display being on, it also keeps the screen colour the light sensor's firmware works with: see
// ALS_COLOR and ALS_FILE.
// The files in the runtime directories belong to the session's user, and any of the user's processes
// can put something else under their names: a FIFO, whose open would never return, or a FUSE mount,
// where every call reaching it waits for the user's own server. They are looked at in a thread of
// their own (see ask_user_files), so the loop that keeps the backlight goes on whatever they do, and
// only regular files of the directory's owner count. A watchdog (WatchdogSec= of the unit) restarts
// the service should the loop itself stop.
// SPDX-License-Identifier: MIT
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define HOOK_DIR "/usr/lib/plinius/display.d"
// Created by pocketarch-phosh while the always-on display is shown
#define USER_DIRS "/run/user/*"
#define AOD_FLAG_NAME "plinius-aod"
#define AOD_FLAG "/run/user/*/" AOD_FLAG_NAME
// Written by pocketarch-phoc: the colour shown over the light sensor, in the driver's format
#define ALS_FILE_NAME "plinius-als-color"
#define ALS_FILE "/run/user/*/" ALS_FILE_NAME

/*
 * The light sensor sits behind the panel. Its firmware subtracts the display's own light, from the
 * brightness and from the colour of the screen. Under Android system_server tells it the colour;
 * here nobody does, and the firmware then subtracts about as much as for a white screen. Measured
 * with a dark screen: 190 lux in the room read as 0 at 90 % brightness and as 77 at 60 %, so auto
 * brightness went up and down all the time with nothing changing in the room.
 * The right colour depends on what is shown over the sensor: pocketarch-phoc reads that part of the
 * screen and writes the colour to ALS_FILE in the session's runtime directory; with several
 * sessions the newest file counts. Without one (no session, a client's buffer scanned out
 * directly) a fixed value in between keeps the error small both ways.
 * The driver forgets the colour whenever the display goes off.
 */
#define ALS_COLOR_PATH "/sys/kernel/pix_manager/als_color"
// Exactly this, without a newline (with one the blue value is not taken); it also reads back like this
#define ALS_COLOR "A:255R:128G:128B:128"
#define ALS_COLOR_MAX sizeof("A:255R:255G:255B:255")

static char als_color[ALS_COLOR_MAX] = ALS_COLOR;
// What phoc writes is far shorter; a longer file is not one of its
#define ALS_FILE_MAX 64

#define INTERVAL_MS 250

/*
 * An incoming call ends the always-on display by switching the panel off, and it comes back about
 * 290 ms later (measured): too quick for the poll, and the screen then stays dark with a working
 * touch screen, which answered a call by accident. So the backlight is set once more this long after
 * an always-on display has ended, when the panel has settled either way.
 */
#define AOD_SETTLE_MS 500

static long long now_ms(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * 1000LL + ts.tv_nsec / 1000000;
}

static volatile sig_atomic_t stopping;

static void on_stop(int sig)
{
	(void)sig;
	stopping = 1;
}

static int read_text(int fd, char *buf, size_t len)
{
	ssize_t n = pread(fd, buf, len - 1, 0);
	if (n < 0)
		return -1;
	buf[n] = 0;
	buf[strcspn(buf, "\n")] = 0;
	return 0;
}

static int write_value(const char *path, int value)
{
	char buf[16];
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	if (fd < 0)
		return -1;
	int n = snprintf(buf, sizeof(buf), "%d\n", value);
	int r = write(fd, buf, n) == n ? 0 : -1;
	close(fd);
	return r;
}

// 0 if path (from a glob of /run/user/*/NAME) is a regular file of the owner of its directory, not
// a link: *st is then its status. Nothing else of a runtime directory counts, and only a regular file
// is ever opened.
static int user_file(const char *path, struct stat *st)
{
	char dir[256];
	const char *slash = strrchr(path, '/');
	struct stat dst;

	if (!slash || (size_t)(slash - path) >= sizeof(dir))
		return -1;
	memcpy(dir, path, slash - path);
	dir[slash - path] = 0;
	if (lstat(path, st) != 0 || !S_ISREG(st->st_mode) || stat(dir, &dst) != 0 ||
	    st->st_uid != dst.st_uid)
		return -1;
	return 0;
}

static int aod_shown(void)
{
	glob_t g;
	int shown = 0;

	if (glob(AOD_FLAG, GLOB_NOSORT, NULL, &g) == 0) {
		for (size_t i = 0; i < g.gl_pathc && !shown; i++) {
			struct stat st;
			shown = user_file(g.gl_pathv[i], &st) == 0;
		}
	}
	globfree(&g);
	return shown;
}

// Watches the runtime directories for the flag. They come and go with the sessions, and adding a
// watch that exists changes nothing, so this simply runs with each poll.
static void watch_flag_dirs(int inotify)
{
	glob_t g;

	if (inotify >= 0 && glob(USER_DIRS, GLOB_NOSORT, NULL, &g) == 0) {
		for (size_t i = 0; i < g.gl_pathc; i++)
			inotify_add_watch(inotify, g.gl_pathv[i],
					  IN_CREATE | IN_DELETE | IN_CLOSE_WRITE | IN_MOVED_TO | IN_ONLYDIR);
		globfree(&g);
	}
}

// Takes the events since the last call: 1 if an always-on display has ended. *als_changed becomes
// 1 if the colour file was written or removed.
static int read_events(int inotify, int *als_changed)
{
	char buf[4096] __attribute__((aligned(__alignof__(struct inotify_event))));
	int ended = 0;
	ssize_t n;

	while (inotify >= 0 && (n = read(inotify, buf, sizeof(buf))) > 0) {
		for (char *p = buf; p < buf + n;) {
			const struct inotify_event *event = (const struct inotify_event *)p;

			if (event->len && (event->mask & IN_DELETE) && strcmp(event->name, AOD_FLAG_NAME) == 0)
				ended = 1;
			if (event->len && (event->mask & (IN_DELETE | IN_CLOSE_WRITE | IN_MOVED_TO)) &&
			    strcmp(event->name, ALS_FILE_NAME) == 0)
				*als_changed = 1;
			p += sizeof(*event) + event->len;
		}
	}
	return ended;
}

// The colour if text is one in the driver's format, each value 0 to 255: written into out as the
// driver reads it back (no leading zeros, no newline). 0 if so, -1 if not.
static int parse_als_color(const char *text, char *out, size_t len)
{
	unsigned a, r, g, b;
	int end = -1;

	if (sscanf(text, "A:%3uR:%3uG:%3uB:%3u%n", &a, &r, &g, &b, &end) != 4 || text[end] ||
	    a > 255 || r > 255 || g > 255 || b > 255)
		return -1;
	snprintf(out, len, "A:%uR:%uG:%uB:%u", a, r, g, b);
	return 0;
}

// The colour from the newest ALS_FILE into out (ALS_COLOR_MAX bytes), ALS_COLOR without a valid one
static void load_als_color(char *out)
{
	char best[ALS_COLOR_MAX] = ALS_COLOR;
	struct timespec newest = {0, 0};
	glob_t g;

	if (glob(ALS_FILE, GLOB_NOSORT, NULL, &g) == 0) {
		for (size_t i = 0; i < g.gl_pathc; i++) {
			char text[ALS_FILE_MAX + 1], color[ALS_COLOR_MAX];
			struct stat lst, st;
			int fd;

			if (user_file(g.gl_pathv[i], &lst) != 0 || lst.st_size > ALS_FILE_MAX)
				continue;
			// Non-blocking: should a FIFO have taken the file's place since, open returns
			fd = open(g.gl_pathv[i], O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
			if (fd < 0)
				continue;
			if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_ino == lst.st_ino &&
			    st.st_dev == lst.st_dev &&
			    (st.st_mtim.tv_sec > newest.tv_sec ||
			     (st.st_mtim.tv_sec == newest.tv_sec && st.st_mtim.tv_nsec > newest.tv_nsec)) &&
			    read_text(fd, text, sizeof(text)) == 0 &&
			    parse_als_color(text, color, sizeof(color)) == 0) {
				memcpy(best, color, sizeof(best));
				newest = st.st_mtim;
			}
			close(fd);
		}
	}
	globfree(&g);
	memcpy(out, best, ALS_COLOR_MAX);
}

/*
 * The runtime directories are looked at by user_thread, one request after the other. The loop asks
 * and waits at most USER_WAIT_MS for the answer, a few microseconds normally; without one it goes on
 * with the last answer, and the thread's late answer counts at a later request.
 */
#define USER_WAIT_MS 100

static pthread_mutex_t user_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t user_cond;
static int user_inotify = -1;
static unsigned user_asked, user_answered;
static int user_als_asked;
static int user_aod;
static char user_als[ALS_COLOR_MAX] = ALS_COLOR;

static void *user_thread(void *arg)
{
	(void)arg;
	pthread_mutex_lock(&user_lock);
	for (;;) {
		while (user_answered == user_asked)
			pthread_cond_wait(&user_cond, &user_lock);
		unsigned asked = user_asked;
		int als = user_als_asked;
		char color[ALS_COLOR_MAX];

		user_als_asked = 0;
		pthread_mutex_unlock(&user_lock);
		watch_flag_dirs(user_inotify);
		int aod = aod_shown();
		if (als)
			load_als_color(color);
		pthread_mutex_lock(&user_lock);
		user_aod = aod;
		if (als)
			memcpy(user_als, color, sizeof(user_als));
		user_answered = asked;
		pthread_cond_broadcast(&user_cond);
	}
	return NULL;
}

// The thread, adding the runtime directories to inotify's watches with each request
static int user_thread_start(int inotify)
{
	pthread_condattr_t attr;
	pthread_t thread;

	pthread_condattr_init(&attr);
	pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
	pthread_cond_init(&user_cond, &attr);
	pthread_condattr_destroy(&attr);
	user_inotify = inotify;
	return pthread_create(&thread, NULL, user_thread, NULL);
}

// Whether an always-on display is shown; with als, the colour from ALS_FILE also taken into
// als_color. Both as the thread last answered.
static int ask_user_files(int als)
{
	static int warned;
	struct timespec until;
	int aod, answered = 1;

	clock_gettime(CLOCK_MONOTONIC, &until);
	until.tv_nsec += USER_WAIT_MS * 1000000L;
	until.tv_sec += until.tv_nsec / 1000000000L;
	until.tv_nsec %= 1000000000L;
	pthread_mutex_lock(&user_lock);
	user_asked++;
	user_als_asked |= als;
	pthread_cond_broadcast(&user_cond);
	while (user_answered != user_asked && answered)
		answered = pthread_cond_timedwait(&user_cond, &user_lock, &until) != ETIMEDOUT;
	aod = user_aod;
	memcpy(als_color, user_als, sizeof(als_color));
	pthread_mutex_unlock(&user_lock);
	if (!answered && !warned) {
		fprintf(stderr, "plinius-backlight-wake: a runtime directory does not answer, going on without it\n");
		warned = 1;
	}
	return aod;
}

// A message to systemd (sd_notify), if it listens: WATCHDOG_USEC tells how often it wants to hear
// "WATCHDOG=1". Sent at a third of that, so that the phone's PID 1 is not woken four times a second.
static void watchdog_ping(void)
{
	static long long every_ms = -1, last_ms;
	static struct sockaddr_un addr = {.sun_family = AF_UNIX};
	static socklen_t addr_len;
	static int fd = -1;
	static const char msg[] = "WATCHDOG=1";

	if (every_ms < 0) {
		const char *socket_path = getenv("NOTIFY_SOCKET");
		const char *usec = getenv("WATCHDOG_USEC");
		size_t len = socket_path ? strlen(socket_path) : 0;

		every_ms = 0;
		if (!usec || atoll(usec) <= 0 || len < 2 || len >= sizeof(addr.sun_path) ||
		    (socket_path[0] != '/' && socket_path[0] != '@'))
			return;
		memcpy(addr.sun_path, socket_path, len);
		// An abstract socket's name starts with a zero byte
		if (addr.sun_path[0] == '@')
			addr.sun_path[0] = 0;
		addr_len = offsetof(struct sockaddr_un, sun_path) + len;
		fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
		if (fd >= 0)
			every_ms = atoll(usec) / 3000;
	}
	if (every_ms <= 0 || (last_ms && now_ms() - last_ms < every_ms))
		return;
	last_ms = now_ms();
	sendto(fd, msg, sizeof(msg) - 1, MSG_NOSIGNAL, (struct sockaddr *)&addr, addr_len);
}

// Sets the colour if it isn't there; a device without the driver has nothing to do here
static void keep_als_color(void)
{
	static int fd = -1;
	static int warned;
	char color[64];

	if (fd < 0)
		fd = open(ALS_COLOR_PATH, O_RDWR | O_CLOEXEC);
	if (fd < 0 || read_text(fd, color, sizeof(color)) < 0 || strcmp(color, als_color) == 0)
		return;
	if (pwrite(fd, als_color, strlen(als_color), 0) < 0 && !warned) {
		perror("plinius-backlight-wake: " ALS_COLOR_PATH);
		warned = 1;
	}
}

/*
 * The LED's level while an always-on display is shown (AOD_LEVEL). The panel only takes a level with
 * its CRTC on: that is so for a second after the flag appears. The level from before comes back at the
 * end, or the one the shell set meanwhile; one it set after the end stays.
 */
static void keep_aod_level(int fd, const char *path, int level, int aod, int lit)
{
	static int before;
	char value[32];
	int v;

	if (level <= 0 || (aod ? !lit : !before) || read_text(fd, value, sizeof(value)) < 0)
		return;
	v = atoi(value);
	if (aod) {
		// 0 means dark on purpose
		if (v > 0 && v != level && write_value(path, level) == 0)
			before = v;
		return;
	}
	if (v == level)
		write_value(path, before);
	before = 0;
}

static void run_hooks(int on)
{
	struct dirent **names;
	int n = scandir(HOOK_DIR, &names, NULL, alphasort);
	for (int i = 0; i < n; i++) {
		char path[512];
		struct stat st;
		snprintf(path, sizeof(path), "%s/%s", HOOK_DIR, names[i]->d_name);
		if (stat(path, &st) == 0 && S_ISREG(st.st_mode) && access(path, X_OK) == 0) {
			pid_t pid = fork();
			if (pid == 0) {
				execl(path, path, on ? "on" : "off", (char *)NULL);
				_exit(127);
			}
			if (pid > 0)
				waitpid(pid, NULL, 0);
			// A hook may take a while (D-Bus): the watchdog bounds each one, not all together
			watchdog_ping();
		}
		free(names[i]);
	}
	if (n >= 0)
		free(names);
}

int main(int argc, char **argv)
{
	const char *connector = argc > 1 ? argv[1] : "card0-DSI-1";
	const char *led = argc > 2 ? argv[2] : "lcd-backlight";
	int aod_level = argc > 3 ? atoi(argv[3]) : 0;
	char dpms_path[256], brightness_path[256], state[32], value[32];
	snprintf(dpms_path, sizeof(dpms_path), "/sys/class/drm/%s/dpms", connector);
	snprintf(brightness_path, sizeof(brightness_path), "/sys/class/leds/%s/brightness", led);
	if (access(brightness_path, F_OK) != 0)
		snprintf(brightness_path, sizeof(brightness_path), "/sys/class/backlight/%s/brightness", led);

	int dpms = open(dpms_path, O_RDONLY | O_CLOEXEC);
	int brightness = open(brightness_path, O_RDONLY | O_CLOEXEC);
	if (dpms < 0 || brightness < 0) {
		fprintf(stderr, "plinius-backlight-wake: %s or %s missing\n", dpms_path, brightness_path);
		return 1;
	}
	// Without inotify this still polls: poll() skips a negative fd
	int inotify = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
	if (user_thread_start(inotify) != 0) {
		fprintf(stderr, "plinius-backlight-wake: no thread for the runtime directories\n");
		return 1;
	}
	int aod = ask_user_files(1);
	int was_on = read_text(dpms, state, sizeof(state)) == 0 && strcmp(state, "On") == 0 && !aod;
	run_hooks(was_on);
	struct pollfd pfd = {.fd = inotify, .events = POLLIN};
	int ended = 0;
	long long settle_at = 0;
	// Stopped during an always-on display, it leaves the screen's own level behind
	if (aod_level > 0) {
		signal(SIGTERM, on_stop);
		signal(SIGINT, on_stop);
	}
	while (!stopping) {
		int als_changed = 0;

		watchdog_ping();
		poll(&pfd, 1, INTERVAL_MS);
		if (read_events(inotify, &als_changed)) {
			ended = 1;
			settle_at = now_ms() + AOD_SETTLE_MS;
		}
		aod = ask_user_files(als_changed);
		if (read_text(dpms, state, sizeof(state)) < 0)
			continue;
		int lit = strcmp(state, "On") == 0;
		int on = lit && !aod;
		keep_aod_level(brightness, brightness_path, aod_level, aod, lit);
		int settled = settle_at && now_ms() >= settle_at;
		if (on && (!was_on || ended || settled) && read_text(brightness, value, sizeof(value)) == 0) {
			int v = 0;
			sscanf(value, "%d", &v);
			// 0 means dark on purpose
			if (v > 0 && (write_value(brightness_path, v - 1) < 0 || write_value(brightness_path, v) < 0))
				perror("plinius-backlight-wake: brightness");
		}
		if (on) {
			ended = 0;
			if (settled)
				settle_at = 0;
			keep_als_color();
		}
		if (on != was_on)
			run_hooks(on);
		was_on = on;
	}
	keep_aod_level(brightness, brightness_path, aod_level, 0, 0);
	return 0;
}
