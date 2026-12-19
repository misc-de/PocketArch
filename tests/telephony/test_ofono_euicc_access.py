# ofono-sailfish 0001: only root and the LPA's system user (plinius-esim, package lpac) may use the
# eUICC channels. The bus cannot decide that: the at_console rule of ofono.conf lets every local
# user reach org.ofono, so oFono asks the bus who the caller is. The check comes from the patch and
# runs in a harness (tests/telephony/c/ofono_euicc_access_harness.c) with stand-ins for the bus's
# answer and the user database.

import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

HERE = Path(__file__).parent
PATCH = PKG / "ofono-sailfish/0001-ofono-Add-logical-channels-to-the-eUICC-s-ISD-R.patch"
SIM_EUICC = "ofono/src/sim-euicc.c"
LPA_UID = "961"


def new_file(patch, path):
    # A file the patch creates: every line of its hunk is an added one
    text = patch.read_text().split("\n-- \n")[0]
    part = text.split(f"diff --git a/{path} b/{path}\n", 1)[1].split("\ndiff --git ", 1)[0]
    assert "new file mode" in part.split("@@", 1)[0]
    body = part.split("\n@@", 1)[1].split("\n", 1)[1]
    return "".join(l[1:] + "\n" for l in body.splitlines())


def function(source, head):
    start = source.index(head)
    return source[start:source.index("\n}\n", start) + 3]


@pytest.fixture(scope="module")
def source():
    return new_file(PATCH, SIM_EUICC)


@pytest.fixture(scope="module")
def harness(source, tmp_path_factory):
    d = tmp_path_factory.mktemp("ofono-euicc")
    lpa_user = re.search(r'^#define EUICC_LPA_USER .*$', source, re.M).group(0)
    (d / "euicc_access_code.c").write_text(
        lpa_user + "\n" + function(source, "static gboolean caller_is_lpa(DBusMessage *msg)"))
    return compile_c(d / "harness", [HERE / "c" / "ofono_euicc_access_harness.c"],
                     flags=[f"-I{d}"], pkgs=["glib-2.0", "dbus-1"])


def ask(harness, sender, uid, lpa_uid=LPA_UID):
    r = subprocess.run([str(harness), sender, str(uid), lpa_uid], capture_output=True,
                       text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_root_is_allowed_without_looking_up_users(harness):
    assert ask(harness, ":1.4", 0) == ["bus asked for :1.4", "allowed"]


def test_the_lpa_user_is_allowed(harness):
    assert ask(harness, ":1.9", LPA_UID) == [
        "bus asked for :1.9", "user looked up: plinius-esim", "allowed"]


@pytest.mark.parametrize("uid", [32011, 1001, 65534])
def test_everyone_else_is_denied(harness, uid):
    # The phone's user, Android's radio user, nobody
    assert ask(harness, ":1.12", uid)[-1] == "denied"


def test_without_the_lpa_user_only_root(harness):
    assert ask(harness, ":1.9", LPA_UID, "none")[-1] == "denied"
    assert ask(harness, ":1.4", 0, "none")[-1] == "allowed"


def test_when_the_bus_cannot_tell_the_caller_is_denied(harness):
    assert ask(harness, ":1.9", -1) == ["bus asked for :1.9", "denied"]


def test_a_message_without_sender_is_denied(harness):
    assert ask(harness, "-", 0) == ["denied"]


@pytest.mark.parametrize("method", ["euicc_open", "euicc_transmit", "euicc_close"])
def test_every_method_asks_first(source, method):
    # Before anything else answers, so a stranger learns nothing (busy, unknown channel, ...)
    body = function(source, f"static DBusMessage *{method}(")
    statements = body.split("{", 1)[1].split("\n\n")[1].strip()
    assert statements == "if (!caller_is_lpa(msg))\n\t\treturn __ofono_error_access_denied(msg);"
