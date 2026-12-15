# ofono2mm as built (pinned commit + our patches, from the source cache): what a call's
# StateChanged says (patch 0027). audio-hal-bridge plays its busy tone for "refused or busy" and
# its connected sound for the step from dialing or ringing to active; GNOME Calls takes its text
# from the reason. mm_call.py runs against the stand-in for dbus-next of test_ofono2mm_sim_state.

import asyncio
import sys
import textwrap

import pytest

from conftest import load_script
from prepare_helper import SRCDEST
from test_ofono2mm_sim_state import DBUS_NEXT, tree  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

UNKNOWN, DIALING, RINGING_OUT, RINGING_IN, ACTIVE, TERMINATED = 0, 1, 2, 3, 4, 7
OUTGOING_STARTED, ACCEPTED, ENDED, REFUSED_OR_BUSY = 1, 3, 4, 5


@pytest.fixture(scope="module")
def mm_call(tree, tmp_path_factory):  # noqa: F811
    fake = tmp_path_factory.mktemp("fake-dbus-next")
    (fake / "dbus_next").mkdir()
    for name, text in DBUS_NEXT.items():
        (fake / "dbus_next" / name).write_text(textwrap.dedent(text))
    sys.path.insert(0, str(fake))
    try:
        yield load_script(tree / "ofono2mm" / "mm_call.py", "ofono2mm_mm_call")
    finally:
        sys.path.remove(str(fake))
        for mod in [m for m in sys.modules if m == "dbus_next" or m.startswith("dbus_next.")]:
            del sys.modules[mod]


class VoiceCall:
    """oFono's org.ofono.VoiceCall: its two signals reach whoever connected to them."""

    def on_property_changed(self, handler):
        self.property_changed = handler

    def on_disconnect_reason(self, handler):
        self.disconnect_reason = handler


class Call:
    def __init__(self, mm_call, state=UNKNOWN):
        self.module, self.ofono = mm_call, VoiceCall()
        client = {"ofono_modem": {"/ril_0": object(), "/ril_0/voicecall01": {"org.ofono.VoiceCall": self.ofono}}}
        self.mm = mm_call.MMCallInterface(0, None, client, "/ril_0", None, {}, {}, {})
        self.mm.voicecall = "/ril_0/voicecall01"
        self.mm.props["State"] = mm_call.Variant("i", state)
        self.signals = []
        self.mm.StateChanged = lambda *args: self.signals.append(args)
        asyncio.run(self.mm.init_call())

    def state(self, name):
        asyncio.run(self.ofono.property_changed("State", self.module.Variant("s", name)))

    def end(self, reason):
        # oFono names the reason just before the call's last state
        if reason:
            self.ofono.disconnect_reason(reason)
        self.state("disconnected")


def test_an_outgoing_call_up_to_the_answer(mm_call):
    call = Call(mm_call)
    call.mm.Start()
    call.state("alerting")
    call.state("active")
    call.end("remote")
    assert call.signals == [(DIALING, RINGING_OUT, OUTGOING_STARTED), (RINGING_OUT, ACTIVE, ACCEPTED),
                            (ACTIVE, TERMINATED, ENDED)]


def test_answered_without_ringing(mm_call):
    call = Call(mm_call)
    call.mm.Start()
    call.state("active")
    assert call.signals == [(DIALING, ACTIVE, ACCEPTED)]


@pytest.mark.parametrize("name, state", [("alerting", RINGING_OUT), ("active", ACTIVE)])
def test_start_after_ofono_got_further(mm_call, name, state):
    call = Call(mm_call)
    call.state(name)
    call.mm.Start()
    assert call.mm.props["State"].value == state


@pytest.mark.parametrize("states", [[], ["alerting"]])
@pytest.mark.parametrize("started", [True, False])
def test_busy(mm_call, states, started):
    call = Call(mm_call)
    if started:
        call.mm.Start()
    for state in states:
        call.state(state)
    call.end("busy")
    assert call.signals[-1][1:] == (TERMINATED, REFUSED_OR_BUSY)
    assert call.mm.props["StateReason"].value == REFUSED_OR_BUSY


@pytest.mark.parametrize("reason", ["local", "remote", "network", None])
def test_other_ends_of_an_unanswered_call(mm_call, reason):
    call = Call(mm_call)
    call.mm.Start()
    call.end(reason)
    assert call.signals == [(DIALING, TERMINATED, ENDED)]
    assert call.mm.props["StateReason"].value == ENDED


@pytest.mark.parametrize("state", [RINGING_IN, ACTIVE])
def test_an_incoming_or_answered_call_is_never_busy(mm_call, state):
    call = Call(mm_call, state)
    call.end("busy")
    assert call.signals == [(state, TERMINATED, ENDED)]
