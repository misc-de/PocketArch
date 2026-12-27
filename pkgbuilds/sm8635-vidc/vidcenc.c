/* SPDX-License-Identifier: MIT */
/*
 * The encoders of sm8635-vidc: vidch264enc and vidch265enc, one encoder with two codecs.
 *
 * Frames are copied into dma-bufs with the layout the driver asks for; the bitstream comes in
 * dma-bufs of ours as well. With the parameter sets joined to the key frames every picture is one
 * buffer, in the order of the frames (no B frames). The driver paces its rate control by the
 * timestamps, so they are the frames' own.
 *
 * The bit rates by default are the ones of Android's camcorder profiles on this chip: H.264 up to
 * 1080p, H.265 for 4K. H.265 takes half of the H.264 rates below 4K, as it needs about half the
 * bits for the same picture.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <string.h>
#include <unistd.h>

#include <linux/dma-buf.h>

#include <gst/video/gstvideoencoder.h>
#include <gst/video/video.h>

#include "vidc.h"

GST_DEBUG_CATEGORY_STATIC(vidcenc_debug);
#define GST_CAT_DEFAULT vidcenc_debug

#define N_INPUT     6
#define N_BITSTREAM 6
#define TIMEOUT_US  2000000

enum { PROP_0, PROP_BITRATE, PROP_KEY_INT_MAX };

/* Up to which size and rate (macroblocks a second) a level goes */
typedef struct {
	guint area, rate;
	int h264, h265;
} Level;

static const Level levels[] = {
	{ 1280 * 720, 108000, V4L2_MPEG_VIDEO_H264_LEVEL_3_1, V4L2_MPEG_VIDEO_HEVC_LEVEL_3_1 },
	{ 2048 * 1088, 245760, V4L2_MPEG_VIDEO_H264_LEVEL_4_1, V4L2_MPEG_VIDEO_HEVC_LEVEL_4_1 },
	{ 4096 * 2176, 983040, V4L2_MPEG_VIDEO_H264_LEVEL_5_1, V4L2_MPEG_VIDEO_HEVC_LEVEL_5_1 },
	/* H.265's 5.1 goes on to 4K at 60 fps, and the encoder has none above it */
	{ G_MAXUINT, G_MAXUINT, V4L2_MPEG_VIDEO_H264_LEVEL_5_2, V4L2_MPEG_VIDEO_HEVC_LEVEL_5_1 },
};

typedef struct {
	const char *name;
	int value;
} Choice;

/* Best first: the first one downstream takes */
static const Choice h264_profiles[] = {
	{ "high", V4L2_MPEG_VIDEO_H264_PROFILE_HIGH },
	{ "main", V4L2_MPEG_VIDEO_H264_PROFILE_MAIN },
	{ "constrained-baseline", V4L2_MPEG_VIDEO_H264_PROFILE_CONSTRAINED_BASELINE },
	{ "baseline", V4L2_MPEG_VIDEO_H264_PROFILE_BASELINE },
	{ NULL },
};
static const Choice h264_levels[] = {
	{ "3", V4L2_MPEG_VIDEO_H264_LEVEL_3_0 },   { "3.1", V4L2_MPEG_VIDEO_H264_LEVEL_3_1 },
	{ "3.2", V4L2_MPEG_VIDEO_H264_LEVEL_3_2 }, { "4", V4L2_MPEG_VIDEO_H264_LEVEL_4_0 },
	{ "4.1", V4L2_MPEG_VIDEO_H264_LEVEL_4_1 }, { "4.2", V4L2_MPEG_VIDEO_H264_LEVEL_4_2 },
	{ "5", V4L2_MPEG_VIDEO_H264_LEVEL_5_0 },   { "5.1", V4L2_MPEG_VIDEO_H264_LEVEL_5_1 },
	{ "5.2", V4L2_MPEG_VIDEO_H264_LEVEL_5_2 }, { NULL },
};
static const Choice h265_profiles[] = { { "main", V4L2_MPEG_VIDEO_HEVC_PROFILE_MAIN }, { NULL } };
static const Choice h265_levels[] = { { NULL } };

/* What one codec asks of the encoder; bit rates by the shorter side: 720, 1080, larger */
typedef struct {
	const char *element, *type_name, *long_name;
	guint32 pixelformat;
	const char *caps;
	guint32 profile_id;
	const Choice *profiles;
	guint32 level_id;
	const Choice *levels;
	guint bitrates[3];
	const char *bitrate_blurb;
} VencCodec;

