# pocketarch-phosh 0188: the wallpaper on a monitor. GTK creates a surface with the scale factor of
# the first monitor (3 on the phone) and changes it to the monitor's own once it is shown there;
# Phosh had scaled the image before that and never again, so the monitor showed the upper left
# corner of the wallpaper, three times as large and blurred.
#
# c/phosh_background_scale_harness.c runs the patch's handler, connected as the patch connects it.

import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0188-background-*.patch"))
C = Path(__file__).parent / "c"


@pytest.fixture(scope="module")
def images(tmp_path_factory):
    d = tmp_path_factory.mktemp("background-scale")
    part = PATCH.read_text().split("+++ b/src/background.c\n", 1)[1].split("\n-- \n", 1)[0]
    added = [line[1:] for line in part.splitlines() if line.startswith("+")]
    connect, = [line for line in added if "g_signal_connect" in line]
    (d / "handler.c").write_text("\n".join(line for line in added if line != connect) + "\n")
    # The connection belongs to the background's own init
    assert f"phosh_background_init (PhoshBackground *self)\n {{\n+{connect}\n" in part
    (d / "connect.h").write_text(f"#define BACKGROUND_SCALE_CONNECT {connect.strip()}\n")
    program = compile_c(d / "harness", [C / "phosh_background_scale_harness.c"],
                        flags=[f'-DBACKGROUND_SCALE_SOURCE="{d / "handler.c"}"',
                               "-include", str(d / "connect.h")], pkgs=["gobject-2.0"])

    def run(steps):
        r = subprocess.run([str(program), *steps.split()], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0 and r.stderr == "", r.stderr
        return r.stdout.splitlines()
    return run


def test_the_monitor_gets_an_image_of_its_own_size(images):
    # The image is in the cache already (the phone's wallpaper), so it is made before the surface
    # is on the monitor
    assert images("size 2560 1440 scale 3 configured loaded scale 1") == [
        "image 7680 4320", "image 2560 1440"]


def test_a_new_scale_of_the_monitor_later(images):
    assert images("size 2560 1440 configured loaded scale 2") == ["image 2560 1440", "image 5120 2880"]


def test_an_image_still_loading_is_made_once(images):
    assert images("size 2560 1440 scale 3 configured scale 1 loaded") == ["image 2560 1440"]


def test_nothing_is_made_before_the_surface_has_a_size(images):
    assert images("scale 3 scale 1") == []


def test_the_package_applies_it():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    assert f"\t{PATCH.name}\n" in pkgbuild
    assert f'patch -d phosh -Np1 -i "$srcdir/{PATCH.name}"' in pkgbuild
