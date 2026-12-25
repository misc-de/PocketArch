/* The taps of unl0kr's keys on the vibration motor: shared/force_feedback.c of pkgbuilds/buffybox
 * as prepared (0010 and 0020), compiled into this file against a stand-in for the kernel's
 * force-feedback device, on a clock of its own.
 *
 *   force_feedback DRIVER [-r|-g] PRESS_MS...
 *
 * DRIVER behaves as that driver was measured:
 *   rumble  plays FF_RUMBLE (ff-memless): an effect runs replay.length from its play
 *   awinic  the Volla's "aw-haptic-hv": lists FF_RUMBLE but refuses it (ERANGE); FF_CONSTANT runs
 *           replay.length from its play
 *   qcom    the Motorola Edge 50 Ultra's "qcom-hv-haptics" (its module from the firmware,
 *           disassembled): lists FF_RUMBLE but refuses it (EINVAL). The upload of an FF_CONSTANT
 *           effect queues the work that stops the motor replay.length later, not anew while that
 *           work is pending; a play with 1 starts the motor, a play with 0 does nothing. Closing
 *           the device erases the effect, which stops the motor.
 * -r refuses every upload once an effect is there (EBUSY); -g: the device is gone then (ENODEV).
 *
 * unl0kr connects at 0 ms, a key is pressed at each PRESS_MS, the device is closed at 10000 ms.
 * Prints each upload ("upload TYPE at MS", "refused TYPE at MS"), each run of the motor
 * ("run FROM-TO") and the close ("close at MS"); unl0kr's log goes to stderr. */

#include <errno.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <linux/input.h>
#include <libudev.h>

#include "shared/log.h"
#include "shared/force_feedback.h"

#define FAKE_FD 7
#define CLOSE_MS 10000

static int fake_open(const char * path, int flags, ...);
static int fake_ioctl(int f, unsigned long request, ...);
static ssize_t fake_write(int f, const void * buf, size_t n);
static int fake_close(int f);

#define open fake_open
#define ioctl fake_ioctl
#define write fake_write
#define close fake_close
#include "shared/force_feedback.c"
#undef open
#undef ioctl
#undef write
#undef close

static enum { RUMBLE, AWINIC, QCOM } driver;
static int refuse_errno;           /* errno of each upload once an effect is there, 0 none */
static long now;
static bool has_effect;
static struct ff_effect stored;
static long running = -1;          /* since when the motor runs, -1 while it is still */
static long stop_at = -1;          /* when it stops by itself (from its play), -1 never */
static long stop_work = -1;        /* qcom: when the queued stop work runs, -1 none queued */

static const char * type_name(uint16_t type)
{
    return type == FF_RUMBLE ? "FF_RUMBLE" : type == FF_CONSTANT ? "FF_CONSTANT" : "?";
}

static void motor_off(long t)
{
    if (running >= 0)
        printf("run %ld-%ld\n", running, t);
    running = -1;
    stop_at = -1;
}

/* Let the time run to t: the motor stops where the driver stops it */
static void advance(long t)
{
    for (;;) {
        long next = stop_at;
        if (stop_work >= 0 && (next < 0 || stop_work < next))
            next = stop_work;
        if (next < 0 || next > t)
            break;
        if (next == stop_work)
            stop_work = -1;
        motor_off(next);
    }
    now = t;
}

void bbx_log(bbx_log_level level, const char * format, ...)
{
    va_list ap;
    va_start(ap, format);
    fprintf(stderr, "log %d: ", (int)level);
    vfprintf(stderr, format, ap);
    fputc('\n', stderr);
    va_end(ap);
}

const char * udev_device_get_devnode(struct udev_device * device)
{
    (void)device;
    return "/dev/input/event9";
}

static int fake_open(const char * path, int flags, ...)
{
    (void)path;
    (void)flags;
    return FAKE_FD;
}

static void set_bit_in(uint8_t * bits, size_t size, int bit)
{
    if ((size_t)bit / 8 < size)
        bits[bit / 8] |= 1 << bit % 8;
}

