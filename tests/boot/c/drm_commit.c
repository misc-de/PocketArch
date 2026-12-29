/* The commits of LVGL's DRM backend (lvgl-0002 and lvgl-0003 of pkgbuilds/buffybox, used by unl0kr and
 * plinius-progress): drm_dmabuf_set_plane() of lv_linux_drm.c as prepared, compiled into this file,
 * called for two frames in a row, with libdrm's atomic calls as the stand-ins below.
 *
 *   drm_commit [-r] [-f N]
 *
 * -r gives the plane a "rotation" property, as most drivers do; with -f the driver refuses commit N.
 * Prints one line per commit: its flags, then each property it sets as OBJECT.NAME=VALUE. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lvgl/src/drivers/display/drm/lv_linux_drm.c"

#define CONN 67
#define CRTC 181
#define PLANE 97

static drmModePropertyRes props[16];
static int nprops;
static char line[2048];
static int refuse, ncommits;
static struct _drmModeAtomicReq * dummy = (struct _drmModeAtomicReq *)&props;

static drmModePropertyRes * prop(const char * name)
{
    drmModePropertyRes * p = &props[nprops];
    p->prop_id = 100 + nprops++;
    snprintf(p->name, sizeof(p->name), "%s", name);
    return p;
}

static const char * object(uint32_t id)
{
    return id == CONN ? "connector" : id == CRTC ? "crtc" : id == PLANE ? "plane" : "?";
}

drmModeAtomicReqPtr drmModeAtomicAlloc(void)
{
    line[0] = 0;
    return dummy;
}

void drmModeAtomicFree(drmModeAtomicReqPtr req)
{
    (void)req;
}

int drmModeAtomicAddProperty(drmModeAtomicReqPtr req, uint32_t object_id, uint32_t property_id,
                             uint64_t value)
{
    (void)req;
    size_t n = strlen(line);
    snprintf(line + n, sizeof(line) - n, " %s.%s=%llu", object(object_id),
             props[property_id - 100].name, (unsigned long long)value);
    return 1;
}

int drmModeAtomicCommit(int fd, drmModeAtomicReqPtr req, uint32_t flags, void * user_data)
{
    (void)fd;
    (void)req;
    (void)user_data;
    printf("commit%s%s%s%s\n", flags & DRM_MODE_ATOMIC_ALLOW_MODESET ? " ALLOW_MODESET" : "",
           flags & DRM_MODE_ATOMIC_NONBLOCK ? " NONBLOCK" : "",
           flags & DRM_MODE_PAGE_FLIP_EVENT ? " PAGE_FLIP_EVENT" : "", line);
    return ++ncommits == refuse ? -1 : 0;
}

int lv_strcmp(const char * s1, const char * s2)
{
    return strcmp(s1, s2);
}

void lv_log_add(lv_log_level_t level, const char * file, int line_no, const char * func,
                const char * format, ...)
{
    (void)level;
    (void)file;
    (void)line_no;
    (void)func;
    (void)format;
}

int main(int argc, char ** argv)
{
    static drm_dev_t dev;
    drm_buffer_t front = {.fb_handle = 7}, back = {.fb_handle = 8};
    const char * plane_props[] = {"FB_ID", "CRTC_ID", "SRC_X", "SRC_Y", "SRC_W", "SRC_H", "CRTC_X",
                                  "CRTC_Y", "CRTC_W", "CRTC_H"};

    dev.conn_id = CONN;
    dev.crtc_id = CRTC;
    dev.plane_id = PLANE;
    dev.width = 1220;
    dev.height = 2712;
    dev.blob_id = 5;
    dev.conn_props[dev.count_conn_props++] = prop("CRTC_ID");
    dev.crtc_props[dev.count_crtc_props++] = prop("MODE_ID");
    dev.crtc_props[dev.count_crtc_props++] = prop("ACTIVE");
    for(unsigned i = 0; i < sizeof(plane_props) / sizeof(*plane_props); i++)
        dev.plane_props[dev.count_plane_props++] = prop(plane_props[i]);
    for(int i = 1; i < argc; i++) {
        if(strcmp(argv[i], "-r") == 0) dev.plane_props[dev.count_plane_props++] = prop("rotation");
        else if(strcmp(argv[i], "-f") == 0 && i + 1 < argc) refuse = atoi(argv[++i]);
    }

    if(drm_dmabuf_set_plane(&dev, &front) != 0) {
        if(!refuse) return 1;
        printf("refused, request %s\n", dev.req ? "left" : "freed");
    }
    return drm_dmabuf_set_plane(&dev, &back) != 0;
}
