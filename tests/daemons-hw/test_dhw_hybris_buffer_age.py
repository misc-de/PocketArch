# libhybris 0012: the wayland window reports the real age of each buffer.
#
# BaseNativeWindow answered NATIVE_WINDOW_BUFFER_AGE with a fixed 2. Adreno's EGL (Edge 50 Ultra)
# takes the window's answer for EGL_BUFFER_AGE_EXT; Mali's counts by itself. Measured on the Ultra
# with a probe that draws each frame in its own colour and reads the buffer back before drawing:
# reported 2 for every frame, held were none (the first three frames) and then the frame from three
# swaps before. Firefox redraws only what changed since the age it is told, so pages flickered
# while they loaded.
#
# The window code of the prepared tree (from the source cache: nativewindowbase.cpp,
# wayland_window_common.cpp, egl/platforms/wayland/wayland_window.cpp) is compiled for the host
# against the Android headers of our android-headers package and runs against a real
# libwayland-server compositor (c/hv_fake_compositor.c) on a socket pair. The harness plays the
# driver as eglSwapBuffers drives it: dequeue, ask the age, draw, queue, finishSwap. gralloc is a
# memfd per buffer, so every frame writes its number into the buffer and the harness reads back
# what the buffer really holds when it comes again.

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from conftest import PKG, REPO, compile_c
from dhw_harness import HERE
from hybris_vulkan_harness import generate_protocol
from prepare_helper import SRCDEST, Unavailable, run_prepare

HYBRIS = PKG / "libhybris"
PATCH = next(HYBRIS.glob("0012-wayland-report-the-real-age-*.patch"))

# The headers are arch "any": the package from our repository or the pacman cache, unpacked once
PACKAGES = (REPO / "build" / "repo" / "local", REPO / "build" / "cache" / "pacman")
HEADER_CACHE = REPO / "build" / "test-cache" / "android-headers"

HARNESS = r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <map>
#include "wayland_window.h"
#include "linux-dmabuf-unstable-v1-client-protocol.h"

/* gralloc: a memfd per buffer as large as its pixels, mapped for the "driver" below */
struct mapping { void *addr; size_t size; };
static std::map<buffer_handle_t, mapping> maps;
static int allocations;

extern "C" int hybris_gralloc_allocate(int width, int height, int format, int usage,
				       buffer_handle_t *handle, uint32_t *stride)
{
	size_t size = (size_t) width * height * 4;
	int fd = memfd_create("gralloc", MFD_CLOEXEC);
	assert(fd >= 0 && ftruncate(fd, size) == 0);
	native_handle_t *h = (native_handle_t *) calloc(1, sizeof(native_handle_t) + sizeof(int));
	h->version = sizeof(native_handle_t);
	h->numFds = 1;
	h->data[0] = fd;
	void *addr = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	assert(addr != MAP_FAILED);
	maps[h] = {addr, size};
	*handle = h;
	*stride = width;
	allocations++;
	return 0;
}
extern "C" int hybris_gralloc_release(buffer_handle_t handle, int was_allocated)
{
	munmap(maps[handle].addr, maps[handle].size);
	maps.erase(handle);
	close(handle->data[0]);
	free((void *) handle);
	return 0;
}
extern "C" int sync_wait(int fd, int timeout) { return 0; }
extern "C" void hybris_dump_buffer_to_file(struct ANativeWindowBuffer *buf) {}

/* The driver draws the frame's number into the buffer; 0 means it holds no frame */
static uint32_t held(ANativeWindowBuffer *b) { return *(uint32_t *) maps[b->handle].addr; }
static void draw(ANativeWindowBuffer *b, uint32_t frame) { *(uint32_t *) maps[b->handle].addr = frame; }

static struct wl_compositor *compositor;
static struct zwp_linux_dmabuf_v1 *dmabuf;
static void global(void *data, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t ver)
{
	if (!strcmp(iface, "wl_compositor"))
		compositor = (struct wl_compositor *) wl_registry_bind(reg, name, &wl_compositor_interface, 4);
	else if (!strcmp(iface, "zwp_linux_dmabuf_v1"))
		dmabuf = (struct zwp_linux_dmabuf_v1 *) wl_registry_bind(reg, name, &zwp_linux_dmabuf_v1_interface, 3);
}
static void global_remove(void *data, struct wl_registry *reg, uint32_t name) {}
static const struct wl_registry_listener registry_listener = {global, global_remove};

static int ask(ANativeWindow *win, int what)
{
	int value = -1;
	assert(win->query(win, what, &value) == 0);
	return value;
}

