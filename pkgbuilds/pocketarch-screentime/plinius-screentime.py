#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""plinius-screentime: what is behind the Wellbeing page of the Settings: screen time, the daily limit
and the break reminders.

The page only reads and draws ~/.local/share/gnome-shell/session-active-history.json. GNOME Shell
writes that file (js/misc/timeLimitsManager.js), so under Phosh it never came to exist and the page
stayed empty. This writes the same file in the same format: a JSON array of
{"oldState", "newState", "wallTimeSecs"} with the states 0 inactive and 1 active, wallTimeSecs not
decreasing, kept for 14 weeks. As in the Shell, the switch history-enabled of
org.gnome.desktop.screen-time-limits turns it off and deletes the history.

The phone counts as in use while the display is on and not locked, as on Android. The Shell's own
signals would not do: nothing sets logind's IdleHint here, and plinius-suspend suspends past logind,
so PrepareForSleep never comes. A phone only suspends with the display off, which already ended
the active phase.

- Display: com.nokia.mce on the system bus (plinius-mce). The always-on display counts as off.
- Lock: logind's LockedHint of the session in front on seat0, which Phosh sets with its lock screen
  (its org.gnome.ScreenSaver only says whether the display is off). While Phosh or plinius-mce is
  missing, the phone counts as not in use: a restart of the shell shows the lock screen anyway.

A phase has to end in the file, or the page would count the time until the next start as use. That
happens at SIGTERM. For a crash or a power cut, the file's modification time is renewed once a
minute during a phase and ends it at the next start.

The page's other switches are GNOME Shell's work as well, so this does it:

- Daily limit: a notification ten minutes before today's screen time is used up and one when it is.
  With "Grayscale" phoc then takes the colors off the screen (mobi.phosh.Phoc.Grayscale). A day
  starts at 3 in the morning, as in the Shell.
- Break reminders: after the interval a notification with "Later", "Skip" and "Take Break". Leaving
  the phone alone for as long as the break takes counts as one, so nobody who just came back is
  sent away again. A movement break locks the phone; a sound and a vibration end a break.

Timers only run while the phone is in use or a break is on, they never wake it up.