static const VencCodec codecs[] = {
	{ "vidch264enc", "GstVidcH264Enc", "Qualcomm hardware H.264 encoder", V4L2_PIX_FMT_H264,
	  "video/x-h264, stream-format=(string)byte-stream, alignment=(string)au, "
	  "profile=(string){ high, main, constrained-baseline, baseline }",
	  V4L2_CID_MPEG_VIDEO_H264_PROFILE, h264_profiles, V4L2_CID_MPEG_VIDEO_H264_LEVEL, h264_levels,
	  { 14000000, 20000000, 50000000 }, "Bit rate in kbit/s, 0: 14, 20 or 50 Mbit/s by size" },
	{ "vidch265enc", "GstVidcH265Enc", "Qualcomm hardware H.265 encoder", V4L2_PIX_FMT_HEVC,
	  "video/x-h265, stream-format=(string)byte-stream, alignment=(string)au, profile=(string)main",
	  V4L2_CID_MPEG_VIDEO_HEVC_PROFILE, h265_profiles, V4L2_CID_MPEG_VIDEO_HEVC_LEVEL, h265_levels,
	  { 7000000, 10000000, 35000000 }, "Bit rate in kbit/s, 0: 7, 10 or 35 Mbit/s by size" },
};

typedef struct {
	GstVideoEncoder parent;

	guint bitrate;	    /* kbit/s, 0: by size */
	guint key_int_max;  /* frames between key frames, 0: one second */

	int heap, fd;
	GstVideoCodecState *input_state;
	const Choice *profile, *level; /* as downstream takes them; level NULL: by size */
	guint width, height, pitch, lines;
	VidcBuffer in[N_INPUT], bs[N_BITSTREAM];
	guint pending;      /* frames queued whose pictures have not come back */
	guint64 last_us;    /* timestamp of the last frame queued */
	gint64 idle_us;     /* waited for the driver since it last had something */
} GstVidcEnc;

typedef struct {
	GstVideoEncoderClass parent_class;
	const VencCodec *codec;
} GstVidcEncClass;

#define VE(obj) ((GstVidcEnc *)(obj))
#define VE_CODEC(obj) (((GstVidcEncClass *)G_OBJECT_GET_CLASS(obj))->codec)

static guint bitrate_for(GstVidcEnc *self)
{
	guint side = MIN(self->width, self->height);
	if (self->bitrate)
		return MIN(self->bitrate, 160000u) * 1000;
	return VE_CODEC(self)->bitrates[side <= 720 ? 0 : side <= 1088 ? 1 : 2];
}

static const Level *level_for(guint width, guint height, guint fps)
{
	guint area = width * height, rate = ((width + 15) / 16) * ((height + 15) / 16) * fps;
	const Level *l = levels;
	while (area > l->area || rate > l->rate)
		l++;
	return l;
}

static void set_control(GstVidcEnc *self, guint id, int value, const char *what)
{
	struct v4l2_control c = { .id = id, .value = value };
	if (vidc_ioctl(self->fd, VIDIOC_S_CTRL, &c) < 0)
		GST_WARNING_OBJECT(self, "%s %d: %s", what, value, g_strerror(errno));
}

static void device_close(GstVidcEnc *self)
{
	if (self->fd < 0)
		return;
	vidc_stream(self->fd, VIDC_OUT, FALSE);
	vidc_stream(self->fd, VIDC_CAP, FALSE);
	vidc_reqbufs(self->fd, VIDC_OUT, 0);
	vidc_reqbufs(self->fd, VIDC_CAP, 0);
	for (guint i = 0; i < N_INPUT; i++)
		vidc_buffer_free(&self->in[i]);
	for (guint i = 0; i < N_BITSTREAM; i++)
		vidc_buffer_free(&self->bs[i]);
	self->pending = 0;
	close(self->fd);
	self->fd = -1;
}

