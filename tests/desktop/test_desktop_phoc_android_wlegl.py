# pocketarch-phoc 0062 and 0063: android_wlegl for drivers that import no client dma-bufs.
#
# Qualcomm's Adreno imports dma-bufs in YUV formats only, so the linear dma-bufs that clients of
# libhybris send over linux-dmabuf never showed. With "android-wlegl = true" in phoc.ini, phoc
# binds its wl_display to the EGL display (eglBindWaylandDisplayWL): libhybris then offers
# android_wlegl, clients hand their gralloc buffers over as they are, and wlroots' GLES2 renderer
# makes textures of them through eglCreateImageKHR(EGL_WAYLAND_BUFFER_WL).
#
# render/gles2/wl_buffer.c, which 0062 adds, runs here as the patch has it, against the real
# libwayland-server (a display, a client on a socket pair, wl_buffer resources) and stand-ins for
# the EGL display and for wlr_buffer. The stand-in keeps wlroots' rules for locks, drops and the
# release signal, its assertions included (types/buffer/buffer.c); wlr_buffer_try_from_resource()
# is wlroots' too. A scenario name picks what the program does; it prints what it saw.

import re
import subprocess

import pytest

from conftest import PKG, compile_c

PHOC = PKG / "pocketarch-phoc"
WLR_PATCH = next(PHOC.glob("0062-render-gles2-*.patch"))
PHOC_PATCH = next(PHOC.glob("0063-render-android_wlegl-*.patch"))
CTWO = PKG / "ctwo-device"


