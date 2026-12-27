/*
 * Harness for sm8635-vidc: the real plugin (vidc.c, vidcdec.c, vidcenc.c, copies with relative
 * paths) in a GstHarness against a fake of Qualcomm's msm_vidc and of the dma-heap. The linker
 * wraps open, close, ioctl, poll and mmap (--wrap), so the three files stay as they are.
 *
 *  - The decoder (dev/video32) reads what a frame is from the text "#WxH:DEPTH:KIND" in its data:
 *    KIND v is a picture, h a hidden one (comes back empty), n one that never comes. A first or a
 *    new size or depth is a source change: the pictures from before, an empty buffer marked as
 *    the last, then the new ones into new buffers. A picture is filled with 16 + its number.
 *  - The encoder (dev/video33) turns a frame into a text that tells what it read.
 *  - Only V4L2_MEMORY_DMABUF works, as with the real driver.
 *
 * What the elements ask for goes to FAKE_LOG. Faults: FAKE_FAIL="op:n[:errno],..." makes the n-th
 * call of op fail (n 0: every call); the other knobs are read below.
 *
 * Commands, one per line of the file argv[1]:
 *   element NAME [PROP=VALUE ...] | meta | accept CAPS (what downstream takes) | caps CAPS | data HEX [PTS_MS] | frame K [key|short|late]
 *   eos | flush | start NAME | stop | nodev NODE
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include <linux/dma-buf.h>
#include <linux/dma-heap.h>
#include <linux/videodev2.h>

#include <gst/check/gstharness.h>
#include <gst/gst.h>
#include <gst/video/gstvideoencoder.h>
#include <gst/video/video.h>

int __real_open(const char *path, int flags, ...);
int __real_close(int fd);
int __real_ioctl(int fd, unsigned long req, ...);
int __real_poll(struct pollfd *fds, nfds_t n, int timeout);
void *__real_mmap(void *addr, size_t len, int prot, int flags, int fd, off_t offset);

/* ---- Log and faults ---- */

static void say(const char *fmt, ...) G_GNUC_PRINTF(1, 2);
static void say(const char *fmt, ...)
{
	FILE *f = fopen(getenv("FAKE_LOG"), "a");
	va_list args;
	va_start(args, fmt);
	vfprintf(f, fmt, args);
	va_end(args);
	fputc('\n', f);
	fclose(f);
}

static int knob(const char *name, int def)
{
	const char *v = getenv(name);
	return v && *v ? atoi(v) : def;
}

static gboolean fails(const char *op)
{
	static struct { char op[32]; int calls; } seen[64];
	int i;
	for (i = 0; i < 63 && seen[i].op[0] && strcmp(seen[i].op, op); i++)
		;
	g_strlcpy(seen[i].op, op, sizeof seen[i].op);
	int call = ++seen[i].calls;
	const char *spec = getenv("FAKE_FAIL");
	if (!spec)
		return FALSE;
	g_auto(GStrv) items = g_strsplit(spec, ",", -1);
	for (char **it = items; *it; it++) {
		g_auto(GStrv) f = g_strsplit(*it, ":", 3);
		if (!strcmp(f[0], op) && (atoi(f[1]) == 0 || atoi(f[1]) == call)) {
			errno = f[2] ? atoi(f[2]) : EIO;
			return TRUE;
		}
	}
	return FALSE;
}

/* ---- The device ---- */

enum { FD_NONE, FD_DEC, FD_ENC, FD_HEAP, FD_BUF };
static unsigned char kinds[4096];
static int syncs;

#define MAX_BUFS 64

typedef struct {
	guint width, height, depth; /* what the stream is from here on */
	gboolean last, empty, key;
	struct timeval ts;
	int number;
	int polls; /* polls to go before it is ready */
	char data[200];
} Picture;

static struct {
	guint32 out_fmt, cap_fmt;
	guint width, height, depth;   /* decoder: as announced; encoder: of the frames */
	guint pitch, lines, out_size, cap_size, gop;
	int n_out, n_cap, frames, events;
	gboolean out_on, cap_on, stopped, force_key;
	gboolean out_done[MAX_BUFS], cap_queued[MAX_BUFS];
	int cap_fd[MAX_BUFS];
	Picture pics[256];
	int n_pics;
} dev;

static int kind_of(int fd)
{
	return fd >= 0 && fd < (int)G_N_ELEMENTS(kinds) ? kinds[fd] : FD_NONE;
}

