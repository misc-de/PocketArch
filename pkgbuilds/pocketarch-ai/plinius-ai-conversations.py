#!/usr/bin/python3 -I
# SPDX-License-Identifier: MIT
"""Assistant: the conversations with the voice assistant, as speech bubbles.

The assistant (plinius-ai-assistant) only speaks and has no window; it writes every turn into
~/.local/share/plinius-ai/conversations.sqlite and sends it as the signal Turn on the session bus
(org.plinius.Assistant1). This app lists the conversations, newest first, and shows one as a chat:
what was heard on the right, what the assistant said on the left, a command it carried out without
a word as a small mark. The current conversation (its last turn less than ten minutes ago, the
same gap the assistant uses) follows live, with the assistant's state (listening, thinking) at its
end, as the light at the camera shows it. Its microphone button starts the assistant as the assistant button
does (Press on org.plinius.Assistant1; the assistant takes it from this app by its AppArmor label
plinius.ai-conversations, so the app runs with -I: nobody else's code under that label), and stops it while
it listens, thinks or speaks; for a phone without the button. Conversations can be deleted here: the one shown, all, or
those marked after a long press on one in the list; how long they are kept is the assistant's
history-days (org.plinius.ai, GNOME Settings > Assistant).
"""

import contextlib
import gettext
import os
import sqlite3
import sys
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

APP_ID = "org.plinius.Assistant"
_translation = gettext.translation("plinius-ai-conversations", fallback=True)
_, ngettext = _translation.gettext, _translation.ngettext

DATA = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "plinius-ai")
HISTORY = os.path.join(DATA, "conversations.sqlite")
GAP = 600  # seconds after the last turn a new conversation starts (as plinius-ai-assistant)
ASSISTANT = ("org.plinius.Assistant1", "/org/plinius/Assistant1", "org.plinius.Assistant1")
UNIT = "plinius-ai-assistant.service"
AI_SCHEMA = "org.plinius.ai"

CSS = """
.chat { padding: 12px 12px 18px; }
.bubble { padding: 8px 12px; border-radius: 18px; }
.bubble.user { background: @accent_bg_color; color: @accent_fg_color; border-bottom-right-radius: 5px; }
.bubble.assistant { background: alpha(currentColor, 0.09); border-bottom-left-radius: 5px; }
.mark { padding: 3px 12px; border-radius: 999px; font-size: smaller;
        background: alpha(@accent_color, 0.16); color: @accent_color; }
.mark.no { background: alpha(currentColor, 0.08); color: alpha(currentColor, 0.7); }
.when { font-size: smaller; opacity: 0.6; margin: 4px 0 6px; }
.state { font-size: smaller; opacity: 0.6; }
.dots { animation: dots 1.2s ease-in-out infinite; font-weight: bold; }
@keyframes dots { 0% { opacity: 0.25; } 50% { opacity: 1; } 100% { opacity: 0.25; } }
.now { font-size: smaller; font-weight: bold; color: @accent_color; }
"""


# --- the history ------------------------------------------------------------------------------------------
def load(path=None):
    """The conversations, newest first: {"id", "start", "end", "turns": [(kind, text, at)]}. No file yet: none."""
    path = path or HISTORY
    if not os.path.exists(path):
        return []
    try:
        with contextlib.closing(sqlite3.connect(path, timeout=5)) as db:
            rows = db.execute("SELECT conversation, kind, text, at FROM turns ORDER BY id").fetchall()
    except sqlite3.Error:
        return []
    convs = {}
    for conv, kind, text, at in rows:
        c = convs.setdefault(conv, {"id": conv, "start": at, "end": at, "turns": []})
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


def current(convs, now=None):
    """The conversation going on: the newest, if its last turn is less than GAP seconds ago."""
    now = time.time() if now is None else now
    return convs[0] if convs and now - convs[0]["end"] < GAP else None


def title(conv):
    """What the user said first (a conversation may start with a timer going off: then that)."""
    texts = [t for k, t, _a in conv["turns"] if k == "u" and t] or [t for _k, t, _a in conv["turns"] if t]
    return texts[0] if texts else _("Conversation")


def when(at, now=None, long=False):
    """When a conversation was: the time today, "Yesterday" (with the time if long), the weekday within
    a week, else the date."""
    now = time.time() if now is None else now
    d = GLib.DateTime.new_from_unix_local(int(at))
    today = GLib.DateTime.new_from_unix_local(int(now))
    clock = d.format("%H:%M")
    days = (GLib.Date.new_dmy(today.get_day_of_month(), today.get_month(), today.get_year()).get_julian()
            - GLib.Date.new_dmy(d.get_day_of_month(), d.get_month(), d.get_year()).get_julian())
    if days <= 0:
        return _("Today, {time}").format(time=clock) if long else clock
    if days == 1:
        return _("Yesterday, {time}").format(time=clock) if long else _("Yesterday")
    if days < 7:
        return f"{d.format('%A')}, {clock}" if long else d.format("%A")
    return f"{d.format('%x')}, {clock}" if long else d.format("%x")


