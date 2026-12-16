# plinius-screentime: the daily limit (notifications, the gray screen) and the break reminders of
# GNOME Settings' Wellbeing page. Clocks, timers and the session's services are faked; the D-Bus
# calls are checked against the interfaces (gdbus' own introspection for phoc's is in
# test_desktop_phoc_grayscale.py).

import datetime
import os
import types

import pytest

import desktop_fakes as fakes
from conftest import PKG, load_script

SCREENTIME = PKG / "pocketarch-screentime" / "plinius-screentime.py"
MIN = 60
HOUR = 3600


def at(hour, minute=0, day=15):
    return datetime.datetime(2026, 12, day, hour, minute).timestamp()


@pytest.fixture
def mod(monkeypatch):
    m = load_script(SCREENTIME, "plinius_screentime_limits_under_test")
    m.GLib = fakes.FakeGLib()
    clock = types.SimpleNamespace(t=at(12), boot=5000.0)
    monkeypatch.setattr(m.time, "time", lambda: clock.t)
    monkeypatch.setattr(m.time, "clock_gettime", lambda _which: clock.boot)
    m.clock = clock
    return m


class Settings:
    def __init__(self, **values):
        self.values = {k.replace("_", "-"): v for k, v in values.items()}
        self.children = {}
        self.handlers = []

    def __getitem__(self, key):
        return self.values[key]

    get_boolean = get_uint = get_strv = __getitem__

    def get_child(self, name):
        return self.children[name]

    def connect(self, signal, handler):
        assert signal == "changed"
        self.handlers.append(handler)

    def set(self, **values):
        self.values.update({k.replace("_", "-"): v for k, v in values.items()})
        for handler in self.handlers:
            handler(self, next(iter(values)))


class FakeDesktop:
    def __init__(self):
        self.shown = {}
        self.log = []
        self.next_id = 1
        self.fds = []

    def notify(self, title, body, actions=(), handler=None, silent=False):
        nid, self.next_id = self.next_id, self.next_id + 1
        self.shown[nid] = types.SimpleNamespace(title=title, body=body, actions=dict(actions),
                                                handler=handler, silent=silent)
        self.log.append(title)
        return nid

    def close(self, nid):
        self.shown.pop(nid, None)

    def answer(self, action):
        """The user's answer to the one notification there is."""
        (nid,) = self.shown
        self.shown.pop(nid).handler(action)

    def titles(self):
        return [n.title for n in self.shown.values()]

    def lock(self):
        self.log.append("lock")

    def signal_end(self, sound):
        self.log.append(("end", sound))

    def set_grayscale(self, enabled):
        self.log.append(("gray", enabled))

    def stay_awake(self):
        fd = os.open(os.devnull, os.O_RDONLY)
        self.fds.append(fd)
        return fd

    def open_settings(self):
        self.log.append("settings")

    def awake(self):
        """Whether a break still holds the phone awake."""
        try:
            return bool(self.fds) and bool(os.fstat(self.fds[-1]))
        except OSError:
            return False


def wait(mod):
    """Lets the one timer there is run out and tells how long that took."""
    (sid,) = mod.GLib.sources
    secs = mod.GLib.sources[sid][1]
    mod.clock.t += secs
    mod.clock.boot += secs
    assert mod.GLib.fire(sid) is False
    return secs


def spend(mod, secs):
    mod.clock.t += secs
    mod.clock.boot += secs


# ----- the day and its screen time -----

def test_a_day_starts_at_three(mod):
    assert mod.day_start(at(12)) == at(3)
    assert mod.day_start(at(3)) == at(3)
    assert mod.day_start(at(2, 59)) == at(3, day=14)
    assert mod.day_end(at(12)) == at(3, day=16)
    assert mod.day_end(at(1)) == at(3)


def test_used_since(mod):
    def e(new, t):
        return {"oldState": 1 - new, "newState": new, "wallTimeSecs": int(t)}

    start, now = at(3), at(12)
    assert mod.used_since([], start, now) == 0
    entries = [e(1, at(20, day=14)), e(0, at(21, day=14)),   # yesterday
               e(1, at(2)), e(0, at(4)),                     # over the start: one hour of it
               e(1, at(8)), e(0, at(8, 30))]
    assert mod.used_since(entries, start, now) == HOUR + 30 * MIN
    # One still on
    assert mod.used_since(entries + [e(1, at(11))], start, now) == 2 * HOUR + 30 * MIN
    # On since before the day began
    assert mod.used_since([e(1, at(2))], start, now) == 9 * HOUR
    # What is left of a trimmed history can begin with an end
    assert mod.used_since([e(0, at(4))], start, now) == 0