int __wrap_open(const char *path, int flags, ...)
{
	int kind = !strcmp(path, "dev/video32") ? FD_DEC : !strcmp(path, "dev/video33") ? FD_ENC :
		   !strcmp(path, "dev/dma_heap/system") ? FD_HEAP : FD_NONE;
	if (kind == FD_NONE)
		return __real_open(path, flags, 0600);
	if (kind != FD_HEAP && fails("open"))
		return -1;
	int fd = __real_open(path, flags);
	if (fd < 0)
		return -1;
	kinds[fd] = kind;
	if (kind != FD_HEAP)
		memset(&dev, 0, sizeof dev);
	return fd;
}

int __wrap_close(int fd)
{
	if (kind_of(fd) != FD_NONE)
		kinds[fd] = FD_NONE;
	return __real_close(fd);
}

void *__wrap_mmap(void *addr, size_t len, int prot, int flags, int fd, off_t offset)
{
	return fails("mmap") ? MAP_FAILED : __real_mmap(addr, len, prot, flags, fd, offset);
}

static Picture *add_picture(void)
{
	Picture *p = &dev.pics[dev.n_pics++];
	memset(p, 0, sizeof *p);
	p->polls = knob("FAKE_LAZY", 0);
	return p;
}

/* A frame of the stream comes in: what the decoder makes of it */
static void decode(const struct v4l2_buffer *b)
{
	const struct v4l2_plane *plane = b->m.planes;
	guint8 *m = __real_mmap(NULL, plane->length, PROT_READ, MAP_SHARED, plane->m.fd, 0);
	g_autoptr(GString) hex = g_string_new(NULL);
	guint w = 0, h = 0, depth = 0;
	char kind = 'n';
	const char *mark = memmem(m, plane->bytesused, "#", 1);
	for (guint i = 0; i < plane->bytesused && (!mark || m + i < (const guint8 *)mark); i++)
		g_string_append_printf(hex, "%02x", m[i]);
	if (mark)
		sscanf(mark, "#%ux%u:%u:%c", &w, &h, &depth, &kind);
	say("decode %s %ux%u:%u:%c ts %ld", hex->str, w, h, depth, kind,
	    b->timestamp.tv_sec * 1000000L + b->timestamp.tv_usec);
	munmap(m, plane->length);
	if (!w)
		return;
	if (w != dev.width || h != dev.height || depth != dev.depth) {
		if (dev.cap_on)
			add_picture()->last = TRUE;
		dev.width = w;
		dev.height = h;
		dev.depth = depth;
		dev.events++;
	}
	dev.frames++;
	if (kind == 'n')
		return;
	Picture *p = add_picture();
	p->number = dev.frames - 1;
	p->empty = kind == 'h';
	p->ts = b->timestamp;
}

/* Sum of the visible bytes of a plane, read with the encoder's pitch */
static unsigned long plane_sum(const guint8 *m, guint rows)
{
	unsigned long sum = 0;
	for (guint y = 0; y < rows; y++)
		for (guint x = 0; x < dev.width; x++)
			sum += m[(size_t)y * dev.pitch + x];
	return sum;
}

static void encode(const struct v4l2_buffer *b)
{
	const struct v4l2_plane *plane = b->m.planes;
	guint8 *m = __real_mmap(NULL, plane->length, PROT_READ, MAP_SHARED, plane->m.fd, 0);
	const guint8 *uv = m + (size_t)dev.pitch * dev.lines;
	Picture *p = add_picture();
	p->number = dev.frames;
	p->key = dev.force_key || dev.frames % (dev.gop + 1) == 0;
	p->ts = b->timestamp;
	if (knob("FAKE_STRANGER", -1) == dev.frames)
		p->ts.tv_sec += 1000;
	p->empty = knob("FAKE_EMPTY", -1) == dev.frames;
	snprintf(p->data, sizeof p->data, "pic %d y=%lu uv=%lu first=%u,%u", dev.frames, plane_sum(m, dev.height),
		 plane_sum(uv, dev.height / 2), m[0], uv[0]);
	munmap(m, plane->length);
	dev.force_key = FALSE;
	dev.frames++;
}

