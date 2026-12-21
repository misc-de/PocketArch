# libhybris 0011: destructors of Android libraries run when a library unloads, not at exit.
#
# Android libraries register the destructors of their static objects with __cxa_atexit, which
# went straight to glibc's: exit() ran them in glibc's order. On the Edge 50 Ultra the Adreno
# driver then destroyed a mutex that called into libllvm-qgl's already freed objects: gnome-shell
# spun at 100 % CPU after shutting down, a short GL program aborted.
#
# The hooks for __cxa_atexit and __cxa_finalize (hooks.c of the prepared tree, from the source
# cache) are compiled for the host; the harness registers destructors for two "libraries" the way
# bionic's crtbegin does and then unloads one, or exits.

import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

HYBRIS = PKG / "libhybris"
PATCH = next(HYBRIS.glob("0011-hooks-Android-exit-time-destructors-*.patch"))

HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define TRACE_HOOK(message, ...) do { } while (0)
extern int __cxa_atexit(void (*)(void *), void *, void *);
extern void __cxa_finalize(void *);

@CODE@

/* __dso_handle of two Android libraries */
static char lib_a, lib_b;

static void dtor(void *name)
{
	printf("dtor %s\n", (char *) name);
	fflush(stdout);
}

/* A glibc library's destructor: glibc runs it at exit as before */
static void glibc_dtor(void *name)
{
	printf("glibc %s\n", (char *) name);
	fflush(stdout);
}

int main(int argc, char **argv)
{
	__cxa_atexit(glibc_dtor, "own", NULL);
	_hybris_hook___cxa_atexit(dtor, "a1", &lib_a);
	_hybris_hook___cxa_atexit(dtor, "b1", &lib_b);
	_hybris_hook___cxa_atexit(dtor, "a2", &lib_a);

	if (strcmp(argv[1], "unload-a") == 0) {
		/* The linker unloads lib_a: its fini array calls __cxa_finalize(&__dso_handle) */
		_hybris_hook___cxa_finalize(&lib_a);
		printf("unloaded\n");
		_hybris_hook___cxa_finalize(&lib_a);
		printf("again\n");
	} else if (strcmp(argv[1], "finalize-all") == 0) {
		_hybris_hook___cxa_finalize(NULL);
		printf("finalized\n");
	}
	printf("exit\n");
	fflush(stdout);
	return 0;
}
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("libhybris", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    text = (work / "src/libhybris/hybris/common/hooks.c").read_text()
    code = text[text.index("struct __android_exit_dtor {"):]
    code = code[:code.index("\n}\n", code.index("static void _hybris_hook___cxa_finalize")) + 3]
    d = tmp_path_factory.mktemp("exit-dtors")
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    program = compile_c(d / "harness", [src])

    def run(mode):
        r = subprocess.run([str(program), mode], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


def test_android_destructors_do_not_run_at_exit(run):
    # Only the glibc side's destructor runs when the process ends
    assert run("exit") == ["exit", "glibc own"]


def test_unloading_a_library_runs_its_destructors_once_in_reverse(run):
    assert run("unload-a") == ["dtor a2", "dtor a1", "unloaded", "again", "exit", "glibc own"]


def test_unloading_one_library_leaves_the_others(run):
    assert "dtor b1" not in run("unload-a")


def test_finalize_without_a_handle_is_the_exit(run):
    # __cxa_finalize(NULL) means every destructor of the process: Android ones stay out
    assert run("finalize-all") == ["glibc own", "finalized", "exit"]


def test_pkgbuild_applies_the_patch():
    pkgbuild = (HYBRIS / "PKGBUILD").read_text()
    assert pkgbuild.rstrip().count(f"patch -Np1 -i ../{PATCH.name}") == 1
    assert PATCH.name in pkgbuild.split("sha256sums=")[0]
