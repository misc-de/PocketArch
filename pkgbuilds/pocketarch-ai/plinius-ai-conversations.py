#!/usr/bin/python3 -I
# SPDX-License-Identifier: MIT
"""Assistant: the conversations with the voice assistant, as speech bubbles, laid out as Chats
(Chatty) lays out its chats.

The assistant (plinius-ai-assistant) only speaks and has no window; it writes every turn into
~/.local/share/plinius-ai/conversations.sqlite and sends it as the signal Turn on the session bus
(org.plinius.Assistant1). This app lists the conversations, newest first, as Chats lists its chats
(avatar, its title, the time of the last turn, the last turn below it), with a search over
everything said, and shows one as a chat: what was heard on the right, what the assistant said on the
left, a command it carried out without a word as a small mark, each with its time below as Chats
gives it. The title is what the conversation is about in a few words, as the assistant's language model
summed it up (table titles of the history); before that, or without a model, what the user said first.
The current conversation (its last turn less than ten minutes ago, the same gap the
assistant uses) follows live, with the assistant's state (listening, thinking) at its end, as the
light at the camera shows it.

Its microphone (in the list's header bar, and below the chat where Chats has its message bar) starts
the assistant as the assistant button does (Press on org.plinius.Assistant1; the assistant takes it
from this app by its AppArmor label plinius.ai-conversations, so the app runs with -I: nobody else's
code under that label), and stops it while it listens, thinks or speaks; for a phone without the
button. Conversations can be deleted here: the one shown, all, or those marked after a long press on
one in the list; how long they are kept is the assistant's history-days (org.plinius.ai, GNOME
Settings > Assistant).

A picture can be asked about too (the button beside the microphone): it opens a conversation of its own with a
line to type in, also for further questions about it. The answer comes from the model chosen in GNOME Settings >
Assistant > Image Description, on the phone alone: plinius-ai-image.service, which the app starts with the first
question and stops a minute after the last answer. The picture is kept, made smaller, in the history (table
pictures) as long as its conversation; with history-days 0 it is only shown while the app is open.
"""

import base64
import contextlib
import functools
import gettext
import http.client
import json
import os
import socket
import sqlite3
import sys
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

APP_ID = "org.plinius.Assistant"
_translation = gettext.translation("plinius-ai-conversations", fallback=True)
_, ngettext = _translation.gettext, _translation.ngettext

DATA = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "plinius-ai")
HISTORY = os.path.join(DATA, "conversations.sqlite")
GAP = 600  # seconds after the last turn a new conversation starts (as plinius-ai-assistant)
ASSISTANT = ("org.plinius.Assistant1", "/org/plinius/Assistant1", "org.plinius.Assistant1")
UNIT = "plinius-ai-assistant.service"
AI_SCHEMA = "org.plinius.ai"

IMAGE_UNIT = "plinius-ai-image.service"
IMAGE_MODEL = [os.path.join(DATA, "models", name) for name in ("image.gguf", "image-mmproj.gguf")]
IMAGE_SOCKET = os.path.join(GLib.get_user_runtime_dir(), "plinius-ai-image", "llm.sock")
IMAGE_SIDE = 1024       # pixels of the longer side the model gets and the history keeps
IMAGE_START = 120       # seconds its model may take to load
IMAGE_KEEP = 60         # seconds it stays after an answer, for the next question
IMAGE_TURNS = 6         # questions and answers before this one it is told
IMAGE_SYSTEM = ("You answer questions about the user's picture. Answer briefly, in the language of the question, in "
                "plain text without Markdown. Say so if the picture does not show it.")

ICON = "org.plinius.Assistant-symbolic"

# As Chats (Chatty 0.8, src/css/style.css): its bubbles (incoming bubble_white, outgoing bubble_blue),
# the footer below them, the bold row title and the unread badge (here: the conversation going on)
CSS = """
.chat { padding: 12px 0; }
.message_bubble { font-size: 15px; color: @theme_fg_color; border-radius: 9px; padding: 6px 12px;
                  box-shadow: 0 1px 1px 0 rgba(0,0,0,.05), 0 1px 2px 2px rgba(0,0,0,.05); }
.bubble_white { background-color: mix(@theme_bg_color, @theme_fg_color, .05); }
.bubble_blue { background-color: alpha(@accent_bg_color, 0.3); }
.message_footer { font-size: 12px; }
.bold-label { font-weight: bold; }
.unread-badge { background-color: @theme_selected_bg_color; color: white; font-weight: bold; font-size: 0.8em;
                border-radius: 9999px; min-width: 0.7em; padding: 2px 6px; }
row:selected .unread-badge { background-color: white; color: @theme_selected_bg_color; }
.picture { border-radius: 9px; }
.mark { padding: 3px 12px; border-radius: 999px; font-size: 13px;
        background: alpha(@accent_color, 0.16); color: @accent_color; }
.mark.no { background: alpha(currentColor, 0.08); color: alpha(currentColor, 0.7); }
.state { font-size: 12px; opacity: 0.6; }
.dots { animation: dots 1.2s ease-in-out infinite; font-weight: bold; }
@keyframes dots { 0% { opacity: 0.25; } 50% { opacity: 1; } 100% { opacity: 0.25; } }
"""


class Refused(Exception):
    """The model did not answer."""


# --- the history ------------------------------------------------------------------------------------------
def load(path=None):
    """The conversations, newest first: {"id", "start", "end", "title", "turns": [(kind, text, at)]}; title is
    what the assistant's model made of it in a few words (None before, or without a model). No file yet: none."""
    path = path or HISTORY
    if not os.path.exists(path):
        return []
    try:
        with contextlib.closing(sqlite3.connect(path, timeout=5)) as db:
            rows = db.execute("SELECT conversation, kind, text, at FROM turns ORDER BY id").fetchall()
            try:
                titles = dict(db.execute("SELECT conversation, title FROM titles").fetchall())
            except sqlite3.OperationalError:
                titles = {}  # an assistant from before titles
    except sqlite3.Error:
        return []
    convs = {}
    for conv, kind, text, at in rows:
        c = convs.setdefault(conv, {"id": conv, "start": at, "end": at, "title": titles.get(conv), "turns": []})
        c["turns"].append((kind, text, at))
        c["end"] = at
    return sorted(convs.values(), key=lambda c: c["end"], reverse=True)