/* The picture into the client's dma-buf */
static void write_picture(const Picture *p, int fd, struct v4l2_buffer *b)
{
	guint8 *m = __real_mmap(NULL, dev.cap_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	if (dev.out_fmt == V4L2_PIX_FMT_NV12 || dev.out_fmt == V4L2_PIX_FMT_NV21) {
		b->m.planes[0].bytesused = strlen(p->data);
		memcpy(m, p->data, strlen(p->data));
	} else {
		b->m.planes[0].bytesused = dev.cap_size;
		memset(m, 16 + p->number, (size_t)dev.pitch * dev.lines);
		memset(m + (size_t)dev.pitch * dev.lines, 128 + p->number, (size_t)dev.pitch * dev.lines / 2);
	}
	munmap(m, dev.cap_size);
}

static const char *control_name(guint id)
{
	switch (id) {
	case V4L2_CID_MPEG_VIDEO_BITRATE: return "bitrate";
	case V4L2_CID_MPEG_VIDEO_H264_PROFILE: return "h264-profile";
	case V4L2_CID_MPEG_VIDEO_H264_LEVEL: return "h264-level";
	case V4L2_CID_MPEG_VIDEO_HEVC_PROFILE: return "h265-profile";
	case V4L2_CID_MPEG_VIDEO_HEVC_LEVEL: return "h265-level";
	case V4L2_CID_MPEG_VIDEO_HEADER_MODE: return "header";
	case V4L2_CID_MPEG_VIDEO_PREPEND_SPSPPS_TO_IDR: return "prepend";
	case V4L2_CID_MPEG_VIDEO_GOP_SIZE: return "gop";
	case V4L2_CID_MPEG_VIDEO_FORCE_KEY_FRAME: return "force-key";
	default: return "?";
	}
}

static int no(int e)
{
	errno = e;
	return -1;
}

static int set_format(gboolean encoder, struct v4l2_format *f)
{
	struct v4l2_pix_format_mplane *mp = &f->fmt.pix_mp;
	gboolean out = f->type == V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE;
	if (fails(out ? "s_fmt_out" : "s_fmt_cap"))
		return -1;
	*(out ? &dev.out_fmt : &dev.cap_fmt) = mp->pixelformat;
	say("s_fmt %s %.4s %ux%u", out ? "out" : "cap", (const char *)&mp->pixelformat, mp->width, mp->height);
	if (knob(out ? "FAKE_OTHER_OUT" : "FAKE_OTHER_CAP", 0))
		mp->pixelformat = V4L2_PIX_FMT_MJPEG;
	if (encoder && out) {
		dev.width = mp->width;
		dev.height = mp->height;
		dev.pitch = GST_ROUND_UP_128(dev.width);
		dev.lines = GST_ROUND_UP_32(dev.height);
		mp->plane_fmt[0].bytesperline = dev.pitch;
		dev.out_size = dev.pitch * dev.lines * 3 / 2 - knob("FAKE_SHORT", 0);
		mp->plane_fmt[0].sizeimage = dev.out_size;
	} else if (encoder) {
		dev.cap_size = mp->plane_fmt[0].sizeimage;
	} else if (out) {
		dev.out_size = knob("FAKE_IN_SIZE", mp->plane_fmt[0].sizeimage);
		mp->plane_fmt[0].sizeimage = dev.out_size;
	}
	return 0;
}

static void capture_format(struct v4l2_format *f)
{
	struct v4l2_pix_format_mplane *mp = &f->fmt.pix_mp;
	dev.pitch = GST_ROUND_UP_128(dev.width * (dev.depth == 10 ? 2 : 1));
	dev.lines = GST_ROUND_UP_32(dev.height);
	dev.cap_size = dev.pitch * dev.lines * 3 / 2;
	mp->width = dev.width;
	mp->height = dev.lines;
	mp->plane_fmt[0].bytesperline = dev.pitch;
	mp->plane_fmt[0].sizeimage = dev.cap_size - knob("FAKE_SHORT", 0);
	dev.cap_size = GST_ROUND_UP_N(dev.cap_size, 4096);
}

static int dev_ioctl(gboolean encoder, unsigned long req, void *arg)
{
	switch (req) {
	case VIDIOC_QUERYCAP: {
		struct v4l2_capability *c = arg;
		if (fails("querycap"))
			return -1;
		const char *card = getenv("FAKE_CARD");
		g_strlcpy((char *)c->card, card ? card : encoder ? "msm_vidc_encoder" : "msm_vidc_decoder",
			  sizeof c->card);
		return 0;
	}
	case VIDIOC_S_FMT:
		return set_format(encoder, arg);
	case VIDIOC_G_FMT:
		if (fails("g_fmt"))
			return -1;
		if (!encoder)
			capture_format(arg);
		else
			((struct v4l2_format *)arg)->fmt.pix_mp.plane_fmt[0].sizeimage = dev.cap_size;
		return 0;
	case VIDIOC_ENUM_FMT: {
		/* its own compressed format first, then the plain one of the stream's depth */
		struct v4l2_fmtdesc *d = arg;
		if (d->index >= (guint)knob("FAKE_FORMATS", 2))
			return no(EINVAL);
		d->pixelformat = d->index == 0 ? v4l2_fourcc('Q', '0', '8', 'C') :
				 dev.depth == 10 ? v4l2_fourcc('P', '0', '1', '0') : V4L2_PIX_FMT_NV12;
		return 0;
	}
	case VIDIOC_G_SELECTION: {
		struct v4l2_selection *s = arg;
		if (fails("g_selection"))
			return -1;
		s->r = (struct v4l2_rect){ .width = dev.width, .height = dev.height };
		return 0;
	}
	case VIDIOC_S_SELECTION: {
		struct v4l2_selection *s = arg;
		if (fails("s_selection"))
			return -1;
		say("crop %ux%u", s->r.width, s->r.height);
		return 0;
	}
	case VIDIOC_S_PARM: {
		const struct v4l2_fract *t = &((struct v4l2_streamparm *)arg)->parm.output.timeperframe;
		if (fails("s_parm"))
			return -1;
		say("rate %u/%u", t->denominator, t->numerator);
		return 0;
	}
	case VIDIOC_G_CTRL:
		if (fails("g_ctrl"))
			return -1;
		((struct v4l2_control *)arg)->value = knob("FAKE_MIN", 3);
		return 0;
	case VIDIOC_S_CTRL: {
		const struct v4l2_control *c = arg;
		if (fails("s_ctrl"))
			return -1;
		say("ctrl %s %d", control_name(c->id), c->value);
		if (c->id == V4L2_CID_MPEG_VIDEO_GOP_SIZE)
			dev.gop = c->value;
		dev.force_key |= c->id == V4L2_CID_MPEG_VIDEO_FORCE_KEY_FRAME;
		return 0;
	}
	case VIDIOC_SUBSCRIBE_EVENT:
		return fails("subscribe") ? -1 : 0;
	case VIDIOC_DQEVENT: {
		if (!dev.events)
			return no(ENOENT);
		dev.events--;
		/* one the element did not ask about comes first */
		((struct v4l2_event *)arg)->type = V4L2_EVENT_SOURCE_CHANGE;
		return 0;
	}
	case VIDIOC_DECODER_CMD:
		if (fails("stop"))
			return -1;
		say("stop");
		if (!knob("FAKE_NO_LAST", 0))
			add_picture()->last = TRUE;
		return 0;
	case VIDIOC_REQBUFS: {
		struct v4l2_requestbuffers *r = arg;
		gboolean out = r->type == V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE;
		if (r->memory != V4L2_MEMORY_DMABUF)
			return no(ENODEV);
		if (r->count && fails(out ? "reqbufs_out" : "reqbufs_cap"))
			return -1;
		say("reqbufs %s %u", out ? "out" : "cap", r->count);
		*(out ? &dev.n_out : &dev.n_cap) = r->count;
		return 0;
	}
	case VIDIOC_QBUF: {
		const struct v4l2_buffer *b = arg;
		if (b->type == V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE) {
			if (fails("qbuf_cap"))
				return -1;
			dev.cap_queued[b->index] = TRUE;
			dev.cap_fd[b->index] = b->m.planes[0].m.fd;
			return 0;
		}
		if (fails("qbuf_out"))
			return -1;
		if (encoder)
			encode(b);
		else
			decode(b);
		dev.out_done[b->index] = !knob("FAKE_HOLD", 0);
		return 0;
	}
	case VIDIOC_DQBUF: {
		struct v4l2_buffer *b = arg;
		int i;
		if (b->type == V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE) {
			for (i = 0; i < dev.n_out; i++)
				if (dev.out_done[i]) {
					dev.out_done[i] = FALSE;
					b->index = i;
					return 0;
				}
			return no(EAGAIN);
		}
		for (i = 0; i < dev.n_cap && !dev.cap_queued[i]; i++)
			;
		if (!dev.cap_on || dev.stopped || !dev.n_pics || i == dev.n_cap || dev.pics[0].polls > 0)
			return no(EAGAIN);
		if (fails("bad_index")) {
			b->index = 63;
			return 0;
		}
		Picture p = dev.pics[0];
		memmove(dev.pics, dev.pics + 1, sizeof p * --dev.n_pics);
		b->index = i;
		dev.cap_queued[i] = FALSE;
		b->timestamp = p.ts;
		b->flags = (p.last ? V4L2_BUF_FLAG_LAST : 0) | (p.key ? V4L2_BUF_FLAG_KEYFRAME : 0);
		b->m.planes[0].bytesused = 0;
		dev.stopped = p.last;
		if (!p.last && !p.empty)
			write_picture(&p, dev.cap_fd[i], b);
		return 0;
	}
	case VIDIOC_STREAMON:
	case VIDIOC_STREAMOFF: {
		gboolean on = req == VIDIOC_STREAMON, out = *(int *)arg == V4L2_BUF_TYPE_VIDEO_OUTPUT_MPLANE;
		if (on && fails(out ? "streamon_out" : "streamon_cap"))
			return -1;
		say("stream%s %s", on ? "on" : "off", out ? "out" : "cap");
		*(out ? &dev.out_on : &dev.cap_on) = on;
		if (!out) {
			dev.stopped = FALSE;
			if (!on)
				memset(dev.cap_queued, 0, sizeof dev.cap_queued);
		}
		return 0;
	}
	}
	say("unknown ioctl %#lx", req);
	return no(ENOTTY);
}

int __wrap_ioctl(int fd, unsigned long req, ...)
{
	va_list args;
	va_start(args, req);
	void *arg = va_arg(args, void *);
	va_end(args);
	switch (kind_of(fd)) {
	case FD_DEC:
		return dev_ioctl(FALSE, req, arg);
	case FD_ENC:
		return dev_ioctl(TRUE, req, arg);
	case FD_BUF:
		syncs++;
		return 0;
	default:
		break;
	}
	/* the heap, also over the pool's copy of its descriptor */
	if (req != DMA_HEAP_IOCTL_ALLOC)
		return __real_ioctl(fd, req, arg);
	struct dma_heap_allocation_data *a = arg;
	if (fails("alloc"))
		return -1;
	int buf = memfd_create("dmabuf", MFD_CLOEXEC);
	if (ftruncate(buf, a->len) < 0)
		return -1;
	kinds[buf] = FD_BUF;
	a->fd = buf;
	return 0;
}

int __wrap_poll(struct pollfd *p, nfds_t n, int timeout)
{
	if (kind_of(p->fd) != FD_DEC && kind_of(p->fd) != FD_ENC)
		return __real_poll(p, n, timeout);
	if (fails("poll"))
		return -1;
	gboolean cap_free = FALSE, out_done = FALSE;
	for (int i = 0; i < dev.n_cap; i++)
		cap_free |= dev.cap_queued[i];
	for (int i = 0; i < dev.n_out; i++)
		out_done |= dev.out_done[i];
	if (dev.n_pics && dev.pics[0].polls > 0)
		dev.pics[0].polls--;
	p->revents = ((dev.events ? POLLPRI : 0) | (out_done ? POLLOUT : 0) |
		      (dev.cap_on && !dev.stopped && dev.n_pics && !dev.pics[0].polls && cap_free ? POLLIN : 0)) &
		     p->events;
	if (knob("FAKE_POLLERR", 0) || (!dev.cap_on && !p->revents))
		p->revents |= POLLERR;
	if (!p->revents && timeout > 0)
		g_usleep(MIN(timeout, 5) * 1000);
	return p->revents ? 1 : 0;
}

/* ---- The script ---- */

static void show_messages(GstBus *bus)
{
	GstMessage *m;
	while ((m = gst_bus_pop(bus))) {
		if (GST_MESSAGE_TYPE(m) == GST_MESSAGE_ERROR) {
			g_autoptr(GError) error = NULL;
			g_autofree gchar *debug = NULL;
			gst_message_parse_error(m, &error, &debug);
			/* after the source location GStreamer puts before it */
			const char *text = debug && strrchr(debug, '\n') ? strrchr(debug, '\n') + 1 : "";
			printf("error %s | %s\n", error->message, text);
		}
		gst_message_unref(m);
	}
}

static void pull(GstHarness *h)
{
	GstBuffer *b;
	while (h && (b = gst_harness_try_pull(h))) {
		g_autoptr(GstCaps) caps = gst_pad_get_current_caps(h->sinkpad);
		printf("picture pts=%" G_GUINT64_FORMAT " key=%d ", GST_BUFFER_PTS(b) / GST_MSECOND,
		       !GST_BUFFER_FLAG_IS_SET(b, GST_BUFFER_FLAG_DELTA_UNIT));
		GstVideoInfo info;
		GstVideoFrame f;
		if (!strcmp(gst_structure_get_name(gst_caps_get_structure(caps, 0)), "video/x-raw")) {
			gst_video_info_from_caps(&info, caps);
			gst_video_frame_map(&f, &info, b, GST_MAP_READ);
			int w = info.width * (info.finfo->format == GST_VIDEO_FORMAT_NV12 ? 1 : 2), h2 = info.height / 2;
			const guint8 *y = GST_VIDEO_FRAME_PLANE_DATA(&f, 0), *uv = GST_VIDEO_FRAME_PLANE_DATA(&f, 1);
			int ys = GST_VIDEO_FRAME_PLANE_STRIDE(&f, 0), us = GST_VIDEO_FRAME_PLANE_STRIDE(&f, 1);
			printf("%s %dx%d y=%d..%d uv=%d..%d stride=%d\n", info.finfo->name, info.width, info.height, y[0],
			       y[ys * (info.height - 1) + w - 1], uv[0], uv[us * (h2 - 1) + w - 1], ys);
			gst_video_frame_unmap(&f);
		} else {
			GstMapInfo map;
			gst_buffer_map(b, &map, GST_MAP_READ);
			printf("%.*s\n", (int)map.size, map.data);
			gst_buffer_unmap(b, &map);
		}
		gst_buffer_unref(b);
	}
}

/* A frame of the caps: Y = k + x + y, U/V bytes = k + 2x + y (mod 256) */
static GstBuffer *raw_frame(const GstVideoInfo *info, int k, gboolean whole)
{
	GstBuffer *b = gst_buffer_new_allocate(NULL, whole ? GST_VIDEO_INFO_SIZE(info) : 16, NULL);
	GstMapInfo map;
	if (!whole)
		return b;
	gst_buffer_map(b, &map, GST_MAP_WRITE);
	for (int p = 0; p < 2; p++)
		for (int y = 0; y < GST_VIDEO_INFO_HEIGHT(info) / (1 + p); y++)
			for (int x = 0; x < GST_VIDEO_INFO_WIDTH(info); x++)
				map.data[GST_VIDEO_INFO_PLANE_OFFSET(info, p) + y * GST_VIDEO_INFO_PLANE_STRIDE(info, p) + x] =
					k + (1 + p) * x + y;
	gst_buffer_unmap(b, &map);
	return b;
}

static void push(GstHarness *h, GstBuffer *b, guint64 pts)
{
	GST_BUFFER_PTS(b) = pts;
	printf("push %s\n", gst_flow_get_name(gst_harness_push(h, b)));
	pull(h);
}

extern void gst_plugin_msmvidc_register(void);

int main(int argc, char **argv)
{
	static const char *const names[] = { "vidch264dec", "vidch265dec", "vidcvp9dec", "vidcav1dec", "vidch264enc",
					     "vidch265enc" };
	gst_init(&argc, &argv);
	gst_plugin_msmvidc_register();
	for (guint i = 0; i < G_N_ELEMENTS(names); i++) {
		GstElementFactory *factory = gst_element_factory_find(names[i]);
		if (factory)
			printf("registered %s %u\n", names[i], gst_plugin_feature_get_rank(GST_PLUGIN_FEATURE(factory)));
		gst_clear_object(&factory);
	}
	g_autofree gchar *script = NULL;
	g_file_get_contents(argv[1], &script, NULL, NULL);
	g_auto(GStrv) lines = g_strsplit(script, "\n", -1);
	GstHarness *h = NULL;
	GstBus *bus = gst_bus_new();
	GstVideoInfo info;
	guint64 pts = 0;
	for (char **l = lines; *l; l++) {
		g_auto(GStrv) a = g_strsplit(*l, " ", -1);
		const char *cmd = a[0] ? a[0] : "";
		if (!strcmp(cmd, "element")) {
			GstElement *element = gst_element_factory_make(a[1], NULL);
			for (char **p = a + 2; *p; p++) {
				g_auto(GStrv) kv = g_strsplit(*p, "=", 2);
				gst_util_set_object_arg(G_OBJECT(element), kv[0], kv[1]);
				guint value;
				g_object_get(element, kv[0], &value, NULL);
				printf("property %s %u\n", kv[0], value);
			}
			gst_element_set_bus(element, bus);
			h = gst_harness_new_with_element(element, "sink", "src");
			gst_object_unref(element);
		} else if (!strcmp(cmd, "meta")) {
			gst_harness_add_propose_allocation_meta(h, GST_VIDEO_META_API_TYPE, NULL);
		} else if (!strcmp(cmd, "accept")) {
			gst_harness_set_sink_caps_str(h, *l + 7);
		} else if (!strcmp(cmd, "caps")) {
			g_autoptr(GstCaps) caps = gst_caps_from_string(*l + 5);
			gst_video_info_from_caps(&info, caps);
			printf("caps %d\n", gst_harness_push_event(h, gst_event_new_caps(caps)));
			gst_harness_set_src_caps(h, g_steal_pointer(&caps));
			g_autoptr(GstCaps) out = gst_pad_get_current_caps(h->sinkpad);
			if (out) {
				const GstStructure *s = gst_caps_get_structure(out, 0);
				printf("out %s %s\n", gst_structure_get_string(s, "profile"), gst_structure_get_string(s, "level"));
			}
			pull(h);
		} else if (!strcmp(cmd, "data")) {
			gsize n = strlen(a[1]) / 2;
			guint8 *d = g_malloc(n);
			for (gsize i = 0; i < n; i++)
				d[i] = g_ascii_xdigit_value(a[1][2 * i]) << 4 | g_ascii_xdigit_value(a[1][2 * i + 1]);
			push(h, gst_buffer_new_wrapped(d, n), pts);
			pts += 40 * GST_MSECOND;
		} else if (!strcmp(cmd, "frame")) {
			if (!g_strcmp0(a[2], "key"))
				gst_harness_push_event(h, gst_video_event_new_downstream_force_key_unit(GST_CLOCK_TIME_NONE,
					GST_CLOCK_TIME_NONE, GST_CLOCK_TIME_NONE, FALSE, 0));
			push(h, raw_frame(&info, atoi(a[1]), g_strcmp0(a[2], "short") != 0), pts);
			/* "late": the next frame has the same time */
			if (g_strcmp0(a[2], "late"))
				pts += 40 * GST_MSECOND;
		} else if (!strcmp(cmd, "eos")) {
			printf("eos %d\n", gst_harness_push_event(h, gst_event_new_eos()));
			pull(h);
		} else if (!strcmp(cmd, "flush")) {
			gst_harness_push_event(h, gst_event_new_flush_start());
			gst_harness_push_event(h, gst_event_new_flush_stop(TRUE));
			gst_harness_push_event(h, gst_event_new_segment(&GST_VIDEO_DECODER(h->element)->input_segment));
			pull(h);
		} else if (!strcmp(cmd, "start")) {
			GstElement *element = gst_element_factory_make(a[1], NULL);
			gst_element_set_bus(element, bus);
			printf("start %s\n", gst_element_state_change_return_get_name(
				gst_element_set_state(element, GST_STATE_PAUSED)));
			gst_element_set_state(element, GST_STATE_NULL);
			gst_object_unref(element);
		} else if (!strcmp(cmd, "nodev")) {
			printf("nodev %d\n", unlink(a[1]));
		} else if (!strcmp(cmd, "stop")) {
			gst_harness_teardown(h);
			h = NULL;
		}
		show_messages(bus);
	}
	if (h)
		gst_harness_teardown(h);
	show_messages(bus);
	int left = 0;
	for (int fd = 0; fd < (int)G_N_ELEMENTS(kinds); fd++) {
		g_autofree gchar *name = g_strdup_printf("/proc/self/fd/%d", fd);
		g_autofree gchar *file = g_file_read_link(name, NULL);
		left += file && (strstr(file, "dmabuf") || strstr(file, "/dev/video") || strstr(file, "/dma_heap/"));
	}
	printf("syncs %d\nleft open %d\n", syncs, left);
	gst_object_unref(bus);
	return 0;
}