/* Opens and sets up the encoder for the input format. NULL, or the step that failed with errno */
static const char *device_setup(GstVidcEnc *self)
{
	const VencCodec *codec = VE_CODEC(self);
	const GstVideoInfo *info = &self->input_state->info;
	guint32 raw = GST_VIDEO_INFO_FORMAT(info) == GST_VIDEO_FORMAT_NV21 ? V4L2_PIX_FMT_NV21 : V4L2_PIX_FMT_NV12;
	guint fps_n = 30, fps_d = 1;

	self->width = GST_VIDEO_INFO_WIDTH(info);
	self->height = GST_VIDEO_INFO_HEIGHT(info);
	if (GST_VIDEO_INFO_FPS_N(info) > 0 && GST_VIDEO_INFO_FPS_D(info) > 0) {
		fps_n = GST_VIDEO_INFO_FPS_N(info);
		fps_d = GST_VIDEO_INFO_FPS_D(info);
	}
	guint fps = MAX(1, (fps_n + fps_d - 1) / fps_d);

	self->fd = vidc_open(VIDC_ENCODER_NODE, VIDC_ENCODER_CARD);
	if (self->fd < 0)
		return "opening " VIDC_ENCODER_NODE;

	struct v4l2_format cf = { .type = VIDC_CAP };
	cf.fmt.pix_mp.pixelformat = codec->pixelformat;
	cf.fmt.pix_mp.width = self->width;
	cf.fmt.pix_mp.height = self->height;
	cf.fmt.pix_mp.num_planes = 1;
	cf.fmt.pix_mp.plane_fmt[0].sizeimage = MAX(self->width * self->height, 4u << 20);
	errno = EINVAL;
	if (vidc_ioctl(self->fd, VIDIOC_S_FMT, &cf) < 0 || cf.fmt.pix_mp.pixelformat != codec->pixelformat)
		return "VIDIOC_S_FMT (bitstream)";
	struct v4l2_format of = { .type = VIDC_OUT };
	of.fmt.pix_mp.pixelformat = raw;
	of.fmt.pix_mp.width = self->width;
	of.fmt.pix_mp.height = self->height;
	of.fmt.pix_mp.num_planes = 1;
	errno = EINVAL;
	if (vidc_ioctl(self->fd, VIDIOC_S_FMT, &of) < 0 || of.fmt.pix_mp.pixelformat != raw)
		return "VIDIOC_S_FMT (frames)";
	self->pitch = of.fmt.pix_mp.plane_fmt[0].bytesperline;
	/* the format names the visible lines only; the chroma plane starts after the padded ones */
	self->lines = GST_ROUND_UP_32(of.fmt.pix_mp.height);
	gsize frame_size = of.fmt.pix_mp.plane_fmt[0].sizeimage;
	errno = EINVAL;
	if (self->pitch < self->width || frame_size < (gsize)self->pitch * self->lines * 3 / 2)
		return "the frame layout";
	/* the size without the padding: the driver takes the padded one else */
	struct v4l2_selection sel = { .type = V4L2_BUF_TYPE_VIDEO_OUTPUT, .target = V4L2_SEL_TGT_CROP,
				      .r = { .width = self->width, .height = self->height } };
	if (vidc_ioctl(self->fd, VIDIOC_S_SELECTION, &sel) < 0)
		return "VIDIOC_S_SELECTION";

	struct v4l2_streamparm parm = { .type = VIDC_OUT };
	parm.parm.output.timeperframe = (struct v4l2_fract){ fps_d, fps_n };
	if (vidc_ioctl(self->fd, VIDIOC_S_PARM, &parm) < 0)
		GST_WARNING_OBJECT(self, "frame rate %u/%u: %s", fps_n, fps_d, g_strerror(errno));
	const Level *level = level_for(self->width, self->height, fps);
	set_control(self, codec->profile_id, self->profile->value, "profile");
	set_control(self, codec->level_id, self->level ? self->level->value :
		    codec->pixelformat == V4L2_PIX_FMT_H264 ? level->h264 : level->h265, "level");
	set_control(self, V4L2_CID_MPEG_VIDEO_BITRATE, (int)bitrate_for(self), "bit rate");
	set_control(self, V4L2_CID_MPEG_VIDEO_HEADER_MODE, V4L2_MPEG_VIDEO_HEADER_MODE_JOINED_WITH_1ST_FRAME,
		    "header mode");
	set_control(self, V4L2_CID_MPEG_VIDEO_PREPEND_SPSPPS_TO_IDR, 1, "headers with every key frame");
	/* the driver counts the P frames in between */
	set_control(self, V4L2_CID_MPEG_VIDEO_GOP_SIZE, (int)(self->key_int_max ? self->key_int_max : fps) - 1,
		    "key frame interval");

	/* the settings above may ask for larger bitstream buffers */
	if (vidc_ioctl(self->fd, VIDIOC_G_FMT, &cf) < 0)
		return "VIDIOC_G_FMT";
	gsize bs_size = cf.fmt.pix_mp.plane_fmt[0].sizeimage;
	errno = ENOMEM;
	if (vidc_reqbufs(self->fd, VIDC_OUT, N_INPUT) < N_INPUT || vidc_reqbufs(self->fd, VIDC_CAP, N_BITSTREAM) < N_BITSTREAM)
		return "VIDIOC_REQBUFS";
	for (guint i = 0; i < N_INPUT; i++)
		if (!vidc_buffer_alloc(self->heap, &self->in[i], frame_size))
			return "allocating frame buffers";
	for (guint i = 0; i < N_BITSTREAM; i++)
		if (!vidc_buffer_alloc(self->heap, &self->bs[i], bs_size))
			return "allocating bitstream buffers";
	for (guint i = 0; i < N_BITSTREAM; i++)
		if (!vidc_queue(self->fd, VIDC_CAP, i, self->bs[i].fd, self->bs[i].size, 0, 0))
			return "VIDIOC_QBUF";
	if (!vidc_stream(self->fd, VIDC_OUT, TRUE) || !vidc_stream(self->fd, VIDC_CAP, TRUE))
		return "VIDIOC_STREAMON";
	GST_INFO_OBJECT(self, "%ux%u, pitch %u, %u lines, %u fps, %u kbit/s", self->width, self->height, self->pitch,
			self->lines, fps, bitrate_for(self) / 1000);
	return NULL;
}