def mark_text(kind, text):
    """The small mark of a turn without words: a command carried out, or a question answered no."""
    if kind == "c":
        return "✕ " + _("Cancelled")
    return "✓ " + (text or _("Done"))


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


# --- the window ---------------------------------------------------------------------------------------------
def bubble(kind, text):
    """One turn as a widget: u right, a left, d/c a mark on the left."""
    label = Gtk.Label(label=text if kind in ("u", "a") else mark_text(kind, text), wrap=True,
                      wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, max_width_chars=34, selectable=False)
    if kind in ("u", "a"):
        label.add_css_class("bubble")
        label.add_css_class("user" if kind == "u" else "assistant")
    else:
        label.add_css_class("mark")
        if kind == "c":
            label.add_css_class("no")
    label.set_halign(Gtk.Align.END if kind == "u" else Gtk.Align.START)
    label.set_margin_start(48 if kind == "u" else 0)
    label.set_margin_end(0 if kind == "u" else 48)
    return label


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=_("Assistant"), default_width=380, default_height=760)
        self.bus = app.get_dbus_connection() or Gio.bus_get_sync(Gio.BusType.SESSION)
        self.convs, self.rows = [], {}
        self.shown = None      # the conversation in the chat: its id, "now" (the one starting), or None
        self.rendered = 0      # its turns already in the chat
        self.following = False  # the chat shows the current conversation and moves on to the next
        self.state = "idle"
        self.selecting, self.selected = False, set()  # marking mode (a long press in the list): the ids marked

        self.split = Adw.NavigationSplitView(min_sidebar_width=260, max_sidebar_width=340)
        self.set_content(self.split)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 600sp"))
        self.split.set_sidebar(self.build_sidebar())
        self.split.set_content(self.build_chat())
        narrow.add_setter(self.split, "collapsed", True)
        narrow.add_setter(self.chat_talk_button, "visible", True)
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

    # sidebar: the list of conversations, or why there is none
    def build_sidebar(self):
        header = self.side_header = Adw.HeaderBar()
        talk = Gio.SimpleAction.new("talk", None)
        talk.connect("activate", self.on_talk)
        self.add_action(talk)
        self.talk_button = Gtk.Button(action_name="win.talk")
        header.pack_start(self.talk_button)
        menu = Gio.Menu()
        menu.append(_("Open Settings"), "win.settings")
        menu.append(_("Delete All Conversations"), "win.delete-all")
        self.menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                          tooltip_text=_("Main Menu"), primary=True)
        header.pack_end(self.menu_button)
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
        self.empty = Adw.StatusPage(icon_name="org.plinius.Assistant-symbolic")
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
        return Adw.NavigationPage(title=_("Assistant"), child=view, tag="list")

    # content: one conversation as a chat
    def build_chat(self):
        header = Adw.HeaderBar()
        self.delete_button = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=_("Delete Conversation"),
                                        action_name="win.delete")
        header.pack_end(self.delete_button)
        # on a narrow screen the chat is alone: the microphone there too (beside the list it is the list's)
        self.chat_talk_button = Gtk.Button(action_name="win.talk", visible=False)
        header.pack_start(self.chat_talk_button)
        self.chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.chat.add_css_class("chat")
        self.status = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, visible=False)
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.END)
        box.append(self.chat)
        box.append(self.status)
        self.scroll.set_child(Adw.Clamp(maximum_size=640, child=box))
        view = Adw.ToolbarView(content=self.scroll)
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
        self.convs = load()
        now = current(self.convs)
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        self.rows = {}
        if self.selecting:
            self.selected &= {c["id"] for c in self.convs}  # what was deleted or fell out of history-days
            self.selecting = bool(self.selected)
        self.list.set_selection_mode(Gtk.SelectionMode.NONE if self.selecting else Gtk.SelectionMode.SINGLE)
        entries = list(self.convs)
        if self.state != "idle" and now is None:
            entries.insert(0, None)  # the conversation starting now, before its first turn
        for conv in entries:
            row = Adw.ActionRow(title=GLib.markup_escape_text(title(conv)) if conv else _("New Conversation"),
                                subtitle=when(conv["end"]) if conv else "", title_lines=1, activatable=True)
            row.conv = conv["id"] if conv else "now"
            if self.selecting and conv:
                # the tap goes to the row (on_row), never to the box alone
                row.check = Gtk.CheckButton(active=row.conv in self.selected, valign=Gtk.Align.CENTER,
                                            can_target=False)
                row.check.add_css_class("selection-mode")
                row.add_prefix(row.check)
            if conv is None or conv is now:
                badge = Gtk.Label(label=_("Now"), valign=Gtk.Align.CENTER)
                badge.add_css_class("now")
                row.add_suffix(badge)
            self.list.append(row)
            self.rows[row.conv] = row
        if self.shown in self.rows and not self.selecting:
            self.list.select_row(self.rows[self.shown])
        self.update_selection()
        if entries:
            self.side_stack.set_visible_child_name("list")
        else:
            self.show_empty()
        self.update_chat()
        return now

    def show_empty(self):
        """No conversation: the assistant is off, keeps nothing, or nothing was said yet."""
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
            self.shown, self.rendered = conv, 0
            while (child := self.chat.get_first_child()) is not None:
                self.chat.remove(child)
        if conv in self.rows and not self.selecting:
            self.list.select_row(self.rows[conv])
        self.update_chat()
        if navigate:
            self.split.set_show_content(True)

    def on_row(self, _list, row):
        """A tap on a row: in marking mode it marks or unmarks it, else its conversation opens."""
        if self.selecting:
            self.toggle(row.conv)
            return
        now = current(self.convs)
        self.open(row.conv, follow=row.conv == "now" or (now is not None and now["id"] == row.conv))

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
        for w in (self.menu_button, self.talk_button):
            w.set_visible(not self.selecting)
        n = len(self.selected)
        self.select_title.set_title(ngettext("{n} Selected", "{n} Selected", n).format(n=n))
        self.side_header.set_title_widget(self.select_title if self.selecting else None)
        self.select_all_button.set_sensitive(n < len(self.convs))

    def on_select_all(self, *_a):
        self.selected = {c["id"] for c in self.convs}
        for conv in self.selected:
            self.rows[conv].check.set_active(True)
        self.update_selection()

    def follow(self, conv):
        """The chat moves on to the conversation going on; the list, if it is what is seen, stays."""
        self.open(conv, follow=True, navigate=self.split.get_show_content())

    def conversation(self, conv_id):
        return next((c for c in self.convs if c["id"] == conv_id), None)

    def update_chat(self):
        """Bring the chat up to date: new turns appended, the title, the assistant's state at its end."""
        conv = self.conversation(self.shown)
        if conv is None and self.shown not in (None, "now"):
            # deleted (here, or it fell out of history-days): back to the list, the newest beside it
            self.shown, self.rendered = None, 0
            while (child := self.chat.get_first_child()) is not None:
                self.chat.remove(child)
            self.split.set_show_content(False)
            if self.convs:
                self.open(self.convs[0]["id"], follow=True, navigate=False)
            return
        turns = conv["turns"] if conv else []
        if self.rendered == 0 and conv:
            stamp = Gtk.Label(label=when(conv["start"], long=True), halign=Gtk.Align.CENTER)
            stamp.add_css_class("when")
            self.chat.append(stamp)
        for kind, text, _at in turns[self.rendered:]:
            self.chat.append(bubble(kind, text))
        added = len(turns) > self.rendered
        self.rendered = len(turns)
        self.chat_page.set_title(title(conv) if conv else _("New Conversation") if self.shown == "now"
                                 else _("Conversation"))
        self.delete_button.set_sensitive(conv is not None)
        live = conv is not None and conv is current(self.convs) or self.shown == "now"
        self.show_state(self.state if live else "idle")
        if added or live:
            GLib.idle_add(self.scroll_down)

    def show_state(self, state):
        """While the assistant listens: dots on the user's side; while it thinks: on its own side."""
        while (child := self.status.get_first_child()) is not None:
            self.status.remove(child)
        if state not in ("listening", "working"):
            self.status.set_visible(False)
            return
        side = Gtk.Align.END if state == "listening" else Gtk.Align.START
        dots = Gtk.Label(label="• • •", halign=side)
        dots.add_css_class("bubble")
        dots.add_css_class("user" if state == "listening" else "assistant")
        dots.add_css_class("dots")
        caption = Gtk.Label(label=_("Listening…") if state == "listening" else _("Thinking…"), halign=side)
        caption.add_css_class("state")
        for w in (dots, caption):
            w.set_margin_start(12)
            w.set_margin_end(12)
            self.status.append(w)
        self.status.set_visible(True)

    def scroll_down(self):
        adj = self.scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    # the assistant
    def on_turn(self, conn, sender, path, iface, signal, params, data):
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
        """Idle: the microphone starts the assistant; listening, thinking or speaking: it stops it."""
        idle = self.state == "idle"
        for b in (self.talk_button, self.chat_talk_button):
            b.set_icon_name("audio-input-microphone-symbolic" if idle else "media-playback-stop-symbolic")
            b.set_tooltip_text(_("Talk to the Assistant") if idle else _("Stop the Assistant"))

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
            self.shown, self.rendered = None, 0
            self.split.set_show_content(False)

    def refresh(self):
        self.reload()
        return True

    # deleting
    def on_delete(self, *_a):
        if self.conversation(self.shown) is None:
            return
        conv = self.shown
        self.confirm(_("Delete Conversation?"), _("It is removed from this phone."), lambda: delete(conv))

    def on_delete_selected(self, *_a):
        convs = set(self.selected)  # the button is there only while something is marked
        n = len(convs)
        if n == 1:
            heading, body = _("Delete Conversation?"), _("It is removed from this phone.")
        else:
            heading = ngettext("Delete {n} Conversation?", "Delete {n} Conversations?", n).format(n=n)
            body = _("They are removed from this phone.")

        def gone():
            delete(convs)
            self.selecting, self.selected = False, set()
        self.confirm(heading, body, gone)

    def on_delete_all(self, *_a):
        if not self.convs:
            return
        self.confirm(_("Delete All Conversations?"),
                     _("All conversations with the assistant are removed from this phone."), lambda: delete())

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
