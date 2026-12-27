/* SPDX-License-Identifier: MIT */
/*
 * The decoders of sm8635-vidc: H.264, H.265, VP9 and AV1, 8 and 10 bits.
 *
 * One frame is one access unit (the parser in front sees to it). The codec works in the streaming
 * thread: queueing input also collects the decoded pictures. Pictures are plain NV12 or P010,
 * decoded straight into the dma-bufs that go downstream; a buffer comes back to the pool when
 * downstream is done with it, and another one takes its place at the driver meanwhile.
 *
 * Each frame's number travels through the driver as its timestamp, spaced as the frames are in
 * the video: the driver derives the frame rate from the distances, and its clocks from that.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <string.h>
#include <unistd.h>

#include <linux/dma-buf.h>

#include <gst/allocators/allocators.h>
#include <gst/video/gstvideodecoder.h>
#include <gst/video/video.h>

#include "vidc.h"

GST_DEBUG_CATEGORY_STATIC(vidcdec_debug);
#define GST_CAT_DEFAULT vidcdec_debug

#define N_OUTPUT        8
#define MIN_OUTPUT_SIZE (4u * 1024 * 1024)
#define EXTRA_CAPTURE   2
#define MAX_BUFFERS     32
#define TIMEOUT_US      3000000
#define MAX_REORDER     64
#define V4L2_PIX_FMT_VIDC_AV1 v4l2_fourcc('A', 'V', '1', '0')
#ifndef V4L2_PIX_FMT_P010
#define V4L2_PIX_FMT_P010 v4l2_fourcc('P', '0', '1', '0')
#endif

typedef enum { CODEC_H264, CODEC_H265, CODEC_VP9, CODEC_AV1 } Codec;

typedef struct {
	const char *element, *type_name, *long_name;
	Codec codec;
	guint32 fourcc;
	const char *caps;
} CodecInfo;

#define SIZE "width=(int)[96,7680], height=(int)[96,7680]"
static const CodecInfo codecs[] = {
	{ "vidch264dec", "GstVidcH264Dec", "Qualcomm hardware H.264 decoder", CODEC_H264, V4L2_PIX_FMT_H264,
	  "video/x-h264, stream-format=(string)byte-stream, alignment=(string)au, "
	  "profile=(string){ constrained-baseline, baseline, main, high, constrained-high }, "
	  SIZE },
	{ "vidch265dec", "GstVidcH265Dec", "Qualcomm hardware H.265 decoder", CODEC_H265, V4L2_PIX_FMT_HEVC,
	  "video/x-h265, stream-format=(string)byte-stream, alignment=(string)au, "
	  "profile=(string){ main, main-10, main-still-picture }, " SIZE },
	{ "vidcvp9dec", "GstVidcVp9Dec", "Qualcomm hardware VP9 decoder", CODEC_VP9, V4L2_PIX_FMT_VP9,
	  "video/x-vp9, alignment=(string)super-frame, profile=(string){ 0, 2 }, " SIZE },
	{ "vidcav1dec", "GstVidcAv1Dec", "Qualcomm hardware AV1 decoder", CODEC_AV1, V4L2_PIX_FMT_VIDC_AV1,
	  "video/x-av1, stream-format=(string)obu-stream, alignment=(string)tu, profile=(string)main, " SIZE },
};

/* Where the driver puts the planes of a picture */
typedef struct {
	GstVideoFormat format;
	guint32 fourcc;
	guint width, height; /* visible */
	guint pitch, lines;  /* of the luma plane, padding included */
	gsize size;
} Layout;

typedef struct {
	GstVideoDecoder parent;

	GstVideoCodecState *input_state;
	int fd, heap;
	VidcBuffer out[N_OUTPUT];
	GstBufferPool *pool;
	GstBuffer *cap[MAX_BUFFERS]; /* at the driver */
	guint n_cap;
	gboolean out_on, cap_on, last;
	Layout layout;
	gboolean direct; /* the decoder's buffers go downstream as they are */
	guint64 frame_us; /* from one frame to the next */
	gint64 idle_us;   /* waited for the driver since it last had something */

	/* H.264/H.265 parameter sets, sent again after the device was reopened */
	GByteArray *headers;
	gboolean need_headers;
} GstVidcDec;

typedef struct {
	GstVideoDecoderClass parent_class;
	const CodecInfo *info;
} GstVidcDecClass;

#define VD(obj) ((GstVidcDec *)(obj))
#define VD_INFO(obj) (((GstVidcDecClass *)G_OBJECT_GET_CLASS(obj))->info)

