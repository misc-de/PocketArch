# waydroid-plinius-mpris: what an Android app plays as a player of the phone. The bridge runs on a
# private session bus with the real helper (waydroid-plinius-media-key watch) behind a stub of
# pkexec; `waydroid shell` runs its script on this computer with stubs of Android's dumpsys, which
# prints a file, and cmd. The dumps have the format of Android 16 (MediaSessionRecord.dump()).

import os
import re
import sys
import time
import types

import pytest

from conftest import PKG, REPO, load_script

gi = pytest.importorskip("gi")
from gi.repository import Gio, GLib  # noqa: E402

sys.path.insert(0, str(REPO / "tests" / "daemons-hw"))
from dhw_daemon_bus import PrivateBus  # noqa: E402

DIR = PKG / "pocketarch-waydroid"
PLAYER = "org.mpris.MediaPlayer2.Player"
ROOT = "org.mpris.MediaPlayer2"
SPOTIFY = "com.spotify.music"


def session(package=SPOTIFY, state="PLAYING(3)", active="true", actions=0x37, position=61000, updated=0,
            metadata="size=9, description=Blue Monday, New Order, Substance"):
    playback = "null" if state is None else (
        f"PlaybackState {{state={state}, position={position}, buffered position=0, speed=1.0, updated={updated}, "
        f"actions={actions}, custom actions=[Action:mName='Like, mIcon=1, mExtras=null], active item id=3, error=null}}")
    return f"""      tag {package}/tag/12 (userId=0)
        ownerPid=2811, ownerUid=10111, userId=0
        package={package}
        launchIntent=PendingIntent{{1: PendingIntentRecord{{2 {package} startActivity}}}}
        active={active}
        flags=7
        state={playback}
        volumeType=LOCAL, controlType=ABSOLUTE, max=0, current=0, volumeControlId=null
        metadata: {metadata}
        queueTitle=null, size=0
"""


def dump(*sessions, button=SPOTIFY):
    return ("MEDIA SESSION SERVICE (dumpsys media_session)\n\n  Record for full_user=0\n"
            f"    Media button session is {button}/tag/12 (userId=0)\n"
            f"    Sessions Stack - have {len(sessions)} sessions:\n" + "".join(sessions))


@pytest.fixture(scope="module")
def mod():
    return load_script(DIR / "waydroid-plinius-mpris")


# --- what Android prints ---------------------------------------------------------------------------
def test_the_playing_session_is_read(mod):
    m = mod.parse(dump(session()))
    assert (m["package"], m["status"], m["track"]) == (SPOTIFY, "Playing", ("Blue Monday", "New Order", "Substance"))
    assert m["next"] and m["previous"] and m["position"] == 61000


@pytest.mark.parametrize("state,status", [("PAUSED(2)", "Paused"), ("BUFFERING(6)", "Playing"), ("3", "Playing"),
                                          ("SKIPPING_TO_NEXT(10)", "Playing"), ("STOPPED(1)", None), ("NONE(0)", None),
                                          ("ERROR(7)", None), (None, None)])
def test_only_what_plays_or_is_paused_is_a_player(mod, state, status):
    m = mod.parse(dump(session(state=state)))
    assert (m and m["status"]) == status


def test_what_plays_comes_first_then_the_one_with_the_keys(mod):
    paused = [session("org.a", "PAUSED(2)"), session("org.b", "PAUSED(2)")]
    assert mod.parse(dump(*paused, button="org.b"))["package"] == "org.b"
    assert mod.parse(dump(*paused, session("org.c"), button="org.b"))["package"] == "org.c"
    assert mod.parse(dump(*paused, button="null"))["package"] == "org.a"
    assert mod.parse(dump(session(active="false"))) is None
    assert mod.parse(dump(session("../../evil"))) is None
    assert mod.parse("") is None and mod.parse("active=true\nstate=x") is None


def test_an_app_that_cannot_skip_says_so(mod):
    m = mod.parse(dump(session(actions=0x206)))
    assert not m["next"] and not m["previous"]


@pytest.mark.parametrize("text,track", [
    ("size=3, description=Song, One, Two, Album", ("Song", "One, Two", "Album")),
    ("size=1, description=News, null, null", ("News", "", "")),
    ("size=1, description=News", ("News", "", "")),
    ("null", ("", "", ""))])
