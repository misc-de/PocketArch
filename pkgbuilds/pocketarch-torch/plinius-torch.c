// SPDX-License-Identifier: MIT
/*
 * plinius-torch: the flash LEDs of the Volla Phone Plinius as LED class device "white:torch"
 *
 * Phosh's torch quick setting switches LED class devices named *:torch (through logind's
 * SetBrightness). The flash driver (ocp81378) only offers V4L2 flash subdevices, so this
 * daemon creates the LED through uleds and turns its brightness into the torch intensity of
 * the subdevices. Phosh looks for the LED only when it starts, so the daemon creates it early
 * in the boot; the flash driver comes later with the Android container, and the daemon looks
 * for its subdevices each time the torch goes on.
 *
 * Protecting the LEDs (other phones burnt theirs in torch mode):
 * - torch mode only, never flash mode (high current pulses);
 * - at most --max-current per LED: default 98.9 mA, what Volla OS's camera HAL gives its torch
 *   (measured: only LED 0, 98.9 mA, at most 198.7 mA at the highest strength level; docs/
 *   HARDWARE.md). Both LEDs at that current: no LED gets more than under Volla OS, about as
 *   bright as its highest level;
 * - off after --timeout (default 15 minutes) and before suspend;
 * - the driver keeps the LEDs on when the subdevices are closed, also after a crash:
 *   the service runs "plinius-torch --off" after every stop (ExecStopPost), and the
 *   daemon switches them off when it starts.
 *
 * Phosh reads the brightness only after switching it itself. Others switch it too (the
 * assistant button through logind, the timeout here), so the daemon sends a "change" uevent
 * for the LED after every change; Phosh (patch 0023) then updates its quick setting.
 *
 * Qualcomm's flash driver (leds-qti-flash, the Edge 50 Ultra) offers LED class devices in place
 * of V4L2 subdevices, but none lights the torch alone: each channel's torch LED (led:torch_N)
 * takes its current in mA, a switch (led:switch_N) then lights the channels of its mask. With
 * --switch the daemon drives those: --channel names each torch channel, the current per level as
 * above, capped by --max-current and by the channel's max_brightness.
 *
 * MediaTek's flashlight core (the Edge 50 Neo) offers neither: one device, /dev/flashlight, whose
 * ioctls take a step ("duty") from the flash chip's table of currents. Above the last step for the
 * torch the chip goes into flash mode, so with --flashlight the daemon stays at or below it (the
 * core names it in its flashlight_capability) and lights nothing if it cannot read it. The LED
 * goes off with the last user's close, also after a crash.
 *
 * Usage: plinius-torch [--max-current uA] [--timeout s] [--levels n] [--match name]
 *                      [--switch led --channel led [--channel led ...] | --flashlight]
 *        plinius-torch --off [--match name | --switch led --channel led ... | --flashlight]
 *                      (switch the LEDs off and exit)
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <limits.h>
#include <linux/uleds.h>
#include <linux/videodev2.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <systemd/sd-bus.h>
#include <systemd/sd-daemon.h>
#include <systemd/sd-event.h>
#include <unistd.h>

#define LED_NAME "white:torch"
#define MAX_LEDS 4

/* MediaTek's flashlight core (drivers/misc/mediatek/flashlight/flashlight.h, no uapi header) */
#define CORE_DEV "/dev/flashlight"
#define CORE_CAPABILITY "/sys/class/flashlight_core/flashlight/flashlight_capability"
#define CORE_SET_DRIVER _IOWR('S', 30, int)
#define CORE_SET_DUTY _IOR('S', 110, int)
#define CORE_SET_ONOFF _IOR('S', 115, int)
#define CORE_GET_DUTY_CURRENT _IOWR('S', 235, int)

/* The ioctls count from 1, the sysfs files from 0: the first LED on the back is 1, 1 and 0 0 */
struct core_arg {
	int type_id;
	int ct_id;
	int arg;
};

static int max_current = 98900; /* uA per LED */
static int timeout_s = 15 * 60;
static int levels = 10;
static const char *match = "ocp81378-led";

/* Device paths of the flash LEDs */
static char subdevs[MAX_LEDS][NAME_MAX + 6];
static int n_subdevs;
static int fds[MAX_LEDS] = {-1, -1, -1, -1};
static bool lit;
static sd_event_source *off_timer;

/* Qualcomm's LED class flash: the switch that lights the channels, the channels' torch LEDs */
static const char *switch_led;
static const char *channels[MAX_LEDS];
static int n_channels;

/* MediaTek's flashlight core instead */
static bool use_core;
static int core_fd = -1;

static void find_subdevs(void);

