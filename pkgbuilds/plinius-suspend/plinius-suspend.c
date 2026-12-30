// plinius-suspend: puts the phone to sleep whenever the display is off, as Android does and UT's
// repowerd. The kernel only suspends with s2idle here, and logind would pause the seat around it
// and wait for delay inhibitors; like repowerd this writes to /sys/power directly instead, with
// the wakeup_count handshake so that no wakeup event in between is lost (docs/STANDBY.md).
//
// Loop: display off (signal display_status_ind of plinius-mce, com.nokia.mce) → wait OFF_DELAY →
// check that the display is really off, no USB host is connected (its wakeup source would block
// anyway) and no logind "sleep" block inhibitor is held (a call, music, systemd-inhibit) → read
// /sys/power/wakeup_count, write it back, write "mem" to /sys/power/state. That blocks until the
// next wake-up. Then stay awake AWAKE_DELAY so that whatever woke the phone can be handled (an
// incoming call turns the display on), log the wake-up reason and go to sleep again.
//
// The kernel holds the suspend back while a wakeup source is active: the drivers' own (modem,
// Wi-Fi, the display's CRTC), and the ones user space takes through /sys/power/wake_lock.
// Never suspend with the display on: that hangs the display driver (mtk_drm_sys_suspend).
//
// Whatever keeps the phone awake for longer than LOG_AFTER_MS while the display is off is named
// in the journal: a sleep inhibitor (who and why), a USB host, the connector still on, or the
// active wakeup sources when the kernel refuses or holds back the suspend. A night that sleeps
// less than it should can then be told from the log alone.
//
// Android (Waydroid) is frozen while nobody uses it. An alarm of its own that falls due then stays
// unread, and with it stays the wakeup source of the epoll that waits for it ("[timerfd]"): the
// kernel would hold the suspend back until the next thaw, a whole night. Android cannot go without
// the right to do so (its init does not start the audio services then). So when such sources are
// all that is active, the handshake, which waits for them, is left out and "mem" written at once;
// a wakeup interrupt still ends the suspend.
//
// Always-on display: while Phosh shows it ($XDG_RUNTIME_DIR/plinius-aod exists), the panel keeps
// the picture with the CRTC off, so suspending is fine; an alarm wakes the phone at each full
// minute so that Phosh can draw the new time (the CRTC comes on for a moment for that). No attempt
// is made around the full minute: awake for another reason, Phosh draws at that very moment, and
// the CRTC coming on after the last look at the connector hangs the display driver's suspend.
// Without the handshake (see above) nothing else would end such a suspend.
//
// Alarms: plinius-alarm-wake (gnome-clocks-plinius) writes $XDG_RUNTIME_DIR/plinius-alarms, a
// line "START END" (seconds since the epoch) per active alarm of GNOME Clocks. An alarm timer
// wakes the phone ALARM_WAKE_BEFORE_S before the next START, and from then until END (or until
// the line changes: stopped, snoozed) it does not suspend, so that Clocks rings in full. The
// file is the user's: it is read only as a regular file of the owner of its /run/user/<uid>
// directory, without following a link or waiting (a FIFO), and only up to ALARMS_MAX bytes.
//
// Time sync: the kernel fires every TFD_TIMER_CANCEL_ON_SET timer at each resume, which
// systemd-timesyncd takes for a clock jump, so it asks its server at every wake-up, hundreds of
// times a night (docs/STANDBY.md). It is stopped before the first suspend of a dark phase and
// started again with the display, unless automatic time is off (the unit is not enabled then).
//
// Usage: plinius-suspend [--off-delay=SECONDS] [--awake-delay=SECONDS]
// SPDX-License-Identifier: MIT
#include <errno.h>
#include <fcntl.h>
#include <gio/gio.h>
#include <glob.h>
#include <pthread.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/timerfd.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define DPMS_FILE "/sys/class/drm/card0-DSI-1/dpms"
#define UDC_DIR "/sys/class/udc"
#define WAKEUP_COUNT "/sys/power/wakeup_count"
#define POWER_STATE "/sys/power/state"
#define RESUME_REASON "/sys/kernel/wakeup_reasons/last_resume_reason"
// One directory per wakeup source; active_time_ms is not 0 while it is active
#define WAKEUP_CLASS "/sys/class/wakeup"
// "frozen 1" while Waydroid has its container frozen
#define ANDROID_CGROUP "/sys/fs/cgroup/lxc.payload.waydroid*/cgroup.events"
// The name of the wakeup source of a timer in an epoll with EPOLLWAKEUP
#define TIMER_SOURCE "[timerfd]"
// A process that runs reads its timer within milliseconds; active for longer, it is a frozen one's
#define ANDROID_STALE_MS 2000
// Created by phosh-plinius while the always-on display is shown
#define AOD_FLAG "/run/user/*/plinius-aod"
// Wake this long after the full minute: the clock has changed by then
#define AOD_WAKE_AFTER_MINUTE_MS 300
// While it is shown, no attempt from this long before the full minute (the kernel refuses to
// suspend less than 2 s before an alarm anyway) until this long after it: Phosh draws the new
// time, and phoc switches the CRTC off again about 1.1 s later
#define AOD_QUIET_BEFORE_MS 2000
#define AOD_QUIET_AFTER_MS 1500
// Written by plinius-alarm-wake: "START END" per active alarm of GNOME Clocks
#define ALARMS_FILE "/run/user/*/plinius-alarms"
// Far more than the lines of every alarm Clocks can have (about 22 bytes each)
#define ALARMS_MAX 4096
// Wake this long before an alarm rings: Clocks looks at the wall clock each second, and the
// phone stays awake from then on
#define ALARM_WAKE_BEFORE_S 20

