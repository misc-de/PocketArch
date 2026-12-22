# The Displays page of a phone with a port for a monitor (cc-plinius-external-display.c): two rows,
# "Phone Display" (the phone's own settings, a page GNOME's panel hands over) and "External
# Display" with the monitor, the mode (a screen of its own or mirrored) and the desktop on a screen
# of its own (Phosh, GNOME's nested shell, labwc, Sway or an X session; GNOME, labwc, Sway and
# XFCE installed through plinius-pkg when chosen). Only DP, HDMI and DVI connectors count as a monitor's.
#
# The connectors (/sys/class/drm), the X sessions (/usr/share/xsessions), gnome-shell,
# mutter-devkit, labwc and sway come from directories of the test (environment variables the copy reads instead of the paths); the settings are
# pocketarch-desktop's org.plinius.desktop with the memory backend, or a copy without the
# monitor's keys (an older pocketarch-desktop).

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import PKG
from gcc_harness import (Node, build_panel, call, click, dump, gcc_session, gcc_world, settle,  # noqa: F401
                         wait_for)

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-external-display.h"

static CcPliniusExternalDisplay *ext;

void
gcc_test_setup (GccTest *t)
{
    AdwNavigationPage *phone = adw_navigation_page_new (gtk_label_new ("Phone settings"), "Displays");

    adw_navigation_page_set_tag (phone, "display-settings");
    ext = cc_plinius_external_display_new (t->panel, phone);
    if (ext != NULL) {
        adw_preferences_page_add (t->page, cc_plinius_external_display_get_group (ext));
        g_object_set_data_full (G_OBJECT (t->panel), "ext", ext,
                                (GDestroyNotify) cc_plinius_external_display_free);
    } else {
        g_object_ref_sink (phone);
        g_object_unref (phone);
    }
}