static GstElementClass *parent_class;

/* ---- The pictures' buffers: dma-bufs of the heap with the driver's layout ---- */

typedef struct {
	GstBufferPool parent;
	int heap;
	GstAllocator *allocator;
	Layout layout;
} VidcPool;

typedef struct {
	GstBufferPoolClass parent_class;
} VidcPoolClass;

static GType vidc_pool_get_type(void);
G_DEFINE_TYPE(VidcPool, vidc_pool, GST_TYPE_BUFFER_POOL)

static GstFlowReturn vidc_pool_alloc_buffer(GstBufferPool *bpool, GstBuffer **buffer,
	GstBufferPoolAcquireParams *params)
{
	VidcPool *pool = (VidcPool *)bpool;
	const Layout *l = &pool->layout;
	int fd = vidc_heap_alloc(pool->heap, l->size);

	if (fd < 0) {
		GST_ERROR_OBJECT(pool, "allocating %zu bytes: %s", l->size, g_strerror(errno));
		return GST_FLOW_ERROR;
	}
	gsize offsets[GST_VIDEO_MAX_PLANES] = { 0, (gsize)l->pitch * l->lines };
	gint strides[GST_VIDEO_MAX_PLANES] = { l->pitch, l->pitch };
	*buffer = gst_buffer_new();
	gst_buffer_append_memory(*buffer, gst_dmabuf_allocator_alloc(pool->allocator, fd, l->size));
	gst_buffer_add_video_meta_full(*buffer, GST_VIDEO_FRAME_FLAG_NONE, l->format, l->width, l->height, 2,
		offsets, strides);
	return GST_FLOW_OK;
}

static void vidc_pool_finalize(GObject *object)
{
	VidcPool *pool = (VidcPool *)object;
	close(pool->heap);
	gst_object_unref(pool->allocator);
	G_OBJECT_CLASS(vidc_pool_parent_class)->finalize(object);
}

static void vidc_pool_class_init(VidcPoolClass *klass)
{
	G_OBJECT_CLASS(klass)->finalize = vidc_pool_finalize;
	GST_BUFFER_POOL_CLASS(klass)->alloc_buffer = vidc_pool_alloc_buffer;
}

static void vidc_pool_init(VidcPool *pool)
{
	pool->allocator = gst_dmabuf_allocator_new();
}

/* Active, without a limit: what downstream holds on to never stops the decoder */
static GstBufferPool *vidc_pool_new(int heap, const Layout *layout)
{
	VidcPool *pool = g_object_new(vidc_pool_get_type(), NULL);
	pool->heap = fcntl(heap, F_DUPFD_CLOEXEC, 0);
	pool->layout = *layout;
	GstBufferPool *bpool = gst_object_ref_sink(pool);
	GstStructure *config = gst_buffer_pool_get_config(bpool);
	gst_buffer_pool_config_set_params(config, NULL, layout->size, 0, 0);
	gst_buffer_pool_set_config(bpool, config);
	gst_buffer_pool_set_active(bpool, TRUE);
	return bpool;
}

/* ---- The device ---- */

static void release_capture(GstVidcDec *self)
{
	if (self->cap_on)
		vidc_stream(self->fd, VIDC_CAP, FALSE);
	self->cap_on = FALSE;
	if (self->n_cap)
		vidc_reqbufs(self->fd, VIDC_CAP, 0);
	for (guint i = 0; i < self->n_cap; i++)
		gst_clear_buffer(&self->cap[i]);
	self->n_cap = 0;
	if (self->pool)
		gst_buffer_pool_set_active(self->pool, FALSE);
	gst_clear_object(&self->pool);
}

static void device_close(GstVidcDec *self)
{
	if (self->fd < 0)
		return;
	release_capture(self);
	if (self->out_on)
		vidc_stream(self->fd, VIDC_OUT, FALSE);
	self->out_on = FALSE;
	vidc_reqbufs(self->fd, VIDC_OUT, 0);
	for (guint i = 0; i < N_OUTPUT; i++)
		vidc_buffer_free(&self->out[i]);
	close(self->fd);
	self->fd = -1;
	self->last = FALSE;
	self->need_headers = TRUE;
}

