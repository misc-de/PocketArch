# pocketarch-mutter 0001: cogl takes glUnmapBuffer from GLES 3 core.
#
# Cogl maps buffers with glMapBufferRange, core in GLES 3, and ends every mapping with
# glUnmapBuffer, which it took from GL_OES_mapbuffer only. The Adreno driver of the Edge 50 Ultra
# (OpenGL ES 3.2 through libhybris) does not list that extension: the pointer stayed NULL and
# gnome-shell crashed on its first unmap, so GNOME on a monitor drew with Mesa on the CPU.
#
# The real feature check (_cogl_feature_check of cogl-feature-private.c) and the real feature
# groups (cogl-all-functions.h and what it includes) of the prepared tree are compiled for the
# host; a driver stand-in reports a GL version, its extensions and the functions it exports.

import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

MUTTER = PKG / "pocketarch-mutter"
PATCH = next(MUTTER.glob("0001-cogl-gl-Take-glUnmapBuffer-*.patch"))

HARNESS = r"""
#include <glib.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { int unused; } CoglRenderer;
typedef enum { COGL_DRIVER_ID_ANY, COGL_DRIVER_ID_NOP, COGL_DRIVER_ID_GL3,
               COGL_DRIVER_ID_GLES2 } CoglDriverId;
typedef enum { COGL_EXT_IN_GLES2 = (1 << 1), COGL_EXT_IN_GLES3 = (1 << 2) } CoglExtGlesAvailability;
typedef struct { const char *name; unsigned int pointer_offset; } CoglFeatureFunction;
typedef struct {
  int min_gl_major, min_gl_minor;
  CoglExtGlesAvailability gles_availability;
  const char *namespaces;
  const char *extension_names;
  const CoglFeatureFunction *functions;
} CoglFeatureData;

@VERSION_MACRO@

/* The driver's function table: one pointer per function of every feature group */
#define COGL_EXT_BEGIN(name, min_gl_major, min_gl_minor, gles_availability, namespaces, \
                       extension_names)
#define COGL_EXT_FUNCTION(ret, name, args) void *name;
#define COGL_EXT_END()
typedef struct {
#include "cogl/gl-prototypes/cogl-all-functions.h"
} Table;
#undef COGL_EXT_BEGIN
#undef COGL_EXT_FUNCTION
#undef COGL_EXT_END

#define COGL_EXT_BEGIN(name, min_gl_major, min_gl_minor, gles_availability, namespaces, \
                       extension_names) \
  static const CoglFeatureFunction funcs_ ## name[] = {
#define COGL_EXT_FUNCTION(ret, name, args) { #name, offsetof (Table, name) },
#define COGL_EXT_END() { NULL, 0 } };
#include "cogl/gl-prototypes/cogl-all-functions.h"
#undef COGL_EXT_BEGIN
#undef COGL_EXT_FUNCTION
#undef COGL_EXT_END

#define COGL_EXT_BEGIN(name, min_gl_major, min_gl_minor, gles_availability, namespaces, \
                       extension_names) \
  { min_gl_major, min_gl_minor, gles_availability, namespaces, extension_names, funcs_ ## name },
#define COGL_EXT_FUNCTION(ret, name, args)
#define COGL_EXT_END()
static const CoglFeatureData features[] = {
#include "cogl/gl-prototypes/cogl-all-functions.h"
};

/* The driver stand-in: the functions it exports, in HARNESS_EXPORTS */
static char **exports;

static gboolean
cogl_check_extension (const char *name, char * const *ext)
{
  for (; *ext; ext++)
    if (strcmp (*ext, name) == 0)
      return TRUE;
  return FALSE;
}

static void *
cogl_renderer_get_proc_address (CoglRenderer *renderer, const char *name)
{
  for (char **e = exports; *e; e++)
    if (strcmp (*e, name) == 0)
      return (void *) e;
  return NULL;
}

@CHECK@

/* argv: driver (gles2 or gl3), major, minor, extensions; prints what the table got */
int
main (int argc, char **argv)
{
  CoglRenderer renderer;
  Table table = { 0 };
  CoglDriverId driver = strcmp (argv[1], "gl3") == 0 ? COGL_DRIVER_ID_GL3 : COGL_DRIVER_ID_GLES2;
  char **extensions = g_strsplit (argv[4], " ", 0);

  exports = g_strsplit (getenv ("HARNESS_EXPORTS"), " ", 0);
  for (size_t i = 0; i < G_N_ELEMENTS (features); i++)
    _cogl_feature_check (&renderer, "GL", features + i, atoi (argv[2]), atoi (argv[3]), driver,
                         extensions, &table);

#define SHOW(f) printf ("%s %s\n", #f, table.f ? *(char **) table.f : "NULL")
  SHOW (glMapBuffer);
  SHOW (glMapBufferRange);
  SHOW (glUnmapBuffer);
  return 0;
}
"""

