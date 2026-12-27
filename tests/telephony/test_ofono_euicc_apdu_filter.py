# ofono-sailfish 0001: what may go over the eUICC's ISD-R channel. Open takes only ISD-R AIDs, but
# a command on the opened channel could still leave the ISD-R: SELECT picks another application
# (the USIM) or a file on that channel, MANAGE CHANNEL opens channels past Open, and a CLA byte
# naming another channel (the basic one has the USIM) reaches that one if the modem keeps it.
# Transmit passes only the two commands of an LPA. What lpac sends comes here from lpac's own code
# (libeuicc of the pinned commit, c/lpac_apdu_harness.c); the filter comes from the patch and runs
# in a harness (c/ofono_euicc_apdu_harness.c).

import re
import subprocess
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare
from test_ofono_euicc_access import PATCH, SIM_EUICC, function, new_file

HERE = Path(__file__).parent
ISD_R = "A0000005591010FFFFFFFF8900000100"
USIM = "A0000000871002FF49FF0589000001FF"


@pytest.fixture(scope="module")
def source():
    return new_file(PATCH, SIM_EUICC)


@pytest.fixture(scope="module")
def harness(source, tmp_path_factory):
    d = tmp_path_factory.mktemp("ofono-euicc-apdu")
    defines = "\n".join(re.findall(r"^#define INS_\w+ .*$", source, re.M))
    (d / "euicc_apdu_code.c").write_text(
        defines + "\n" + function(source, "static gboolean apdu_allowed(int channel,"))
    return compile_c(d / "harness", [HERE / "c" / "ofono_euicc_apdu_harness.c"],
                     flags=[f"-I{d}", "-fsanitize=address,undefined"], pkgs=["glib-2.0"])


@pytest.fixture(scope="module")
def lpac(tmp_path_factory):
    work = tmp_path_factory.mktemp("lpac-apdu")
    try:
        r = run_prepare("lpac", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    euicc = work / "src" / "lpac" / "euicc"
    return compile_c(work / "harness",
                     [HERE / "c" / "lpac_apdu_harness.c", euicc / "euicc.c", euicc / "interface.c"],
                     flags=[f"-I{euicc}", "-Wno-unused-parameter"], pkgs=[])


def allowed(harness, channel, *apdus):
    args = [a for apdu in apdus for a in (str(channel), apdu)]
    r = subprocess.run([str(harness), *args], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0, r.stderr
    answers = r.stdout.split()
    assert len(answers) == len(apdus)
    return all(a == "allowed" for a in answers) if len(set(answers)) == 1 else answers


@pytest.mark.parametrize("channel", [1, 2, 3, 4, 7, 15, 19])
@pytest.mark.parametrize("request_len", [1, 5, 120, 121, 700])
def test_everything_lpac_sends_passes(harness, lpac, channel, request_len):
    # A request of that length on that channel, the answer in three parts (61 xx twice)
    r = subprocess.run([str(lpac), str(channel), str(request_len), "2"], capture_output=True,
                       text=True, timeout=10)
    assert r.returncode == 0, r.stdout + r.stderr
    sent = r.stdout.split()
    blocks = -(-request_len // 120)
    # A chain of STORE DATA, each block followed by GET RESPONSE twice
    assert [apdu[2:4] for apdu in sent] == ["E2", "C0", "C0"] * blocks
    assert [apdu[4:8] for apdu in sent[::3]] == [f"11{n:02X}" for n in range(blocks - 1)] + [
        f"91{blocks - 1:02X}"]
    assert allowed(harness, channel, *sent) is True


@pytest.mark.parametrize("channel,cla", [
    (1, "80"), (1, "00"),         # the basic channel, where the USIM is selected
    (1, "82"), (2, "81"),         # another logical channel
    (1, "01"),                    # not a command of GlobalPlatform: UPDATE RECORD, APPEND RECORD
    (1, "85"), (1, "91"),         # secure messaging, chaining: nothing lpac sends
    (4, "80"), (4, "40"), (5, "C1"),
    (1, "FF"),                    # no class at all (PPS)
])
def test_a_cla_lpac_does_not_send_is_refused(harness, channel, cla):
    assert not allowed(harness, channel, f"{cla}E2910003BF2D00")


@pytest.mark.parametrize("apdu", [
    f"01A4040010{USIM}", f"81A4040010{USIM}00",     # SELECT the USIM by its AID
    "01A40004023F00", "81A40804047F206F07",         # the MF, a file by its path
    f"81A4040010{ISD_R}",         # not even the ISD-R again: Open has selected it
    "8170000001", "0170800100", "8170000100",       # MANAGE CHANNEL
    "0188008110" + "00" * 16,     # AUTHENTICATE
    "01B0000000", "01B2010400",   # READ BINARY, READ RECORD
    "81F2000000", "81CA005A00",   # STATUS, GET DATA
    "012C000100", "0120000108" + "31" * 8,          # UNBLOCK PIN, VERIFY PIN
])
def test_every_other_command_is_refused(harness, apdu):
    assert not allowed(harness, 1, apdu)


@pytest.mark.parametrize("apdu", ["", "81", "81E2", "81E29100"])
def test_a_short_apdu_is_refused(harness, apdu):
    assert not allowed(harness, 1, apdu)


def test_transmit_asks_the_filter_before_the_driver(source):
    body = function(source, "static DBusMessage *euicc_transmit(")
    check = body.index("if (!apdu_allowed(channel, apdu, apdu_len)) {")
    assert body.index("if (!channel_known(euicc, channel) || apdu_len < 5)") < check
    assert check < body.index("req = request_new(euicc, msg, channel);")
    refusal = body[check:].split("}", 1)[0]
    assert "return __ofono_error_access_denied(msg);" in refusal
    # The journal gets the command's head, not its data
    assert 'apdu[0], apdu[1], apdu[2], channel);' in refusal
