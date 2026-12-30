# The screen of a call in GNOME Calls (pocketarch-gnome-calls 0013) and on the lock screen
# (pocketarch-phosh 0191): the contact's picture large at the top, the name below it, how the call
# goes halfway between the number and the buttons, hanging up at the bottom edge. Nothing moves
# when a call is answered, and with less room the gaps and the picture shrink before anything
# leaves the screen. Declining is red, the line on the encryption green or red.
#
# c/call_screen_harness.c shows libcall-ui's call display of the prepared trees with a call of its
# own: GTK 4 for Calls, GTK 3 for Phosh, without a screen (broadwayd).
#
# Also the way of the picture from Calls to the lock screen (0014, 0192): the path in ImagePath,
# taken by Phosh whenever it comes.

import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

import call_screen
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

CALLS = PKG / "pocketarch-gnome-calls"
PHOSH = PKG / "pocketarch-phosh"

GREEN, RED, ORANGE = "57e389", "ff5c50", "ff9a3c"
LIGHT_GREEN, LIGHT_RED, LIGHT_ORANGE = "1b7f4b", "c01c28", "a34800"
PARTS = ("picture", "contact", "status", "controls", "hang_up")
STATES = "incoming,active,calling,held"

RESOURCES = """<?xml version="1.0" encoding="UTF-8"?>
<gresources>
  <gresource prefix="/mobi/phosh">
    <file>stylesheet/common.css</file>
    <file>stylesheet/adwaita-dark.css</file>
    <file>stylesheet/adwaita-hc-light.css</file>
  </gresource>
</gresources>
"""