static gboolean device_open(GstVidcEnc *self)
{
	const char *failed = device_setup(self);
	if (failed) {
		GST_ELEMENT_ERROR(self, RESOURCE, OPEN_READ_WRITE, ("Cannot use the hardware video encoder"),
				  ("%s: %s", failed, g_strerror(errno)));
		device_close(self);
	}
	return !failed;
}

/* The frame that was queued with this timestamp */
static GstVideoCodecFrame *frame_for(GstVidcEnc *self, guint64 timestamp)
{
	GstVideoCodecFrame *found = NULL;
	GList *frames = gst_video_encoder_get_frames(GST_VIDEO_ENCODER(self));
	for (GList *l = frames; l; l = l->next) {
		const guint64 *queued = gst_video_codec_frame_get_user_data(l->data);
		if (!found && queued && *queued == timestamp)
			found = l->data;
		else
			gst_video_codec_frame_unref(l->data);
	}
	g_list_free(frames);
	return found;
}

/* A picture of the encoder: on to the muxer */
static GstFlowReturn output_picture(GstVidcEnc *self, const VidcBuffer *bs, gsize used, guint64 timestamp, guint32 flags)
{
	GstVideoCodecFrame *frame = used ? frame_for(self, timestamp) : NULL;
	if (!frame) {
		GST_DEBUG_OBJECT(self, "%zu bytes for an unknown frame", used);
		return GST_FLOW_OK;
	}
	vidc_sync(bs->fd, DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ);
	frame->output_buffer = gst_buffer_new_memdup(bs->map, MIN(used, bs->size));
	vidc_sync(bs->fd, DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ);
	if (flags & V4L2_BUF_FLAG_KEYFRAME)
		GST_VIDEO_CODEC_FRAME_SET_SYNC_POINT(frame);
	else
		GST_VIDEO_CODEC_FRAME_UNSET_SYNC_POINT(frame);
	self->pending--;
	return gst_video_encoder_finish_frame(GST_VIDEO_ENCODER(self), frame);
}

/* Takes what the encoder has done: frames it no longer reads, pictures it made. Waits up to
 * timeout ms for something when nothing is ready. */