Runs in the Phosh session (XDG autostart).
"""

import datetime
import gettext
import json
import math
import os
import signal
import sys
import time

from gi.repository import Gio, GLib, GLibUnix

MCE = "com.nokia.mce"
MCE_REQUEST_PATH = "/com/nokia/mce/request"
MCE_REQUEST_IFACE = "com.nokia.mce.request"
MCE_SIGNAL_PATH = "/com/nokia/mce/signal"
MCE_SIGNAL_IFACE = "com.nokia.mce.signal"
SCREENSAVER = "org.gnome.ScreenSaver"
SCREENSAVER_PATH = "/org/gnome/ScreenSaver"
LOGIN = "org.freedesktop.login1"
LOGIN_SEAT = "/org/freedesktop/login1/seat/seat0"
PROPERTIES = "org.freedesktop.DBus.Properties"
SETTINGS_SCHEMA = "org.gnome.desktop.screen-time-limits"
SETTINGS_KEY = "history-enabled"
BREAKS_SCHEMA = "org.gnome.desktop.break-reminders"
NOTIFICATIONS = "org.freedesktop.Notifications"
NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"
GRAYSCALE = "mobi.phosh.Phoc.Grayscale"
GRAYSCALE_PATH = "/mobi/phosh/Phoc/Grayscale"
FEEDBACK = "org.sigxcpu.Feedback"
LOGIND = "org.freedesktop.login1"
APP_ID = "gnome-wellbeing-panel"  # the page in the Settings: its name and icon, its switch for notifications

INACTIVE = 0
ACTIVE = 1
KEEP_SECS = 14 * 7 * 24 * 60 * 60  # HISTORY_THRESHOLD_SECONDS of the Shell
HEARTBEAT_SECS = 60
CALL_TIMEOUT_MS = 2000
DAY_START_HOUR = 3  # of the Shell
WARN_SECS = 10 * 60
NOTIFICATION_EXPIRED = 1  # the reason NotificationClosed gives

EYESIGHT = "eyesight"
MOVEMENT = "movement"

HISTORY_FILE = os.path.join(GLib.get_user_data_dir(), "gnome-shell", "session-active-history.json")

_translation = gettext.translation("plinius-screentime", fallback=True)
_ = _translation.gettext
ngettext = _translation.ngettext


def log(*args):
    print("plinius-screentime:", *args, file=sys.stderr, flush=True)


def valid_entry(entry):
    """The checks the Shell makes when it loads the file, except the order of the times."""
    if not isinstance(entry, dict) or set(entry) != {"oldState", "newState", "wallTimeSecs"}:
        return False
    old, new, secs = entry["oldState"], entry["newState"], entry["wallTimeSecs"]
    return (type(old) is int and type(new) is int and type(secs) is int
            and {old, new} == {INACTIVE, ACTIVE})


def repaired(entries):
    """The entries with strictly increasing times, as the Settings demand them: the Wellbeing page
    rejects the whole file ("Screen Time Unavailable") as soon as one time equals the one before.
    0.1-1 wrote such a pair when a phase of a crashed run had ended within the second it began.
    A phase of no length is left out; any other time going backwards makes the file unusable."""
    kept = []
    for entry in entries:
        if not valid_entry(entry):
            raise ValueError(f"malformed entry {entry!r}")
        if kept and entry["wallTimeSecs"] <= kept[-1]["wallTimeSecs"]:
            if entry["wallTimeSecs"] == kept[-1]["wallTimeSecs"] \
                    and entry["newState"] == kept[-1]["oldState"]:
                kept.pop()  # on and off within a second
                continue
            raise ValueError(f"time going backwards at {entry!r}")
        if kept and entry["oldState"] != kept[-1]["newState"]:
            raise ValueError(f"state not following on at {entry!r}")
        kept.append(entry)
    return kept


class History:
    """The state transitions and their file."""

    def __init__(self, path):
        self.path = path
        self.entries = []

    def load(self):
        """Reads the file and ends a phase that an earlier run left open."""
        try:
            with open(self.path, encoding="utf-8") as f:
                entries = json.load(f)
            modified = int(os.stat(self.path).st_mtime)
            if not isinstance(entries, list):
                raise ValueError("not an array")
            fixed = repaired(entries)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            # Kept for a look: the next store would overwrite it
            log(f"cannot use {self.path}: {e}")
            try:
                os.replace(self.path, self.path + ".corrupt")
            except OSError as e2:
                log("cannot set it aside:", e2)
            return
        self.entries = fixed
        changed = len(fixed) != len(entries)
        if changed:
            log(f"left out {(len(entries) - len(fixed)) // 2} phase(s) of no length")
        now = int(time.time())
        self.trim(now)
        if self.state() == ACTIVE:
            start = self.entries[-1]["wallTimeSecs"]
            end = min(modified, now)
            if end > start:
                self.entries.append({"oldState": ACTIVE, "newState": INACTIVE, "wallTimeSecs": end})
                log(f"ended a phase of an earlier run, {end - start} s")
            else:
                self.entries.pop()  # it ended within the second it began
                log("left out a phase of an earlier run of no length")
            changed = True
        if changed:
            self.store()

    def state(self):
        return self.entries[-1]["newState"] if self.entries else INACTIVE

    def trim(self, now):
        """Drops what is too old, but keeps the last entry as the starting point. Entries in the
        future can only come from a clock that was wrong, and dropping them keeps the times
        increasing."""
        self.entries = [e for e in self.entries if e["wallTimeSecs"] <= now]
        last = self.entries[-1] if self.entries else None
        self.entries = [e for e in self.entries if e["wallTimeSecs"] >= now - KEEP_SECS or e is last]

    def record(self, state):
        now = int(time.time())
        self.trim(now)
        old = self.state()
        if old == state:
            return
        if self.entries and self.entries[-1]["wallTimeSecs"] == now \
                and self.entries[-1]["oldState"] == state:
            self.entries.pop()  # on and off within a second
        else:
            self.entries.append({"oldState": old, "newState": state, "wallTimeSecs": now})
        self.store()

    def store(self):
        if not self.entries:
            self.delete()
            return
        tmp = self.path + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.entries, f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as e:
            log("cannot store the history:", e)

    def delete(self):
        self.entries = []
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass
        except OSError as e:
            log("cannot delete the history:", e)

    def touch(self):
        try:
            os.utime(self.path)
        except OSError as e:
            log("cannot renew the history's time:", e)


def day_start(now):
    """When the day began that now belongs to."""
    time_now = datetime.datetime.fromtimestamp(now)
    start = time_now.replace(hour=DAY_START_HOUR, minute=0, second=0, microsecond=0)
    if start > time_now:
        start -= datetime.timedelta(days=1)
    return start.timestamp()


def day_end(now):
    start = datetime.datetime.fromtimestamp(day_start(now))
    return (start + datetime.timedelta(days=1)).timestamp()


def used_since(entries, start, now):
    """Seconds in use since start, a phase that is still on included."""
    used = 0
    end = now
    for entry in reversed(entries):
        secs = entry["wallTimeSecs"]
        if entry["newState"] == ACTIVE:
            used += max(0, end - max(secs, start))
        if secs <= start:
            break
        end = secs
    return used


class Desktop:
    """What the session does for us, over D-Bus. Nothing of it may stop the recording: what fails
    is logged."""

    def __init__(self, session, system):
        self.session = session
        self.system = system
        self.notifications = {}  # id: what to call with the action, or None when it was dismissed
        for member in "ActionInvoked", "NotificationClosed":
            session.signal_subscribe(NOTIFICATIONS, NOTIFICATIONS, member, NOTIFICATIONS_PATH,
                                     None, Gio.DBusSignalFlags.NONE, self.on_notification)

    def call(self, what, name, path, iface, method, args=None, reply=None):
        try:
            return self.session.call_sync(name, path, iface, method, args,
                                          GLib.VariantType(reply) if reply else None,
                                          Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None)
        except GLib.Error as e:
            log(f"cannot {what}:", e.message)
            return None

    def notify(self, title, body, actions=(), handler=None, silent=False):
        """Returns the notification's id, 0 when it could not be shown."""
        hints = {"desktop-entry": GLib.Variant("s", APP_ID)}
        if silent:
            hints["x-phosh-fb-profile"] = GLib.Variant("s", "none")
        reply = self.call("notify", NOTIFICATIONS, NOTIFICATIONS_PATH, NOTIFICATIONS, "Notify",
                          GLib.Variant("(susssasa{sv}i)", (
                              _("Screen Time"), 0, "", title, body,
                              [text for action in actions for text in action], hints, 0)), "(u)")
        if reply is None:
            return 0
        self.notifications[reply[0]] = handler
        return reply[0]

    def close(self, nid):
        if nid in self.notifications:
            del self.notifications[nid]  # first, so that its signal finds nobody
            self.call("close a notification", NOTIFICATIONS, NOTIFICATIONS_PATH, NOTIFICATIONS,
                      "CloseNotification", GLib.Variant("(u)", (nid,)))

    def on_notification(self, _bus, _sender, _path, _iface, member, params):
        nid, what = params
        if nid not in self.notifications:
            return
        handler = self.notifications.pop(nid)
        # Phosh gives a notification that was swiped away the same reason as one its sender
        # closed. Ours are forgotten before we close them, so this is the user, unless it expired.
        if handler and (member == "ActionInvoked" or what != NOTIFICATION_EXPIRED):
            handler(what if member == "ActionInvoked" else None)

    def lock(self):
        self.call("lock the screen", SCREENSAVER, SCREENSAVER_PATH, SCREENSAVER, "Lock")

    def signal_end(self, sound):
        hints = {} if sound else {"profile": GLib.Variant("s", "quiet")}  # quiet: vibration only
        self.call("signal the end of the break", FEEDBACK, "/org/sigxcpu/Feedback", FEEDBACK,
                  "TriggerFeedback", GLib.Variant("(ssa{sv}i)", (
                      APP_ID, "timeout-completed", hints, -1)), "(u)")

    def set_grayscale(self, enabled):
        self.call("change the colors of the screen", GRAYSCALE, GRAYSCALE_PATH, GRAYSCALE,
                  "SetEnabled", GLib.Variant("(b)", (enabled,)))

    def stay_awake(self):
        """Keeps the phone from suspending, or a break would only end when it wakes up. Returns
        a file descriptor to close afterwards, or None."""
        try:
            _reply, fds = self.system.call_with_unix_fd_list_sync(
                LOGIND, "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "Inhibit",
                GLib.Variant("(ssss)", ("sleep", "plinius-screentime", "A break is on", "block")),
                GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None, None)
            return fds.get(0)
        except GLib.Error as e:
            log("cannot keep the phone awake:", e.message)
            return None

    def open_settings(self):
        try:
            GLib.spawn_async(["gnome-control-center", "wellbeing"],
                             flags=GLib.SpawnFlags.SEARCH_PATH)
        except GLib.Error as e:
            log("cannot open the Settings:", e.message)


