# plinius-ai-conversations: the Assistant app, the conversations with the voice assistant as speech
# bubbles. GTK and libadwaita are faked (the widgets it fills by small containers below); the history is a
# real SQLite file in the test's directory, the session bus a fake.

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
    for ns, names in ((m.Gtk, ("ListBox", "Box", "Label", "Stack", "ScrolledWindow", "Button", "MenuButton",
                              "CheckButton", "GestureLongPress")),
                      (m.Adw, ("NavigationSplitView", "ActionRow", "StatusPage", "HeaderBar", "ToolbarView",
                               "NavigationPage", "Clamp", "WindowTitle"))):
        for n in names:
            monkeypatch.setattr(ns, n, Widget)
    monkeypatch.setattr(m.Adw, "AlertDialog", Dialog)
    Dialog.shown = []
    glib = FakeGLib(spawned=[])
    glib.spawn_async = lambda argv, flags=None: glib.spawned.append(argv)
    monkeypatch.setattr(m, "GLib", glib)
    monkeypatch.setattr(m, "history_days", lambda: 30)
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
    """The chat as (kind, text): u/a bubbles, d/c marks, when the stamp."""
    out = []
    for w in win.chat.children:
        kind = ("u" if "user" in w.classes else "a") if "bubble" in w.classes else \
            ("c" if "no" in w.classes else "d") if "mark" in w.classes else "when"
        out.append((kind, w.props["label"]))
    return out


NOW = time.time()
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


def test_when(conv):
    now = local(0, 18)
    assert conv.when(local(0), now) == "14:35" and conv.when(local(0), now, long=True) == "Today, 14:35"
    assert conv.when(local(1), now) == "Yesterday" and conv.when(local(1), now, long=True) == "Yesterday, 14:35"
    day = GLib.DateTime.new_from_unix_local(int(local(3)))
    assert conv.when(local(3), now) == day.format("%A")
    assert conv.when(local(3), now, long=True) == day.format("%A") + ", 14:35"
    date = GLib.DateTime.new_from_unix_local(int(local(30))).format("%x")
    assert conv.when(local(30), now) == date and conv.when(local(30), now, long=True) == date + ", 14:35"
    assert conv.when(time.time()) == GLib.DateTime.new_now_local().format("%H:%M")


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
def test_bubbles_sides_and_marks(conv):
    u, a, d, c = (conv.bubble(k, t) for k, t in (("u", "Hallo"), ("a", "Hi"), ("d", ""), ("c", "")))
    assert u.classes == {"bubble", "user"} and u.props["halign"] is conv.Gtk.Align.END
    assert u.props["margin_start"] == 48 and u.props["margin_end"] == 0
    assert a.classes == {"bubble", "assistant"} and a.props["halign"] is conv.Gtk.Align.START
    assert a.props["margin_end"] == 48
    assert d.classes == {"mark"} and d.props["label"] == "✓ Done"
    assert c.classes == {"mark", "no"} and c.props["label"] == "✕ Cancelled"
    assert u.props["wrap"] and u.props["label"] == "Hallo"


# --- the window ---------------------------------------------------------------------------------------------
def window(m, state="idle", unit="enabled"):
    bus = Bus(state, unit)
    return m.Window(App(bus)), bus


def rows(win):
    return [(r.conv, r.props["title"], [s.props["label"] for s in r.children]) for r in win.list.children]


def test_opened_during_a_conversation_goes_straight_to_it(history):
    win, bus = window(history)
    assert win.shown == int(RECENT * 1000) and win.following and win.split.props["show_content"] is True
    assert rows(win) == [(int(RECENT * 1000), "Ey, Timer acht Minuten.", ["Now"]),
                         (int(OLD * 1000), "Was steht morgen an?", [])]
    assert texts(history, win) == [("when", history.when(RECENT, long=True)), ("u", "Ey, Timer acht Minuten."),
                                   ("d", "✓ Okay, 8 Minuten."), ("u", "WLAN aus."), ("a", "WLAN echt aus?"),
                                   ("u", "Nee."), ("c", "✕ Cancelled")]
    assert win.chat_page.props["title"] == "Ey, Timer acht Minuten." and win.delete_button.props["sensitive"]
    assert [member for _i, member, _c in bus.subs] == ["Turn", "PropertiesChanged"]
    assert win.list.props["selected"] is win.list.children[0] and win.side_stack.props["visible_child_name"] == "list"


