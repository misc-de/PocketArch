# pocketarch-phosh 0165: a call on the lock screen, answered with a green button and hung up with a
# red one. Phosh's stylesheet gave both the general button colors (hang up grey, answer the accent
# color), as it styles every button and has no rule for destructive-action.
#
# c/phosh_call_buttons_harness.c builds the action box of libcall-ui's call display from the .ui
# file of the prepared tree (Phosh's own copy, libcall-ui 0.1.x for GTK 3) inside stand-ins named
# phosh-lockscreen and cui-call-display, loads Phosh's stylesheet of the prepared tree and draws
# each button in each state (gtk3's broadwayd, no screen).

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from broadway_helper import display  # noqa: F401 (a fixture)
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0165-lockscreen-*.patch"))
C = Path(__file__).parent / "c"

GREEN = {"normal": "26a269", "hover": "2ec27e", "pressed": "1f8655", "focus": "26a269",
         "focus-hover": "2ec27e"}
RED = {"normal": "c01c28", "hover": "e01b24", "pressed": "a51d2d", "focus": "c01c28",
       "focus-hover": "e01b24"}
WHITE = "ffffff"


def test_pkgbuild_applies_the_patch_after_the_configured_size():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0164") + 1] == "0165"
    assert PATCH.name in pkgbuild


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-call-buttons")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


def action_box(ui):
    """The action box of libcall-ui's call display as a .ui file of its own, without its signals"""
    text = Path(ui).read_text()
    start = text.index('<object class="GtkBox" id="action_box">')
    depth, i = 0, start
    for tag in re.finditer(r"<(/?)object\b[^>]*?(/?)>", text[start:]):
        if tag.group(2):
            continue
        depth += -1 if tag.group(1) else 1
        if depth == 0:
            i = start + tag.end()
            break
    box = re.sub(r"\s*<signal [^>]*/>", "", text[start:i])
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<interface>\n{box}\n</interface>\n'


RESOURCES = """<?xml version="1.0" encoding="UTF-8"?>
<gresources>
  <gresource prefix="/mobi/phosh">
    <file>stylesheet/common.css</file>
    <file>stylesheet/adwaita-dark.css</file>
  </gresource>
</gresources>
"""


def run_harness(phosh, stylesheet, d, env):
    """{(button, state): (face, icon color)} with the stylesheets in the directory stylesheet"""
    if shutil.which("glib-compile-resources") is None:
        pytest.skip("no glib-compile-resources on the host")
    (d / "test.gresource.xml").write_text(RESOURCES)
    subprocess.run(["glib-compile-resources", "--generate-source", "--target", "resources.c",
                    "--sourcedir", str(stylesheet.parent), "test.gresource.xml"], cwd=d,
                   check=True)
    ui = d / "action-box.ui"
    ui.write_text(action_box(phosh / "subprojects/libcall-ui/src/cui-call-display.ui"))
    harness = compile_c(d / "harness", [C / "phosh_call_buttons_harness.c", d / "resources.c"],
                        flags=[f'-DCALL_BUTTONS_UI="{ui}"'], pkgs=["gtk+-3.0"])
    r = subprocess.run([str(harness)], capture_output=True, text=True, timeout=30,
                       env=dict(env, GTK_THEME="Adwaita"))
    if r.returncode == 77:
        pytest.skip("the harness found no display")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
    result = {}
    for line in r.stdout.splitlines():
        name, state, face, fg = line.split()
        result[name, state] = (face, fg)
    return result


@pytest.fixture(scope="module")
def colors(phosh, display, tmp_path_factory):  # noqa: F811 (display is the fixture)
    return run_harness(phosh, phosh / "src/stylesheet", tmp_path_factory.mktemp("call-buttons"),
                       display)


def test_the_action_box_has_the_two_buttons_with_their_classes(phosh):
    box = action_box(phosh / "subprojects/libcall-ui/src/cui-call-display.ui")
    assert box.count('<object class="GtkButton"') == 2
    for button, kind in (("hang_up", "destructive-action"), ("answer", "suggested-action")):
        part = box[box.index(f'id="{button}"'):]
        part = part[:part.index("</style>")]
        assert '<class name="image-button"/>' in part and f'<class name="{kind}"/>' in part


@pytest.mark.parametrize("state", list(GREEN))
def test_answer_is_green(colors, state):
    assert colors["answer", state] == (GREEN[state], WHITE)


@pytest.mark.parametrize("state", list(RED))
def test_hang_up_is_red(colors, state):
    assert colors["hang_up", state] == (RED[state], WHITE)


def test_other_buttons_keep_phosh_s_colors(colors):
    """A suggested-action button outside the call display keeps the accent color"""
    faces = {colors["other", state][0] for state in GREEN}
    assert not faces & (set(GREEN.values()) | set(RED.values()))


def test_without_the_patch_the_buttons_have_phosh_s_general_colors(phosh, display, tmp_path):  # noqa: F811
    """The stylesheet without 0165's rules: the harness then sees no green and no red"""
    plain = tmp_path / "src" / "stylesheet"
    shutil.copytree(phosh / "src/stylesheet", plain)
    common = (plain / "common.css").read_text()
    start = common.index("/* Plinius: answering a call is green")
    end = common.index("cui-call-display button.image-button.destructive-action:active {")
    end = common.index("}\n", end) + 2
    (plain / "common.css").write_text(common[:start] + common[end:])
    colors = run_harness(phosh, plain, tmp_path, display)
    assert colors["answer", "normal"] == colors["other", "normal"]
    assert colors["hang_up", "normal"][0] not in RED.values()