/* Opens the decoder for the stream; what failed is in errno, and the step in the result */
static const char *device_setup(GstVidcDec *self)
{
	static const guint events[] = { V4L2_EVENT_SOURCE_CHANGE, V4L2_EVENT_EOS };
	const CodecInfo *info = VD_INFO(self);
	const GstVideoInfo *vi = &self->input_state->info;
	guint width = MAX(GST_VIDEO_INFO_WIDTH(vi), 96), height = MAX(GST_VIDEO_INFO_HEIGHT(vi), 96);

	self->fd = vidc_open(VIDC_DECODER_NODE, VIDC_DECODER_CARD);
	if (self->fd < 0)
		return "opening " VIDC_DECODER_NODE;
	struct v4l2_format f = { .type = VIDC_OUT };
	f.fmt.pix_mp.pixelformat = info->fourcc;
	f.fmt.pix_mp.width = width;
	f.fmt.pix_mp.height = height;
	f.fmt.pix_mp.num_planes = 1;
	f.fmt.pix_mp.plane_fmt[0].sizeimage = MAX(MIN_OUTPUT_SIZE, width * height);
	errno = EINVAL;
	if (vidc_ioctl(self->fd, VIDIOC_S_FMT, &f) < 0 || f.fmt.pix_mp.pixelformat != info->fourcc)
		return "VIDIOC_S_FMT";
	gsize size = f.fmt.pix_mp.plane_fmt[0].sizeimage;
	for (guint i = 0; i < G_N_ELEMENTS(events); i++) {
		struct v4l2_event_subscription sub = { .type = events[i] };
		if (vidc_ioctl(self->fd, VIDIOC_SUBSCRIBE_EVENT, &sub) < 0)
			return "VIDIOC_SUBSCRIBE_EVENT";
	}
	errno = ENOMEM;
	if (vidc_reqbufs(self->fd, VIDC_OUT, N_OUTPUT) < N_OUTPUT)
		return "VIDIOC_REQBUFS";
	for (guint i = 0; i < N_OUTPUT; i++)
		if (!vidc_buffer_alloc(self->heap, &self->out[i], size))
			return "allocating input buffers";
	if (!vidc_stream(self->fd, VIDC_OUT, TRUE))
		return "VIDIOC_STREAMON";
	self->out_on = TRUE;
	return NULL;
}

static gboolean device_open(GstVidcDec *self)
{
	const char *failed = device_setup(self);
	if (failed) {
		GST_ELEMENT_ERROR(self, RESOURCE, OPEN_READ_WRITE, ("Cannot use the hardware video decoder"),
			("%s: %s", failed, g_strerror(errno)));
		device_close(self);
	}
	return !failed;
}

/* NV12, or P010 for 10 bits: what of the two the driver offers for this stream */
static gboolean choose_format(GstVidcDec *self, Layout *l)
{
	struct v4l2_fmtdesc d = { .type = VIDC_CAP };
	for (; vidc_ioctl(self->fd, VIDIOC_ENUM_FMT, &d) == 0; d.index++) {
		if (d.pixelformat != V4L2_PIX_FMT_NV12 && d.pixelformat != V4L2_PIX_FMT_P010)
			continue;
		l->fourcc = d.pixelformat;
		l->format = d.pixelformat == V4L2_PIX_FMT_NV12 ? GST_VIDEO_FORMAT_NV12 : GST_VIDEO_FORMAT_P010_10LE;
		return TRUE;
	}
	return FALSE;
}

/* The next picture buffer for the driver */
static gboolean queue_capture(GstVidcDec *self, guint index)
{
	if (gst_buffer_pool_acquire_buffer(self->pool, &self->cap[index], NULL) != GST_FLOW_OK)
		return FALSE;
	int fd = gst_dmabuf_memory_get_fd(gst_buffer_peek_memory(self->cap[index], 0));
	if (vidc_queue(self->fd, VIDC_CAP, index, fd, self->layout.size, 0, 0))
		return TRUE;
	GST_ERROR_OBJECT(self, "VIDIOC_QBUF of picture buffer %u: %s", index, g_strerror(errno));
	gst_clear_buffer(&self->cap[index]);
	return FALSE;
}

