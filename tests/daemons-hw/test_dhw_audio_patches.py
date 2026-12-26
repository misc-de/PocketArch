# audio-hal-bridge on Qualcomm's HAL ("QTI Audio HAL"): it takes no routing= parameter on its
# streams, so the bridge routes them with audio patches, as Android's audio policy does, and the
# output's patch in call mode is what starts a call's voice path there. Other HALs (MediaTek's)
# keep the parameter. The stand-in HAL (c/dhw_audio_harness.c): hal: sets the module open-hal
# finds, its create_audio_patch logs every patch with the handle it was given.

import pytest

from dhw_audio_helpers import (EARPIECE, HEADSET, HEADSET_MIC, MIC, SCO, SCO_MIC, SPEAKER, Bus, audio,  # noqa: F401
                               kv)

QTI = "hal:QTI Audio HAL:0x302:1"


@pytest.fixture(scope="module")
def bus(tmp_path_factory):
    b = Bus(tmp_path_factory.mktemp("bus"))
    yield b.address
    b.stop()


def out_patch(device, patch):
    return f"hal-patch 1:source mix 1 stream -1 -> 1:sink device {device:#x}, patch {patch}"


def in_patch(device, patch):
    return f"hal-patch 1:source device {device:#x} -> 1:sink mix 2 source 1, patch {patch}"


def patches(out):
    return [line for line in out.splitlines() if line.startswith("hal-patch")]


@pytest.mark.parametrize("state,out,inp", [
    # sco headphones mic call call_speaker playing
    ("0:0:0:0:0:0", SPEAKER, MIC),
    ("0:0:0:1:0:0", EARPIECE, MIC),           # call: earpiece
    ("0:0:0:1:1:0", SPEAKER, MIC),            # call on speaker
    ("0:1:1:0:0:0", HEADSET, HEADSET_MIC),
    ("1:1:1:1:1:0", SCO, SCO_MIC),
])
def test_qualcomm_routes_by_patch(audio, state, out, inp):
    r = audio(QTI, "open-hal", f"route:{state}:0")
    # Output (handle 1) to the device, the device to the input (handle 2), no parameter
    assert patches(r) == [out_patch(out, 0), in_patch(inp, 0)]
    assert "routing=" not in r
    assert kv(r)["routed"].startswith(f"{out:#x} speaker={int(out == SPEAKER)}")


def test_a_patch_only_for_a_change(audio):
    """The same route again makes no patch (in a call each one switches the call's devices anew);
    call mode beginning or ending makes both anew, on the patches made first."""
    r = audio(QTI, "open-hal",
              "route:0:0:0:0:0:0:0",   # speaker, microphone: new patches 1 and 2
              "route:0:0:0:0:0:0:0",   # nothing changed
              "route:0:0:0:1:1:0:0",   # call on the speaker: same devices, call mode
              "route:0:0:0:1:0:0:0",   # the earpiece: the output only
              "route:0:0:0:1:0:0:0",   # nothing changed
              "route:0:0:0:0:0:0:0")   # normal mode again
    assert patches(r) == [out_patch(SPEAKER, 0), in_patch(MIC, 0),
                          out_patch(SPEAKER, 1), in_patch(MIC, 2),
                          out_patch(EARPIECE, 1),
                          out_patch(SPEAKER, 1), in_patch(MIC, 2)]


@pytest.mark.parametrize("refused", [1, 2])
def test_a_refused_patch_is_tried_again(audio, refused):
    # fail:patch*1 refuses the output's, *2 the input's as well; the next route tries them again
    r = audio(QTI, "open-hal", f"fail:patch*{refused}", "route:0:0:0:0:0:0:0", "route:0:0:0:0:0:0:0",
              "route:0:0:0:0:0:0:0")
    again = [out_patch(SPEAKER, 0)] + ([in_patch(MIC, 0)] if refused == 2 else [])
    assert patches(r) == [out_patch(SPEAKER, 0), in_patch(MIC, 0)] + again
    assert f"log output patch to {SPEAKER:#x} refused (-22)" in r
    assert (f"log input patch to {MIC:#x} refused (-22)" in r) == (refused == 2)


