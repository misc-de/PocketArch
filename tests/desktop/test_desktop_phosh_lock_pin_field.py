# pocketarch-phosh 0174: the lock screen's PIN and password field as the greeter's fields
# (pocketarch-greeter: entry.setup-try), a dark pill with a thin light edge, 46 px high. Upstream
# draws it without a frame and without a background: an empty field could not be seen at all.
#
# c/phosh_lock_pin_field_harness.c builds the GtkEntry entry_pin of the prepared lockscreen.ui and
# loads the prepared stylesheet, on GTK 3 in an offscreen window (gtk3's broadwayd, no screen), on a
# grey backdrop. The pixels say what the field draws over it.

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
PATCH = next(PHOSH.glob("0174-lockscreen-*.patch"))
GREETER = PKG / "pocketarch-greeter" / "plinius-greeter"
C = Path(__file__).parent / "c"

BACKDROP = 128
# The field's rule as upstream has it (phosh 0.59.0 common.css), for the counter-check
UPSTREAM_RULE = """.phosh-lockscreen-pin,
.phosh-lockscreen-pin:disabled,
.phosh-lockscreen-pin:focus {
  font-size: 20px;
  padding: 6px;
  border-radius: 12px;
  color: inherit;
  border: none;
  box-shadow:none;
  outline: none;
  caret-color: transparent;
  text-shadow: 1px 1px 1.1px rgba(0, 0, 0, 0.6);
}
"""


def test_pkgbuild_applies_the_patch_after_the_status_icon_order():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0173") + 1] == "0174"
    assert PATCH.name in pkgbuild


def test_the_greeter_still_draws_its_fields_so():
    """The look the patch takes over: if the greeter's fields change, the lock screen should too"""
    rule = re.search(r"entry\.setup-search, entry\.setup-try \{\{(.*?)\}\}", GREETER.read_text(), re.S)
    assert rule, "entry.setup-try is gone from the greeter"
    body = rule.group(1)
    for line in ("background-color: alpha(black, 0.35);", "border: 1px solid alpha(white, 0.12);",
                 "border-radius: 9999px;", "min-height: 44px;", "padding: 0 16px;"):
        assert line in body


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-lock-pin-field")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@pytest.fixture(scope="module")
def files(phosh, tmp_path_factory):
    """The field of lockscreen.ui as a builder fragment, and the stylesheets to try"""
    d = tmp_path_factory.mktemp("lock-pin-field")
    ui = (phosh / "src/ui/lockscreen.ui").read_text()
    m = re.search(r'\s*<object class="GtkEntry" id="entry_pin">.*?\n\s*</object>\n', ui, re.S)
    fragment = m.group(0)
    # Its signal handler and its buffer belong to the rest of the template
    fragment = re.sub(r'\s*<signal name="changed"[^>]*/>', "", fragment)
    fragment = re.sub(r'\s*<property name="buffer">pin_buffer</property>', "", fragment)
    (d / "field.ui").write_text(f"<interface>\n{fragment}</interface>\n")

    common = (phosh / "src/stylesheet/common.css").read_text()
    (d / "common.css").write_text(common)
    # Upstream's rule in place of ours: the counter-check that the test sees the difference
    ours = re.search(r"entry\.phosh-lockscreen-pin,\n.*?\n\}\n", common, re.S)
    assert ours, "the field's rule is missing from common.css"
    (d / "upstream.css").write_text(common.replace(ours.group(0), UPSTREAM_RULE))
    # High contrast: its colors, then common.css (its @import), then the rest of it
    hc = (phosh / "src/stylesheet/adwaita-hc-light.css").read_text()
    head, _, tail = hc.partition('@import url("resource:///mobi/phosh/stylesheet/common.css");')
    assert tail
    (d / "hc.css").write_text(head + common + tail)
    return d


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("lock-pin-field-harness")
    return compile_c(d / "harness", [C / "phosh_lock_pin_field_harness.c"], pkgs=["gtk+-3.0"])