static GstFlowReturn process(GstVidcEnc *self, int timeout)
{
	struct pollfd p = { .fd = self->fd, .events = POLLIN | POLLOUT };
	GstFlowReturn ret = GST_FLOW_OK;
	gsize used;
	guint64 timestamp;
	guint32 flags;
	gint64 start = g_get_monotonic_time();
	int i;

	if (poll(&p, 1, timeout) < 0 && errno != EINTR)
		return GST_FLOW_ERROR;
	/* only the driver's time counts, not what downstream takes for a picture */
	if (p.revents & (POLLIN | POLLOUT))
		self->idle_us = 0;
	else
		self->idle_us += g_get_monotonic_time() - start;
	if (p.revents & POLLERR) {
		GST_ELEMENT_ERROR(self, STREAM, ENCODE, ("The hardware video encoder failed"), (NULL));
		return GST_FLOW_ERROR;
	}
	while ((i = vidc_dequeue(self->fd, VIDC_OUT, &used, &timestamp, &flags)) >= 0)
		if (i < N_INPUT)
			self->in[i].queued = FALSE;
	while (ret == GST_FLOW_OK && (i = vidc_dequeue(self->fd, VIDC_CAP, &used, &timestamp, &flags)) >= 0) {
		if (i >= N_BITSTREAM)
			continue;
		ret = output_picture(self, &self->bs[i], used, timestamp, flags);
		if (!vidc_queue(self->fd, VIDC_CAP, i, self->bs[i].fd, self->bs[i].size, 0, 0)) {
			GST_ELEMENT_ERROR(self, STREAM, ENCODE, ("The hardware video encoder failed"),
					  ("VIDIOC_QBUF: %s", g_strerror(errno)));
			return GST_FLOW_ERROR;
		}
	}
	return ret;
}

/* A frame buffer the encoder has read, NULL if none comes free in time */
static VidcBuffer *free_input(GstVidcEnc *self, GstFlowReturn *ret)
{
	self->idle_us = 0;
	do {
		for (guint i = 0; i < N_INPUT; i++)
			if (!self->in[i].queued)
				return &self->in[i];
		*ret = process(self, 100);
	} while (*ret == GST_FLOW_OK && self->idle_us < TIMEOUT_US);
	if (*ret == GST_FLOW_OK) {
		GST_ELEMENT_ERROR(self, STREAM, ENCODE, ("The hardware video encoder stopped"),
				  ("no frame buffer free for %d ms", TIMEOUT_US / 1000));
		*ret = GST_FLOW_ERROR;
	}
	return NULL;
}

/* Copies a frame into a free buffer and queues it */
static GstFlowReturn queue_frame(GstVidcEnc *self, GstVideoCodecFrame *frame)
{
	GstFlowReturn ret = GST_FLOW_OK;
	VidcBuffer *in = free_input(self, &ret);
	GstVideoFrame vf;

	if (!in)
		return ret;
	if (!gst_video_frame_map(&vf, &self->input_state->info, frame->input_buffer, GST_MAP_READ)) {
		GST_ELEMENT_ERROR(self, STREAM, ENCODE, ("Cannot read the frame"), (NULL));
		return GST_FLOW_ERROR;
	}
	vidc_sync(in->fd, DMA_BUF_SYNC_START | DMA_BUF_SYNC_WRITE);
	guint8 *dst = in->map;
	for (guint p = 0; p < 2; p++) {
		const guint8 *src = GST_VIDEO_FRAME_PLANE_DATA(&vf, p);
		gint stride = GST_VIDEO_FRAME_PLANE_STRIDE(&vf, p);
		guint rows = p ? (self->height + 1) / 2 : self->height;
		for (guint y = 0; y < rows; y++)
			memcpy(dst + (gsize)y * self->pitch, src + (gsize)y * stride, GST_ROUND_UP_N(self->width, 1 + p));
		dst += (gsize)self->pitch * self->lines;
	}
	vidc_sync(in->fd, DMA_BUF_SYNC_END | DMA_BUF_SYNC_WRITE);
	gst_video_frame_unmap(&vf);

	if (GST_VIDEO_CODEC_FRAME_IS_FORCE_KEYFRAME(frame))
		set_control(self, V4L2_CID_MPEG_VIDEO_FORCE_KEY_FRAME, 1, "key frame");
	/* each frame its own, later than the one before: its picture is found by it */
	guint64 us = GST_CLOCK_TIME_IS_VALID(frame->pts) ? frame->pts / 1000 : 0;
	us = MAX(us, self->last_us + 1);
	if (!vidc_queue(self->fd, VIDC_OUT, in - self->in, in->fd, in->size, in->size, us)) {
		GST_ELEMENT_ERROR(self, STREAM, ENCODE, ("The hardware video encoder refused a frame"),
				  ("VIDIOC_QBUF: %s", g_strerror(errno)));
		return GST_FLOW_ERROR;
	}
	gst_video_codec_frame_set_user_data(frame, g_memdup2(&us, sizeof(us)), g_free);
	self->last_us = us;
	in->queued = TRUE;
	self->pending++;
	return process(self, 0);
}

