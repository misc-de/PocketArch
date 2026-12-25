# libhybris 0009: android_wlegl buffers for a compositor on a wl_display of its own.
#
# phoc on the Edge 50 Ultra binds its wl_display to the EGL display (android-wlegl in phoc.ini,
# pocketarch-phoc 0062/0063). It then asks eglQueryWaylandBufferWL about every wl_buffer a client
# attaches, shm and linux-dmabuf ones too:
#
# - server_wlegl_buffer_from() took the user data of any wl_buffer for its own; it answers only
#   for buffers of android_wlegl now.
# - A handle gralloc could not import left a resource behind whose buffer was deleted; the
#   resource is created only after the import.
# - The EGL image of such a buffer keeps a reference to the native buffer, so a client may
#   destroy the wl_buffer while phoc still shows the image.
#
# server_wlegl_buffer.cpp of the prepared tree (from the source cache) runs against the real
# libwayland-server, with stand-ins for Android's headers, gralloc and the native buffer, which
# counts its references. eglCreateImageKHR and eglDestroyImageKHR of egl/egl.c run against a
# stand-in for Android's EGL and the window system's passthrough as eglplatformcommon has it.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

HYBRIS = PKG / "libhybris"
PATCH = next(HYBRIS.glob("0009-wayland-android_wlegl-*.patch"))

ANDROID = {
    "android-config.h": "#pragma once\n",
    "hardware/gralloc.h": "#pragma once\n",
    "cutils/native_handle.h": r"""
#pragma once
typedef struct native_handle { int version, numFds, numInts; int data[0]; } native_handle_t;
typedef const native_handle_t *buffer_handle_t;
""",
    "system/window.h": r"""
#pragma once
#include <stdint.h>
#include <cutils/native_handle.h>
typedef struct android_native_base_t {
	int magic, version;
	void (*incRef)(struct android_native_base_t *base);
	void (*decRef)(struct android_native_base_t *base);
} android_native_base_t;
typedef struct ANativeWindowBuffer {
	struct android_native_base_t common;
	int width, height, stride, format;
	uint64_t usage;
	buffer_handle_t handle;
} ANativeWindowBuffer_t;
""",
    "hybris/gralloc/gralloc.h": r"""
#pragma once
#include <cutils/native_handle.h>
#ifdef __cplusplus
extern "C" {
#endif
int hybris_gralloc_release(buffer_handle_t handle, int was_allocated);
int hybris_gralloc_import_buffer(buffer_handle_t raw_handle, buffer_handle_t *out_handle);
#ifdef __cplusplus
}
#endif
""",
}

# libhybris' RemoteWindowBuffer, with a reference count that deletes it at zero as
# nativewindowbase.h does; its destructor releases the handle as windowbuffer.cpp does
WINDOWBUFFER = r"""
#pragma once
#include <system/window.h>
#include <hybris/gralloc/gralloc.h>
extern int live_buffers;
class RemoteWindowBuffer : public ANativeWindowBuffer {
public:
	RemoteWindowBuffer(unsigned int w, unsigned int h, unsigned int s, unsigned int f,
			   uint64_t u, buffer_handle_t hnd) : refs(0), m_allocated(false) {
		width = w; height = h; stride = s; format = f; usage = u; handle = hnd;
		common.incRef = inc; common.decRef = dec;
		live_buffers++;
	}
	~RemoteWindowBuffer() { hybris_gralloc_release(handle, m_allocated); live_buffers--; }
	void setAllocated(bool allocated) { m_allocated = allocated; }
	bool isAllocated() const { return m_allocated; }
	int refs;
private:
	static void inc(android_native_base_t *b) { static_cast<RemoteWindowBuffer *>((ANativeWindowBuffer *) b)->refs++; }
	static void dec(android_native_base_t *b) {
		RemoteWindowBuffer *self = static_cast<RemoteWindowBuffer *>((ANativeWindowBuffer *) b);
		if (--self->refs == 0)
			delete self;
	}
	bool m_allocated;
};
"""

SERVER_HARNESS = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-server.h>
#include "server_wlegl_buffer.h"

int live_buffers;
static int imports, import_fails, releases, released_allocated = -1;
static native_handle_t raw = { 12, 0, 0 }, imported = { 12, 0, 0 };
static buffer_handle_t import_from;

