# plinius-ai-conversations: the Assistant app, the conversations with the voice assistant as speech
# bubbles. GTK and libadwaita are faked (the widgets it fills by small containers below); the history is a
# real SQLite file in the test's directory, the session bus a fake.

import contextlib
import datetime
import sqlite3
import time

import pytest
from gi.repository import Gio, GLib

from conftest import PKG
from desktop_fakes import FakeGLib, Proxy, load_gui

DIR = PKG / "pocketarch-ai"
SCRIPT = DIR / "plinius-ai-conversations.py"
ASSISTANT = DIR / "plinius-ai-assistant.py"


class Widget:
    """A widget that keeps what it is given: properties (set_x/get_x), style classes, children."""

    def __init__(self, *args, **kw):
        self.props, self.classes, self.children, self.signals = dict(kw), set(), [], {}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name.startswith("set_"):
            return lambda *v: self.props.__setitem__(name[4:], v[0] if len(v) == 1 else v)
        if name.startswith("get_"):
            return lambda *a: self.props.get(name[4:])
        return lambda *a, **k: None

    def add_css_class(self, c):
        self.classes.add(c)

    def remove_css_class(self, c):
        self.classes.discard(c)

    def attach(self, w, col, row, width, height):
        w.cell = (col, row, width, height)
        self.children.append(w)

    def connect(self, signal, cb, *a):
        self.signals[signal] = cb

    def append(self, w):
        self.children.append(w)

    add_suffix = append

    def add_prefix(self, w):
        self.props["prefix"] = w

    def add_controller(self, c):
        self.props.setdefault("controllers", []).append(c)

    def remove(self, w):
        self.children.remove(w)

    def get_first_child(self):
        return self.children[0] if self.children else None

    def get_row_at_index(self, i):
        return self.children[i] if i < len(self.children) else None

    def select_row(self, row):
        self.props["selected"] = row

    def get_vadjustment(self):
        return self.props.setdefault("vadjustment", Adjustment())


class Adjustment:
    value = 0

    def get_upper(self):
        return 900

    def get_page_size(self):
        return 300

    def set_value(self, v):
        self.value = v


class Dialog(Widget):
    shown = []

    def present(self, parent):
        Dialog.shown.append(self)


class Bus:
    """The session bus: the assistant's state, systemd's answer about its unit, the subscriptions."""

    def __init__(self, state="idle", unit="enabled"):
        self.state, self.unit, self.subs, self.unsubs = state, unit, [], []
        self.called, self.refuse = [], None  # Press/Stop from the microphone; refuse: the error they get

    def call(self, name, path, iface, method, params, rtype, flags, timeout, cancel, cb, data):
        assert (name, path, iface) == ("org.plinius.Assistant1", "/org/plinius/Assistant1", "org.plinius.Assistant1")
        self.called.append(method)
        cb(self, method, data)

    def call_finish(self, result):
        if self.refuse:
            raise GLib.Error(self.refuse)

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, cb, data):
        self.subs.append((iface, member, cb))
        return len(self.subs)

    def signal_unsubscribe(self, sub):
        self.unsubs.append(sub)

    def call_sync(self, name, path, iface, method, params, rtype, flags, timeout, cancel):
        if method == "Get":
            if self.state is None:
                raise GLib.Error("not running")
            return GLib.Variant("(v)", (GLib.Variant("s", self.state),))
        if self.unit is None:
            raise GLib.Error("no systemd")
        return GLib.Variant("(s)", (self.unit,))

    def turn(self, conv, kind="u", text="x"):
        cb = next(cb for iface, member, cb in self.subs if member == "Turn")
        cb(None, ":1.5", "/org/plinius/Assistant1", "org.plinius.Assistant1", "Turn",
           GLib.Variant("(xssd)", (conv, kind, text, time.time())), None)

    def set_state(self, state, key="State"):
        self.state = state
        cb = next(cb for iface, member, cb in self.subs if member == "PropertiesChanged")
        cb(None, ":1.5", "/org/plinius/Assistant1", "org.freedesktop.DBus.Properties", "PropertiesChanged",
           GLib.Variant("(sa{sv}as)", ("org.plinius.Assistant1", {key: GLib.Variant("s", state)}, [])), None)


class App:
    def __init__(self, bus):
        self.bus = bus

    def get_dbus_connection(self):
        return self.bus


@pytest.fixture
def conv(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    m = load_gui(SCRIPT, "plinius_ai_conversations")
    for ns, names in ((m.Gtk, ("ListBox", "ListBoxRow", "Grid", "Box", "Label", "Stack", "ScrolledWindow", "Button",
                              "MenuButton", "ToggleButton", "CheckButton", "GestureLongPress", "SearchBar",
                              "SearchEntry", "Separator")),
                      (m.Adw, ("NavigationSplitView", "StatusPage", "HeaderBar", "ToolbarView", "NavigationPage",
                               "Clamp", "WindowTitle", "Avatar", "ButtonContent"))):
        for n in names:
            monkeypatch.setattr(ns, n, Widget)
    monkeypatch.setattr(m.Adw, "AlertDialog", Dialog)
    Dialog.shown = []
    glib = FakeGLib(spawned=[])
    glib.spawn_async = lambda argv, flags=None: glib.spawned.append(argv)
    monkeypatch.setattr(m, "GLib", glib)
    monkeypatch.setattr(m, "history_days", lambda: 30)
    monkeypatch.setattr(m, "twelve_hours", lambda: False)  # never the clock format of the machine running this
    # RECENT is a conversation still going on when the test starts, however long the run before it took
    now = time.time()
    for name, value in (("NOW", now), ("OLD", now - 3 * 86400), ("RECENT", now - 120)):
        monkeypatch.setitem(globals(), name, value)
    return m


def write(m, convs):
    """convs: [(start, [(kind, text), ...])], 10 s between turns."""
    db = sqlite3.connect(m.HISTORY)
    db.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation INTEGER NOT NULL, "
               "at REAL NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL)")
    for start, turns in convs:
        for i, (kind, text) in enumerate(turns):
            db.execute("INSERT INTO turns (conversation, at, kind, text) VALUES (?, ?, ?, ?)",
                       (int(start * 1000), start + 10 * i, kind, text))
    db.commit()
    db.close()