/* After a source change: buffers for the pictures and the caps downstream */
static gboolean setup_capture(GstVidcDec *self)
{
	GstVideoDecoder *dec = GST_VIDEO_DECODER(self);
	struct v4l2_format f = { .type = VIDC_CAP };
	struct v4l2_selection sel = { .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .target = V4L2_SEL_TGT_COMPOSE };
	struct v4l2_control min = { .id = V4L2_CID_MIN_BUFFERS_FOR_CAPTURE };
	Layout l = { 0 };

	release_capture(self);
	if (vidc_ioctl(self->fd, VIDIOC_G_FMT, &f) < 0 || !choose_format(self, &l))
		return FALSE;
	f.fmt.pix_mp.pixelformat = l.fourcc;
	if (vidc_ioctl(self->fd, VIDIOC_S_FMT, &f) < 0 || f.fmt.pix_mp.pixelformat != l.fourcc)
		return FALSE;
	l.width = f.fmt.pix_mp.width;
	l.height = f.fmt.pix_mp.height;
	l.pitch = f.fmt.pix_mp.plane_fmt[0].bytesperline;
	l.lines = f.fmt.pix_mp.height;
	l.size = GST_ROUND_UP_N((gsize)f.fmt.pix_mp.plane_fmt[0].sizeimage, 4096);
	if (vidc_ioctl(self->fd, VIDIOC_G_SELECTION, &sel) == 0 && sel.r.width && sel.r.height &&
	    sel.r.width <= l.width && sel.r.height <= l.height) {
		l.width = sel.r.width;
		l.height = sel.r.height;
	}
	if (l.size < (gsize)l.pitch * l.lines * 3 / 2)
		return FALSE;
	self->layout = l;

	guint n = 4;
	if (vidc_ioctl(self->fd, VIDIOC_G_CTRL, &min) == 0 && min.value > 0)
		n = min.value;
	int got = vidc_reqbufs(self->fd, VIDC_CAP, MIN(n + EXTRA_CAPTURE, MAX_BUFFERS));
	if (got <= 0)
		return FALSE;
	self->n_cap = MIN((guint)got, MAX_BUFFERS);
	self->pool = vidc_pool_new(self->heap, &l);
	for (guint i = 0; i < self->n_cap; i++)
		if (!queue_capture(self, i))
			return FALSE;
	if (!vidc_stream(self->fd, VIDC_CAP, TRUE))
		return FALSE;
	self->cap_on = TRUE;
	GST_INFO_OBJECT(self, "%s pictures %ux%u, pitch %u, %u lines, %u buffers of %zu bytes",
		gst_video_format_to_string(l.format), l.width, l.height, l.pitch, l.lines, self->n_cap, l.size);

	gst_video_codec_state_unref(gst_video_decoder_set_output_state(dec, l.format, l.width, l.height,
		self->input_state));
	return gst_video_decoder_negotiate(dec);
}

/* A decoded picture into a buffer of downstream's own */
static GstFlowReturn copy_picture(GstVidcDec *self, GstVideoCodecFrame *frame, GstBuffer *picture)
{
	GstVideoDecoder *dec = GST_VIDEO_DECODER(self);
	GstFlowReturn ret = gst_video_decoder_allocate_output_frame(dec, frame);
	if (ret != GST_FLOW_OK)
		return ret;
	GstVideoCodecState *state = gst_video_decoder_get_output_state(dec);
	GstVideoFrame from, to;
	ret = GST_FLOW_ERROR;
	if (gst_video_frame_map(&from, &state->info, picture, GST_MAP_READ)) {
		if (gst_video_frame_map(&to, &state->info, frame->output_buffer, GST_MAP_WRITE)) {
			if (gst_video_frame_copy(&to, &from))
				ret = GST_FLOW_OK;
			gst_video_frame_unmap(&to);
		}
		gst_video_frame_unmap(&from);
	}
	gst_video_codec_state_unref(state);
	return ret;
}

/* Frames whose picture never came (a broken stream) must not pile up: far behind the pictures
 * they are given up. */
static void drop_lost_frames(GstVidcDec *self, guint number)
{
	GstVideoDecoder *dec = GST_VIDEO_DECODER(self);
	GstVideoCodecFrame *oldest;
	while ((oldest = gst_video_decoder_get_oldest_frame(dec))) {
		if (oldest->system_frame_number + MAX_REORDER >= number) {
			gst_video_codec_frame_unref(oldest);
			return;
		}
		GST_DEBUG_OBJECT(self, "no picture for frame %u", oldest->system_frame_number);
		gst_video_decoder_release_frame(dec, oldest);
	}
}

