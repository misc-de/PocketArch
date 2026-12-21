# pocketarch-phosh 0172: the torch manager takes the LED udev marks as the phone's torch
# (PHOSH_TORCH=1, set by pocketarch-torch for its white:torch) before the other LEDs named
# *:torch* or *:flash*. Qualcomm's flash driver offers each channel and each switch as an LED of
# its own (led:flash_0 first by path), none of which lights the torch alone.
#
# get_first_torch_device () of the prepared torch-manager.c is compiled for the host against a
# stand-in for GUdevDevice, and fed the LEDs in the order udev lists them.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0172-torch-manager-*.patch"))
TORCH = PKG / "pocketarch-torch"


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def test_pkgbuild_applies_the_patch_after_the_tile_width():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0171") + 1] == "0172"
    assert PATCH.name in pkgbuild


def test_pocketarch_torch_marks_its_led():
    rules = (TORCH / "73-plinius-torch.rules").read_text()
    assert re.search(r'^SUBSYSTEM=="leds", KERNEL=="white:torch", ENV\{PHOSH_TORCH\}="1"$', rules, re.M)


HARNESS = r"""
#include <glib-object.h>
#include <stdio.h>
#include <string.h>

typedef struct { const char *name; gboolean marked; int refs; } GUdevDevice;
typedef struct { GUdevDevice *udev_device; } PhoshTorchManager;

#define PHOSH_TORCH_MANAGER(p) ((PhoshTorchManager *) (p))
#define G_UDEV_DEVICE(p) ((GUdevDevice *) (p))
static gboolean
g_udev_device_get_property_as_boolean (GUdevDevice *d, const char *key)
{
  return g_str_equal (key, "PHOSH_TORCH") && d->marked;
}
static GUdevDevice *ref_device (GUdevDevice *d) { d->refs++; return d; }
static void unref_device (GUdevDevice *d) { d->refs--; }
#undef g_object_ref
#define g_object_ref(d) ref_device (d)
#undef g_clear_object
#define g_clear_object(pp) do { unref_device (*(pp)); *(pp) = NULL; } while (0)

@CODE@

int
main (int argc, char **argv)
{
  /* each argument an LED in udev's order: its name, "+" in front if marked */
  GUdevDevice leds[16];
  PhoshTorchManager m = { 0 };
  int n = argc - 1;

  for (int i = 0; i < n; i++) {
    leds[i].marked = argv[i + 1][0] == '+';
    leds[i].name = argv[i + 1] + leds[i].marked;
    leds[i].refs = 0;
    get_first_torch_device (&leds[i], &m);
  }
  /* the chosen LED, and that only it is still held */
  int held = 0;
  for (int i = 0; i < n; i++)
    held += leds[i].refs;
  printf ("%s %d\n", m.udev_device ? m.udev_device->name : "-", held);
  return 0;
}
"""


@pytest.fixture(scope="module")
def choose(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("torch")
    text = (prepared / "src/torch-manager.c").read_text()
    start = text.index("static void\nget_first_torch_device")
    code = text[start:text.index("\n}\n", start) + 3]
    src = d / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    program = compile_c(d / "harness", [src], pkgs=["gobject-2.0"])

    def choose(*leds):
        r = subprocess.run([str(program), *leds], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        name, held = r.stdout.split()
        assert held == ("0" if name == "-" else "1")
        return name

    return choose


# The Edge 50 Ultra's LEDs as udev lists them (by path: the flash driver's before uleds' LED)
ULTRA = ["led:flash_0", "led:flash_1", "led:flash_2", "led:flash_3", "led:torch_0", "led:torch_1",
         "led:torch_2", "led:torch_3"]


def test_the_marked_led_before_the_flash_drivers_own(choose):
    assert choose(*ULTRA, "+white:torch") == "white:torch"


def test_marked_first_stays_first(choose):
    assert choose("+white:torch", *ULTRA) == "white:torch"
    # of two marked ones, the first
    assert choose("led:flash_0", "+white:torch", "+other:torch") == "white:torch"


def test_without_a_mark_the_first_led_as_before(choose):
    # the Plinius before its torch daemon runs, other phones: upstream's choice
    assert choose(*ULTRA) == "led:flash_0"
    assert choose("white:torch") == "white:torch"