/* An attribute of an LED class device as a number, -1 if unreadable */
static int led_read(const char *led, const char *attr)
{
	char path[PATH_MAX];
	FILE *f;
	int value = -1;

	snprintf(path, sizeof(path), "/sys/class/leds/%s/%s", led, attr);
	if (!(f = fopen(path, "r")))
		return -1;
	if (fscanf(f, "%d", &value) != 1)
		value = -1;
	fclose(f);
	return value;
}

/* Writes an attribute of an LED class device; sysfs refuses a value as the write lands, at the
 * close */
static int led_set(const char *led, const char *attr, const char *value)
{
	char path[PATH_MAX];
	FILE *f;
	int ok;

	snprintf(path, sizeof(path), "/sys/class/leds/%s/%s", led, attr);
	if (!(f = fopen(path, "w"))) {
		fprintf(stderr, "%s: %s\n", path, strerror(errno));
		return -1;
	}
	ok = fputs(value, f) >= 0;
	ok = (fclose(f) == 0) && ok;
	if (!ok)
		fprintf(stderr, "%s: cannot write %s: %s\n", path, value, strerror(errno));
	return ok ? 0 : -1;
}

static int led_write(const char *led, int value)
{
	char text[16];

	snprintf(text, sizeof(text), "%d", value);
	return led_set(led, "brightness", text);
}

/*
 * Off: 0, and the trigger back that the LED had. Writing 0 detaches an LED's trigger, and the
 * camera driver drives the flash through these (torch0_trigger, switch2_trigger …): without
 * them the camera's own flash and torch would stay dark.
 */
static void led_off(const char *led)
{
	char path[PATH_MAX], line[512] = "", *open_bracket, *close_bracket;
	FILE *f;

	snprintf(path, sizeof(path), "/sys/class/leds/%s/trigger", led);
	if ((f = fopen(path, "r"))) {
		if (!fgets(line, sizeof(line), f))
			line[0] = '\0';
		fclose(f);
	}
	led_write(led, 0);
	open_bracket = strchr(line, '[');
	close_bracket = open_bracket ? strchr(open_bracket, ']') : NULL;
	if (!close_bracket)
		return;
	*close_bracket = '\0';
	if (strcmp(open_bracket + 1, "none"))
		led_set(led, "trigger", open_bracket + 1);
}

/* Switch first, so no channel shows a current of its own on the way */
static void switch_leds_off(void)
{
	led_off(switch_led);
	for (int i = 0; i < n_channels; i++)
		led_off(channels[i]);
}

static void switch_leds_on(int level)
{
	for (int i = 0; i < n_channels; i++) {
		int max = led_read(channels[i], "max_brightness"), cap = max_current / 1000, value;

		if (max <= 0) {
			fprintf(stderr, "%s: no torch channel\n", channels[i]);
			continue;
		}
		if (cap > max)
			cap = max;
		value = (long long)cap * level / levels;
		led_write(channels[i], value < 1 ? 1 : value);
	}
	led_write(switch_led, 1);
}

static int core_ioctl(unsigned long request, int *value)
{
	struct core_arg a = {.type_id = 1, .ct_id = 1, .arg = *value};
	int ret = ioctl(core_fd, request, &a);

	*value = a.arg;
	return ret;
}

static int core_set(unsigned long request, int value)
{
	return core_ioctl(request, &value);
}

/* Counts as a user of the chip from here to the close; the first one sets it up, LED off */
static int core_open(void)
{
	if (core_fd >= 0)
		return 0;
	if ((core_fd = open(CORE_DEV, O_RDWR | O_CLOEXEC)) < 0)
		return -1;
	if (core_set(CORE_SET_DRIVER, 1) < 0) {
		int err = errno;

		close(core_fd);
		core_fd = -1;
		errno = err;
		return -1;
	}
	return 0;
}

/*
 * SET_DRIVER 0 is not for here: the chip's driver counts a user for it as well and takes one off
 * only at the close. With the camera as another user the LED would stay on, so off comes first.
 */
static void core_off(void)
{
	if (core_fd < 0)
		return;
	if (core_set(CORE_SET_ONOFF, 0) < 0)
		fprintf(stderr, CORE_DEV ": cannot switch off: %s\n", strerror(errno));
	close(core_fd);
	core_fd = -1;
}

/* The last step of torch mode, -1 if unknown. A line per LED under a heading: type, colour
 * temperature, part, chip, channel, decouple, timeout, last step, last step of torch mode */
static int core_last_torch_step(void)
{
	FILE *f = fopen(CORE_CAPABILITY, "r");
	char line[256];
	int type, ct, last, found = -1;

	if (!f)
		return -1;
	while (found < 0 && fgets(line, sizeof(line), f))
		if (sscanf(line, "%d %d %*d %*s %*d %*d %*d %*d %d", &type, &ct, &last) == 3 &&
		    !type && !ct)
			found = last;
	fclose(f);
	return found;
}

