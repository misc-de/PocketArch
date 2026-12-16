/* Stand-ins for the hardware below unl0kr, so that the program itself (its main(), LVGL, themes and
 * fonts unchanged) runs on the test host: a display in memory, a finger that follows a script, no
 * terminal, and a reboot() that only says what it was asked (main.c is compiled with
 * -Dreboot=fake_reboot -Dsync=fake_sync).
 *
 * Environment: FAKE_SCRIPT, steps separated by newlines, done one after the other:
 *   tap X Y        touches the screen at X,Y for a moment
 *   tapon TEXT     touches the middle of the label TEXT (logged as MISSING if there is none)
 *   press X Y / presson TEXT / release   the same in parts
 *   has TEXT       logs "YES TEXT" or "NO TEXT": whether a label with it exists
 *   area TEXT      logs "AREA TEXT x1 y1 x2 y2" of the label, and of its parents up to the layer
 *   shot FILE      writes the screen as a PPM
 *   quit           ends the program
 * FAKE_LOG: the file for the log lines. */
#include "lvgl/lvgl.h"
#include "shared/backends.h"
#include "shared/display.h"
#include "shared/indev.h"
#include "shared/terminal.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/reboot.h>
#include <time.h>

#define STEP_MS 60

static void flog(const char *fmt, ...)
{
    FILE *f = fopen(getenv("FAKE_LOG"), "a");
    va_list ap;
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fclose(f);
}

/* ---- The system calls that end it all ---- */

void fake_sync(void);
void fake_sync(void)
{
    flog("SYNC\n");
}

int fake_reboot(int how);
int fake_reboot(int how)
{
    flog("REBOOT %s\n", how == RB_POWER_OFF ? "power-off" : how == RB_AUTOBOOT ? "restart" : "other");
    exit(42);
}

/* ---- Display ---- */

static uint32_t *pixels;
static int32_t width, height;

static uint32_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void flush(lv_display_t *disp, const lv_area_t *area, uint8_t *map)
{
    LV_UNUSED(area);
    LV_UNUSED(map);
    lv_display_flush_ready(disp);
}

lv_display_t *bbx_display_create(bbx_backends_backend_id_t backend_id, bbx_display_config_t *config)
{
    LV_UNUSED(backend_id);
    width = config->hor_res;
    height = config->ver_res;
    /* LVGL's display drivers bring the clock */
    lv_tick_set_cb(now_ms);
    pixels = calloc((size_t)width * height, 4);
    lv_display_t *disp = lv_display_create(width, height);
    lv_display_set_color_format(disp, LV_COLOR_FORMAT_XRGB8888);
    lv_display_set_buffers(disp, pixels, NULL, (uint32_t)width * height * 4, LV_DISPLAY_RENDER_MODE_DIRECT);
    lv_display_set_flush_cb(disp, flush);
    lv_display_set_dpi(disp, config->dpi);
    return disp;
}

static void shot(const char *path)
{
    lv_refr_now(NULL);
    FILE *f = fopen(path, "wb");
    fprintf(f, "P6 %d %d 255\n", width, height);
    for (int i = 0; i < width * height; i++) {
        const uint8_t rgb[3] = {pixels[i] >> 16, pixels[i] >> 8, pixels[i]};
        fwrite(rgb, 1, 3, f);
    }
    fclose(f);
}

/* ---- Finger ---- */

lv_group_t *keyboard_input_group;
static lv_point_t finger;
static bool touching, releasing;
static char *script;

static lv_obj_t *find_label(lv_obj_t *obj, const char *text)
{
    if (lv_obj_check_type(obj, &lv_label_class) && strcmp(lv_label_get_text(obj), text) == 0)
        return obj;
    /* What is on top first */
    for (int32_t i = (int32_t)lv_obj_get_child_count(obj) - 1; i >= 0; i--) {
        lv_obj_t *found = find_label(lv_obj_get_child(obj, i), text);
        if (found)
            return found;
    }
    return NULL;
}

static lv_obj_t *label(const char *text)
{
    lv_obj_t *obj = find_label(lv_layer_top(), text);
    return obj ? obj : find_label(lv_screen_active(), text);
}

static bool aim_at(const char *text)
{
    lv_obj_t *obj = label(text);
    if (!obj) {
        flog("MISSING %s\n", text);
        return false;
    }
    finger.x = (obj->coords.x1 + obj->coords.x2) / 2;
    finger.y = (obj->coords.y1 + obj->coords.y2) / 2;
    return true;
}

static void step(lv_timer_t *timer)
{
    LV_UNUSED(timer);
    if (releasing) {
        touching = releasing = false;
        return;
    }
    char *line = strsep(&script, "\n");
    if (!line)
        return;
    char *arg = strchr(line, ' ');
    if (arg)
        *arg++ = '\0';
    if (strcmp(line, "tap") == 0 || strcmp(line, "press") == 0) {
        sscanf(arg, "%d %d", &finger.x, &finger.y);
        touching = true;
        releasing = line[0] == 't';
    } else if (strcmp(line, "tapon") == 0 || strcmp(line, "presson") == 0) {
        touching = aim_at(arg);
        releasing = touching && line[0] == 't';
    } else if (strcmp(line, "release") == 0) {
        touching = false;
    } else if (strcmp(line, "has") == 0) {
        flog("%s %s\n", label(arg) ? "YES" : "NO", arg);
    } else if (strcmp(line, "area") == 0) {
        for (lv_obj_t *o = label(arg); o && lv_obj_get_parent(o); o = lv_obj_get_parent(o))
            flog("AREA %s %d %d %d %d\n", arg, o->coords.x1, o->coords.y1, o->coords.x2, o->coords.y2);
    } else if (strcmp(line, "shot") == 0) {
        shot(arg);
    } else if (strcmp(line, "quit") == 0) {
        exit(0);
    } else {
        flog("UNKNOWN %s\n", line);
        exit(3);
    }
}

static void read_finger(lv_indev_t *indev, lv_indev_data_t *data)
{
    LV_UNUSED(indev);
    data->point = finger;
    data->state = touching ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
}

uint8_t bbx_indev_init(int fd_epoll, const struct bbx_indev_opts *opts)
{
    LV_UNUSED(fd_epoll);
    LV_UNUSED(opts);
    keyboard_input_group = lv_group_create();
    script = strdup(getenv("FAKE_SCRIPT"));
    lv_indev_t *indev = lv_indev_create();
    lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
    lv_indev_set_read_cb(indev, read_finger);
    lv_timer_set_period(lv_indev_get_read_timer(indev), 10);
    lv_timer_create(step, STEP_MS, NULL);
    return 1;
}

bool bbx_indev_is_keyboard_connected(void)
{
    return false;
}

void bbx_indev_set_key_power_cb(void (*callback)())
{
    LV_UNUSED(callback);
}

void bbx_indev_set_tablet_tool_button_cb(void (*callback)())
{
    LV_UNUSED(callback);
}

/* ---- Terminal ---- */

void bbx_terminal_prepare_current_terminal(bool enable_graphics_mode, bool disable_keyboard_input)
{
    LV_UNUSED(enable_graphics_mode);
    LV_UNUSED(disable_keyboard_input);
}

void bbx_terminal_reset_current_terminal(void)
{
}