@pytest.mark.parametrize("hal", [
    "hal:fake primary:0x300:1",     # another vendor's HAL (MediaTek's)
    "hal:QTI Audio HAL:0x200:1",    # older device API than 3.0
    "hal:QTI Audio HAL:0x302:0",    # no create_audio_patch
])
def test_other_hals_keep_the_routing_parameter(audio, hal):
    r = audio(hal, "open-hal", "route:0:0:0:1:0:0:0")
    assert patches(r) == []
    assert f"out routing={EARPIECE}" in r and f"in routing={MIC}" in r


def test_a_call_on_qualcomm_starts_with_its_patch(audio, bus):
    """GNOME Calls' call mode: the HAL is in call mode first, then the output's patch to the
    earpiece follows, which is where Qualcomm's HAL starts the call's voice path."""
    r = audio.main(["dbus-wait", "dbus:SelectMode:(uint32 1,)", "barrier", "sigterm"], QTI, bus=bus)
    lines = r.stdout.splitlines()
    assert r.returncode == 0 and lines[-1] == "main=0"
    assert "routing=" not in r.stdout
    # Nothing played before: the streams' first patches are the call's
    assert patches(r.stdout) == [out_patch(EARPIECE, 0), in_patch(MIC, 0)]
    assert lines.index("set-mode=2") < lines.index(out_patch(EARPIECE, 0))


# ---- Hands-free: the HAL opens Bluetooth SCO only once it knows the devices are connected ----

from test_dhw_audio_bt import HEADSET, RING_TO_SCO, TO_SCO, after_all  # noqa: E402

CONNECT = [f"hal connect={SCO}", f"hal connect={SCO_MIC - 2**32}"]
DISCONNECT = [f"hal disconnect={SCO}", f"hal disconnect={SCO_MIC - 2**32}"]


@pytest.mark.parametrize("start,end", [
    (TO_SCO, ["call:0:0", "idle", "timeouts", "fire:1500"]),
    (RING_TO_SCO, ["remove:85", "idle", "timeouts", "fire:2000", "idle", "fire:1500"]),
])
def test_qualcomm_hands_free_connects_the_sco_devices(audio, start, end):
    lines = audio(QTI, *HEADSET, *start, *end).splitlines()
    # Both devices as Android's audio policy names them (the input as a signed int), before the
    # codec, BT_SCO and the streams on SCO, then the patches to SCO
    i = lines.index(CONNECT[0])
    assert lines[i:i + 5] == [*CONNECT, "hal bt_wbs=on", "hal BT_SCO=on",
                              "open-out 0x10 handle=1 flags=0x2 rate=48000 mask=0x3 format=0x1"]
    assert after_all(lines, i, [out_patch(SCO, 0), in_patch(SCO_MIC, 0)])
    # Back on the phone: gone again after BT_SCO, before the phone's streams
    j = lines.index(DISCONNECT[0])
    assert j > i and lines[j - 1] == "hal BT_SCO=off" and lines[j + 1] == DISCONNECT[1]
    assert lines[j + 2].startswith("open-out 0x2 ")
    # The patches made for SCO are moved, not made anew
    assert after_all(lines, j, [out_patch(SPEAKER, 1), in_patch(MIC, 2)])
    assert sum(line.startswith(("hal connect=", "hal disconnect=")) for line in lines) == 4


def test_qualcomm_disconnects_when_sco_cannot_be_opened(audio):
    # The HAL has no SCO output: the bridge stays on the phone and takes the devices back
    lines = audio(QTI, "fail:open_out:0x10", *HEADSET, *TO_SCO).splitlines()
    i = lines.index(CONNECT[0])
    assert "audio-hal-bridge: no HAL streams on Bluetooth SCO, staying on the phone" in lines
    assert after_all(lines, i, ["hal BT_SCO=off", *DISCONNECT])


def test_other_hals_get_no_connection(audio):
    out = audio(*HEADSET, *TO_SCO, "call:0:0", "idle", "timeouts", "fire:1500")
    assert "hal BT_SCO=on" in out and "hal BT_SCO=off" in out
    assert "hal connect=" not in out and "hal disconnect=" not in out