# ----- the daily limit -----

@pytest.fixture
def limit(mod):
    """Two hours a day, the phone off and not used yet today."""
    settings = Settings(history_enabled=True, daily_limit_enabled=True,
                        daily_limit_seconds=2 * HOUR, grayscale=True)
    history = types.SimpleNamespace(entries=[])
    desk = FakeDesktop()
    daily = mod.DailyLimit(settings, history, desk)
    settings.connect("changed", lambda *_a: daily.update())

    def switch(on):
        history.entries.append({"oldState": int(not on), "newState": int(on),
                                "wallTimeSecs": int(mod.clock.t)})
        daily.set_active(on)
    daily.switch = switch
    daily.set_active(False)
    return daily


def test_the_limit_is_announced_and_turns_the_screen_gray(mod, limit):
    limit.switch(True)
    assert limit.desktop.log == []
    assert wait(mod) == 110 * MIN
    assert limit.desktop.titles() == ["Screen Time Almost Used Up"]
    (n,) = limit.desktop.shown.values()
    assert n.body == "10 minutes left for today"
    assert wait(mod) == 10 * MIN
    # One notification, the earlier one is gone
    assert limit.desktop.titles() == ["Screen Time Limit Reached"]
    (n,) = limit.desktop.shown.values()
    assert n.body == "Today’s screen time is used up. The screen stays gray until tomorrow."
    assert limit.desktop.log[-1] == ("gray", True)
    # Switching the screen off and on doesn't say it again, and it stays gray
    before = list(limit.desktop.log)
    limit.switch(False)
    assert mod.GLib.sources == {}  # nothing wakes the phone
    spend(mod, HOUR)
    limit.switch(True)
    assert limit.desktop.log == before


def test_the_next_day_the_colors_are_back(mod, limit):
    limit.history.entries = [{"oldState": 0, "newState": 1, "wallTimeSecs": int(at(9))}]
    limit.set_active(True)
    assert limit.gray and limit.desktop.titles() == ["Screen Time Limit Reached"]
    # In use over the start of the day: the timer waits for it
    assert wait(mod) == at(3, day=16) - at(12)
    assert limit.desktop.log[-1] == ("gray", False) and limit.desktop.titles() == []
    assert not limit.reached
    # The new day has its own two hours
    assert wait(mod) == 110 * MIN
    assert limit.desktop.titles() == ["Screen Time Almost Used Up"]


def test_the_day_changes_while_the_phone_is_off(mod, limit):
    limit.switch(True)
    spend(mod, 2 * HOUR)
    limit.update()
    assert limit.gray
    limit.switch(False)
    mod.clock.t = at(7, day=16)
    limit.switch(True)
    assert not limit.gray and limit.desktop.titles() == []


def test_started_anew_it_turns_gray_without_saying_so_again(mod, limit):
    limit.started = False
    limit.history.entries = [{"oldState": 0, "newState": 1, "wallTimeSecs": int(at(9))}]
    limit.set_active(True)
    assert limit.desktop.log == [("gray", True)]


def test_changing_the_settings_works_at_once(mod, limit):
    limit.switch(True)
    spend(mod, HOUR)
    limit.settings.set(daily_limit_seconds=30 * MIN)
    assert limit.gray and limit.desktop.titles() == ["Screen Time Limit Reached"]
    limit.settings.set(grayscale=False)
    assert limit.desktop.log[-1] == ("gray", False)
    limit.settings.set(grayscale=True)
    assert limit.desktop.log[-1] == ("gray", True)
    # A longer limit takes all of it back
    limit.settings.set(daily_limit_seconds=2 * HOUR)
    assert limit.desktop.log[-1] == ("gray", False) and limit.desktop.titles() == []
    assert wait(mod) == 50 * MIN
    # So does switching it off
    limit.settings.set(daily_limit_enabled=False)
    assert limit.desktop.titles() == [] and mod.GLib.sources == {}
    limit.settings.set(daily_limit_enabled=True, history_enabled=False)
    assert mod.GLib.sources == {}


def test_without_grayscale_only_the_notification(mod, limit):
    limit.settings.values["grayscale"] = False
    limit.switch(True)
    spend(mod, 2 * HOUR)
    limit.update()
    (n,) = limit.desktop.shown.values()
    assert n.body == "Today’s screen time is used up."
    assert ("gray", True) not in limit.desktop.log


def test_a_limit_shorter_than_the_warning_has_none(mod, limit):
    limit.settings.values["daily-limit-seconds"] = 5 * MIN
    limit.switch(True)
    assert limit.desktop.log == []
    assert wait(mod) == 5 * MIN
    assert limit.desktop.titles() == ["Screen Time Limit Reached"]