#define MCE_SERVICE "com.nokia.mce"
#define MCE_REQUEST_PATH "/com/nokia/mce/request"
#define MCE_REQUEST_IF "com.nokia.mce.request"
#define MCE_SIGNAL_PATH "/com/nokia/mce/signal"
#define MCE_SIGNAL_IF "com.nokia.mce.signal"

#define LOGIND_SERVICE "org.freedesktop.login1"
#define LOGIND_PATH "/org/freedesktop/login1"
#define LOGIND_IF "org.freedesktop.login1.Manager"

#define SYSTEMD_SERVICE "org.freedesktop.systemd1"
#define SYSTEMD_PATH "/org/freedesktop/systemd1"
#define SYSTEMD_IF "org.freedesktop.systemd1.Manager"
#define TIMESYNC_UNIT "systemd-timesyncd.service"

// Retry delays after a refused suspend (a wakeup source was active): doubles up to the maximum
#define RETRY_MIN_MS 1000
#define RETRY_MAX_MS 10000
// While a sleep inhibitor is held or a USB host is connected, look again this often
#define BLOCKED_POLL_MS 10000
// While the wakeup_count read blocks, look this often whether only the frozen Android is left
#define ANDROID_POLL_MS 10000
// What holds the suspend back is logged once it has done so this long
#define LOG_AFTER_MS 30000
// Refused attempts in a row (at the back-off delays about this many seconds) before the active
// wakeup sources are logged
#define REFUSALS_LOGGED 6

// Outcome of one attempt in the worker thread
typedef enum {
	ATTEMPT_SLEPT,		// suspended and woke up again
	ATTEMPT_REFUSED,	// a wakeup event came in between (EBUSY or count changed)
	ATTEMPT_CANCELLED,	// the display came on meanwhile
	ATTEMPT_FAILED,		// unexpected error
} Attempt;

typedef struct {
	Attempt result;
	int error;		// errno for ATTEMPT_FAILED
	double slept;		// seconds in suspend (boot time minus monotonic time)
	gboolean past_android;	// without the handshake, past the frozen Android's sources
} AttemptResult;

// Why no attempt is made, while it lasts
typedef struct {
	char *reason;		// NULL: nothing blocks
	gint64 since;		// monotonic time in µs
	gboolean logged;
} Blocker;

static struct {
	GDBusConnection *bus;
	unsigned off_delay_ms;
	unsigned awake_delay_ms;
	gboolean display_off;
	gint cancel;		// atomic: the display came on while the worker runs
	gboolean busy;		// a worker thread is running
	unsigned timer;		// pending attempt
	unsigned retry_ms;
	// Statistics of the current display-off period, logged when the display comes on
	unsigned suspends;
	double slept;
	gint64 off_since;	// monotonic time in µs
	gboolean timesync_stopped;	// stopped by this service, to be started with the display
	unsigned log_after_ms;
	Blocker blocker;
	unsigned refusals;	// in a row
	gint reading;		// atomic: the worker waits in the wakeup_count read
	unsigned slow_watch;	// logs the wakeup sources when that read takes long
	pthread_t worker;	// the thread in that read, set before reading
	unsigned android_poll_ms;
	unsigned android_watch;	// ends that read once only the frozen Android is left
	gboolean android_logged;	// once per display-off period
} st;