def test_title_artist_and_album_are_taken_apart(mod, text, track):
    assert mod.described(text) == track


def test_frozen_is_read_from_the_containers_cgroup(mod, tmp_path, monkeypatch):
    events = tmp_path / "cgroup.events"
    monkeypatch.setattr(mod, "CGROUP_EVENTS", str(events))
    assert mod.frozen() is None
    events.write_text("populated 1\nfrozen 0\n")
    assert mod.frozen() is False
    events.write_text("populated 1\nfrozen 1\n")
    assert mod.frozen() is True


# --- on the bus --------------------------------------------------------------------------------------
class Phone:
    """The bridge on a private bus with Android behind it."""

    def __init__(self, mod, tmp, fake_bin):
        self.mod, self.bin, self.bus = mod, fake_bin, PrivateBus(tmp)
        self.events, self.dump = tmp / "cgroup.events", tmp / "dump"
        self.conn, self.client = self.bus.connect(), self.bus.connect()
        self.changes = []
        self.client.signal_subscribe(None, "org.freedesktop.DBus.Properties", "PropertiesChanged", mod.PATH, None,
                                     Gio.DBusSignalFlags.NONE, lambda *a: self.changes.append(a[5].unpack()))
        self.bridge = mod.Bridge(self.conn)

    def android(self, here=True):
        call = GLib.Variant("(su)", (self.mod.SESSION, 0)) if here else GLib.Variant("(s)", (self.mod.SESSION,))
        self.client.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                              "RequestName" if here else "ReleaseName", call, None, 0, 5000, None)

    def plays(self, *sessions, **kw):
        new = self.dump.with_suffix(".new")
        new.write_text(dump(*sessions, **kw))
        os.replace(new, self.dump)

    def until(self, what, seconds=15):
        end = time.monotonic() + seconds
        while not what():
            assert time.monotonic() < end, "it never came"
            GLib.MainContext.default().iteration(False) or time.sleep(0.01)

    def call(self, interface, method, params=None):
        got = []

        def done(conn, result):
            try:
                got.append(conn.call_finish(result).unpack())
            except GLib.Error as e:
                got.append(e)
        self.client.call(self.mod.NAME, self.mod.PATH, interface, method, params, None, 0, 5000, None, done)
        self.until(lambda: got)
        return got[0]

    def get(self, name, interface=PLAYER):
        got = self.call("org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (interface, name)))
        return None if isinstance(got, GLib.Error) else got[0]

    def keys(self):
        return [c[-1] for c in self.bin.calls("cmd")]

    def close(self):
        self.android(False)
        self.until(lambda: self.bridge.watch is None)
        if self.bridge.retry:
            GLib.source_remove(self.bridge.retry)
        self.conn.close_sync(None)
        self.client.close_sync(None)
        self.bus.close()


@pytest.fixture
def phone(mod, tmp_path, fake_bin, monkeypatch):
    fake_bin.stub("pkexec", '[ "$1" = --disable-internal-agent ] || exit 127\nshift\nPKEXEC_UID=$(id -u) exec "$@"')
    fake_bin.stub("waydroid", r'''
case "$1" in
status) printf 'Session:\tRUNNING\nContainer:\t%s\nSession user:\tuser(%s)\n' "$(cat "$FAKE_STATE")" "$(id -u)" ;;
container) echo RUNNING >"$FAKE_STATE" ;;
shell) shift 2; exec "$@" ;;
esac
''')
    fake_bin.stub("dumpsys", 'cat "$FAKE_DUMP"')
    fake_bin.stub("cmd", "echo noise of Android")
    fake_bin.stub("systemd-run", "")
    monkeypatch.setenv("PATH", fake_bin.env()["PATH"])
    monkeypatch.setenv("FAKE_DUMP", str(tmp_path / "dump"))
    monkeypatch.setenv("FAKE_STATE", str(tmp_path / "state"))
    (tmp_path / "state").write_text("RUNNING\n")
    apps = tmp_path / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / f"waydroid.{SPOTIFY}.desktop").write_text("[Desktop Entry]\nType=Application\nName=Spotify\nExec=true\n")
    launcher = apps / f"waydroid.{SPOTIFY}.desktop"
    real = mod.GioUnix.DesktopAppInfo
    # GLib reads XDG_DATA_HOME once per process: the launcher by its path
    monkeypatch.setattr(mod, "app_info", lambda package: real.new_from_filename(str(launcher))
                        if package == SPOTIFY else None)
    monkeypatch.setattr(mod, "HELPER", str(DIR / "waydroid-plinius-media-key"))
    monkeypatch.setattr(mod, "CGROUP_EVENTS", str(tmp_path / "cgroup.events"))
    monkeypatch.setattr(mod, "RETRY_S", 1)
    ph = Phone(mod, tmp_path, fake_bin)
    ph.events.write_text("populated 1\nfrozen 0\n")
    ph.plays()
    yield ph
    ph.close()