static void
add_settings (JsonBuilder *result)
{
    g_autoptr(GSettings) settings = g_settings_new ("org.plinius.desktop");
    g_autofree char *mode = g_settings_get_string (settings, "monitor-mode");
    g_autofree char *session = g_settings_get_string (settings, "monitor-session");

    json_builder_begin_array (result);
    json_builder_add_string_value (result, mode);
    json_builder_add_string_value (result, session);
    json_builder_end_array (result);
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "made")) {
        json_builder_add_boolean_value (result, ext != NULL);
    } else if (g_str_equal (name, "settings")) {
        add_settings (result);
    } else if (g_str_equal (name, "set")) {
        g_autoptr(GSettings) settings = g_settings_new ("org.plinius.desktop");

        g_settings_set_string (settings, json_array_get_string_element (args, 0),
                               json_array_get_string_element (args, 1));
        json_builder_add_null_value (result);
    } else if (g_str_equal (name, "monitor")) {
        const char *monitor = json_array_get_null_element (args, 0) ? NULL : json_array_get_string_element (args, 0);
        const char *details = json_array_get_null_element (args, 1) ? NULL : json_array_get_string_element (args, 1);

        cc_plinius_external_display_set_monitor (ext, monitor, details);
        json_builder_add_null_value (result);
    } else if (g_str_equal (name, "free_none")) {
        cc_plinius_external_display_free (NULL);
        json_builder_add_null_value (result);
    } else if (g_str_equal (name, "has_port")) {
        json_builder_add_boolean_value (result, cc_plinius_external_display_has_port (
            json_array_get_null_element (args, 0) ? NULL : json_array_get_string_element (args, 0)));
    } else if (g_str_equal (name, "is_monitor")) {
        json_builder_add_boolean_value (result, cc_plinius_external_display_is_monitor (
            json_array_get_null_element (args, 0) ? NULL : json_array_get_string_element (args, 0)));
    } else if (g_str_equal (name, "sessions")) {
        g_autoptr(GPtrArray) sessions = cc_plinius_external_display_list_sessions (NULL);

        json_builder_add_int_value (result, sessions->len);
    } else {
        return FALSE;
    }
    return TRUE;
}
'''

PKG_TOOL = "plinius-pkg"
XFCE_PACKAGES = ["xfce4-session", "xfwm4", "xfce4-panel", "xfdesktop", "xfce4-settings", "xfconf",
                 "thunar", "tumbler", "xfce4-terminal", "xfce4-appfinder", "agata-gtk-theme"]
GNOME_PACKAGES = ["gnome-shell", "mutter-devkit"]
LABWC_PACKAGES = ["labwc", "pocketarch-wlroots0.20", "foot"]
SWAY_PACKAGES = ["sway", "pocketarch-wlroots0.20", "swaybg", "wmenu", "foot"]
LABWC_ROW = ("labwc", "Light, with windows as on a computer")
SWAY_ROW = ("Sway", "Windows side by side, used with the keyboard")
XFCE_SESSION = ("[Desktop Entry]\nVersion=1.0\nName=Xfce Session\nName[de]=Xfce-Sitzung\n"
                "Comment=Use this session to run Xfce as your desktop environment\n"
                "Exec=startxfce4\nTryExec=startxfce4\nType=Application\nDesktopNames=XFCE\n")


def schemas(base, name, monitor_keys):
    """Compiled schemas: org.plinius.desktop with or without the monitor's keys."""
    d = base / name
    d.mkdir()
    source = PKG / "pocketarch-desktop" / "org.plinius.desktop.gschema.xml"
    tree = ET.parse(source)
    if not monitor_keys:
        schema = tree.getroot().find("schema")
        for key in list(schema.findall("key")):
            if key.get("name").startswith("monitor-"):
                schema.remove(key)
    tree.write(d / source.name)
    subprocess.run(["glib-compile-schemas", "--strict", str(d)], check=True, capture_output=True)
    return d


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    out = tmp_path_factory.mktemp("external-display")
    prog = build_panel(gcc_session, out, "external", ["cc-plinius-external-display.c"], GLUE,
                       replacements={"cc-plinius-external-display.c": [
                           ('"/sys/class/drm"', 'g_getenv ("TEST_DRM_DIR")'),
                           ('"/usr/share/xsessions"', 'g_getenv ("TEST_XSESSIONS")'),
                           ('"/usr/bin/gnome-shell"', 'g_getenv ("TEST_GNOME_SHELL")'),
                           ('"/usr/lib/mutter-devkit"', 'g_getenv ("TEST_MUTTER_DEVKIT")'),
                           ('"/usr/bin/labwc"', 'g_getenv ("TEST_LABWC")'),
                           ('"/usr/bin/sway"', 'g_getenv ("TEST_SWAY")'),
                           ('"/usr/lib/plinius-software/plinius-pkg"', f'"{PKG_TOOL}"')]})
    base = out / "schemas"
    base.mkdir()
    prog.schemas = {"monitor": schemas(base, "monitor", True), "old": schemas(base, "old", False)}
    return prog


class Phone:
    """The phone's connectors and X sessions, its programs."""

    def __init__(self, world, program, port="card0-DP-1", schema="monitor"):
        self.world = world
        self.drm = world.tmp / "drm"
        self.xsessions = world.tmp / "xsessions"
        for d in (self.drm, self.xsessions):
            d.mkdir()
        for name in ("card0", "card0-DSI-1", "renderD128", "version") + ((port,) if port else ()):
            (self.drm / name).mkdir()
        self.gnome_shell = world.tmp / "gnome" / "gnome-shell"
        self.devkit = world.tmp / "gnome" / "mutter-devkit"
        self.labwc = world.tmp / "bin" / "labwc"
        self.sway = world.tmp / "bin" / "sway"
        world.extra_env.update(TEST_DRM_DIR=str(self.drm), TEST_XSESSIONS=str(self.xsessions),
                               TEST_GNOME_SHELL=str(self.gnome_shell),
                               TEST_MUTTER_DEVKIT=str(self.devkit),
                               TEST_LABWC=str(self.labwc), TEST_SWAY=str(self.sway),
                               GSETTINGS_SCHEMA_DIR=str(program.schemas[schema]))
        self.program = program

    def session(self, name, text, program=None):
        (self.xsessions / f"{name}.desktop").write_text(text)
        if program:
            self.world.fake_bin.stub(program)

    def gnome(self, shell=True, devkit=True):
        """GNOME's shell and mutter-devkit, as programs (or one of them missing)."""
        self.gnome_shell.parent.mkdir(exist_ok=True)
        for path, there in ((self.gnome_shell, shell), (self.devkit, devkit)):
            if there:
                path.write_text("#!/bin/sh\n")
                path.chmod(0o755)

    def install_program(self, path, runnable=True):
        """labwc or sway, as a program (or a file that is none)."""
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755 if runnable else 0o644)

    def pkexec(self, code=0, installs=None):
        """pkexec plinius-pkg install ...: ends with code; installs: what it brings, "xfce" (its
        session file), "gnome" (gnome-shell and mutter-devkit), "labwc" or "sway" (the program)."""
        lines = []
        if installs in ("labwc", "sway"):
            path = getattr(self, installs)
            lines.append(f"mkdir -p '{path.parent}'; printf '#!/bin/sh\\n' > '{path}'; chmod 755 '{path}'")
        if installs == "xfce":
            lines.append(f"cat > '{self.xsessions}/xfce.desktop' <<'EOF'\n{XFCE_SESSION}EOF")
            lines.append(f"ln -sf /bin/true '{self.world.fake_bin.path}/startxfce4'")
        elif installs == "gnome":
            lines.append(f"mkdir -p '{self.devkit.parent}'")
            for path in (self.gnome_shell, self.devkit):
                lines.append(f"printf '#!/bin/sh\\n' > '{path}'; chmod 755 '{path}'")
        lines.append(f"exit {code}")
        self.world.fake_bin.stub("pkexec", "\n".join(lines))

    def run(self, steps, **kw):
        return self.world.run(self.program, steps, **kw)


@pytest.fixture
def phone(gcc_world, program):
    return Phone(gcc_world, program)


def rows(screen):
    return [row for row in screen.rows() if row[0] != "Phone settings"]


def checked(screen):
    """The titles of the rows whose check is on."""
    return [n["text"] for n in screen.all() if n.get("type") == "AdwActionRow"
            and any(c.get("type") == "GtkCheckButton" and c.get("active")
                    for c in Node(n).walk())]


# ----- the two rows -----

def test_two_rows_on_a_phone_with_a_port(phone):
    r = phone.run([dump("main"), call("made")])
    assert r.value("made") is True
    assert rows(r.dump("main")) == [("Phone Display", None), ("External Display", "Not connected")]


def test_phone_display_opens_the_phone_s_settings(phone):
    r = phone.run([click(type="AdwActionRow", text="Phone Display"), settle(300), dump("phone")])
    assert r.dump("phone").has(text="Phone settings")


@pytest.mark.parametrize("port", ["card0-HDMI-A-1", "card1-DVI-I-1", "card0-DP-2"])
def test_every_kind_of_port(gcc_world, program, port):
    phone = Phone(gcc_world, program, port=port)
    assert phone.run([call("made")]).value("made") is True


def test_no_rows_without_a_port(gcc_world, program):
    """The Plinius: the page stays as GNOME's."""
    phone = Phone(gcc_world, program, port=None)
    r = phone.run([call("made"), dump("main")])
    assert r.value("made") is False and not r.dump("main").has(text="External Display")


def test_no_rows_with_an_older_desktop_package(gcc_world, program):
    phone = Phone(gcc_world, program, schema="old")
    assert phone.run([call("made")]).value("made") is False


def test_free_of_none(phone):
    phone.run([call("free_none")])


def test_only_monitor_connectors_count(phone):
    """DisplayConfig's names: the panel and a Qualcomm chip's writeback connectors are none."""
    names = ["DP-1", "HDMI-A-1", "DVI-I-1", "DSI-1", "Virtual-1", "eDP-1", "", None]
    r = phone.run([call("is_monitor", name) for name in names])
    assert r.values("is_monitor") == [True, True, True, False, False, False, False, False]


def test_has_port_without_the_directory(phone):
    r = phone.run([call("has_port", str(phone.drm / "gone")), call("has_port", None)])
    assert r.values("has_port") == [False, True]


# ----- the page of the monitor -----

def test_the_monitor_and_what_it_shows(phone):
    r = phone.run([call("monitor", "LG HDR QHD", "2560 × 1440, 60 Hz"), dump("main"),
                   click(type="AdwActionRow", text="External Display"), settle(300), dump("page"), call("settings")])
    assert ("External Display", "LG HDR QHD") in rows(r.dump("main"))
    page = r.dump("page")
    assert rows(page) == [
        ("LG HDR QHD", "2560 × 1440, 60 Hz"),
        ("Own Screen", "A desktop of its own on the monitor, the phone keeps its screen"),
        ("Mirror", "The phone's screen, turned to fit the monitor"),
        ("Phosh", "The phone's apps with a taskbar"),
        ("GNOME", "Installed when chosen"),
        ("labwc", "Installed when chosen"),
        ("Sway", "Installed when chosen"),
        ("XFCE", "Installed when chosen"),
    ]
    assert checked(page) == ["Own Screen", "Phosh"]
    assert page.has(text="Desktop", subtitle="What the monitor shows as a screen of its own")
    assert r.value("settings") == ["desktop", "phosh"]


def test_no_monitor_plugged_in(phone):
    r = phone.run([call("monitor", "LG HDR QHD", None), call("monitor", None, None),
                   click(type="AdwActionRow", text="External Display"), settle(300), dump("page")])
    assert rows(r.dump("page"))[0] == ("No Monitor Connected", "Connect a monitor to the phone's USB-C port")


def test_a_monitor_without_its_mode(phone):
    r = phone.run([call("monitor", "Projector", None), click(type="AdwActionRow", text="External Display"), settle(300),
                   dump("page")])
    assert rows(r.dump("page"))[0] == ("Projector", None)


def test_mirror_and_back(phone):
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="Mirror"), settle(),
                   call("settings", label="mirror"), dump("mirrored"),
                   click(type="AdwActionRow", text="Own Screen"), settle(), call("settings", label="own"),
                   dump("own screen")])
    assert r.value("mirror") == ["mirror", "phosh"]
    # Mirrored, the monitor shows no desktop to choose
    phosh = r.dump("mirrored").one(type="AdwActionRow", text="Phosh")
    assert phosh.get("sensitive") is False
    assert r.value("own") == ["desktop", "phosh"]
    assert r.dump("own screen").one(type="AdwActionRow", text="Phosh").get("sensitive") is not False


def test_the_rows_follow_the_settings(phone):
    phone.session("xfce", XFCE_SESSION, program="startxfce4")
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300),
                   call("set", "monitor-session", "xfce"), call("set", "monitor-mode", "mirror"),
                   settle(), dump("changed")])
    assert checked(r.dump("changed")) == ["Mirror", "Xfce Session"]


def test_a_session_that_is_gone_counts_as_phosh(phone):
    r = phone.run([call("set", "monitor-session", "plasma"), click(type="AdwActionRow", text="External Display"),
                   settle(300), dump("page")])
    assert checked(r.dump("page")) == ["Own Screen", "Phosh"]


# ----- the X sessions -----

def test_the_x_sessions_there_are(phone):
    phone.session("xfce", XFCE_SESSION, program="startxfce4")
    phone.session("mate", "[Desktop Entry]\nName=MATE\nExec=mate-session\n")
    phone.session("i3", "[Desktop Entry]\nName=i3\nExec=i3\nTryExec=i3\n")              # i3 gone
    phone.session("old", "[Desktop Entry]\nName=Old\nExec=old\nHidden=true\n")
    phone.session("empty", "[Desktop Entry]\nName=Empty\nExec= \n")
    phone.session("noexec", "[Desktop Entry]\nName=Nothing\n")
    phone.session("phosh", "[Desktop Entry]\nName=Phosh\nExec=phosh-session\n")         # the bar's desktop
    phone.session("broken", "not a desktop file [")
    phone.session("noname", "[Desktop Entry]\nExec=noname-session\n")
    (phone.xsessions / "README").write_text("not a session")
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), dump("page"), call("sessions")])
    assert rows(r.dump("page"))[3:] == [
        ("Phosh", "The phone's apps with a taskbar"),
        ("GNOME", "Installed when chosen"),
        ("labwc", "Installed when chosen"),
        ("Sway", "Installed when chosen"),
        ("MATE", None),
        ("noname", None),
        ("Xfce Session", "Use this session to run Xfce as your desktop environment"),
    ]
    assert r.value("sessions") == 3


def test_no_xsessions_directory(phone):
    shutil.rmtree(phone.xsessions)
    r = phone.run([call("sessions"), click(type="AdwActionRow", text="External Display"), settle(300), dump("page")])
    assert r.value("sessions") == 0
    assert [row[0] for row in rows(r.dump("page"))[3:]] == ["Phosh", "GNOME", "labwc", "Sway", "XFCE"]


def test_choosing_an_installed_session(phone):
    phone.session("xfce", XFCE_SESSION, program="startxfce4")
    phone.pkexec(code=99)
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="Xfce Session"), settle(),
                   call("settings", label="xfce"), click(type="AdwActionRow", text="Phosh"), settle(),
                   call("settings", label="phosh")])
    assert r.value("xfce") == ["desktop", "xfce"] and r.value("phosh") == ["desktop", "phosh"]
    assert phone.world.fake_bin.calls("pkexec") == []


# ----- installing XFCE -----

def test_xfce_is_installed_when_chosen(phone):
    phone.pkexec(installs="xfce")
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="XFCE"),
                   wait_for(text="Install XFCE?"), dump("question"), call("settings", label="asked"),
                   click(type="GtkButton", text="Install"), wait_for(text="Xfce Session", timeout=10000), settle(),
                   dump("installed"), call("settings", label="done")])
    question = r.dump("question")
    assert question.has(text="XFCE is downloaded from the package server and installed. "
                             "Then the monitor shows it, the phone keeps Phosh.")
    # Asked first: the choice stays until XFCE is there
    assert r.value("asked") == ["desktop", "phosh"]
    assert phone.world.fake_bin.calls("pkexec") == [[PKG_TOOL, "install", *XFCE_PACKAGES]]
    assert r.value("done") == ["desktop", "xfce"]
    assert checked(r.dump("installed")) == ["Own Screen", "Xfce Session"]
    assert not r.dump("installed").has(text="XFCE")


def test_xfce_not_installed_when_cancelled(phone):
    phone.pkexec()
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="XFCE"),
                   wait_for(text="Install XFCE?"), click(type="GtkButton", text="Cancel"), settle(300),
                   dump("page"), call("settings")])
    assert phone.world.fake_bin.calls("pkexec") == []
    assert r.value("settings") == ["desktop", "phosh"]
    assert checked(r.dump("page")) == ["Own Screen", "Phosh"]


def test_xfce_install_fails(phone):
    phone.pkexec(code=1)
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="XFCE"),
                   wait_for(text="Install XFCE?"), click(type="GtkButton", text="Install"),
                   wait_for(text="XFCE Not Installed", timeout=10000), dump("error"),
                   call("settings")], check=True)
    assert r.dump("error").has(text="Check the internet connection and try again.")
    assert r.value("settings") == ["desktop", "phosh"]


def test_xfce_install_with_the_pin_dialog_closed(phone):
    phone.pkexec(code=126)
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="XFCE"),
                   wait_for(text="Install XFCE?"), click(type="GtkButton", text="Install"), settle(1000),
                   dump("page"), call("settings")])
    # Nothing to say: the person closed it themselves
    assert not r.dump("page").has(text="XFCE Not Installed")
    assert ("XFCE", "Installed when chosen") in rows(r.dump("page"))
    assert r.value("settings") == ["desktop", "phosh"]


def test_xfce_install_without_pkexec(phone):
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="XFCE"),
                   wait_for(text="Install XFCE?"), click(type="GtkButton", text="Install"),
                   wait_for(text="XFCE Not Installed", timeout=10000), call("settings")])
    assert r.value("settings") == ["desktop", "phosh"]
    assert any("Cannot run plinius-pkg" in m["message"] for m in r.messages)


def test_page_goes_while_installing(phone):
    """The panel closes while plinius-pkg runs: nothing is left that answers it."""
    gate = phone.world.tmp / "gate"
    phone.world.fake_bin.stub("pkexec", f"while [ ! -e '{gate}' ]; do sleep 0.05; done")
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="XFCE"),
                   wait_for(text="Install XFCE?"), click(type="GtkButton", text="Install"),
                   wait_for(text="Installing…"), dump("busy")])
    gate.touch()
    busy = r.dump("busy")
    assert busy.one(type="AdwActionRow", text="XFCE").get("subtitle") == "Installing…"
    assert busy.has(type="AdwSpinner")


# ----- GNOME -----

def test_gnome_installed_is_chosen_at_once(phone):
    phone.gnome()
    phone.pkexec(code=99)
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), dump("page"),
                   click(type="AdwActionRow", text="GNOME"), settle(), call("settings"), dump("chosen")])
    assert ("GNOME", "Activities overview and dash, as on a computer") in rows(r.dump("page"))
    assert r.value("settings") == ["desktop", "gnome"]
    assert checked(r.dump("chosen")) == ["Own Screen", "GNOME"]
    assert phone.world.fake_bin.calls("pkexec") == []


@pytest.mark.parametrize("shell, devkit", [(True, False), (False, True)])
def test_gnome_needs_its_shell_and_mutter_devkit(phone, shell, devkit):
    phone.gnome(shell=shell, devkit=devkit)
    r = phone.run([call("set", "monitor-session", "gnome"), click(type="AdwActionRow", text="External Display"),
                   settle(300), dump("page")])
    assert ("GNOME", "Installed when chosen") in rows(r.dump("page"))
    # Not there: the monitor shows Phosh's desktop, as plinius-desktop-session does
    assert checked(r.dump("page")) == ["Own Screen", "Phosh"]


def test_gnome_is_installed_when_chosen(phone):
    phone.pkexec(installs="gnome")
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="GNOME"),
                   wait_for(text="Install GNOME?"), dump("question"), call("settings", label="asked"),
                   click(type="GtkButton", text="Install"),
                   wait_for(subtitle="Activities overview and dash, as on a computer", timeout=10000), settle(),
                   dump("installed"), call("settings", label="done")])
    assert r.dump("question").has(text="GNOME is downloaded from the package server and installed. "
                                        "Then the monitor shows it, the phone keeps Phosh.")
    assert r.value("asked") == ["desktop", "phosh"]
    assert phone.world.fake_bin.calls("pkexec") == [[PKG_TOOL, "install", *GNOME_PACKAGES]]
    assert r.value("done") == ["desktop", "gnome"]
    assert checked(r.dump("installed")) == ["Own Screen", "GNOME"]


def test_gnome_install_fails(phone):
    phone.pkexec(code=1)
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), click(type="AdwActionRow", text="GNOME"),
                   wait_for(text="Install GNOME?"), click(type="GtkButton", text="Install"),
                   wait_for(text="GNOME Not Installed", timeout=10000), call("settings")], check=True)
    assert r.value("settings") == ["desktop", "phosh"]


def test_an_x_session_named_gnome_is_not_listed_twice(phone):
    phone.gnome()
    phone.session("gnome", "[Desktop Entry]\nName=GNOME on Xorg\nExec=gnome-session\n")
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), dump("page")])
    assert [row[0] for row in rows(r.dump("page"))[3:]] == ["Phosh", "GNOME", "labwc", "Sway", "XFCE"]


# ----- labwc and Sway -----

def test_labwc_and_sway_installed_are_chosen_at_once(phone):
    phone.install_program(phone.labwc)
    phone.install_program(phone.sway)
    phone.pkexec(code=99)
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), dump("page"),
                   click(type="AdwActionRow", text="labwc"), settle(), call("settings", label="labwc"),
                   click(type="AdwActionRow", text="Sway"), settle(), call("settings", label="sway"),
                   dump("chosen")])
    assert [row for row in rows(r.dump("page")) if row[0] in ("labwc", "Sway")] == [LABWC_ROW, SWAY_ROW]
    assert r.value("labwc") == ["desktop", "labwc"] and r.value("sway") == ["desktop", "sway"]
    assert checked(r.dump("chosen")) == ["Own Screen", "Sway"]
    assert phone.world.fake_bin.calls("pkexec") == []


def test_sway_that_is_no_program_is_installed_when_chosen(phone):
    phone.install_program(phone.sway, runnable=False)
    r = phone.run([call("set", "monitor-session", "sway"), click(type="AdwActionRow", text="External Display"),
                   settle(300), dump("page")])
    assert ("Sway", "Installed when chosen") in rows(r.dump("page"))
    assert checked(r.dump("page")) == ["Own Screen", "Phosh"]


@pytest.mark.parametrize("name, title, packages, row", [
    ("labwc", "labwc", LABWC_PACKAGES, LABWC_ROW),
    ("sway", "Sway", SWAY_PACKAGES, SWAY_ROW),
])
def test_labwc_and_sway_are_installed_when_chosen(phone, name, title, packages, row):
    phone.pkexec(installs=name)
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300),
                   click(type="AdwActionRow", text=title), wait_for(text=f"Install {title}?"), dump("question"),
                   call("settings", label="asked"), click(type="GtkButton", text="Install"),
                   wait_for(subtitle=row[1], timeout=10000), settle(), dump("installed"),
                   call("settings", label="done")])
    assert r.dump("question").has(text=f"{title} is downloaded from the package server and installed. "
                                        "Then the monitor shows it, the phone keeps Phosh.")
    assert r.value("asked") == ["desktop", "phosh"]
    assert phone.world.fake_bin.calls("pkexec") == [[PKG_TOOL, "install", *packages]]
    assert r.value("done") == ["desktop", name]
    assert row in rows(r.dump("installed"))
    assert checked(r.dump("installed")) == ["Own Screen", title]


def test_x_sessions_named_labwc_or_sway_are_not_listed_twice(phone):
    phone.session("labwc", "[Desktop Entry]\nName=labwc (X)\nExec=labwc\n")
    phone.session("sway", "[Desktop Entry]\nName=Sway (X)\nExec=sway\n")
    r = phone.run([click(type="AdwActionRow", text="External Display"), settle(300), dump("page")])
    assert [row[0] for row in rows(r.dump("page"))[3:]] == ["Phosh", "GNOME", "labwc", "Sway", "XFCE"]
