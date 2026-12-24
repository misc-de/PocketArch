/* The connector choice of LVGL's DRM backend (lvgl-0001 of pkgbuilds/buffybox, used by unl0kr and
 * plinius-progress): drm_find_connector() of lv_linux_drm.c as prepared, compiled into this file,
 * against connectors given on the command line in place of a DRM device. libdrm's calls are the
 * stand-ins below.
 *
 *   drm_connector [-c ID] CONNECTOR...
 *
 * Each CONNECTOR is ID:TYPE:STATE:MODES:ENCODER:CRTC in the order the device lists them: TYPE a
 * DRM_MODE_CONNECTOR_* number, STATE c(onnected), d(isconnected) or u(nknown), MODES the number of
 * modes, ENCODER the id of its current encoder (0: none) and CRTC that encoder's. -c asks for one
 * connector by its id, as lv_linux_drm_set_file() can. Prints "connector ID crtc ID WxH" or "none",
 * then "freed" if every connector, encoder and the resources were given back. */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lvgl/src/drivers/display/drm/lv_linux_drm.c"

#define MAX 16

static uint32_t ids[MAX], encoder_ids[MAX], crtcs[MAX];
static drmModeConnector connectors[MAX];
static drmModeEncoder encoders[MAX];
static drmModeModeInfo modes[MAX][4];
static int count;
static int taken; /* connectors, encoders and resources handed out and not given back */

drmModeResPtr drmModeGetResources(int fd)
{
    static uint32_t crtc_ids[] = {181, 246};
    drmModeRes * res = calloc(1, sizeof(*res));
    (void)fd;
    res->count_connectors = count;
    res->connectors = ids;
    res->count_encoders = count;
    res->encoders = encoder_ids;
    res->count_crtcs = 2;
    res->crtcs = crtc_ids;
    taken++;
    return res;
}

void drmModeFreeResources(drmModeResPtr ptr)
{
    free(ptr);
    taken--;
}

drmModeConnectorPtr drmModeGetConnector(int fd, uint32_t connector_id)
{
    (void)fd;
    for(int i = 0; i < count; i++) {
        if(connectors[i].connector_id == connector_id) {
            drmModeConnector * c = malloc(sizeof(*c));
            *c = connectors[i];
            taken++;
            return c;
        }
    }
    return NULL;
}

void drmModeFreeConnector(drmModeConnectorPtr ptr)
{
    free(ptr);
    taken--;
}

drmModeEncoderPtr drmModeGetEncoder(int fd, uint32_t encoder_id)
{
    (void)fd;
    for(int i = 0; i < count; i++) {
        if(encoders[i].encoder_id == encoder_id) {
            drmModeEncoder * e = malloc(sizeof(*e));
            *e = encoders[i];
            taken++;
            return e;
        }
    }
    return NULL;
}

void drmModeFreeEncoder(drmModeEncoderPtr ptr)
{
    free(ptr);
    taken--;
}

int drmModeCreatePropertyBlob(int fd, const void * data, size_t size, uint32_t * id)
{
    (void)fd;
    (void)data;
    (void)size;
    *id = 1;
    return 0;
}

void * lv_memcpy(void * dst, const void * src, size_t len)
{
    return memcpy(dst, src, len);
}

void lv_log_add(lv_log_level_t level, const char * file, int line, const char * func,
                const char * format, ...)
{
    (void)level;
    (void)file;
    (void)line;
    (void)func;
    (void)format;
}

int main(int argc, char ** argv)
{
    int64_t wanted = -1;
    int i = 1;
    drm_dev_t dev;

    if(argc > 2 && strcmp(argv[1], "-c") == 0) {
        wanted = atoll(argv[2]);
        i = 3;
    }
    for(; i < argc && count < MAX; i++, count++) {
        unsigned id, type, n, enc, crtc;
        char state;
        if(sscanf(argv[i], "%u:%u:%c:%u:%u:%u", &id, &type, &state, &n, &enc, &crtc) != 6 || n > 4) {
            fprintf(stderr, "bad connector %s\n", argv[i]);
            return 2;
        }
        drmModeConnector * c = &connectors[count];
        ids[count] = id;
        c->connector_id = id;
        c->connector_type = type;
        c->connection = state == 'c' ? DRM_MODE_CONNECTED :
                        state == 'd' ? DRM_MODE_DISCONNECTED : DRM_MODE_UNKNOWNCONNECTION;
        c->count_modes = n;
        c->modes = modes[count];
        for(unsigned m = 0; m < n; m++) {
            modes[count][m].hdisplay = 1000 + id;
            modes[count][m].vdisplay = 2000 + m;
        }
        /* Its encoder: the current one, or else one it could use, free on CRTC 181 */
        encoder_ids[count] = enc ? enc : 1000 + id;
        crtcs[count] = enc ? crtc : 0;
        c->encoder_id = enc;
        c->count_encoders = 1;
        c->encoders = &encoder_ids[count];
        encoders[count].encoder_id = encoder_ids[count];
        encoders[count].crtc_id = crtcs[count];
        encoders[count].possible_crtcs = 1;
    }

    memset(&dev, 0, sizeof(dev));
    if(drm_find_connector(&dev, wanted) == 0)
        printf("connector %u crtc %u %ux%u\n", dev.conn_id, dev.crtc_id, dev.width, dev.height);
    else
        printf("none\n");
    if(taken == 0)
        printf("freed\n");
    return 0;
}