def test_spotify_is_a_player_of_the_phone(phone):
    now = int(time.clock_gettime(time.CLOCK_BOOTTIME) * 1000)
    phone.plays(session(updated=now - 5000))
    phone.android()
    phone.until(lambda: phone.get("PlaybackStatus") == "Playing")
    md = phone.get("Metadata")
    assert (md["xesam:title"], md["xesam:artist"], md["xesam:album"]) == ("Blue Monday", ["New Order"], "Substance")
    assert phone.get("Identity", ROOT) == "Spotify" and phone.get("DesktopEntry", ROOT) == f"waydroid.{SPOTIFY}"
    assert 66_000_000 <= phone.get("Position") < 90_000_000
    assert phone.get("CanGoNext") and not phone.get("CanSeek")

    phone.changes.clear()
    phone.plays(session(metadata="size=9, description=Regret, New Order, Republic", state="PAUSED(2)"))
    phone.until(lambda: phone.changes)
    interface, changed, _ = phone.changes[0]
    assert interface == PLAYER and set(changed) == {"PlaybackStatus", "Metadata"}
    assert changed["Metadata"]["mpris:trackid"] != md["mpris:trackid"]
    assert phone.get("Position") == 61_000_000

    phone.plays()
    phone.until(lambda: phone.get("PlaybackStatus") is None)


def test_the_keys_reach_android_and_the_state_follows_at_once(phone):
    phone.plays(session())
    phone.android()
    phone.until(lambda: phone.get("PlaybackStatus") == "Playing")
    for method, key, status in (("Next", "next", "Playing"), ("Previous", "previous", "Playing"),
                                ("PlayPause", "pause", "Paused"), ("PlayPause", "play", "Playing"),
                                ("Pause", "pause", "Paused"), ("Play", "play", "Playing"), ("Stop", "pause", "Paused")):
        before = len(phone.keys())
        phone.call(PLAYER, method)
        assert phone.get("PlaybackStatus") == status
        phone.until(lambda: len(phone.keys()) > before)
        assert phone.keys()[before:] == [key]
    phone.call(PLAYER, "Seek", GLib.Variant("(x)", (1000,)))
    assert len(phone.keys()) == 7
    # one helper for all of them
    assert [c[1:] for c in phone.bin.calls("waydroid") if c[0] == "container"] == []
    assert len(phone.bin.calls("pkexec")) == 1
    phone.until(lambda: phone.get("PlaybackStatus") == "Playing")  # Android did not pause: its word counts


def test_a_frozen_android_is_thawed_for_play(phone, tmp_path):
    phone.plays(session(state="PAUSED(2)"))
    phone.android()
    phone.until(lambda: phone.get("PlaybackStatus") == "Paused")
    phone.events.write_text("populated 1\nfrozen 1\n")
    (tmp_path / "state").write_text("FROZEN\n")
    phone.call(PLAYER, "Play")
    phone.until(lambda: phone.keys() == ["play"])
    assert ["container", "unfreeze"] in phone.bin.calls("waydroid")