static GstFlowReturn vidc_enc_handle_frame(GstVideoEncoder *enc, GstVideoCodecFrame *frame)
{
	GstVidcEnc *self = VE(enc);
	GstFlowReturn ret = self->fd >= 0 || device_open(self) ? queue_frame(self, frame) : GST_FLOW_ERROR;
	gst_video_codec_frame_unref(frame);
	return ret;
}

/* Waits for the pictures of all frames queued */
static GstFlowReturn vidc_enc_finish(GstVideoEncoder *enc)
{
	GstVidcEnc *self = VE(enc);
	GstFlowReturn ret = GST_FLOW_OK;
	self->idle_us = 0;
	while (self->fd >= 0 && self->pending > 0 && ret == GST_FLOW_OK && self->idle_us < TIMEOUT_US)
		ret = process(self, 100);
	if (self->pending > 0 && ret == GST_FLOW_OK)
		GST_WARNING_OBJECT(self, "%u pictures did not come", self->pending);
	return ret;
}

static const Choice *find_choice(const Choice *c, const char *name)
{
	while (c->name && g_strcmp0(c->name, name))
		c++;
	return c->name ? c : NULL;
}

/* The profile and level downstream takes, NULL if it takes none of ours. A screen cast asks for
 * the ones its TV knows, a recording leaves both to the encoder. */
static GstCaps *choose_output(GstVidcEnc *self)
{
	const VencCodec *codec = VE_CODEC(self);
	GstPad *pad = GST_VIDEO_ENCODER_SRC_PAD(self);
	GstCaps *caps = gst_pad_get_allowed_caps(pad);

	if (!caps)
		caps = gst_pad_get_pad_template_caps(pad);
	if (gst_caps_is_empty(caps)) {
		gst_caps_unref(caps);
		return NULL;
	}
	caps = gst_caps_fixate(caps);
	const GstStructure *s = gst_caps_get_structure(caps, 0);
	const char *level = gst_structure_get_string(s, "level");
	self->profile = find_choice(codec->profiles, gst_structure_get_string(s, "profile"));
	self->level = find_choice(codec->levels, level);
	gst_caps_unref(caps);
	if (level && !self->level) {
		GST_WARNING_OBJECT(self, "level %s asked for", level);
		return NULL;
	}
	caps = gst_caps_from_string(codec->caps);
	gst_caps_set_simple(caps, "profile", G_TYPE_STRING, self->profile->name, NULL);
	if (self->level)
		gst_caps_set_simple(caps, "level", G_TYPE_STRING, self->level->name, NULL);
	return caps;
}

static gboolean vidc_enc_set_format(GstVideoEncoder *enc, GstVideoCodecState *state)
{
	GstVidcEnc *self = VE(enc);

	/* A new format: what is queued goes out first, the device opens again with the next frame */
	vidc_enc_finish(enc);
	device_close(self);
	g_clear_pointer(&self->input_state, gst_video_codec_state_unref);
	self->input_state = gst_video_codec_state_ref(state);
	GstCaps *caps = choose_output(self);
	if (!caps)
		return FALSE;
	gst_video_codec_state_unref(gst_video_encoder_set_output_state(enc, caps, state));
	return gst_video_encoder_negotiate(enc);
}

static gboolean vidc_enc_propose_allocation(GstVideoEncoder *enc, GstQuery *query)
{
	/* frames with lines longer than the picture are fine, no need to copy them first */
	gst_query_add_allocation_meta(query, GST_VIDEO_META_API_TYPE, NULL);
	return TRUE;
}

static gboolean vidc_enc_flush(GstVideoEncoder *enc)
{
	device_close(VE(enc));
	return TRUE;
}

static gboolean vidc_enc_start(GstVideoEncoder *enc)
{
	GstVidcEnc *self = VE(enc);
	self->last_us = 0;
	self->heap = open(VIDC_HEAP_PATH, O_RDONLY | O_CLOEXEC);
	if (self->heap >= 0)
		return TRUE;
	GST_ELEMENT_ERROR(self, RESOURCE, OPEN_READ, ("Cannot open %s", VIDC_HEAP_PATH), ("%s", g_strerror(errno)));
	return FALSE;
}

