# pocketarch-securecall: libjami runs in a helper program of its own (jami-helper.cpp), started for
# a call and closed after it. jami.cpp, the service's side, in a harness
# (c/securecall_jami_harness.cpp) with a stand-in helper (fake_jami_helper.py).

import json
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

HERE = Path(__file__).parent
SRC = PKG / "pocketarch-securecall"
HELPER = HERE / "fake_jami_helper.py"
SANITIZE = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-fno-sanitize-recover=undefined"]
A_ACCOUNT, A_DEVICE = "aa" * 20, "bb" * 32
NONCE = "00112233445566778899aabbccddeeff"


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("securecall-jami")
    return compile_c(d / "harness", [HERE / "c" / "securecall_jami_harness.cpp", SRC / "jami.cpp"],
                     cc="c++", flags=["-std=c++20", "-Wextra", f"-I{SRC}", *SANITIZE],
                     pkgs=["glib-2.0"])


def run(harness, tmp_path, *commands, replies=None, helper=HELPER, **env):
    log = tmp_path / "helper.log"
    r = subprocess.run([str(harness), str(helper), str(tmp_path / "data")],
                       input="\n".join(commands) + "\n", capture_output=True, text=True, timeout=60,
                       env={"PATH": "/usr/bin:/bin", "FAKE_JAMI_LOG": str(log),
                            "FAKE_JAMI_REPLIES": json.dumps(replies or {}),
                            "ASAN_OPTIONS": "detect_leaks=0", **env})
    assert r.returncode == 0 and "runtime error" not in r.stderr, r.stderr
    helper_saw = log.read_text().splitlines() if log.exists() else []
    return r.stdout.splitlines(), helper_saw, r.stderr


def test_create_takes_the_identity_the_helper_prints(harness, tmp_path):
    out, saw, _ = run(harness, tmp_path, "create",
                      FAKE_JAMI_IDENTITY=f"identity {A_ACCOUNT} {A_DEVICE}")
    assert out == [f"create yes {A_ACCOUNT} {A_DEVICE}"]
    assert saw == [f"create {tmp_path / 'data'}"]


def test_create_finds_the_identity_among_other_lines(harness, tmp_path):
    # pjlib prints its start on standard output before the identity (seen on the phone)
    out, _, _ = run(harness, tmp_path, "create", FAKE_JAMI_IDENTITY=(
        f"12:10:19.689 os_core_unix.c !pjlib 2.15.1 for POSIX initialized\n"
        f"identity {A_ACCOUNT} {A_DEVICE}"))
    assert out == [f"create yes {A_ACCOUNT} {A_DEVICE}"]


@pytest.mark.parametrize("identity,status", [(f"identity {A_ACCOUNT} {A_DEVICE}", "1"),
                                             ("", "0"), (f"account {A_ACCOUNT} {A_DEVICE}", "0")])
def test_create_fails_with_the_helper(harness, tmp_path, identity, status):
    out, _, _ = run(harness, tmp_path, "create", FAKE_JAMI_IDENTITY=identity,
                    FAKE_JAMI_STATUS=status)
    assert out == ["create no"]


def test_without_the_helper_nothing_works(harness, tmp_path):
    out, _, err = run(harness, tmp_path, "create", "start hidden", f"call {A_ACCOUNT} {A_DEVICE} {NONCE} relay",
                      helper=tmp_path / "missing")
    assert out == ["create no"]
    assert err.count("missing") >= 2


def test_a_call_runs_through_the_helper(harness, tmp_path):
    out, saw, _ = run(
        harness, tmp_path, "start hidden", f"call {A_ACCOUNT} {A_DEVICE} {NONCE} relay", "wait 300",
        "hangup j1", "wait 300", "stop", "wait 300",
        replies={"call": [f"connected j1 {A_ACCOUNT} {A_DEVICE}"], "hangup j1": ["ended j1"]})
    assert saw == [f"run {tmp_path / 'data'}", "start hidden",
                   f"call {A_ACCOUNT} {A_DEVICE} {NONCE} relay", "hangup j1", "eof"]
    assert out == [f"connected j1 {A_ACCOUNT} {A_DEVICE}", "ended j1"]


def test_a_call_is_given_up_by_its_nonce(harness, tmp_path):
    _, saw, _ = run(harness, tmp_path, f"cancel {NONCE}", "start open",
                    f"call {A_ACCOUNT} {A_DEVICE} {NONCE} direct", f"cancel {NONCE}", "wait 300",
                    "stop")
    # Nothing to give up before the helper runs
    assert saw[1:] == ["start open", f"call {A_ACCOUNT} {A_DEVICE} {NONCE} direct",
                       f"cancel {NONCE}", "eof"]


