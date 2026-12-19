# pocketarch-securecall: the course of an encrypted call between two PocketArch phones and the
# store of the peers (docs/PLAN-E2E-ANRUFE.md, "Ablauf", "Wenn es nicht klappt", "Wer bekommt die
# SMS", "Angriffsfläche der SMS-Weiche"). engine.cpp and store.cpp as built, in a harness
# (c/securecall_engine_harness.cpp) whose outside world prints what the engine asks of it.

import sqlite3
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

HERE = Path(__file__).parent
SRC = PKG / "pocketarch-securecall"
SANITIZE = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-fno-sanitize-recover=undefined"]

ME_ACCOUNT = "11" * 20
ME_DEVICE = "22" * 32
A_ACCOUNT = "aa" * 20
A_DEVICE = "bb" * 32
OTHER_ACCOUNT = "cc" * 20
OTHER_DEVICE = "dd" * 32
NONCE = "00112233445566778899aabbccddeeff"
NUMBER = "+15550100"
T = 1797675961


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("securecall-engine")
    sources = [SRC / f for f in ("engine.cpp", "store.cpp", "guard.cpp", "offer.cpp")]
    return compile_c(d / "harness", [HERE / "c" / "securecall_engine_harness.cpp", *sources],
                     cc="c++", flags=["-std=c++20", "-Wextra", f"-I{SRC}", *SANITIZE],
                     pkgs=["sqlite3"])


def run(harness, *commands):
    r = subprocess.run([str(harness)], input="\n".join(commands) + "\n", capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0 and r.stderr == "", r.stderr
    return r.stdout.splitlines()


def offer(number=NUMBER, now=T, type_=1, nonce=NONCE, time=T, account=A_ACCOUNT, device=A_DEVICE,
          flags=0):
    return f"offer {number} {now} {type_} {nonce} {time} {account} {device} {flags}"


LISTEN = "sim /ril_0 auto"


# ----- the callee -----

def test_first_call_as_callee(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T + 1}", f"answer c1 {T + 5}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 7}", f"peer {NUMBER}")
    assert out == [
        "jami start",
        f"note offer-for-call c1 {NUMBER}",
        # Not a contact, and "Hide my IP address" is on: only over the relay
        f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay",
        f"note connecting c1 {NUMBER}",
        f"note replaced c1 {NUMBER}",
        f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} unverified origin 0 previous - verified 0 "
        f"seen {T + 7}-{T + 7}",
    ]


def test_the_call_may_ring_before_the_sms_arrives(harness):
    out = run(harness, LISTEN, f"ringing c1 {NUMBER} {T}", offer(now=T + 3))
    assert out == ["jami start", f"note offer-for-call c1 {NUMBER}"]


def test_an_offer_alone_does_nothing(harness):
    # No ringing call from that number: libjami stays off, nothing goes out
    assert run(harness, LISTEN, offer(), f"tick {T + 30}") == []


def test_an_offer_waits_a_minute_for_its_call(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T + 61}")
    assert out == []
    out = run(harness, LISTEN, offer(), f"tick {T + 61}", f"ringing c1 {NUMBER} {T + 62}")
    assert out == []


def test_a_call_from_another_number_does_not_match(harness):
    assert run(harness, LISTEN, offer(), "ringing c1 +15550199 " + str(T + 1)) == []


def test_contacts_get_a_direct_connection(harness):
    out = run(harness, LISTEN, f"contact {NUMBER}", offer(), f"ringing c1 {NUMBER} {T}",
              f"answer c1 {T}")
    assert f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} direct" in out


def test_without_hiding_the_ip_unknown_numbers_connect_directly(harness):
    out = run(harness, LISTEN, "hide off", offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}")
    assert f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} direct" in out


def test_the_caller_can_ask_for_the_relay(harness):
    out = run(harness, LISTEN, "hide off", f"contact {NUMBER}", offer(flags=1),
              f"ringing c1 {NUMBER} {T}", f"answer c1 {T}")
    assert f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay" in out


def test_answering_a_call_without_offer_is_left_to_calls(harness):
    assert run(harness, LISTEN, f"ringing c1 {NUMBER} {T}", f"answer c1 {T}") == []


def test_no_jami_connection_within_five_seconds_answers_the_mobile_call(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"tick {T + 4}", f"tick {T + 5}", f"tick {T + 6}")
    assert out[-2:] == ["mobile answer c1", f"note unencrypted c1 {NUMBER}"]
    assert out.count("mobile answer c1") == 1


def test_another_device_than_offered_is_refused(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"connected j1 {A_ACCOUNT} {OTHER_DEVICE} {T + 1}", f"peer {NUMBER}")
    assert out[-4:] == ["jami hangup j1", "mobile answer c1", f"note unencrypted c1 {NUMBER}",
                        f"peer {NUMBER} unknown"]


def test_a_jami_connection_nobody_waits_for_is_hung_up(harness):
    out = run(harness, LISTEN, f"connected j9 {A_ACCOUNT} {A_DEVICE} {T}")
    assert out == ["jami hangup j9"]