/* Takes ownership of @picture */
static GstFlowReturn output_picture(GstVidcDec *self, GstBuffer *picture, gsize used, guint64 timestamp)
{
	GstVideoDecoder *dec = GST_VIDEO_DECODER(self);
	guint number = (timestamp + self->frame_us / 2) / self->frame_us;
	/* An empty buffer: the end, or a hidden picture that comes with a visible one (VP9, AV1) */
	GstVideoCodecFrame *frame = used ? gst_video_decoder_get_frame(dec, number) : NULL;
	GstFlowReturn ret = GST_FLOW_OK;

	if (!frame) {
		GST_LOG_OBJECT(self, "%zu bytes for frame %u, not shown", used, number);
		gst_buffer_unref(picture);
		return GST_FLOW_OK;
	}
	drop_lost_frames(self, number);
	/* the CPU must not see stale cache lines of the picture before */
	int fd = gst_dmabuf_memory_get_fd(gst_buffer_peek_memory(picture, 0));
	vidc_sync(fd, DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ);
	vidc_sync(fd, DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ);
	if (self->direct) {
		frame->output_buffer = picture;
	} else {
		ret = copy_picture(self, frame, picture);
		gst_buffer_unref(picture);
		if (ret != GST_FLOW_OK) {
			gst_video_decoder_release_frame(dec, frame);
			return ret;
		}
	}
	return gst_video_decoder_finish_frame(dec, frame);
}

/* Hands on the pictures that are ready, up to the one the driver marks as the last */
static GstFlowReturn collect_pictures(GstVidcDec *self)
{
	GstFlowReturn ret = GST_FLOW_OK;
	while (self->cap_on && !self->last && ret == GST_FLOW_OK) {
		gsize used;
		guint64 timestamp;
		guint32 flags;
		int i = vidc_dequeue(self->fd, VIDC_CAP, &used, &timestamp, &flags);
		if (i < 0 || (guint)i >= self->n_cap)
			break;
		self->last = (flags & V4L2_BUF_FLAG_LAST) != 0;
		ret = output_picture(self, g_steal_pointer(&self->cap[i]), used, timestamp);
		if (!self->last && !queue_capture(self, i)) {
			GST_ELEMENT_ERROR(self, STREAM, DECODE, ("The hardware video decoder failed"),
				("no picture buffer: %s", g_strerror(errno)));
			return GST_FLOW_ERROR;
		}
	}
	return ret;
}

/* A new size or depth: first the pictures from before, then buffers for the new ones */
static GstFlowReturn source_change(GstVidcDec *self)
{
	struct pollfd p = { .fd = self->fd, .events = POLLIN };
	GstFlowReturn ret = collect_pictures(self);
	while (self->cap_on && !self->last && ret == GST_FLOW_OK && poll(&p, 1, 200) > 0 && (p.revents & POLLIN))
		ret = collect_pictures(self);
	if (ret != GST_FLOW_OK)
		return ret;
	self->last = FALSE;
	if (setup_capture(self))
		return GST_FLOW_OK;
	GST_ELEMENT_ERROR(self, STREAM, FORMAT, ("The hardware decoder cannot decode this video"),
		("picture buffers: %s", g_strerror(errno)));
	return GST_FLOW_NOT_NEGOTIATED;
}

/* Handles what the device has ready; waits up to timeout ms for something. */
static GstFlowReturn process(GstVidcDec *self, int timeout)
{
	struct pollfd p = { .fd = self->fd, .events = POLLIN | POLLOUT | POLLPRI };
	GstFlowReturn ret = GST_FLOW_OK;
	gsize used;
	guint64 timestamp;
	guint32 flags;
	gint64 start = g_get_monotonic_time();
	int i;

	if (poll(&p, 1, timeout) < 0 && errno != EINTR)
		return GST_FLOW_ERROR;
	/* nothing but an error (nothing queued yet) comes back at once: do not spin */
	if ((p.revents & (POLLERR | POLLPRI | POLLIN | POLLOUT)) == POLLERR && timeout > 0)
		g_usleep(5000);
	/* only the driver's time counts: downstream may take as long as it likes for a picture */
	if (p.revents & (POLLPRI | POLLIN | POLLOUT))
		self->idle_us = 0;
	else
		self->idle_us += g_get_monotonic_time() - start;
	if (p.revents & POLLPRI) {
		struct v4l2_event ev;
		while (ret == GST_FLOW_OK && vidc_ioctl(self->fd, VIDIOC_DQEVENT, &ev) == 0)
			if (ev.type == V4L2_EVENT_SOURCE_CHANGE)
				ret = source_change(self);
		if (ret != GST_FLOW_OK)
			return ret;
	}
	while ((i = vidc_dequeue(self->fd, VIDC_OUT, &used, &timestamp, &flags)) >= 0)
		if (i < N_OUTPUT)
			self->out[i].queued = FALSE;
	return collect_pictures(self);
}

