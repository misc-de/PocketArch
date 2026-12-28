# waydroid-plinius-media-key: the voice assistant pauses what an Android app plays through it (pkexec).
# waydroid is a stub whose status comes from FAKE_STATE; `waydroid shell` runs its script on this
# computer with stubs of Android's dumpsys and cmd. test_apps_waydroid_mpris.py has `watch` at work.

import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, load_script

DIR = PKG / "pocketarch-waydroid"
HELPER = "/usr/lib/waydroid-plinius/waydroid-plinius-media-key"

WAYDROID = r'''
case "$1" in
status)
	[ -n "$FAKE_STATE" ] && printf 'Session:\tRUNNING\nContainer:\t%s\n' "$FAKE_STATE"
	exit 0 ;;
container) [ -z "$FAKE_UNFREEZE_FAILS" ]; exit ;;
shell) shift 2; exec "$@" ;;
esac
'''


@pytest.fixture
def tool(fake_bin, monkeypatch):
    mod = load_script(DIR / "waydroid-plinius-media-key")
    fake_bin.stub("waydroid", WAYDROID)
    fake_bin.stub("dumpsys", 'printf "%s\\n" "$FAKE_SESSIONS"')
    fake_bin.stub("cmd", '[ -z "$FAKE_CMD_FAILS" ] && echo "noise of Android"')
    monkeypatch.setenv("PATH", fake_bin.env()["PATH"])
    monkeypatch.setenv("FAKE_STATE", "RUNNING")
    monkeypatch.setenv("FAKE_SESSIONS", session("PLAYING(3)"))
    mod.keys = lambda: [c[-1] for c in fake_bin.calls("cmd")]
    mod.thawed = lambda: ["container", "unfreeze"] in fake_bin.calls("waydroid")
    return mod


def session(state):
    return ("  Sessions Stack - have 1 sessions:\n    spotify-media-session com.spotify.music/spotify-media-session\n"
            f"      state=PlaybackState {{state={state}, position=1234, buffered position=0, speed=1.0}}")


@pytest.mark.parametrize("key", ["pause", "play", "next", "previous"])
def test_the_key_reaches_androids_player(tool, key):
    assert tool.main(["x", key]) == 0
    assert tool.keys() == [key] and not tool.thawed()


@pytest.mark.parametrize("state,sent", [("PLAYING(3)", True), ("BUFFERING(6)", True), ("3", True), ("PAUSED(2)", False),
                                        ("2", False), ("NONE(0)", False), ("33", False)])
def test_only_what_plays_is_paused(tool, monkeypatch, state, sent):
    monkeypatch.setenv("FAKE_SESSIONS", session(state))
    assert tool.main(["x", "pause"]) == (0 if sent else 3)
    assert tool.keys() == (["pause"] if sent else [])


def test_a_game_without_a_player_gets_no_pause(tool, monkeypatch):
    monkeypatch.setenv("FAKE_SESSIONS", "  Sessions Stack - have 0 sessions:")
    assert tool.main(["x", "pause"]) == 3 and tool.keys() == []


def test_a_frozen_container_is_thawed_to_play_on_but_not_to_pause(tool, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_STATE", "FROZEN")
    assert tool.main(["x", "pause"]) == 3 and not tool.thawed()
    assert tool.main(["x", "play"]) == 0 and tool.thawed() and tool.keys() == ["play"]
    monkeypatch.setenv("FAKE_UNFREEZE_FAILS", "1")
    assert tool.main(["x", "next"]) == 1 and tool.keys() == ["play"]
    assert "cannot thaw" in capsys.readouterr().err


def test_without_android_there_is_nothing_to_send_to(tool, monkeypatch):
    monkeypatch.setenv("FAKE_STATE", "STOPPED")
    assert tool.main(["x", "play"]) == 3 and tool.keys() == []


@pytest.mark.parametrize("key", ["pause", "play"])
def test_a_key_android_refuses_is_reported(tool, monkeypatch, capsys, key):
    monkeypatch.setenv("FAKE_CMD_FAILS", "1")
    assert tool.main(["x", key]) == 1
    assert f"{key} was not sent" in capsys.readouterr().err


def test_waydroid_not_answering_or_missing_fails(tool, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_STATE", "")
    assert tool.main(["x", "play"]) == 1
    monkeypatch.setenv("PATH", "/nonexistent")
    assert tool.main(["x", "play"]) == 1
    assert capsys.readouterr().err.count("does not answer") == 2 and tool.keys() == []


def test_a_hanging_waydroid_counts_as_failed(tool, fake_bin, monkeypatch):
    fake_bin.stub("waydroid", "exec sleep 5")
    monkeypatch.setattr(tool, "TIMEOUT", 0.2)
    assert tool.main(["x", "pause"]) == 1


def test_only_the_running_android_of_the_caller_is_watched(tool, monkeypatch, capsys):
    shells = []
    monkeypatch.setattr(tool.os, "execvp", lambda *a: shells.append(a))
    now = {"Container": "RUNNING", "Session user": "user(1000)"}
    monkeypatch.setattr(tool, "status", lambda: now)
    monkeypatch.setenv("PKEXEC_UID", "1000")
    tool.main(["x", "watch"])
    assert shells == [("waydroid", ["waydroid", "shell", "--", "sh", "-c", tool.WATCH])]
    for change in ({"Container": "FROZEN"}, {"Session user": "other(1001)"}, {"Session user": ""}):
        monkeypatch.setattr(tool, "status", lambda: {**now, **change})
        assert tool.main(["x", "watch"]) == 3
    monkeypatch.setattr(tool, "status", lambda: now)
    monkeypatch.delenv("PKEXEC_UID")
    assert tool.main(["x", "watch"]) == 3 and len(shells) == 1
    monkeypatch.setenv("PKEXEC_UID", "1000")

    def missing(*_args):
        raise FileNotFoundError(2, "No such file")
    monkeypatch.setattr(tool.os, "execvp", missing)
    assert tool.main(["x", "watch"]) == 1 and "cannot watch" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["stop"], ["record"], ["Pause"], [""], ["play", "next"], ["play; reboot"], ["-h"]])
def test_anything_but_one_of_the_four_keys_is_refused(tool, argv, capsys):
    assert tool.main(["x"] + argv) == 2
    assert "usage:" in capsys.readouterr().err and tool.keys() == []


def test_the_active_user_needs_no_pin_for_it_and_it_is_installed():
    actions = {a.get("id"): a for a in ET.parse(DIR / "org.plinius.waydroid.policy").getroot().findall("action")}
    action = actions["org.plinius.waydroid.media-key"]
    d = action.find("defaults")
    assert (d.findtext("allow_any"), d.findtext("allow_inactive"), d.findtext("allow_active")) == ("no", "no", "yes")
    assert action.find("annotate[@key='org.freedesktop.policykit.exec.path']").text == HELPER
    # The assistant calls it by this path
    assert f'ANDROID_KEYS = "{HELPER}"' in (PKG / "pocketarch-ai" / "plinius-ai-assistant.py").read_text()