def test_opened_later_shows_the_list_with_the_newest_beside_it(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Was steht morgen an?")])])
    win, _bus = window(conv)
    assert win.shown == int(OLD * 1000) and win.following and "show_content" not in win.split.props
    assert rows(win) == [(int(OLD * 1000), "Was steht morgen an?", [])]


def test_titles_are_escaped_for_the_row(conv):
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(OLD, [("u", "Tom & Jerry <3")])])
    win, _bus = window(conv)
    assert rows(win)[0][1] == "Tom &amp; Jerry &lt;3"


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
    assert win.shown == "now" and rows(win) == [("now", "New Conversation", ["Now"])]
    assert win.chat_page.props["title"] == "New Conversation"
    dots, caption = win.status.children
    assert "dots" in dots.classes and "user" in dots.classes and dots.props["halign"] is conv.Gtk.Align.END
    assert caption.props["label"] == "Listening…" and win.status.props["visible"]
    # its first turn: the conversation is real now and the chat shows it
    import os
    os.makedirs(os.path.dirname(conv.HISTORY))
    write(conv, [(RECENT, [("u", "Wie spät ist es?")])])
    bus.set_state("working")
    bus.turn(int(RECENT * 1000))
    assert win.shown == int(RECENT * 1000) and texts(conv, win)[1:] == [("u", "Wie spät ist es?")]
    dots, caption = win.status.children
    assert "assistant" in dots.classes and caption.props["label"] == "Thinking…"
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
    with sqlite3.connect(history.HISTORY) as db:  # into the same conversation, as the assistant writes them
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
    assert texts(history, win) == [("when", history.when(OLD, long=True)), ("u", "Was steht morgen an?"),
                                   ("a", "Freitag ist noch frei.")]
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
    assert history.GLib.fire(sid) is True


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
    return [r.props["prefix"].props["active"] if "prefix" in r.props else None for r in win.list.children]


def header(win):
    """What the list's header bar shows: the menu, or Cancel, the count, Select All and Delete."""
    if not win.selecting:
        assert win.side_header.props["title_widget"] is None and win.menu_button.props["visible"] is True
        assert win.talk_button.props["visible"] is True
        assert not any(b.props["visible"] for b in (win.cancel_button, win.select_all_button,
                                                    win.delete_selected_button))
        return None
    assert win.side_header.props["title_widget"] is win.select_title and win.menu_button.props["visible"] is False
    assert win.talk_button.props["visible"] is False  # Cancel is where it was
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
    check = win.list.children[1].props["prefix"]
    assert check.props["can_target"] is False and "selection-mode" in check.classes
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
    return [(b.props["icon_name"], b.props["tooltip_text"]) for b in (win.talk_button, win.chat_talk_button)]


def talk(win):
    win.lookup_action("talk")  # the buttons go through win.talk
    win.on_talk()


def test_the_microphone_starts_the_assistant_in_the_conversation_going_on(history):
    win, bus = window(history)
    assert win.talk_button.props["action_name"] == win.chat_talk_button.props["action_name"] == "win.talk"
    assert win.chat_talk_button.props["visible"] is False  # beside the list the list's microphone is enough
    assert mic(win) == [("audio-input-microphone-symbolic", "Talk to the Assistant")] * 2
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
    assert rows(win)[0] == ("now", "New Conversation", ["Now"]) and win.status.props["visible"]


def test_while_the_assistant_is_busy_the_microphone_stops_it(history):
    win, bus = window(history, state="working")
    assert mic(win) == [("media-playback-stop-symbolic", "Stop the Assistant")] * 2
    win.list.signals["row-activated"](win.list, win.list.children[1])
    talk(win)
    assert bus.called == ["Stop"] and win.shown == int(OLD * 1000)  # stopping opens nothing
    bus.set_state("idle")
    assert mic(win) == [("audio-input-microphone-symbolic", "Talk to the Assistant")] * 2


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
