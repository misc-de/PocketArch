# The PIN on a text console: /etc/pam.d/login after pocketarch-pinguard's install script, run by
# the real libpam with the built pam_plinius_pinguard.so and a fake daemon. What login includes
# after it (pam_faillock and pam_unix on the phone) is pam_permit here: a try that got there
# without pinguard would be let in.

import os
import shlex
import subprocess

import pytest

from conftest import PKG, compile_c
from dsec_helpers import CDIR, FakeUnixServer

PINGUARD = PKG / "pocketarch-pinguard"
# As util-linux ships it
LOGIN = """#%PAM-1.0

auth       requisite    pam_nologin.so
auth       include      system-local-login
account    include      system-local-login
session    include      system-local-login
password   include      system-local-login
"""


@pytest.fixture(scope="module")
def programs(tmp_path_factory):
    d = tmp_path_factory.mktemp("pam-login")
    module = compile_c(d / "pam_plinius_pinguard.so", [PINGUARD / "pam_plinius_pinguard.c"],
                       flags=["-fPIC", "-shared", "-lpam"])
    return module, compile_c(d / "login", [CDIR / "dsec_pam_stack_harness.c"], flags=["-lpam"])


@pytest.fixture
def console(programs, tmp_path):
    module, harness = programs
    pam = tmp_path / "pam.d"
    pam.mkdir()
    (pam / "login").write_text(LOGIN)
    (pam / "system-local-login").write_text(
        "auth required pam_permit.so\naccount required pam_permit.so\n"
        "password required pam_permit.so\nsession required pam_permit.so\n")
    script = tmp_path / "pocketarch-pinguard.install"
    script.write_text((PINGUARD / "pocketarch-pinguard.install").read_text().replace(
        "/etc/pam.d/", f"{pam}/").replace("/etc/plinius-pinguard/", f"{tmp_path}/marker/"))
    subprocess.run(["bash", "-c", f". {shlex.quote(str(script))}; post_upgrade 0.6-7 0.6-6"],
                   check=True, capture_output=True, env={"PATH": "/usr/bin:/bin"})
    # The module of the package and the test's socket and nologin file in place of the phone's
    sock, nologin = tmp_path / "s", tmp_path / "nologin"
    text = (pam / "login").read_text()
    (pam / "login").write_text(text.replace(
        "pam_plinius_pinguard.so", f"{module} socket={sock}").replace(
        "pam_nologin.so", f"pam_nologin.so file={nologin}"))
    user = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()

    def login(pin):
        r = subprocess.run([str(harness), str(pam), "login", user, pin], capture_output=True,
                           text=True, timeout=30, env={**os.environ, "LC_ALL": "C.UTF-8"})
        assert r.returncode == 0, r.stderr
        *messages, rc = r.stdout.splitlines()
        return rc.removeprefix("rc "), [m.removeprefix("msg ") for m in messages]
    return login, sock, nologin, user


def test_a_wrong_pin_counts_and_ends_there(console):
    login, sock, _nologin, user = console
    with FakeUnixServer(sock, ["FAIL 6 30", "WAIT 30"]) as daemon:
        assert login("0000") == ("AUTH_ERR", ["Wrong PIN. Next try in 30 seconds."])
        assert login("1234") == ("MAXTRIES", ["Too many wrong PINs. Next try in 30 seconds."])
    # Asked as a try at the phone: the count is the lock screen's
    assert daemon.requests == [f"{user}\0{pin}\0".encode() for pin in ("0000", "1234")]


def test_the_right_pin_logs_in(console):
    login, sock, _nologin, _user = console
    with FakeUnixServer(sock, ["OK"]):
        assert login("1234") == ("SUCCESS", [])


def test_without_the_daemon_the_console_still_works(console):
    login, _sock, _nologin, _user = console
    assert login("1234") == ("SUCCESS", [])  # what login includes decides, as before


def test_nologin_is_still_asked_first(console):
    login, sock, nologin, user = console
    nologin.write_text("Down for maintenance")
    if user == "root":
        pytest.skip("pam_nologin lets root in")
    with FakeUnixServer(sock, ["OK"]) as daemon:
        rc, messages = login("1234")
    assert rc == "AUTH_ERR" and messages == ["Down for maintenance"]
    assert daemon.requests == []