static gboolean vidc_enc_stop(GstVideoEncoder *enc)
{
	GstVidcEnc *self = VE(enc);
	device_close(self);
	g_clear_pointer(&self->input_state, gst_video_codec_state_unref);
	close(self->heap);
	self->heap = -1;
	return TRUE;
}

static void vidc_enc_set_property(GObject *object, guint id, const GValue *value, GParamSpec *pspec)
{
	GstVidcEnc *self = VE(object);
	if (id == PROP_BITRATE)
		self->bitrate = g_value_get_uint(value);
	else
		self->key_int_max = g_value_get_uint(value);
}

static void vidc_enc_get_property(GObject *object, guint id, GValue *value, GParamSpec *pspec)
{
	GstVidcEnc *self = VE(object);
	g_value_set_uint(value, id == PROP_BITRATE ? self->bitrate : self->key_int_max);
}

static void vidc_enc_init(GTypeInstance *instance, gpointer klass)
{
	VE(instance)->fd = VE(instance)->heap = -1;
}

static void vidc_enc_class_init(gpointer klass, gpointer data)
{
	const VencCodec *codec = data;
	GObjectClass *object_class = klass;
	GstElementClass *element_class = klass;
	GstVideoEncoderClass *enc_class = klass;

	((GstVidcEncClass *)klass)->codec = codec;
	object_class->set_property = vidc_enc_set_property;
	object_class->get_property = vidc_enc_get_property;
	g_object_class_install_property(object_class, PROP_BITRATE,
		g_param_spec_uint("bitrate", "Bit rate", codec->bitrate_blurb,
				  0, 160000, 0, G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS));
	g_object_class_install_property(object_class, PROP_KEY_INT_MAX,
		g_param_spec_uint("key-int-max", "Key frame interval", "Frames from one key frame to the next, 0: one second",
				  0, 65535, 0, G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS));
	gst_element_class_set_static_metadata(element_class, codec->long_name, "Codec/Encoder/Video/Hardware",
		"Encodes video with Qualcomm's video core (msm_vidc)", "misc-de <misc-de@users.noreply.github.com>");
	gst_element_class_add_pad_template(element_class, gst_pad_template_new("sink", GST_PAD_SINK, GST_PAD_ALWAYS,
		gst_caps_from_string("video/x-raw, format=(string){ NV12, NV21 }, width=(int)[128,4096], "
				     "height=(int)[128,4096], framerate=(fraction)[0/1,240/1]")));
	gst_element_class_add_pad_template(element_class, gst_pad_template_new("src", GST_PAD_SRC, GST_PAD_ALWAYS,
		gst_caps_from_string(codec->caps)));
	enc_class->start = vidc_enc_start;
	enc_class->stop = vidc_enc_stop;
	enc_class->set_format = vidc_enc_set_format;
	enc_class->handle_frame = vidc_enc_handle_frame;
	enc_class->finish = vidc_enc_finish;
	enc_class->flush = vidc_enc_flush;
	enc_class->propose_allocation = vidc_enc_propose_allocation;
}

gboolean vidc_register_encoders(GstPlugin *plugin)
{
	GST_DEBUG_CATEGORY_INIT(vidcenc_debug, "vidcenc", 0, "Qualcomm hardware video encoder");
	if (!vidc_present(VIDC_ENCODER_NODE, VIDC_ENCODER_CARD))
		return TRUE;
	for (guint i = 0; i < G_N_ELEMENTS(codecs); i++) {
		GTypeInfo type_info = {
			.class_size = sizeof(GstVidcEncClass),
			.class_init = vidc_enc_class_init,
			.class_data = &codecs[i],
			.instance_size = sizeof(GstVidcEnc),
			.instance_init = vidc_enc_init,
		};
		GType type = g_type_register_static(GST_TYPE_VIDEO_ENCODER, codecs[i].type_name, &type_info, 0);
		/* above the software encoders, so that encodebin picks the hardware */
		if (!gst_element_register(plugin, codecs[i].element, GST_RANK_PRIMARY + 2, type))
			return FALSE;
	}
	return TRUE;
}