def texts(m, win):
    """The chat as (kind, text): u/a bubbles, d/c marks."""
    out = []
    for w in win.chat.children:
        b = w.bubble
        kind = ("u" if "bubble_blue" in b.classes else "a") if "message_bubble" in b.classes else \
            "c" if "no" in b.classes else "d"
        out.append((kind, b.props["label"]))
    return out


def footers(win):
    """The times below the bubbles: their text, None where hidden."""
    return [w.footer.props["label"] if w.footer.props.get("visible", True) else None for w in win.chat.children]


NOW = time.time()  # set anew by conv for each test
OLD = NOW - 3 * 86400
RECENT = NOW - 120


@pytest.fixture
def history(conv, tmp_path):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Was steht morgen an?"), ("a", "Freitag ist noch frei.")]),
                 (RECENT, [("u", "Ey, Timer acht Minuten."), ("d", "Okay, 8 Minuten."), ("u", "WLAN aus."),
                           ("a", "WLAN echt aus?"), ("u", "Nee."), ("c", "")])])
    return conv


# --- the history ------------------------------------------------------------------------------------------
def test_the_history_is_the_assistants(conv, tmp_path):
    ai = load_gui(ASSISTANT, "plinius_ai_assistant_for_app",
                  fakes=("EDataServer", "EBook", "EBookContacts", "ECal", "ICalGLib"),
                  Gio=Proxy(Gio, bus_get_sync=lambda *a: None))
    assert conv.HISTORY == ai.HISTORY == str(tmp_path / "data" / "plinius-ai" / "conversations.sqlite")
    assert conv.GAP == ai.GAP


def test_no_history_yet(conv):
    assert conv.load() == [] and conv.delete() is None


def test_a_broken_history_shows_none(conv, tmp_path):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    open(conv.HISTORY, "w").write("not a database")
    assert conv.load() == []


def test_conversations_newest_first(history):
    old, recent = history.load()[::-1]
    assert [c["id"] for c in (recent, old)] == [int(RECENT * 1000), int(OLD * 1000)]
    assert recent["start"] == RECENT and recent["end"] == RECENT + 50 and len(recent["turns"]) == 6
    assert recent["turns"][1] == ("d", "Okay, 8 Minuten.", RECENT + 10)


def test_delete_one_or_all(history):
    history.delete(int(OLD * 1000))
    assert [c["id"] for c in history.load()] == [int(RECENT * 1000)]
    history.delete()
    assert history.load() == []


