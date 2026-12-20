# pocketarch-gnome-calls 0007: in GNOME Calls a call is answered with a green button and hung up
# with a red one, whatever the accent color. Before, the answer button had the accent color, and
# libadwaita drew the hang-up button as red text on a faint red.
#
# c/calls_call_buttons_harness.c builds the action box of libcall-ui's call display from the .ui
# file of the prepared tree (the libcall-ui Calls is built with, GTK 4) inside a stand-in named
# cui-call-display, with libadwaita and Calls' style.css of the prepared tree, and renders each
# button in each state, light and dark (gtk4-broadwayd, no screen).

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

CALLS = PKG / "pocketarch-gnome-calls"
PATCH = next(CALLS.glob("0007-style-*.patch"))
C = Path(__file__).parent / "c"

# libadwaita's success and destructive colors, its default accent color
GREEN = {"light": "2ec27e", "dark": "26a269"}
RED = {"light": "e01b24", "dark": "c01c28"}
BLUE = "3584e4"
WHITE = "ffffff"
STATES = ("normal", "hover", "pressed")


def test_pkgbuild_applies_the_patch_after_0006():
    pkgbuild = (CALLS / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d calls -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied == sorted(applied)
    assert applied.index("0007") == applied.index("0006") + 1
    assert PATCH.name in pkgbuild


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("calls-call-buttons")
    try:
        r = run_prepare("pocketarch-gnome-calls", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src"


def action_box(ui):
    """The action box of libcall-ui's call display as a .ui file of its own, without its signals
    (GTK 4 looks a signal's handler up while building)"""
    text = Path(ui).read_text()
    start = text.index('<object class="GtkBox" id="action_box">')
    depth = 0
    for tag in re.finditer(r"<(/?)object\b[^>]*?(/?)>", text[start:]):
        if tag.group(2):
            continue
        depth += -1 if tag.group(1) else 1
        if depth == 0:
            end = start + tag.end()
            break
    box = re.sub(r"\s*<signal [^>]*/>", "", text[start:end])
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<interface>\n{box}\n</interface>\n'


@pytest.fixture(scope="module")
def display():
    """gtk4-broadwayd on a unix socket of its own; yields the environment for GTK"""
    if shutil.which("gtk4-broadwayd") is None:
        pytest.skip("no gtk4-broadwayd on the host")
    # Unix socket paths are short: a directory of our own in /tmp
    run = Path(tempfile.mkdtemp(prefix="calls-buttons-", dir="/tmp"))
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(run),
           "XDG_RUNTIME_DIR": str(run), "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":3",
           "GTK_A11Y": "none", "NO_AT_BRIDGE": "1", "GSETTINGS_BACKEND": "memory",
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/no-session-bus",
           "LC_ALL": "C.UTF-8"}
    for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP"):
        if name in os.environ:
            env[name] = os.environ[name]
    daemon = subprocess.Popen(["gtk4-broadwayd", "--unixsocket", str(run / "http"), ":3"],
                              env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (run / "broadway4.socket").exists():
            if daemon.poll() is not None or time.monotonic() > deadline:
                pytest.skip("gtk4-broadwayd did not start")
            time.sleep(0.01)
        yield env
    finally:
        daemon.terminate()
        try:
            daemon.wait(5)
        except subprocess.TimeoutExpired:
            daemon.kill()
        shutil.rmtree(run, ignore_errors=True)


def run_harness(prepared, css, d, env, scheme):
    """{(button, state): (face, icon color)} with Calls' stylesheet css"""
    ui = d / "action-box.ui"
    ui.write_text(action_box(prepared / "libcall-ui/src/cui-call-display.ui"))
    harness = d / "harness"
    if not harness.exists():
        compile_c(harness, [C / "calls_call_buttons_harness.c"],
                  flags=[f'-DCALL_BUTTONS_UI="{ui}"', f'-DCALL_BUTTONS_CSS="{css}"'],
                  pkgs=["libadwaita-1"])
    r = subprocess.run([str(harness), scheme], capture_output=True, text=True, timeout=30,
                       env=env)
    if r.returncode == 77:
        pytest.skip("the harness found no display")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
    result = {}
    for line in r.stdout.splitlines():
        name, state, face, fg = line.split()
        result[name, state] = (face, fg)
    return result


@pytest.fixture(scope="module", params=["light", "dark"])
def colors(request, prepared, display, tmp_path_factory):
    d = tmp_path_factory.mktemp(f"call-buttons-{request.param}")
    return request.param, run_harness(prepared, prepared / "calls/src/style.css", d, display,
                                      request.param)


def test_the_action_box_has_the_two_buttons_with_their_classes(prepared):
    box = action_box(prepared / "libcall-ui/src/cui-call-display.ui")
    assert box.count('<object class="GtkButton"') == 2
    for button, kind in (("hang_up", "destructive-action"), ("answer", "suggested-action")):
        part = box[box.index(f'id="{button}"'):]
        part = part[:part.index("</style>")]
        assert '<class name="image-button"/>' in part and f'<class name="{kind}"/>' in part


def test_answer_is_green_and_hang_up_red(colors):
    scheme, c = colors
    assert c["answer", "normal"] == (GREEN[scheme], WHITE)
    assert c["hang_up", "normal"] == (RED[scheme], WHITE)


def test_touching_a_button_still_shows(colors):
    """Lighter while touched, darker while pressed, on top of green and red"""
    _, c = colors
    for button in ("answer", "hang_up"):
        faces = [c[button, state][0] for state in STATES]
        light = []
        for face in faces:
            r, g, b = (int(face[i:i + 2], 16) for i in (0, 2, 4))
            assert (g > r and g > b) if button == "answer" else (r > g and r > b), face
            light.append(r + g + b)
        normal, hover, pressed = light
        assert hover > normal > pressed, faces


def test_other_buttons_keep_the_accent_color(colors):
    _, c = colors
    assert c["other", "normal"] == (BLUE, WHITE)


def test_without_the_patch_answer_has_the_accent_color(prepared, display, tmp_path):
    """Calls' style.css as upstream has it: answering is blue like any suggested action, hanging
    up red text on a faint red (white below it, as the window is drawn without a background)"""
    css = tmp_path / "style.css"
    text = (prepared / "calls/src/style.css").read_text()
    css.write_text(text[:text.index("\n/* Plinius: answering a call is green")] + "\n")
    c = run_harness(prepared, css, tmp_path, display, "light")
    assert c["answer", "normal"] == (BLUE, WHITE)
    face, fg = c["hang_up", "normal"]
    assert face != RED["light"] and fg != WHITE
