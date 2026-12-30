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
    sources = [SRC / f for f in ("engine.cpp", "store.cpp", "guard.cpp", "offer.cpp", "sas.cpp")]
    return compile_c(d / "harness", [HERE / "c" / "securecall_engine_harness.cpp", *sources],
                     cc="c++", flags=["-std=c++20", "-Wextra", f"-I{SRC}", *SANITIZE],
                     pkgs=["sqlite3", "hogweed", "nettle"])


def run(harness, *commands):
    r = subprocess.run([str(harness)], input="\n".join(commands) + "\n", capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0 and r.stderr == "", r.stderr
    return r.stdout.splitlines()


def offer(number=NUMBER, now=T, type_=1, nonce=NONCE, time=T, account=A_ACCOUNT, device=A_DEVICE,
          flags=0):
    return f"offer {number} {now} {type_} {nonce} {time} {account} {device} {flags}"


LISTEN = "sim /ril_0 auto"
# The number's key is stored since an earlier call: answering is enough to take its offer
MET = f"put {NUMBER} {A_ACCOUNT} {A_DEVICE} no {T - 99}"


# ----- the callee -----

def test_first_call_as_callee(harness):
    # No key of that number is known: answering answers the mobile call, and the offer shows once
    # it is up. The person's tap takes it
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T + 1}", f"answer c1 {T + 5}",
              f"active c1 {T + 5}", f"tick {T + 8}", f"peer {NUMBER}", f"encrypt c1 on {T + 9}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 11}", f"peer {NUMBER}")
    assert out == [
        "jami start",
        "mobile answer c1",
        f"note offer-for-call c1 {NUMBER}",
        f"peer {NUMBER} unknown",
        # Not a contact, and "Hide my IP address" is on: only over the relay
        f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay",
        f"note connecting c1 {NUMBER}",
        "encrypt yes",
        f"note replaced c1 {NUMBER}",
        f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} unverified origin 0 previous - verified 0 "
        f"seen {T + 11}-{T + 11}",
    ]


@pytest.mark.parametrize("answered", ["answer c1", "active c1"])
def test_a_forged_offer_reaches_nobody_and_leaves_no_key(harness, answered):
    # Anyone can send an SMS as if from that number. The call it goes with is answered in Calls, on
    # the lock screen or with a headset, and stays a mobile call: no account is called, no key kept
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"{answered} {T + 2}",
              f"active c1 {T + 2}", f"tick {T + 30}", f"ended c1 {T + 90}", "all")
    assert not [l for l in out if l.startswith("jami call")]
    assert out[-1] == "any key no"
    # Nothing is said of it while the call rings: Calls would say that answering accepts it
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}")
    assert out == ["jami start"]


def test_answering_a_known_phone_takes_its_offer(harness):
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T + 1}", f"answer c1 {T + 5}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 7}")
    assert out == ["jami start", f"note offer-for-call c1 {NUMBER}",
                   f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay",
                   f"note connecting c1 {NUMBER}", f"note replaced c1 {NUMBER}"]


def test_the_call_may_ring_before_the_sms_arrives(harness):
    out = run(harness, MET, LISTEN, f"ringing c1 {NUMBER} {T}", offer(now=T + 3))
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
    out = run(harness, MET, LISTEN, f"contact {NUMBER}", offer(), f"ringing c1 {NUMBER} {T}",
              f"answer c1 {T}")
    assert f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} direct" in out


def test_without_hiding_the_ip_everyone_gets_a_direct_connection(harness):
    out = run(harness, MET, LISTEN, "hide off", offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}")
    assert f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} direct" in out


def test_the_caller_can_ask_for_the_relay(harness):
    out = run(harness, MET, LISTEN, "hide off", f"contact {NUMBER}", offer(flags=1),
              f"ringing c1 {NUMBER} {T}", f"answer c1 {T}")
    assert f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay" in out


def test_answering_a_call_without_offer_is_left_to_calls(harness):
    assert run(harness, LISTEN, f"ringing c1 {NUMBER} {T}", f"answer c1 {T}") == []


def test_no_jami_connection_within_five_seconds_answers_the_mobile_call(harness):
    # The two talk on the mobile network meanwhile; the encrypted call may still come up
    start = [MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}"]
    before = run(harness, *start, f"tick {T + 4}")
    assert "mobile answer c1" not in before
    out = run(harness, *start, f"tick {T + 4}", f"tick {T + 5}", f"tick {T + 6}",
              f"active c1 {T + 6}", f"tick {T + 19}")
    assert out == [*before, "mobile answer c1"]


def test_a_jami_call_that_takes_long_still_carries_the_call_on(harness):
    # Measured between two phones: 12 s from a cold start. The other side takes the Jami call then
    # and hangs up the mobile one: refusing it here would end both
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"tick {T + 5}", f"active c1 {T + 6}", f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 12}",
              f"ended c1 {T + 12}", f"tick {T + 60}")
    assert out[-2:] == ["mobile answer c1", f"note replaced c1 {NUMBER}"]


def test_a_jami_call_given_up_is_cancelled(harness):
    # Left alone it would come up later, and the other side hang up the mobile call for it
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"tick {T + 5}", f"active c1 {T + 6}", f"tick {T + 20}", f"tick {T + 21}")
    assert out[-3:] == ["mobile answer c1", f"jami cancel {NONCE}", f"note unencrypted c1 {NUMBER}"]


