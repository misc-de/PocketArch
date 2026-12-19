# pocketarch-securecall: the 77-byte offer SMS for encrypted calls between PocketArch phones and
# the gate in front of it (docs/PLAN-E2E-ANRUFE.md, "SMS-Format", "Angriffsfläche der
# SMS-Weiche"). Anybody can send such an SMS with any sender number: the parser takes exactly the
# layout and nothing else, the gate checks time, replays and limits, and memory stays bounded.
# offer.cpp and guard.cpp as built, in a harness (c/securecall_offer_harness.cpp) and in a
# libFuzzer target (c/securecall_offer_fuzz.cpp) with AddressSanitizer and UBSan.

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

HERE = Path(__file__).parent
SRC = PKG / "pocketarch-securecall"
SOURCES = [SRC / "offer.cpp", SRC / "guard.cpp"]
CXXFLAGS = ["-std=c++20", "-Wextra", f"-I{SRC}"]
SANITIZE = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-fno-sanitize-recover=undefined"]

NONCE = "00112233445566778899aabbccddeeff"
ACCOUNT = "4713be1b532dadd139c3eb119e5bf33c0b7e6917"
DEVICE = "9fea00277997c3aee359189c887ad13adb4ebcf64f20f9865efe32ba01cff22c"
NOW = 1797675961


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("securecall-offer")
    return compile_c(d / "harness", [HERE / "c" / "securecall_offer_harness.cpp", *SOURCES],
                     cc="c++", flags=[*CXXFLAGS, *SANITIZE])