class Timer:
    """One shot, at most one at a time."""

    def __init__(self, func):
        self.func = func
        self.source = 0

    def start(self, secs):
        self.stop()
        self.source = GLib.timeout_add_seconds(max(1, math.ceil(secs)), self.on_timeout)

    def stop(self):
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0

    def on_timeout(self):
        self.source = 0
        self.func()
        return GLib.SOURCE_REMOVE


class DailyLimit:
    """Says when today's screen time is used up and keeps the screen gray until tomorrow."""

    def __init__(self, settings, history, desktop):
        self.settings = settings
        self.history = history
        self.desktop = desktop
        self.timer = Timer(self.update)
        self.active = False
        self.started = False
        self.day = None
        self.warned = False
        self.reached = False
        self.gray = False
        self.notification = 0

    def set_active(self, active):
        self.active = active
        self.update()

    def update(self):
        self.timer.stop()
        started, self.started = self.started, True
        if not (self.settings.get_boolean(SETTINGS_KEY)
                and self.settings.get_boolean("daily-limit-enabled")):
            self.forget(None)
            return
        now = int(time.time())
        today = day_start(now)
        if today != self.day:
            self.forget(today)
        limit = self.settings.get_uint("daily-limit-seconds")
        left = limit - used_since(self.history.entries, today, now)
        next_update = day_end(now) - now
        if left <= 0:
            if not self.reached:
                self.reached = True
                if started:  # else this already said so before it was started anew
                    self.say(_("Screen Time Limit Reached"), self.reached_text())
        else:
            if self.reached:  # a longer limit
                self.reached = self.warned = False
                self.close()
            if self.active and left <= WARN_SECS < limit and not self.warned:
                self.warned = True
                minutes = max(1, round(left / 60))
                self.say(_("Screen Time Almost Used Up"),
                         ngettext("{n} minute left for today", "{n} minutes left for today",
                                  minutes).format(n=minutes))
            next_update = min(next_update, left - WARN_SECS if left > WARN_SECS else left)
        self.set_gray(self.reached and self.settings.get_boolean("grayscale"))
        if self.active:
            self.timer.start(next_update)

    def reached_text(self):
        if self.settings.get_boolean("grayscale"):
            return _("Today’s screen time is used up. The screen stays gray until tomorrow.")
        return _("Today’s screen time is used up.")

    def forget(self, day):
        self.day = day
        self.warned = self.reached = False
        self.close()
        self.set_gray(False)

    def say(self, title, body):
        self.close()
        self.notification = self.desktop.notify(title, body, [("default", _("Settings"))],
                                                self.on_answer)

    def on_answer(self, action):
        self.notification = 0
        if action:
            self.desktop.open_settings()

    def close(self):
        self.desktop.close(self.notification)
        self.notification = 0

    def set_gray(self, gray):
        if gray != self.gray:
            self.gray = gray
            self.desktop.set_grayscale(gray)

    def phoc_appeared(self, _bus, _name, _owner):
        if self.gray:  # phoc only came now, or anew
            self.desktop.set_grayscale(True)