# What the Adreno 735 reports (OpenGL ES 3.2, measured through libhybris): no GL_OES_mapbuffer,
# the functions all the same
ADRENO_EXPORTS = "glMapBufferRange glUnmapBuffer glMapBufferOES glUnmapBufferOES"


def harness_for(cogl_root, d):
    """Compiles the harness against the cogl sources under cogl_root (mutter's cogl directory)."""
    private = (cogl_root / "cogl/cogl-feature-private.h").read_text()
    macro = private[private.index("#define COGL_CHECK_GL_VERSION"):]
    macro = macro[:macro.index("\n\n")]
    text = (cogl_root / "cogl/cogl-feature-private.c").read_text()
    check = text[text.index("gboolean\n_cogl_feature_check ("):]
    check = "static " + check[:check.index("\n}\n") + 3]
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@VERSION_MACRO@", macro).replace("@CHECK@", check))
    program = compile_c(d / "harness", [src], flags=[f"-I{cogl_root}"], pkgs=["glib-2.0"])

    def run(driver, major, minor, extensions, exports):
        r = subprocess.run([str(program), driver, str(major), str(minor), extensions],
                           capture_output=True, text=True, timeout=30,
                           env={"HARNESS_EXPORTS": exports})
        assert r.returncode == 0, r.stdout + r.stderr
        return dict(line.split(" ", 1) for line in r.stdout.splitlines())
    return run