def new_file(patch, path):
    """The file the patch adds at path."""
    part = patch.read_text().split(f"--- /dev/null\n+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(l[1:] for l in part.split("\n")[1:] if l.startswith("+")) + "\n"


def added(patch, path):
    """The lines the patch adds to path, as one text."""
    part = patch.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(l[1:] for l in part.split("\n") if l.startswith("+"))


STANDINS = {
    "prelude.h": r"""
#pragma once
/* wl_buffer.c sends wl_buffer.release; the test counts what it sends */
#include <wayland-server-protocol.h>
void fake_send_release(struct wl_resource *resource);
#define wl_buffer_send_release fake_send_release
""",
    "wlr/util/log.h": r"""
#pragma once
#include <stdio.h>
enum { WLR_ERROR, WLR_INFO, WLR_DEBUG };
#define wlr_log(verb, fmt, ...) fprintf(stderr, "log: " fmt "\n", ##__VA_ARGS__)
""",
    "wlr/interfaces/wlr_buffer.h": r"""
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <wayland-server-core.h>
struct wlr_buffer;
struct wlr_buffer_impl { void (*destroy)(struct wlr_buffer *buffer); };
struct wlr_buffer {
	const struct wlr_buffer_impl *impl;
	int width, height;
	bool dropped;
	size_t n_locks;
	struct { struct wl_signal destroy, release; } events;
};
struct wlr_buffer_resource_interface {
	const char *name;
	bool (*is_instance)(struct wl_resource *resource);
	struct wlr_buffer *(*from_resource)(struct wl_resource *resource);
};
void wlr_buffer_init(struct wlr_buffer *buffer, const struct wlr_buffer_impl *impl, int width, int height);
void wlr_buffer_finish(struct wlr_buffer *buffer);
void wlr_buffer_drop(struct wlr_buffer *buffer);
struct wlr_buffer *wlr_buffer_lock(struct wlr_buffer *buffer);
void wlr_buffer_unlock(struct wlr_buffer *buffer);
void wlr_buffer_register_resource_interface(const struct wlr_buffer_resource_interface *iface);
""",
    "wlr/render/gles2.h": r"""
#pragma once
#include <stdbool.h>
struct wl_display;
struct wlr_renderer { int unused; };
bool wlr_gles2_renderer_bind_wayland_display(struct wlr_renderer *renderer,
	struct wl_display *wl_display);
""",
    "render/egl.h": r"""
#pragma once
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <stdbool.h>
#include <wayland-server-core.h>
struct wlr_egl {
	EGLDisplay display;
	struct { bool KHR_image_base, WL_bind_wayland_display; } exts;
	struct {
		PFNEGLCREATEIMAGEKHRPROC eglCreateImageKHR;
		EGLBoolean (*eglBindWaylandDisplayWL)(EGLDisplay dpy, struct wl_display *display);
		EGLBoolean (*eglQueryWaylandBufferWL)(EGLDisplay dpy, struct wl_resource *buffer,
			EGLint attribute, EGLint *value);
	} procs;
};
""",
    "render/gles2.h": r"""
#pragma once
#include <wlr/render/gles2.h>
#include "render/egl.h"
struct wlr_buffer;
struct wlr_gles2_renderer {
	struct wlr_renderer wlr_renderer;
	struct wlr_egl *egl;
	struct { void *glEGLImageTargetTexture2DOES; } procs;
};
struct wlr_gles2_renderer *gles2_get_renderer(struct wlr_renderer *wlr_renderer);
@DECLS@
""",
}

HARNESS = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-server.h>
#include "render/gles2.h"
#include <wlr/interfaces/wlr_buffer.h>

#ifndef EGL_WAYLAND_BUFFER_WL
#define EGL_WAYLAND_BUFFER_WL 0x31D5
#endif
#define EGL_TEXTURE_EXTERNAL_WL 0x31DA

/* ----- wlr_buffer as types/buffer/buffer.c has it ----- */
void wlr_buffer_init(struct wlr_buffer *buffer, const struct wlr_buffer_impl *impl, int width, int height)
{
	assert(impl->destroy);
	*buffer = (struct wlr_buffer){ .impl = impl, .width = width, .height = height };
	wl_signal_init(&buffer->events.destroy);
	wl_signal_init(&buffer->events.release);
}
void wlr_buffer_finish(struct wlr_buffer *buffer)
{
	wl_signal_emit_mutable(&buffer->events.destroy, NULL);
	assert(wl_list_empty(&buffer->events.destroy.listener_list));
	assert(wl_list_empty(&buffer->events.release.listener_list));
}
static void consider_destroy(struct wlr_buffer *buffer)
{
	if (buffer->dropped && buffer->n_locks == 0)
		buffer->impl->destroy(buffer);
}
void wlr_buffer_drop(struct wlr_buffer *buffer)
{
	assert(!buffer->dropped);
	buffer->dropped = true;
	consider_destroy(buffer);
}
struct wlr_buffer *wlr_buffer_lock(struct wlr_buffer *buffer)
{
	buffer->n_locks++;
	return buffer;
}
void wlr_buffer_unlock(struct wlr_buffer *buffer)
{
	assert(buffer->n_locks > 0);
	if (--buffer->n_locks == 0)
		wl_signal_emit_mutable(&buffer->events.release, NULL);
	consider_destroy(buffer);
}

/* types/buffer/resource.c */
static const struct wlr_buffer_resource_interface *ifaces[4];
static int n_ifaces;
void wlr_buffer_register_resource_interface(const struct wlr_buffer_resource_interface *iface)
{
	for (int i = 0; i < n_ifaces; i++)
		if (ifaces[i] == iface)
			return;
	ifaces[n_ifaces++] = iface;
}
static struct wlr_buffer *try_from_resource(struct wl_resource *resource)
{
	if (strcmp(wl_resource_get_class(resource), wl_buffer_interface.name) != 0)
		return NULL;
	for (int i = 0; i < n_ifaces; i++)
		if (ifaces[i]->is_instance(resource)) {
			struct wlr_buffer *buffer = ifaces[i]->from_resource(resource);
			return buffer ? wlr_buffer_lock(buffer) : NULL;
		}
	return NULL;
}

/* ----- The EGL display: libhybris with 0009 answers only for its own buffers ----- */
struct android_buffer { struct wl_resource *resource; EGLint width, height, format; };
static struct android_buffer android[8];
static int n_android;
static int binds, queries[2], images, image_fails;
static EGLClientBuffer last_buffer;
static EGLenum last_target;
static EGLContext last_ctx;
static const EGLint *last_attribs = (const EGLint *) 1;
static int released;
static struct wl_resource *released_resource;

static EGLBoolean bind_display(EGLDisplay dpy, struct wl_display *display)
{
	binds++;
	return EGL_TRUE;
}
static EGLBoolean query(EGLDisplay dpy, struct wl_resource *resource, EGLint attrib, EGLint *value)
{
	queries[(intptr_t) dpy - 1]++;
	for (int i = 0; i < n_android; i++) {
		if (android[i].resource != resource)
			continue;
		switch (attrib) {
		case EGL_WIDTH: *value = android[i].width; return EGL_TRUE;
		case EGL_HEIGHT: *value = android[i].height; return EGL_TRUE;
		case EGL_TEXTURE_FORMAT: *value = android[i].format; return EGL_TRUE;
		}
		return EGL_FALSE;
	}
	return EGL_FALSE;
}
static EGLImageKHR create_image(EGLDisplay dpy, EGLContext ctx, EGLenum target, EGLClientBuffer buffer, const EGLint *attribs)
{
	last_ctx = ctx;
	last_target = target;
	last_buffer = buffer;
	last_attribs = attribs;
	if (image_fails)
		return EGL_NO_IMAGE_KHR;
	return (EGLImageKHR) (intptr_t) ++images;
}
void fake_send_release(struct wl_resource *resource)
{
	released++;
	released_resource = resource;
}

static struct wlr_egl egl[2];
static struct wlr_gles2_renderer renderer[2];
struct wlr_gles2_renderer *gles2_get_renderer(struct wlr_renderer *wlr_renderer)
{
	return (struct wlr_gles2_renderer *) wlr_renderer;
}
static void setup(void)
{
	for (int i = 0; i < 2; i++) {
		egl[i] = (struct wlr_egl){ .display = (EGLDisplay) (intptr_t) (i + 1) };
		egl[i].exts.KHR_image_base = egl[i].exts.WL_bind_wayland_display = true;
		egl[i].procs.eglCreateImageKHR = create_image;
		egl[i].procs.eglBindWaylandDisplayWL = bind_display;
		egl[i].procs.eglQueryWaylandBufferWL = query;
		renderer[i] = (struct wlr_gles2_renderer){ .egl = &egl[i] };
		renderer[i].procs.glEGLImageTargetTexture2DOES = (void *) 1;
	}
}
static int bind_to(int r, struct wl_display *display)
{
	return wlr_gles2_renderer_bind_wayland_display(&renderer[r].wlr_renderer, display);
}

/* A display with one connected client */
static struct wl_display *display;
static struct wl_client *client;
static int peer;
static void connect_client(void)
{
	int fds[2];
	assert(socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds) == 0);
	display = wl_display_create();
	client = wl_client_create(display, fds[0]);
	peer = fds[1];
	assert(display && client);
}
static void close_display(void)
{
	wl_display_destroy_clients(display);
	wl_display_destroy(display);
	close(peer);
}
/* A wl_buffer of another kind (shm, linux-dmabuf) */
static struct wl_resource *foreign_buffer(void)
{
	return wl_resource_create(client, &wl_buffer_interface, 1, 0);
}
/* A wl_buffer of android_wlegl */
static struct wl_resource *android_buffer(EGLint width, EGLint height, EGLint format)
{
	struct wl_resource *resource = wl_resource_create(client, &wl_buffer_interface, 1, 0);
	android[n_android++] = (struct android_buffer){ resource, width, height, format };
	return resource;
}