/* ---- The stream ---- */

/* Remembers SPS/PPS (and VPS) so that a reopened decoder can start at the next keyframe. */
static gboolean scan_headers(GstVidcDec *self, const guint8 *data, gsize size)
{
	Codec codec = VD_INFO(self)->codec;
	gsize i = 0;
	gboolean found = FALSE;

	if (codec != CODEC_H264 && codec != CODEC_H265)
		return FALSE;
	while (i + 3 < size) {
		if (data[i] || data[i + 1] || data[i + 2] != 1) {
			i++;
			continue;
		}
		gsize start = i > 0 && data[i - 1] == 0 ? i - 1 : i;
		gsize nal = i + 3, end = nal;
		guint type = codec == CODEC_H264 ? (data[nal] & 0x1f) : ((data[nal] >> 1) & 0x3f);
		/* the picture itself comes after its headers */
		if (codec == CODEC_H264 ? (type >= 1 && type <= 5) : type < 32)
			break;
		while (end + 3 <= size && (data[end] || data[end + 1] || data[end + 2] > 1))
			end++;
		if (end + 3 > size)
			end = size;
		if (codec == CODEC_H264 ? (type == 7 || type == 8) : (type >= 32 && type <= 34)) {
			if (!found)
				g_byte_array_set_size(self->headers, 0);
			g_byte_array_append(self->headers, data + start, end - start);
			found = TRUE;
		}
		i = end;
	}
	return found;
}

/* An input buffer the driver has read, NULL if none comes free in time */
static VidcBuffer *free_input(GstVidcDec *self, GstFlowReturn *ret)
{
	self->idle_us = 0;
	do {
		for (guint i = 0; i < N_OUTPUT; i++)
			if (!self->out[i].queued)
				return &self->out[i];
		*ret = process(self, 100);
	} while (*ret == GST_FLOW_OK && self->idle_us < TIMEOUT_US);
	if (*ret == GST_FLOW_OK) {
		GST_ELEMENT_ERROR(self, STREAM, DECODE, ("The hardware video decoder stopped"),
			("no input buffer free for %d ms", TIMEOUT_US / 1000));
		*ret = GST_FLOW_ERROR;
	}
	return NULL;
}

static GstFlowReturn queue_frame(GstVidcDec *self, GstVideoCodecFrame *frame, const GstMapInfo *map)
{
	GstFlowReturn ret = GST_FLOW_OK;
	gboolean has_headers = scan_headers(self, map->data, map->size);
	gsize prefix = self->need_headers && !has_headers ? self->headers->len : 0;
	VidcBuffer *buf = free_input(self, &ret);

	if (!buf)
		return ret;
	if (prefix + map->size > buf->size) {
		GST_ELEMENT_ERROR(self, STREAM, DECODE, ("A frame of %zu bytes is too large", map->size), (NULL));
		return GST_FLOW_ERROR;
	}
	vidc_sync(buf->fd, DMA_BUF_SYNC_START | DMA_BUF_SYNC_WRITE);
	if (prefix)
		memcpy(buf->map, self->headers->data, prefix);
	memcpy(buf->map + prefix, map->data, map->size);
	vidc_sync(buf->fd, DMA_BUF_SYNC_END | DMA_BUF_SYNC_WRITE);
	if (!vidc_queue(self->fd, VIDC_OUT, buf - self->out, buf->fd, buf->size, prefix + map->size,
	    frame->system_frame_number * self->frame_us)) {
		GST_ELEMENT_ERROR(self, STREAM, DECODE, ("The hardware video decoder refused data"),
			("VIDIOC_QBUF: %s", g_strerror(errno)));
		return GST_FLOW_ERROR;
	}
	buf->queued = TRUE;
	self->need_headers = FALSE;
	return process(self, 0);
}

static GstFlowReturn vidc_dec_handle_frame(GstVideoDecoder *dec, GstVideoCodecFrame *frame)
{
	GstVidcDec *self = VD(dec);
	GstFlowReturn ret = GST_FLOW_ERROR;
	GstMapInfo map;

	if ((self->fd >= 0 || device_open(self)) && gst_buffer_map(frame->input_buffer, &map, GST_MAP_READ)) {
		ret = queue_frame(self, frame, &map);
		gst_buffer_unmap(frame->input_buffer, &map);
	}
	gst_video_codec_frame_unref(frame);
	return ret;
}