def test_the_helper_waits_for_android_and_comes_back(phone):
    phone.plays(session())
    phone.events.unlink()
    phone.android()
    phone.until(lambda: phone.bridge.retry)
    assert phone.bin.calls("pkexec") == []
    phone.events.write_text("populated 1\nfrozen 0\n")
    phone.until(lambda: phone.get("PlaybackStatus") == "Playing")
    phone.bridge.watch.force_exit()
    phone.until(lambda: phone.get("PlaybackStatus") is None)
    phone.until(lambda: phone.get("PlaybackStatus") == "Playing")
    phone.android(False)
    phone.until(lambda: phone.get("PlaybackStatus") is None and phone.bridge.watch is None)


def test_the_apps_window_opens_from_a_scope_of_its_own(phone):
    phone.plays(session())
    phone.android()
    phone.until(lambda: phone.get("CanRaise", ROOT))
    phone.call(ROOT, "Raise")
    phone.until(lambda: phone.bin.calls("systemd-run"))
    (args,) = phone.bin.calls("systemd-run")
    assert args[-3:-1] == ["gio", "launch"] and args[-1].endswith(f"waydroid.{SPOTIFY}.desktop")
    phone.plays(session("org.other", metadata="null"))
    phone.until(lambda: phone.get("Identity", ROOT) == "org.other")
    assert not phone.get("CanRaise", ROOT) and phone.get("Metadata")["xesam:title"] == "org.other"
    phone.call(ROOT, "Raise")
    assert len(phone.bin.calls("systemd-run")) == 1


def test_without_pkexec_or_systemd_run_it_goes_on(phone, monkeypatch, capsys):
    monkeypatch.setenv("PATH", "/nonexistent")
    phone.android()
    phone.until(lambda: phone.bridge.retry)
    phone.bridge.key("play")
    phone.bridge.info = types.SimpleNamespace(get_filename=lambda: "spotify.desktop")
    phone.bridge.open_app()
    err = capsys.readouterr().err
    assert "cannot start the helper" in err and "play was not sent" in err and "cannot open the app" in err


def test_a_broken_pipe_to_the_helper_sends_the_key_by_itself(phone):
    phone.plays(session())
    phone.android()
    phone.until(lambda: phone.get("PlaybackStatus") == "Playing")

    def broken(*_args):
        raise GLib.Error("Broken pipe")
    real = phone.bridge.stdin
    phone.bridge.stdin = types.SimpleNamespace(write_all=broken, close=broken)
    phone.bridge.key("next")
    phone.until(lambda: phone.keys() == ["next"])
    assert len(phone.bin.calls("pkexec")) == 2
    phone.bridge.close()
    assert phone.bridge.stdin is None
    real.close(None)
    phone.until(lambda: phone.bridge.watch is None and phone.bridge.retry)
    stream = types.SimpleNamespace(read_bytes_finish=broken)
    phone.bridge.on_read(stream, None, None)
    assert phone.bridge.media is None and phone.bridge.position() == 0


def test_it_runs_on_the_session_bus(mod, monkeypatch):
    started = []
    monkeypatch.setattr(mod, "Gio", types.SimpleNamespace(
        BusType=Gio.BusType, bus_get_sync=lambda kind, _c: started.append(kind) or "bus"))
    monkeypatch.setattr(mod, "Bridge", started.append)
    monkeypatch.setattr(mod.GLib, "MainLoop", lambda: types.SimpleNamespace(run=lambda: started.append("loop")))
    mod.main()
    assert started == [Gio.BusType.SESSION, "bus", "loop"]


def test_an_app_without_a_launcher_has_no_info(mod):
    assert mod.app_info("org.example.none") is None


# --- the package ---------------------------------------------------------------------------------------
def test_it_starts_with_androids_sound_and_is_installed(mod):
    assert "\nWants=waydroid-plinius-mpris.service\n" in (DIR / "pocketarch-android-pulse.service").read_text()
    unit = (DIR / "waydroid-plinius-mpris.service").read_text()
    exe = re.search(r"^ExecStart=(.*)$", unit, re.M)[1]
    assert exe == os.path.dirname(mod.HELPER) + "/waydroid-plinius-mpris"
    assert "NoNewPrivileges=" not in unit  # pkexec
    # The assistant tells Android's player by its track
    assert f'"{mod.TRACK.removesuffix("track/")}"' in (PKG / "pocketarch-ai" / "plinius-ai-assistant.py").read_text()