def test_a_jami_call_taken_as_it_was_given_up_carries_the_call_on(harness):
    # The other side took it before it heard of the end, and has hung up the mobile call
    start = [MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"active c1 {T}", f"tick {T + 20}"]
    late = f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 20}"
    out = run(harness, *start, late, f"ended c1 {T + 21}")
    assert out[-2:] == [f"note unencrypted c1 {NUMBER}", f"note replaced c1 {NUMBER}"]
    # Not with another device, not after the person switched it off, not once the call is over
    out = run(harness, *start, f"connected j1 {A_ACCOUNT} {OTHER_DEVICE} {T + 20}", late)
    assert out[-3:] == ["jami hangup j1", f"note unencrypted c1 {NUMBER}", "jami hangup j1"]
    for command in (f"encrypt c1 off {T + 20}", f"ended c1 {T + 20}"):
        assert run(harness, *start, command, late)[-1] == "jami hangup j1"
    # A new offer starts anew: the old Jami call is none of its
    out = run(harness, *start, offer(nonce="ff" * 16, now=T + 20, time=T + 20), late)
    assert out[-2:] == [f"note offer-for-call c1 {NUMBER}", "jami hangup j1"]


def test_another_device_than_offered_is_refused(harness):
    out = run(harness, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"encrypt c1 on {T}",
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
        "jami start", f"note trying c1 {NUMBER}", "jami accept j1", "mobile hangup c1", f"note replaced c1 {NUMBER}",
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
    # Dialed by itself (automatically): nothing to say to the person
    assert out == [f"send /ril_0 {NUMBER} failed", "not silent"]


# ----- "Encrypt" in the call -----

def test_encrypt_offers_even_with_the_switch_off(harness):
    out = run(harness, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}", f"active c1 {T + 5}",
              f"encrypt c1 on {T + 10}", f"encrypt c1 on {T + 11}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 15}")
    assert len([l for l in out if l.startswith("send ")]) == 1
    assert out[1:] == ["jami start", f"note trying c1 {NUMBER}", "encrypt yes", "encrypt yes",
                       "jami accept j1", "mobile hangup c1", f"note replaced c1 {NUMBER}"]


def test_no_encrypted_call_back_is_not_possible(harness):
    # The other side is no PocketArch phone, or its person did not take the offer
    out = run(harness, f"dial c1 {NUMBER} /ril_0 {T}", f"active c1 {T + 5}",
              f"encrypt c1 on {T + 10}", f"tick {T + 69}", f"tick {T + 70}", f"tick {T + 71}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {'00' * 16} {T + 72}", f"ended c1 {T + 100}",
              f"silent {NUMBER} {T + 101}")
    # The note comes a minute after the tap; a late Jami call is refused; libjami stops 30 s later
    assert out[-4:] == [f"note not-possible c1 {NUMBER}", "jami hangup j1", "jami stop", "silent"]
    assert out.count(f"note not-possible c1 {NUMBER}") == 1


def test_an_offer_while_it_still_rings_waits_for_the_answer(harness):
    # Offered when dialing: the other side takes it as it answers; the wait starts only then
    out = run(harness, f"sim /ril_0 auto", f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T - 99}",
              f"dial c1 {NUMBER} /ril_0 {T}", f"tick {T + 100}", f"active c1 {T + 101}",
              f"tick {T + 160}", f"tick {T + 161}")
    assert f"note not-possible c1 {NUMBER}" not in out[:-1]
    # A known PocketArch phone: the person learns that it did not work out this time
    assert out[-1] == f"note not-possible c1 {NUMBER}"


def test_an_automatic_offer_to_a_stranger_fails_quietly(harness):
    out = run(harness, LISTEN, f"dial c1 {NUMBER} /ril_0 {T}", f"active c1 {T + 5}",
              f"tick {T + 100}")
    assert not [l for l in out if "not-possible" in l]