static gboolean read_line(const char *path, char *buf, size_t size)
{
	g_autofree char *text = NULL;
	if (!g_file_get_contents(path, &text, NULL, NULL))
		return FALSE;
	g_strlcpy(buf, g_strstrip(text), size);
	return TRUE;
}

// The DRM connector, not the remembered signal: the last word before writing "mem"
static gboolean display_is_off(void)
{
	char state[16];
	return read_line(DPMS_FILE, state, sizeof(state)) && strcmp(state, "Off") == 0;
}

// A USB host (the PC) is connected: the gadget's wakeup source keeps the phone awake anyway, and
// wakeup_count would block for as long as the cable is in
static gboolean usb_host_connected(void)
{
	g_autoptr(GDir) dir = g_dir_open(UDC_DIR, 0, NULL);
	const char *name;
	while (dir && (name = g_dir_read_name(dir))) {
		g_autofree char *path = g_build_filename(UDC_DIR, name, "state", NULL);
		char state[32];
		if (read_line(path, state, sizeof(state)) && strcmp(state, "configured") == 0)
			return TRUE;
	}
	return FALSE;
}

// A logind block inhibitor for "sleep" (BlockInhibited is e.g. "shutdown:sleep:idle"). Asked at
// each attempt: logind does not signal changes of it. Without an answer suspending is allowed.
static gboolean sleep_inhibited(void)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_sync(st.bus, LOGIND_SERVICE, LOGIND_PATH,
		"org.freedesktop.DBus.Properties", "Get", g_variant_new("(ss)", LOGIND_IF, "BlockInhibited"),
		G_VARIANT_TYPE("(v)"), G_DBUS_CALL_FLAGS_NONE, 2000, NULL, &error);
	if (!reply) {
		g_warning("logind BlockInhibited: %s", error->message);
		return FALSE;
	}
	g_autoptr(GVariant) value = NULL;
	g_variant_get(reply, "(v)", &value);
	g_auto(GStrv) what = g_strsplit(g_variant_get_string(value, NULL), ":", -1);
	return g_strv_contains((const char *const *)what, "sleep");
}

// Who holds the sleep block, e.g. "gnome-calls (Call in progress, pid 812)"
static char *sleep_inhibitors(void)
{
	g_autoptr(GVariant) reply = g_dbus_connection_call_sync(st.bus, LOGIND_SERVICE, LOGIND_PATH, LOGIND_IF,
		"ListInhibitors", NULL, G_VARIANT_TYPE("(a(ssssuu))"), G_DBUS_CALL_FLAGS_NONE, 2000, NULL, NULL);
	g_autoptr(GString) names = g_string_new(NULL);
	if (reply) {
		g_autoptr(GVariantIter) iter = NULL;
		const char *what, *who, *why, *mode;
		guint32 uid, pid;
		g_variant_get(reply, "(a(ssssuu))", &iter);
		while (g_variant_iter_next(iter, "(&s&s&s&suu)", &what, &who, &why, &mode, &uid, &pid)) {
			g_auto(GStrv) kinds = g_strsplit(what, ":", -1);
			if (strcmp(mode, "block") || !g_strv_contains((const char *const *)kinds, "sleep"))
				continue;
			g_string_append_printf(names, "%s%s (%s, pid %u)", names->len ? ", " : "", who, why, pid);
		}
	}
	return g_strdup_printf("sleep inhibitor %s", names->len ? names->str : "(unnamed)");
}

