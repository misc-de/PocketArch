/* SPDX-License-Identifier: MIT */
/*
 * Hardware video decoding and encoding for GStreamer on Qualcomm phones with the msm_vidc driver
 * (Snapdragon 8s Gen 3, SM8635): the plugin, and what its decoder and encoder share.
 *
 * msm_vidc is a stateful V4L2 memory-to-memory codec, but GStreamer's v4l2 elements cannot use
 * it: the driver has no memory of its own, neither to map nor to export (V4L2_MEMORY_MMAP fails
 * with ENODEV), every buffer has to be a dma-buf the program brings along. These elements take
 * them from the system heap.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include <linux/dma-buf.h>
#include <linux/dma-heap.h>

#include "vidc.h"

int vidc_ioctl(int fd, unsigned long req, void *arg)
{
	int r;
	do
		r = ioctl(fd, req, arg);
	while (r < 0 && errno == EINTR);
	return r;
}

int vidc_open(const char *node, const char *card)
{
	struct v4l2_capability cap = { 0 };
	int fd = open(node, O_RDWR | O_NONBLOCK | O_CLOEXEC);
	if (fd < 0)
		return -1;
	if (vidc_ioctl(fd, VIDIOC_QUERYCAP, &cap) < 0 || strcmp((const char *)cap.card, card)) {
		close(fd);
		errno = ENODEV;
		return -1;
	}
	return fd;
}

gboolean vidc_present(const char *node, const char *card)
{
	int fd = vidc_open(node, card);
	if (fd < 0)
		return FALSE;
	close(fd);
	return TRUE;
}

int vidc_heap_alloc(int heap, gsize size)
{
	struct dma_heap_allocation_data a = { .len = size, .fd_flags = O_RDWR | O_CLOEXEC };
	return vidc_ioctl(heap, DMA_HEAP_IOCTL_ALLOC, &a) < 0 ? -1 : (int)a.fd;
}

gboolean vidc_buffer_alloc(int heap, VidcBuffer *buf, gsize size)
{
	int fd = vidc_heap_alloc(heap, size);
	if (fd < 0)
		return FALSE;
	void *map = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	if (map == MAP_FAILED) {
		close(fd);
		return FALSE;
	}
	*buf = (VidcBuffer){ .fd = fd, .map = map, .size = size };
	return TRUE;
}

void vidc_buffer_free(VidcBuffer *buf)
{
	if (buf->map)
		munmap(buf->map, buf->size);
	if (buf->fd > 0)
		close(buf->fd);
	memset(buf, 0, sizeof(*buf));
}

void vidc_sync(int fd, guint64 flags)
{
	struct dma_buf_sync s = { flags };
	vidc_ioctl(fd, DMA_BUF_IOCTL_SYNC, &s);
}

int vidc_reqbufs(int fd, guint type, guint count)
{
	struct v4l2_requestbuffers r = { .count = count, .type = type, .memory = V4L2_MEMORY_DMABUF };
	return vidc_ioctl(fd, VIDIOC_REQBUFS, &r) < 0 ? -1 : (int)r.count;
}

gboolean vidc_stream(int fd, guint type, gboolean on)
{
	int t = type;
	return vidc_ioctl(fd, on ? VIDIOC_STREAMON : VIDIOC_STREAMOFF, &t) == 0;
}

gboolean vidc_queue(int fd, guint type, guint index, int dmabuf, gsize length, gsize used, guint64 timestamp_us)
{
	struct v4l2_plane plane = { .bytesused = used, .length = length, .m.fd = dmabuf };
	struct v4l2_buffer b = {
		.index = index, .type = type, .memory = V4L2_MEMORY_DMABUF, .m.planes = &plane, .length = 1,
		.timestamp = { .tv_sec = timestamp_us / G_USEC_PER_SEC, .tv_usec = timestamp_us % G_USEC_PER_SEC },
	};
	return vidc_ioctl(fd, VIDIOC_QBUF, &b) == 0;
}

int vidc_dequeue(int fd, guint type, gsize *used, guint64 *timestamp_us, guint32 *flags)
{
	struct v4l2_plane plane = { 0 };
	struct v4l2_buffer b = { .type = type, .memory = V4L2_MEMORY_DMABUF, .m.planes = &plane, .length = 1 };
	if (vidc_ioctl(fd, VIDIOC_DQBUF, &b) < 0)
		return -1;
	*used = plane.bytesused > plane.data_offset ? plane.bytesused : 0;
	*timestamp_us = b.timestamp.tv_sec * (guint64)G_USEC_PER_SEC + b.timestamp.tv_usec;
	*flags = b.flags;
	return b.index;
}

static gboolean plugin_init(GstPlugin *plugin)
{
	/* only where the driver is: elsewhere the plugin registers nothing */
	gst_plugin_add_dependency_simple(plugin, NULL, "/dev", "video32,video33", GST_PLUGIN_DEPENDENCY_FLAG_NONE);
	return vidc_register_decoders(plugin) && vidc_register_encoders(plugin);
}

GST_PLUGIN_DEFINE(GST_VERSION_MAJOR, GST_VERSION_MINOR, msmvidc,
	"Hardware video decoding and encoding with Qualcomm's msm_vidc", plugin_init, "0.1", "MIT/X11",
	PACKAGE, "https://github.com/misc-de/PocketArch")