def test_little_time_left_is_said_in_minutes(mod, limit):
    limit.switch(True)
    spend(mod, 2 * HOUR - 40)
    limit.update()
    (n,) = limit.desktop.shown.values()
    assert n.body == "1 minute left for today"


def test_tapping_the_notification_opens_the_settings(mod, limit):
    limit.switch(True)
    spend(mod, 2 * HOUR)
    limit.update()
    limit.desktop.answer("default")
    assert limit.desktop.log[-1] == "settings" and limit.notification == 0
    # Swiped away: nothing happens
    limit.settings.set(daily_limit_seconds=3 * HOUR)
    limit.settings.set(daily_limit_seconds=HOUR)
    limit.desktop.answer(None)
    assert limit.desktop.log.count("settings") == 1


def test_phoc_started_anew_gets_gray_again(mod, limit):
    limit.phoc_appeared(None, None, None)
    assert limit.desktop.log == []
    limit.gray = True
    limit.phoc_appeared(None, None, None)
    assert limit.desktop.log == [("gray", True)]


# ----- the breaks -----

def break_settings(duration, interval, **more):
    return Settings(**dict({"duration_seconds": duration, "interval_seconds": interval,
                            "delay_seconds": 3 * MIN, "notify": True, "notify_overdue": True,
                            "play_sound": True, "lock_screen": False}, **more))


@pytest.fixture
def make_breaks(mod):
    def make(*selected):
        settings = Settings(selected_breaks=list(selected))
        settings.children = {"eyesight": break_settings(20, 20 * MIN),
                             "movement": break_settings(5 * MIN, 30 * MIN)}
        mod.Gio = types.SimpleNamespace(Settings=types.SimpleNamespace(new=lambda _s: settings))
        b = mod.Breaks(FakeDesktop())
        b.set_active(True)
        return b
    return make


def test_no_reminders_no_timers(mod, make_breaks):
    b = make_breaks()
    assert mod.GLib.sources == {}
    b.set_active(False)
    b.set_active(True)
    assert mod.GLib.sources == {} and b.desktop.log == []


def test_an_eyesight_break(mod, make_breaks):
    b = make_breaks("eyesight")
    assert wait(mod) == 20 * MIN
    (n,) = b.desktop.shown.values()
    assert n.title == "Time for an Eyesight Break"
    assert n.body == "Look at something far away for 20 seconds."
    assert n.actions == {"take": "Take Break", "delay": "Later", "skip": "Skip"}
    b.desktop.answer("take")
    (n,) = b.desktop.shown.values()
    assert n.title == "Eyesight Break" and n.silent and b.desktop.awake()
    assert "lock" not in b.desktop.log  # the screen stays as it is
    assert wait(mod) == 20
    assert b.desktop.log[-1] == ("end", True)
    assert b.desktop.titles() == [] and not b.desktop.awake()
    assert wait(mod) == 20 * MIN  # and from the start
    assert b.desktop.titles() == ["Time for an Eyesight Break"]


def test_a_movement_break_locks_the_phone(mod, make_breaks):
    b = make_breaks("movement", "eyesight")
    b.kinds["movement"].values["play-sound"] = False
    spend(mod, 31 * MIN)  # both are due: the longer one counts
    b.update()
    (n,) = b.desktop.shown.values()
    assert n.title == "Time for a Movement Break"
    assert n.body == "Put the phone aside and move for 5 minutes."
    b.desktop.answer("take")
    assert b.desktop.log[-1] == "lock" and b.desktop.titles() == [] and b.desktop.awake()
    b.set_active(False)
    assert wait(mod) == 5 * MIN  # it goes on with the phone locked
    assert b.desktop.log[-1] == ("end", False) and not b.desktop.awake()
    assert mod.GLib.sources == {}
    spend(mod, 10 * MIN)
    b.set_active(True)
    assert wait(mod) == 20 * MIN  # both start over
    assert b.desktop.titles() == ["Time for an Eyesight Break"]


def test_back_before_the_end_the_break_comes_later(mod, make_breaks):
    b = make_breaks("movement")
    wait(mod)
    b.desktop.answer("take")
    b.set_active(False)
    spend(mod, MIN)
    b.set_active(True)
    assert not b.desktop.awake() and b.desktop.titles() == []
    assert ("end", True) not in b.desktop.log
    assert wait(mod) == 3 * MIN
    assert b.desktop.titles() == ["Time for a Movement Break"]