/* The highest torch step within the level's share of the cap, at least the lowest one */
static void core_on(int level)
{
	int target = (long long)max_current * level / levels, last = core_last_torch_step(), step = 0;

	if (last < 0) {
		fprintf(stderr, "no flash LED in " CORE_CAPABILITY " (yet)\n");
		return;
	}
	if (core_open() < 0) {
		fprintf(stderr, CORE_DEV ": %s\n", strerror(errno));
		return;
	}
	for (int i = 1; i <= last; i++) {
		int current = i; /* step in, mA out */

		if (core_ioctl(CORE_GET_DUTY_CURRENT, &current) < 0 || current * 1000LL > target)
			break;
		step = i;
	}
	if (core_set(CORE_SET_DUTY, step) < 0 || core_set(CORE_SET_ONOFF, 1) < 0)
		fprintf(stderr, CORE_DEV ": cannot switch on: %s\n", strerror(errno));
}

static int set_ctrl(int fd, unsigned int id, int value)
{
	struct v4l2_control c = {.id = id, .value = value};

	return ioctl(fd, VIDIOC_S_CTRL, &c);
}

/* Torch intensity for a brightness level: linear up to the cap, within the driver's range */
static int intensity(int fd, int level)
{
	struct v4l2_queryctrl q = {.id = V4L2_CID_FLASH_TORCH_INTENSITY};
	int cap = max_current, value;

	if (ioctl(fd, VIDIOC_QUERYCTRL, &q) < 0)
		return -1;
	if (cap > q.maximum)
		cap = q.maximum;
	value = (long long)cap * level / levels;
	return value < q.minimum ? q.minimum : value;
}

static void torch_off(void)
{
	if (switch_led)
		switch_leds_off();
	core_off();
	for (int i = 0; i < n_subdevs; i++) {
		if (fds[i] < 0)
			continue;
		set_ctrl(fds[i], V4L2_CID_FLASH_LED_MODE, V4L2_FLASH_LED_MODE_NONE);
		close(fds[i]);
		fds[i] = -1;
	}
	lit = false;
	if (off_timer)
		sd_event_source_set_enabled(off_timer, SD_EVENT_OFF);
}

static void subdevs_on(int level)
{
	/* The subdevices may have appeared (or gone with the container) since the torch was last on */
	if (!lit)
		find_subdevs();
	if (!n_subdevs)
		fprintf(stderr, "no V4L2 subdevice named %s* (yet)\n", match);
	for (int i = 0; i < n_subdevs; i++) {
		const char *path = subdevs[i];
		int value;

		if (fds[i] < 0 && (fds[i] = open(path, O_RDWR | O_CLOEXEC)) < 0) {
			fprintf(stderr, "%s: %s\n", path, strerror(errno));
			continue;
		}
		value = intensity(fds[i], level);
		if (value < 0 || set_ctrl(fds[i], V4L2_CID_FLASH_TORCH_INTENSITY, value) < 0 ||
		    set_ctrl(fds[i], V4L2_CID_FLASH_LED_MODE, V4L2_FLASH_LED_MODE_TORCH) < 0)
			fprintf(stderr, "%s: cannot switch on: %s\n", path, strerror(errno));
	}
}

static void torch_on(int level)
{
	if (switch_led)
		switch_leds_on(level);
	else if (use_core)
		core_on(level);
	else
		subdevs_on(level);
	lit = true;
	sd_event_source_set_time_relative(off_timer, (uint64_t)timeout_s * 1000000);
	sd_event_source_set_enabled(off_timer, SD_EVENT_ONESHOT);
}

/*
 * Switches off through the LED's sysfs file, so the brightness Phosh reads matches; uleds
 * then reports level 0 and torch_off() runs from there.
 */
static void request_off(const char *why)
{
	FILE *f = fopen("/sys/class/leds/" LED_NAME "/brightness", "w");

	fprintf(stderr, "switching off: %s\n", why);
	if (f) {
		fputs("0\n", f);
		fclose(f);
	}
	torch_off();
}

/* Tells udev listeners (Phosh) that the brightness changed; sysfs itself does not */
static void announce_change(void)
{
	FILE *f = fopen("/sys/class/leds/" LED_NAME "/uevent", "w");

	if (!f) {
		fprintf(stderr, "cannot announce the change: %s\n", strerror(errno));
		return;
	}
	fputs("change\n", f);
	fclose(f);
}

static int on_level(sd_event_source *s, int fd, uint32_t revents, void *userdata)
{
	int level;

	if (read(fd, &level, sizeof(level)) != sizeof(level))
		return 0;
	if (level <= 0)
		torch_off();
	else
		torch_on(level > levels ? levels : level);
	announce_change();
	return 0;
}

static int on_timeout(sd_event_source *s, uint64_t usec, void *userdata)
{
	request_off("timeout");
	return 0;
}