// The active wakeup sources with how long each has been active, e.g. "bt_drv_io (812 s)"
static char *active_wakeup_sources(void)
{
	g_autoptr(GDir) dir = g_dir_open(WAKEUP_CLASS, 0, NULL);
	g_autoptr(GString) names = g_string_new(NULL);
	const char *entry;
	while (dir && (entry = g_dir_read_name(dir))) {
		g_autofree char *time_path = g_build_filename(WAKEUP_CLASS, entry, "active_time_ms", NULL);
		g_autofree char *name_path = g_build_filename(WAKEUP_CLASS, entry, "name", NULL);
		char ms[32], name[64];
		if (!read_line(time_path, ms, sizeof(ms)) || g_ascii_strtoull(ms, NULL, 10) == 0)
			continue;
		if (!read_line(name_path, name, sizeof(name)))
			g_strlcpy(name, entry, sizeof(name));
		g_string_append_printf(names, "%s%s (%.0f s)", names->len ? ", " : "", name,
				       g_ascii_strtoull(ms, NULL, 10) / 1000.0);
	}
	return g_strdup(names->len ? names->str : "none");
}

static gboolean android_frozen(void)
{
	glob_t g;
	gboolean frozen = FALSE;
	int found = glob(ANDROID_CGROUP, GLOB_NOSORT, NULL, &g);
	for (size_t i = 0; found == 0 && i < g.gl_pathc && !frozen; i++) {
		char events[128];
		frozen = read_line(g.gl_pathv[i], events, sizeof(events)) && strstr(events, "frozen 1");
	}
	globfree(&g);
	return frozen;
}

// Android is frozen and timers nobody reads are all that keeps the phone awake
static gboolean only_android_awake(void)
{
	if (!android_frozen())
		return FALSE;
	g_autoptr(GDir) dir = g_dir_open(WAKEUP_CLASS, 0, NULL);
	const char *entry;
	gboolean stale = FALSE;
	while (dir && (entry = g_dir_read_name(dir))) {
		g_autofree char *time_path = g_build_filename(WAKEUP_CLASS, entry, "active_time_ms", NULL);
		g_autofree char *name_path = g_build_filename(WAKEUP_CLASS, entry, "name", NULL);
		char ms[32], name[64];
		guint64 active;
		if (!read_line(time_path, ms, sizeof(ms)) || (active = g_ascii_strtoull(ms, NULL, 10)) == 0)
			continue;
		if (active < ANDROID_STALE_MS || !read_line(name_path, name, sizeof(name)) || strcmp(name, TIMER_SOURCE))
			return FALSE;
		stale = TRUE;
	}
	return stale;
}

// Remember what blocks now (takes the string; NULL: nothing). Logged once it has lasted
// log_after_ms, and its end only when its start was logged.
static void set_blocker(char *reason)
{
	gint64 now = g_get_monotonic_time();
	if (g_strcmp0(reason, st.blocker.reason) != 0) {
		if (st.blocker.logged)
			g_message("%s no longer blocks, after %.0f s", st.blocker.reason,
				  (now - st.blocker.since) / 1e6);
		g_free(st.blocker.reason);
		st.blocker.reason = reason;
		st.blocker.since = now;
		st.blocker.logged = FALSE;
	} else {
		g_free(reason);
	}
	if (st.blocker.reason && !st.blocker.logged && now - st.blocker.since >= st.log_after_ms * (gint64)1000) {
		st.blocker.logged = TRUE;
		g_message("not suspending for %.0f s: %s", (now - st.blocker.since) / 1e6, st.blocker.reason);
	}
}

// Automatic time is on: timedated enables the unit for it and disables it otherwise
static gboolean timesync_enabled(void)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_sync(st.bus, SYSTEMD_SERVICE, SYSTEMD_PATH, SYSTEMD_IF,
		"GetUnitFileState", g_variant_new("(s)", TIMESYNC_UNIT), G_VARIANT_TYPE("(s)"),
		G_DBUS_CALL_FLAGS_NONE, 2000, NULL, &error);
	if (!reply) {
		g_warning("%s state: %s", TIMESYNC_UNIT, error->message);
		return FALSE;
	}
	const char *state;
	g_variant_get(reply, "(&s)", &state);
	return strcmp(state, "enabled") == 0;
}

static void on_timesync_done(GObject *bus, GAsyncResult *result, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = g_dbus_connection_call_finish(G_DBUS_CONNECTION(bus), result, &error);
	if (!reply)
		g_warning("%s %s: %s", (const char *)data, TIMESYNC_UNIT, error->message);
}

// Asynchronous: a suspend that overtakes the job only means one more request to the time server
static void timesync_call(const char *method)
{
	g_dbus_connection_call(st.bus, SYSTEMD_SERVICE, SYSTEMD_PATH, SYSTEMD_IF, method,
			       g_variant_new("(ss)", TIMESYNC_UNIT, "replace"), G_VARIANT_TYPE("(o)"),
			       G_DBUS_CALL_FLAGS_NONE, 5000, NULL, on_timesync_done, (gpointer)method);
}