# ----- the caller -----

def sms_of(out):
    sent = [l for l in out if l.startswith("send ")]
    assert len(sent) == 1
    return bytes.fromhex(sent[0].split()[3])


def test_first_call_as_caller(harness):
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 9}", f"peer {NUMBER}")
    sms = sms_of(out)
    assert sms[:4] == b"PA\x01\x01" and sms[4:20].hex() == NONCE
    assert int.from_bytes(sms[20:24], "big") == T
    assert sms[24:44].hex() == ME_ACCOUNT and sms[44:76].hex() == ME_DEVICE
    assert sms[76] == 1                     # unknown number, IP hidden: relay only
    assert out[1:] == [
        "jami start", "jami accept j1", "mobile hangup c1", f"note replaced c1 {NUMBER}",
        f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} unverified origin 0 previous - verified 0 "
        f"seen {T + 9}-{T + 9}"]


def test_a_contact_is_offered_a_direct_connection(harness):
    out = run(harness, LISTEN, f"contact {NUMBER}", f"dial c1 {NUMBER} /ril_0 {T}")
    assert sms_of(out)[76] == 0


def test_a_jami_call_without_the_nonce_is_refused(harness):
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {'ff' * 16} {T + 9}")
    assert out[-1] == "jami hangup j1"
    assert "mobile hangup c1" not in out


def test_a_jami_call_after_the_mobile_call_ended_is_refused(harness):
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"ended c1 {T + 20}", f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 21}")
    assert out[-1] == "jami hangup j1"


def test_the_nonce_works_once(harness):
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 9}",
              f"incoming j2 {OTHER_ACCOUNT} {OTHER_DEVICE} {NONCE} {T + 10}")
    assert out[-1] == "jami hangup j2"


@pytest.mark.parametrize("setup,sent", [
    ([], False),                                   # switch off by default
    (["sim /ril_0 off"], False),
    (["sim /ril_1 auto"], False),                  # on for the other SIM only
    ([LISTEN], True),
    ([LISTEN, f"kind {NUMBER} fixed"], False),     # landlines may read SMS aloud
    ([LISTEN, f"kind {NUMBER} special"], False),   # emergency, short and service numbers
    (["sim /ril_0 auto contacts"], False),
    (["sim /ril_0 auto contacts", f"contact {NUMBER}"], True),
])
def test_who_gets_an_offer(harness, setup, sent):
    out = run(harness, *setup, f"dial c1 {NUMBER} /ril_0 {T}")
    assert any(l.startswith("send ") for l in out) == sent


def test_a_number_that_never_answers_is_not_asked_for_thirty_days(harness):
    day = 86400
    out = run(harness, LISTEN, f"dial c1 {NUMBER} /ril_0 {T}", f"ended c1 {T + 30}",
              f"silent {NUMBER} {T + 31}", f"dial c2 {NUMBER} /ril_0 {T + 29 * day}",
              f"dial c3 {NUMBER} /ril_0 {T + 30 * day + 31}")
    assert "silent" in out
    assert [l.split()[1:3] for l in out if l.startswith("send ")] == [
        ["/ril_0", NUMBER], ["/ril_0", NUMBER]]
    assert out.index("silent") < [i for i, l in enumerate(out) if l.startswith("send ")][1]


def test_known_peers_are_always_offered(harness):
    # Even for contacts only, even after a silence: a known PocketArch phone
    out = run(harness, "sim /ril_0 auto contacts", f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T}",
              f"dial c1 {NUMBER} /ril_0 {T}", f"ended c1 {T + 30}", f"silent {NUMBER} {T + 31}")
    assert any(l.startswith("send ") for l in out)
    assert out[-1] == "not silent"


def test_an_sms_that_cannot_be_sent_starts_nothing(harness):
    out = run(harness, LISTEN, "sendfail", f"dial c1 {NUMBER} /ril_0 {T}", f"ended c1 {T + 9}",
              f"silent {NUMBER} {T + 10}")
    assert out == [f"send /ril_0 {NUMBER} failed", "not silent"]


# ----- keys -----

def test_a_changed_key_is_noted_and_kept_beside_the_old_one(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} {T - 100}",
              f"verify {NUMBER} {T - 50}", f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 9}", f"peer {NUMBER}")
    assert f"note key-changed c1 {NUMBER}" in out
    assert out[-1] == (f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} changed origin 0 previous "
                       f"{OTHER_ACCOUNT} verified 0 seen {T - 100}-{T + 9}")


def test_another_device_of_the_same_account_is_the_same_key(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {A_ACCOUNT} {OTHER_DEVICE} {T - 100}",
              f"verify {NUMBER} {T - 50}", offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 2}", f"peer {NUMBER}")
    assert not [l for l in out if "key-changed" in l]
    assert out[-1] == (f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} verified origin 2 previous - "
                       f"verified {T - 50} seen {T - 100}-{T + 2}")