def delete(conv=None, path=None):
    """Delete one conversation (its id), several (a collection of ids), or all of them (conv None)."""
    path = path or HISTORY
    if not os.path.exists(path):
        return
    convs = [conv] if isinstance(conv, int) else conv
    with contextlib.closing(sqlite3.connect(path, timeout=5)) as db, db:
        if convs is None:
            db.execute("DELETE FROM turns")
        else:
            db.executemany("DELETE FROM turns WHERE conversation = ?", [(c,) for c in convs])
        with contextlib.suppress(sqlite3.OperationalError):  # no titles yet
            db.execute("DELETE FROM titles WHERE conversation NOT IN (SELECT conversation FROM turns)")


def add_turn(conv, kind, text, at, picture=None, path=None):
    """A turn of a conversation about a picture into the history: p (the picture, a JPEG), u, a. The table is the
    assistant's (history_db); pictures go with their turn, whoever deletes it."""
    path = path or HISTORY
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with contextlib.closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                   "conversation INTEGER NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL)")
        db.execute("INSERT INTO turns (conversation, at, kind, text) VALUES (?, ?, ?, ?)", (conv, at, kind, text))
        if picture is not None:
            db.execute("CREATE TABLE IF NOT EXISTS pictures (conversation INTEGER PRIMARY KEY, jpeg BLOB NOT NULL)")
            db.execute("CREATE TRIGGER IF NOT EXISTS picture_gone AFTER DELETE ON turns WHEN old.kind = 'p' "
                       "BEGIN DELETE FROM pictures WHERE conversation = old.conversation; END")
            db.execute("INSERT INTO pictures (conversation, jpeg) VALUES (?, ?)", (conv, picture))


def stored_picture(conv, path=None):
    """The picture of a conversation as JPEG, None without one."""
    try:
        with contextlib.closing(sqlite3.connect(path or HISTORY, timeout=5)) as db:
            row = db.execute("SELECT jpeg FROM pictures WHERE conversation = ?", (conv,)).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def about_picture(conv):
    """Whether the conversation is one about a picture."""
    return conv is not None and any(k == "p" for k, _t, _a in conv["turns"])


def current(convs, now=None):
    """The conversation going on: the newest, if its last turn is less than GAP seconds ago."""
    now = time.time() if now is None else now
    return convs[0] if convs and now - convs[0]["end"] < GAP else None


def title(conv):
    """What the conversation is about, as the assistant summed it up; until then (or without a language model)
    what the user said first (a conversation may start with a timer going off: then that)."""
    if conv.get("title"):
        return conv["title"]
    texts = [t for k, t, _a in conv["turns"] if k == "u" and t] or [t for _k, t, _a in conv["turns"] if t]
    return texts[0] if texts else _("Conversation")


@functools.lru_cache(maxsize=1)
def twelve_hours():
    """The desktop's clock shows 12 hours (org.gnome.desktop.interface clock-format), as Chats asks it."""
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup("org.gnome.desktop.interface", True) if source is not None else None
    if schema is None or not schema.has_key("clock-format"):
        return False
    return Gio.Settings.new("org.gnome.desktop.interface").get_string("clock-format") == "12h"


def when(at, now=None, detailed=False):
    """A time as Chats gives it (chatty-clock.c): in the list the time today, the short weekday within a
    week, else the date; detailed (below a bubble) "Just Now", minutes ago within the hour, "Today, 14:35",
    "Yesterday, 14:35", the weekday with the time, else the date with the time."""
    now = time.time() if now is None else now
    d = GLib.DateTime.new_from_unix_local(int(at))
    today = GLib.DateTime.new_from_unix_local(int(now))
    clock = d.format("%I:%M %p" if twelve_hours() else "%H:%M")
    days = (GLib.Date.new_dmy(today.get_day_of_month(), today.get_month(), today.get_year()).get_julian()
            - GLib.Date.new_dmy(d.get_day_of_month(), d.get_month(), d.get_year()).get_julian())
    span = now - at
    if span < 0 and days < 0:  # in the future (the clock was wrong): the date
        return f"{d.format('%x')}, {clock}" if detailed else d.format("%x")
    if detailed and span < 60:
        return _("Just Now")
    if detailed and span < 3600:
        n = int(span // 60)
        return ngettext("{n} minute ago", "{n} minutes ago", n).format(n=n)
    if days <= 0:
        return _("Today, {time}").format(time=clock) if detailed else clock
    if days == 1 and detailed:
        return _("Yesterday, {time}").format(time=clock)
    if days < 7:
        return f"{d.format('%A')}, {clock}" if detailed else d.format("%a")
    return f"{d.format('%x')}, {clock}" if detailed else d.format("%x")


def mark_text(kind, text):
    """The small mark of a turn without words: a command carried out, or a question answered no."""
    if kind == "c":
        return "✕ " + _("Cancelled")
    return "✓ " + (text or _("Done"))


def preview(conv):
    """The last turn, on one line, as Chats shows a chat's last message below its name."""
    kind, text, _at = conv["turns"][-1]
    text = _("Picture") if kind == "p" else text if kind in ("u", "a") else mark_text(kind, text)
    return " ".join(text.split())


def matches(conv, query):
    """The search: the title and everything said in the conversation, either side, case ignored."""
    texts = [conv.get("title") or ""] + [t for _k, t, _a in conv["turns"]]
    return not query or any(query in t.casefold() for t in texts if t)


def state_text(state):
    """What the assistant does, below the conversation starting now."""
    return {"listening": _("Listening…"), "working": _("Thinking…")}.get(state, "")


def history_days():
    """org.plinius.ai history-days; 30 without the schema."""
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup(AI_SCHEMA, True) is None:
        return 30
    return Gio.Settings.new(AI_SCHEMA).get_uint("history-days")


def assistant_on(bus):
    """The assistant's user unit is enabled (or runs)."""
    try:
        r = bus.call_sync("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
                          "GetUnitFileState", GLib.Variant("(s)", (UNIT,)), GLib.VariantType("(s)"),
                          Gio.DBusCallFlags.NONE, 2000, None)
    except GLib.Error:
        return False
    return r.unpack()[0] in ("enabled", "enabled-runtime", "linked", "alias")


# --- the model that sees pictures --------------------------------------------------------------------------
def image_model():
    """Whether a model for pictures is chosen (GNOME Settings > Assistant > Image Description) and there."""
    return all(os.path.exists(path) for path in IMAGE_MODEL)


def to_jpeg(pixbuf):
    ok, data = pixbuf.save_to_bufferv("jpeg", ["quality"], ["88"])
    if not ok:
        raise ValueError("no JPEG")
    return bytes(data)


def read_picture(path):
    """A picture file, upright and at most IMAGE_SIDE pixels long, as JPEG: what the model and the history get.
    Transparent parts become white."""
    _format, width, height = GdkPixbuf.Pixbuf.get_file_info(path)
    if max(width, height) > IMAGE_SIDE:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, IMAGE_SIDE, IMAGE_SIDE, True)
    else:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
    pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
    if pixbuf.get_has_alpha():
        pixbuf = pixbuf.composite_color_simple(pixbuf.get_width(), pixbuf.get_height(), GdkPixbuf.InterpType.NEAREST,
                                               255, 16, 0xffffff, 0xffffff)
    return to_jpeg(pixbuf)


