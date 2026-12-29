# pocketarch-phosh 0189: no gap in the top bar where an icon was for a moment only. PhoshRevealer
# makes its child visible for the fade in and hides it at the end of the fade out. Shown and hidden
# again before the first frame, and unmapped before the next one, GtkRevealer never tells that it is
# done: the icon could not be seen but kept its room. The second SIM card's icon did that on a phone
# with one SIM card (test_desktop_phosh_second_sim.py has how it came to show at all).
#
# c/phosh_revealer_gap_harness.c runs the prepared src/revealer.c and revealer.ui on GTK 3 (gtk3's
# broadwayd, no screen).

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

C = Path(__file__).parent / "c"
PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0189-top-panel-*.patch"))

HIDDEN = {"visible": 0, "width": 0}
SHOWN = {"visible": 1, "width": 24}


@pytest.fixture(scope="module")
def src(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-revealer-gap")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh" / "src"


def build(d, src, revealer):
    if shutil.which("glib-compile-resources") is None:
        pytest.skip("no glib-compile-resources")
    (d / "phosh-config.h").write_text("")
    (d / "revealer.c").write_text(revealer)
    (d / "revealer.h").write_text((src / "revealer.h").read_text())
    (d / "revealer.ui").write_text((src / "ui" / "revealer.ui").read_text())
    (d / "r.xml").write_text('<gresources><gresource prefix="/mobi/phosh/ui">'
                             "<file>revealer.ui</file></gresource></gresources>")
    subprocess.run(["glib-compile-resources", "--generate-source", "--target=resources.c",
                    "r.xml"], cwd=d, check=True)
    return compile_c(d / "harness", [C / "phosh_revealer_gap_harness.c", d / "revealer.c",
                                     d / "resources.c"],
                     flags=[f"-I{d}"], pkgs=["gtk+-3.0"])


@pytest.fixture(scope="module")
def harness(src, tmp_path_factory):
    return build(tmp_path_factory.mktemp("revealer"), src, (src / "revealer.c").read_text())


@pytest.fixture(scope="module")
def before(src, tmp_path_factory):
    """PhoshRevealer without the patch: the counter-check that the test sees the gap"""
    text = (src / "revealer.c").read_text()
    text, n = re.subn(r"(set_reveal_child \(self->revealer, show_child\);\n).*?"
                      r"  on_child_revealed_changed \(self\);\n", r"\1", text, flags=re.S)
    assert n == 1
    return build(tmp_path_factory.mktemp("revealer-before"), src, text)


@pytest.fixture
def run(display):  # noqa: F811
    def run(harness, steps):
        r = subprocess.run([str(harness), *steps.split()], env=display, capture_output=True,
                           text=True, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr
        return {k: int(v) for k, v in (line.split() for line in r.stdout.splitlines())}
    return run


def test_pkgbuild_applies_the_patch():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0188") + 1] == "0189"
    assert PATCH.name in pkgbuild


def test_an_icon_there_for_a_moment_leaves_no_gap(run, harness, before):
    steps = "map show hide unmap wait 50 map wait 600"
    assert run(before, steps) == SHOWN  # the gap: visible, although it was hidden
    assert run(harness, steps) == HIDDEN


@pytest.mark.parametrize("steps", [
    "map show hide wait 600",
    "map show wait 100 hide wait 600",
    "map show wait 100 hide unmap",
    "map show wait 600 hide wait 600",
    "map show unmap hide",
    "show hide map",
])
def test_hidden_in_any_other_way_it_leaves_none_either(run, harness, steps):
    assert run(harness, steps) == HIDDEN


@pytest.mark.parametrize("steps", ["map show wait 600", "show map", "map show hide show wait 600"])
def test_a_shown_icon_has_its_room(run, harness, steps):
    assert run(harness, steps) == SHOWN


def test_an_icon_still_fades_out(run, harness):
    """Its room stays until the fade out is done, as before the patch"""
    assert run(harness, "map show wait 600 hide") == SHOWN
    assert run(harness, "map show wait 600 hide wait 600") == HIDDEN
