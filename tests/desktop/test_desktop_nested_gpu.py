# pocketarch-wlroots0.20 and pocketarch-xorg-xwayland: the desktops on a monitor draw on the GPU.
#
# Sway, labwc and Xwayland run nested in a window of phoc's. On Qualcomm's Adreno, phoc imports
# no RGB dma-bufs, so their windows reach it as gralloc buffers over libhybris' android_wlegl:
# wlroots 0005 and Xwayland 0003 ask hybris_gbm for the gralloc handle behind a buffer's dma-buf
# (hybris_gbm_buffer_handle) and send it with create_handle, add_fd and create_buffer. Their
# clients in turn reach them the same way: wlroots 0004 binds the compositor's display to its
# EGL display (WLR_EGL_BIND_WAYLAND_DISPLAY=1), with 0001 to 0003 as phoc carries them.
#
# The code both patches add for the hand-over runs here as the patches have it, against the real
# libwayland: a server that offers android_wlegl on a socket pair (what phoc does through
# libhybris) and a stand-in for hybris_gbm, loaded as a *_gbm.so the way libgbm loads it.
# wl_buffer.c of 0003 with 0004 runs with the stand-ins of phoc's test.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, compile_c
from test_desktop_phoc_android_wlegl import STANDINS, added, new_file

WLROOTS = PKG / "pocketarch-wlroots0.20"
XWAYLAND = PKG / "pocketarch-xorg-xwayland"
PHOC = PKG / "pocketarch-phoc"
GBM = PKG / "hybris-gbm"


def patch(pkg, number):
    return next(pkg.glob(f"{number}-*.patch"))


WLR_0003 = patch(WLROOTS, "0003")
WLR_0004 = patch(WLROOTS, "0004")
WLR_0005 = patch(WLROOTS, "0005")
XW_0001 = patch(XWAYLAND, "0001")
XW_0002 = patch(XWAYLAND, "0002")
XW_0003 = patch(XWAYLAND, "0003")


def section(patch_file, path):
    """The part of the patch that changes path, its diff header included."""
    text = patch_file.read_text()
    start = text.index(f"diff --git a/{path} b/{path}\n")
    end = text.find("\ndiff --git", start + 1)
    return text[start:] if end < 0 else text[start:end + 1]


# ----- The hand-over over android_wlegl -----

SERVER = r"""
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>
#include <wayland-server.h>
#include "android-wlegl-server-protocol.h"

/* The dma-buf the buffer was made of: what the received fds must refer to */
int server_backing_fd = -1;
static struct wl_display *display;
static pthread_t thread;
static int handles, buffers;

struct handle { int num_fds, n; int fds[16]; struct wl_array ints; };

static int same_file(int fd)
{
	struct stat a, b;
	return fstat(fd, &a) == 0 && fstat(server_backing_fd, &b) == 0 &&
	       a.st_dev == b.st_dev && a.st_ino == b.st_ino;
}
static void handle_add_fd(struct wl_client *client, struct wl_resource *resource, int32_t fd)
{
	struct handle *h = wl_resource_get_user_data(resource);
	if (h->n < 16)
		h->fds[h->n++] = fd;
	else
		close(fd);
}
static void handle_destroy(struct wl_client *client, struct wl_resource *resource)
{
	wl_resource_destroy(resource);
}
static void handle_free(struct wl_resource *resource)
{
	struct handle *h = wl_resource_get_user_data(resource);
	for (int i = 0; i < h->n; i++)
		close(h->fds[i]);
	wl_array_release(&h->ints);
	free(h);
	printf("server: handle gone\n");
}
static const struct android_wlegl_handle_interface handle_impl = { handle_add_fd, handle_destroy };

static void create_handle(struct wl_client *client, struct wl_resource *resource, uint32_t id,
			  int32_t num_fds, struct wl_array *ints)
{
	struct handle *h = calloc(1, sizeof(*h));
	h->num_fds = num_fds;
	wl_array_init(&h->ints);
	wl_array_copy(&h->ints, ints);
	struct wl_resource *r = wl_resource_create(client, &android_wlegl_handle_interface, 1, id);
	wl_resource_set_implementation(r, &handle_impl, h, handle_free);
	handles++;
}
static void buffer_destroy(struct wl_client *client, struct wl_resource *resource)
{
	wl_resource_destroy(resource);
}
static const struct wl_buffer_interface buffer_impl = { buffer_destroy };

static void create_buffer(struct wl_client *client, struct wl_resource *resource, uint32_t id,
			  int32_t width, int32_t height, int32_t stride, int32_t format, int32_t usage,
			  struct wl_resource *handle)
{
	struct handle *h = wl_resource_get_user_data(handle);
	int same = h->n > 0, n_ints = h->ints.size / sizeof(int32_t), counting = 1;
	const int32_t *ints = h->ints.data;
	for (int i = 0; i < h->n; i++)
		same &= same_file(h->fds[i]);
	for (int i = 1; i < n_ints; i++)
		counting &= ints[i] == ints[i - 1] + 1;
	printf("server: buffer %dx%d stride %d format %d usage 0x%x, fds %d of %d, same file %d, "
	       "ints %d from %d counting %d\n", width, height, stride, format, usage, h->n, h->num_fds,
	       same, n_ints, n_ints ? ints[0] : -1, counting);
	struct wl_resource *r = wl_resource_create(client, &wl_buffer_interface, 1, id);
	wl_resource_set_implementation(r, &buffer_impl, NULL, NULL);
	buffers++;
}
static void get_server_buffer_handle(struct wl_client *client, struct wl_resource *resource,
				     uint32_t id, int32_t width, int32_t height, int32_t format,
				     int32_t usage)
{
}
static const struct android_wlegl_interface wlegl_impl = {
	create_handle, create_buffer, get_server_buffer_handle,
};
static void bind_wlegl(struct wl_client *client, void *data, uint32_t version, uint32_t id)
{
	struct wl_resource *r = wl_resource_create(client, &android_wlegl_interface, version, id);
	wl_resource_set_implementation(r, &wlegl_impl, NULL, NULL);
}
static void *run(void *data)
{
	wl_display_run(display);
	return NULL;
}
void server_start(int fd)
{
	display = wl_display_create();
	wl_global_create(display, &android_wlegl_interface, 2, NULL, bind_wlegl);
	wl_client_create(display, fd);
	pthread_create(&thread, NULL, run, NULL);
}
void server_stop(void)
{
	wl_display_terminate(display);
	pthread_join(thread, NULL);
	printf("server: handles %d buffers %d\n", handles, buffers);
	wl_display_destroy_clients(display);
	wl_display_destroy(display);
}
"""