class ImageConnection(http.client.HTTPConnection):
    """To the model's server on its Unix socket."""

    def __init__(self, timeout):
        super().__init__("localhost", timeout=timeout)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(IMAGE_SOCKET)


def image_messages(jpeg, turns):
    """The conversation as the model reads it: the picture with the first of the last questions, then questions
    and answers in turn; the last of turns is the question asked now."""
    said = [(k, t) for k, t, _a in turns if k in ("u", "a") and t][-IMAGE_TURNS - 1:]
    while said and said[0][0] == "a":
        said.pop(0)
    messages = [{"role": "system", "content": IMAGE_SYSTEM}]
    for kind, text in said:
        role = "user" if kind == "u" else "assistant"
        if messages[-1]["role"] == role:  # a question stopped before its answer
            messages[-1]["content"] += "\n" + text
        else:
            messages.append({"role": role, "content": text})
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    messages[1]["content"] = [{"type": "image_url", "image_url": {"url": url}},
                              {"type": "text", "text": messages[1]["content"]}]
    return messages


class Question(threading.Thread):
    """One question about a picture: starts the model, asks it and hands on(text so far) and done(error or
    None) to the main loop; nothing more after stop()."""

    def __init__(self, bus, messages, on, done):
        super().__init__(daemon=True)
        self.bus, self.messages, self.on, self.done = bus, messages, on, done
        self.stopped, self.sock = threading.Event(), None

    def stop(self):
        self.stopped.set()
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)  # the server ends the answer with its connection

    def tell(self, cb, *args):
        def run():
            if not self.stopped.is_set():
                cb(*args)
            return False
        GLib.idle_add(run)

    def run(self):
        error = None
        try:
            self.start_model()
            self.ask()
        except (GLib.Error, OSError, http.client.HTTPException, ValueError, LookupError, Refused) as e:
            error = str(e) or type(e).__name__
        self.tell(self.done, error)

    def start_model(self):
        control_image(self.bus, "StartUnit")
        begun = time.monotonic()
        while not self.stopped.is_set():
            conn = ImageConnection(5)
            try:
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    return
            except (OSError, http.client.HTTPException):
                pass  # not there yet
            finally:
                conn.close()
            waited = time.monotonic() - begun
            # Ended at once (no memory, no model file): no use in waiting. A moment for systemd to start it first
            if waited > IMAGE_START or waited > 1 and image_state(self.bus) in ("inactive", "failed"):
                raise Refused("the model did not start")
            self.stopped.wait(0.2)

    def ask(self):
        body = {"model": "x", "temperature": 0.0, "max_tokens": 500, "stream": True, "messages": self.messages,
                "chat_template_kwargs": {"enable_thinking": False}}
        conn = ImageConnection(300)
        text = ""
        try:
            conn.connect()
            self.sock = conn.sock  # http.client gives it up once the answer starts
            if self.stopped.is_set():
                return
            conn.request("POST", "/v1/chat/completions", json.dumps(body).encode(),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise Refused(f"HTTP {response.status}")
            for line in response:
                if not line.startswith(b"data: ") or line.startswith(b"data: [DONE]"):
                    continue
                choices = json.loads(line[6:]).get("choices")
                piece = choices[0]["delta"].get("content") if choices else None
                if piece:
                    text += piece
                    self.tell(self.on, text)
        finally:
            conn.close()
        if not text.strip():
            raise Refused("no answer")


def control_image(bus, method):
    """StartUnit or StopUnit for the server of the model that sees pictures."""
    bus.call_sync("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager", method,
                  GLib.Variant("(ss)", (IMAGE_UNIT, "replace")), None, Gio.DBusCallFlags.NONE, 10000, None)


def image_state(bus):
    """The unit's ActiveState; None when systemd does not say."""
    try:
        path = bus.call_sync("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                             "org.freedesktop.systemd1.Manager", "LoadUnit", GLib.Variant("(s)", (IMAGE_UNIT,)),
                             GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
        return bus.call_sync("org.freedesktop.systemd1", path, "org.freedesktop.DBus.Properties", "Get",
                             GLib.Variant("(ss)", ("org.freedesktop.systemd1.Unit", "ActiveState")),
                             GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
    except GLib.Error:
        return None


# --- the window ---------------------------------------------------------------------------------------------
def bubble(kind, text):
    """One turn's bubble as Chats draws a message (chatty-message-row): u right in the outgoing colour,
    a left in the incoming one, d/c a mark on the left."""
    label = Gtk.Label(label=text if kind in ("u", "a") else mark_text(kind, text), wrap=True,
                      wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, selectable=False)
    if kind in ("u", "a"):
        label.add_css_class("message_bubble")
        label.add_css_class("bubble_blue" if kind == "u" else "bubble_white")
    else:
        label.add_css_class("mark")
        if kind == "c":
            label.add_css_class("no")
    label.set_halign(Gtk.Align.END if kind == "u" else Gtk.Align.START)
    for side in ("start", "end", "top"):
        getattr(label, f"set_margin_{side}")(3)
    return label


def picture_bubble(jpeg):
    """The picture asked about, on the user's side; a mark where it is gone."""
    try:
        texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(jpeg or b""))
    except GLib.Error:
        return bubble("d", _("Picture"))
    picture = Gtk.Picture(paintable=texture, content_fit=Gtk.ContentFit.SCALE_DOWN, can_shrink=True,
                          alternative_text=_("Picture"), halign=Gtk.Align.END, margin_start=3, margin_end=3,
                          margin_top=3)
    width, height = texture.get_width(), texture.get_height()
    scale = min(1, 240 / width, 280 / height)
    picture.set_size_request(max(1, round(width * scale)), max(1, round(height * scale)))
    picture.add_css_class("picture")
    picture.set_overflow(Gtk.Overflow.HIDDEN)
    return picture


def message(kind, text, at, jpeg=None):
    """One turn: its bubble (kind p: the picture) and below it its time (the footer, hidden later when the next turn came in the
    same minute, as in Chats)."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.END if kind in ("u", "p") else Gtk.Align.START)
    box.bubble = picture_bubble(jpeg) if kind == "p" else bubble(kind, text)
    box.footer = Gtk.Label(label=when(at, detailed=True), xalign=1 if kind in ("u", "p") else 0, single_line_mode=True,
                           ellipsize=Pango.EllipsizeMode.END, margin_start=3, margin_end=3, margin_top=3,
                           margin_bottom=3)
    box.footer.add_css_class("dim-label")
    box.footer.add_css_class("message_footer")
    box.at = at
    box.append(box.bubble)
    box.append(box.footer)
    return box


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=_("Assistant"), default_width=380, default_height=760)
        self.bus = app.get_dbus_connection() or Gio.bus_get_sync(Gio.BusType.SESSION)
        self.convs, self.rows = [], {}
        self.listed = []        # the conversations in the list: those the search finds
        self.query = ""         # the search, case folded
        self.shown = None      # the conversation in the chat: its id, "now" (the one starting), or None
        self.rendered = 0      # its turns already in the chat
        self.messages = []     # their widgets (bubble and time below it), for the minute tick
        self.following = False  # the chat shows the current conversation and moves on to the next
        self.state = "idle"
        self.picture = None     # the picture just chosen, before its first question (shown is "picture")
        self.unsaved = {}       # with history-days 0: conversations about pictures, only here: id -> (conv, jpeg)
        self.question = None    # the Question being answered, its conversation and the answer so far
        self.asked, self.answer = None, ""
        self.image_stop = 0     # the timer that stops the model
        self.selecting, self.selected = False, set()  # marking mode (a long press in the list): the ids marked

        self.split = Adw.NavigationSplitView(min_sidebar_width=260, max_sidebar_width=340)
        self.set_content(self.split)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 600sp"))
        self.split.set_sidebar(self.build_sidebar())
        self.split.set_content(self.build_chat())
        narrow.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(narrow)

        self.subs = [
            self.bus.signal_subscribe(ASSISTANT[0], ASSISTANT[2], "Turn", ASSISTANT[1], None,
                                      Gio.DBusSignalFlags.NONE, self.on_turn, None),
            self.bus.signal_subscribe(ASSISTANT[0], "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                      ASSISTANT[1], None, Gio.DBusSignalFlags.NONE, self.on_props, None)]
        self.state = self.read_state()
        self.update_talk()
        # once a minute: "now" and the times in the list move on
        self.tick = GLib.timeout_add_seconds(60, self.refresh)
        self.connect("close-request", self.on_close)
        self.reload()
        now = current(self.convs)
        if now is not None or self.state != "idle":
            self.open(now["id"] if now else "now", follow=True)  # opened during a conversation: straight to it
        elif self.convs:
            self.open(self.convs[0]["id"], follow=True, navigate=False)  # beside the list when there is room

    # sidebar: the list of conversations as Chats lists its chats (chatty-side-bar), or why there is none
    def build_sidebar(self):
        header = self.side_header = Adw.HeaderBar()
        talk = Gio.SimpleAction.new("talk", None)
        talk.connect("activate", self.on_talk)
        self.add_action(talk)
        self.talk_button = Gtk.Button(action_name="win.talk")
        header.pack_start(self.talk_button)
        choose = Gio.SimpleAction.new("picture", None)
        choose.connect("activate", self.on_picture)
        self.add_action(choose)
        self.picture_button = Gtk.Button(action_name="win.picture", icon_name="image-x-generic-symbolic",
                                         tooltip_text=_("Ask About a Picture"))
        header.pack_start(self.picture_button)
        menu = Gio.Menu()
        menu.append(_("Open Settings"), "win.settings")
        menu.append(_("Delete All Conversations"), "win.delete-all")
        self.menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                          tooltip_text=_("Main Menu"), primary=True)
        header.pack_end(self.menu_button)
        # the search, as in Chats: the magnifier beside the menu, the bar below the header bar; typing starts it
        self.search_button = Gtk.ToggleButton(icon_name="system-search-symbolic", tooltip_text=_("Search"))
        self.search_button.connect("toggled", lambda b: self.search_bar.set_search_mode(b.get_active()))
        header.pack_end(self.search_button)
        self.search_entry = Gtk.SearchEntry(hexpand=True)
        self.search_entry.connect("search-changed", self.on_search)
        self.search_bar = Gtk.SearchBar(child=self.search_entry)
        self.search_bar.connect_entry(self.search_entry)
        self.search_bar.set_key_capture_widget(self)
        self.search_bar.connect("notify::search-mode-enabled", self.on_search_mode)
        # marking mode: Cancel, how many are marked, mark all, delete them
        self.cancel_button = Gtk.Button(label=_("Cancel"), visible=False)
        self.cancel_button.connect("clicked", lambda *_a: self.stop_selection())
        header.pack_start(self.cancel_button)
        self.delete_selected_button = Gtk.Button(icon_name="user-trash-symbolic", visible=False,
                                                 tooltip_text=_("Delete Selected Conversations"))
        self.delete_selected_button.connect("clicked", self.on_delete_selected)
        header.pack_end(self.delete_selected_button)
        self.select_all_button = Gtk.Button(icon_name="edit-select-all-symbolic", visible=False,
                                            tooltip_text=_("Select All"))
        self.select_all_button.connect("clicked", self.on_select_all)
        header.pack_end(self.select_all_button)
        self.select_title = Adw.WindowTitle()
        for name, cb in (("settings", self.on_settings), ("delete-all", self.on_delete_all),
                         ("delete", self.on_delete)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", cb)
            self.add_action(action)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("navigation-sidebar")
        self.list.connect("row-activated", self.on_row)
        press = Gtk.GestureLongPress()
        press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)  # before the list takes the tap
        press.connect("pressed", self.on_long_press)
        self.list.add_controller(press)
        self.empty = Adw.StatusPage(icon_name=ICON)
        self.empty_button = Gtk.Button(label=_("Open Settings"), halign=Gtk.Align.CENTER)
        self.empty_button.add_css_class("pill")
        self.empty_button.connect("clicked", lambda *_a: self.on_talk() if self.empty_talks else self.on_settings())
        self.empty_talks = False  # the button below "No Conversations Yet" starts the assistant
        self.empty.set_child(self.empty_button)
        self.side_stack = Gtk.Stack()
        self.side_stack.add_named(Gtk.ScrolledWindow(child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER), "list")
        self.side_stack.add_named(self.empty, "empty")
        view = Adw.ToolbarView(content=self.side_stack)
        view.add_top_bar(header)
        view.add_top_bar(self.search_bar)
        return Adw.NavigationPage(title=_("Assistant"), child=view, tag="list")

    # content: one conversation as a chat, as Chats shows one (chatty-main-view, chatty-chat-page)
    def build_chat(self):
        header = Adw.HeaderBar()
        # the title: the conversation's avatar and what was said first
        self.chat_avatar = Adw.Avatar(size=28, show_initials=False, icon_name=ICON, halign=Gtk.Align.CENTER)
        self.chat_title = Adw.WindowTitle(title=_("Conversation"))
        title_box = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        title_box.append(self.chat_avatar)
        title_box.append(self.chat_title)
        header.set_title_widget(title_box)
        self.delete_button = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=_("Delete Conversation"),
                                        action_name="win.delete")
        header.pack_end(self.delete_button)
        self.chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.chat.add_css_class("chat")
        self.status = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, visible=False)
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.scroll.add_css_class("view")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.END)
        box.append(self.chat)
        box.append(self.status)
        self.scroll.set_child(Adw.Clamp(margin_start=12, margin_end=12, child=box))
        # where Chats has its message bar: the microphone
        self.bar_talk_content = Adw.ButtonContent()
        self.bar_talk_button = Gtk.Button(action_name="win.talk", hexpand=True, child=self.bar_talk_content)
        self.bar_talk_button.add_css_class("pill")
        self.bar_picture_button = Gtk.Button(action_name="win.picture", icon_name="image-x-generic-symbolic",
                                             tooltip_text=_("Ask About a Picture"), valign=Gtk.Align.CENTER)
        self.bar_picture_button.add_css_class("circular")
        self.talk_bar = Gtk.Box(spacing=6)
        self.talk_bar.append(self.bar_picture_button)
        self.talk_bar.append(self.bar_talk_button)
        # in a conversation about a picture instead: the line for the question, as Chats' message bar
        self.ask_entry = Gtk.Entry(hexpand=True, placeholder_text=_("What is in this picture?"))
        self.ask_entry.connect("activate", self.on_ask)
        self.ask_button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.ask_button.add_css_class("circular")
        self.ask_button.connect("clicked", self.on_ask_button)
        self.ask_bar = Gtk.Box(spacing=6, visible=False)
        self.ask_bar.append(self.ask_entry)
        self.ask_bar.append(self.ask_button)
        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=6, margin_start=12, margin_end=12)
        bar.append(self.talk_bar)
        bar.append(self.ask_bar)
        separator = Gtk.Separator()
        separator.add_css_class("sidebar")
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.append(self.scroll)
        content.append(separator)
        content.append(Adw.Clamp(margin_bottom=6, child=bar))
        view = Adw.ToolbarView(content=content)
        view.add_top_bar(header)
        self.chat_page = Adw.NavigationPage(title=_("Conversation"), child=view, tag="chat")
        return self.chat_page

    def read_state(self):
        try:
            r = self.bus.call_sync(ASSISTANT[0], ASSISTANT[1], "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (ASSISTANT[2], "State")), GLib.VariantType("(v)"),
                                   Gio.DBusCallFlags.NONE, 1000, None)
        except GLib.Error:
            return "idle"  # the assistant is off or not up yet
        return r.unpack()[0]

    def reload(self):
        """Read the history anew and rebuild the list; the chat gets what it does not show yet."""
        self.convs = sorted(load() + [conv for conv, _jpeg in self.unsaved.values()], key=lambda c: c["end"],
                            reverse=True)
        now = current(self.convs)
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        self.rows = {}
        if self.selecting:
            self.selected &= {c["id"] for c in self.convs}  # what was deleted or fell out of history-days
            self.selecting = bool(self.selected)
        self.list.set_selection_mode(Gtk.SelectionMode.NONE if self.selecting else Gtk.SelectionMode.SINGLE)
        self.listed = [c for c in self.convs if matches(c, self.query)]
        entries = list(self.listed)
        if self.state != "idle" and now is None and not self.query:
            entries.insert(0, None)  # the conversation starting now, before its first turn
        for conv in entries:
            row = self.make_row(conv, conv is None or conv is now)
            self.list.append(row)
            self.rows[row.conv] = row
        if self.shown in self.rows and not self.selecting:
            self.list.select_row(self.rows[self.shown])
        self.update_selection()
        if entries:
            self.side_stack.set_visible_child_name("list")
        elif self.query and self.convs:
            self.show_no_results()
        else:
            self.show_empty()
        self.update_chat()
        return now

    def make_row(self, conv, going_on):
        """A conversation as Chats shows a chat (chatty-list-row): the avatar, what was said first in bold
        and the time of the last turn beside it, the last turn below; the one going on with the badge Chats
        gives unread messages. While marking, a box before it (none for the one starting now)."""
        row = Gtk.ListBoxRow(activatable=True)
        row.conv = conv["id"] if conv else "now"
        grid = Gtk.Grid(column_spacing=12, row_spacing=6, margin_start=12, margin_end=12, margin_top=12,
                        margin_bottom=12)
        col = 0
        row.check = None
        if self.selecting and conv:
            # the tap goes to the row (on_row), never to the box alone
            row.check = Gtk.CheckButton(active=row.conv in self.selected, valign=Gtk.Align.CENTER, can_target=False)
            row.check.add_css_class("selection-mode")
            grid.attach(row.check, 0, 0, 1, 2)
            col = 1
        name = " ".join(title(conv).split()) if conv else _("New Conversation")
        # its colour from the conversation, not from its title: it stays when the title comes
        row.avatar = Adw.Avatar(size=32, text=str(row.conv), show_initials=False, icon_name=ICON,
                                valign=Gtk.Align.CENTER)
        grid.attach(row.avatar, col, 0, 1, 2)
        row.name = Gtk.Label(label=name, ellipsize=Pango.EllipsizeMode.END, hexpand=True, halign=Gtk.Align.START,
                             xalign=0)
        row.name.add_css_class("bold-label")
        grid.attach(row.name, col + 1, 0, 1, 1)
        row.time = Gtk.Label(label=when(conv["end"]) if conv else "", visible=conv is not None)
        row.time.add_css_class("caption")
        row.time.add_css_class("dim-label")
        grid.attach(row.time, col + 2, 0, 1, 1)
        last = preview(conv) if conv else state_text(self.state)
        row.last = Gtk.Label(label=last, visible=bool(last), halign=Gtk.Align.START, xalign=0, single_line_mode=True,
                             ellipsize=Pango.EllipsizeMode.END)
        row.last.add_css_class("caption")
        grid.attach(row.last, col + 1, 1, 1, 1)
        row.badge = None
        if going_on:
            row.badge = Gtk.Label(label=_("Now"), halign=Gtk.Align.END)
            row.badge.add_css_class("unread-badge")
            grid.attach(row.badge, col + 2, 1, 1, 1)
        row.set_child(grid)
        return row

    def show_no_results(self):
        """The search finds nothing, said as Chats says it."""
        self.empty.set_icon_name("system-search-symbolic")
        self.empty.set_title(_("No Search Results"))
        self.empty.set_description(_("Try a different search"))
        self.empty_button.set_visible(False)
        self.side_stack.set_visible_child_name("empty")

    def show_empty(self):
        """No conversation: the assistant is off, keeps nothing, or nothing was said yet."""
        self.empty.set_icon_name(ICON)
        self.empty_button.set_visible(True)
        if not assistant_on(self.bus):
            self.empty.set_title(_("The Assistant Is Off"))
            self.empty.set_description(_("Switch it on in Settings under Assistant, then press the assistant button "
                                         "and speak."))
            self.empty_button.set_label(_("Open Settings"))
            self.empty_talks = False
        elif history_days() == 0:
            self.empty.set_title(_("Conversations Are Not Kept"))
            self.empty.set_description(_("Set how long they are kept in Settings under Assistant."))
            self.empty_button.set_label(_("Open Settings"))
            self.empty_talks = False
        else:
            self.empty.set_title(_("No Conversations Yet"))
            self.empty.set_description(_("Press the assistant button or the button below and speak. What you say "
                                         "and what the assistant answers appears here."))
            self.empty_button.set_label(_("Talk to the Assistant"))
            self.empty_talks = True
        self.side_stack.set_visible_child_name("empty")

    def open(self, conv, follow=False, navigate=True):
        """Show a conversation (an id, or "now": the one starting) in the chat. follow: move on to the next
        conversation when it starts. navigate: on a narrow screen go from the list to the chat."""
        self.following = follow
        if conv != self.shown:
            self.shown = conv
            self.clear_chat()
        if conv in self.rows and not self.selecting:
            self.list.select_row(self.rows[conv])
        self.update_chat()
        if navigate:
            self.split.set_show_content(True)

    def clear_chat(self):
        self.rendered, self.messages = 0, []
        while (child := self.chat.get_first_child()) is not None:
            self.chat.remove(child)

    def on_row(self, _list, row):
        """A tap on a row: in marking mode it marks or unmarks it, else its conversation opens."""
        if self.selecting:
            self.toggle(row.conv)
            return
        now = current(self.convs)
        self.open(row.conv, follow=row.conv == "now" or (now is not None and now["id"] == row.conv))

    # the search
    def on_search(self, entry):
        self.query = entry.get_text().strip().casefold()
        self.reload()

    def on_search_mode(self, bar, _pspec):
        """The bar opened (the magnifier, or typing) or closed (the magnifier, Escape): closed, the search
        ends and the list shows all again."""
        on = bar.get_search_mode()
        self.search_button.set_active(on)
        if not on and self.query:
            self.query = ""
            self.search_entry.set_text("")
            self.reload()

    # marking mode
    def on_long_press(self, gesture, _x, y):
        """A long press on a conversation starts marking with it (in marking mode: marks or unmarks it)."""
        row = self.list.get_row_at_y(int(y))
        if row is None or row.conv == "now":
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)  # the tap that ends it does not open or toggle
        if self.selecting:
            self.toggle(row.conv)
        else:
            self.selecting, self.selected = True, {row.conv}
            self.reload()

    def toggle(self, conv):
        """Mark or unmark a conversation; the last one unmarked ends marking."""
        if conv == "now":
            return
        self.selected ^= {conv}
        if not self.selected:
            self.stop_selection()
            return
        self.rows[conv].check.set_active(conv in self.selected)
        self.update_selection()

    def stop_selection(self):
        self.selecting, self.selected = False, set()
        self.reload()

    def update_selection(self):
        """The list's header bar: in marking mode Cancel, the number marked, Select All and Delete."""
        for w in (self.cancel_button, self.select_all_button, self.delete_selected_button):
            w.set_visible(self.selecting)
        for w in (self.menu_button, self.talk_button, self.picture_button, self.search_button):
            w.set_visible(not self.selecting)
        n = len(self.selected)
        self.select_title.set_title(ngettext("{n} Selected", "{n} Selected", n).format(n=n))
        self.side_header.set_title_widget(self.select_title if self.selecting else None)
        self.select_all_button.set_sensitive(not {c["id"] for c in self.listed} <= self.selected)

    def on_select_all(self, *_a):
        """All in the list: those the search finds."""
        for conv in self.listed:
            self.selected.add(conv["id"])
            self.rows[conv["id"]].check.set_active(True)
        self.update_selection()

    def follow(self, conv):
        """The chat moves on to the conversation going on; the list, if it is what is seen, stays."""
        self.open(conv, follow=True, navigate=self.split.get_show_content())

    def conversation(self, conv_id):
        return next((c for c in self.convs if c["id"] == conv_id), None)

    def update_chat(self):
        """Bring the chat up to date: new turns appended, the title, the assistant's state at its end."""
        conv = self.conversation(self.shown)
        if conv is None and self.shown not in (None, "now", "picture"):
            # deleted (here, or it fell out of history-days): back to the list, the newest beside it
            self.shown = None
            self.clear_chat()
            self.split.set_show_content(False)
            if self.convs:
                self.open(self.convs[0]["id"], follow=True, navigate=False)
            return
        turns = conv["turns"] if conv else []
        if self.shown == "picture":
            turns = [("p", "", self.picture[1])]
        for kind, text, at in turns[self.rendered:]:
            if self.messages and int(self.messages[-1].at // 60) == int(at // 60):
                self.messages[-1].footer.set_visible(False)  # as Chats: one time below a minute's turns
            msg = message(kind, text, at, self.jpeg(self.shown) if kind == "p" else None)
            self.chat.append(msg)
            self.messages.append(msg)
        added = len(turns) > self.rendered
        self.rendered = len(turns)
        name = " ".join(title(conv).split()) if conv else _("New Conversation") if self.shown in ("now", "picture") \
            else _("Conversation")
        self.chat_page.set_title(name)
        self.chat_title.set_title(name)
        self.chat_avatar.set_text(str(self.shown))
        self.delete_button.set_sensitive(conv is not None)
        live = conv is not None and conv is current(self.convs) or self.shown == "now"
        self.show_state(self.state if live else "idle")
        self.update_ask()
        if added or live:
            GLib.idle_add(self.scroll_down)

    def show_state(self, state):
        """While the assistant listens: dots on the user's side; while it thinks: on its own side."""
        while (child := self.status.get_first_child()) is not None:
            self.status.remove(child)
        if self.question is not None and self.shown == self.asked:
            state = "working"
            if self.answer:  # what the model wrote so far
                self.status.append(bubble("a", self.answer))
                self.status.set_visible(True)
                return
        if state not in ("listening", "working"):
            self.status.set_visible(False)
            return
        side = Gtk.Align.END if state == "listening" else Gtk.Align.START
        dots = Gtk.Label(label="• • •", halign=side, margin_start=3, margin_end=3, margin_top=3)
        dots.add_css_class("message_bubble")
        dots.add_css_class("bubble_blue" if state == "listening" else "bubble_white")
        dots.add_css_class("dots")
        caption = Gtk.Label(label=state_text(state), halign=side, margin_start=3, margin_end=3, margin_top=3)
        caption.add_css_class("state")
        for w in (dots, caption):
            self.status.append(w)
        self.status.set_visible(True)

    def scroll_down(self):
        adj = self.scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    # the assistant
    def on_turn(self, conn, sender, path, iface, signal, params, data):
        """A turn, or (kind t) a conversation's new title: the list and the chat read the history anew."""
        conv_id = params.unpack()[0]
        follow = self.following or self.shown is None  # nothing open yet: the conversation going on
        self.reload()
        if follow and self.shown != conv_id:
            self.follow(conv_id)

    def on_props(self, conn, sender, path, iface, signal, params, data):
        _iface, changed, _gone = params.unpack()
        if "State" not in changed:
            return
        self.state = changed["State"]
        self.update_talk()
        now = self.reload()
        if self.state != "idle" and now is None and (self.following or self.shown is None):
            self.follow("now")  # a new conversation starts: the chat moves on to it
        elif self.state == "idle" and self.shown == "now" and now is None:
            self.leave_now()

    # the microphone button
    def update_talk(self):
        """Idle: the microphone starts the assistant; listening, thinking or speaking: it stops it. The one
        below the chat says so in words, suggested while idle as Chats' send button."""
        idle = self.state == "idle"
        icon = "audio-input-microphone-symbolic" if idle else "media-playback-stop-symbolic"
        text = _("Talk to the Assistant") if idle else _("Stop the Assistant")
        self.talk_button.set_icon_name(icon)
        self.talk_button.set_tooltip_text(text)
        self.bar_talk_content.set_icon_name(icon)
        self.bar_talk_content.set_label(text)
        if idle:
            self.bar_talk_button.add_css_class("suggested-action")
        else:
            self.bar_talk_button.remove_css_class("suggested-action")

    def on_talk(self, *_a):
        """Press as the assistant button does (Stop while it is busy); the chat goes to the conversation it
        goes on in."""
        method = "Press" if self.state == "idle" else "Stop"
        self.bus.call(ASSISTANT[0], ASSISTANT[1], ASSISTANT[2], method, None, None, Gio.DBusCallFlags.NONE, 3000,
                      None, self.talked, method)

    def talked(self, bus, result, method):
        try:
            bus.call_finish(result)
        except GLib.Error as e:
            print(f"plinius-ai-conversations: {method}: {e.message}", file=sys.stderr)
            self.unreachable()
            return
        if method == "Press":
            now = current(self.convs)
            self.open(now["id"] if now else "now", follow=True)

    def unreachable(self):
        """The assistant did not answer: switched off (Settings), or not up yet."""
        if not assistant_on(self.bus):
            dialog = Adw.AlertDialog(heading=_("The Assistant Is Off"),
                                     body=_("Switch it on in Settings under Assistant."))
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("settings", _("Open Settings"))
            dialog.set_response_appearance("settings", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("settings")
            dialog.set_close_response("cancel")
            dialog.connect("response", lambda _d, r: self.on_settings() if r == "settings" else None)
        else:
            dialog = Adw.AlertDialog(heading=_("The Assistant Is Not Ready"), body=_("Try again in a moment."))
            dialog.add_response("close", _("OK"))
        dialog.present(self)

    def leave_now(self):
        """The conversation that was starting never got a turn (nothing heard): back to where it was."""
        if self.convs:
            self.follow(self.convs[0]["id"])
        else:
            self.shown = None
            self.clear_chat()
            self.split.set_show_content(False)

    def refresh(self):
        """Once a minute: the times in the list and below the bubbles ("2 minutes ago") move on."""
        for msg in self.messages:
            msg.footer.set_label(when(msg.at, detailed=True))
        self.reload()
        return True

    # a picture and the questions about it
    def on_picture(self, *_a):
        """Choose a picture; without a model that sees pictures, say where to choose one."""
        if not image_model():
            dialog = Adw.AlertDialog(heading=_("No Model for Pictures"),
                                     body=_("Choose one in Settings under Assistant, Image Description."))
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("settings", _("Open Settings"))
            dialog.set_response_appearance("settings", Adw.ResponseAppearance.SUGGESTED)
            dialog.set_default_response("settings")
            dialog.set_close_response("cancel")
            dialog.connect("response", lambda _d, r: self.on_settings() if r == "settings" else None)
            dialog.present(self)
            return
        images = Gtk.FileFilter()
        images.set_name(_("Pictures"))
        images.add_mime_type("image/*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(images)
        dialog = Gtk.FileDialog(title=_("Ask About a Picture"), filters=filters)
        folder = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
        if folder:
            dialog.set_initial_folder(Gio.File.new_for_path(folder))
        dialog.open(self, None, self.picture_chosen)

    def picture_chosen(self, dialog, result):
        try:
            path = dialog.open_finish(result).get_path()
        except GLib.Error:
            return  # cancelled
        try:
            jpeg = read_picture(path)
        except (GLib.Error, TypeError, ValueError) as e:  # TypeError: no local file, or no picture
            print(f"plinius-ai-conversations: picture: {e}", file=sys.stderr)
            self.say(_("The Picture Cannot Be Read"), _("Choose another one."))
            return
        self.picture = (jpeg, time.time())
        self.shown = None  # a picture chosen before and not asked about gives way
        self.open("picture")
        self.ask_entry.grab_focus()

    def say(self, heading, body):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("close", _("OK"))
        dialog.present(self)

    def jpeg(self, conv):
        """The picture of a conversation."""
        if conv == "picture":
            return self.picture[0]
        return self.unsaved[conv][1] if conv in self.unsaved else stored_picture(conv)

    def update_ask(self):
        """Below a conversation about a picture the line for a question, else the microphone. While an answer
        comes the button stops it."""
        about = self.shown == "picture" or about_picture(self.conversation(self.shown))
        self.talk_bar.set_visible(not about)
        self.ask_bar.set_visible(about)
        busy = self.question is not None
        self.ask_button.set_icon_name("media-playback-stop-symbolic" if busy else "document-send-symbolic")
        self.ask_button.set_tooltip_text(_("Stop the Answer") if busy else _("Ask"))
        if busy:
            self.ask_button.remove_css_class("suggested-action")
        else:
            self.ask_button.add_css_class("suggested-action")

    def on_ask_button(self, *_a):
        if self.question is None:
            self.on_ask()
            return
        self.question.stop()
        self.answered("stopped")

    def on_ask(self, *_a):
        """The question typed, or the one the empty line shows, to the model."""
        if self.question is not None:
            return
        if not image_model():
            self.on_picture()  # says where to choose one
            return
        text = self.ask_entry.get_text().strip() or _("What is in this picture?")
        jpeg = self.jpeg(self.shown)
        if jpeg is None:
            return
        conv = self.shown
        if conv == "picture":
            conv = int(time.time() * 1000)
            self.keep(conv, "p", "", jpeg)
        self.keep(conv, "u", text)
        self.ask_entry.set_text("")
        if self.image_stop:
            GLib.source_remove(self.image_stop)
            self.image_stop = 0
        self.reload()
        self.asked, self.answer = conv, ""
        self.question = Question(self.bus, image_messages(jpeg, self.conversation(conv)["turns"]), self.on_answer,
                                 self.answered)
        self.question.start()
        self.open(conv)
        self.picture = None

    def keep(self, conv, kind, text, jpeg=None):
        """A turn into the history; with history-days 0, or when it cannot be written, only into this window."""
        at = time.time()
        if conv not in self.unsaved and history_days() > 0:
            try:
                add_turn(conv, kind, text, at, jpeg)
                return
            except (sqlite3.Error, OSError) as e:
                print(f"plinius-ai-conversations: history: {e}", file=sys.stderr)
        if conv not in self.unsaved:
            old = self.conversation(conv) or {"id": conv, "start": at, "end": at, "title": None, "turns": []}
            self.unsaved[conv] = (old, jpeg if jpeg is not None else stored_picture(conv))
        entry = self.unsaved[conv][0]
        entry["turns"].append((kind, text, at))
        entry["end"] = at

    def on_answer(self, text):
        self.answer = text
        if self.shown == self.asked:
            self.show_state("working")
            GLib.idle_add(self.scroll_down)

    def answered(self, error):
        """The answer is complete, was stopped or did not come: what is there of it stays."""
        text = self.answer.strip()
        if text and any(c["id"] == self.asked for c in self.convs):  # not deleted meanwhile
            self.keep(self.asked, "a", text)
        self.question, self.answer = None, ""
        self.image_stop = GLib.timeout_add_seconds(IMAGE_KEEP, self.stop_image)
        self.reload()
        if error and error != "stopped":
            print(f"plinius-ai-conversations: {IMAGE_UNIT}: {error}", file=sys.stderr)
            self.say(_("No Answer"), _("The model could not answer. Try again, or choose another one in Settings under "
                                       "Assistant, Image Description."))

    def stop_image(self):
        self.image_stop = 0
        try:
            control_image(self.bus, "StopUnit")
        except GLib.Error as e:
            print(f"plinius-ai-conversations: {IMAGE_UNIT}: {e.message}", file=sys.stderr)
        return False

    # deleting
    def remove(self, convs=None):
        """Delete these conversations, or all; a question about a picture in one of them ends."""
        for conv in list(self.unsaved):
            if convs is None or conv in convs:
                del self.unsaved[conv]
        if self.question is not None and (convs is None or self.asked in convs):
            self.answer = ""
            self.question.stop()
            self.answered("stopped")
        delete(convs)

    def on_delete(self, *_a):
        if self.conversation(self.shown) is None:
            return
        conv = self.shown
        self.confirm(_("Delete Conversation?"), _("It is removed from this phone."), lambda: self.remove({conv}))

    def on_delete_selected(self, *_a):
        convs = set(self.selected)  # the button is there only while something is marked
        n = len(convs)
        if n == 1:
            heading, body = _("Delete Conversation?"), _("It is removed from this phone.")
        else:
            heading = ngettext("Delete {n} Conversation?", "Delete {n} Conversations?", n).format(n=n)
            body = _("They are removed from this phone.")

        def gone():
            self.remove(convs)
            self.selecting, self.selected = False, set()
        self.confirm(heading, body, gone)

    def on_delete_all(self, *_a):
        if not self.convs:
            return
        self.confirm(_("Delete All Conversations?"),
                     _("All conversations with the assistant are removed from this phone."), self.remove)

    def confirm(self, heading, body, action):
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def answered(_d, response):
            if response == "delete":
                action()
                self.reload()
        dialog.connect("response", answered)
        dialog.present(self)

    def on_settings(self, *_a):
        try:
            GLib.spawn_async(["gnome-control-center", "ai"], flags=GLib.SpawnFlags.SEARCH_PATH)
        except GLib.Error:
            pass

    def on_close(self, *_a):
        for s in self.subs:
            self.bus.signal_unsubscribe(s)
        GLib.source_remove(self.tick)
        if self.question is not None:
            self.question.stop()
        if self.image_stop:
            GLib.source_remove(self.image_stop)
        if self.question is not None or self.image_stop:
            self.stop_image()
        return False


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        (self.get_active_window() or Window(self)).present()


def main(argv=None):
    return App().run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    sys.exit(main())
