# libhybris 0010: the SDK level from build.prop, libcutils kept until exit.
#
# Every process that started the hybris linker asked init for ro.build.version.sdk with
# PROP_MSG_GETPROP, which no init since Android 8 answers: each one logged "sys_prop: invalid
# command 2", and the value then came from build.prop all the same. And getprop aborted at exit on
# the Edge 50 Ultra (Android 16 libraries): unloading libcutils hit the linker's CHECK on a module
# with static TLS.
#
# get_android_sdk_version (hooks.c) and the bionic property functions (hybris_properties.c) of the
# prepared tree (from the source cache) are compiled for the host against stand-ins for the
# property cache, the socket path and the Android linker.

import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

HYBRIS = PKG / "libhybris"
PATCH = next(HYBRIS.glob("0010-properties-*.patch"))

SDK_HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define PROP_VALUE_MAX 92
#define LINKER_VERSION_DEFAULT 29
#define LOGD(...) do { } while (0)

/* build.prop as the property file cache sees it: HARNESS_CACHE, unset = no such key */
char *hybris_propcache_find(const char *key)
{
	printf("cache %s\n", key);
	return getenv("HARNESS_CACHE");
}

/* The socket to init (and its fallbacks): only reports that it was asked */
int my_property_get(const char *key, char *value, const char *default_value)
{
	printf("socket %s\n", key);
	strcpy(value, default_value);
	return strlen(value);
}

@CODE@

int main(void)
{
	printf("sdk %d\n", get_android_sdk_version());
	printf("sdk %d\n", get_android_sdk_version());
	return 0;
}
"""

PROPS_HARNESS = r"""
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* The Android linker: libcutils with its three functions; unloading it aborts, as bionic's
 * linker does for a library with static TLS */
static int handle;
void *android_dlopen(const char *name, int flags) { printf("dlopen %s\n", name); return &handle; }
static int cutils_get(const char *key, char *value, const char *def)
{
	strcpy(value, strcmp(key, "ro.build.version.sdk") ? def : "36");
	return strlen(value);
}
static int cutils_set(const char *key, const char *value) { return 0; }
static int cutils_list(void (*fn)(const char *, const char *, void *), void *cookie) { return 0; }
void *android_dlsym(void *h, const char *sym)
{
	if (!strcmp(sym, "property_get")) return (void *) cutils_get;
	if (!strcmp(sym, "property_set")) return (void *) cutils_set;
	if (!strcmp(sym, "property_list")) return (void *) cutils_list;
	return NULL;
}
int android_dlclose(void *h)
{
	fprintf(stderr, "linker_tls.cpp:93: unregister_tls_module CHECK failed\n");
	abort();
}
int my_property_get(const char *k, char *v, const char *d) { return -1; }
int my_property_set(const char *k, const char *v) { return -1; }
int my_property_list(void (*fn)(const char *, const char *, void *), void *c) { return -1; }

@CODE@

int main(void)
{
	char value[92];
	property_get("ro.build.version.sdk", value, "");
	printf("value %s\n", value);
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


@pytest.fixture(scope="module")
def sdk(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("sdk-level")
    text = (prepared / "common/hooks.c").read_text()
    # From the string form of the default level to the end of get_android_sdk_version
    code = text[text.index("// create string version of default linker"):]
    code = code[:code.index("\n}\n", code.index("static int get_android_sdk_version()")) + 3]
    src = d / "harness.c"
    src.write_text(SDK_HARNESS.replace("@CODE@", code))
    program = compile_c(d / "harness", [src])

    def run(cache):
        env = {} if cache is None else {"HARNESS_CACHE": cache}
        r = subprocess.run([str(program)], capture_output=True, text=True, timeout=30, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout.splitlines()
    return run


@pytest.fixture(scope="module")
def props(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("bionic-properties")
    text = (prepared / "properties/hybris_properties.c").read_text()
    code = text[text.index("static void *libcutils"):]
    src = d / "harness.c"
    src.write_text(PROPS_HARNESS.replace("@CODE@", code))
    program = compile_c(d / "harness", [src])
    r = subprocess.run([str(program)], capture_output=True, text=True, timeout=30)
    return r


def test_sdk_level_from_build_prop_without_asking_init(sdk):
    # Read once per process, from the property file cache; init's socket stays unasked
    assert sdk("36") == ["cache ro.build.version.sdk", "sdk 36", "sdk 36"]


def test_sdk_level_through_init_only_without_the_key_in_build_prop(sdk):
    # A build.prop without the key (or unreadable): the old way, ending in the default level
    assert sdk(None) == ["cache ro.build.version.sdk", "socket ro.build.version.sdk",
                         "sdk 29", "sdk 29"]


def test_an_overlong_cached_value_is_not_copied(sdk):
    assert sdk("3" * 200) == ["cache ro.build.version.sdk", "socket ro.build.version.sdk",
                              "sdk 29", "sdk 29"]


def test_libcutils_stays_loaded_until_exit(props):
    # Before the patch the process answered and then aborted in android_dlclose at exit
    assert props.returncode == 0, props.stdout + props.stderr
    assert props.stdout.splitlines() == ["dlopen libcutils.so", "value 36"]
    assert "unregister_tls_module" not in props.stderr


def test_pkgbuild_applies_the_patch():
    pkgbuild = (HYBRIS / "PKGBUILD").read_text()
    assert pkgbuild.rstrip().count(f"patch -Np1 -i ../{PATCH.name}") == 1
    assert PATCH.name in pkgbuild.split("sha256sums=")[0]
