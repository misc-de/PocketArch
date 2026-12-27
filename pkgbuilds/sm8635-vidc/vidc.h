/* SPDX-License-Identifier: MIT */
/* What the decoder and the encoder of sm8635-vidc share: Qualcomm's driver and its buffers */
#ifndef SM8635_VIDC_H
#define SM8635_VIDC_H

#include <linux/videodev2.h>

#include <gst/gst.h>

#define PACKAGE "sm8635-vidc"

/* The driver gives its two nodes these numbers itself (its base device number is 32) */
#define VIDC_DECODER_NODE "/dev/video32"
#define VIDC_ENCODER_NODE "/dev/video33"
#define VIDC_DECODER_CARD "msm_vidc_decoder"
#define VIDC_ENCODER_CARD "msm_vidc_encoder"
#define VIDC_HEAP_PATH    "/dev/dma_heap/system"

#define VIDC_OUT V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE
#define VIDC_CAP V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE

/* A dma-buf of the heap, mapped */
typedef struct {
	int fd; /* 0: none */
	guint8 *map;
	gsize size;
	gboolean queued;
} VidcBuffer;

int vidc_ioctl(int fd, unsigned long req, void *arg);
/* The node opened, -1 with errno when it is missing or not the driver's */
int vidc_open(const char *node, const char *card);
/* The node without the driver's name on it: FALSE */
gboolean vidc_present(const char *node, const char *card);
/* A new dma-buf, -1 with errno */
int vidc_heap_alloc(int heap, gsize size);
gboolean vidc_buffer_alloc(int heap, VidcBuffer *buf, gsize size);
void vidc_buffer_free(VidcBuffer *buf);
/* DMA_BUF_SYNC_*: before and after the CPU reads or writes a dma-buf */
void vidc_sync(int fd, guint64 flags);
int vidc_reqbufs(int fd, guint type, guint count);
gboolean vidc_stream(int fd, guint type, gboolean on);
gboolean vidc_queue(int fd, guint type, guint index, int dmabuf, gsize length, gsize used, guint64 timestamp_us);
/* Index of a dequeued buffer, or -1 with errno if none is ready */
int vidc_dequeue(int fd, guint type, gsize *used, guint64 *timestamp_us, guint32 *flags);

gboolean vidc_register_decoders(GstPlugin *plugin);
gboolean vidc_register_encoders(GstPlugin *plugin);

#endif
