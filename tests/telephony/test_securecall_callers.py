# Who may call pocketarch-securecall (callers.cpp as built): GNOME Calls by its AppArmor label, only
# in enforce mode (otherwise by its program file, for hanging up alone), GNOME Settings by its
# program file. The label itself cannot be had in a test; what the bus daemon tells of a connection
# and /proc of its process can.

import os
import re
import subprocess
from pathlib import Path

import pytest

from app_bus import Bus
from conftest import PKG, compile_c

HERE = Path(__file__).parent
SRC = PKG / "pocketarch-securecall"
SETTINGS = "/usr/bin/gnome-control-center"


def build(d, *flags):
    return compile_c(d / "callers", [HERE / "c" / "securecall_callers_harness.cpp", SRC / "callers.cpp"],
                     cc="c++", flags=["-std=c++20", "-Wextra", f"-I{SRC}", "-fsanitize=address,undefined",
                                      "-fno-sanitize-recover=undefined", *flags], pkgs=["gio-2.0"])


def run(program, *args, address=None):
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=30,
                       env={"PATH": "/usr/bin:/bin", "ASAN_OPTIONS": "detect_leaks=0",
                            **({"DBUS_SESSION_BUS_ADDRESS": address} if address else {})})
    assert r.returncode == 0 and r.stderr == "", r.stderr
    return r.stdout.split("\n")[:-1]


@pytest.fixture(scope="module")
def callers(tmp_path_factory):
    return build(tmp_path_factory.mktemp("securecall-callers"))


@pytest.mark.parametrize("label,program,who", [
    ("plinius.calls (enforce)", "/usr/bin/gnome-calls", "phone"),
    # A profile that only logs keeps no foreign code out of the program: known by its file alone
    ("plinius.calls (complain)", "/usr/bin/gnome-calls", "phone-by-file"),
    ("plinius.calls", "/usr/bin/gnome-calls", "phone-by-file"),
    ("plinius.calls-other (enforce)", "/usr/bin/gnome-calls", "phone-by-file"),
    ("plinius.chatty (enforce)", "/usr/bin/chatty", "other"),
    ("unconfined", "/usr/bin/gnome-calls", "phone-by-file"),
    ("-", "/usr/bin/gnome-calls", "phone-by-file"),
    ("unconfined", "/usr/bin/gnome-calls (deleted)", "phone-by-file"),
    ("unconfined", "/home/user/usr/bin/gnome-calls", "other"),
    ("unconfined", SETTINGS, "settings"),
    ("-", SETTINGS, "settings"),
    # Updated while it runs: Settings installs updates itself
    ("unconfined", SETTINGS + " (deleted)", "settings"),
    ("unconfined", "/home/user" + SETTINGS, "other"),
    ("unconfined", "/usr/bin/python3", "other"),
    ("-", "-", "other"),
])
def test_label_and_program(callers, label, program, who):
    assert run(callers, "judge", label, program) == [who]


def test_the_process_behind_a_bus_name(callers, tmp_path):
    bus = Bus(tmp_path)
    try:
        name = bus.conn.get_unique_name()
        assert run(callers, "ask", name, address=bus.address) == ["other"]
        # The same connection where the program file is this test's own
        mine = build(tmp_path, f'-DSETTINGS_PROGRAM="{os.readlink("/proc/self/exe")}"')
        assert run(mine, "ask", name, address=bus.address) == ["settings"]
        # Gone meanwhile: nobody
        assert run(mine, "ask", ":1.999", address=bus.address) == ["other"]
    finally:
        bus.stop()


def test_the_names_are_those_of_the_phone():
    source = (SRC / "callers.cpp").read_text()
    label = re.search(r'label == "([\w.]+) \(enforce\)"', source).group(1)
    profile = (PKG / "pocketarch-apparmor" / label).read_text()
    head = re.search(rf"^profile {re.escape(label)} (\S+) flags=\((.*?)\)", profile, re.M)
    assert head.group(1) == "/usr/bin/gnome-calls" and "complain" not in head.group(2)
    # As plinius-appaccessd knows Settings
    changers = re.search(r"changers\[\] = \{ \"(.*?)\"",
                         (PKG / "pocketarch-appaccess" / "plinius-appaccessd.c").read_text()).group(1)
    assert f'#define PHONE_PROGRAM "{head.group(1)}"' in source
    assert changers == SETTINGS and f'#define SETTINGS_PROGRAM "{SETTINGS}"' in source