@pytest.mark.parametrize("kind", ["fixed", "special"])
def test_encrypt_is_not_possible_for_other_than_mobile_numbers(harness, kind):
    out = run(harness, f"kind {NUMBER} {kind}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"encrypt c1 on {T + 1}")
    assert out == [f"note not-possible c1 {NUMBER}", "encrypt no"]


def test_encrypt_when_the_sms_cannot_be_sent(harness):
    out = run(harness, "sendfail", f"ringing c1 {NUMBER} {T}", f"encrypt c1 on {T + 1}")
    assert out == [f"send /ril_0 {NUMBER} failed", f"note not-possible c1 {NUMBER}", "encrypt no"]


def test_encrypt_for_a_call_nobody_knows(harness):
    assert run(harness, f"encrypt c9 on {T}", f"encrypt c9 off {T}", f"active c9 {T}") == [
        "encrypt no", "encrypt no"]


def test_the_callee_can_offer_too(harness):
    # Ringing or talking, the callee's tap sends the offer over the modem the call came in on
    out = run(harness, f"nonce {NONCE}", f"ringing c1 {NUMBER} {T} /ril_1",
              f"encrypt c1 on {T + 2}", f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 6}")
    assert out[0].startswith(f"send /ril_1 {NUMBER} ")
    assert out[1:] == ["jami start", f"note trying c1 {NUMBER}", "encrypt yes", "jami accept j1",
                       "mobile hangup c1", f"note replaced c1 {NUMBER}"]


def test_an_offer_during_a_talking_call(harness):
    # The other side tapped "Encrypt": this side shows it and calls once its person agrees
    out = run(harness, LISTEN, f"ringing c1 {NUMBER} {T}", f"active c1 {T + 2}",
              offer(now=T + 10, time=T + 10), f"encrypt c1 on {T + 12}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 14}")
    assert out == ["jami start", f"note offer-for-call c1 {NUMBER}",
                   f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay", f"note connecting c1 {NUMBER}",
                   "encrypt yes", f"note replaced c1 {NUMBER}"]


def test_a_failed_attempt_during_a_call_does_not_answer_it_again(harness):
    out = run(harness, LISTEN, f"ringing c1 {NUMBER} {T}", f"active c1 {T + 2}",
              offer(now=T + 10, time=T + 10), f"encrypt c1 on {T + 12}", f"tick {T + 17}",
              f"tick {T + 32}")
    assert out[-2:] == [f"jami cancel {NONCE}", f"note unencrypted c1 {NUMBER}"]
    assert "mobile answer c1" not in out


def test_the_caller_takes_an_offer_of_the_callee(harness):
    # Dialed without an offer; the callee offers; once the caller agrees it calls over Jami. Its
    # mobile call is not answered by anyone when that fails
    # Listening (another SIM tries automatically), but no offer is sent for this call
    out = run(harness, "sim /ril_1 auto", f"dial c1 {NUMBER} /ril_0 {T}",
              offer(now=T + 3, time=T + 3), f"encrypt c1 on {T + 4}", f"tick {T + 9}",
              f"tick {T + 24}")
    assert out == ["jami start", f"note offer-for-call c1 {NUMBER}",
                   f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay", f"note connecting c1 {NUMBER}",
                   "encrypt yes", f"jami cancel {NONCE}", f"note unencrypted c1 {NUMBER}"]


def test_both_offer_at_once(harness):
    # This phone's device id (22…) is below theirs (bb…): it stays the offering side and waits
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              offer(now=T + 1, time=T + 1, nonce="ff" * 16))
    assert not [l for l in out if l.startswith("jami call") or "offer-for-call" in l]
    # Theirs (01…) is below this one's, with the number's stored key: this phone calls at once, its
    # person asked already
    low = "01" * 32
    out = run(harness, MET, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              offer(now=T + 1, time=T + 1, nonce="ff" * 16, device=low))
    assert out[-3:] == [f"note offer-for-call c1 {NUMBER}",
                        f"jami call {A_ACCOUNT} {low} {'ff' * 16} relay",
                        f"note connecting c1 {NUMBER}"]


def crossing(**kw):
    """An offer that comes while ours is out, from a phone that stays the offering side."""
    return offer(now=T + 1, time=T + 1, nonce="ff" * 16, device="01" * 32, **kw)


def test_both_offer_at_once_without_a_stored_key(harness):
    # A forged SMS can do that too: nobody is called before the person taps
    start = [LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}", crossing()]
    out = run(harness, *start, f"active c1 {T + 5}", f"tick {T + 10}", f"ended c1 {T + 50}", "all")
    assert f"note offer-for-call c1 {NUMBER}" in out and out[-1] == "any key no"
    assert not [l for l in out if l.startswith("jami call")]
    out = run(harness, *start, f"active c1 {T + 5}", f"encrypt c1 on {T + 8}",
              f"incoming j9 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 9}")
    assert out[-4:] == [f"jami call {A_ACCOUNT} {'01' * 32} {'ff' * 16} relay",
                        f"note connecting c1 {NUMBER}", "encrypt yes", "jami hangup j9"]
    # Until then ours stands, for the phone really called: a forged one cannot take its place
    out = run(harness, *start, f"incoming j1 {OTHER_ACCOUNT} {OTHER_DEVICE} {NONCE} {T + 6}",
              f"peer {NUMBER}")
    assert out[-4:-1] == ["jami accept j1", "mobile hangup c1", f"note replaced c1 {NUMBER}"]
    assert out[-1].startswith(f"peer {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} unverified ")
    # ... for a minute after the call was answered; theirs can still be taken after that
    out = run(harness, *start, f"active c1 {T + 5}", f"tick {T + 65}",
              f"incoming j1 {OTHER_ACCOUNT} {OTHER_DEVICE} {NONCE} {T + 66}", f"encrypt c1 on {T + 67}")
    assert "jami hangup j1" in out and "not-possible" not in " ".join(out) and out[-1] == "encrypt yes"


def test_a_crossing_offer_with_another_key_keeps_ours_open(harness):
    # The number's phone is known by another key: the person is asked, and the known phone can
    # still call back
    out = run(harness, f"put {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} yes {T - 99}", LISTEN,
              f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}", crossing(),
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 5}",
              f"incoming j2 {OTHER_ACCOUNT} {OTHER_DEVICE} {NONCE} {T + 6}", f"peer {NUMBER}")
    assert out[-7:-1] == [f"note key-changed c1 {NUMBER}", "jami hangup j1", "jami accept j2",
                          "mobile hangup c1", f"note replaced c1 {NUMBER}", f"note verified c1 {NUMBER}"]
    assert out[-1].startswith(f"peer {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} verified ")


def test_one_attempt_per_call_at_a_time(harness):
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}",
              offer(nonce="ff" * 16, now=T + 1, time=T + 1), f"answer c1 {T + 2}",
              offer(nonce="ee" * 16, now=T + 3, time=T + 3),
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 4}",
              offer(nonce="dd" * 16, now=T + 5, time=T + 5), "refused")
    assert out[-1] == "refused 3"
    assert out.count(f"note offer-for-call c1 {NUMBER}") == 1