def test_later_and_skip(mod, make_breaks):
    b = make_breaks("eyesight")
    wait(mod)
    b.desktop.answer("delay")
    assert b.desktop.titles() == []
    assert wait(mod) == 3 * MIN
    b.desktop.answer("skip")
    assert wait(mod) == 20 * MIN
    b.desktop.answer(None)  # swiped away
    assert wait(mod) == 20 * MIN


def test_no_answer_is_asked_once_more(mod, make_breaks):
    b = make_breaks("eyesight")
    wait(mod)
    assert wait(mod) == 3 * MIN
    assert b.desktop.log == ["Time for an Eyesight Break"] * 2
    assert len(b.desktop.shown) == 1
    assert mod.GLib.sources == {}  # then it just stays
    b.kinds["eyesight"].set(play_sound=False)  # and a change of the settings doesn't repeat it
    assert len(b.desktop.log) == 2


def test_no_second_time_when_switched_off(mod, make_breaks):
    b = make_breaks("eyesight")
    b.kinds["eyesight"].values["notify-overdue"] = False
    wait(mod)
    assert mod.GLib.sources == {} and len(b.desktop.log) == 1


def test_without_notifications(mod, make_breaks):
    b = make_breaks("eyesight")
    b.kinds["eyesight"].values.update({"notify": False, "notify-overdue": False})
    wait(mod)
    assert b.desktop.log == [] and mod.GLib.sources == {}


def test_a_longer_break_takes_the_place_of_a_shorter_one(mod, make_breaks):
    b = make_breaks("eyesight", "movement")
    assert wait(mod) == 20 * MIN
    assert wait(mod) == 3 * MIN  # asked once more
    assert wait(mod) == 7 * MIN
    assert b.desktop.titles() == ["Time for a Movement Break"]
    # Skipping it skips both
    b.desktop.answer("skip")
    assert b.due() == [] and wait(mod) == 20 * MIN


def test_the_phone_left_alone_counts_as_a_break(mod, make_breaks):
    b = make_breaks("eyesight", "movement")
    spend(mod, 19 * MIN)
    b.set_active(False)
    assert mod.GLib.sources == {}
    spend(mod, 30)
    b.set_active(True)
    # Long enough for the eyes, not for moving
    assert wait(mod) == 30 * MIN - 19 * MIN - 30
    assert b.desktop.titles() == ["Time for a Movement Break"]
    # Put away while it is due: the notification goes, and comes back with the user
    b.set_active(False)
    assert b.desktop.titles() == []
    spend(mod, MIN)
    b.set_active(True)
    assert b.desktop.titles() == ["Time for a Movement Break"]
    b.set_active(False)
    spend(mod, 5 * MIN)
    b.set_active(True)
    assert b.desktop.titles() == []


def test_the_same_state_again_changes_nothing(mod, make_breaks):
    b = make_breaks("eyesight")
    sources = dict(mod.GLib.sources)
    b.set_active(True)
    assert mod.GLib.sources == sources


def test_switching_reminders_off_ends_them(mod, make_breaks):
    b = make_breaks("eyesight", "movement")
    wait(mod)
    b.settings.set(selected_breaks=["movement"])
    assert b.desktop.titles() == []
    assert wait(mod) == 10 * MIN  # the other one goes on as before
    b.desktop.answer("take")
    b.settings.set(selected_breaks=[])
    assert not b.desktop.awake() and mod.GLib.sources == {} and b.taking is None


def test_an_eyesight_break_that_locks(mod, make_breaks):
    b = make_breaks("eyesight")
    b.kinds["eyesight"].values["lock-screen"] = True
    wait(mod)
    b.desktop.answer("take")
    assert b.desktop.log[-1] == "lock"


def test_a_break_without_an_inhibitor(mod, make_breaks):
    b = make_breaks("eyesight")
    b.desktop.stay_awake = lambda: None
    wait(mod)
    b.desktop.answer("take")
    assert wait(mod) == 20 and b.desktop.log[-1] == ("end", True)


@pytest.mark.parametrize("kind, secs, text", [
    ("eyesight", 1, "Look at something far away for 1 second."),
    ("eyesight", 120, "Look at something far away for 2 minutes."),
    ("movement", 90, "Put the phone aside and move for 90 seconds."),
    ("movement", 60, "Put the phone aside and move for 1 minute."),
])
def test_how_long_a_break_takes(mod, kind, secs, text):
    assert mod.break_text(kind, secs) == text


# ----- what the session does, over D-Bus -----