static int destroyed;
static void on_destroy(struct wl_listener *listener, void *data)
{
	destroyed++;
	wl_list_remove(&listener->link);
}
static struct wl_listener destroy_listener = { .notify = on_destroy };

int main(int argc, char **argv)
{
	const char *s = argv[1];
	setup();
	connect_client();

	if (!strcmp(s, "no-extension")) {
		egl[0].exts.WL_bind_wayland_display = false;
		int ok = bind_to(0, display);
		printf("bind %d binds %d ifaces %d\n", ok, binds, n_ifaces);
		egl[0].exts.WL_bind_wayland_display = true;
		egl[0].exts.KHR_image_base = false;
		printf("no image_base %d\n", bind_to(0, display));
		egl[0].exts.KHR_image_base = true;
		renderer[0].procs.glEGLImageTargetTexture2DOES = NULL;
		ok = bind_to(0, display);
		printf("no texture target %d binds %d\n", ok, binds);
	} else if (!strcmp(s, "bind")) {
		struct wl_resource *r = android_buffer(64, 32, EGL_TEXTURE_RGBA);
		int ok = bind_to(0, display);
		printf("first %d binds %d ifaces %d\n", ok, binds, n_ifaces);
		/* A renderer created anew: no second global, its display answers from now on */
		ok = bind_to(1, display);
		printf("again %d binds %d ifaces %d\n", ok, binds, n_ifaces);
		queries[0] = queries[1] = 0;
		struct wlr_buffer *b = try_from_resource(r);
		printf("buffer %dx%d queries %d %d\n", b->width, b->height, queries[0], queries[1]);
		struct wl_display *other = wl_display_create();
		ok = bind_to(0, other);
		printf("other display %d binds %d\n", ok, binds);
		wl_display_destroy(other);
		wlr_buffer_unlock(b);
	} else if (!strcmp(s, "kinds")) {
		struct wl_resource *shm = foreign_buffer();
		struct wl_resource *r = android_buffer(1080, 2400, EGL_TEXTURE_RGBA);
		printf("before bind %d\n", try_from_resource(r) != NULL);
		bind_to(0, display);
		printf("foreign %d\n", try_from_resource(shm) != NULL);
		struct wlr_buffer *a = try_from_resource(r);
		struct wlr_buffer *b = try_from_resource(r);
		printf("same %d size %dx%d locks %zu\n", a == b, a->width, a->height, a->n_locks);
		/* Not a wl_buffer at all */
		struct wl_resource *region = wl_resource_create(client, &wl_region_interface, 1, 0);
		printf("region %d\n", try_from_resource(region) != NULL);
		wlr_buffer_unlock(a);
		wlr_buffer_unlock(b);
	} else if (!strcmp(s, "release")) {
		struct wl_resource *r = android_buffer(8, 8, EGL_TEXTURE_RGBA);
		bind_to(0, display);
		struct wlr_buffer *b = try_from_resource(r);
		printf("locked released %d\n", released);
		wlr_buffer_unlock(b);
		printf("unlocked released %d to the buffer %d\n", released, released_resource == r);
		b = try_from_resource(r);
		wlr_buffer_lock(b);
		wlr_buffer_unlock(b);
		printf("still locked released %d\n", released);
		wlr_buffer_unlock(b);
		printf("unlocked again released %d destroyed %d\n", released, destroyed);
	} else if (!strcmp(s, "destroy-while-shown")) {
		struct wl_resource *r = android_buffer(8, 8, EGL_TEXTURE_RGBA);
		bind_to(0, display);
		struct wlr_buffer *b = try_from_resource(r);
		wl_signal_add(&b->events.destroy, &destroy_listener);
		wl_resource_destroy(r);
		printf("dropped %d destroyed %d\n", b->dropped, destroyed);
		bool external = false;
		printf("image %d\n", gles2_wl_buffer_create_image(&egl[0], b, &external) != EGL_NO_IMAGE_KHR);
		wlr_buffer_unlock(b);
		printf("unlocked released %d destroyed %d\n", released, destroyed);
	} else if (!strcmp(s, "destroy-unused")) {
		struct wl_resource *r = android_buffer(8, 8, EGL_TEXTURE_RGBA);
		bind_to(0, display);
		struct wlr_buffer *b = try_from_resource(r);
		wl_signal_add(&b->events.destroy, &destroy_listener);
		wlr_buffer_unlock(b);
		wl_resource_destroy(r);
		printf("released %d destroyed %d\n", released, destroyed);
	} else if (!strcmp(s, "image")) {
		EGLint formats[] = { EGL_TEXTURE_RGBA, EGL_TEXTURE_RGB, EGL_TEXTURE_EXTERNAL_WL };
		bind_to(0, display);
		for (int i = 0; i < 3; i++) {
			struct wl_resource *r = android_buffer(8, 8, formats[i]);
			struct wlr_buffer *b = try_from_resource(r);
			bool external = true;
			EGLImageKHR image = gles2_wl_buffer_create_image(&egl[0], b, &external);
			printf("format 0x%x image %d external %d alpha %d target 0x%x of the resource %d "
			       "no context %d no attribs %d\n", formats[i], (int) (intptr_t) image, external,
			       gles2_wl_buffer_has_alpha(b), last_target, last_buffer == (EGLClientBuffer) r,
			       last_ctx == EGL_NO_CONTEXT, last_attribs == NULL);
			wlr_buffer_unlock(b);
		}
		struct wlr_buffer *b = try_from_resource(android_buffer(8, 8, EGL_TEXTURE_RGBA));
		image_fails = 1;
		bool external = true;
		int made = gles2_wl_buffer_create_image(&egl[0], b, &external) != EGL_NO_IMAGE_KHR;
		printf("driver refuses: image %d external untouched %d\n", made, (int) external);
		image_fails = 0;
		egl[1].exts.KHR_image_base = false;
		printf("display without images: %d\n",
		       gles2_wl_buffer_create_image(&egl[1], b, &external) != EGL_NO_IMAGE_KHR);
		wlr_buffer_unlock(b);
	} else if (!strcmp(s, "renderer-gone")) {
		struct wl_resource *r = android_buffer(8, 8, EGL_TEXTURE_RGBA);
		bind_to(0, display);
		gles2_wl_buffer_unbind_egl(&egl[1]);
		printf("other egl gone: %d\n", try_from_resource(r) != NULL);
		wlr_buffer_unlock(try_from_resource(r));
		gles2_wl_buffer_unbind_egl(&egl[0]);
		queries[0] = 0;
		printf("bound egl gone: %d queries %d\n", try_from_resource(r) != NULL, queries[0]);
		/* The renderer created anew binds again */
		int ok = bind_to(1, display);
		struct wlr_buffer *b = try_from_resource(r);
		printf("rebind %d binds %d: %d\n", ok, binds, b != NULL);
		wlr_buffer_unlock(b);
	} else if (!strcmp(s, "display-gone")) {
		struct wl_resource *r = android_buffer(8, 8, EGL_TEXTURE_RGBA);
		bind_to(0, display);
		struct wlr_buffer *b = try_from_resource(r);
		wl_signal_add(&b->events.destroy, &destroy_listener);
		wlr_buffer_unlock(b);
		close_display();
		printf("buffer destroyed %d\n", destroyed);
		n_android = 0;
		connect_client();
		r = android_buffer(8, 8, EGL_TEXTURE_RGBA);
		printf("before bind %d\n", try_from_resource(r) != NULL);
		int ok = bind_to(0, display);
		b = try_from_resource(r);
		printf("new display %d binds %d ifaces %d: %d\n", ok, binds, n_ifaces, b != NULL);
		wlr_buffer_unlock(b);
	} else {
		fprintf(stderr, "unknown scenario %s\n", s);
		return 2;
	}
	close_display();
	return 0;
}
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    d = tmp_path_factory.mktemp("android-wlegl")
    # The declarations 0062 adds to include/render/gles2.h, as the patch has them
    decls = added(WLR_PATCH, "include/render/gles2.h")
    for name, text in STANDINS.items():
        path = d / "include" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace("@DECLS@", decls))
    (d / "wl_buffer.c").write_text(new_file(WLR_PATCH, "render/gles2/wl_buffer.c"))
    (d / "harness.c").write_text(HARNESS)
    program = compile_c(d / "harness", [d / "wl_buffer.c", d / "harness.c"],
                        flags=["-I", str(d / "include"), "-include", str(d / "include/prelude.h")],
                        pkgs=["wayland-server", "egl"])

    def run(scenario):
        r = subprocess.run([str(program), scenario], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


def test_without_the_extension_nothing_is_bound(run):
    assert run("no-extension") == ["bind 0 binds 0 ifaces 0", "no image_base 0",
                                   "no texture target 0 binds 0"]


def test_the_display_is_bound_once_and_a_new_renderer_takes_over_the_queries(run):
    assert run("bind") == ["first 1 binds 1 ifaces 1",
                           "again 1 binds 1 ifaces 1",
                           # the first renderer's EGL display is no longer asked
                           "buffer 64x32 queries 0 4",
                           "other display 0 binds 1"]


def test_only_android_wlegl_buffers_are_taken(run):
    assert run("kinds") == ["before bind 0", "foreign 0", "same 1 size 1080x2400 locks 2",
                            "region 0"]


def test_the_client_gets_its_buffer_back_once_phoc_lets_go(run):
    assert run("release") == ["locked released 0",
                              "unlocked released 1 to the buffer 1",
                              "still locked released 1",
                              "unlocked again released 2 destroyed 0"]


def test_a_buffer_the_client_destroyed_while_shown_lives_until_phoc_lets_go(run):
    assert run("destroy-while-shown") == ["dropped 1 destroyed 0", "image 0",
                                          "unlocked released 0 destroyed 1"]


def test_an_unused_buffer_goes_with_its_resource(run):
    assert run("destroy-unused") == ["released 1 destroyed 1"]


def test_images_are_made_of_the_resource(run):
    out = run("image")
    target = "target 0x31d5 of the resource 1 no context 1 no attribs 1"
    assert out == [f"format 0x305e image 1 external 0 alpha 1 {target}",   # EGL_TEXTURE_RGBA
                   f"format 0x305d image 2 external 0 alpha 0 {target}",   # EGL_TEXTURE_RGB
                   f"format 0x31da image 3 external 1 alpha 1 {target}",   # EGL_TEXTURE_EXTERNAL_WL
                   "driver refuses: image 0 external untouched 1",
                   "display without images: 0"]


def test_buffers_are_unknown_while_no_renderer_is_bound(run):
    assert run("renderer-gone") == ["other egl gone: 1", "bound egl gone: 0 queries 0",
                                    "rebind 1 binds 1: 1"]


def test_a_new_display_is_bound_anew(run):
    assert run("display-gone") == ["buffer destroyed 1", "before bind 0",
                                   "new display 1 binds 2 ifaces 1: 1"]


# ----- The renderer and phoc around it -----

def test_textures_of_the_buffers_come_from_their_image():
    # The GLES2 renderer makes the EGL image of such a buffer where it makes that of a dma-buf,
    # and its texture the same way; the binding ends with the renderer's EGL display
    renderer = added(WLR_PATCH, "render/gles2/renderer.c")
    assert "gles2_wl_buffer_create_image(renderer->egl," in renderer
    assert "gles2_wl_buffer_unbind_egl(renderer->egl);" in renderer
    texture = added(WLR_PATCH, "render/gles2/texture.c")
    assert re.search(r"gles2_buffer_is_wl\(buffer\)\) \{\s*return gles2_texture_from_image_buffer\("
                     r"renderer, buffer, buffer->width,\s*buffer->height, "
                     r"gles2_wl_buffer_has_alpha\(buffer\)\);", texture)
    egl = added(WLR_PATCH, "render/egl.c")
    assert '"EGL_WL_bind_wayland_display"' in egl
    assert '"eglBindWaylandDisplayWL"' in egl and '"eglQueryWaylandBufferWL"' in egl
    assert "'wl_buffer.c'," in added(WLR_PATCH, "render/gles2/meson.build")


def test_phoc_binds_on_request_before_the_first_client_and_after_a_gpu_reset():
    settings = added(PHOC_PATCH, "src/settings.c")
    assert re.search(r'strcmp \(name, "android-wlegl"\) == 0\) \{\s*'
                     r"config->android_wlegl = parse_boolean \(value, false\);", settings)
    server = added(PHOC_PATCH, "src/server.c")
    assert re.search(r"if \(config->android_wlegl\)\s*phoc_renderer_bind_wayland_display "
                     r"\(self->renderer, self->wl_display\);", server)
    patch = PHOC_PATCH.read_text()
    # in phoc_server_setup, before the socket clients connect to exists
    setup = patch.split("@@ phoc_server_setup", 1)[1].split("\ndiff --git", 1)[0]
    assert "phoc_renderer_bind_wayland_display" in setup
    render = added(PHOC_PATCH, "src/render.c")
    assert "wlr_gles2_renderer_bind_wayland_display (self->wlr_renderer, self->egl_wl_display)" in render
    # recreate_renderer binds the new renderer before the old one goes
    hunk = patch.split("@@ recreate_renderer", 1)[1].split("@@", 1)[0]
    assert "+  bind_wayland_display (self);" in hunk


def test_pkgbuild_applies_both_patches_in_order():
    pkgbuild = (PHOC / "PKGBUILD").read_text()
    applied = re.findall(r'-i "\$srcdir/(\d{4})-', pkgbuild)
    # one after the other, after every patch numbered before them (later ones may follow)
    i = applied.index("0062")
    assert applied[i:i + 2] == ["0062", "0063"]
    assert all(p < "0062" for p in applied[:i])
    assert f'patch -d phoc/subprojects/wlroots-0.20.x -Np1 -i "$srcdir/{WLR_PATCH.name}"' in pkgbuild
    assert f'patch -d phoc -Np1 -i "$srcdir/{PHOC_PATCH.name}"' in pkgbuild


def test_only_the_ultra_turns_it_on():
    # Adreno needs it; the Plinius stays on linux-dmabuf, which its Mali imports
    ctwo = (CTWO / "phoc.ini").read_text()
    assert re.search(r"^\[core\]\n(#.*\n)*android-wlegl = true$", ctwo, re.M)
    for ini in PKG.glob("*/phoc.ini"):
        if ini.parent != CTWO:
            assert "android-wlegl" not in ini.read_text(), ini
    depends = re.search(r"\ndepends=\((.*?)\)\n", (CTWO / "PKGBUILD").read_text(), re.S).group(1)
    assert "'pocketarch-phoc>=0.59.0-39'" in depends
    assert "'libhybris>=0.1.0.20260624-12'" in depends