@pytest.fixture(scope="module")
def cogl(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("pocketarch-mutter", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return harness_for(work / "src/mutter/cogl", tmp_path_factory.mktemp("cogl-features"))


def test_gles3_without_oes_mapbuffer_unmaps_with_the_core_function(cogl):
    # The Adreno: mapping through glMapBufferRange, unmapping through core glUnmapBuffer
    assert cogl("gles2", 3, 2, "GL_EXT_texture_format_BGRA8888", ADRENO_EXPORTS) == {
        "glMapBuffer": "NULL", "glMapBufferRange": "glMapBufferRange",
        "glUnmapBuffer": "glUnmapBuffer"}


def test_gles3_with_oes_mapbuffer_as_before(cogl):
    # The Mali of the Plinius and Mesa list the extension: the core name all the same
    exports = ADRENO_EXPORTS + " glMapBuffer"
    assert cogl("gles2", 3, 2, "GL_OES_mapbuffer", exports) == {
        "glMapBuffer": "glMapBufferOES", "glMapBufferRange": "glMapBufferRange",
        "glUnmapBuffer": "glUnmapBuffer"}


def test_gles2_with_oes_mapbuffer_takes_the_oes_functions(cogl):
    assert cogl("gles2", 2, 0, "GL_OES_mapbuffer", "glMapBufferOES glUnmapBufferOES") == {
        "glMapBuffer": "glMapBufferOES", "glMapBufferRange": "NULL",
        "glUnmapBuffer": "glUnmapBufferOES"}


def test_gles2_without_the_extension_maps_nothing(cogl):
    # Nothing to map, nothing to unmap: cogl does not offer mapping then
    assert cogl("gles2", 2, 0, "", "glMapBufferOES glUnmapBufferOES") == {
        "glMapBuffer": "NULL", "glMapBufferRange": "NULL", "glUnmapBuffer": "NULL"}


def test_desktop_gl_takes_both_from_core(cogl):
    exports = "glMapBuffer glUnmapBuffer glMapBufferRange"
    assert cogl("gl3", 4, 6, "", exports) == {
        "glMapBuffer": "glMapBuffer", "glMapBufferRange": "glMapBufferRange",
        "glUnmapBuffer": "glUnmapBuffer"}


def test_pkgbuild_applies_the_patch_and_replaces_mutter():
    pkgbuild = (MUTTER / "PKGBUILD").read_text()
    assert pkgbuild.count(f"git apply -3 ../{PATCH.name}") == 1
    assert PATCH.name in pkgbuild.split("b2sums=")[0]
    # Every phone has mutter (pocketarch-phoc needs it): an update takes ours in its place
    for line in ("replaces=(mutter)", "conflicts=(mutter)", '"mutter=$pkgver"'):
        assert line in pkgbuild
    # Built with the devkit: gnome-shell's --devkit lives in libmutter (HAVE_DEVKIT), and the
    # nested shell on a monitor stopped with "Unknown option --devkit" without it
    assert "-D devkit=enabled" in pkgbuild
    assert "-D devkit=disabled" not in pkgbuild
    assert "\tlibadwaita\n" in pkgbuild.split("makedepends=(")[1].split(")")[0]


# What meson installs of the devkit's window (as Arch's _pick for mutter-devkit)
DEVKIT_FILES = [
    "usr/lib/mutter-devkit",
    "usr/share/applications/org.gnome.Mutter.Mdk.desktop",
    "usr/share/icons/hicolor/scalable/apps/org.gnome.Mutter.Mdk.Devel.svg",
    "usr/share/icons/hicolor/scalable/apps/org.gnome.Mutter.Mdk.svg",
    "usr/share/icons/hicolor/symbolic/apps/org.gnome.Mutter.Mdk-symbolic.svg",
]


def package(tmp_path, extra=()):
    """Runs package() with a meson that installs libmutter, the devkit's files and extra."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    files = ["usr/lib/libmutter-51.so.0", "usr/bin/gdctl", *DEVKIT_FILES, *extra]
    (bin_dir / "meson").write_text(
        "#!/bin/bash\nset -euo pipefail\n"
        '[ "$1 $2 $3 $4" = "install -C build --no-rebuild" ] || exit 2\n'
        "for f in " + " ".join(files) + '; do mkdir -p "$(dirname "$6/$f")"; echo x > "$6/$f"; done\n')
    (bin_dir / "meson").chmod(0o755)
    pkg = tmp_path / "pkg"
    subprocess.run(["bash", "-c", f'set -euo pipefail; PATH="{bin_dir}:$PATH"; source "{MUTTER}/PKGBUILD"; '
                    f'srcdir="{tmp_path}"; pkgdir="{pkg}"; cd "$srcdir"; package'], check=True)
    return pkg


def test_the_devkit_window_stays_arch_s(tmp_path):
    # mutter-devkit (Arch) has the window and its files: ours must not own them as well
    pkg = package(tmp_path)
    assert (pkg / "usr/lib/libmutter-51.so.0").is_file()
    assert (pkg / "usr/bin/gdctl").is_file()
    for path in DEVKIT_FILES:
        assert not (pkg / path).exists(), path
    # No empty directories left behind
    assert not (pkg / "usr/share/applications").exists()
    assert not (pkg / "usr/share/icons").exists()


def test_other_icons_stay(tmp_path):
    pkg = package(tmp_path, extra=["usr/share/icons/hicolor/scalable/apps/other.svg"])
    assert (pkg / "usr/share/icons/hicolor/scalable/apps/other.svg").is_file()
    assert not (pkg / "usr/share/icons/hicolor/symbolic").exists()