extern "C" int hybris_gralloc_import_buffer(buffer_handle_t raw_handle, buffer_handle_t *out)
{
	imports++;
	import_from = raw_handle;
	if (import_fails)
		return -22;
	*out = &imported;
	return 0;
}
extern "C" int hybris_gralloc_release(buffer_handle_t handle, int was_allocated)
{
	assert(handle == &imported);
	releases++;
	released_allocated = was_allocated;
	return 0;
}

static int count_buffers(struct wl_client *client)
{
	int n = 0;
	wl_client_for_each_resource(client, [](struct wl_resource *r, void *data) {
		if (!strcmp(wl_resource_get_class(r), "wl_buffer"))
			(*(int *) data)++;
		return WL_ITERATOR_CONTINUE;
	}, &n);
	return n;
}

static void shm_destroy(struct wl_client *, struct wl_resource *resource)
{
	wl_resource_destroy(resource);
}
static const struct wl_buffer_interface shm_impl = { shm_destroy };

int main(int argc, char **argv)
{
	int fds[2];
	assert(socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, fds) == 0);
	struct wl_display *display = wl_display_create();
	struct wl_client *client = wl_client_create(display, fds[0]);
	const char *s = argv[1];
	static int user_data = 42;

	if (!strcmp(s, "foreign")) {
		/* An shm buffer with user data of its own, a buffer without any, none at all */
		struct wl_resource *shm = wl_resource_create(client, &wl_buffer_interface, 1, 0);
		wl_resource_set_implementation(shm, &shm_impl, &user_data, NULL);
		struct wl_resource *bare = wl_resource_create(client, &wl_buffer_interface, 1, 0);
		printf("shm %d bare %d null %d\n", server_wlegl_buffer_from(shm) != NULL,
		       server_wlegl_buffer_from(bare) != NULL, server_wlegl_buffer_from(NULL) != NULL);
	} else if (!strcmp(s, "own")) {
		server_wlegl_buffer *b = server_wlegl_buffer_create(client, 0, 1220, 2712, 1280, 1, 0x933, &raw, NULL);
		printf("buffer %d imported %d from the raw handle %d resources %d\n", b != NULL, imports,
		       import_from == &raw, count_buffers(client));
		printf("from %d size %dx%d stride %d format %d handle %d refs %d\n",
		       server_wlegl_buffer_from(b->resource) == b, b->buf->width, b->buf->height,
		       b->buf->stride, b->buf->format, b->buf->handle == &imported, b->buf->refs);
		wl_resource_destroy(b->resource);
		printf("destroyed: releases %d as imported %d live %d resources %d\n", releases,
		       released_allocated == 0, live_buffers, count_buffers(client));
	} else if (!strcmp(s, "import-fails")) {
		import_fails = 1;
		server_wlegl_buffer *b = server_wlegl_buffer_create(client, 0, 64, 64, 64, 1, 0, &raw, NULL);
		printf("buffer %d imports %d releases %d live %d resources %d\n", b != NULL, imports,
		       releases, live_buffers, count_buffers(client));
	} else if (!strcmp(s, "held")) {
		/* An EGL image holds the native buffer: it outlives the resource */
		server_wlegl_buffer *b = server_wlegl_buffer_create(client, 0, 64, 64, 64, 1, 0, &raw, NULL);
		ANativeWindowBuffer *anwb = b->buf;
		anwb->common.incRef(&anwb->common);
		wl_resource_destroy(b->resource);
		printf("resource gone: releases %d live %d\n", releases, live_buffers);
		anwb->common.decRef(&anwb->common);
		printf("image gone: releases %d live %d\n", releases, live_buffers);
	} else {
		fprintf(stderr, "unknown scenario %s\n", s);
		return 2;
	}
	wl_display_destroy_clients(display);
	wl_display_destroy(display);
	close(fds[1]);
	return 0;
}
"""

IMAGE_HARNESS = r"""
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <system/window.h>

#define EGL_NATIVE_BUFFER_HYBRIS 0x3140
struct _EGLDisplay;
struct egl_image {
	EGLImageKHR egl_image;
	EGLenum target;
	struct _EGLDisplay *ws_dpy;
	EGLClientBuffer ws_buffer;
};