class Bus:
    def __init__(self, reply=None):
        self.reply = reply
        self.calls = []
        self.subscriptions = {}

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, handler):
        assert (sender, iface, path) == ("org.freedesktop.Notifications",
                                         "org.freedesktop.Notifications",
                                         "/org/freedesktop/Notifications")
        self.subscriptions[member] = handler

    def call_sync(self, name, path, iface, method, args, reply_type, *_rest):
        if isinstance(self.reply, Exception):
            raise self.reply
        self.calls.append((name, path, iface, method, args.unpack() if args else None))
        return self.reply

    call_with_unix_fd_list_sync = call_sync

    def emit(self, member, *params):
        self.subscriptions[member](None, None, None, None, member, params)


@pytest.fixture
def desk(mod):
    return mod.Desktop(Bus((7,)), Bus())


def test_notifications(mod, desk):
    answers = []
    assert desk.notify("Title", "Body", [("a", "A"), ("b", "B")], answers.append) == 7
    (name, path, iface, method, args), = desk.session.calls
    assert (name, path, iface, method) == ("org.freedesktop.Notifications",
                                           "/org/freedesktop/Notifications",
                                           "org.freedesktop.Notifications", "Notify")
    assert args == ("Screen Time", 0, "", "Title", "Body", ["a", "A", "b", "B"],
                    {"desktop-entry": "gnome-wellbeing-panel"}, 0)
    desk.session.emit("ActionInvoked", 99, "a")  # another app's
    assert answers == []
    desk.session.emit("ActionInvoked", 7, "a")
    desk.session.emit("NotificationClosed", 7, 2)  # follows the action, says nothing new
    assert answers == ["a"]


@pytest.mark.parametrize("reason, answers", [
    (1, []),       # expired
    (2, [None]),   # dismissed, in GNOME's words
    (3, [None]),   # swiped away on Phosh
])
def test_a_notification_closed_by_the_user(mod, desk, reason, answers):
    got = []
    desk.notify("Title", "Body", handler=got.append)
    desk.session.emit("NotificationClosed", 7, reason)
    assert got == answers and desk.notifications == {}


def test_closing_a_notification_is_no_answer(mod, desk):
    got = []
    desk.notify("Title", "Body", handler=got.append, silent=True)
    assert desk.session.calls[0][4][6]["x-phosh-fb-profile"] == "none"
    desk.close(7)
    assert desk.session.calls[-1][3:] == ("CloseNotification", (7,))
    desk.session.emit("NotificationClosed", 7, 3)
    assert got == []
    desk.close(7)
    desk.close(0)
    assert len(desk.session.calls) == 2


def test_the_other_calls(mod, desk):
    desk.lock()
    desk.signal_end(True)
    desk.signal_end(False)
    desk.set_grayscale(True)
    assert desk.session.calls == [
        ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "Lock", None),
        ("org.sigxcpu.Feedback", "/org/sigxcpu/Feedback", "org.sigxcpu.Feedback",
         "TriggerFeedback", ("gnome-wellbeing-panel", "timeout-completed", {}, -1)),
        ("org.sigxcpu.Feedback", "/org/sigxcpu/Feedback", "org.sigxcpu.Feedback",
         "TriggerFeedback",
         ("gnome-wellbeing-panel", "timeout-completed", {"profile": "quiet"}, -1)),
        ("mobi.phosh.Phoc.Grayscale", "/mobi/phosh/Phoc/Grayscale", "mobi.phosh.Phoc.Grayscale",
         "SetEnabled", (True,)),
    ]


def test_staying_awake(mod, desk):
    desk.system.reply = (None, types.SimpleNamespace(get=lambda i: 40 + i))
    assert desk.stay_awake() == 40
    assert desk.system.calls == [
        ("org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
         "Inhibit", ("sleep", "plinius-screentime", "A break is on", "block"))]


def test_what_fails_is_logged(mod, desk, capsys):
    desk.session.reply = desk.system.reply = fakes.gerror("no such service")
    assert desk.notify("Title", "Body") == 0
    assert desk.stay_awake() is None
    desk.set_grayscale(True)
    err = capsys.readouterr().err
    assert "cannot notify: " in err and "cannot keep the phone awake: " in err
    assert "cannot change the colors of the screen: " in err


def test_opening_the_settings(mod, desk, capsys):
    started = []
    mod.GLib.spawn_async = lambda argv, flags: started.append(argv)
    desk.open_settings()
    assert started == [["gnome-control-center", "wellbeing"]]

    def fail(_argv, flags):
        raise fakes.gerror("not installed")
    mod.GLib.spawn_async = fail
    desk.open_settings()
    assert "cannot open the Settings: " in capsys.readouterr().err