static gboolean input_pending(GstVidcDec *self)
{
	for (guint i = 0; i < N_OUTPUT; i++)
		if (self->out[i].queued)
			return TRUE;
	return FALSE;
}

/* Lets the decoder hand out all pictures it still holds, then closes it. */
static GstFlowReturn drain_and_close(GstVidcDec *self)
{
	GstFlowReturn ret = GST_FLOW_OK;

	if (self->fd < 0)
		return GST_FLOW_OK;
	self->idle_us = 0;
	/* a video of a few frames ends before the driver has told the size */
	while (!self->cap_on && input_pending(self) && ret == GST_FLOW_OK && self->idle_us < TIMEOUT_US)
		ret = process(self, 100);
	if (self->cap_on && ret == GST_FLOW_OK) {
		struct v4l2_decoder_cmd cmd = { .cmd = V4L2_DEC_CMD_STOP };
		if (vidc_ioctl(self->fd, VIDIOC_DECODER_CMD, &cmd) == 0)
			while (!self->last && ret == GST_FLOW_OK && self->idle_us < TIMEOUT_US)
				ret = process(self, 100);
		if (!self->last && ret == GST_FLOW_OK)
			GST_WARNING_OBJECT(self, "the last picture did not come");
	}
	device_close(self);
	/* frames without a picture of their own */
	GList *frames = gst_video_decoder_get_frames(GST_VIDEO_DECODER(self));
	for (GList *l = frames; l; l = l->next)
		gst_video_decoder_release_frame(GST_VIDEO_DECODER(self), l->data);
	g_list_free(frames);
	return ret;
}

static GstFlowReturn vidc_dec_drain(GstVideoDecoder *dec)
{
	return drain_and_close(VD(dec));
}

static gboolean vidc_dec_flush(GstVideoDecoder *dec)
{
	/* opened again with the next frame */
	device_close(VD(dec));
	return TRUE;
}

static gboolean vidc_dec_decide_allocation(GstVideoDecoder *dec, GstQuery *query)
{
	GstVidcDec *self = VD(dec);
	const Layout *l = &self->layout;
	GstCaps *caps;
	GstVideoInfo info;

	gst_query_parse_allocation(query, &caps, NULL);
	/* our buffers fit when downstream reads the video meta or expects this very layout */
	self->direct = gst_query_find_allocation_meta(query, GST_VIDEO_META_API_TYPE, NULL) ||
		(caps && gst_video_info_from_caps(&info, caps) &&
		 (guint)GST_VIDEO_INFO_PLANE_STRIDE(&info, 0) == l->pitch &&
		 GST_VIDEO_INFO_PLANE_OFFSET(&info, 1) == (gsize)l->pitch * l->lines);
	GST_DEBUG_OBJECT(self, "%s", self->direct ? "pictures go on as they are" : "pictures are copied");
	return GST_VIDEO_DECODER_CLASS(parent_class)->decide_allocation(dec, query);
}

static gboolean vidc_dec_set_format(GstVideoDecoder *dec, GstVideoCodecState *state)
{
	GstVidcDec *self = VD(dec);
	const GstVideoInfo *vi = &state->info;
	const char *structure = gst_structure_get_string(gst_caps_get_structure(state->caps, 0),
		"coded-picture-structure");

	/* the driver has interlaced pictures only in its compressed format: for other decoders */
	if (g_strcmp0(structure, "field") == 0 || GST_VIDEO_INFO_IS_INTERLACED(vi)) {
		GST_WARNING_OBJECT(self, "interlaced video");
		return FALSE;
	}
	if (self->input_state) {
		if (gst_caps_is_equal(self->input_state->caps, state->caps))
			return TRUE;
		drain_and_close(self);
		gst_video_codec_state_unref(self->input_state);
	}
	self->input_state = gst_video_codec_state_ref(state);
	self->frame_us = 33333;
	if (GST_VIDEO_INFO_FPS_N(vi) > 0 && GST_VIDEO_INFO_FPS_D(vi) > 0)
		self->frame_us = CLAMP(gst_util_uint64_scale(G_USEC_PER_SEC, GST_VIDEO_INFO_FPS_D(vi),
			GST_VIDEO_INFO_FPS_N(vi)), 2083, G_USEC_PER_SEC);
	return TRUE;
}