/* Android's EGL */
static int driver_fails, destroy_fails;
static EGLenum driver_target;
static EGLClientBuffer driver_buffer;
static EGLImageKHR driver_create(EGLDisplay dpy, EGLContext ctx, EGLenum target, EGLClientBuffer buffer, const EGLint *attribs)
{
	driver_target = target;
	driver_buffer = buffer;
	return driver_fails ? EGL_NO_IMAGE_KHR : (EGLImageKHR) 0x1000;
}
static EGLBoolean driver_destroy(EGLDisplay dpy, EGLImageKHR image)
{
	return destroy_fails ? EGL_FALSE : EGL_TRUE;
}
static void driver_texture(GLenum target, GLeglImageOES image) {}
#define HYBRIS_DLSYSM(lib, fptr, sym) do { \
	if (!strcmp(sym, "eglCreateImageKHR")) *(void **) (fptr) = (void *) driver_create; \
	else if (!strcmp(sym, "eglDestroyImageKHR")) *(void **) (fptr) = (void *) driver_destroy; \
	else *(void **) (fptr) = (void *) driver_texture; \
} while (0)

static EGLImageKHR (*_eglCreateImageKHR)(EGLDisplay, EGLContext, EGLenum, EGLClientBuffer, const EGLint *);
static EGLBoolean (*_eglDestroyImageKHR)(EGLDisplay, EGLImageKHR);
static void (*_glEGLImageTargetTexture2DOES)(GLenum, GLeglImageOES);
static void (*_glEGLImageTargetRenderbufferStorageOES)(GLenum, GLeglImageOES);
static struct _EGLDisplay *hybris_egl_display_get_mapping(EGLDisplay dpy) { return NULL; }
static EGLClientBuffer hybris_dmabuf_native_buffer(const EGLint *attribs) { return NULL; }

/* A native buffer that counts its references */
static int refs;
static void inc(struct android_native_base_t *b) { refs++; }
static void dec(struct android_native_base_t *b) { refs--; }
static struct ANativeWindowBuffer anwb = { .common = { .incRef = inc, .decRef = dec } };
static int wl_buffer_of_android_wlegl, wl_buffer_of_shm;

/* eglplatformcommon_passthroughImageKHR: a wl_buffer of android_wlegl becomes its native buffer */
static void ws_passthroughImageKHR(EGLContext *ctx, EGLenum *target, EGLClientBuffer *buffer, const EGLint **attribs)
{
	if (*target == EGL_WAYLAND_BUFFER_WL && *buffer == (EGLClientBuffer) &wl_buffer_of_android_wlegl) {
		*buffer = (EGLClientBuffer) &anwb;
		*target = EGL_NATIVE_BUFFER_ANDROID;
		*ctx = EGL_NO_CONTEXT;
		*attribs = NULL;
	}
}

@CODE@

