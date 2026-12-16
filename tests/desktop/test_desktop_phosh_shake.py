# pocketarch-phosh 0163: with org.plinius.display overview-shake the apps, folders and the cards of the
# running apps wobble in the overview when the phone is shaken (sensor-proxy-bridge's Motion).
#
# c/phosh_shake_harness.c links the patch's files from the prepared tree (plinius-shake.c,
# plinius-swing.c, app-grid-base-button.c) and takes the blocks "Plinius wobble" of app-grid.c and
# overview.c; it runs them on real widgets (gtk3's broadwayd, no screen) and a system bus of its own
# on which it plays the bridge, and reads from the drawn pixels where things are.

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
SCHEMA = PHOSH / "org.plinius.display.gschema.xml"
BRIDGE = PKG / "sensor-proxy-bridge/sensor-proxy-bridge.c"
C = Path(__file__).parent / "c"

# A phone shaken (measured 7 to 8.6 m/s² RMS), shaken lightly (5.1 RMS), picked up hastily (3.7 RMS)
SHAKE = "shake 1 0 11 4 1200"
LIGHT_SHAKE = "shake 1 0 7.2 4 1200"
PICK_UP = "shake 1 0 5.2 3 1200"

BUS = """<busconfig><type>session</type><listen>unix:dir={dir}</listen><auth>EXTERNAL</auth>
<policy context="default"><allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/>
<allow own="*"/><allow user="*"/></policy></busconfig>"""


def block(code):
    start = code.index("/* Plinius wobble: */")
    return code[start:code.index("/* Plinius wobble end */", start)]


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-shake")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@pytest.fixture(scope="module")
def harness(phosh, tmp_path_factory):
    for tool in ("glib-compile-resources", "glib-compile-schemas"):
        if shutil.which(tool) is None:
            pytest.skip(f"no {tool} on the host")
    d = tmp_path_factory.mktemp("shake")
    src = phosh / "src"
    (d / "grid.c").write_text(block((src / "app-grid.c").read_text()))
    (d / "overview.c").write_text(block((src / "overview.c").read_text()))
    button = (src / "app-grid-base-button.c").read_text()
    end = "} PhoshAppGridBaseButtonPrivate;\n"
    (d / "private.c").write_text('#include "fading-label.h"\n' + button[button.index("typedef struct {"):
                                                                     button.index(end) + len(end)])
    (d / "phosh-config.h").write_text('#pragma once\n#define GETTEXT_PACKAGE "phosh"\n')
    (d / "r.gresource.xml").write_text('<gresources><gresource prefix="/mobi/phosh">'
                                       "<file>ui/app-grid-base-button.ui</file></gresource></gresources>")
    subprocess.run(["glib-compile-resources", f"--sourcedir={src}", "--generate-source",
                    f"--target={d / 'resources.c'}", str(d / "r.gresource.xml")], check=True)
    (d / "schemas").mkdir()
    shutil.copy(SCHEMA, d / "schemas")
    subprocess.run(["glib-compile-schemas", "--strict", str(d / "schemas")], check=True)
    files = ("plinius-shake", "plinius-swing", "app-grid-base-button", "fading-label", "clamp", "bidi")
    return compile_c(d / "harness", [C / "phosh_shake_harness.c", d / "resources.c",
                                     *(src / f"{f}.c" for f in files)],
                     flags=[f"-I{d}", f"-I{src}", f'-DGRID_SOURCE="{d / "grid.c"}"',
                            f'-DOVERVIEW_SOURCE="{d / "overview.c"}"',
                            f'-DPRIVATE_SOURCE="{d / "private.c"}"', "-lm"],
                     pkgs=["gtk+-3.0", "libhandy-1", "fribidi", "gio-unix-2.0"])