# A stand-in for hybris_gbm: hybris_gbm_buffer_handle() as hybris_gbm.c has it, with the
# buffer's own fds (copies of its dma-buf) and its ints
BACKEND = r"""
#include <string.h>
#include <unistd.h>
int fake_mode;			/* 1: no such buffer, 2: no ints */
int fake_num_fds = 2, fake_num_ints = 20;
int fake_calls, fake_last_fd, fake_room_fds, fake_room_ints, fake_given[16];
int hybris_gbm_buffer_handle(int fd, int info[5], int *fds, int *num_fds, int *ints, int *num_ints)
{
	fake_calls++;
	fake_last_fd = fd;
	fake_room_fds = *num_fds;
	fake_room_ints = *num_ints;
	if (fake_mode == 1 || *num_fds < fake_num_fds || *num_ints < fake_num_ints)
		return -1;
	const int v[5] = { 1080, 2400, 1088, 5, 0xb22 };
	memcpy(info, v, sizeof(v));
	for (int i = 0; i < fake_num_fds; i++)
		fds[i] = fake_given[i] = dup(fd);
	for (int i = 0; i < fake_num_ints; i++)
		ints[i] = 100 + i;
	*num_fds = fake_num_fds;
	*num_ints = fake_mode == 2 ? 0 : fake_num_ints;
	return 0;
}
"""

# What the compositor of the other kind is: a *_gbm.so without the function
NO_SYMBOL = "int not_hybris_gbm;\n"

HARNESS = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-client.h>
#include "android-wlegl-client-protocol.h"

void server_start(int fd);
void server_stop(void);
extern int server_backing_fd;
struct wl_buffer *subject_import(struct android_wlegl *wlegl, int fd, int n_planes);

static struct android_wlegl *wlegl;
static void global(void *data, struct wl_registry *registry, uint32_t name, const char *iface,
		   uint32_t version)
{
	if (strcmp(iface, android_wlegl_interface.name) == 0)
		wlegl = wl_registry_bind(registry, name, &android_wlegl_interface, 1);
}
static void global_remove(void *data, struct wl_registry *registry, uint32_t name)
{
}
static const struct wl_registry_listener registry_listener = { global, global_remove };