def test_a_declined_call_can_be_offered_again(harness):
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"encrypt c1 off {T + 1}",
              f"answer c1 {T + 2}", f"active c1 {T + 3}",
              offer(nonce="ff" * 16, now=T + 30, time=T + 30))
    assert out == ["jami start", f"note offer-for-call c1 {NUMBER}", "encrypt yes",
                   f"note offer-for-call c1 {NUMBER}"]


def test_switching_off_before_it_stands(harness):
    # Our offer is withdrawn: its Jami call is refused when it comes
    out = run(harness, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}", f"encrypt c1 on {T + 1}",
              f"encrypt c1 off {T + 2}", f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 5}",
              f"encrypt c1 off {T + 6}")
    assert out[-3:] == ["encrypt yes", "jami hangup j1", "encrypt yes"]
    # The person answered encrypted and changed their mind: the mobile call is answered instead,
    # and the Jami call that comes after is hung up
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}",
              f"encrypt c1 off {T + 2}", f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 3}")
    assert out[-5:] == [f"jami cancel {NONCE}", "mobile answer c1", f"note unencrypted c1 {NUMBER}",
                        "encrypt yes", "jami hangup j1"]


def test_an_encrypted_call_does_not_go_back(harness):
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 3}", f"encrypt c1 off {T + 4}",
              f"encrypt c1 on {T + 5}")
    assert out[-2:] == ["encrypt no", "encrypt yes"]


# ----- the mobile call ends first -----

def test_the_mobile_call_may_end_before_the_jami_call_stands(harness):
    # The other side accepts the Jami call and hangs up the mobile one; that is heard of first
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}",
              f"ended c1 {T + 2}", f"encrypt c1 off {T + 2}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 3}", f"tick {T + 10}")
    assert out[-2:] == ["encrypt no", f"note replaced c1 {NUMBER}"]
    assert "jami hangup j1" not in out and "mobile answer c1" not in out


def test_a_gone_mobile_call_without_jami_call_failed(harness):
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}",
              f"ended c1 {T + 2}", f"tick {T + 4}", f"tick {T + 5}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 6}")
    # No longer than Calls keeps the call on the screen for it (3 s)
    assert out[-3:] == [f"jami cancel {NONCE}", f"note failed c1 {NUMBER}", "jami hangup j1"]
    assert "mobile answer c1" not in out
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}",
              f"ended c1 {T + 2}", f"connected j1 {A_ACCOUNT} {OTHER_DEVICE} {T + 3}",
              f"tick {T + 10}")
    assert out[-2:] == ["jami hangup j1", f"note failed c1 {NUMBER}"]


# ----- keys -----

NONCE2 = "ffeeddccbbaa99887766554433221100"


def test_a_changed_key_waits_for_the_person_as_caller(harness):
    """The Jami call with another key is refused and the old key stays; once the person accepts
    the new key, one more offer goes out and exactly that account is taken."""
    out = run(harness, LISTEN, f"learn {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} {T - 100}",
              f"verify {NUMBER} {T - 50}", f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 9}", f"peer {NUMBER}",
              f"nonce {NONCE2}", f"acceptkey c1 {T + 20}",
              f"incoming j2 {A_ACCOUNT} {A_DEVICE} {NONCE2} {T + 22}", f"peer {NUMBER}")
    first = out.index(f"note key-changed c1 {NUMBER}")
    assert out[first - 1] == "jami hangup j1"
    assert "jami accept j1" not in out and "mobile hangup c1" not in out[:first + 1]
    assert out[first + 1] == (f"peer {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} verified origin 2 "
                              f"previous - verified {T - 50} seen {T - 100}-{T - 100}")
    again = out[first + 2:]
    assert again[0].startswith(f"send /ril_0 {NUMBER} ") and NONCE2 in again[0]
    assert again[1:4] == [f"note trying c1 {NUMBER}", "accept yes", "jami accept j2"]
    assert again[4:6] == ["mobile hangup c1", f"note replaced c1 {NUMBER}"]
    # Not verified any more: the old verification was for the old key
    assert again[-1] == (f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} changed origin 0 previous "
                         f"{OTHER_ACCOUNT} verified 0 seen {T - 100}-{T + 22}")


def test_a_changed_key_waits_for_the_person_as_callee(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} {T - 100}",
              offer(), f"ringing c1 {NUMBER} {T}", f"active c1 {T + 3}", f"tick {T + 10}",
              f"acceptkey c1 {T + 20}", f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 22}",
              f"peer {NUMBER}")
    # Ringing and answering start nothing: it is a mobile call until the person decides
    start = out.index("jami start")
    assert f"note key-changed c1 {NUMBER}" in out[:start]
    assert out[start:start + 4] == ["jami start", f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay",
                                    f"note connecting c1 {NUMBER}", "accept yes"]
    assert out[-2] == f"note replaced c1 {NUMBER}"
    assert out[-1] == (f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} changed origin 0 previous "
                       f"{OTHER_ACCOUNT} verified 0 seen {T - 100}-{T + 22}")


def test_a_changed_key_untouched_stays_a_mobile_call(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} {T - 100}",
              offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}", f"encrypt c1 on {T + 2}",
              f"acceptkey c2 {T + 3}", f"ended c1 {T + 30}", f"acceptkey c1 {T + 31}",
              f"peer {NUMBER}")
    assert not [l for l in out if l.startswith("jami call")]
    assert out.count(f"note key-changed c1 {NUMBER}") == 2  # the offer, then the tap
    assert ["encrypt no", "accept no"] == [l for l in out if l.startswith(("encrypt", "accept"))][:2]
    assert out[-2] == "accept no"
    assert out[-1].startswith(f"peer {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} unverified")