def prepare(name, tmp_path_factory):
    work = tmp_path_factory.mktemp(name)
    try:
        r = run_prepare(name, work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src"


@pytest.fixture(scope="module")
def calls_src(tmp_path_factory):
    return prepare("pocketarch-gnome-calls", tmp_path_factory)


@pytest.fixture(scope="module")
def phosh_src(tmp_path_factory):
    return prepare("pocketarch-phosh", tmp_path_factory)


class Screen:
    """The harness for one of the two programs, with a display of its own"""

    def __init__(self, gtk, program, css, env):
        self.gtk, self.program, self.css, self.env = gtk, program, css, env

    def show(self, states="active", height=965, scheme="dark", encryption="plain", css=None):
        """[{part: (x, y, width, height, mapped), "colors": {}, "texts": {}, "classes": set()}]"""
        r = subprocess.run([str(self.program), states, str(height), scheme, encryption],
                           capture_output=True, text=True, timeout=60,
                           env=dict(self.env, CALL_CSS=css or self.css))
        if r.returncode == 77:
            pytest.skip("the harness found no display")
        assert r.returncode == 0, r.stdout + r.stderr
        # GDK 3's offscreen windows ask X11 for things broadway does not have
        noise = [line for line in r.stderr.splitlines() if re.search("CRITICAL|WARNING", line)
                 and not re.search("gdk_x11_window_get_xid|gdk_window_get_origin|"
                                   "gdk_frame_timings_submitted", line)]
        assert not noise, r.stderr
        result = []
        for line in r.stdout.splitlines():
            kind, *rest = line.split(" ")
            if kind == "state":
                result.append({"state": rest[0], "colors": {}, "texts": {}, "classes": set()})
            elif kind == "color":
                result[-1]["colors"][rest[0]] = rest[1]
            elif kind == "text":
                result[-1]["texts"][rest[0]] = " ".join(rest[1:])
            elif kind == "class":
                result[-1]["classes"].add(rest[1])
            else:
                result[-1][kind] = tuple(int(n) for n in rest)
        return result


@pytest.fixture(scope="module", params=[4, 3], ids=["calls", "lockscreen"])
def screen(request, tmp_path_factory):
    gtk = request.param
    src = request.getfixturevalue("calls_src" if gtk == 4 else "phosh_src")
    tool = shutil.which("gtk4-broadwayd" if gtk == 4 else "broadwayd")
    if tool is None:
        pytest.skip("no broadwayd on the host")
    out = tmp_path_factory.mktemp("call-screen")
    if gtk == 4:
        css, extra = str(src / "calls/src/style.css"), ()
    else:
        css, extra = "/mobi/phosh/stylesheet/adwaita-dark.css", (out / "phosh-css.c",)
        (out / "phosh.gresource.xml").write_text(RESOURCES)
        if shutil.which("glib-compile-resources") is None:
            pytest.skip("no glib-compile-resources on the host")
        subprocess.run(["glib-compile-resources", "--generate-source", "--target",
                        str(out / "phosh-css.c"), "--sourcedir", str(src / "phosh/src"),
                        str(out / "phosh.gresource.xml")], check=True)
    program = call_screen.build(compile_c, src / "libcall-ui", out, gtk, extra)
    if program is None:
        pytest.skip("no glib-compile-resources on the host")

    # Unix socket paths are short: a directory of our own in /tmp
    run = Path(tempfile.mkdtemp(prefix="call-screen-", dir="/tmp"))
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(run),
           "XDG_RUNTIME_DIR": str(run), "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":5",
           "GTK_A11Y": "none", "NO_AT_BRIDGE": "1", "GSETTINGS_BACKEND": "memory",
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/no-session-bus",
           "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={run}/no-system-bus", "LC_ALL": "C.UTF-8"}
    for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP"):
        if name in os.environ:
            env[name] = os.environ[name]
    socket = ["--unixsocket"] if gtk == 4 else ["-u"]
    daemon = subprocess.Popen([tool, *socket, str(run / "http"), ":5"], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (run / "http").exists():
            if daemon.poll() is not None or time.monotonic() > deadline:
                pytest.skip("broadwayd did not start")
            time.sleep(0.01)
        yield Screen(gtk, program, css, env)
    finally:
        daemon.terminate()
        try:
            daemon.wait(5)
        except subprocess.TimeoutExpired:
            daemon.kill()
        shutil.rmtree(run, ignore_errors=True)


@pytest.fixture(scope="module")
def states(screen):
    return {s["state"]: s for s in screen.show(STATES)}


def top(part):
    return part[1]


def bottom(part):
    return part[1] + part[3]


# ---- the layout ----

def test_the_picture_is_large_and_above_the_name(states):
    s = states["active"]
    x, y, width, height, mapped = s["picture"]
    assert (width, height, mapped) == (240, 240, 1)
    assert y == 36, "at the top of the page"
    assert abs((x + width / 2) - s["page"][2] / 2) <= 1, "in the middle"
    order = [s[p] for p in PARTS]
    for above, below in zip(order, order[1:]):
        assert bottom(above) < top(below)


def test_how_the_call_goes_is_halfway_between_the_number_and_the_buttons(states):
    s = states["active"]
    above = top(s["status"]) - bottom(s["contact"])
    below = top(s["controls"]) - bottom(s["status"])
    assert abs(above - below) <= 1
    assert above > 24, "more than the smallest gap: the page has room"


def test_hanging_up_sits_at_the_bottom_edge(states):
    s = states["active"]
    assert s["page"][3] - bottom(s["hang_up"]) == 48
    assert top(s["hang_up"]) - bottom(s["controls"]) > 48, "clear of the other buttons"


def test_nothing_moves_from_one_state_to_the_next(states):
    for part in ("picture", "name", "contact", "status", "controls", "general", "gsm"):
        assert len({s[part][:4] for s in states.values()}) == 1, part
    assert len({s["hang_up"][1] for s in states.values()}) == 1


def test_only_the_buttons_of_the_state_are_there(states):
    """The others keep their room, but cannot be seen, tapped or reached with the keyboard"""
    shown = {name: (s["general"][4], s["gsm"][4]) for name, s in states.items()}
    assert shown == {"incoming": (0, 0), "calling": (1, 0), "active": (1, 1), "held": (1, 1)}


def test_with_less_room_the_picture_shrinks_and_hanging_up_stays(screen):
    sizes = []
    for height in (965, 760, 700, 640):
        s = screen.show(height=height)[0]
        sizes.append(s["picture"][3])
        assert s["picture"][2] == s["picture"][3], "round"
        assert bottom(s["hang_up"]) + 12 <= s["page"][3]
        order = [s[p] for p in PARTS]
        for above, below in zip(order, order[1:]):
            assert top(below) - bottom(above) >= 12
    assert sizes[0] == 240 and sizes == sorted(sizes, reverse=True)
    assert 80 <= sizes[-1] < 240


def test_with_no_room_at_all_the_page_asks_for_what_it_needs(screen):
    s = screen.show(height=100)[0]
    assert 80 <= s["picture"][3] < 120
    assert bottom(s["hang_up"]) + 12 <= s["page"][3]


# ---- the colors ----

def test_declining_is_red_as_hanging_up(states):
    for name, s in states.items():
        assert "destructive-action" in s["classes"], name


@pytest.mark.parametrize("encryption,text,color", [
    ("plain", "This call is not encrypted", RED),
    ("encrypted", "This call is encrypted", GREEN)])
def test_the_line_on_the_encryption_is_green_or_red(screen, encryption, text, color):
    s = screen.show(encryption=encryption)[0]
    assert s["texts"]["encryption"] == text
    assert s["colors"]["encryption"] == color


def test_an_offer_and_a_changed_key_are_said_under_a_call_that_is_not_encrypted(screen):
    if screen.gtk == 3:
        pytest.skip("the lock screen has no line on the key")
    s = screen.show("incoming", encryption="offered")[0]
    assert s["texts"]["key"] == "Encryption offered – answering accepts it"
    assert (s["texts"]["encryption"], s["colors"]["encryption"]) == ("This call is not encrypted", RED)
    s = screen.show(encryption="changed")[0]
    assert s["texts"]["key"] == "The other phone's key changed – tap Encrypt to check it"
    assert (s["texts"]["encryption"], s["colors"]["encryption"]) == ("This call is not encrypted", RED)
    assert s["colors"]["key"] not in (RED, GREEN, ORANGE, "ffffff")  # the warning color, yellow


def test_the_line_on_the_key_is_orange_until_it_is_verified(screen):
    if screen.gtk == 3:
        pytest.skip("the lock screen has no line on the key")
    for scheme, orange, green in (("dark", ORANGE, GREEN), ("light", LIGHT_ORANGE, LIGHT_GREEN)):
        s = screen.show(encryption="encrypted", scheme=scheme)[0]
        assert (s["texts"]["key"], s["colors"]["key"]) == ("Key not verified", orange)
        s = screen.show(encryption="verified", scheme=scheme)[0]
        assert (s["texts"]["key"], s["colors"]["key"]) == ("Key verified", green)


def contrast(a, b):
    def light(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        r, g, b = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_a_light_background_gets_darker_colors(screen):
    css = None if screen.gtk == 4 else "/mobi/phosh/stylesheet/adwaita-hc-light.css"
    for encryption, color in (("plain", LIGHT_RED), ("encrypted", LIGHT_GREEN)):
        s = screen.show(encryption=encryption, scheme="light", css=css)[0]
        assert s["colors"]["encryption"] == color


def test_the_colors_can_be_read():
    for color in (GREEN, RED, ORANGE):
        assert contrast(color, "222226") >= 4.5, color
    for color in (LIGHT_GREEN, LIGHT_RED, LIGHT_ORANGE):
        assert contrast(color, "fafafb") >= 4.5, color


def test_the_line_on_the_encryption_has_no_lock(calls_src, phosh_src):
    for src in (calls_src, phosh_src):
        ui = (src / "libcall-ui/src/cui-encryption-indicator.ui").read_text()
        assert "GtkImage" not in ui and ui.count('class="GtkLabel"') == 2


# ---- the packages, and the picture's way to the lock screen ----

def test_the_pkgbuilds_patch_the_libcall_ui_each_builds():
    for package, tree, number in ((CALLS, "libcall-ui", "0013"),
                                  (PHOSH, "phosh/subprojects/libcall-ui", "0191")):
        patch = next(package.glob(f"{number}-call-display-*.patch"))
        assert f'patch -d {tree} -Np1 -i "$srcdir/{patch.name}"' in \
            (package / "PKGBUILD").read_text()


def test_both_lay_the_column_out_the_same_way(calls_src, phosh_src):
    def lengths(src):
        text = (src / "libcall-ui/src/cui-call-box.c").read_text()
        return text[text.index("static const struct"):text.index("struct _CuiCallBox")], \
            text[text.index("static void\nshare_room"):].split("\n}\n")[0]
    assert lengths(calls_src) == lengths(phosh_src)


TRANSFORM = r"""
#include <gio/gio.h>
#include <stdio.h>

typedef GObject CallsUiCallData;
#define CALLS_UI_CALL_DATA(x) (x)
static const char *path;
static char *calls_ui_call_data_dup_avatar_path (CallsUiCallData *call) { return g_strdup (path); }

@FUNCTION@

static gboolean show (GBinding *binding, const GValue *from, GValue *to, gpointer data)
{
  gboolean ok = avatar_transform_to_image_path (binding, from, to, data);

  printf ("%d[%s]", ok, g_value_get_string (to));
  return FALSE;
}

int main (int argc, char **argv)
{
  GSimpleAction *from = g_simple_action_new ("a", NULL);
  GApplication *to = g_application_new (NULL, 0);

  path = argc > 1 ? argv[1] : NULL;
  /* Any objects will do: the avatar's value is not looked at, it has no path */
  g_object_bind_property_full (from, "enabled", to, "resource-base-path", G_BINDING_SYNC_CREATE,
                               show, NULL, NULL, NULL);
  return 0;
}
"""


def test_calls_hands_out_the_path_of_the_picture(calls_src, tmp_path):
    text = (calls_src / "calls/src/calls-dbus-manager.c").read_text()
    start = text.index("static gboolean\navatar_transform_to_image_path (")
    body = text[start:text.index("\n}\n", start) + 3]
    assert "avatar_loadable_icon_transform" not in text
    (tmp_path / "t.c").write_text(TRANSFORM.replace("@FUNCTION@", body))
    program = compile_c(tmp_path / "t", [tmp_path / "t.c"], pkgs=["gio-2.0"])
    for args, expected in ((["/var/lib/pictures/a.jpg"], "1[/var/lib/pictures/a.jpg]"), ([], "1[]")):
        r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=20)
        assert (r.returncode, r.stdout, r.stderr) == (0, expected, "")


def test_phosh_takes_the_picture_whenever_it_comes(phosh_src):
    text = (phosh_src / "phosh/src/call.c").read_text()
    assert '"swapped-signal::notify::image-path", G_CALLBACK (on_image_path_changed), self' in text
    constructed = text[text.index("static void\nphosh_call_constructed ("):]
    assert "on_image_path_changed (self);" in constructed[:constructed.index("\n}\n")]
    changed = text[text.index("static void\non_image_path_changed ("):]
    changed = changed[:changed.index("\n}\n")]
    # The display follows avatar-icon: gone with an empty path, told in either case
    assert changed.index("g_clear_object (&self->avatar_icon);") < \
        changed.index("gm_str_is_null_or_empty (path)") < \
        changed.index("props[PROP_AVATAR_ICON]")


def test_the_call_has_the_page_of_the_lock_screen_below_the_back_button(phosh_src):
    """Centered on the page it would leave as much free below as the back button takes above"""
    ui = ET.parse(phosh_src / "phosh/src/ui/lockscreen.ui").getroot()
    page = next(o for o in ui.iter("object") if o.get("id") == "box_call_display")
    children = page.findall("child")
    assert [c.find("object").get("class") for c in children] == ["GtkButton", "CuiCallDisplay"]
    assert children[1].get("type") is None