/* argv: scenario, global or local, the libraries to load first */
int main(int argc, char **argv)
{
	const char *s = argv[1];
	int flags = RTLD_NOW | (strcmp(argv[2], "global") == 0 ? RTLD_GLOBAL : RTLD_LOCAL);
	void *fake = NULL;
	for (int i = 3; i < argc; i++) {
		void *lib = dlopen(argv[i], flags);
		assert(lib);
		if (dlsym(lib, "fake_mode"))
			fake = lib;
	}
#define FAKE(name) (*(int *) dlsym(fake, #name))

	int backing = memfd_create("dma-buf", MFD_CLOEXEC);
	assert(backing >= 0 && ftruncate(backing, 4096) == 0);
	server_backing_fd = backing;
	int sv[2];
	assert(socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) == 0);
	server_start(sv[0]);
	struct wl_display *display = wl_display_connect_to_fd(sv[1]);
	assert(display);
	struct wl_registry *registry = wl_display_get_registry(display);
	wl_registry_add_listener(registry, &registry_listener, NULL);
	wl_display_roundtrip(display);
	assert(wlegl);

	int planes = 1, times = 1;
	if (!strcmp(s, "fail"))
		FAKE(fake_mode) = 1;
	else if (!strcmp(s, "no-ints"))
		FAKE(fake_mode) = 2;
	else if (!strcmp(s, "many-fds"))
		FAKE(fake_num_fds) = 9;
	else if (!strcmp(s, "many-ints"))
		FAKE(fake_num_ints) = 129;
	else if (!strcmp(s, "two-planes"))
		planes = 2;
	else if (!strcmp(s, "twice"))
		times = 2;
	else
		assert(!strcmp(s, "plain"));

	for (int i = 0; i < times; i++) {
		struct wl_buffer *buffer = subject_import(wlegl, backing, planes);
		wl_display_roundtrip(display);
		printf("buffer %d\n", buffer != NULL);
		if (buffer)
			wl_buffer_destroy(buffer);
	}
	if (fake) {
		int open_fds = 0;
		for (int i = 0; i < FAKE(fake_num_fds) && FAKE(fake_calls) && !FAKE(fake_mode); i++)
			open_fds += fcntl(((int *) dlsym(fake, "fake_given"))[i], F_GETFD) != -1;
		printf("backend asked %d, for the dma-buf %d, room for %d fds %d ints, "
		       "its fds still open %d\n", FAKE(fake_calls), FAKE(fake_last_fd) == backing,
		       FAKE(fake_room_fds), FAKE(fake_room_ints), open_fds);
	}
	android_wlegl_destroy(wlegl);
	wl_registry_destroy(registry);
	wl_display_roundtrip(display);
	wl_display_disconnect(display);
	server_stop();
	return 0;
}
"""

# Around the code each patch adds: what it takes from wlroots and from Xwayland
SUBJECTS = {
    "wlroots": (WLR_0005, "backend/wayland/output.c", "static struct wl_buffer *import_android_wlegl(", r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <link.h>
#include <stdio.h>
#include <string.h>
#include <wayland-client.h>
#include "android-wlegl-client-protocol.h"
enum { WLR_DEBUG };
#define wlr_log(verb, fmt, ...) fprintf(stderr, "log: " fmt "\n", ##__VA_ARGS__)
struct wlr_wl_backend { struct android_wlegl *android_wlegl; };
struct wlr_dmabuf_attributes { int n_planes; int fd[4]; };
@CODE@
struct wl_buffer *subject_import(struct android_wlegl *wlegl, int fd, int n_planes)
{
	struct wlr_wl_backend wl = { wlegl };
	struct wlr_dmabuf_attributes dmabuf = { .n_planes = n_planes, .fd = { fd } };
	return import_android_wlegl(&wl, &dmabuf);
}
"""),
    "xwayland": (XW_0003, "hw/xwayland/xwayland-glamor-gbm.c",
                 "static struct wl_buffer *\nxwl_glamor_android_wlegl_buffer(", r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <link.h>
#include <string.h>
#include <wayland-client.h>
#include "android-wlegl-client-protocol.h"
struct xwl_gbm_private { struct android_wlegl *android_wlegl; };
@CODE@
/* Xwayland asks only for buffers of one plane (xwl_glamor_pixmap_get_wl_buffer) */
struct wl_buffer *subject_import(struct android_wlegl *wlegl, int fd, int n_planes)
{
	struct xwl_gbm_private xwl_gbm = { wlegl };
	return xwl_glamor_android_wlegl_buffer(&xwl_gbm, fd);
}
"""),
}


def hand_over_code(subject):
    """What the patch adds from the type of the lookup to the end of the function that sends."""
    patch_file, path, start, _ = SUBJECTS[subject]
    code = added(patch_file, path)
    code = code[code.index("typedef int (*hybris_gbm_buffer_handle_fn)"):]
    return code[:code.index("\n}\n", code.index(start)) + 3]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if shutil.which("wayland-scanner") is None:
        pytest.skip("no wayland-scanner")
    d = tmp_path_factory.mktemp("nested-gpu")
    xml = d / "android-wlegl.xml"
    xml.write_text(new_file(WLR_0005, "protocol/android-wlegl.xml"))
    for kind, out in (("client-header", "android-wlegl-client-protocol.h"),
                      ("server-header", "android-wlegl-server-protocol.h"),
                      ("private-code", "android-wlegl-protocol.c")):
        subprocess.run(["wayland-scanner", kind, str(xml), str(d / out)], check=True)
    (d / "server.c").write_text(SERVER)
    (d / "harness.c").write_text(HARNESS)
    (d / "backend.c").write_text(BACKEND)
    (d / "nosym.c").write_text(NO_SYMBOL)
    libs = {}
    for name, source in (("fake_gbm.so", "backend.c"), ("other.so", "backend.c"),
                         ("nosym_gbm.so", "nosym.c")):
        libs[name] = compile_c(d / name, [d / source], flags=["-shared", "-fPIC"])
    programs = {}
    for subject, (_, _, _, glue) in SUBJECTS.items():
        (d / f"{subject}.c").write_text(glue.replace("@CODE@", hand_over_code(subject)))
        programs[subject] = compile_c(
            d / subject, [d / f"{subject}.c", d / "harness.c", d / "server.c",
                          d / "android-wlegl-protocol.c"],
            flags=["-I", str(d), "-ldl", "-lpthread"], pkgs=["wayland-client", "wayland-server"])
    return programs, libs


@pytest.fixture(params=sorted(SUBJECTS))
def run(request, built):
    programs, libs = built

    def run(scenario, mode="local", load=("fake_gbm.so",)):
        r = subprocess.run([str(programs[request.param]), scenario, mode,
                            *(str(libs[n]) for n in load)],
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    run.subject = request.param
    return run


HANDED_OVER = ["server: buffer 1080x2400 stride 1088 format 5 usage 0xb22, fds 2 of 2, same file 1, "
               "ints 20 from 100 counting 1",
               "server: handle gone",
               "buffer 1"]


def asked(times=1, open_fds=2, room="8 fds 128 ints"):
    return (f"backend asked {times}, for the dma-buf 1, room for {room}, "
            f"its fds still open {open_fds}")


def test_a_buffer_goes_over_as_its_gralloc_handle(run):
    # libgbm loads its backend with RTLD_LOCAL: found among the loaded *_gbm.so
    assert run("plain") == HANDED_OVER + [asked(), "server: handles 1 buffers 1"]


def test_the_backend_is_also_found_when_it_is_global(run):
    assert run("plain", mode="global") == HANDED_OVER + [asked(), "server: handles 1 buffers 1"]


def test_a_gbm_backend_of_another_kind_is_passed_over(run):
    assert run("plain", load=("nosym_gbm.so", "fake_gbm.so")) == \
        HANDED_OVER + [asked(), "server: handles 1 buffers 1"]


def test_without_hybris_gbm_the_buffer_goes_as_a_dma_buf(run):
    # nothing over android_wlegl: the caller sends its dma-buf
    assert run("plain", load=()) == ["buffer 0", "server: handles 0 buffers 0"]
    # a library of that name only (not *_gbm.so) is not looked into
    assert run("plain", load=("other.so",)) == [
        "buffer 0", "backend asked 0, for the dma-buf 0, room for 0 fds 0 ints, its fds still open 0",
        "server: handles 0 buffers 0"]


def test_the_backend_is_looked_up_once(run):
    assert run("twice") == HANDED_OVER + HANDED_OVER + [asked(2), "server: handles 2 buffers 2"]


@pytest.mark.parametrize("scenario", ["fail", "no-ints", "many-fds", "many-ints"])
def test_a_buffer_the_backend_cannot_describe_goes_as_a_dma_buf(run, scenario):
    out = run(scenario)
    assert out[0] == "buffer 0"
    assert out[-1] == "server: handles 0 buffers 0"
    assert out[1].startswith("backend asked 1, for the dma-buf 1, room for 8 fds 128 ints")


def test_the_room_is_what_hybris_gbm_may_fill():
    gbm = (GBM / "hybris_gbm.c").read_text()
    assert "#define MAX_FDS 8" in gbm and "#define MAX_INTS 128" in gbm
    for subject in SUBJECTS:
        code = hand_over_code(subject)
        assert "#define WLEGL_MAX_FDS 8" in code and "#define WLEGL_MAX_INTS 128" in code
    # info as hybris_gbm fills it: width, height, stride in pixels, Android format, usage,
    # the order of create_buffer's arguments
    assert re.findall(r"info\[(\d)\] = b->(\S+);", gbm) == [
        ("0", "base.v0.width"), ("1", "base.v0.height"), ("2", "stride_px"), ("3", "hal"), ("4", "usage")]
    xml = new_file(WLR_0005, "protocol/android-wlegl.xml")
    request = xml.split('<request name="create_buffer">', 1)[1].split("</request>", 1)[0]
    assert re.findall(r'<arg name="(\w+)"', request) == ["id", "width", "height", "stride",
                                                         "format", "usage", "native_handle"]


def test_a_buffer_of_two_planes_is_not_a_gralloc_buffer(built):
    programs, libs = built
    r = subprocess.run([str(programs["wlroots"]), "two-planes", "local", str(libs["fake_gbm.so"])],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "buffer 0", "backend asked 0, for the dma-buf 0, room for 0 fds 0 ints, its fds still open 0",
        "server: handles 0 buffers 0"]
    # Xwayland asks only for such buffers
    assert re.search(r"if \(xwl_gbm->android_wlegl && num_planes == 1\)\s*"
                     r"xwl_pixmap->buffer = xwl_glamor_android_wlegl_buffer\(xwl_gbm,\s*prime_fds\[0\]\);",
                     added(XW_0003, "hw/xwayland/xwayland-glamor-gbm.c"))


def test_wlroots_logs_the_hand_over(built):
    programs, libs = built
    r = subprocess.run([str(programs["wlroots"]), "plain", "local", str(libs["fake_gbm.so"])],
                       capture_output=True, text=True, timeout=30)
    assert "log: Gralloc buffer 1080x2400 handed over through android_wlegl" in r.stderr


# ----- Where the hand-over sits -----

def test_wlroots_tries_android_wlegl_before_linux_dmabuf():
    output = added(WLR_0005, "backend/wayland/output.c")
    assert re.search(r"wl_buffer = NULL;\s*if \(wl->android_wlegl != NULL\) \{\s*"
                     r"wl_buffer = import_android_wlegl\(wl, &dmabuf\);\s*\}\s*"
                     r"if \(wl_buffer == NULL\) \{\s*wl_buffer = import_dmabuf\(wl, &dmabuf\);", output)
    backend = added(WLR_0005, "backend/wayland/backend.c")
    assert re.search(r"strcmp\(iface, android_wlegl_interface.name\) == 0\) \{\s*(//.*\s*)*"
                     r"wl->android_wlegl = wl_registry_bind\(registry, name,\s*&android_wlegl_interface, 1\);",
                     backend)
    assert re.search(r"if \(wl->android_wlegl != NULL\) \{\s*android_wlegl_destroy\(wl->android_wlegl\);",
                     backend)
    assert "struct android_wlegl *android_wlegl;" in added(WLR_0005, "include/backend/wayland.h")
    assert "'android-wlegl'," in added(WLR_0005, "backend/wayland/meson.build")
    assert "'android-wlegl': 'android-wlegl.xml'," in added(WLR_0005, "protocol/meson.build")


def test_xwayland_tries_android_wlegl_before_linux_dmabuf():
    gbm = added(XW_0003, "hw/xwayland/xwayland-glamor-gbm.c")
    assert re.search(r"if \(xwl_pixmap->buffer\) \{\s*/\*.*\*/\s*\} else if \(xwl_screen->dmabuf &&", gbm)
    assert re.search(r"if \(xwl_gbm->android_wlegl\)\s*android_wlegl_destroy\(xwl_gbm->android_wlegl\);", gbm)
    assert re.search(r"xwl_gbm->android_wlegl =\s*wl_registry_bind\(xwl_screen->registry, id, "
                     r"&android_wlegl_interface, 1\);", gbm)
    glamor = added(XW_0003, "hw/xwayland/xwayland-glamor.c")
    assert re.search(r'strcmp\(interface, "android_wlegl"\) == 0\)\s*'
                     r"xwl_screen_set_android_wlegl_interface\(xwl_screen, id, version\);", glamor)
    assert "xwl_screen_set_android_wlegl_interface(struct xwl_screen *xwl_screen," in \
        added(XW_0003, "hw/xwayland/xwayland-glamor.h")


def test_both_carry_libhybris_protocol_alike():
    wlr = new_file(WLR_0005, "protocol/android-wlegl.xml")
    assert wlr == new_file(XW_0003, "hw/xwayland/android-wlegl.xml")
    assert '<protocol name="android">' in wlr and '<interface name="android_wlegl" version="2">' in wlr and "Copyright © 2012 Collabora, Ltd." in wlr


def test_both_look_the_backend_up_alike():
    # The same rule in both: global first, else a loaded *_gbm.so, kept once found
    for subject in SUBJECTS:
        code = re.sub(r"\s+", " ", hand_over_code(subject))
        assert re.search(r'strcmp\(name \+ len - 7, "_gbm.so"\) != 0', code), subject
        assert "RTLD_NOW | RTLD_NOLOAD" in code, subject
        assert re.search(r'dlsym\(RTLD_DEFAULT, "hybris_gbm_buffer_handle"\)', code), subject
        assert "static hybris_gbm_buffer_handle_fn fn = NULL;" in code, subject


# ----- The clients of the nested compositor (wlroots 0004) -----

TAKE_OVER = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <wayland-server.h>
#include "render/gles2.h"
#include <wlr/interfaces/wlr_buffer.h>

void wlr_buffer_init(struct wlr_buffer *buffer, const struct wlr_buffer_impl *impl, int width, int height)
{
	*buffer = (struct wlr_buffer){ .impl = impl, .width = width, .height = height };
	wl_signal_init(&buffer->events.destroy);
	wl_signal_init(&buffer->events.release);
}
void wlr_buffer_finish(struct wlr_buffer *buffer) {}
void wlr_buffer_drop(struct wlr_buffer *buffer) {}
struct wlr_buffer *wlr_buffer_lock(struct wlr_buffer *buffer) { return buffer; }
void wlr_buffer_unlock(struct wlr_buffer *buffer) {}
static const struct wlr_buffer_resource_interface *iface;
void wlr_buffer_register_resource_interface(const struct wlr_buffer_resource_interface *i) { iface = i; }
void fake_send_release(struct wl_resource *resource) {}

static int queries[3];
static EGLBoolean bind_display(EGLDisplay dpy, struct wl_display *display) { return EGL_TRUE; }
static EGLBoolean query(EGLDisplay dpy, struct wl_resource *resource, EGLint attrib, EGLint *value)
{
	queries[(intptr_t) dpy - 1]++;
	*value = attrib == EGL_TEXTURE_FORMAT ? EGL_TEXTURE_RGBA : 8;
	return EGL_TRUE;
}
static struct wlr_egl egl[3];
static struct wlr_gles2_renderer renderer[3];
struct wlr_gles2_renderer *gles2_get_renderer(struct wlr_renderer *r) { return (struct wlr_gles2_renderer *) r; }

/* Which renderer's display answers for a client buffer, 0 for none */
static int answering(struct wl_resource *buffer)
{
	memset(queries, 0, sizeof(queries));
	int known = iface && iface->is_instance(buffer);
	for (int i = 0; i < 3; i++)
		if (queries[i])
			return known ? i + 1 : -(i + 1);
	return 0;
}

int main(void)
{
	for (int i = 0; i < 3; i++) {
		egl[i] = (struct wlr_egl){ .display = (EGLDisplay) (intptr_t) (i + 1) };
		egl[i].exts.KHR_image_base = egl[i].exts.WL_bind_wayland_display = true;
		egl[i].procs.eglBindWaylandDisplayWL = bind_display;
		egl[i].procs.eglQueryWaylandBufferWL = query;
		renderer[i] = (struct wlr_gles2_renderer){ .egl = &egl[i] };
		renderer[i].procs.glEGLImageTargetTexture2DOES = (void *) 1;
	}
	int fds[2];
	assert(socketpair(AF_UNIX, SOCK_STREAM, 0, fds) == 0);
	struct wl_display *display = wl_display_create();
	struct wl_client *client = wl_client_create(display, fds[0]);
	struct wl_resource *buffer = wl_resource_create(client, &wl_buffer_interface, 1, 0);

	/* At the start nothing is bound yet: a renderer made then takes nothing over */
	gles2_wl_buffer_take_over_egl(&egl[0]);
	printf("before the display %d\n", answering(buffer));
	wlr_gles2_renderer_bind_wayland_display(&renderer[0].wlr_renderer, display);
	printf("bound %d\n", answering(buffer));
	/* GPU reset: the compositor makes the new renderer, then destroys the old */
	gles2_wl_buffer_take_over_egl(&egl[1]);
	gles2_wl_buffer_unbind_egl(&egl[0]);
	printf("after a reset %d\n", answering(buffer));
	/* A renderer whose display cannot bind is no use */
	egl[2].exts.WL_bind_wayland_display = false;
	gles2_wl_buffer_take_over_egl(&egl[2]);
	egl[2].exts.WL_bind_wayland_display = true;
	egl[2].exts.KHR_image_base = false;
	gles2_wl_buffer_take_over_egl(&egl[2]);
	printf("without the extensions %d\n", answering(buffer));
	/* The last renderer gone: nobody answers until one is made */
	gles2_wl_buffer_unbind_egl(&egl[1]);
	printf("renderer gone %d\n", answering(buffer));
	egl[2].exts.KHR_image_base = true;
	gles2_wl_buffer_take_over_egl(&egl[2]);
	printf("made anew %d\n", answering(buffer));
	wl_display_destroy_clients(display);
	wl_display_destroy(display);
	/* The display gone: a renderer made later takes nothing over */
	gles2_wl_buffer_take_over_egl(&egl[0]);
	printf("display gone %d\n", iface && iface->is_instance(buffer) ? 1 : 0);
	return 0;
}
"""


def test_a_renderer_made_after_a_gpu_reset_takes_the_client_buffers_over(tmp_path):
    # wl_buffer.c as 0003 adds it, with 0004 applied on top
    src = tmp_path / "src"
    (src / "render/gles2").mkdir(parents=True)
    (src / "render/gles2/wl_buffer.c").write_text(new_file(WLR_0003, "render/gles2/wl_buffer.c"))
    if shutil.which("patch") is None:
        pytest.skip("no patch")
    subprocess.run(["patch", "-s", "-d", str(src), "-p1"], check=True, text=True,
                   input=section(WLR_0004, "render/gles2/wl_buffer.c"))
    decls = added(WLR_0003, "include/render/gles2.h") + "\n" + added(WLR_0004, "include/render/gles2.h")
    for name, text in STANDINS.items():
        path = tmp_path / "include" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace("@DECLS@", decls))
    (tmp_path / "harness.c").write_text(TAKE_OVER)
    program = compile_c(tmp_path / "harness", [src / "render/gles2/wl_buffer.c", tmp_path / "harness.c"],
                        flags=["-I", str(tmp_path / "include"), "-include",
                               str(tmp_path / "include/prelude.h")],
                        pkgs=["wayland-server", "egl"])
    r = subprocess.run([str(program)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.splitlines() == [
        "before the display 0",
        "bound 1",
        # the new renderer's display answers, the old one's going changes nothing
        "after a reset 2",
        "without the extensions 2",
        "renderer gone 0",
        "made anew 3",
        "display gone 0",
    ]


def test_the_display_is_bound_where_every_compositor_hands_it_over():
    shm = added(WLR_0004, "render/wlr_renderer.c")
    assert re.search(r'env_parse_bool\("WLR_EGL_BIND_WAYLAND_DISPLAY"\) && wlr_renderer_is_gles2\(r\)\) \{\s*'
                     r"wlr_gles2_renderer_bind_wayland_display\(r, wl_display\);", shm)
    # after wl_shm, and only if wl_shm came up
    part = section(WLR_0004, "render/wlr_renderer.c")
    assert "-\treturn wlr_shm_create_with_renderer(wl_display, 2, r) != NULL;" in part
    assert "+\tif (wlr_shm_create_with_renderer(wl_display, 2, r) == NULL) {\n+\t\treturn false;" in part
    renderer = added(WLR_0004, "render/gles2/renderer.c")
    assert re.search(r'if \(env_parse_bool\("WLR_EGL_BIND_WAYLAND_DISPLAY"\)\) \{\s*'
                     r"gles2_wl_buffer_take_over_egl\(egl\);", renderer)
    # at the end of wlr_gles2_renderer_create, once the renderer is complete
    hunk = section(WLR_0004, "render/gles2/renderer.c").split("wlr_gles2_renderer_create", 1)[1]
    assert hunk.index("gles2_wl_buffer_take_over_egl") < hunk.index("return &renderer->wlr_renderer;")
    assert '#include "util/env.h"' in renderer


def test_the_desktops_turn_it_on():
    common = (PKG / "pocketarch-desktop/desk_common.py").read_text()
    assert '"WLR_EGL_BIND_WAYLAND_DISPLAY": "1"' in common
    assert '"-glamor", "es"' in (PKG / "pocketarch-desktop/plinius-desktop-session").read_text()


# ----- The packages -----

def changes(patch_file):
    """The lines a patch adds and removes, without its file headers and signature."""
    text = patch_file.read_text()
    body = text[text.index("\n---\n") + 5:] if "\n---\n" in text else text
    return [l for l in body.splitlines()
            if l and l[0] in "+-" and not re.match(r"(\+\+\+|---)( |$)", l) and l != "-- "]


@pytest.mark.parametrize("ours, phocs", [("0001", "0001"), ("0002", "0061"), ("0003", "0062")])
def test_wlroots_carries_phocs_changes(ours, phocs):
    # phoc builds the same wlroots commit with these patches; both must stay alike
    assert changes(patch(WLROOTS, ours)) == changes(patch(PHOC, phocs))


def pkgbuild_vars(pkg):
    text = (pkg / "PKGBUILD").read_text()
    return text, {k: re.findall(r"'([^']*)'|\"([^\"]*)\"|(\S+)", v)
                  for k, v in re.findall(r"^(\w+)=\((.*?)\)", text, re.M | re.S)}


def values(found):
    return ["".join(t) for t in found]


def test_wlroots_package_takes_the_place_of_alarms():
    text, v = pkgbuild_vars(WLROOTS)
    applied = re.findall(r'patch -Np1 -i "\$\{srcdir\}/(\d{4})-', text)
    assert applied == ["0001", "0002", "0003", "0004", "0005"]
    assert text.index('patch -Np1 -i "${srcdir}/libinput_1.33_support.patch"') < \
        text.index('patch -Np1 -i "${srcdir}/0001-')
    # phoc's wlroots commit
    phoc = (PHOC / "PKGBUILD").read_text()
    commit = re.search(r"^_wlroots_commit=([0-9a-f]{40})$", phoc, re.M).group(1)
    assert f"\n_commit={commit}\n" in text and "#commit=${_commit}" in text
    # the soname labwc depends on (makepkg versions it: libwlroots-0.20.so=libwlroots-0.20.so-64)
    assert re.search(r"^pkgver=0\.20\.\d+$", text, re.M)
    assert "libwlroots-${pkgver%.*}.so" in values(v["provides"])
    assert any(p.startswith("wlroots0.20=") for p in values(v["provides"]))
    # replaces too: conflicts alone would stop the update of a phone with ALARM's
    assert values(v["conflicts"]) == ["wlroots0.20"] and values(v["replaces"]) == ["wlroots0.20"]
    assert len(values(v["source"])) == len(values(v["sha256sums"]))


def test_xwayland_package_takes_the_place_of_alarms():
    text, v = pkgbuild_vars(XWAYLAND)
    applied = re.findall(r"patch -Np1 -i \.\./(\d{4})-", text)
    assert applied == ["0001", "0002", "0003"]
    assert {"xorg-server-xwayland", "xorg-xwayland"} <= set(values(v["conflicts"]))
    assert {"xorg-server-xwayland", "xorg-xwayland"} <= set(values(v["replaces"]))
    assert any(p.startswith("xorg-xwayland=") for p in values(v["provides"]))
    assert len(values(v["source"])) == len(values(v["sha512sums"]))
    desktop = (PKG / "pocketarch-desktop/PKGBUILD").read_text()
    assert re.search(r"^depends=\([^)]*\bpocketarch-xorg-xwayland\)", desktop, re.M | re.S)
    assert "'hybris-gbm<0.1-2'" in desktop


def test_glamor_takes_adrenos_extensions():
    clamp = added(XW_0001, "glamor/glamor.c")
    assert re.search(r'!epoxy_has_gl_extension\("GL_OES_texture_border_clamp"\) &&\s*'
                     r'!epoxy_has_gl_extension\("GL_EXT_texture_border_clamp"\) &&\s*'
                     r"epoxy_gl_version\(\) < 32\)", clamp)
    bgra = added(XW_0002, "glamor/glamor.c")
    assert re.search(r"if \(read_type == 0 && read_format == format &&\s*"
                     r"format == GL_BGRA && type == GL_UNSIGNED_BYTE &&\s*"
                     r'epoxy_has_gl_extension\("GL_EXT_read_format_bgra"\)\)\s*read_type = type;', bgra)
    # only where glamor asked the driver: textures only stays as it was
    part = section(XW_0002, "glamor/glamor.c")
    assert part.index("GL_IMPLEMENTATION_COLOR_READ_TYPE") < part.index("read_type = type;")


def test_gnome_settings_installs_our_wlroots_with_labwc_and_sway():
    page = (PKG / "pocketarch-gnome-control-center/cc-plinius-external-display.c").read_text()
    for name in ("labwc", "sway"):
        packages = re.search(rf"{name}_packages\[\] = \{{(.*?)\}};", page).group(1)
        assert '"pocketarch-wlroots0.20"' in packages, name