def test_another_device_of_the_same_account_is_the_same_key(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {A_ACCOUNT} {OTHER_DEVICE} {T - 100}",
              f"verify {NUMBER} {T - 50}", offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 2}", f"peer {NUMBER}")
    assert not [l for l in out if "key-changed" in l]
    assert out[-1] == (f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} verified origin 2 previous - "
                       f"verified {T - 50} seen {T - 100}-{T + 2}")


def test_the_known_phone_still_gets_through_after_another_key(harness):
    # Whoever read the offer SMS has its nonce: that call is refused and asked about, once, and does
    # not keep the phone with the stored key out
    out = run(harness, LISTEN, f"put {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} no {T - 99}",
              f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 9}",
              f"incoming j2 {'ee' * 20} {A_DEVICE} {NONCE} {T + 10}",
              f"incoming j3 {OTHER_ACCOUNT} {OTHER_DEVICE} {NONCE} {T + 11}")
    assert out[-6:] == ["jami hangup j1", f"note key-changed c1 {NUMBER}", "jami hangup j2",
                        "jami accept j3", "mobile hangup c1", f"note replaced c1 {NUMBER}"]


def test_a_key_replaced_while_the_offer_waits_is_not_called(harness):
    # In Settings the person stored another key since the offer came, or distrusted this one
    for change, note in ((f"put {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} yes {T + 1}", "key-changed"),
                         (f"distrust {NUMBER}", "untrusted")):
        out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", change,
                  f"encrypt c1 on {T + 2}")
        assert out[-4:] == ["mobile answer c1", f"note unencrypted c1 {NUMBER}",
                            f"note {note} c1 {NUMBER}", "encrypt no"]
        assert not [l for l in out if l.startswith("jami call")]


def test_a_key_distrusted_while_the_call_comes_up_is_refused(harness):
    up = [MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}", f"distrust {NUMBER}"]
    out = run(harness, *up, f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 3}", f"peer {NUMBER}")
    assert out[-5:-1] == ["jami hangup j1", "mobile answer c1", f"note unencrypted c1 {NUMBER}",
                          f"note untrusted c1 {NUMBER}"]
    assert " untrusted " in out[-1]
    # The mobile call gone meanwhile: that it failed is all there is to say
    out = run(harness, *up, f"ended c1 {T + 2}", f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 3}")
    assert out[-2:] == ["jami hangup j1", f"note failed c1 {NUMBER}"]


def test_a_forgotten_phone_is_a_new_one(harness):
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"remove {NUMBER}",
              f"answer c1 {T + 2}", f"active c1 {T + 2}")
    assert out[-2:] == ["mobile answer c1", f"note offer-for-call c1 {NUMBER}"]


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
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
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
              f"ringing c2 +15550199 {T}", f"encrypt c1 on {T}", f"encrypt c2 on {T}",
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


# ----- answered elsewhere, hung up, ended -----

def test_answering_in_calls_takes_the_offer(harness):
    # Calls (or a headset's button) answers the mobile call itself: the person agreed all the same
    out = run(harness, MET, LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"active c1 {T + 2}",
              f"tick {T + 8}", f"tick {T + 22}")
    assert out == [
        "jami start", f"note offer-for-call c1 {NUMBER}",
        f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay", f"note connecting c1 {NUMBER}",
        f"jami cancel {NONCE}",
        # Already answered on the mobile network: it just goes on there
        f"note unencrypted c1 {NUMBER}"]


def test_answering_an_outgoing_call_is_no_agreement(harness):
    # The other side answering our call is no reason to call it over Jami: it offered, we did not
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}", f"active c1 {T + 3}")
    assert not any(l.startswith("jami call") for l in out)


def test_hangup_ends_the_encrypted_call(harness):
    out = run(harness, LISTEN, f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 9}", f"ended c1 {T + 9}",
              "hangup c1", "hangup c2", f"jended j1 {T + 60}", "hangup c1")
    assert out[-5:] == ["jami hangup j1", "hangup yes", "hangup no", f"note ended c1 {NUMBER}",
                        "hangup no"]


# ----- how many offers -----

def test_a_call_sends_three_offers_at_most(harness):
    # "Encrypt" on and off again: an SMS each time, which costs money
    taps = [c for i in range(5) for c in (f"encrypt c1 on {T + 2 * i}", f"encrypt c1 off {T + 2 * i + 1}")]
    out = run(harness, f"dial c1 {NUMBER} /ril_0 {T}", *taps)
    assert len([l for l in out if l.startswith("send ")]) == 3
    assert out[-6:] == [f"note not-possible c1 {NUMBER}", "encrypt no", "encrypt yes"] * 2
    # The automatic one counts, and the next call starts anew
    out = run(harness, LISTEN, f"dial c1 {NUMBER} /ril_0 {T}", *taps, f"ended c1 {T + 20}",
              f"dial c2 {NUMBER} /ril_0 {T + 30}", f"encrypt c2 on {T + 31}")
    assert len([l for l in out if l.startswith("send ")]) == 4
    assert out[-1] == "encrypt yes"


# ----- the address book -----

