# pocketarch-phosh 0178: the shell's own session is the phone's local one, never a login over SSH.
# Phosh runs in a user unit and took logind's display session; after a restart of greetd with an
# SSH login open (PhoneBridge) that was the SSH session, since a session that starts as a tty does
# not take the display from an older tty session. The polkit agent was then registered for the SSH
# session, pkexec from Settings found no agent and "Update Now" did nothing; the screen saver locked
# that session as well.
#
# c/phosh_session_pick_harness.c runs the block "Plinius session pick:" of the prepared util.c
# with logind played by the harness (the sd-login functions answer from its arguments).

import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

C = Path(__file__).parent / "c"
PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0178-shell-*.patch"))

# Yesterday's phone: the SSH login of PhoneBridge is the display, the new greetd session still a
# tty, the user's manager without a seat
SSH = "7:1:-:active:tty:1"
GREETD = "14:0:seat0:active:tty:1"
MANAGER = "2:0:-:active:unspecified:1"


@pytest.fixture(scope="module")
def src(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-session-pick")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh" / "src"


@pytest.fixture(scope="module")
def harness(src, tmp_path_factory):
    util = (src / "util.c").read_text()
    d = tmp_path_factory.mktemp("session-pick")
    first = util.index("/* Plinius session pick:")
    (d / "block.c").write_text(util[first:util.index("/* Plinius session pick end */")])
    return compile_c(d / "harness", [C / "phosh_session_pick_harness.c"],
                     flags=[f'-DSESSION_PICK_SOURCE="{d / "block.c"}"'], pkgs=["glib-2.0"])


def pick(harness, *args):
    r = subprocess.run([str(harness), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    return lines[-1], [line[len("message "):] for line in lines if line.startswith("message ")]


def test_pkgbuild_applies_the_patch_after_the_aod_clock():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0177") + 1] == "0178"
    assert PATCH.name in pkgbuild


def test_after_a_greetd_restart_with_an_ssh_login_the_phone_s_session(harness):
    got, messages = pick(harness, "display", "7", SSH, GREETD, MANAGER)
    assert got == "session 14"
    assert messages == ["Session 14 instead of logind's display session 7"]


def test_logind_s_pick_when_it_is_the_phone_s_session(harness):
    assert pick(harness, "display", "14", SSH, "14:0:seat0:active:wayland:1") == ("session 14", [])


def test_a_shell_inside_a_session_takes_that_one(harness):
    # Started from the session itself (not in a user unit), as upstream
    assert pick(harness, "pid", "3", "display", "7", SSH)[0] == "session 3"


def test_a_local_session_without_a_seat_is_not_the_phone_s(harness):
    got, _ = pick(harness, "display", "8", "8:0:-:active:tty:1", GREETD)
    assert got == "session 14"


def test_graphical_before_a_text_login_then_the_active_one(harness):
    tty, wayland_bg, wayland = "20:0:seat0:active:tty:1", "21:0:seat0:online:wayland:0", \
        "22:0:seat0:active:wayland:1"
    assert pick(harness, "display", "7", SSH, tty, wayland_bg)[0] == "session 21"
    assert pick(harness, "display", "7", SSH, tty, wayland_bg, wayland)[0] == "session 22"
    assert pick(harness, "display", "7", SSH, "23:0:seat0:online:tty:0", tty)[0] == "session 20"


def test_a_closing_session_is_left_out(harness):
    got, _ = pick(harness, "display", "7", SSH, "30:0:seat0:closing:wayland:1",
                  "31:0:seat0:online:tty:0")
    assert got == "session 31"


def test_without_a_local_session_logind_s_pick_stays(harness):
    assert pick(harness, "display", "7", SSH) == ("session 7", [])
    # sd-login fails for a session: it is not taken as the phone's
    assert pick(harness, "display", "7", "7:!:-:active:tty:1", "40:0:!:active:wayland:1") == \
        ("session 7", [])


def test_no_session_at_all(harness):
    assert pick(harness) == ("none", [])
    # A local session without logind's pick
    assert pick(harness, GREETD) == ("session 14", ["Session 14 instead of logind's display "
                                                    "session (none)"])


def test_the_polkit_agent_registers_for_the_same_session_as_the_screen_saver(src):
    agent = (src / "polkit-auth-agent.c").read_text()
    body = agent[agent.index("agent_register_thread (GTask"):]
    body = body[:body.index("\n}\n")]
    assert "phosh_find_systemd_session (&session_id)" in body
    assert "polkit_unix_session_new (session_id)" in body
    # Without a session of logind as before: polkit asks for the process' session
    assert "polkit_unix_session_new_for_process_sync (getpid ()" in body
    # tools/phone-check.py reads this line
    assert '"Authentication agent registered for session %s"' in body
    saver = (src / "screen-saver-manager.c").read_text()
    assert "phosh_find_systemd_session (&session_id)" in saver