@pytest.fixture(scope="module")
def world(harness):
    """gtk3's broadwayd and a system bus of its own; yields the environment"""
    for tool in ("broadwayd", "dbus-daemon"):
        if shutil.which(tool) is None:
            pytest.skip(f"no {tool} on the host")
    # Unix socket paths are short: a directory of our own in /tmp
    run = Path(tempfile.mkdtemp(prefix="phosh-shake-", dir="/tmp"))
    (run / "bus.conf").write_text(BUS.format(dir=run))
    daemons = [subprocess.Popen(["broadwayd", "-u", str(run / "http"), ":17"],
                                env=dict(os.environ, XDG_RUNTIME_DIR=str(run)),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
               subprocess.Popen(["dbus-daemon", f"--config-file={run / 'bus.conf'}", "--nofork",
                                 "--print-address=1"], stdout=subprocess.PIPE, text=True)]
    try:
        address = daemons[1].stdout.readline().strip()
        deadline = time.monotonic() + 10
        while not (run / "http").exists():
            if daemons[0].poll() is not None or time.monotonic() > deadline:
                pytest.skip("broadwayd did not start")
            time.sleep(0.01)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(run), "XDG_RUNTIME_DIR": str(run),
               "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":17", "NO_AT_BRIDGE": "1", "GTK_MODULES": "",
               "GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(harness.parent / "schemas"),
               "DBUS_SYSTEM_BUS_ADDRESS": address, "LC_ALL": "C.UTF-8"}
        for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP"):
            if name in os.environ:
                env[name] = os.environ[name]
        yield env
    finally:
        for d in daemons:
            d.terminate()
            try:
                d.wait(5)
            except subprocess.TimeoutExpired:
                d.kill()
        shutil.rmtree(run, ignore_errors=True)


@pytest.fixture
def run(harness, world):
    def run(*commands):
        r = subprocess.run([str(harness)], input="\n".join([*commands, "quit"]) + "\n",
                           capture_output=True, text=True, timeout=60, env=world)
        if r.returncode == 77:
            pytest.skip("the harness found no display")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
        lines = r.stdout.splitlines()
        assert lines[0] == "ready" and lines[-1] == "exit" and "unknown" not in r.stdout, lines
        # Each answer as {word: the numbers after it}
        answers, current = [], None
        for line in lines[1:]:
            if line == "done":
                answers.append(current)
                current = None
            elif line != "exit":
                current = {m[1]: [int(n) for n in m[2].split()]
                           for m in re.finditer(r"([a-z]+)((?: -?\d+)+)", line)}
        assert len(answers) == len(commands), lines
        return answers + [current]

    return run


ON = ("setting on", "bridge on", "state overview")


def still(a):
    return a["app"] == a["folder"] == a["card"] == [0, 0]


# --- Wobbling ------------------------------------------------------------------------------------

def test_shaken_everything_swings_and_then_rests_at_its_place(run):
    *_, shaken, during, _, late, after, _ = run(*ON, SHAKE, "info", "quiet 10000", "quiet 300", "info")
    # In hundredths of a px: apps the most, folders and cards less; along the shake
    assert 500 < abs(shaken["app"][0]) < 1400
    assert 200 < abs(shaken["folder"][0]) < abs(shaken["app"][0])
    assert 200 < abs(shaken["card"][0]) <= 600
    assert abs(shaken["card"][1]) < 50
    # Each app at its own pace
    assert shaken["others"][0] > 5
    assert during == {"claims": [1], "releases": [0], "ticking": [1], "pictures": [4]}
    assert still(late)
    assert after == {"claims": [1], "releases": [0], "ticking": [0], "pictures": [0]}


@pytest.mark.parametrize("transform, shake, along", [(0, "0 1", 1), (1, "1 0", 1), (2, "1 0", 0), (3, "0 1", 0)])
def test_it_swings_along_the_shake_also_with_the_screen_turned(run, transform, shake, along):
    *_, moved, _ = run(*ON, f"transform {transform}", f"shake {shake} 11 4 1000")
    assert abs(moved["card"][along]) > 200 and abs(moved["card"][1 - along]) < 100
    assert abs(moved["app"][along]) > 400


def test_it_swings_on_for_a_while_after_the_shake(run):
    *_, shaken, _, later, _ = run(*ON, SHAKE, "quiet 3000", "quiet 400")
    # Three seconds after the shake: less, and still to be seen
    assert 100 < abs(later["app"][0]) < abs(shaken["app"][0])
    assert 50 < abs(later["card"][0]) < abs(shaken["card"][0])


def test_a_light_shake_is_enough(run):
    *_, shaken, _ = run(*ON, LIGHT_SHAKE)
    assert abs(shaken["app"][0]) > 300
    assert abs(shaken["folder"][0]) > 100 and abs(shaken["card"][0]) > 100