def test_a_slow_address_book_spoils_no_deadline(harness):
    # No answer yet when the person answers: the encrypted call is set up at once, as for no contact,
    # and has its five seconds
    up = [MET, LISTEN, "books slow", f"contact {NUMBER}", offer(), f"ringing c1 {NUMBER} {T}"]
    out = run(harness, *up, f"answer c1 {T + 2}", f"tick {T + 6}", f"books {NUMBER} yes {T + 6}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 6}", "count contacts")
    assert out[-4:] == [f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} relay",
                        f"note connecting c1 {NUMBER}", f"note replaced c1 {NUMBER}", "contacts asked 1"]
    # The answer came while it rang
    out = run(harness, *up, f"books {NUMBER} yes {T + 1}", f"answer c1 {T + 2}")
    assert f"jami call {A_ACCOUNT} {A_DEVICE} {NONCE} direct" in out


def test_an_automatic_offer_waits_for_the_address_book_three_seconds(harness):
    dial = ["books slow", f"dial c1 {NUMBER} /ril_0 {T}"]
    # Its answer sends the offer, once
    out = run(harness, LISTEN, *dial, f"tick {T + 1}", f"books {NUMBER} yes {T + 1}",
              f"books {NUMBER} no {T + 2}", f"tick {T + 9}")
    assert sms_of(out)[76] == 0
    # Without one it goes out as to no contact - or not at all, if only contacts get one
    out = run(harness, LISTEN, *dial, f"tick {T + 2}")
    assert out == []
    out = run(harness, LISTEN, *dial, f"tick {T + 3}", f"books {NUMBER} yes {T + 4}", f"tick {T + 5}")
    assert sms_of(out)[76] == 1
    out = run(harness, "sim /ril_0 auto contacts", *dial, f"tick {T + 3}", f"tick {T + 9}")
    assert out == []
    out = run(harness, "hide off", "sim /ril_0 auto contacts", *dial, f"books {NUMBER} yes {T + 1}")
    assert sms_of(out)[76] == 0
    # The person was faster, or does not want it
    out = run(harness, LISTEN, *dial, f"encrypt c1 on {T + 1}", f"books {NUMBER} yes {T + 1}", f"tick {T + 9}")
    assert sms_of(out)[76] == 1
    out = run(harness, LISTEN, *dial, f"encrypt c1 off {T + 1}", f"tick {T + 9}")
    assert out == ["encrypt yes"]
    out = run(harness, LISTEN, *dial, f"ended c1 {T + 1}", f"books {NUMBER} yes {T + 1}", f"tick {T + 9}")
    assert out == []


@pytest.mark.parametrize("setup", [[f"kind {NUMBER} fixed"], ["hide off"]])
def test_the_address_book_is_left_alone_without_need(harness, setup):
    out = run(harness, LISTEN, *setup, f"dial c1 {NUMBER} /ril_0 {T}", f"ringing c2 {NUMBER} {T}",
              "count contacts")
    assert out[-1] == "contacts asked 0"


def test_a_jami_call_that_replaced_nothing_ends_quietly(harness):
    assert run(harness, LISTEN, f"jended j7 {T}") == []


# ----- keys not trusted, verified keys -----

def test_an_untrusted_key_is_never_used(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T - 100}",
              f"distrust {NUMBER}", f"dial c0 {NUMBER} /ril_0 {T - 10}", f"ended c0 {T - 5}", offer(),
              f"ringing c1 {NUMBER} {T}", f"answer c1 {T + 1}", f"encrypt c1 on {T + 2}")
    # No automatic offer to it, its offer is refused, and a tap says why
    assert not [l for l in out if l.startswith(("send", "jami"))]
    assert out[-3:] == [f"note untrusted c1 {NUMBER}", f"note untrusted c1 {NUMBER}", "encrypt no"]


def test_a_key_distrusted_while_offering_is_refused(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T - 100}",
              f"nonce {NONCE}", f"dial c1 {NUMBER} /ril_0 {T}", f"distrust {NUMBER}",
              f"incoming j1 {A_ACCOUNT} {A_DEVICE} {NONCE} {T + 5}")
    assert out[-2:] == ["jami hangup j1", f"note untrusted c1 {NUMBER}"]
    assert "jami accept j1" not in out


def test_a_verified_key_is_told_as_the_call_goes_over(harness):
    out = run(harness, LISTEN, f"learn {NUMBER} {A_ACCOUNT} {A_DEVICE} {T - 100}",
              f"verify {NUMBER} {T - 50}", offer(), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 2}")
    assert out[-2:] == [f"note replaced c1 {NUMBER}", f"note verified c1 {NUMBER}"]


def test_a_key_added_by_hand(harness):
    out = run(harness, f"put {NUMBER} {A_ACCOUNT} {A_DEVICE} yes {T}", f"peer {NUMBER}",
              f"match {NUMBER} {A_ACCOUNT}", f"match {NUMBER} {OTHER_ACCOUNT}", "match +1555 x",
              f"put {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} no {T + 5}", f"peer {NUMBER}",
              f"distrust {NUMBER}", f"match {NUMBER} {OTHER_ACCOUNT}", "listening")
    assert out[0] == (f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} verified origin 2 previous - "
                      f"verified {T} seen {T}-{T}")
    assert out[1:4] == ["match same", "match other", "match unknown"]
    # Added again: replaced as it is, not verified, the first sighting kept
    assert out[4] == (f"peer {NUMBER} {OTHER_ACCOUNT} {OTHER_DEVICE} unverified origin 2 "
                      f"previous - verified 0 seen {T}-{T + 5}")
    # A key stored by hand is enough to listen for offers
    assert out[5:] == ["distrusted", "match untrusted", "listening"]