def test_an_incoming_call_with_its_nonce(harness, tmp_path):
    out, saw, _ = run(
        harness, tmp_path, "start open", "accept j2", "wait 300", "stop",
        replies={"start": [f"incoming j2 {A_ACCOUNT} - {NONCE}"]})
    assert saw[1:] == ["start open", "accept j2", "eof"]
    # No connection that named the device: the engine gets none. The call ends with the helper
    assert out == [f"incoming j2 {A_ACCOUNT} - {NONCE}", "ended j2"]


def test_messages_for_comparing_symbols(harness, tmp_path):
    out, saw, _ = run(harness, tmp_path, f"message {A_ACCOUNT} early", "start open",
                      f"message {A_ACCOUNT} commit 00ff", "wait 300", "stop",
                      replies={"message": [f"message {A_ACCOUNT} key 11 22"]})
    # Nothing goes out before the helper runs; the text is the rest of the line
    assert saw[1:] == ["start open", f"message {A_ACCOUNT} commit 00ff", "eof"]
    assert out == [f"message {A_ACCOUNT} [key 11 22]"]


@pytest.mark.parametrize("line", ["incoming j2 aa - 0011", "incoming j2 aa - " + "zz" * 16,
                                  "connected j1", "ended", "hello", f"message {A_ACCOUNT}",
                                  f"message {A_ACCOUNT} "])
def test_lines_the_service_does_not_know_are_logged(harness, tmp_path, line):
    out, _, err = run(harness, tmp_path, "start open", "wait 300", replies={"start": [line]})
    assert out == [] and line in err


def test_calls_end_with_a_crashed_helper_and_it_starts_again(harness, tmp_path):
    out, saw, err = run(
        harness, tmp_path, "start hidden", f"call {A_ACCOUNT} {A_DEVICE} {NONCE} direct", "wait 300",
        "accept x", "wait 500", f"call {A_ACCOUNT} {A_DEVICE} {NONCE} direct", "wait 300",
        replies={"call": [f"connected j1 {A_ACCOUNT} {A_DEVICE}"], "accept": ["EXIT 3"]})
    assert out[:2] == [f"connected j1 {A_ACCOUNT} {A_DEVICE}", "ended j1"]
    assert "ended (status" in err
    # Started again for the next call
    assert saw.count("start hidden") == 2


def test_calls_of_a_stopped_helper_end_with_it(harness, tmp_path):
    out, _, _ = run(harness, tmp_path, "start hidden", f"call {A_ACCOUNT} {A_DEVICE} {NONCE} relay",
                    "wait 300", "stop", "wait 500",
                    replies={"call": [f"connected j1 {A_ACCOUNT} {A_DEVICE}"]})
    assert out == [f"connected j1 {A_ACCOUNT} {A_DEVICE}", "ended j1"]


def test_nothing_runs_unless_started(harness, tmp_path):
    out, saw, _ = run(harness, tmp_path, f"call {A_ACCOUNT} {A_DEVICE} {NONCE} relay", "accept j1",
                      "hangup j1", "stop")
    assert out == [] and saw == []


def test_a_helper_that_stopped_reading_is_reported(harness, tmp_path):
    out, _, err = run(harness, tmp_path, "start hidden", "wait 200", "hangup j1", "wait 1200",
                      replies={"start": ["CLOSE"]})
    assert "hangup j1 not sent" in err


def test_the_helper_ends_without_stopping_libjami():
    # libjami::fini() did not come back for minutes on the phone while the service waited for the
    # helper (create, and stop when its input closes): the helper ends its process instead
    code = "\n".join(line.split("//")[0] for line in
                     (SRC / "jami-helper.cpp").read_text().splitlines())
    assert "libjami::fini" not in code
    create = code[code.index("int create()"):code.index("void start(bool hide_ip)")]
    assert create.index('say("identity "') < create.index("_exit(0);")
    # libjami names the device among the volatile details only
    assert 'getVolatileAccountDetails(list.front())["Account.deviceID"]' in create
    assert 'getAccountDetails(list.front())["Account.deviceID"]' not in create
    main = code[code.index("int main("):]
    assert main.rstrip().endswith("std::fflush(proto);\n    _exit(0);\n}")
    # The service's lines on a copy of standard output, which itself goes to standard error
    assert main.index("dup2(STDERR_FILENO, STDOUT_FILENO)") < main.index("create()")
    assert "std::printf" not in code and "stdout)" not in code.replace("std::fflush(stdout)", "")