def break_text(kind, secs):
    if secs % 60:
        if kind == EYESIGHT:
            text = ngettext("Look at something far away for {n} second.",
                            "Look at something far away for {n} seconds.", secs)
        else:
            text = ngettext("Put the phone aside and move for {n} second.",
                            "Put the phone aside and move for {n} seconds.", secs)
        return text.format(n=secs)
    minutes = secs // 60
    if kind == EYESIGHT:
        text = ngettext("Look at something far away for {n} minute.",
                        "Look at something far away for {n} minutes.", minutes)
    else:
        text = ngettext("Put the phone aside and move for {n} minute.",
                        "Put the phone aside and move for {n} minutes.", minutes)
    return text.format(n=minutes)


class Breaks:
    """Reminds of breaks. Times are of CLOCK_BOOTTIME: it goes on in suspend and, unlike the time
    of day, never jumps."""

    def __init__(self, desktop):
        self.desktop = desktop
        self.settings = Gio.Settings.new(BREAKS_SCHEMA)
        self.kinds = {kind: self.settings.get_child(kind) for kind in (EYESIGHT, MOVEMENT)}
        self.last_end = {}  # of the kinds that are switched on
        self.active = False
        self.idle_since = self.now()
        self.announced = None  # the kind there is a notification about
        self.remind_at = math.inf
        self.notification = 0
        self.taking = None  # the kind of the break that is on
        self.locked = False  # for that break
        self.awake_fd = None
        self.timer = Timer(self.on_timer)
        for settings in self.settings, *self.kinds.values():
            settings.connect("changed", self.on_settings)
        self.on_settings()

    @staticmethod
    def now():
        return time.clock_gettime(time.CLOCK_BOOTTIME)

    def secs(self, kind, key):
        return self.kinds[kind].get_uint(key + "-seconds")

    def on_settings(self, *_args):
        selected = self.settings.get_strv("selected-breaks")
        now = self.now()
        self.last_end = {kind: self.last_end.get(kind, now) for kind in self.kinds
                         if kind in selected}
        if self.taking and self.taking not in self.last_end:
            self.end_break()
        if self.announced and self.announced not in self.last_end:
            self.withdraw()
        self.update()

    def set_active(self, active):
        if active == self.active:
            return
        self.active = active
        now = self.now()
        if not active:
            self.idle_since = now
            self.withdraw()
        else:
            for kind in self.last_end:
                if now - self.idle_since >= self.secs(kind, "duration"):
                    self.last_end[kind] = now
            if self.locked:  # back before the end: the phone is needed
                self.end_break()
                self.delay()
        self.update()

    def due_at(self, kind):
        return self.last_end[kind] + self.secs(kind, "interval")

    def due(self):
        """The kinds that are due, the longest break first."""
        now = self.now()
        return sorted((kind for kind in self.last_end if self.due_at(kind) <= now),
                      key=lambda kind: -self.secs(kind, "duration"))

    def update(self):
        if self.taking:
            return  # its timer runs
        self.timer.stop()
        if not self.active or not self.last_end:
            return
        now = self.now()
        due = self.due()
        waits = [self.due_at(kind) - now for kind in self.last_end if kind not in due]
        if not due:
            self.withdraw()
        elif due[0] != self.announced:
            self.announce(due[0])
        elif now >= self.remind_at:
            # Still no answer: once more, then the notification just stays
            self.announce(due[0])
            self.remind_at = math.inf
        if due and self.remind_at != math.inf:
            waits.append(self.remind_at - now)
        if waits:
            self.timer.start(min(waits))

    def on_timer(self):
        if self.taking:
            kind = self.taking
            self.end_break()
            self.desktop.signal_end(self.kinds[kind].get_boolean("play-sound"))
            now = self.now()
            for other in self.last_end:
                if self.secs(other, "duration") <= self.secs(kind, "duration"):
                    self.last_end[other] = now
        self.update()

    def announce(self, kind):
        self.withdraw()
        self.announced = kind
        if self.kinds[kind].get_boolean("notify-overdue"):
            self.remind_at = self.now() + self.secs(kind, "delay")
        if not self.kinds[kind].get_boolean("notify"):
            return
        title = _("Time for an Eyesight Break") if kind == EYESIGHT \
            else _("Time for a Movement Break")
        self.notification = self.desktop.notify(
            title, break_text(kind, self.secs(kind, "duration")),
            [("take", _("Take Break")), ("delay", _("Later")), ("skip", _("Skip"))],
            self.on_answer)

    def withdraw(self):
        self.desktop.close(self.notification)
        self.notification = 0
        self.announced = None
        self.remind_at = math.inf

    def on_answer(self, action):
        kind = self.announced
        self.notification = 0
        self.withdraw()
        if action == "take":
            self.take(kind)
        elif action == "delay":
            self.delay()
        else:
            now = self.now()
            for other in self.due():
                self.last_end[other] = now
        self.update()

    def delay(self):
        """What is due now comes after the delay."""
        now = self.now()
        for kind in self.due():
            self.last_end[kind] = now - self.secs(kind, "interval") + self.secs(kind, "delay")

    def take(self, kind):
        secs = self.secs(kind, "duration")
        self.taking = kind
        self.awake_fd = self.desktop.stay_awake()
        self.locked = kind == MOVEMENT or self.kinds[kind].get_boolean("lock-screen")
        if self.locked:
            self.desktop.lock()
        else:
            self.notification = self.desktop.notify(
                _("Eyesight Break"), _("Look at something far away until the phone signals the end."),
                silent=True)
        self.timer.start(secs)

    def end_break(self):
        self.timer.stop()
        self.taking = None
        self.locked = False
        if self.awake_fd is not None:
            os.close(self.awake_fd)
            self.awake_fd = None
        self.withdraw()