static int upload(struct ff_effect * e)
{
    if (has_effect && refuse_errno) {
        errno = refuse_errno;
        return -1;
    }
    bool ok = e->type == FF_CONSTANT ? driver != RUMBLE : e->type == FF_RUMBLE && driver == RUMBLE;
    if (!ok || (e->id != -1 && (!has_effect || e->id != stored.id))) {
        printf("refused %s at %ld\n", type_name(e->type), now);
        errno = driver == AWINIC ? ERANGE : EINVAL;
        return -1;
    }
    if (e->id == -1)
        e->id = 0;
    stored = *e;
    has_effect = true;
    printf("upload %s at %ld\n", type_name(e->type), now);
    /* queue_delayed_work() leaves a pending work as it is */
    if (driver == QCOM && e->type == FF_CONSTANT && stop_work < 0)
        stop_work = now + e->replay.length;
    return 0;
}

static int fake_ioctl(int f, unsigned long request, ...)
{
    va_list ap;
    va_start(ap, request);
    void * arg = va_arg(ap, void *);
    va_end(ap);

    if (f != FAKE_FD) {
        errno = EBADF;
        return -1;
    }
    if (request == EVIOCGEFFECTS) {
        *(int *)arg = 16;
        return 0;
    }
    if (request == EVIOCSFF)
        return upload(arg);
    if ((request & ~((unsigned long)_IOC_SIZEMASK << _IOC_SIZESHIFT)) == EVIOCGBIT(EV_FF, 0)) {
        size_t size = _IOC_SIZE(request);
        uint8_t * bits = arg;
        memset(bits, 0, size);
        set_bit_in(bits, size, FF_RUMBLE);
        set_bit_in(bits, size, FF_GAIN);
        if (driver != RUMBLE)
            set_bit_in(bits, size, FF_CONSTANT);
        if (driver == QCOM) {
            /* FF=120070000 in /proc/bus/input/devices */
            set_bit_in(bits, size, FF_PERIODIC);
            set_bit_in(bits, size, FF_CUSTOM);
        }
        return 0;
    }
    errno = ENOTTY;
    return -1;
}

static ssize_t fake_write(int f, const void * buf, size_t n)
{
    const struct input_event * ev = buf;

    if (f != FAKE_FD || n != sizeof(*ev) || ev->type != EV_FF) {
        errno = EINVAL;
        return -1;
    }
    if (has_effect && refuse_errno == ENODEV) {
        errno = ENODEV;
        return -1;
    }
    if (ev->code == FF_GAIN)
        return n;
    if (!has_effect || ev->code != stored.id) {
        errno = EINVAL;
        return -1;
    }
    if (ev->value) {
        if (running < 0)
            running = now;
        if (driver != QCOM)
            stop_at = now + stored.replay.length;
    } else if (driver != QCOM) {
        motor_off(now);
    }
    return n;
}

/* The release of the device erases its effects: the motor stops, a queued stop work is cancelled */
static int fake_close(int f)
{
    if (f != FAKE_FD) {
        errno = EBADF;
        return -1;
    }
    motor_off(now);
    stop_work = -1;
    has_effect = false;
    printf("close at %ld\n", now);
    return 0;
}

int main(int argc, char ** argv)
{
    if (argc < 2)
        return 2;
    driver = !strcmp(argv[1], "qcom") ? QCOM : !strcmp(argv[1], "awinic") ? AWINIC : RUMBLE;
    int i = 2;
    if (i < argc && !strcmp(argv[i], "-r"))
        refuse_errno = EBUSY, i++;
    else if (i < argc && !strcmp(argv[i], "-g"))
        refuse_errno = ENODEV, i++;

    bbx_force_feedback_connect((struct udev_device *)&driver);
    for (; i < argc; i++) {
        advance(atol(argv[i]));
        bbx_force_feedback_play();
    }
    advance(CLOSE_MS);
    if (fd >= 0)
        fake_close(fd);
    return 0;
}