static void timesync_stop(void)
{
	if (st.timesync_stopped || !timesync_enabled())
		return;
	st.timesync_stopped = TRUE;
	timesync_call("StopUnit");
}

static void timesync_start(void)
{
	if (!st.timesync_stopped)
		return;
	st.timesync_stopped = FALSE;
	if (timesync_enabled())
		timesync_call("StartUnit");
}

// A user's alarms file as text, NULL when it is not a regular file of the owner of its directory
// (a link, a FIFO, another user's file) or larger than ALARMS_MAX. Read as root from a directory
// the user writes to: never follow a link (to /dev/zero, to a huge file), never block.
static char *read_alarms(const char *path)
{
	g_autofree char *dir = g_path_get_dirname(path);
	struct stat ds, fs;
	char *text = NULL;
	size_t len = 0;

	if (lstat(dir, &ds) < 0 || !S_ISDIR(ds.st_mode))
		return NULL;
	int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
	if (fd < 0)
		return NULL;
	if (fstat(fd, &fs) == 0 && S_ISREG(fs.st_mode) && fs.st_uid == ds.st_uid && fs.st_size <= ALARMS_MAX) {
		text = g_malloc(ALARMS_MAX + 1);
		ssize_t n;
		while (len < ALARMS_MAX && (n = read(fd, text + len, ALARMS_MAX - len)) != 0) {
			if (n < 0 && errno == EINTR)
				continue;
			if (n < 0) {
				g_clear_pointer(&text, g_free);
				break;
			}
			len += n;
		}
		if (text)
			text[len] = '\0';
	}
	close(fd);
	return text;
}

// The users' alarms at the wall clock time now (seconds): *next the earliest wake-up still
// ahead (START minus ALARM_WAKE_BEFORE_S, 0: none), and the return value the END of an alarm
// ringing now or about to (0: none)
static gint64 alarms_at(gint64 now, gint64 *next)
{
	glob_t g;
	gint64 ringing = 0;
	*next = 0;
	int found = glob(ALARMS_FILE, GLOB_NOSORT, NULL, &g);
	for (size_t i = 0; found == 0 && i < g.gl_pathc; i++) {
		g_autofree char *text = read_alarms(g.gl_pathv[i]);
		if (!text)
			continue;
		g_auto(GStrv) lines = g_strsplit(text, "\n", -1);
		for (char **l = lines; *l; l++) {
			char *rest;
			gint64 start = g_ascii_strtoll(*l, &rest, 10), wake = start - ALARM_WAKE_BEFORE_S;
			gint64 end = g_ascii_strtoll(rest, NULL, 10);
			if (start <= 0 || end < start)
				continue;
			if (wake <= now && now <= end)
				ringing = MAX(ringing, end);
			else if (wake > now && (!*next || wake < *next))
				*next = wake;
		}
	}
	globfree(&g);
	return ringing;
}

static gboolean aod_shown(void)
{
	glob_t g;
	gboolean shown = glob(AOD_FLAG, GLOB_NOSORT, NULL, &g) == 0 && g.gl_pathc > 0;
	globfree(&g);
	return shown;
}

// How long to wait until the always-on display has drawn the full minute that is near; 0: no need
static unsigned aod_minute_wait_ms(void)
{
	unsigned ms = g_get_real_time() / 1000 % 60000;	// into the minute
	if (ms >= 60000 - AOD_QUIET_BEFORE_MS)
		ms = 60000 - ms + AOD_QUIET_AFTER_MS;
	else if (ms < AOD_QUIET_AFTER_MS)
		ms = AOD_QUIET_AFTER_MS - ms;
	else
		return 0;
	return aod_shown() ? ms : 0;
}