def test_store_verification_and_trust(harness):
    out = run(harness, f"verify {NUMBER} {T}", f"distrust {NUMBER}", f"remove {NUMBER}", "all",
              f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T}", f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T}",
              f"learn +15550199 {A_ACCOUNT} {A_DEVICE} {T}", f"distrust {NUMBER}", "all",
              f"verify {NUMBER} {T + 1}", f"peer {NUMBER}", f"remove {NUMBER}", "all")
    assert out == [
        "no such peer", "no such peer", "no such peer", "any key no",
        "learned new", "learned same", "learned new", "distrusted",
        f"row {NUMBER} untrusted", "row +15550199 unverified", "any key yes",
        "verified",
        f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} verified origin 2 previous - verified {T + 1} "
        f"seen {T}-{T}",
        "removed", "row +15550199 unverified", "any key yes"]


def test_a_key_offer_is_shown_once_and_starts_nothing(harness):
    out = run(harness, LISTEN, offer(type_=2), offer(type_=2, nonce="ff" * 16, now=T + 10, time=T + 10),
              "refused", offer(type_=2, nonce="ee" * 16, now=T + 86401, time=T + 86401))
    assert out == [f"note key-offer - {NUMBER}", "refused 1", f"note key-offer - {NUMBER}"]


def test_open_key_offers_expire(harness):
    out = run(harness, LISTEN, offer(type_=2), f"tick {T + 86400}",
              offer(type_=2, nonce="ff" * 16, now=T + 86400, time=T + 86400))
    assert out == [f"note key-offer - {NUMBER}"] * 2


# ----- the gate and the switch -----

def test_without_the_feature_in_use_nothing_is_listened_to(harness):
    out = run(harness, "listening", offer(), f"ringing c1 {NUMBER} {T}", "refused",
              f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T}", "listening",
              "receive off", "listening", "receive on", LISTEN, "listening")
    assert out == ["not listening", "refused 0", "learned new", "listening", "not listening",
                   "listening"]


def test_refused_sms_are_counted_and_cause_nothing(harness):
    out = run(harness, LISTEN, f"sms {NUMBER} {T} 00ff", offer(time=T - 1000),
              f"ringing c1 {NUMBER} {T}", "refused", "refused")
    assert out == ["refused 2", "refused 0"]


# ----- libjami's lifetime -----

def test_libjami_stops_thirty_seconds_after_the_last_call(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 1}", f"ended c1 {T + 2}",
              f"tick {T + 100}",                       # the Jami call still runs
              f"jended j1 {T + 200}", f"tick {T + 229}", f"tick {T + 230}", f"tick {T + 300}")
    assert out[-1] == "jami stop"
    assert out.count("jami stop") == 1


def test_libjami_stays_while_a_new_call_comes(harness):
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}", f"ended c1 {T + 5}",
              # Another number: the first one stays silent for 30 days now
              f"tick {T + 6}", f"dial c2 +15550199 /ril_0 {T + 20}", f"tick {T + 40}",
              f"tick {T + 80}")
    assert out.count("jami start") == 1
    assert "jami stop" not in out


def test_libjami_starts_once_for_several_calls(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}",
              offer(number="+15550199", nonce="ff" * 16), f"ringing c2 +15550199 {T}")
    assert out.count("jami start") == 1


def test_two_ringing_calls_each_get_their_own_connection(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}",
              offer(number="+15550199", nonce="ff" * 16, account=OTHER_ACCOUNT, device=OTHER_DEVICE),
              f"ringing c2 +15550199 {T}", f"answer c1 {T}", f"answer c2 {T}",
              f"connected j2 {OTHER_ACCOUNT} {OTHER_DEVICE} {T + 1}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 1}")
    assert out[-2:] == ["note replaced c2 +15550199", f"note replaced c1 {NUMBER}"]


# ----- the store on disk -----

def test_the_store_keeps_what_it_learned(harness, tmp_path):
    db = tmp_path / "peers.db"
    run(harness, f"open {db} {NUMBER}")
    con = sqlite3.connect(db)
    assert {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {
        "peers", "silent"}
    con.execute("INSERT INTO peers (number, account, device, origin, trust, first_seen, last_seen)"
                " VALUES (?, ?, ?, 0, 1, 1, 2)", (NUMBER, A_ACCOUNT, A_DEVICE))
    con.commit()
    con.close()
    assert run(harness, f"open {db} {NUMBER}") == ["opened"]


def test_what_cannot_be_opened_is_an_error(harness, tmp_path):
    (tmp_path / "text.db").write_text("not a database at all, just some text " * 50)
    con = sqlite3.connect(tmp_path / "other.db")
    con.execute("CREATE TABLE peers (number TEXT PRIMARY KEY)")    # another program's table
    con.commit()
    con.close()
    out = run(harness, f"open {tmp_path}/missing/peers.db {NUMBER}",
              f"open {tmp_path}/text.db {NUMBER}", f"open {tmp_path}/other.db {NUMBER}")
    assert out == ["error: unable to open database file", "error: file is not a database",
                   "error: no such column: account"]
