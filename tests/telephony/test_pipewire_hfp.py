# PipeWire's hands-free gateway as built (pocketarch-pipewire-audio: pinned commit + our patches, from
# the source cache), with a headset's voice assistant key in mind.
#
# A phone with two SIM slots and one SIM shows the gateway two modems (ofono2mm), the empty slot's
# in state FAILED. The gateway took whichever GetManagedObjects listed first: with the empty slot,
# headsets and cars were told there is no network (+CIND service 0) and their commands got
# ERROR (patch 0005). At boot both are FAILED until the SIM is read: the gateway must take the modem
# with the SIM then, or a car cannot dial until the next restart. modemmanager.c runs in hfp_modem_harness against fake_modemmanager.py.
#
# A headset's AT+BVRA=1 (patch 0004) came after the checks for a modem and its network: without
# them it got ERROR and the voice assistant never heard of it. The gateway's AT command parser
# runs in hfp_bvra_harness against fake_assistant.py, with and without modem and network.
#
# A headset that rings in-band (patch 0003) gets the SCO link while the call rings. The gateway
# announced a dummy call for it (+CIEV: 2,1), so the headset had a call in progress besides the
# ringing one, and its button hung up (AT+CHUP) instead of answering (patch 0006). The dummy
# call next to the modem's calls runs in hfp_dummy_call_harness.
#
# A car or headset that disconnects while ModemManager still has its ATA, ATD, AT+CHUP or AT+VTS is
# forgotten (patch 0007): the reply was written through its freed struct rfcomm. Both parts, built
# with AddressSanitizer, run in hfp_disconnect_harness against fake_modemmanager_calls.py.

import json
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