// An alarm timer that wakes the phone from suspend: shortly after the next full minute while
// the always-on display is shown, before the next alarm of Clocks, whichever comes first; -1 when
// neither is wanted or the timer cannot be set. It stays armed while the fd is open; closing it
// after the wake-up removes it.
static int arm_wake_alarm(void)
{
	struct timespec now;
	clock_gettime(CLOCK_REALTIME, &now);
	struct itimerspec when = { 0 };
	if (aod_shown()) {
		when.it_value.tv_sec = (now.tv_sec / 60 + 1) * 60;
		when.it_value.tv_nsec = AOD_WAKE_AFTER_MINUTE_MS * 1000000L;
	}
	gint64 next;
	alarms_at(now.tv_sec, &next);
	if (next && (!when.it_value.tv_sec || next < when.it_value.tv_sec)) {
		when.it_value.tv_sec = next;
		when.it_value.tv_nsec = 0;
	}
	if (!when.it_value.tv_sec)
		return -1;
	int fd = timerfd_create(CLOCK_REALTIME_ALARM, TFD_CLOEXEC);
	if (fd < 0) {
		g_warning("alarm timer: %s", g_strerror(errno));
		return -1;
	}
	if (timerfd_settime(fd, TFD_TIMER_ABSTIME, &when, NULL) < 0) {
		g_warning("alarm timer: %s", g_strerror(errno));
		close(fd);
		return -1;
	}
	return fd;
}

static gboolean write_file(const char *path, const char *text, int *error)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	if (fd < 0) {
		*error = errno;
		return FALSE;
	}
	gboolean ok = write(fd, text, strlen(text)) == (ssize_t)strlen(text);
	*error = ok ? 0 : errno;
	close(fd);
	return ok;
}