# ----- comparing symbols -----

from cryptography.hazmat.primitives import hashes, hmac as chmac  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.x25519 import (  # noqa: E402
    X25519PrivateKey, X25519PublicKey)
from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

MY_SECRET = "a5" * 32
THEIR_SECRET = "5a" * 32
ME = (bytes.fromhex(ME_ACCOUNT), bytes.fromhex(ME_DEVICE))
THEM = (bytes.fromhex(A_ACCOUNT), bytes.fromhex(A_DEVICE))


def x_pub(secret):
    key = X25519PrivateKey.from_private_bytes(bytes.fromhex(secret))
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def x_shared(secret, their_pub):
    return X25519PrivateKey.from_private_bytes(bytes.fromhex(secret)).exchange(
        X25519PublicKey.from_public_bytes(their_pub))


def commitment(pub):
    h = hashes.Hash(hashes.SHA256())
    h.update(pub + b"PocketArch SAS v1 commit")
    return h.finalize()


def derive(shared, initiator, responder, pub_i, pub_r):
    """What both phones compute, written once more with another library (sas.h)"""
    info = b"PocketArch SAS v1" + b"".join(initiator) + b"".join(responder) + pub_i + pub_r
    bits = HKDF(hashes.SHA256(), 32, None, info + b"symbols").derive(shared)
    v = int.from_bytes(bits[:6], "big")
    symbols = [v >> (48 - 6 * (i + 1)) & 63 for i in range(7)]
    return symbols, HKDF(hashes.SHA256(), 32, None, info + b"mac").derive(shared)


def mac(key, initiator, ids):
    h = chmac.HMAC(key, hashes.SHA256())
    h.update(b"PocketArch SAS v1 mac" + (b"I" if initiator else b"R") + b"".join(ids))
    return h.finalize().hex()


# An encrypted call c1 / j1 with the phone of A_ACCOUNT, this phone the one called
CALL_UP = [LISTEN, offer(), f"ringing c1 {NUMBER} {T}", f"encrypt c1 on {T}",
           f"connected j1 {A_ACCOUNT} {A_DEVICE} {T + 2}"]


def msg(text, now=T + 20, account=A_ACCOUNT):
    return f"message {account} {now} {text}"


def test_comparing_started_here_verifies_the_key(harness):
    mine, theirs = x_pub(MY_SECRET), x_pub(THEIR_SECRET)
    symbols, key = derive(x_shared(THEIR_SECRET, mine), ME, THEM, mine, theirs)
    out = run(harness, *CALL_UP, f"key {MY_SECRET}", "symbols c1", f"compare c1 {T + 10}",
              f"compare c1 {T + 11}", msg(f"key {theirs.hex()}"), "symbols c1",
              f"confirm c1 yes {T + 30}", f"confirm c1 yes {T + 31}",
              msg(f"mac {mac(key, False, THEM)}", T + 32), f"peer {NUMBER}", "symbols c1")
    start = out.index("symbols none")
    assert out[start + 1:start + 4] == [f"jami send {A_ACCOUNT} commit {commitment(mine).hex()}",
                                        "compare yes", "compare yes"]
    assert out[start + 4:start + 7] == [f"jami send {A_ACCOUNT} reveal {mine.hex()}",
                                        f"note symbols c1 {NUMBER}",
                                        "symbols " + " ".join(map(str, symbols))]
    assert out[start + 7:start + 10] == [f"jami send {A_ACCOUNT} mac {mac(key, True, ME)}",
                                         "confirm yes", "confirm yes"]
    assert out[start + 10] == f"note verified c1 {NUMBER}"
    assert out[start + 11].startswith(f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} verified origin 0 "
                                      f"previous - verified {T + 32}")
    assert out[-1] == "symbols none"


def test_comparing_asked_by_the_other_phone(harness):
    mine, theirs = x_pub(MY_SECRET), x_pub(THEIR_SECRET)
    symbols, key = derive(x_shared(MY_SECRET, theirs), THEM, ME, theirs, mine)
    # Their MAC may come before their key is revealed: kept until the symbols are there
    out = run(harness, *CALL_UP, f"key {MY_SECRET}", msg(f"commit {commitment(theirs).hex()}"),
              msg(f"mac {mac(key, True, THEM)}"), msg(f"reveal {theirs.hex()}"), "symbols c1",
              f"confirm c1 yes {T + 40}", f"peer {NUMBER}")
    start = out.index(f"jami send {A_ACCOUNT} key {mine.hex()}")
    assert out[start + 1:start + 4] == [f"note compare-request c1 {NUMBER}",
                                        f"note symbols c1 {NUMBER}",
                                        "symbols " + " ".join(map(str, symbols))]
    assert out[start + 4:start + 7] == [f"jami send {A_ACCOUNT} mac {mac(key, False, ME)}",
                                        f"note verified c1 {NUMBER}", "confirm yes"]
    assert " verified origin 0 " in out[-1]


