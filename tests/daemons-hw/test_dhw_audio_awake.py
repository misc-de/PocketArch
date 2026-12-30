# audio-hal-bridge keeps the phone awake while sound plays: logind's "sleep" block inhibitor from
# the first transfer until standby, and not for a stream that has been silent for 30 s. The bridge
# runs as a whole (c/dhw_audio_harness.c) on a bus of the test's own with a stand-in logind, which
# notes each request and when the bridge closes the descriptor it got.

import os
import threading
import time

import pytest

from dhw_audio_helpers import Bus, audio  # noqa: F401 (fixture)

gi = pytest.importorskip("gi")
from gi.repository import Gio, GLib  # noqa: E402

XML = """<node><interface name="org.freedesktop.login1.Manager"><method name="Inhibit">
<arg name="what" type="s" direction="in"/><arg name="who" type="s" direction="in"/>
<arg name="why" type="s" direction="in"/><arg name="mode" type="s" direction="in"/>
<arg name="fd" type="h" direction="out"/></method></interface></node>"""
SLEEP = ("sleep", "audio-hal-bridge", "Sound plays", "block")
REFUSED = "audio-hal-bridge: the phone may suspend while sound plays: "


class Logind:
    """org.freedesktop.login1 with Inhibit() only, in a thread with a main context of its own."""

    def __init__(self, address, refuse=False, delay_ms=0):
        self.events, self.refuse, self.delay_ms = [], refuse, delay_ms
        self.context, self.ready = GLib.MainContext.new(), threading.Event()
        self.loop = GLib.MainLoop.new(self.context, False)
        self.thread = threading.Thread(target=self.serve, args=(address,))
        self.thread.start()
        assert self.ready.wait(10)

    def serve(self, address):
        self.context.push_thread_default()
        flags = Gio.DBusConnectionFlags
        bus = Gio.DBusConnection.new_for_address_sync(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION, None, None)
        bus.register_object("/org/freedesktop/login1", Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0],
                            self.on_inhibit, None, None)
        bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                      GLib.Variant("(su)", ("org.freedesktop.login1", 0)), None, 0, 5000, None)
        self.ready.set()
        self.loop.run()
        bus.close_sync(None)
        self.context.pop_thread_default()

    def on_inhibit(self, bus, sender, path, iface, method, params, invocation):
        self.events.append(params.unpack())
        if self.refuse:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "Permission denied")
            return
        if self.delay_ms:
            time.sleep(self.delay_ms / 1000)
        # As logind: the bridge gets the writing end of a pipe, closing it is the release
        mine, theirs = os.pipe()
        fds = Gio.UnixFDList.new_from_array([theirs])
        invocation.return_value_with_unix_fd_list(GLib.Variant("(h)", (0,)), fds)
        source = GLib.unix_fd_source_new(mine, GLib.IOCondition.HUP)
        source.set_callback(self.on_released, mine)
        source.attach(self.context)

    def on_released(self, fd, *_):
        os.close(fd)
        self.events.append("released")
        return False

    def stop(self):
        # What the end of the bridge released is still to be read
        time.sleep(0.2)
        self.loop.quit()
        self.thread.join(10)
        return self.events


@pytest.fixture
def bus(tmp_path):
    b = Bus(tmp_path / "bus")
    yield b.address
    b.stop()


def run(audio, bus, script, **logind):  # noqa: F811
    service = Logind(bus, **logind)
    try:
        r = audio.main([*script, "sigterm"], "compact", bus=bus, system_bus=bus)
    finally:
        events = service.stop()
    assert r.returncode == 0
    return events, r.stdout


def wait(ms=400):
    return f"delay:{ms}:barrier"


def test_nothing_plays(audio, bus):
    assert run(audio, bus, ["dbus-wait", wait()])[0] == []


def test_held_while_sound_plays(audio, bus):
    # The sound starts before the bridge has the system bus: asked for once it is there
    events, _ = run(audio, bus, ["on:hal_output", "dbus-wait", wait(), "off:hal_output", wait(),
                                 "on:hal_earpiece", wait(), "off:hal_earpiece", wait()])
    assert events == [SLEEP, "released", SLEEP, "released"]


def test_a_silent_stream_lets_the_phone_sleep(audio, bus):
    # The app pauses but keeps its stream open; the next sound takes the inhibitor again, and the
    # end of the bridge releases it
    events, _ = run(audio, bus, ["dbus-wait", "on:hal_output", wait(), "stream:hal_output:value:0", wait(),
                                 "stream:hal_output:value:1000", wait()])
    assert events == [SLEEP, "released", SLEEP, "released"]


def test_silence_counts_for_half_a_minute(audio):
    # 85 ms per transfer: 353 of them are 30 s. Transfers 1 to 6 are the warm-up, 7 has the sound
    out = audio("setup", "compact", "at:out-standby:1:async:on:hal_output",
                "at:out-write:7:sync:stream:hal_output:value:0",
                "at:out-write:360:sync:awake", "at:out-write:361:sync:awake",
                "at:out-write:362:sync:stream:hal_output:value:-1", "at:out-write:363:sync:awake",
                "at:out-write:364:sync:awake", "at:out-write:365:sync:quit", "run-playback")
    # What is seen at a transfer is the state after the one before it
    assert [line for line in out.splitlines() if line.startswith("awake=")] == ["awake=1", "awake=0", "awake=0",
                                                                               "awake=1"]


def test_the_sound_ends_before_logind_answers(audio, bus):
    events, _ = run(audio, bus, ["dbus-wait", "on:hal_output", wait(200), "off:hal_output", wait(1000)],
                    delay_ms=500)
    assert events == [SLEEP, "released"]


def test_logind_refuses(audio, bus):
    events, out = run(audio, bus, ["dbus-wait", *["on:hal_output", wait(), "off:hal_output", wait()] * 2], refuse=True)
    # Asked again for the next sound, said once
    assert events == [SLEEP, SLEEP]
    assert out.count(REFUSED) == 1 and "Permission denied" in out