/* Whether the decoder can be used at all shows here, while playbin still tries others */
static gboolean vidc_dec_open(GstVideoDecoder *dec)
{
	GstVidcDec *self = VD(dec);

	self->heap = open(VIDC_HEAP_PATH, O_RDONLY | O_CLOEXEC);
	if (self->heap < 0) {
		GST_ELEMENT_ERROR(self, RESOURCE, OPEN_READ, ("Cannot open %s", VIDC_HEAP_PATH),
			("%s", g_strerror(errno)));
		return FALSE;
	}
	if (vidc_present(VIDC_DECODER_NODE, VIDC_DECODER_CARD))
		return TRUE;
	GST_ELEMENT_ERROR(self, RESOURCE, OPEN_READ_WRITE, ("Cannot use the hardware video decoder"),
		("opening " VIDC_DECODER_NODE ": %s", g_strerror(errno)));
	close(self->heap);
	self->heap = -1;
	return FALSE;
}

static gboolean vidc_dec_close(GstVideoDecoder *dec)
{
	GstVidcDec *self = VD(dec);
	close(self->heap);
	self->heap = -1;
	return TRUE;
}

static gboolean vidc_dec_stop(GstVideoDecoder *dec)
{
	GstVidcDec *self = VD(dec);
	device_close(self);
	g_clear_pointer(&self->input_state, gst_video_codec_state_unref);
	g_byte_array_set_size(self->headers, 0);
	return TRUE;
}

static void vidc_dec_init(GTypeInstance *instance, gpointer klass)
{
	GstVidcDec *self = VD(instance);
	self->fd = self->heap = -1;
	self->need_headers = TRUE;
	self->headers = g_byte_array_new();
	gst_video_decoder_set_packetized(GST_VIDEO_DECODER(self), TRUE);
	gst_video_decoder_set_needs_format(GST_VIDEO_DECODER(self), TRUE);
}

static void vidc_dec_finalize(GObject *object)
{
	g_byte_array_unref(VD(object)->headers);
	G_OBJECT_CLASS(parent_class)->finalize(object);
}

static void vidc_dec_class_init(gpointer klass, gpointer data)
{
	GstElementClass *element_class = klass;
	GstVideoDecoderClass *dec_class = klass;
	const CodecInfo *info = data;

	parent_class = g_type_class_peek_parent(klass);
	((GstVidcDecClass *)klass)->info = info;
	G_OBJECT_CLASS(klass)->finalize = vidc_dec_finalize;
	gst_element_class_set_static_metadata(element_class, info->long_name, "Codec/Decoder/Video/Hardware",
		"Decodes video with Qualcomm's video core (msm_vidc)", "misc-de <misc-de@users.noreply.github.com>");
	gst_element_class_add_pad_template(element_class, gst_pad_template_new("sink", GST_PAD_SINK,
		GST_PAD_ALWAYS, gst_caps_from_string(info->caps)));
	gst_element_class_add_pad_template(element_class, gst_pad_template_new("src", GST_PAD_SRC,
		GST_PAD_ALWAYS, gst_caps_from_string("video/x-raw, format=(string){ NV12, P010_10LE }, "
			"width=(int)[1,8192], height=(int)[1,8192]")));
	dec_class->open = vidc_dec_open;
	dec_class->close = vidc_dec_close;
	dec_class->stop = vidc_dec_stop;
	dec_class->set_format = vidc_dec_set_format;
	dec_class->handle_frame = vidc_dec_handle_frame;
	dec_class->drain = vidc_dec_drain;
	dec_class->finish = vidc_dec_drain;
	dec_class->flush = vidc_dec_flush;
	dec_class->decide_allocation = vidc_dec_decide_allocation;
}

gboolean vidc_register_decoders(GstPlugin *plugin)
{
	GST_DEBUG_CATEGORY_INIT(vidcdec_debug, "vidcdec", 0, "Qualcomm hardware video decoder");
	if (!vidc_present(VIDC_DECODER_NODE, VIDC_DECODER_CARD))
		return TRUE;
	for (guint i = 0; i < G_N_ELEMENTS(codecs); i++) {
		GTypeInfo type_info = {
			.class_size = sizeof(GstVidcDecClass),
			.class_init = vidc_dec_class_init,
			.class_data = &codecs[i],
			.instance_size = sizeof(GstVidcDec),
			.instance_init = vidc_dec_init,
		};
		GType type = g_type_register_static(GST_TYPE_VIDEO_DECODER, codecs[i].type_name, &type_info, 0);
		/* above the software decoders and GStreamer's v4l2 ones, which fail on this driver */
		if (!gst_element_register(plugin, codecs[i].element, GST_RANK_PRIMARY + 2, type))
			return FALSE;
	}
	return TRUE;
}