@pytest.fixture(scope="module")
def display():
    """gtk3's broadwayd on a unix socket of its own; yields the environment for GTK"""
    tool = shutil.which("broadwayd")
    if tool is None:
        pytest.skip("no broadwayd (gtk3) on the host")
    # Unix socket paths are short: a directory of our own in /tmp
    run = Path(tempfile.mkdtemp(prefix="lock-pin-", dir="/tmp"))
    daemon = subprocess.Popen([tool, "-u", str(run / "http"), ":11"],
                              env=dict(os.environ, XDG_RUNTIME_DIR=str(run)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (run / "http").exists():
            if daemon.poll() is not None or time.monotonic() > deadline:
                pytest.skip("broadwayd did not start")
            time.sleep(0.01)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(run),
               "XDG_RUNTIME_DIR": str(run), "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":11",
               "NO_AT_BRIDGE": "1", "GSETTINGS_BACKEND": "memory", "LC_ALL": "C.UTF-8"}
        for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP", "XDG_DATA_DIRS"):
            if name in os.environ:
                env[name] = os.environ[name]
        yield env
    finally:
        daemon.terminate()
        try:
            daemon.wait(5)
        except subprocess.TimeoutExpired:
            daemon.kill()
        shutil.rmtree(run, ignore_errors=True)


@pytest.fixture
def run(harness, files, display):
    def run(css, *commands):
        r = subprocess.run([str(harness), str(files / "field.ui"), str(files / css)],
                           input="\n".join([*commands, "quit"]) + "\n",
                           capture_output=True, text=True, timeout=30, env=display)
        if r.returncode == 77:
            pytest.skip("the harness found no display")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
        lines = r.stdout.splitlines()
        assert lines[0] == "ready" and lines[-1] == "exit", lines
        steps, current = [], []
        for line in lines[1:-1]:
            if line == "done":
                steps.append(current)
                current = []
            else:
                current.append(line)
        assert len(steps) == len(commands), lines
        return steps

    return run


def parse(lines):
    """The answer of "probe": {"field": (x, y, w, h), "corner": (r, g, b), ...}"""
    out = {}
    for line in lines:
        words = line.split()
        if words[0] == "field":
            out["field"] = tuple(map(int, words[1:]))
        elif words[0] == "pixel":
            out[words[1]] = tuple(map(int, words[2:]))
    return out


def near(pixel, value, tolerance=3):
    return all(abs(c - value) <= tolerance for c in pixel)


def over(alpha, color, below):
    return color * alpha + below * (1 - alpha)


# --- The pill ------------------------------------------------------------------------------------

def test_the_empty_field_is_a_dark_pill_with_a_light_edge(run):
    (lines,), = [run("common.css", "probe")]
    p = parse(lines)
    inside = over(0.35, 0, BACKDROP)
    # The pill: black at 35 % over what lies below, as the greeter's fields
    assert near(p["inside"], inside), p
    # Its edge: white at 12 % on top of the pill
    assert near(p["edge"], over(0.12, 255, inside)), p
    # Round: the corner of its box stays the backdrop
    assert near(p["corner"], BACKDROP), p


def test_the_field_is_as_high_as_the_greeters_and_as_wide_as_the_keypad(run):
    (lines,), = [run("common.css", "probe")]
    _x, _y, w, h = parse(lines)["field"]
    # min-height 44 without its edge of 1 px above and below, as GTK 4 counts it for the greeter
    assert h == 46
    assert w == 300


def test_the_pill_stays_while_typing_and_while_a_pin_is_checked(run):
    empty, typed, _, checking = run("common.css", "probe", "text 1234", "sensitive 0", "probe")[0:4]
    # run() returns one step per command: probe, text, sensitive, probe
    for step in (empty, checking):
        p = parse(step)
        assert near(p["inside"], over(0.35, 0, BACKDROP)), p
        assert near(p["corner"], BACKDROP), p
    assert typed == []


def test_upstream_draws_nothing_where_the_field_is(run):
    """The counter-check: with upstream's rule the empty field leaves the backdrop as it is"""
    (lines,), = [run("upstream.css", "probe")]
    p = parse(lines)
    for name in ("corner", "edge", "inside"):
        assert near(p[name], BACKDROP), p


def test_high_contrast_a_clear_edge_instead_of_the_dark_pill(run):
    (lines,), = [run("hc.css", "probe")]
    p = parse(lines)
    # No dark pill on the light lock screen
    assert near(p["inside"], BACKDROP), p
    # The edge in the text color of the high contrast variant (black)
    assert near(p["edge"], 0, 10), p
    assert near(p["corner"], BACKDROP), p


def test_png(run, files):
    """A picture of the field, empty and with a PIN, for a look (not compared)"""
    for name in ("empty", "pin"):
        out = files / f"{name}.png"
        step = run("common.css", *(["text 1234"] if name == "pin" else []), f"png {out}")[-1]
        assert step == ["png 0"]
        assert out.stat().st_size > 0