def run(harness, *commands):
    r = subprocess.run([str(harness)], input="\n".join(commands) + "\n", capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0 and r.stderr == "", r.stderr
    return r.stdout.splitlines()


def offer(type_=1, nonce=NONCE, time=NOW, account=ACCOUNT, device=DEVICE, flags=0, harness=None):
    return run(harness, f"encode {type_} {nonce} {time} {account} {device} {flags}")[0]


def nonce(i):
    return f"{i + 1:032x}"


# ----- the format -----

def test_layout_byte_for_byte(harness):
    h = offer(harness=harness, flags=1)
    b = bytes.fromhex(h)
    assert len(b) == 77
    assert b[:4] == b"PA\x01\x01"
    assert b[4:20].hex() == NONCE
    assert int.from_bytes(b[20:24], "big") == NOW
    assert b[24:44].hex() == ACCOUNT
    assert b[44:76].hex() == DEVICE
    assert b[76] == 1


@pytest.mark.parametrize("type_,flags", [(1, 0), (2, 0), (1, 1), (1, 2), (2, 3)])
def test_decode_gives_back_what_was_encoded(harness, type_, flags):
    h = offer(type_=type_, flags=flags, harness=harness)
    assert run(harness, f"decode {h}") == [
        f"type {type_} nonce {NONCE} time {NOW} account {ACCOUNT} device {DEVICE} flags {flags}"]


def test_the_time_survives_all_of_its_bits(harness):
    h = offer(time=0xFEDCBA98, harness=harness)
    assert f"time {0xFEDCBA98} " in run(harness, f"decode {h}")[0]


def changed(h, at, value):
    b = bytearray.fromhex(h)
    b[at] = value
    return b.hex()


@pytest.mark.parametrize("what,make", [
    ("nothing at all", lambda h: "-"),
    ("one byte short", lambda h: h[:-2]),
    ("one byte more", lambda h: h + "00"),
    ("two SMS worth", lambda h: h * 2),
    ("other magic", lambda h: changed(h, 0, ord("Q"))),
    ("lower-case magic", lambda h: changed(h, 1, ord("a"))),
    ("version 0", lambda h: changed(h, 2, 0)),
    ("version 2", lambda h: changed(h, 2, 2)),
    ("type 0", lambda h: changed(h, 3, 0)),
    ("type 3", lambda h: changed(h, 3, 3)),
    ("type 255", lambda h: changed(h, 3, 255)),
    ("unknown flag", lambda h: changed(h, 76, 4)),
    ("all flags", lambda h: changed(h, 76, 255)),
])
def test_everything_else_is_refused(harness, what, make):
    assert run(harness, f"decode {make(offer(harness=harness))}") == ["none"]


@pytest.mark.parametrize("field", ["nonce", "account", "device"])
def test_ids_of_zeros_are_refused(harness, field):
    zeros = {"nonce": "00" * 16, "account": "00" * 20, "device": "00" * 32}[field]
    assert run(harness, f"decode {offer(harness=harness, **{field: zeros})}") == ["none"]


# ----- the gate -----

def test_a_fresh_offer_passes(harness):
    h = offer(harness=harness)
    assert run(harness, f"check +15550100 {NOW} {h}") == [f"accepted nonce {NONCE}"]


def test_what_is_not_an_offer_causes_nothing(harness):
    assert run(harness, f"check +15550100 {NOW} 0001020304", "remembered") == [
        "malformed", "0 numbers 0 nonces"]


@pytest.mark.parametrize("age,verdict", [(300, "accepted"), (301, "stale"), (86400, "stale"),
                                         (-60, "accepted"), (-61, "ahead"), (-86400, "ahead")])
def test_only_offers_of_the_last_five_minutes(harness, age, verdict):
    h = offer(time=NOW - age, harness=harness)
    assert run(harness, f"check +15550100 {NOW} {h}")[0].split(" nonce")[0] == verdict


def test_a_nonce_counts_once(harness):
    h = offer(harness=harness)
    assert run(harness, f"check +15550100 {NOW} {h}", f"check +15550100 {NOW + 5} {h}",
               f"check +15550199 {NOW + 5} {h}") == [
        f"accepted nonce {NONCE}", "replayed", "replayed"]


def test_a_replay_is_still_refused_once_the_nonce_is_forgotten(harness):
    # Forgotten after 10 min, but by then the offer's time is out of the window anyway
    h = offer(harness=harness)
    assert run(harness, f"check +15550100 {NOW} {h}", f"check +15550100 {NOW + 601} {h}",
               "remembered") == [f"accepted nonce {NONCE}", "stale", "0 numbers 0 nonces"]


def test_three_offers_per_number_in_ten_minutes(harness):
    cmds = [f"check +15550100 {NOW + i} {offer(nonce=nonce(i), time=NOW + i, harness=harness)}"
            for i in range(4)]
    cmds.append(f"check +15550111 {NOW + 4} "
                f"{offer(nonce=nonce(4), time=NOW + 4, harness=harness)}")
    # Ten minutes after the first one, that number may again
    cmds.append(f"check +15550100 {NOW + 600} "
                f"{offer(nonce=nonce(5), time=NOW + 600, harness=harness)}")
    out = [l.split(" nonce")[0] for l in run(harness, *cmds)]
    assert out == ["accepted"] * 3 + ["too many", "accepted", "accepted"]


def test_twenty_offers_an_hour_from_all_numbers(harness):
    cmds = []
    for i in range(21):
        t = NOW + i * 60
        cmds.append(f"check +1555{i:07d} {t} {offer(nonce=nonce(i), time=t, harness=harness)}")
    t = NOW + 3600
    cmds.append(f"check +15559999 {t} {offer(nonce=nonce(99), time=t, harness=harness)}")
    out = [l.split(" nonce")[0] for l in run(harness, *cmds)]
    assert out == ["accepted"] * 20 + ["too many", "accepted"]


def test_refused_offers_are_not_remembered(harness):
    # A flood of offers over the limit costs no memory: only accepted ones are kept
    cmds = [f"check +15550100 {NOW} {offer(nonce=nonce(i), harness=harness)}" for i in range(50)]
    out = run(harness, *cmds, "remembered")
    assert out[-1] == "1 numbers 3 nonces"


def test_memory_empties_once_the_limits_no_longer_need_it(harness):
    cmds = [f"check +1555{i:07d} {NOW} {offer(nonce=nonce(i), harness=harness)}" for i in range(5)]
    cmds += ["remembered", f"check +15550100 {NOW + 3600} 00", "remembered"]
    out = run(harness, *cmds)
    assert out[-3:] == ["5 numbers 5 nonces", "malformed", "0 numbers 0 nonces"]


# ----- fuzzing -----

def test_fuzzing_finds_nothing(harness, tmp_path):
    """libFuzzer over decode() and the gate, every length from 0 to 140 bytes, seeded with valid
    offers of both types so it also mutates around the accepted ones."""
    clang = shutil.which("clang++")
    if clang is None:
        pytest.skip("no clang++ for libFuzzer")
    # Not through compile_c: clang++ refuses its C standard flag, and the fuzzer has its own
    # coverage instrumentation
    fuzzer = tmp_path / "fuzz"
    cmd = [clang, *CXXFLAGS, "-g", "-O1", "-fsanitize=fuzzer,address,undefined",
           "-fno-sanitize-recover=undefined", "-o", str(fuzzer),
           str(HERE / "c" / "securecall_offer_fuzz.cpp"), *map(str, SOURCES)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    for i, (t, f) in enumerate([(1, 0), (2, 1), (1, 3)]):
        (corpus / f"seed{i}").write_bytes(bytes.fromhex(offer(type_=t, flags=f, harness=harness)))
    r = subprocess.run([str(fuzzer), "-runs=200000", "-max_len=140", "-seed=1",
                        f"-artifact_prefix={tmp_path}/", str(corpus)],
                       capture_output=True, text=True, timeout=600,
                       env={**os.environ, "ASAN_OPTIONS": "detect_leaks=1"})
    assert r.returncode == 0, r.stderr[-3000:]
    assert "Done 200000 runs" in r.stderr