@pytest.mark.parametrize("what", [PICK_UP, "knock 35"], ids=["picked up", "put down"])
def test_picking_the_phone_up_or_putting_it_down_moves_nothing(run, what):
    *_, moved, info, _ = run(*ON, what, "info")
    assert still(moved) and info["ticking"] == [0]


def test_nothing_wobbles_while_an_app_is_dragged_or_a_card_is_held(run):
    *_, dragged, _, _, held, _, free, _ = run(*ON, "drag on", SHAKE, "drag off", "hold on", SHAKE,
                                              "hold off", SHAKE)
    assert still(held) and still(dragged)
    assert not still(free)


def test_not_with_animations_switched_off(run):
    *_, moved, info, _ = run(*ON, "animations off", SHAKE, "info")
    assert still(moved) and info["ticking"] == [0]


# --- The sensor ----------------------------------------------------------------------------------

def test_switched_off_the_sensor_is_never_asked(run):
    *_, moved, info, _ = run("bridge on", "state overview", SHAKE, "info")
    assert still(moved) and info["claims"] == [0]


def test_the_sensor_runs_only_while_the_overview_can_be_seen(run):
    answers = run("setting on", "bridge on", "info", "state overview", "info", "state overview locked",
                  "info", "state overview", "state overview blanked", "info", "state overview", "state",
                  "info", "state overview", "setting off", "info")
    counts = [(a["claims"][0], a["releases"][0]) for a in answers if a and "claims" in a]
    assert counts == [(0, 0), (1, 0), (1, 1), (2, 2), (3, 3), (4, 4)]


def test_the_end_of_the_overview_lets_the_sensor_go(run):
    assert run(*ON)[-1] == {"releases": [1]}


def test_a_bridge_started_anew_is_asked_again(run):
    *_, gone, _, _, info, shaken, _ = run(*ON, "bridge off", SHAKE, "bridge on", "silent 20", "info", SHAKE)
    assert still(gone) and info["claims"] == [2]
    assert not still(shaken)


def test_a_bridge_that_dies_in_a_shake_ends_it(run):
    *_, shaken, _, _, info, _ = run(*ON, SHAKE, "bridge off", "silent 10000", "info")
    assert not still(shaken)
    assert info["ticking"] == [0] and info["pictures"] == [0]


def test_a_phone_without_the_sensor(run):
    *_, info, _ = run("setting on", "bridge refuse", "state overview", "silent 100", "info")
    assert info["claims"] == [1] and info["ticking"] == [0]


# --- The code as it is built ---------------------------------------------------------------------

def test_off_by_default_and_asked_for_by_the_names_of_the_bridge(phosh):
    key = re.search(r'<key name="overview-shake" type="b">\s*<default>(\w+)</default>', SCHEMA.read_text())
    assert key[1] == "false"
    shake, bridge = (phosh / "src/plinius-shake.c").read_text(), BRIDGE.read_text()
    for name in ("SENSOR_PATH", "SENSOR_IFACE"):
        assert re.search(rf'#define {name} "([^"]+)"', shake)[1] in bridge
    assert '{"Motion", TYPE_LINEAR_ACCELERATION' in bridge
    # The level's time constant counts in samples of 20 ms
    assert re.search(r'\[MOTION\] = \{"Motion", TYPE_LINEAR_ACCELERATION, -1, FALSE, 0, 20000000,', bridge)
    assert "#define SAMPLE_SECONDS 0.02" in (phosh / "src/plinius-swing.c").read_text()


def test_the_overview_sets_it_up_and_cleans_it_up(phosh):
    overview = (phosh / "src/overview.c").read_text()
    setup = overview[overview.index("\nsetup_running_apps_position ("):]
    assert "plinius_setup_shake (self, schema);" in setup[:setup.index("\n}\n")]
    dispose = overview[overview.index("\nphosh_overview_dispose ("):]
    dispose = dispose[:dispose.index("\n}\n")]
    assert "g_clear_object (&priv->plinius_shake);" in dispose
    assert "gtk_widget_remove_tick_callback (GTK_WIDGET (self), priv->plinius_wobble_id);" in dispose
    meson = (phosh / "src/meson.build").read_text()
    assert "'plinius-shake.c'," in meson and "'plinius-swing.c'," in meson