HERE = Path(__file__).parent
FAKE = HERE / "fake_modemmanager.py"
ASSISTANT = HERE / "fake_assistant.py"
SLOW = HERE / "fake_modemmanager_calls.py"
HEADSET = "00:11:22:33:44:55"  # the harness's device address
REGISTERED, ENABLING, INITIALIZING, UNKNOWN, FAILED = 8, 5, 1, 0, -1
SIM = {"path": "/org/freedesktop/ModemManager1/Modem/0", "device": "/ril_0", "quality": 80}
EMPTY = {"path": "/org/freedesktop/ModemManager1/Modem/1", "device": "/ril_1", "quality": 0}
# What the bluez5 plugin is built with in the package (meson options of build())
CONFIG_H = """\
#define HAVE_BLUEZ_5_BACKEND_NATIVE 1
#define HAVE_BLUEZ_5_BACKEND_NATIVE_MM 1
#define HAVE_BLUEZ_5_BACKEND_HSP_NATIVE 1
#define HAVE_BLUEZ_5_BACKEND_HFP_NATIVE 1
"""


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("pipewire-hfp")
    try:
        r = run_prepare("pocketarch-pipewire-audio", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    yield work / "src" / "pipewire"
    shutil.rmtree(work, ignore_errors=True)


def build(tree, d, name, pkgs, sources=(), flags=()):
    (d / "config.h").write_text(CONFIG_H)
    flags = [f"-I{d}", f"-I{tree}/spa/include", f"-I{tree}/spa/include-private",
             f"-I{tree}/spa/plugins/bluez5", "-lm", *flags]
    return compile_c(d / name, [HERE / "c" / f"{name}.c", *sources], flags=flags, pkgs=pkgs)


@pytest.fixture(scope="module")
def harness(tree, tmp_path_factory):
    return build(tree, tmp_path_factory.mktemp("hfp-modem"), "hfp_modem_harness",
                 ("dbus-1", "ModemManager"))


@pytest.fixture(scope="module")
def bvra(tree, tmp_path_factory):
    return build(tree, tmp_path_factory.mktemp("hfp-bvra"), "hfp_bvra_harness",
                 ("dbus-1", "ModemManager", "bluez"))


@pytest.fixture(scope="module")
def dummy(tree, tmp_path_factory):
    return build(tree, tmp_path_factory.mktemp("hfp-dummy"), "hfp_dummy_call_harness",
                 ("dbus-1", "ModemManager", "bluez"))


@pytest.fixture(scope="module")
def disconnect(tree, tmp_path_factory):
    return build(tree, tmp_path_factory.mktemp("hfp-disconnect"), "hfp_disconnect_harness",
                 ("dbus-1", "ModemManager", "bluez"), [tree / "spa/plugins/bluez5/modemmanager.c"],
                 ["-fsanitize=address", "-fno-omit-frame-pointer"])


class Bus:
    """A dbus-daemon of the test's own: its socket in tmp, nothing activatable."""

    def __init__(self, d):
        if shutil.which("dbus-daemon") is None:
            pytest.skip("no dbus-daemon")
        conf = d / "bus.conf"
        conf.write_text(f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={d / "bus"}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
""")
        self.proc = subprocess.Popen(["dbus-daemon", f"--config-file={conf}", "--nofork", "--print-address"],
                                     stdout=subprocess.PIPE, text=True,
                                     env={"PATH": "/usr/bin:/bin", "HOME": str(d)})
        self.address = self.proc.stdout.readline().strip()
        assert self.address.startswith("unix:"), "dbus-daemon gave no address"

    def stop(self):
        self.proc.send_signal(signal.SIGTERM)
        self.proc.wait(timeout=10)


def run(harness, tmp_path, modems, later=(), ms=800):
    """The gateway's events while the fake ModemManager lists modems (in that order); later: (path,
    state) pairs, the changes that follow one by one. Returns (event lines, number of GetManagedObjects)."""
    bus = Bus(tmp_path)
    log = tmp_path / "calls"
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"log": str(log), "modems": modems, "later": list(later),
                                "delay_ms": 200}))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address}
    fake = subprocess.Popen([sys.executable, "-I", str(FAKE), str(spec)], stdout=subprocess.PIPE,
                            text=True, env=env)
    try:
        assert fake.stdout.readline().strip() == "READY"
        r = subprocess.run([str(harness), str(ms)], capture_output=True, text=True, env=env,
                           timeout=30)
        assert r.returncode == 0, r.stderr
        calls = log.read_text().split() if log.exists() else []
        return r.stdout.split("\n")[:-1], len(calls)
    finally:
        fake.terminate()
        fake.wait(timeout=10)
        bus.stop()


def modem(base, state):
    return {**base, "state": state}


def test_the_sim_slot_is_taken_when_the_empty_slot_comes_first(harness, tmp_path):
    events, listed = run(harness, tmp_path, [modem(EMPTY, FAILED), modem(SIM, REGISTERED)])
    assert f"modem {SIM['path']}" in events
    assert f"modem {EMPTY['path']}" not in events
    assert "service 1" in events and "signal 4" in events
    assert events[-1] == "available 1"
    assert listed == 1


def test_the_sim_slot_is_kept_when_it_comes_first(harness, tmp_path):
    events, _ = run(harness, tmp_path, [modem(SIM, REGISTERED), modem(EMPTY, FAILED)])
    assert [e for e in events if e.startswith("modem ")] == ["modem -", f"modem {SIM['path']}"]
    assert "service 1" in events
    assert events[-1] == "available 1"


def test_a_modem_that_fails_after_it_was_taken_gives_way(harness, tmp_path):
    """Found while still starting up, the empty slot is taken; once it is FAILED the gateway
    lists the modems again and takes the one with the SIM."""
    events, listed = run(harness, tmp_path, [modem(EMPTY, INITIALIZING), modem(SIM, REGISTERED)],
                         later=[(EMPTY["path"], FAILED)])
    modems = [e for e in events if e.startswith("modem ")]
    assert modems == ["modem -", f"modem {EMPTY['path']}", "modem -", f"modem {SIM['path']}"]
    assert listed == 2
    let_go = len(events) - 1 - events[::-1].index("modem -")
    assert "service 1" in events[let_go:] and "service 1" not in events[:let_go]
    assert events[-1] == "available 1"


@pytest.mark.parametrize("order", [(SIM, EMPTY), (EMPTY, SIM)], ids=["SIM first", "empty slot first"])
def test_the_sim_slot_is_taken_once_it_is_ready(harness, tmp_path, order):
    """The phone's boot: both slots FAILED ("SIM missing") when listed, the SIM is read a moment
    later, and the modem registers after that."""
    events, listed = run(harness, tmp_path, [modem(m, FAILED) for m in order],
                         later=[(SIM["path"], ENABLING), (SIM["path"], REGISTERED)])
    assert [e for e in events if e.startswith("modem ")] == ["modem -", f"modem {SIM['path']}"]
    assert listed == 2
    assert events.index("service 1") > events.index(f"modem {SIM['path']}")
    assert events[-1] == "available 1"


def test_the_sim_slot_is_taken_again_after_it_failed(harness, tmp_path):
    """The radio restarts: the only working modem fails, both are FAILED, then it is back."""
    events, _ = run(harness, tmp_path, [modem(SIM, REGISTERED), modem(EMPTY, FAILED)],
                    later=[(SIM["path"], FAILED), (SIM["path"], REGISTERED)])
    assert [e for e in events if e.startswith("modem ")] == [
        "modem -", f"modem {SIM['path']}", "modem -", f"modem {SIM['path']}"]
    assert events[-1] == "available 1"


def test_changes_that_leave_every_modem_failed_list_nothing_again(harness, tmp_path):
    events, listed = run(harness, tmp_path, [modem(SIM, FAILED), modem(EMPTY, FAILED)],
                         later=[(EMPTY["path"], FAILED), (EMPTY["path"], UNKNOWN)])
    assert [e for e in events if e.startswith("modem ")] == ["modem -"]
    assert listed == 1
    assert events[-1] == "available 0"


def test_no_modem_when_the_only_one_failed(harness, tmp_path):
    events, _ = run(harness, tmp_path, [modem(EMPTY, FAILED)])
    assert [e for e in events if e.startswith("modem ")] == ["modem -"]
    assert "service 1" not in events
    assert events[-1] == "available 0"


def headset(bvra, tmp_path, modem_present, network, *commands, assistant=True):
    """The gateway's replies to a headset's commands, and what the voice assistant heard."""
    bus = Bus(tmp_path)
    log = tmp_path / "assistant"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address}
    fake = None
    try:
        if assistant:
            fake = subprocess.Popen([sys.executable, "-I", str(ASSISTANT), str(log)],
                                    stdout=subprocess.PIPE, text=True, env=env)
            assert fake.stdout.readline().strip() == "READY"
        r = subprocess.run([str(bvra), str(int(modem_present)), str(int(network)), *commands],
                           capture_output=True, text=True, env=env, timeout=30)
        assert r.returncode == 0, r.stderr
        replies = dict(line.split(" -> ", 1) for line in r.stdout.splitlines())
        heard = []
        if fake:
            # The signals are on their way when the harness ends; the assistant writes them down
            deadline = time.monotonic() + 5
            want = sum(1 for c in commands if c.startswith("AT+BVRA="))
            while time.monotonic() < deadline:
                heard = log.read_text().splitlines() if log.exists() else []
                if len(heard) >= want:
                    break
                time.sleep(0.05)
            time.sleep(0.2)  # nothing more than expected comes either
            heard = log.read_text().splitlines() if log.exists() else []
        return replies, heard
    finally:
        if fake:
            fake.terminate()
            fake.wait(timeout=10)
        bus.stop()


@pytest.mark.parametrize("modem_present,network", [(False, False), (True, False), (True, True)],
                         ids=["no modem", "modem without network", "modem with network"])
def test_the_headset_key_reaches_the_assistant(bvra, tmp_path, modem_present, network):
    """As on the phone with the empty SIM slot taken (modem, no network): the call commands still
    get ERROR there, voice recognition goes to the assistant all the same."""
    replies, heard = headset(bvra, tmp_path, modem_present, network, "AT+BVRA=1", "AT+BVRA=0", "ATA")
    assert replies["AT+BVRA=1"] == "OK"
    assert replies["AT+BVRA=0"] == "OK"
    assert heard == [f"{HEADSET} on", f"{HEADSET} off"]
    if not network:
        assert replies["ATA"] == "ERROR"


def test_the_headset_learns_when_no_assistant_runs(bvra, tmp_path):
    replies, _ = headset(bvra, tmp_path, False, False, "AT+BVRA=1", assistant=False)
    assert replies["AT+BVRA=1"] == "ERROR"


def test_a_second_start_is_not_passed_on(bvra, tmp_path):
    """The key pressed while the assistant already listens: OK, but no second signal."""
    replies, heard = headset(bvra, tmp_path, True, True, "AT+BVRA=1", "AT+BVRA=1")
    assert replies["AT+BVRA=1"] == "OK"
    assert heard == [f"{HEADSET} on"]


def test_enhanced_voice_recognition_is_left_to_the_parser(bvra, tmp_path):
    """AT+BVRA=2 (enhanced voice recognition) is not offered: the caller answers ERROR."""
    replies, heard = headset(bvra, tmp_path, True, True, "AT+BVRA=2")
    assert replies["AT+BVRA=2"] == "unhandled"
    assert heard == []


# --- the dummy call (patch 0006) ---

CALL_ON, CALL_OFF = "+CIEV: 2,1", "+CIEV: 2,0"
INCOMING, DIALING, NO_SETUP = "+CIEV: 3,1", "+CIEV: 3,2", "+CIEV: 3,0"


def events(dummy, *evs):
    """What the headset is sent per event, in order: [(event, [reply, ...]), ...]."""
    r = subprocess.run([str(dummy), *evs], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = []
    for line in r.stdout.splitlines():
        event, replies = line.split(" -> ", 1)
        out.append((event, replies.split("|") if replies else []))
    assert [e for e, _ in out] == list(evs)
    return out


def test_audio_without_a_call_announces_the_dummy_call(dummy):
    """As before: SCO for audio of its own (the assistant aside) is a call to the headset, so that
    it plays it, and ends with it."""
    assert events(dummy, "acquire", "release") == [("acquire", [CALL_ON]), ("release", [CALL_OFF])]


def test_a_call_ringing_in_band_gets_no_dummy_call(dummy):
    """The ringtone's SCO link comes up while the call rings: the headset hears of the ringing call
    only, so its button answers (ATA); answered, the real call is in progress until it ends."""
    out = events(dummy, "setup=1", "acquire", "ring", "active=1", "setup=0", "active=0", "release")
    assert out == [
        ("setup=1", [INCOMING]),      # the first RING waits for the audio (patch 0003)
        ("acquire", []),
        ("ring", ["RING"]),
        ("active=1", [CALL_ON]),
        ("setup=0", [NO_SETUP]),
        ("active=0", [CALL_OFF]),
        ("release", []),
    ]


def test_no_dummy_call_while_a_call_is_in_progress_or_dialing(dummy):
    out = events(dummy, "setup=2", "active=1", "setup=0", "acquire", "release", "active=0")
    assert out == [("setup=2", [DIALING]), ("active=1", [CALL_ON]), ("setup=0", [NO_SETUP]),
                   ("acquire", []), ("release", []), ("active=0", [CALL_OFF])]


@pytest.mark.parametrize("setup,indicator", [(1, INCOMING), (2, DIALING)], ids=["incoming", "dialing"])
def test_a_dummy_call_gives_way_to_the_modems_call(dummy, setup, indicator):
    """SCO already up (the assistant's microphone, an app) when a call starts: the headset is told
    the dummy has ended before it hears of the call, and releasing SCO later does not end the
    real call for it."""
    out = events(dummy, "acquire", f"setup={setup}", "active=1", "setup=0", "release", "active=0")
    assert out[0] == ("acquire", [CALL_ON])
    assert out[1][1][:2] == [CALL_OFF, indicator]
    assert out[2:] == [("active=1", [CALL_ON]), ("setup=0", [NO_SETUP]), ("release", []),
                       ("active=0", [CALL_OFF])]


def test_a_dummy_call_becomes_the_call_in_progress(dummy):
    """A call in progress without a setup before (the modem reported it at once): the dummy is
    the real call now, and releasing SCO leaves that call."""
    out = events(dummy, "acquire", "active=1", "release", "active=0")
    assert out == [("acquire", [CALL_ON]), ("active=1", [CALL_ON]), ("release", []),
                   ("active=0", [CALL_OFF])]


# --- a hands-free unit that disconnects while its command is open (patch 0007) ---

RINGING, ACTIVE = 3, 4  # MMCallState


def unit(disconnect, tmp_path, call, *steps, delay_ms=300, gone_ms=None):
    """What a hands-free unit is answered per step, and what ModemManager was asked."""
    bus = Bus(tmp_path)
    log, spec = tmp_path / "calls", tmp_path / "spec.json"
    spec.write_text(json.dumps({"log": str(log), "call": call, "delay_ms": delay_ms, "gone_ms": gone_ms}))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address,
           # libdbus keeps its own memory until the end, and a cancelled call its small record
           "ASAN_OPTIONS": "detect_leaks=0"}
    fake = subprocess.Popen([sys.executable, "-I", str(SLOW), str(spec)], stdout=subprocess.PIPE,
                            text=True, env=env)
    try:
        assert fake.stdout.readline().strip() == "READY"
        r = subprocess.run([str(disconnect), *steps], capture_output=True, text=True, env=env, timeout=30)
        assert r.returncode == 0, r.stdout + r.stderr[:3000]
        asked = log.read_text().split() if log.exists() else []
        return [line.split(" -> ", 1)[1] for line in r.stdout.splitlines()], asked
    finally:
        fake.terminate()
        fake.wait(timeout=10)
        bus.stop()


COMMANDS = [(None, "ATD123;", "CreateCall"), (RINGING, "ATA", "Accept"), (RINGING, "AT+CHUP", "Hangup"),
            (ACTIVE, "AT+CHUP", "Hangup"), (ACTIVE, "AT+VTS=5", "SendDtmf")]
ids = ["dial", "answer", "reject", "hang up", "tone"]


@pytest.mark.parametrize("call,command,method", COMMANDS, ids=ids)
def test_a_command_is_answered_when_modemmanager_replies(disconnect, tmp_path, call, command, method):
    known = f"calls={int(call is not None)}"
    replies, asked = unit(disconnect, tmp_path, call, known, "connect", command, "run=600")
    assert replies[-2:] == ["", "OK"]
    assert asked == [method]


@pytest.mark.parametrize("call,command,method", COMMANDS, ids=ids)
def test_a_unit_that_disconnects_with_an_open_command(disconnect, tmp_path, call, command, method):
    """The reply comes after the link is gone; what was asked still happens, and the next unit gets
    neither the other's answer nor an error for its own command."""
    known = f"calls={int(call is not None)}"
    replies, asked = unit(disconnect, tmp_path, call, known, "connect", command, "run=50", "drop",
                          "connect", "run=600", command, "run=600")
    assert replies[-4:] == ["", "", "", "OK"]
    assert asked == [method, method]


def test_a_unit_that_disconnects_before_its_call_goes_away(disconnect, tmp_path):
    """oFono ends the call before ofono2mm returns from Hangup: the call's end answers the AT
    command (patch 0002), unless nobody waits for it any more"""
    steps = ("calls=1", "connect", "AT+CHUP")
    replies, _ = unit(disconnect, tmp_path, ACTIVE, *steps, "calls=0", delay_ms=600, gone_ms=100)
    assert "OK" in replies[-1].split("|")
    replies, asked = unit(disconnect, tmp_path, ACTIVE, *steps, "drop", "connect", "calls=0", "run=700",
                          delay_ms=600, gone_ms=100)
    assert "OK" not in "|".join(replies)
    assert asked[-1:] == ["Hangup"]


@pytest.mark.parametrize("call,packet,method", [
    (None, "ATD123;/ATD456;", "CreateCall"), (RINGING, "ATA/AT+CHUP", "Accept"),
    (ACTIVE, "AT+VTS=1/AT+VTS=2", "SendDtmf")], ids=["dial twice", "answer and hang up", "two tones"])
def test_a_second_command_while_one_is_open(disconnect, tmp_path, call, packet, method):
    """It is refused; the first one's reply still finds its command. Both are forgotten with the unit."""
    known = f"calls={int(call is not None)}"
    replies, asked = unit(disconnect, tmp_path, call, known, "connect", packet, "run=600")
    assert replies[-2:] == ["ERROR", "OK"]
    assert asked == [method]
    replies, _ = unit(disconnect, tmp_path, call, known, "connect", packet, "drop", "run=600")
    assert replies[-1] == ""