def entitle(m, conv, title):
    """A title as the assistant stores it (plinius-ai-assistant store_title)."""
    with contextlib.closing(sqlite3.connect(m.HISTORY)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS titles (conversation INTEGER PRIMARY KEY, title TEXT NOT NULL, "
                   "upto INTEGER NOT NULL)")
        db.execute("INSERT OR REPLACE INTO titles VALUES (?, ?, 1)", (int(conv * 1000), title))


def test_titles_come_with_the_conversations(history):
    entitle(history, RECENT, "Timer und WLAN")
    recent, old = history.load()
    assert recent["title"] == "Timer und WLAN" and old["title"] is None
    assert history.title(recent) == "Timer und WLAN" and history.title(old) == "Was steht morgen an?"


def test_deleting_drops_the_titles_too(history):
    entitle(history, RECENT, "Timer und WLAN")
    entitle(history, OLD, "Termine")
    history.delete(int(OLD * 1000))
    with contextlib.closing(sqlite3.connect(history.HISTORY)) as db:
        assert db.execute("SELECT title FROM titles").fetchall() == [("Timer und WLAN",)]
    history.delete()
    assert history.load() == []


def test_delete_several(history):
    write(history, [(OLD - 86400, [("u", "Noch eins.")])])
    history.delete({int(OLD * 1000), int(RECENT * 1000)})
    assert [c["id"] for c in history.load()] == [int((OLD - 86400) * 1000)]


def test_current_is_the_newest_within_the_gap(history):
    convs = history.load()
    assert history.current(convs, RECENT + 50 + history.GAP - 1) is convs[0]
    assert history.current(convs, RECENT + 50 + history.GAP) is None
    assert history.current([]) is None


@pytest.mark.parametrize("turns, name", [
    ([("a", "Die 8 Minuten sind um."), ("u", "Danke.")], "Danke."),
    ([("a", "Die 8 Minuten sind um.")], "Die 8 Minuten sind um."),
    ([("d", "")], "Conversation"),
])
def test_title_is_what_was_said_first(conv, turns, name):
    assert conv.title({"turns": [(k, t, 0) for k, t in turns]}) == name


def local(days_ago, h=14, m=35):
    d = datetime.date.today() - datetime.timedelta(days_ago)
    return datetime.datetime(d.year, d.month, d.day, h, m).timestamp()


def test_when_as_chats_gives_it(conv):
    now = local(0, 18)
    assert conv.when(local(0), now) == "14:35" and conv.when(local(0), now, detailed=True) == "Today, 14:35"
    assert conv.when(now - 30, now, detailed=True) == "Just Now"
    assert conv.when(now - 60, now, detailed=True) == "1 minute ago"
    assert conv.when(now - 150, now, detailed=True) == "2 minutes ago"
    yesterday = GLib.DateTime.new_from_unix_local(int(local(1)))
    assert conv.when(local(1), now) == yesterday.format("%a")  # in the list the short weekday, as Chats
    assert conv.when(local(1), now, detailed=True) == "Yesterday, 14:35"
    day = GLib.DateTime.new_from_unix_local(int(local(3)))
    assert conv.when(local(3), now) == day.format("%a")
    assert conv.when(local(3), now, detailed=True) == day.format("%A") + ", 14:35"
    date = GLib.DateTime.new_from_unix_local(int(local(30))).format("%x")
    assert conv.when(local(30), now) == date and conv.when(local(30), now, detailed=True) == date + ", 14:35"
    later = GLib.DateTime.new_from_unix_local(int(local(-2))).format("%x")  # the clock was wrong: the date
    assert conv.when(local(-2), now) == later and conv.when(local(-2), now, detailed=True) == later + ", 14:35"
    assert conv.when(time.time()) == GLib.DateTime.new_now_local().format("%H:%M")


def test_when_with_a_12_hour_clock(conv, monkeypatch):
    monkeypatch.setattr(conv, "twelve_hours", lambda: True)
    clock = GLib.DateTime.new_from_unix_local(int(local(0))).format("%I:%M %p")
    assert conv.when(local(0), local(0, 18)) == clock
    assert conv.when(local(0), local(0, 18), detailed=True) == "Today, " + clock


class Schema:
    def __init__(self, has):
        self.has = has

    def has_key(self, key):
        assert key == "clock-format"
        return self.has


class ClockSource:
    def __init__(self, schema):
        self.schema = schema

    def lookup(self, name, recursive):
        assert name == "org.gnome.desktop.interface"
        return self.schema


class Interface:
    value = "24h"

    @classmethod
    def new(cls, schema):
        assert schema == "org.gnome.desktop.interface"
        return cls()

    def get_string(self, key):
        assert key == "clock-format"
        return Interface.value


@pytest.mark.parametrize("source, value, twelve", [
    (None, "12h", False), (ClockSource(None), "12h", False), (ClockSource(Schema(False)), "12h", False),
    (ClockSource(Schema(True)), "24h", False), (ClockSource(Schema(True)), "12h", True),
])
def test_twelve_hours_is_the_desktops_clock_format(monkeypatch, tmp_path, source, value, twelve):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    m = load_gui(SCRIPT, "plinius_ai_conversations_clock")
    monkeypatch.setattr(m, "Gio", Proxy(Gio, Settings=Interface, SettingsSchemaSource=Proxy(
        Gio.SettingsSchemaSource, get_default=lambda: source)))
    monkeypatch.setattr(Interface, "value", value)
    assert m.twelve_hours() is twelve
    monkeypatch.setattr(Interface, "value", "24h" if twelve else "12h")
    assert m.twelve_hours() is twelve  # asked once per start


def test_preview_is_the_last_turn_on_one_line(conv):
    assert conv.preview({"turns": [("u", "Hallo", 0), ("a", "Zwei\nZeilen  hier", 0)]}) == "Zwei Zeilen hier"
    assert conv.preview({"turns": [("u", "Licht an", 0), ("d", "", 0)]}) == "✓ Done"
    assert conv.preview({"turns": [("c", "", 0)]}) == "✕ Cancelled"


def test_search_matches_the_title_and_everything_said(conv):
    c = {"title": "Wetterbericht", "turns": [("u", "Wie wird das Wetter?", 0), ("a", "Sonnig.", 0), ("d", "", 0)]}
    assert conv.matches(c, "") and conv.matches(c, "wetter") and conv.matches(c, "sonnig")
    assert conv.matches(c, "bericht") and not conv.matches(c, "regen")


def test_state_text(conv):
    assert [conv.state_text(s) for s in ("listening", "working", "speaking", "idle")] == \
        ["Listening…", "Thinking…", "", ""]


def test_marks(conv):
    assert conv.mark_text("d", "Okay, 8 Minuten.") == "✓ Okay, 8 Minuten."
    assert conv.mark_text("d", "") == "✓ Done"
    assert conv.mark_text("c", "") == "✕ Cancelled"


class Settings:
    def __init__(self, schema):
        assert schema == "org.plinius.ai"

    @classmethod
    def new(cls, schema):
        return cls(schema)

    def get_uint(self, key):
        assert key == "history-days"
        return 7


class Source:
    def __init__(self, has):
        self.has = has

    def lookup(self, schema, recursive):
        return object() if self.has else None


@pytest.mark.parametrize("source, days", [(None, 30), (Source(False), 30), (Source(True), 7)])
def test_history_days(monkeypatch, tmp_path, source, days):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    m = load_gui(SCRIPT, "plinius_ai_conversations_days")
    monkeypatch.setattr(m, "Gio", Proxy(Gio, Settings=Settings, SettingsSchemaSource=Proxy(
        Gio.SettingsSchemaSource, get_default=lambda: source)))
    assert m.history_days() == days


@pytest.mark.parametrize("unit, on", [("enabled", True), ("linked", True), ("disabled", False), (None, False)])
def test_assistant_on_is_its_unit(conv, unit, on):
    assert conv.assistant_on(Bus(unit=unit)) is on


# --- the bubbles --------------------------------------------------------------------------------------------
def test_bubbles_as_chats_draws_messages(conv):
    u, a, d, c = (conv.bubble(k, t) for k, t in (("u", "Hallo"), ("a", "Hi"), ("d", ""), ("c", "")))
    assert u.classes == {"message_bubble", "bubble_blue"} and u.props["halign"] is conv.Gtk.Align.END
    assert a.classes == {"message_bubble", "bubble_white"} and a.props["halign"] is conv.Gtk.Align.START
    assert all(b.props[f"margin_{side}"] == 3 for b in (u, a) for side in ("start", "end", "top"))
    assert d.classes == {"mark"} and d.props["label"] == "✓ Done"
    assert c.classes == {"mark", "no"} and c.props["label"] == "✕ Cancelled"
    assert u.props["wrap"] and u.props["label"] == "Hallo" and "max_width_chars" not in u.props


def test_a_message_has_its_time_below(conv):
    at = time.time() - 30
    u, a = conv.message("u", "Hallo", at), conv.message("a", "Hi", at)
    assert u.children == [u.bubble, u.footer] and u.at == at
    assert u.props["halign"] is conv.Gtk.Align.END and u.footer.props["xalign"] == 1
    assert a.props["halign"] is conv.Gtk.Align.START and a.footer.props["xalign"] == 0
    assert u.footer.props["label"] == "Just Now" and u.footer.classes == {"dim-label", "message_footer"}


# --- the window ---------------------------------------------------------------------------------------------
def window(m, state="idle", unit="enabled"):
    bus = Bus(state, unit)
    return m.Window(App(bus)), bus


def rows(win):
    """The list as (conversation, name, last turn, the badge "Now")."""
    return [(r.conv, r.name.props["label"], r.last.props["label"], r.badge is not None) for r in win.list.children]


def test_opened_during_a_conversation_goes_straight_to_it(history):
    win, bus = window(history)
    assert win.shown == int(RECENT * 1000) and win.following and win.split.props["show_content"] is True
    assert rows(win) == [(int(RECENT * 1000), "Ey, Timer acht Minuten.", "✕ Cancelled", True),
                         (int(OLD * 1000), "Was steht morgen an?", "Freitag ist noch frei.", False)]
    assert texts(history, win) == [("u", "Ey, Timer acht Minuten."), ("d", "✓ Okay, 8 Minuten."),
                                   ("u", "WLAN aus."), ("a", "WLAN echt aus?"), ("u", "Nee."), ("c", "✕ Cancelled")]
    assert win.chat_page.props["title"] == "Ey, Timer acht Minuten." and win.delete_button.props["sensitive"]
    assert win.chat_title.props["title"] == "Ey, Timer acht Minuten."
    assert win.chat_avatar.props["text"] == str(int(RECENT * 1000))  # its colour stays when the title comes
    assert [member for _i, member, _c in bus.subs] == ["Turn", "PropertiesChanged"]
    assert win.list.props["selected"] is win.list.children[0] and win.side_stack.props["visible_child_name"] == "list"


def test_opened_later_shows_the_list_with_the_newest_beside_it(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Was steht morgen an?")])])
    win, _bus = window(conv)
    assert win.shown == int(OLD * 1000) and win.following and "show_content" not in win.split.props
    assert rows(win) == [(int(OLD * 1000), "Was steht morgen an?", "Was steht morgen an?", False)]


def test_a_row_as_chats_shows_a_chat(history):
    win, _bus = window(history)
    row = win.list.children[1]
    grid = row.props["child"]
    assert [(w, w.cell) for w in grid.children] == [(row.avatar, (0, 0, 1, 2)), (row.name, (1, 0, 1, 1)),
                                                     (row.time, (2, 0, 1, 1)), (row.last, (1, 1, 1, 1))]
    assert row.avatar.props["size"] == 32 and row.avatar.props["icon_name"] == "org.plinius.Assistant-symbolic"
    assert row.avatar.props["text"] == str(int(OLD * 1000)) and row.avatar.props["show_initials"] is False
    assert "bold-label" in row.name.classes and row.time.classes == {"caption", "dim-label"}
    assert row.time.props["label"] == history.when(OLD + 10) and "caption" in row.last.classes
    assert row.check is None and row.badge is None
    now = win.list.children[0]
    assert now.badge.cell == (2, 1, 1, 1) and now.badge.classes == {"unread-badge"}


def test_titles_are_plain_text_on_one_line(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Tom & Jerry <3\nund mehr")])])
    win, _bus = window(conv)
    assert rows(win)[0][1:3] == ("Tom & Jerry <3 und mehr", "Tom & Jerry <3 und mehr")
    assert "use_markup" not in win.list.children[0].name.props


@pytest.mark.parametrize("unit, days, heading, button", [
    ("disabled", 30, "The Assistant Is Off", "Open Settings"),
    ("enabled", 0, "Conversations Are Not Kept", "Open Settings"),
    ("enabled", 30, "No Conversations Yet", "Talk to the Assistant"),
])
def test_without_conversations_it_says_why(conv, monkeypatch, unit, days, heading, button):
    monkeypatch.setattr(conv, "history_days", lambda: days)
    win, bus = window(conv, unit=unit)
    assert win.side_stack.props["visible_child_name"] == "empty" and win.shown is None
    assert win.empty.props["title"] == heading and win.empty_button.props["label"] == button
    assert win.chat_page.props["title"] == "Conversation" and win.delete_button.props["sensitive"] is False
    win.empty_button.signals["clicked"](win.empty_button)
    talks = button == "Talk to the Assistant"
    assert bus.called == (["Press"] if talks else []) and conv.GLib.spawned == ([] if talks else [["gnome-control-center", "ai"]])
    assert win.shown == ("now" if talks else None)


def test_settings_open_the_ai_panel(conv):
    win, _bus = window(conv)
    win.on_settings()
    assert conv.GLib.spawned == [["gnome-control-center", "ai"]]

    def broken(argv, flags=None):
        raise GLib.Error("not installed")
    conv.GLib.spawn_async = broken
    win.on_settings()  # nothing happens, nothing breaks


def test_the_starting_conversation_while_the_assistant_listens(conv):
    win, bus = window(conv, state="listening")
    assert win.shown == "now" and rows(win) == [("now", "New Conversation", "Listening…", True)]
    assert win.list.children[0].time.props["visible"] is False
    assert win.chat_page.props["title"] == "New Conversation"
    dots, caption = win.status.children
    assert dots.classes == {"message_bubble", "bubble_blue", "dots"} and dots.props["halign"] is conv.Gtk.Align.END
    assert caption.props["label"] == "Listening…" and win.status.props["visible"]
    # its first turn: the conversation is real now and the chat shows it
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(RECENT, [("u", "Wie spät ist es?")])])
    bus.set_state("working")
    bus.turn(int(RECENT * 1000))
    assert win.shown == int(RECENT * 1000) and texts(conv, win) == [("u", "Wie spät ist es?")]
    dots, caption = win.status.children
    assert "bubble_white" in dots.classes and caption.props["label"] == "Thinking…"
    bus.set_state("idle")
    assert not win.status.props["visible"] and win.status.children == []


def test_nothing_heard_goes_back(conv):
    win, bus = window(conv, state="listening")
    bus.set_state("idle")  # the round ended without a word
    assert win.shown is None and win.split.props["show_content"] is False and rows(win) == []


def test_nothing_heard_goes_back_to_the_newest(history):
    win, bus = window(history)
    history.delete()
    write(history, [(OLD, [("u", "Was steht morgen an?")])])
    bus.set_state("listening")
    assert win.shown == "now"
    bus.set_state("idle")
    assert win.shown == int(OLD * 1000)


def test_new_turns_are_appended_and_scrolled_to(history):
    win, bus = window(history)
    before = list(win.chat.children)
    write(history, [(RECENT + 60, [("u", "Wie lang noch?"), ("a", "Noch sechs Minuten.")])])  # 60 s later: 2 more
    # into the same conversation, as the assistant writes them
    with contextlib.closing(sqlite3.connect(history.HISTORY)) as db, db:
        db.execute("UPDATE turns SET conversation = ? WHERE conversation = ?", (int(RECENT * 1000), int((RECENT + 60) * 1000)))
    bus.turn(int(RECENT * 1000), "a", "Noch sechs Minuten.")
    assert win.chat.children[:len(before)] == before  # the earlier bubbles stay as they are
    assert texts(history, win)[-2:] == [("u", "Wie lang noch?"), ("a", "Noch sechs Minuten.")]
    history.GLib.fire(history.GLib.of_kind("idle")[-1])
    assert win.scroll.props["vadjustment"].value == 600


def test_an_older_conversation_stays_while_one_goes_on(history):
    win, bus = window(history)
    win.list.signals["row-activated"](win.list, win.list.children[1])
    assert win.shown == int(OLD * 1000) and not win.following
    assert texts(history, win) == [("u", "Was steht morgen an?"), ("a", "Freitag ist noch frei.")]
    bus.set_state("listening")
    assert win.shown == int(OLD * 1000) and not win.status.props.get("visible")
    bus.set_state("idle", key="Other")  # other properties change nothing
    assert win.state == "listening"
    bus.turn(int(RECENT * 1000))
    assert win.shown == int(OLD * 1000)
    # back to the current one: it follows again
    win.list.signals["row-activated"](win.list, win.list.children[0])
    assert win.following


def test_following_moves_on_but_leaves_the_list_where_it_is(history):
    win, bus = window(history)
    win.split.props["show_content"] = False  # back on the list (narrow screen)
    history.delete()
    bus.set_state("listening")
    assert win.shown == "now" and win.split.props["show_content"] is False


def test_the_minute_tick_refreshes(history):
    win, _bus = window(history)
    (sid,) = history.GLib.of_kind("seconds")
    for msg in win.messages:
        msg.footer.props["label"] = "old"
    assert history.GLib.fire(sid) is True
    assert win.messages[-1].footer.props["label"] == history.when(RECENT + 50, detailed=True)


def test_one_time_below_the_turns_of_a_minute(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    minute = (int(OLD) // 60) * 60
    write(conv, [(minute + 30, [("u", "Eins"), ("a", "Zwei"), ("u", "Drei"), ("a", "Vier")])])  # :30 :40 :50, :00
    win, bus = window(conv)
    assert footers(win) == [None, None, conv.when(minute + 50, detailed=True), conv.when(minute + 60, detailed=True)]
    # a turn in the same minute as the last: only the new one has the time
    with contextlib.closing(sqlite3.connect(conv.HISTORY)) as db, db:
        db.execute("INSERT INTO turns (conversation, at, kind, text) VALUES (?, ?, 'a', 'Fünf')",
                   (int((minute + 30) * 1000), minute + 70))
    bus.turn(int((minute + 30) * 1000))
    assert footers(win)[3:] == [None, conv.when(minute + 70, detailed=True)]


def test_close_unsubscribes(history):
    win, bus = window(history)
    assert win.on_close() is False
    assert bus.unsubs == [1, 2] and history.GLib.removed


def answer(response):
    dialog = Dialog.shown.pop()
    dialog.signals["response"](dialog, response)
    return dialog


def test_delete_one_asks_first(history):
    win, _bus = window(history)
    win.on_delete()
    dialog = answer("cancel")
    assert dialog.props["heading"] == "Delete Conversation?" and len(history.load()) == 2
    win.on_delete()
    answer("delete")
    # the deleted one was shown: back to the list with the remaining one beside it
    assert [c["id"] for c in history.load()] == [int(OLD * 1000)] and win.shown == int(OLD * 1000)
    assert win.split.props["show_content"] is False


def test_delete_the_last_one(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Was steht morgen an?")])])
    win, _bus = window(conv)
    win.on_delete()
    answer("delete")
    assert win.shown is None and win.side_stack.props["visible_child_name"] == "empty"


def test_delete_all_asks_first(history):
    win, _bus = window(history)
    win.on_delete_all()
    dialog = answer("delete")
    assert dialog.props["heading"] == "Delete All Conversations?" and history.load() == []
    assert win.shown is None and win.side_stack.props["visible_child_name"] == "empty"


def test_nothing_to_delete_asks_nothing(conv):
    win, _bus = window(conv)
    win.on_delete()
    win.on_delete_all()
    assert Dialog.shown == []


def test_the_app_presents_one_window(conv, monkeypatch):
    made = []
    monkeypatch.setattr(conv, "Window", lambda app: made.append(Widget()) or made[-1])
    app = conv.App()
    app.get_active_window = lambda: None
    app.do_activate()
    app.get_active_window = lambda: made[0]
    app.do_activate()
    assert len(made) == 1
    app.do_startup()  # the style sheet; nothing to see without a display
    assert conv.main(["x"]) is not None


def test_without_the_assistant_running_its_state_is_idle(history):
    win, _bus = window(history, state=None)
    assert win.state == "idle" and not win.status.props.get("visible")


# --- marking mode: a long press in the list, then several conversations deleted at once ---------------------
def press(win, row):
    """A long press on a row of the list; the gesture it went to."""
    win.list.props["row_at_y"] = row
    (gesture,) = win.list.props["controllers"]
    gesture.signals["pressed"](gesture, 10.0, 25.0)
    return gesture


def tap(win, i):
    win.list.signals["row-activated"](win.list, win.list.children[i])


def marked(win):
    return [r.check.props["active"] if r.check else None for r in win.list.children]


def header(win):
    """What the list's header bar shows: the menu, or Cancel, the count, Select All and Delete."""
    if not win.selecting:
        assert win.side_header.props["title_widget"] is None and win.menu_button.props["visible"] is True
        assert win.talk_button.props["visible"] is True and win.search_button.props["visible"] is True
        assert not any(b.props["visible"] for b in (win.cancel_button, win.select_all_button,
                                                    win.delete_selected_button))
        return None
    assert win.side_header.props["title_widget"] is win.select_title and win.menu_button.props["visible"] is False
    assert win.talk_button.props["visible"] is False  # Cancel is where it was
    assert win.search_button.props["visible"] is False
    assert all(b.props["visible"] for b in (win.cancel_button, win.select_all_button, win.delete_selected_button))
    return win.select_title.props["title"]


def test_a_long_press_starts_marking(history):
    win, _bus = window(history)
    assert header(win) is None and marked(win) == [None, None]
    gesture = press(win, win.list.children[1])
    assert gesture.props["state"] is history.Gtk.EventSequenceState.CLAIMED  # the release opens nothing
    assert gesture.props["propagation_phase"] is history.Gtk.PropagationPhase.CAPTURE
    assert win.selected == {int(OLD * 1000)} and marked(win) == [False, True]
    assert header(win) == "1 Selected" and win.list.props["selection_mode"] is history.Gtk.SelectionMode.NONE
    row = win.list.children[1]
    check = row.check
    assert check.props["can_target"] is False and "selection-mode" in check.classes
    assert check.cell == (0, 0, 1, 2) and row.avatar.cell == (1, 0, 1, 2)  # the box before the avatar
    assert win.shown == int(RECENT * 1000)  # the chat stays where it was


def test_taps_mark_and_unmark_the_last_unmarked_ends_marking(history):
    win, _bus = window(history)
    press(win, win.list.children[1])
    tap(win, 0)
    assert win.selected == {int(OLD * 1000), int(RECENT * 1000)} and marked(win) == [True, True]
    assert header(win) == "2 Selected" and win.select_all_button.props["sensitive"] is False
    assert win.shown == int(RECENT * 1000)  # a tap marks, it opens nothing
    tap(win, 1)
    assert marked(win) == [True, False] and header(win) == "1 Selected"
    assert win.select_all_button.props["sensitive"] is True
    tap(win, 0)
    assert not win.selecting and header(win) is None and marked(win) == [None, None]
    assert win.list.props["selection_mode"] is history.Gtk.SelectionMode.SINGLE
    assert win.list.props["selected"] is win.list.children[0]  # the shown one is highlighted again
    tap(win, 1)  # without marking a tap opens again
    assert win.shown == int(OLD * 1000)


def test_a_long_press_while_marking_marks_too(history):
    win, _bus = window(history)
    press(win, win.list.children[0])
    press(win, win.list.children[1])
    assert marked(win) == [True, True]
    press(win, win.list.children[0])
    assert marked(win) == [False, True] and header(win) == "1 Selected"


def test_a_long_press_beside_the_rows_or_on_the_starting_one_marks_nothing(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Was steht morgen an?")])])
    win, _bus = window(conv, state="listening")
    assert [r.conv for r in win.list.children] == ["now", int(OLD * 1000)]
    press(win, None)
    gesture = press(win, win.list.children[0])
    assert not win.selecting and "state" not in gesture.props
    press(win, win.list.children[1])
    assert marked(win) == [None, True]  # the one starting has no box
    tap(win, 0)
    assert win.selected == {int(OLD * 1000)} and win.shown == "now"


def test_cancel_ends_marking(history):
    win, _bus = window(history)
    press(win, win.list.children[1])
    win.cancel_button.signals["clicked"](win.cancel_button)
    assert not win.selecting and win.selected == set() and header(win) is None


def test_select_all(history):
    win, _bus = window(history)
    press(win, win.list.children[1])
    win.select_all_button.signals["clicked"](win.select_all_button)
    assert marked(win) == [True, True] and header(win) == "2 Selected"


def test_deleting_the_marked_ones_asks_first(history):
    win, _bus = window(history)
    write(history, [(OLD - 86400, [("u", "Noch eins.")])])
    win.reload()
    press(win, win.list.children[1])
    tap(win, 2)
    win.delete_selected_button.signals["clicked"](win.delete_selected_button)
    dialog = answer("cancel")
    assert dialog.props["heading"] == "Delete 2 Conversations?"
    assert dialog.props["body"] == "They are removed from this phone."
    assert len(history.load()) == 3 and win.selecting
    win.delete_selected_button.signals["clicked"](win.delete_selected_button)
    answer("delete")
    assert [c["id"] for c in history.load()] == [int(RECENT * 1000)]
    assert not win.selecting and header(win) is None and win.shown == int(RECENT * 1000)


def test_deleting_one_marked_one(history):
    win, _bus = window(history)
    press(win, win.list.children[0])  # the one shown
    win.delete_selected_button.signals["clicked"](win.delete_selected_button)
    dialog = answer("delete")
    assert dialog.props["heading"] == "Delete Conversation?" and dialog.props["body"] == "It is removed from this phone."
    assert [c["id"] for c in history.load()] == [int(OLD * 1000)] and win.shown == int(OLD * 1000)
    assert not win.selecting


def test_marks_follow_the_history(history):
    win, bus = window(history)
    press(win, win.list.children[0])
    tap(win, 1)
    history.delete(int(OLD * 1000))  # it fell out of history-days
    bus.turn(int(RECENT * 1000))
    assert win.selected == {int(RECENT * 1000)} and marked(win) == [True] and header(win) == "1 Selected"
    history.delete()
    win.refresh()
    assert not win.selecting and header(win) is None


# --- the microphone: the assistant started from the app, for a phone without the assistant button ------------
def mic(win):
    """The microphone in the list's header bar, and the one below the chat (with words, suggested while idle)."""
    content = win.bar_talk_content.props
    return [(win.talk_button.props["icon_name"], win.talk_button.props["tooltip_text"]),
            (content["icon_name"], content["label"], "suggested-action" in win.bar_talk_button.classes)]


def talk(win):
    win.lookup_action("talk")  # the buttons go through win.talk
    win.on_talk()


def test_the_microphone_starts_the_assistant_in_the_conversation_going_on(history):
    win, bus = window(history)
    assert win.talk_button.props["action_name"] == win.bar_talk_button.props["action_name"] == "win.talk"
    assert win.bar_talk_button.props["child"] is win.bar_talk_content and "pill" in win.bar_talk_button.classes
    assert mic(win) == [("audio-input-microphone-symbolic", "Talk to the Assistant"),
                        ("audio-input-microphone-symbolic", "Talk to the Assistant", True)]
    win.list.signals["row-activated"](win.list, win.list.children[1])  # an older one is open
    win.split.props["show_content"] = False
    talk(win)
    assert bus.called == ["Press"]
    assert win.shown == int(RECENT * 1000) and win.following and win.split.props["show_content"] is True


def test_the_microphone_starts_a_new_conversation(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Was steht morgen an?")])])
    win, bus = window(conv)
    talk(win)
    assert win.shown == "now" and win.chat_page.props["title"] == "New Conversation"
    bus.set_state("listening")
    assert rows(win)[0] == ("now", "New Conversation", "Listening…", True) and win.status.props["visible"]


def test_while_the_assistant_is_busy_the_microphone_stops_it(history):
    win, bus = window(history, state="working")
    assert mic(win) == [("media-playback-stop-symbolic", "Stop the Assistant"),
                        ("media-playback-stop-symbolic", "Stop the Assistant", False)]
    win.list.signals["row-activated"](win.list, win.list.children[1])
    talk(win)
    assert bus.called == ["Stop"] and win.shown == int(OLD * 1000)  # stopping opens nothing
    bus.set_state("idle")
    assert mic(win) == [("audio-input-microphone-symbolic", "Talk to the Assistant"),
                        ("audio-input-microphone-symbolic", "Talk to the Assistant", True)]


def test_the_microphone_when_the_assistant_is_off(history):
    win, bus = window(history, unit="disabled")
    bus.refuse = "org.freedesktop.DBus.Error.ServiceUnknown"
    shown = win.shown
    talk(win)
    dialog = answer("cancel")
    assert dialog.props["heading"] == "The Assistant Is Off" and history.GLib.spawned == [] and win.shown == shown
    talk(win)
    answer("settings")
    assert history.GLib.spawned == [["gnome-control-center", "ai"]]


def test_the_microphone_when_the_assistant_is_not_up(history):
    win, bus = window(history)
    bus.refuse = "org.freedesktop.DBus.Error.ServiceUnknown"
    talk(win)
    dialog = Dialog.shown.pop()  # OK only closes it
    assert dialog.props["heading"] == "The Assistant Is Not Ready" and dialog.props["body"] == "Try again in a moment."


# --- the search, as in Chats: the magnifier beside the menu, the bar below the header bar -------------------
def search(win, text):
    win.search_entry.props["text"] = text
    win.search_entry.signals["search-changed"](win.search_entry)


def test_the_search_finds_what_was_said(history):
    win, _bus = window(history)
    assert win.search_bar.props["child"] is win.search_entry and win.search_bar.props["key_capture_widget"] is win
    win.search_button.props["active"] = True
    win.search_button.signals["toggled"](win.search_button)
    assert win.search_bar.props["search_mode"] is True
    search(win, "  FREITAG ")  # what the assistant said, case and spaces ignored
    assert [r[0] for r in rows(win)] == [int(OLD * 1000)]
    search(win, "wlan")
    assert [r[0] for r in rows(win)] == [int(RECENT * 1000)]


def test_a_search_without_results_says_so(history):
    win, _bus = window(history)
    search(win, "Regenschirm")
    assert win.side_stack.props["visible_child_name"] == "empty" and rows(win) == []
    assert win.empty.props["title"] == "No Search Results"
    assert win.empty.props["description"] == "Try a different search"
    assert win.empty.props["icon_name"] == "system-search-symbolic" and win.empty_button.props["visible"] is False
    # closing the bar ends the search: all again
    win.search_bar.props["search_mode"] = False
    win.search_bar.signals["notify::search-mode-enabled"](win.search_bar, None)
    assert win.query == "" and win.search_entry.props["text"] == "" and win.search_button.props["active"] is False
    assert len(rows(win)) == 2 and win.side_stack.props["visible_child_name"] == "list"


def test_the_empty_page_after_a_search(conv):
    win, _bus = window(conv)
    search(win, "x")  # nothing kept at all: why, not "no results"
    assert win.empty.props["title"] == "No Conversations Yet"
    assert win.empty.props["icon_name"] == "org.plinius.Assistant-symbolic" and win.empty_button.props["visible"]


def test_opening_the_search_bar_keeps_the_list(history):
    win, _bus = window(history)
    win.search_bar.props["search_mode"] = True
    win.search_bar.signals["notify::search-mode-enabled"](win.search_bar, None)
    assert win.search_button.props["active"] is True and len(rows(win)) == 2


def test_the_starting_conversation_is_not_searched(history):
    win, bus = window(history)
    history.delete(int(RECENT * 1000))
    bus.set_state("listening")
    assert rows(win)[0][0] == "now"
    search(win, "morgen")
    assert [r[0] for r in rows(win)] == [int(OLD * 1000)]


def test_select_all_marks_what_the_search_finds(history):
    win, _bus = window(history)
    search(win, "wlan")
    press(win, win.list.children[0])
    assert win.select_all_button.props["sensitive"] is False  # all found are marked
    search(win, "")
    assert win.select_all_button.props["sensitive"] is True and marked(win) == [True, False]
    search(win, "morgen")
    win.select_all_button.signals["clicked"](win.select_all_button)
    assert win.selected == {int(OLD * 1000), int(RECENT * 1000)}


# --- the title: what the assistant's model made of the conversation (kind t of the signal Turn) ---------------
def test_a_new_title_is_shown_at_once(history):
    win, bus = window(history)
    entitle(history, RECENT, "Timer und WLAN")
    bus.turn(int(RECENT * 1000), "t", "Timer und WLAN")
    assert rows(win)[0][1] == "Timer und WLAN" and win.chat_title.props["title"] == "Timer und WLAN"
    assert texts(history, win)[0] == ("u", "Ey, Timer acht Minuten.")  # a title is no turn in the chat