def test_symbols_that_differ_distrust_the_key(harness):
    theirs = x_pub(THEIR_SECRET)
    out = run(harness, *CALL_UP, f"key {MY_SECRET}", f"compare c1 {T + 10}",
              msg(f"key {theirs.hex()}"), f"confirm c1 no {T + 30}", f"peer {NUMBER}",
              f"confirm c1 yes {T + 31}", f"ended c1 {T + 40}", f"jended j1 {T + 40}",
              offer(nonce=NONCE2, now=T + 49, time=T + 49), f"ringing c2 {NUMBER} {T + 50}")
    i = out.index(f"jami send {A_ACCOUNT} cancel mismatch")
    assert out[i + 1:i + 3] == [f"note mismatch c1 {NUMBER}", "confirm yes"]
    assert out[i + 3].startswith(f"peer {NUMBER} {A_ACCOUNT} {A_DEVICE} untrusted")
    assert out[i + 4] == "confirm no"
    # The next offer from that key is refused
    assert out[-1] == f"note untrusted c2 {NUMBER}"


def test_the_other_phone_saw_other_symbols(harness):
    theirs = x_pub(THEIR_SECRET)
    out = run(harness, *CALL_UP, f"key {MY_SECRET}", f"compare c1 {T + 10}",
              msg(f"key {theirs.hex()}"), msg("cancel mismatch"), f"peer {NUMBER}",
              msg("cancel mismatch"))
    assert out[-2] == f"note mismatch c1 {NUMBER}"
    assert " untrusted " in out[-1]


def test_comparing_that_goes_wrong(harness):
    mine, theirs = x_pub(MY_SECRET), x_pub(THEIR_SECRET)
    _, key = derive(x_shared(THEIR_SECRET, mine), ME, THEM, mine, theirs)
    failed = f"note compare-failed c1 {NUMBER}"
    cases = {
        # A key revealed that is not the one committed to
        "reveal": [msg(f"commit {commitment(theirs).hex()}"), msg(f"reveal {mine.hex()}")],
        # A MAC that does not fit
        "mac": [f"compare c1 {T + 10}", msg(f"key {theirs.hex()}"), f"confirm c1 yes {T + 30}",
                msg(f"mac {mac(key, True, THEM)}")],
        # A public key of low order: no shared secret
        "zero": [f"compare c1 {T + 10}", msg(f"key {'00' * 32}")],
        # Garbage and steps out of turn
        "garbage": [f"compare c1 {T + 10}", msg("key nothex")],
        "turn": [f"compare c1 {T + 10}", msg(f"reveal {theirs.hex()}")],
        "twice": [msg(f"commit {commitment(theirs).hex()}"), msg(f"commit {commitment(theirs).hex()}")],
        "theirs": [f"compare c1 {T + 10}", msg("cancel timeout")],
    }
    for name, steps in cases.items():
        out = run(harness, *CALL_UP, f"key {MY_SECRET}", *steps, f"peer {NUMBER}")
        assert failed in out, name
        assert " unverified " in out[-1], name
        sent = [l for l in out if l.startswith(f"jami send {A_ACCOUNT} cancel")]
        assert sent == ([] if name == "theirs" else [f"jami send {A_ACCOUNT} cancel error"]), name


def test_comparing_times_out(harness):
    theirs = x_pub(THEIR_SECRET)
    out = run(harness, *CALL_UP, f"key {MY_SECRET}", f"compare c1 {T + 10}", f"tick {T + 39}",
              f"tick {T + 40}", f"compare c1 {T + 50}", msg(f"key {theirs.hex()}", T + 51),
              f"tick {T + 350}", f"tick {T + 351}")
    assert out.count(f"jami send {A_ACCOUNT} cancel timeout") == 2
    first = out.index(f"jami send {A_ACCOUNT} cancel timeout")
    assert out[first - 1] == "compare yes" and out[first + 1] == f"note compare-failed c1 {NUMBER}"
    assert out[-2:] == [f"jami send {A_ACCOUNT} cancel timeout", f"note compare-failed c1 {NUMBER}"]


def test_both_start_at_once(harness):
    theirs = x_pub(THEIR_SECRET)
    # Our device id (22…) is lower than theirs (bb…): ours stands, theirs is dropped
    out = run(harness, *CALL_UP, f"key {MY_SECRET}", f"compare c1 {T + 10}",
              msg(f"commit {commitment(theirs).hex()}"))
    assert out[-1] == "compare yes"
    # With a lower device id on their side, this phone answers as responder
    low = "01" * 32
    out = run(harness, MET, LISTEN, offer(device=low), f"ringing c1 {NUMBER} {T}", f"answer c1 {T}",
              f"connected j1 {A_ACCOUNT} {low} {T + 2}", f"key {MY_SECRET}", f"compare c1 {T + 10}",
              msg(f"commit {commitment(theirs).hex()}"))
    assert out[-2:] == [f"jami send {A_ACCOUNT} key {x_pub(MY_SECRET).hex()}",
                        f"note compare-request c1 {NUMBER}"]


def test_comparing_needs_an_encrypted_call(harness):
    out = run(harness, LISTEN, f"compare c1 {T}", f"confirm c1 yes {T}", "symbols c1",
              *CALL_UP[1:], f"confirm c1 yes {T + 3}", msg("hello", T + 4),
              msg(f"commit {'00' * 32}", account=OTHER_ACCOUNT), f"jended j1 {T + 5}",
              msg(f"commit {'00' * 32}", T + 6), f"compare c1 {T + 7}")
    assert out[:3] == ["compare no", "confirm no", "symbols none"]
    assert "confirm no" in out[3:]
    # Nothing goes out for garbage before comparing, from another account, or after the call
    assert not [l for l in out if l.startswith("jami send")]
    assert out[-1] == "compare no"