class ScreenTime:
    def __init__(self):
        self.history = History(HISTORY_FILE)
        self.display_on = False
        self.shell = False  # Phosh is on the bus
        self.locked = True
        self.heartbeat = 0
        self.settings = Gio.Settings.new(SETTINGS_SCHEMA)
        self.enabled = self.settings.get_boolean(SETTINGS_KEY)
        if self.enabled:
            self.history.load()
        else:
            self.history.delete()
        self.settings.connect("changed", self.on_setting)

        self.system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        desktop = Desktop(self.session, self.system)
        self.limit = DailyLimit(self.settings, self.history, desktop)
        self.breaks = Breaks(desktop)
        self.system.signal_subscribe(MCE, MCE_SIGNAL_IFACE, "display_status_ind", MCE_SIGNAL_PATH,
                                     None, Gio.DBusSignalFlags.NONE, self.on_display)
        self.system.signal_subscribe(LOGIN, PROPERTIES, "PropertiesChanged", None,
                                     f"{LOGIN}.Session", Gio.DBusSignalFlags.NONE, self.on_login)
        Gio.bus_watch_name_on_connection(self.system, MCE, Gio.BusNameWatcherFlags.NONE,
                                         self.mce_appeared, self.mce_vanished)
        Gio.bus_watch_name_on_connection(self.session, SCREENSAVER, Gio.BusNameWatcherFlags.NONE,
                                         self.screensaver_appeared, self.screensaver_vanished)
        Gio.bus_watch_name_on_connection(self.session, GRAYSCALE, Gio.BusNameWatcherFlags.NONE,
                                         self.limit.phoc_appeared, None)

    def update(self):
        active = self.display_on and not self.locked
        self.breaks.set_active(active)
        if not self.enabled:
            return
        self.history.record(ACTIVE if active else INACTIVE)
        self.limit.set_active(active)
        if active and not self.heartbeat:
            self.heartbeat = GLib.timeout_add_seconds(HEARTBEAT_SECS, self.on_heartbeat)
        elif not active and self.heartbeat:
            GLib.source_remove(self.heartbeat)
            self.heartbeat = 0

    def on_heartbeat(self):
        self.history.touch()
        return GLib.SOURCE_CONTINUE

    def on_setting(self, _settings, _key):
        enabled = self.settings.get_boolean(SETTINGS_KEY)
        if enabled == self.enabled:
            self.limit.update()
        elif enabled:
            self.enabled = True
            self.update()
        else:
            self.enabled = False
            if self.heartbeat:
                GLib.source_remove(self.heartbeat)
                self.heartbeat = 0
            self.history.delete()
            self.limit.update()

    def on_display(self, _bus, _sender, _path, _iface, _signal, params):
        self.display_on = params[0] != "off"
        self.update()

    def on_login(self, _bus, _sender, _path, _iface, _signal, params):
        # Active: another session came to the front, e.g. on a text console
        if {"LockedHint", "Active"} & set(params[1]):
            self.update_lock()

    def update_lock(self):
        self.locked = not self.shell or self.session_locked()
        self.update()

    def session_locked(self):
        """Only this user's session in front and a clear no of logind count as unlocked."""
        def prop(path, kind, name):
            return self.system.call_sync(LOGIN, path, PROPERTIES, "Get",
                                         GLib.Variant("(ss)", (f"{LOGIN}.{kind}", name)),
                                         GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE,
                                         CALL_TIMEOUT_MS, None)[0]
        try:
            path = prop(LOGIN_SEAT, "Seat", "ActiveSession")[1]
            return prop(path, "Session", "User")[0] != os.getuid() \
                or prop(path, "Session", "LockedHint") is not False
        except GLib.Error as e:
            log("cannot read the lock state:", e.message)
            return True

    def mce_appeared(self, bus, _name, _owner):
        try:
            reply = bus.call_sync(MCE, MCE_REQUEST_PATH, MCE_REQUEST_IFACE, "get_display_status",
                                  None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                                  CALL_TIMEOUT_MS, None)
            self.display_on = reply[0] != "off"
        except GLib.Error as e:
            log("cannot read the display state:", e.message)
            self.display_on = False
        self.update()

    def mce_vanished(self, _bus, _name):
        self.display_on = False
        self.update()

    def screensaver_appeared(self, _bus, _name, _owner):
        self.shell = True
        self.update_lock()

    def screensaver_vanished(self, _bus, _name):
        self.shell = False
        self.update_lock()

    def stop(self):
        if self.enabled:
            self.history.record(INACTIVE)


def main():
    service = ScreenTime()
    loop = GLib.MainLoop()

    def on_signal():
        service.stop()
        loop.quit()
        return GLib.SOURCE_REMOVE

    for sig in signal.SIGTERM, signal.SIGINT, signal.SIGHUP:
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, on_signal)
    loop.run()


if __name__ == "__main__":
    main()