static int on_prepare_for_sleep(sd_bus_message *m, void *userdata, sd_bus_error *error)
{
	int sleeping = 0;

	if (sd_bus_message_read(m, "b", &sleeping) >= 0 && sleeping)
		request_off("suspend");
	return 0;
}

/* The flash LEDs: V4L2 subdevices whose name starts with --match */
static void find_subdevs(void)
{
	DIR *d = opendir("/sys/class/video4linux");
	struct dirent *e;

	n_subdevs = 0;
	while (d && (e = readdir(d)) && n_subdevs < MAX_LEDS) {
		char path[300], name[64] = "";
		FILE *f;

		if (strncmp(e->d_name, "v4l-subdev", 10))
			continue;
		snprintf(path, sizeof(path), "/sys/class/video4linux/%s/name", e->d_name);
		if (!(f = fopen(path, "r")))
			continue;
		if (fgets(name, sizeof(name), f) && !strncmp(name, match, strlen(match)))
			snprintf(subdevs[n_subdevs++], sizeof(subdevs[0]), "/dev/%s", e->d_name);
		fclose(f);
	}
	if (d)
		closedir(d);
}

int main(int argc, char **argv)
{
	static const struct option opts[] = {
		{"max-current", required_argument, NULL, 'c'},
		{"timeout", required_argument, NULL, 't'},
		{"levels", required_argument, NULL, 'l'},
		{"match", required_argument, NULL, 'm'},
		{"off", no_argument, NULL, 'o'},
		{"switch", required_argument, NULL, 's'},
		{"channel", required_argument, NULL, 'C'},
		{"flashlight", no_argument, NULL, 'f'},
		{},
	};
	struct uleds_user_dev dev = {.name = LED_NAME};
	sd_event *event = NULL;
	sd_bus *bus = NULL;
	bool off_only = false;
	int opt, uleds;

	while ((opt = getopt_long(argc, argv, "c:t:l:m:os:C:f", opts, NULL)) != -1) {
		switch (opt) {
		case 'c': max_current = atoi(optarg); break;
		case 't': timeout_s = atoi(optarg); break;
		case 'l': levels = atoi(optarg); break;
		case 'm': match = optarg; break;
		case 'o': off_only = true; break;
		case 's': switch_led = optarg; break;
		case 'C':
			if (n_channels == MAX_LEDS)
				return 2;
			channels[n_channels++] = optarg;
			break;
		case 'f': use_core = true; break;
		default: return 2;
		}
	}
	/* A switch lights nothing without its channels, channels nothing without a switch */
	if (max_current <= 0 || timeout_s <= 0 || levels <= 0 || !switch_led != !n_channels ||
	    (use_core && switch_led))
		return 2;

	/* Whatever a previous run left behind; without the subdevices there is nothing to switch off */
	if (use_core) {
		core_open();
	} else {
		find_subdevs();
		for (int i = 0; i < n_subdevs; i++)
			fds[i] = open(subdevs[i], O_RDWR | O_CLOEXEC);
	}
	torch_off();
	if (off_only)
		return 0;

	uleds = open("/dev/uleds", O_RDWR | O_CLOEXEC);
	dev.max_brightness = levels;
	if (uleds < 0 || write(uleds, &dev, sizeof(dev)) != sizeof(dev)) {
		perror("/dev/uleds");
		return 1;
	}

	sd_event_default(&event);
	sd_event_add_io(event, NULL, uleds, EPOLLIN, on_level, NULL);
	/* Armed by torch_on(); disabled before the loop runs, so time 0 never fires */
	if (sd_event_add_time(event, &off_timer, CLOCK_BOOTTIME, 0, 0, on_timeout, NULL) < 0) {
		fprintf(stderr, "cannot create the off timer\n");
		return 1;
	}
	sd_event_source_set_enabled(off_timer, SD_EVENT_OFF);
	if (sd_bus_open_system(&bus) >= 0) {
		sd_bus_match_signal(bus, NULL, "org.freedesktop.login1", "/org/freedesktop/login1",
				    "org.freedesktop.login1.Manager", "PrepareForSleep",
				    on_prepare_for_sleep, NULL);
		sd_bus_attach_event(bus, event, SD_EVENT_PRIORITY_NORMAL);
	}
	/* Off on SIGTERM/SIGINT: sd_event exits the loop, the LEDs are switched off below */
	sd_event_set_signal_exit(event, true);

	fprintf(stderr, "%s ready (%d LED(s) present), at most %d uA each, off after %d s\n", LED_NAME,
		switch_led ? n_channels : use_core ? !access(CORE_DEV, F_OK) : n_subdevs, max_current, timeout_s);
	sd_notify(0, "READY=1");
	sd_event_loop(event);
	torch_off();
	return 0;
}