int main(int argc, char **argv)
{
	const char *s = argv[1];
	EGLDisplay dpy = (EGLDisplay) 1;
	if (!strcmp(s, "wayland")) {
		EGLImageKHR image = _my_eglCreateImageKHR(dpy, EGL_NO_CONTEXT, EGL_WAYLAND_BUFFER_WL,
							  (EGLClientBuffer) &wl_buffer_of_android_wlegl, NULL);
		printf("created %d driver got the native buffer %d refs %d\n", image != NULL,
		       driver_target == EGL_NATIVE_BUFFER_ANDROID && driver_buffer == (EGLClientBuffer) &anwb, refs);
		destroy_fails = 1;
		EGLBoolean ok = _my_eglDestroyImageKHR(dpy, image);
		printf("destroy refused %d refs %d\n", ok, refs);
		destroy_fails = 0;
		ok = _my_eglDestroyImageKHR(dpy, image);
		printf("destroyed %d refs %d\n", ok, refs);
	} else if (!strcmp(s, "refused")) {
		driver_fails = 1;
		EGLImageKHR image = _my_eglCreateImageKHR(dpy, EGL_NO_CONTEXT, EGL_WAYLAND_BUFFER_WL,
							  (EGLClientBuffer) &wl_buffer_of_android_wlegl, NULL);
		printf("created %d refs %d\n", image != NULL, refs);
		/* A buffer of another kind stays EGL_WAYLAND_BUFFER_WL: the driver refuses it */
		image = _my_eglCreateImageKHR(dpy, EGL_NO_CONTEXT, EGL_WAYLAND_BUFFER_WL,
					      (EGLClientBuffer) &wl_buffer_of_shm, NULL);
		printf("shm created %d driver target 0x%x refs %d\n", image != NULL, driver_target, refs);
	} else if (!strcmp(s, "native")) {
		/* Images of other targets take no reference */
		EGLImageKHR image = _my_eglCreateImageKHR(dpy, EGL_NO_CONTEXT, EGL_NATIVE_BUFFER_ANDROID,
							  (EGLClientBuffer) &anwb, NULL);
		printf("created %d refs %d\n", image != NULL, refs);
		EGLBoolean ok = _my_eglDestroyImageKHR(dpy, image);
		printf("destroyed %d refs %d\n", ok, refs);
	} else {
		fprintf(stderr, "unknown scenario %s\n", s);
		return 2;
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("libhybris", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "libhybris" / "hybris"


def android_headers(d):
    for name, text in ANDROID.items():
        path = d / "android" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return d / "android"


def runner(program):
    def run(scenario):
        r = subprocess.run([str(program), scenario], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


@pytest.fixture(scope="module")
def server(prepared, tmp_path_factory):
    if shutil.which("c++") is None:
        pytest.skip("no C++ compiler")
    d = tmp_path_factory.mktemp("wlegl-server")
    common = prepared / "platforms/common"
    for name in ("server_wlegl_buffer.cpp", "server_wlegl_buffer.h", "server_wlegl.h",
                 "server_wlegl_private.h"):
        shutil.copy(common / name, d / name)
    (d / "windowbuffer.h").write_text(WINDOWBUFFER)
    (d / "harness.cpp").write_text(SERVER_HARNESS)
    program = compile_c(d / "harness", [d / "server_wlegl_buffer.cpp", d / "harness.cpp"],
                        cc="c++", flags=["-std=gnu++17", "-I", str(d), "-I", str(android_headers(d))],
                        pkgs=["wayland-server"])
    return runner(program)


@pytest.fixture(scope="module")
def image(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("wlegl-image")
    text = (prepared / "egl/egl.c").read_text()
    # From eglCreateImageKHR up to the end of eglDestroyImageKHR
    code = text[text.index("static EGLImageKHR _my_eglCreateImageKHR("):]
    code = code[:code.index("\n}\n", code.index("EGLBoolean _my_eglDestroyImageKHR(")) + 3]
    (d / "harness.c").write_text(IMAGE_HARNESS.replace("@CODE@", code))
    program = compile_c(d / "harness", [d / "harness.c"], flags=["-I", str(android_headers(d))])
    return runner(program)


def test_pkgbuild_applies_the_patch_last():
    pkgbuild = (HYBRIS / "PKGBUILD").read_text()
    applied = re.findall(r"patch -Np1 -i \.\./(\d{4})-", pkgbuild)
    # Only 0010 (properties), 0011 (exit destructors) and 0012 (buffer age), other files, follow it
    assert applied[-4:] == ["0009", "0010", "0011", "0012"] and applied == sorted(applied)
    assert PATCH.name in pkgbuild


def test_buffers_of_other_kinds_are_not_taken_for_android_wlegl(server):
    # Before the patch the shm buffer's user data came back as a server_wlegl_buffer
    assert server("foreign") == ["shm 0 bare 0 null 0"]


def test_an_android_wlegl_buffer_is_found_and_released_with_its_resource(server):
    assert server("own") == [
        "buffer 1 imported 1 from the raw handle 1 resources 1",
        "from 1 size 1220x2712 stride 1280 format 1 handle 1 refs 1",
        "destroyed: releases 1 as imported 1 live 0 resources 0"]


def test_a_handle_gralloc_refuses_leaves_no_resource(server):
    assert server("import-fails") == ["buffer 0 imports 1 releases 0 live 0 resources 0"]


def test_a_buffer_outlives_its_resource_while_held(server):
    assert server("held") == ["resource gone: releases 0 live 1", "image gone: releases 1 live 0"]


def test_an_image_of_a_wayland_buffer_holds_its_native_buffer(image):
    assert image("wayland") == ["created 1 driver got the native buffer 1 refs 1",
                                # the driver kept the image: so does the reference
                                "destroy refused 0 refs 1",
                                "destroyed 1 refs 0"]


def test_no_reference_without_an_image(image):
    assert image("refused") == ["created 0 refs 0", "shm created 0 driver target 0x31d5 refs 0"]


def test_images_of_other_targets_take_no_reference(image):
    assert image("native") == ["created 1 refs 0", "destroyed 1 refs 0"]