static double clock_seconds(clockid_t id)
{
	struct timespec ts;
	clock_gettime(id, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

// Its only purpose is to end the wakeup_count read with EINTR
static void on_interrupt(int sig)
{
	(void)sig;
}

// Blocks while a wakeup event is in progress. FALSE also when on_android_watch ended it, which
// g_file_get_contents would not notice: it reads again after EINTR
static gboolean read_wakeup_count(char *buf, size_t size)
{
	int fd = open(WAKEUP_COUNT, O_RDONLY | O_CLOEXEC);
	if (fd < 0)
		return FALSE;
	ssize_t n = read(fd, buf, size - 1);
	close(fd);
	if (n <= 0)
		return FALSE;
	buf[n] = '\0';
	g_strstrip(buf);
	return TRUE;
}

// Worker thread: the wakeup_count read blocks while a wakeup event is in progress, and the write
// of "mem" blocks for the whole suspend
static void attempt_thread(GTask *task, gpointer source, gpointer data, GCancellable *cancellable)
{
	AttemptResult *res = g_new0(AttemptResult, 1);
	char count[32];
	int error;

	res->past_android = only_android_awake();
	gboolean have_count = res->past_android;
	if (!have_count) {
		st.worker = pthread_self();
		g_atomic_int_set(&st.reading, 1);
		have_count = read_wakeup_count(count, sizeof(count));
		g_atomic_int_set(&st.reading, 0);
	}
	if (!have_count) {
		res->result = ATTEMPT_REFUSED;	// interrupted read
	} else if (g_atomic_int_get(&st.cancel) || !display_is_off()) {
		res->result = ATTEMPT_CANCELLED;
	} else if (res->past_android ? (write_file(WAKEUP_COUNT, "0", &error), !only_android_awake())
				     : !write_file(WAKEUP_COUNT, count, &error)) {
		// EINVAL: an event came in since the read. Past Android the write is refused as well, but
		// it takes back the check of an earlier handshake that got no further (the kernel's
		// events_check_enabled), and another source may have become active since the first look
		res->result = ATTEMPT_REFUSED;
	} else if (g_atomic_int_get(&st.cancel) || aod_minute_wait_ms() || !display_is_off()) {
		// The minute again: the wakeup_count read may have blocked until now
		res->result = ATTEMPT_CANCELLED;
	} else {
		int alarm = arm_wake_alarm();
		double boot0 = clock_seconds(CLOCK_BOOTTIME), mono0 = clock_seconds(CLOCK_MONOTONIC);
		gboolean slept = write_file(POWER_STATE, "mem", &error);
		if (alarm >= 0)
			close(alarm);
		if (slept) {
			res->result = ATTEMPT_SLEPT;
			res->slept = (clock_seconds(CLOCK_BOOTTIME) - boot0) -
				     (clock_seconds(CLOCK_MONOTONIC) - mono0);
		} else if (error == EBUSY || error == EAGAIN) {
			// A wakeup source became active during the suspend preparation
			res->result = ATTEMPT_REFUSED;
		} else {
			res->result = ATTEMPT_FAILED;
			res->error = error;
		}
	}
	g_task_return_pointer(task, res, g_free);
}

static void schedule(unsigned delay_ms);

// The wakeup_count read blocks while a wakeup event is in progress (a driver holds its source,
// e.g. Bluetooth audio): name the sources once it has blocked log_after_ms
static gboolean on_slow_attempt(gpointer data)
{
	st.slow_watch = 0;
	if (st.busy && g_atomic_int_get(&st.reading)) {
		g_autofree char *sources = active_wakeup_sources();
		g_message("wakeup events in progress for %.0f s, active wakeup sources: %s",
			  st.log_after_ms / 1000.0, sources);
	}
	return G_SOURCE_REMOVE;
}

// Android was frozen, or its alarm fell due, while the read waited for something else
static gboolean on_android_watch(gpointer data)
{
	if (st.busy && g_atomic_int_get(&st.reading) && only_android_awake())
		pthread_kill(st.worker, SIGUSR1);
	return G_SOURCE_CONTINUE;
}

static void on_attempt_done(GObject *source, GAsyncResult *result, gpointer data)
{
	g_autofree AttemptResult *res = g_task_propagate_pointer(G_TASK(result), NULL);
	st.busy = FALSE;
	if (st.slow_watch) {
		g_source_remove(st.slow_watch);
		st.slow_watch = 0;
	}
	if (st.android_watch) {
		g_source_remove(st.android_watch);
		st.android_watch = 0;
	}
	if (res->past_android && res->result == ATTEMPT_SLEPT && !st.android_logged) {
		st.android_logged = TRUE;
		g_message("suspending past the wakeup source of an alarm due in the frozen Android");
	}

	switch (res->result) {
	case ATTEMPT_SLEPT: {
		char reason[128] = "unknown";
		read_line(RESUME_REASON, reason, sizeof(reason));
		g_strdelimit(reason, "\n", ' ');
		st.suspends++;
		st.slept += res->slept;
		st.retry_ms = RETRY_MIN_MS;
		st.refusals = 0;
		g_message("slept %.1f s, woken by %s", res->slept, reason);
		schedule(st.awake_delay_ms);
		break;
	}
	case ATTEMPT_REFUSED:
		if (++st.refusals == REFUSALS_LOGGED) {
			g_autofree char *sources = active_wakeup_sources();
			g_message("suspend refused %u times in a row, active wakeup sources: %s", st.refusals,
				  sources);
		}
		schedule(st.retry_ms);
		st.retry_ms = MIN(st.retry_ms * 2, RETRY_MAX_MS);
		break;
	case ATTEMPT_FAILED:
		g_warning("suspend failed: %s", g_strerror(res->error));
		schedule(RETRY_MAX_MS);
		break;
	case ATTEMPT_CANCELLED:
		// The display came on, or went off again while the worker still ran
		if (st.display_off)
			schedule(st.retry_ms);
		break;
	}
}

static gboolean on_timer(gpointer data)
{
	gint64 until, next;
	unsigned wait;
	st.timer = 0;
	if (!st.display_off || st.busy)
		return G_SOURCE_REMOVE;
	if (!display_is_off()) {
		// The signal said off, the connector still says on: try again shortly
		set_blocker(g_strdup("the display connector is still on"));
		schedule(RETRY_MIN_MS);
	} else if ((until = alarms_at(g_get_real_time() / G_USEC_PER_SEC, &next))) {
		// Clocks rings (or is about to): not before END, unless the line changes
		g_autoptr(GDateTime) end = g_date_time_new_from_unix_local(until);
		g_autofree char *clock = g_date_time_format(end, "%H:%M");
		set_blocker(g_strdup_printf("an alarm rings until %s", clock));
		schedule(BLOCKED_POLL_MS);
	} else if (usb_host_connected()) {
		set_blocker(g_strdup("a USB host is connected"));
		schedule(BLOCKED_POLL_MS);
	} else if (sleep_inhibited()) {
		set_blocker(sleep_inhibitors());
		schedule(BLOCKED_POLL_MS);
	} else if ((wait = aod_minute_wait_ms())) {
		set_blocker(NULL);
		schedule(wait);
	} else {
		set_blocker(NULL);
		timesync_stop();
		st.busy = TRUE;
		g_atomic_int_set(&st.cancel, 0);
		st.slow_watch = g_timeout_add(st.log_after_ms, on_slow_attempt, NULL);
		st.android_watch = g_timeout_add(st.android_poll_ms, on_android_watch, NULL);
		g_autoptr(GTask) task = g_task_new(NULL, NULL, on_attempt_done, NULL);
		g_task_run_in_thread(task, attempt_thread);
	}
	return G_SOURCE_REMOVE;
}

static void schedule(unsigned delay_ms)
{
	if (st.timer)
		g_source_remove(st.timer);
	st.timer = st.display_off ? g_timeout_add(delay_ms, on_timer, NULL) : 0;
}

static void set_display(gboolean off)
{
	if (off == st.display_off)
		return;
	st.display_off = off;
	if (off) {
		st.suspends = 0;
		st.slept = 0;
		st.off_since = g_get_monotonic_time();
		st.retry_ms = RETRY_MIN_MS;
		st.refusals = 0;
		st.android_logged = FALSE;
		schedule(st.off_delay_ms);
	} else {
		g_atomic_int_set(&st.cancel, 1);
		schedule(0);
		set_blocker(NULL);
		timesync_start();
		// Monotonic time stops in suspend: awake time plus slept time is the whole period
		double awake = (g_get_monotonic_time() - st.off_since) / 1e6;
		if (st.suspends)
			g_message("display on: %u suspends, asleep %.0f of %.0f s", st.suspends, st.slept,
				  st.slept + awake);
	}
}

static void on_display_signal(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
			      const char *signal, GVariant *params, gpointer data)
{
	const char *state;
	g_variant_get(params, "(&s)", &state);
	set_display(strcmp(state, "off") == 0);
}

int main(int argc, char **argv)
{
	int off_delay = 5, awake_delay = 2;
	GOptionEntry entries[] = {
		{ "off-delay", 0, 0, G_OPTION_ARG_INT, &off_delay,
		  "Seconds after the display goes off before the first suspend (5)", "SECONDS" },
		{ "awake-delay", 0, 0, G_OPTION_ARG_INT, &awake_delay,
		  "Seconds to stay awake after each wake-up (2)", "SECONDS" },
		{ NULL }
	};
	g_autoptr(GOptionContext) context = g_option_context_new("- suspend while the display is off");
	g_autoptr(GError) error = NULL;
	g_option_context_add_main_entries(context, entries, NULL);
	if (!g_option_context_parse(context, &argc, &argv, &error) || off_delay < 0 || awake_delay < 0) {
		g_printerr("%s\n", error ? error->message : "delays must not be negative");
		return 2;
	}
	st.off_delay_ms = off_delay * 1000;
	st.awake_delay_ms = awake_delay * 1000;
	st.log_after_ms = LOG_AFTER_MS;
	st.android_poll_ms = ANDROID_POLL_MS;
	// No SA_RESTART: the read it interrupts must end
	struct sigaction interrupt = { .sa_handler = on_interrupt };
	sigaction(SIGUSR1, &interrupt, NULL);

	st.bus = g_bus_get_sync(G_BUS_TYPE_SYSTEM, NULL, &error);
	if (!st.bus)
		g_error("system bus: %s", error->message);
	g_dbus_connection_signal_subscribe(st.bus, MCE_SERVICE, MCE_SIGNAL_IF, "display_status_ind",
					   MCE_SIGNAL_PATH, NULL, G_DBUS_SIGNAL_FLAGS_NONE, on_display_signal,
					   NULL, NULL);
	// Start state from plinius-mce, as the signal would give it; without it from the connector
	g_autoptr(GVariant) reply = g_dbus_connection_call_sync(st.bus, MCE_SERVICE, MCE_REQUEST_PATH,
		MCE_REQUEST_IF, "get_display_status", NULL, G_VARIANT_TYPE("(s)"), G_DBUS_CALL_FLAGS_NONE,
		2000, NULL, NULL);
	const char *state = NULL;
	if (reply)
		g_variant_get(reply, "(&s)", &state);
	set_display(state ? strcmp(state, "off") == 0 : display_is_off());
	// A previous run may have stopped it in a dark phase and ended before the display came on
	if (!st.display_off) {
		st.timesync_stopped = TRUE;
		timesync_start();
	}

	g_main_loop_run(g_main_loop_new(NULL, FALSE));
	return 0;
}