int main(int argc, char **argv)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	/* argv[1]: the compositor, then the commands */
	int sv[2];
	assert(socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) == 0);
	pid_t server = fork();
	if (server == 0) {
		char fd[16];
		int s = dup(sv[0]);
		snprintf(fd, sizeof fd, "%d", s);
		execl(argv[1], argv[1], fd, (char *) NULL);
		_exit(127);
	}
	close(sv[0]);
	struct wl_display *dpy = wl_display_connect_to_fd(sv[1]);
	struct wl_registry *registry = wl_display_get_registry(dpy);
	wl_registry_add_listener(registry, &registry_listener, NULL);
	wl_display_roundtrip(dpy);
	assert(compositor && dmabuf);

	struct wl_surface *surface = wl_compositor_create_surface(compositor);
	struct wl_egl_window *egl = wl_egl_window_create(surface, 64, 64);
	WaylandNativeWindow *native = new WaylandNativeWindow(egl, dpy, NULL, dmabuf);
	ANativeWindow *win = static_cast<ANativeWindow *>(native);
	uint32_t frame = 0;

	for (int i = 2; i < argc; i++) {
		const char *a = argv[i];
		int n, w, h;
		if (sscanf(a, "count:%d", &n) == 1) {
			assert(win->perform(win, NATIVE_WINDOW_SET_BUFFER_COUNT, n) == 0);
		} else if (sscanf(a, "resize:%d,%d", &w, &h) == 2) {
			wl_egl_window_resize(egl, w, h, 0, 0);
		} else if (sscanf(a, "frames:%d", &n) == 1) {
			for (int f = 0; f < n; f++) {
				ANativeWindowBuffer *b = NULL;
				int fence = -1;
				assert(win->dequeueBuffer(win, &b, &fence) == 0 && b);
				int age = ask(win, NATIVE_WINDOW_BUFFER_AGE);
				uint32_t was = held(b);
				frame++;
				printf("frame %u age %d holds %d %dx%d\n", frame, age, was ? (int) (frame - was) : 0,
				       b->width, b->height);
				native->prepareSwap(NULL, 0);
				draw(b, frame);
				assert(win->queueBuffer(win, b, -1) == 0);
				native->finishSwap();
			}
		} else if (!strcmp(a, "age")) {
			printf("age %d\n", ask(win, NATIVE_WINDOW_BUFFER_AGE));
		} else if (!strcmp(a, "queries")) {
			printf("width %d height %d format %d min-undequeued %d valid %d unknown %d\n",
			       ask(win, NATIVE_WINDOW_WIDTH), ask(win, NATIVE_WINDOW_HEIGHT),
			       ask(win, NATIVE_WINDOW_FORMAT), ask(win, NATIVE_WINDOW_MIN_UNDEQUEUED_BUFFERS),
			       ask(win, NATIVE_WINDOW_IS_VALID), win->query(win, 4242, &n));
		} else {
			fprintf(stderr, "unknown command %s\n", a);
			return 2;
		}
	}
	printf("allocations %d\n", allocations);
	wl_display_disconnect(dpy);
	int status;
	waitpid(server, &status, 0);
	return 0;
}
"""


def android_headers():
    """include/android of the newest android-headers package, unpacked under build/test-cache"""
    packages = sorted(p for d in PACKAGES for p in d.glob("android-headers-*-any.pkg.tar.*")
                      if not p.name.endswith(".sig"))
    if not packages or shutil.which("tar") is None:
        pytest.skip("no android-headers package in build/repo/local or build/cache/pacman")
    pkg = packages[-1]
    target = HEADER_CACHE / pkg.name.split(".pkg.tar")[0]
    if not (target / "usr/include/android/system/window.h").exists():
        HEADER_CACHE.mkdir(parents=True, exist_ok=True)
        # Unpacked beside and renamed: test groups running side by side never see half a tree
        tmp = Path(tempfile.mkdtemp(dir=HEADER_CACHE, prefix=".unpack-"))
        try:
            subprocess.run(["tar", "-xf", str(pkg), "-C", str(tmp), "usr/include"], check=True,
                           capture_output=True)
            os.rename(tmp, target)
        except OSError:  # another group was first
            pass
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return target / "usr/include/android"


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


@pytest.fixture(scope="module")
def window(prepared, tmp_path_factory):
    if shutil.which("c++") is None or shutil.which("wayland-scanner") is None:
        pytest.skip("no C++ compiler or wayland-scanner")
    android = android_headers()
    d = tmp_path_factory.mktemp("buffer-age")
    # The client protocols as the build generates them: android_wlegl and unstable linux-dmabuf
    r = subprocess.run(["pkg-config", "--variable=pkgdatadir", "wayland-protocols"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("no wayland-protocols on the host")
    unstable = Path(r.stdout.strip()) / "unstable/linux-dmabuf/linux-dmabuf-unstable-v1.xml"
    wlegl = prepared / "platforms/common/wayland-android.xml"
    for xml, name in ((wlegl, "wayland-android"), (unstable, "linux-dmabuf-unstable-v1")):
        subprocess.run(["wayland-scanner", "client-header", str(xml), str(d / f"{name}-client-protocol.h")], check=True)
        subprocess.run(["wayland-scanner", "private-code", str(xml), str(d / f"{name}-protocol.c")], check=True)
    # Compiled as C++ the interfaces are const and so internal, unless their extern "C" declarations
    # from the headers come first
    (d / "protocols.cpp").write_text("".join(
        f'#include "{name}-client-protocol.h"\n#include "{name}-protocol.c"\n'
        for name in ("wayland-android", "linux-dmabuf-unstable-v1")))
    (d / "harness.cpp").write_text(HARNESS)
    includes = [f"-I{p}" for p in (d, prepared / "common", prepared / "platforms/common",
                                   prepared / "platforms/wayland", prepared / "include",
                                   prepared / "egl", prepared / "egl/platforms/common",
                                   prepared / "egl/platforms/wayland", android)]
    sources = [prepared / "platforms/common/nativewindowbase.cpp",
               prepared / "platforms/wayland/wayland_window_common.cpp",
               prepared / "egl/platforms/wayland/wayland_window.cpp",
               d / "protocols.cpp", d / "harness.cpp"]
    # As the PKGBUILD configures it (--disable-wayland_serverside_buffers)
    exe = compile_c(d / "harness", sources, cc="c++",
                    flags=["-std=gnu++17", "-pthread", "-DHYBRIS_NO_SERVER_SIDE_BUFFERS", *includes],
                    pkgs=["wayland-client", "wayland-egl"])
    s = tmp_path_factory.mktemp("buffer-age-compositor")
    generate_protocol(s, server=True)
    server = compile_c(s / "hv_fake_compositor", [HERE / "c" / "hv_fake_compositor.c",
                                                   s / "linux-dmabuf-v1-protocol.c"],
                       flags=[f"-I{s}"], pkgs=("wayland-server",), counted=False)

    def run(*commands):
        r = subprocess.run([str(exe), str(server), *commands], capture_output=True, text=True,
                           timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


def frames(out):
    """(reported age, what the buffer held) per frame"""
    return [tuple(map(int, m.groups())) for l in out
            if (m := re.match(r"frame \d+ age (-?\d+) holds (\d+)", l))]


def test_every_frame_is_told_what_its_buffer_holds(window):
    out = window("frames:9")
    # Three new buffers, then each one comes back with the frame from three swaps before
    assert frames(out) == [(0, 0)] * 3 + [(3, 3)] * 6
    assert "allocations 3" in out
    # Each buffer went to the compositor once, through linux-dmabuf
    assert sum(l.startswith("server: create_immed 64x64") for l in out) == 3


def test_two_buffers_alternate(window):
    out = window("count:2", "frames:6")
    assert frames(out) == [(0, 0)] * 2 + [(2, 2)] * 4


def test_buffers_allocated_anew_for_another_size_hold_nothing(window):
    out = window("frames:5", "resize:48,32", "frames:7")
    ages = frames(out)
    assert ages[:5] == [(0, 0)] * 3 + [(3, 3)] * 2
    sizes = re.findall(r"frame \d+ age -?\d+ holds \d+ (\d+x\d+)", "\n".join(out))
    assert sizes == ["64x64"] * 5 + ["48x32"] * 7
    # The three buffers of the new size hold nothing when they come first
    assert ages[5:8] == [(0, 0)] * 3
    assert ages[8:] == [(3, 3)] * 4
    assert "allocations 6" in out


def test_the_age_is_0_before_any_buffer_was_dequeued(window):
    assert window("age") == ["age 0", "allocations 3"]


def test_other_queries_still_come_from_the_base_window(window):
    out = window("queries")
    # BAD_VALUE (-1 in libhybris' nativewindowbase.h) for what the base does not know
    assert out[0] == "width 64 height 64 format 1 min-undequeued 1 valid 1 unknown -1"


def test_pkgbuild_applies_the_patch():
    pkgbuild = (HYBRIS / "PKGBUILD").read_text()
    assert pkgbuild.rstrip().count(f"patch -Np1 -i ../{PATCH.name}") == 1
    assert PATCH.name in pkgbuild.split("sha256sums=")[0]
