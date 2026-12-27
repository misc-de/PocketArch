# plinius-ai-conversations, questions about a picture: the picture read and made smaller (real files), kept in
# the history (a real SQLite file) as long as its conversation, the question to the model's server (a real one
# on a Unix socket, llama-server's answers in its own stream format) and the window (GTK faked as in
# test_desktop_plinius_ai_conversations.py). systemd's StartUnit and StopUnit go to a fake bus.

import base64
import configparser
import contextlib
import http.server
import io
import json
import os
import socketserver
import sqlite3
import threading
import time

import pytest
from gi.repository import GLib

from test_desktop_plinius_ai_conversations import (DIR, OLD, RECENT, Bus, Dialog, Widget, answer, conv,  # noqa: F401
                                                   header, rows, window, write)

PIL = pytest.importorskip("PIL.Image")
QUESTION = "What is in this picture?"


class SystemBus(Bus):
    """The session bus with systemd's manager: which unit was started or stopped."""

    def __init__(self, *args, refuse_units=False, **kw):
        super().__init__(*args, **kw)
        self.units, self.refuse_units, self.active = [], refuse_units, "activating"

    def call_sync(self, name, path, iface, method, params, *rest):
        if method in ("StartUnit", "StopUnit"):
            assert (name, path, iface) == ("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                                           "org.freedesktop.systemd1.Manager")
            unit, mode = params.unpack()
            assert mode == "replace"
            self.units.append((method, unit))
            if self.refuse_units:
                raise GLib.Error("no such unit")
            return None
        if method == "LoadUnit":
            assert params.unpack() == ("plinius-ai-image.service",)
            if self.active is None:
                raise GLib.Error("no systemd")
            return GLib.Variant("(o)", ("/unit/image",))
        if path == "/unit/image":
            assert (iface, method, params.unpack()) == ("org.freedesktop.DBus.Properties", "Get",
                                                        ("org.freedesktop.systemd1.Unit", "ActiveState"))
            return GLib.Variant("(v)", (GLib.Variant("s", self.active),))
        return super().call_sync(name, path, iface, method, params, *rest)


def image_file(path, size=(40, 20), color=(200, 30, 30), mode="RGB", **save):
    PIL.new(mode, size, color).save(path, **save)
    return str(path)


def opened(jpeg):
    im = PIL.open(io.BytesIO(jpeg))
    assert im.format == "JPEG"
    return im.convert("RGB")


def near(pixel, color):
    return all(abs(a - b) < 12 for a, b in zip(pixel, color, strict=True))


# --- the service ----------------------------------------------------------------------------------------------
def unit(name):
    c = configparser.RawConfigParser(strict=False, delimiters=("=",))
    c.optionxform = str
    c.read_string((DIR / name).read_text().replace("\\\n\t", ""))
    return c


def test_the_unit_is_the_assistants_with_pictures():
    llm, own = unit("plinius-ai-llm.service")["Service"], unit("plinius-ai-image.service")
    text = (DIR / "plinius-ai-image.service").read_text()
    for name in ("image.gguf", "image-mmproj.gguf"):  # only with both files
        assert f"ConditionPathExists=%h/.local/share/plinius-ai/models/{name}\n" in text
    assert "PartOf" not in own["Unit"] and not own.has_section("Install")
    service = own["Service"]
    assert "-m %h/.local/share/plinius-ai/models/image.gguf" in service["ExecStart"]
    assert "--mmproj %h/.local/share/plinius-ai/models/image-mmproj.gguf" in service["ExecStart"]
    assert "--sleep-idle-seconds 120" in service["ExecStart"] and "--load-mode mmap" in service["ExecStart"]
    assert service["ExecStart"].endswith("--host %t/plinius-ai-image/llm.sock")
    assert int(service["OOMScoreAdjust"]) > int(llm["OOMScoreAdjust"])  # goes before the assistant's
    # As closed as the assistant's server
    other = {"ExecStart", "OOMScoreAdjust", "RuntimeDirectory", "Restart", "RestartSec"}
    assert {k: v for k, v in service.items() if k not in other} == {k: v for k, v in llm.items() if k not in other}
    assert "plinius-ai-image.service" in (DIR / "PKGBUILD").read_text()
    assert "plinius-ai-image.service;" in (DIR / "org.plinius.Assistant.desktop").read_text()


def test_the_paths_are_the_units(conv, tmp_path):
    assert conv.IMAGE_MODEL == [str(tmp_path / "data/plinius-ai/models" / n)
                                for n in ("image.gguf", "image-mmproj.gguf")]
    assert conv.IMAGE_SOCKET == GLib.get_user_runtime_dir() + "/plinius-ai-image/llm.sock"
    assert conv.IMAGE_UNIT == "plinius-ai-image.service"


# --- reading a picture ------------------------------------------------------------------------------------------
def test_a_small_picture_keeps_its_size(conv, tmp_path):
    im = opened(conv.read_picture(image_file(tmp_path / "a.png")))
    assert im.size == (40, 20) and near(im.getpixel((5, 5)), (200, 30, 30))


@pytest.mark.parametrize("size, small", [((3000, 1500), (1024, 512)), ((600, 2400), (256, 1024))])
def test_a_large_picture_is_made_smaller(conv, tmp_path, size, small):
    assert opened(conv.read_picture(image_file(tmp_path / "a.jpg", size))).size == small


def test_a_picture_taken_upright_is_turned(conv, tmp_path):
    exif = PIL.Exif()
    exif[0x0112] = 6  # the camera held upright
    assert opened(conv.read_picture(image_file(tmp_path / "a.jpg", (80, 40), exif=exif))).size == (40, 80)


def test_transparent_parts_become_white(conv, tmp_path):
    im = opened(conv.read_picture(image_file(tmp_path / "a.png", color=(0, 0, 0, 0), mode="RGBA")))
    assert near(im.getpixel((20, 10)), (255, 255, 255))


def test_no_picture(conv, tmp_path):
    (tmp_path / "a.png").write_text("no picture")
    with pytest.raises((GLib.Error, TypeError)):
        conv.read_picture(str(tmp_path / "a.png"))


def test_a_picture_that_cannot_be_written(conv):
    class Pixbuf:
        def save_to_bufferv(self, *_a):
            return False, b""
    with pytest.raises(ValueError):
        conv.to_jpeg(Pixbuf())


# --- the history --------------------------------------------------------------------------------------------------
def pictures(m):
    with contextlib.closing(sqlite3.connect(m.HISTORY)) as db:
        return [c for (c,) in db.execute("SELECT conversation FROM pictures ORDER BY conversation")]


def test_a_picture_is_kept_as_long_as_its_conversation(conv):
    for c in (1000, 2000, 3000):
        conv.add_turn(c, "p", "", c / 1000, b"jpeg %d" % c)
        conv.add_turn(c, "u", "Was ist das?", c / 1000)
    assert conv.stored_picture(1000) == b"jpeg 1000" and conv.stored_picture(4000) is None
    assert [c["turns"][0][0] for c in conv.load()] == ["p", "p", "p"]
    assert conv.about_picture(conv.load()[0]) and not conv.about_picture(None)
    conv.delete(1000)
    assert pictures(conv) == [2000, 3000]
    # the assistant dropping what is older than history-days deletes turns only: the picture goes with them
    with contextlib.closing(sqlite3.connect(conv.HISTORY)) as db, db:
        db.execute("DELETE FROM turns WHERE conversation = 2000")
    assert pictures(conv) == [3000]
    conv.delete()
    assert pictures(conv) == []


def test_no_picture_without_a_history(conv):
    assert conv.stored_picture(1) is None


def test_a_conversation_about_a_picture_in_the_list(conv):
    c = {"title": None, "turns": [("p", "", 1)]}
    assert conv.preview(c) == "Picture" and conv.title(c) == "Conversation"
    c["turns"].append(("u", "Was ist das?", 2))
    assert conv.title(c) == conv.preview(c) == "Was ist das?" and conv.matches(c, "was")


# --- the question --------------------------------------------------------------------------------------------------
def test_the_model_reads_the_picture_and_what_was_said(conv):
    turns = [("p", "", 1), ("u", "Was ist das?", 2), ("a", "Eine Katze.", 3), ("u", "Welche", 4), ("u", "Farbe?", 5)]
    system, first, reply, last = conv.image_messages(b"JPG", turns)
    assert system == {"role": "system", "content": conv.IMAGE_SYSTEM}
    url = "data:image/jpeg;base64," + base64.b64encode(b"JPG").decode()
    assert first == {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}},
                                                 {"type": "text", "text": "Was ist das?"}]}
    assert reply == {"role": "assistant", "content": "Eine Katze."}
    assert last == {"role": "user", "content": "Welche\nFarbe?"}  # the first was stopped before its answer


def test_a_long_conversation_keeps_the_picture(conv):
    turns = [("p", "", 0)] + [t for i in range(9) for t in (("u", f"q{i}", i), ("a", f"a{i}", i))] + [("u", "q9", 9)]
    messages = conv.image_messages(b"JPG", turns)
    assert messages[1]["content"][1]["text"] == "q6" and messages[-1]["content"] == "q9"
    assert [m["role"] for m in messages] == ["system"] + ["user", "assistant"] * 3 + ["user"]
    # The part kept starts with a question, never with an answer
    assert conv.image_messages(b"JPG", turns[:-2] + [("u", "q9", 9)])[1]["role"] == "user"


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """llama-server: 503 on /health while loading, then the answer in pieces."""
    daemon_threads = True

    def __init__(self, path, pieces=("Eine ", "Katze."), loading=0, status=200, hold=None):
        self.pieces, self.loading, self.status, self.hold, self.asked, self.gone = pieces, loading, status, hold, [], \
            threading.Event()
        super().__init__(path, Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def address_string(self):
        return "unix"

    def do_GET(self):
        self.server.loading -= 1
        self.send_response(200 if self.server.loading < 0 else 503)
        self.end_headers()

    def do_POST(self):
        self.server.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(self.server.status)
        self.end_headers()
        deltas = [{"role": "assistant", "content": None}] + [{"content": p} for p in self.server.pieces]
        for d in deltas:
            self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": d}]}).encode() + b"\n\n")
            self.wfile.flush()
        if self.server.hold:
            self.rfile.read(1)  # until the app closes the connection
            self.server.gone.set()
            return
        self.wfile.write(b'data: {"choices": [], "usage": {}}\n\ndata: [DONE]\n\n')


@pytest.fixture
def serve(conv, tmp_path, monkeypatch):
    path = str(tmp_path / "s.sock")
    monkeypatch.setattr(conv, "IMAGE_SOCKET", path)
    servers = []

    def start(**kw):
        servers.append(Server(path, **kw))
        return servers[-1]
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


class Heard:
    """What a Question hands on, run as the main loop would."""

    def __init__(self, m, bus):
        self.m, self.texts, self.ended = m, [], []
        self.q = m.Question(bus, [{"role": "user", "content": "x"}], self.texts.append, self.ended.append)

    def loop(self):
        for sid in self.m.GLib.of_kind("idle"):
            self.m.GLib.fire(sid)

    def run(self):
        self.q.start()
        self.q.join(10)
        assert not self.q.is_alive()
        self.loop()


def test_a_question_starts_the_model_and_waits_for_it(conv, serve):
    server, bus = serve(loading=2), SystemBus()
    h = Heard(conv, bus)
    h.run()
    assert bus.units == [("StartUnit", "plinius-ai-image.service")]
    assert h.texts == ["Eine ", "Eine Katze."] and h.ended == [None]
    asked = server.asked[0]
    assert asked["messages"] == h.q.messages and asked["stream"] is True and asked["temperature"] == 0
    assert asked["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize("how, error", [({"status": 500}, "HTTP 500"), ({"pieces": (" ",)}, "no answer")])
def test_a_model_that_does_not_answer(conv, serve, how, error):
    serve(**how)
    h = Heard(conv, SystemBus())
    h.run()
    assert h.ended == [error]


def test_a_model_that_does_not_start(conv, serve, monkeypatch):
    monkeypatch.setattr(conv, "IMAGE_START", 0.3)
    h = Heard(conv, SystemBus())  # no socket at all
    h.run()
    assert h.texts == [] and h.ended == ["the model did not start"]


@pytest.mark.parametrize("state", ["failed", "inactive"])
def test_a_model_that_ends_at_once_is_not_waited_for(conv, serve, state):
    bus = SystemBus()
    bus.active = state
    h = Heard(conv, bus)
    begun = time.monotonic()
    h.run()  # joined within 10 seconds, IMAGE_START is 120
    assert h.ended == ["the model did not start"] and 1 <= time.monotonic() - begun < 5


def test_a_model_still_loading_is_waited_for(conv, serve):
    for state in ("activating", "active", None):  # None: systemd does not say
        bus = SystemBus()
        bus.active = state
        assert conv.image_state(bus) == state
    server = serve(loading=8)  # more than a second
    h = Heard(conv, SystemBus())
    h.run()
    assert h.ended == [None] and len(server.asked) == 1


def test_a_unit_systemd_does_not_start(conv):
    h = Heard(conv, SystemBus(refuse_units=True))
    h.run()
    assert "no such unit" in h.ended[0]


def test_stopping_an_answer_ends_it_at_the_server(conv, serve):
    server = serve(hold=True)
    h = Heard(conv, SystemBus())
    h.q.start()
    end = time.monotonic() + 10
    while not h.texts and time.monotonic() < end:
        h.loop()
        time.sleep(0.01)
    h.q.stop()
    h.q.join(10)
    h.loop()
    assert not h.q.is_alive() and server.gone.wait(10)
    assert h.texts and h.ended == []  # nothing after it was stopped


def test_stopped_before_it_was_asked(conv, serve):
    server = serve()
    h = Heard(conv, SystemBus())
    h.q.stop()
    h.run()
    assert server.asked == [] and h.ended == []


# --- the window -----------------------------------------------------------------------------------------------------
class Asked:
    """In place of Question: the test answers."""
    last = None

    def __init__(self, bus, messages, on, done):
        self.messages, self.on, self.done, self.started, self.stopped = messages, on, done, False, False
        Asked.last = self

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class Entry(Widget):
    def get_text(self):
        return self.props.get("text", "")

    def grab_focus(self):
        self.props["focus"] = True


class FileDialog(Widget):
    chosen, last = None, None

    def open(self, parent, cancel, cb):
        FileDialog.last = self
        cb(self, None)

    def open_finish(self, _result):
        if FileDialog.chosen is None:
            raise GLib.Error("dismissed")
        path = FileDialog.chosen

        class File:
            def get_path(self):
                return path
        return File()


class Texture:
    def __init__(self, data):
        self.size = PIL.open(io.BytesIO(data)).size

    @staticmethod
    def new_from_bytes(data):
        try:
            return Texture(data.get_data() or b"")
        except OSError as e:
            raise GLib.Error(str(e)) from e

    def get_width(self):
        return self.size[0]

    def get_height(self):
        return self.size[1]


@pytest.fixture
def app(conv, monkeypatch, tmp_path):
    for n in ("Picture", "FileFilter"):
        monkeypatch.setattr(conv.Gtk, n, Widget)
    monkeypatch.setattr(conv.Gtk, "Entry", Entry)
    monkeypatch.setattr(conv.Gtk, "FileDialog", FileDialog)
    monkeypatch.setattr(conv.Gdk, "Texture", Texture)
    monkeypatch.setattr(conv, "Question", Asked)
    models = tmp_path / "data/plinius-ai/models"
    models.mkdir(parents=True)
    for path in conv.IMAGE_MODEL:
        with open(path, "w"):
            pass
    FileDialog.chosen = image_file(tmp_path / "cat.jpg", (480, 280))
    real = conv.Gio.ListStore
    monkeypatch.setattr(conv.Gio, "ListStore", type("ListStore", (), {"new": staticmethod(lambda _t: Widget())}))
    assert real is not None

    class Shown:
        def __init__(self):
            self.bus = SystemBus()
            self.win = conv.Window(App(self.bus))
            self.m = conv

        def ask(self, text=""):
            self.win.ask_entry.props["text"] = text
            self.win.ask_entry.signals["activate"](self.win.ask_entry)

        def chat(self):
            out = []
            for w in self.win.chat.children:
                b = w.bubble
                out.append(("p", b.props["size_request"]) if "picture" in b.classes else
                           ("u" if "bubble_blue" in b.classes else "a" if "bubble_white" in b.classes else "d",
                            b.props["label"]))
            return out

        def bars(self):
            """Which is below the chat: the microphone or the line for a question"""
            return self.win.talk_bar.props["visible"], self.win.ask_bar.props["visible"]
    return Shown()


class App:
    def __init__(self, bus):
        self.bus = bus

    def get_dbus_connection(self):
        return self.bus


def test_asking_about_a_picture(app):
    win, m = app.win, app.m
    assert win.picture_button.props["action_name"] == win.bar_picture_button.props["action_name"] == "win.picture"
    win.on_picture()
    assert win.shown == "picture" and app.chat() == [("p", (240, 140))] and app.bars() == (False, True)
    assert win.chat_page.props["title"] == "New Conversation" and win.split.props["show_content"] is True
    assert win.ask_entry.props["focus"] and m.load() == []  # nothing kept before a question
    app.ask("  Welches Tier ist das? ")
    q = Asked.last
    conv_id = win.shown
    assert q.started and isinstance(conv_id, int) and win.picture is None and win.ask_entry.props["text"] == ""
    assert q.messages[1]["content"][1]["text"] == "Welches Tier ist das?"
    assert app.chat() == [("p", (240, 140)), ("u", "Welches Tier ist das?")]
    assert win.status.children[0].props["label"] == "• • •" and win.status.children[1].props["label"] == "Thinking…"
    assert win.ask_button.props["tooltip_text"] == "Stop the Answer"
    q.on("Eine")
    assert [w.props["label"] for w in win.status.children] == ["Eine"]
    app.ask("Und jetzt?")  # one at a time: the line keeps what is typed
    assert Asked.last is q and win.ask_entry.props["text"] == "Und jetzt?"
    q.on("Eine Katze.")
    q.done(None)
    assert app.chat()[-1] == ("a", "Eine Katze.") and win.status.props["visible"] is False
    assert [k for k, _t, _a in m.load()[0]["turns"]] == ["p", "u", "a"] and m.stored_picture(conv_id)
    assert rows(win)[0][:3] == (conv_id, "Welches Tier ist das?", "Eine Katze.")
    assert win.ask_button.props["tooltip_text"] == "Ask" and "suggested-action" in win.ask_button.classes


def test_the_empty_line_asks_what_is_in_it(app):
    app.win.on_picture()
    assert app.win.ask_entry.props["placeholder_text"] == QUESTION
    app.win.on_ask_button()
    assert Asked.last.messages[1]["content"][1]["text"] == QUESTION


def test_a_further_question_and_the_model_stops_a_minute_later(app):
    win, glib = app.win, app.m.GLib
    win.on_picture()
    app.ask("Was ist das?")
    Asked.last.on("Eine Katze.")
    Asked.last.done(None)
    timer = win.image_stop
    assert glib.sources[timer][:2] == ("seconds", 60)
    app.ask("Welche Farbe?")
    assert timer in glib.removed and win.image_stop == 0  # it stays for the next question
    assert [x["role"] for x in Asked.last.messages] == ["system", "user", "assistant", "user"]
    Asked.last.on("Braun.")
    Asked.last.done(None)
    glib.fire(win.image_stop)
    assert app.bus.units == [("StopUnit", "plinius-ai-image.service")] and win.image_stop == 0


def test_a_model_that_cannot_be_stopped_is_logged(app, capsys):
    app.bus.refuse_units = True
    assert app.win.stop_image() is False
    assert "no such unit" in capsys.readouterr().err


def test_stopping_keeps_what_came(app):
    win = app.win
    win.on_picture()
    app.ask("Was ist das?")
    Asked.last.on("Eine Ka")
    win.ask_button.signals["clicked"](win.ask_button)
    assert Asked.last.stopped and app.chat()[-1] == ("a", "Eine Ka") and Dialog.shown == []
    app.ask("Weiter?")
    win.on_ask_button()  # before the first word: only the question stays
    assert app.chat()[-1] == ("u", "Weiter?")


def test_no_answer_says_so(app, capsys):
    app.win.on_picture()
    app.ask("Was ist das?")
    Asked.last.done("HTTP 500")
    assert Dialog.shown.pop().props["heading"] == "No Answer" and "HTTP 500" in capsys.readouterr().err
    assert app.chat()[-1] == ("u", "Was ist das?")  # to be asked again


def test_an_answer_goes_to_its_conversation_while_another_is_open(app):
    win, m = app.win, app.m
    write(m, [(OLD, [("u", "Was steht morgen an?")])])
    win.on_picture()
    app.ask("Was ist das?")
    asked = win.shown
    win.open(int(OLD * 1000))
    assert app.bars() == (True, False) and win.status.props["visible"] is False
    Asked.last.on("Eine Katze.")
    assert win.status.props["visible"] is False
    Asked.last.done(None)
    assert app.chat() == [("u", "Was steht morgen an?")]
    win.open(asked)
    assert app.chat()[-1] == ("a", "Eine Katze.") and app.bars() == (False, True)


def test_without_a_model_it_says_where_to_choose_one(app):
    os.unlink(app.m.IMAGE_MODEL[1])  # one of the two is not enough
    app.win.on_picture()
    assert answer("cancel").props["heading"] == "No Model for Pictures" and app.m.GLib.spawned == []
    app.win.on_picture()
    answer("settings")
    assert app.m.GLib.spawned == [["gnome-control-center", "ai"]] and app.win.shown is None


def test_a_model_removed_before_the_question(app):
    app.win.on_picture()
    os.unlink(app.m.IMAGE_MODEL[0])
    Asked.last = None
    app.ask("Was ist das?")
    assert answer("cancel").props["heading"] == "No Model for Pictures" and Asked.last is None


def test_choosing_no_picture_or_no_picture_file(app, tmp_path, capsys):
    chosen, FileDialog.chosen = FileDialog.chosen, None
    app.win.on_picture()
    assert app.win.shown is None and Dialog.shown == []
    for bad in (str(tmp_path / "none.jpg"), None):
        FileDialog.chosen = bad or chosen
        if bad is None:
            (tmp_path / "text.png").write_text("no picture")
            FileDialog.chosen = str(tmp_path / "text.png")
        app.win.on_picture()
        assert Dialog.shown.pop().props["heading"] == "The Picture Cannot Be Read" and app.win.shown is None


def test_another_picture_in_place_of_one_not_asked_about(app, tmp_path):
    app.win.on_picture()
    FileDialog.chosen = image_file(tmp_path / "tall.png", (100, 560))
    app.win.on_picture()
    assert app.chat() == [("p", (50, 280))]


def test_the_dialog_offers_pictures_in_their_folder(app, monkeypatch, tmp_path):
    monkeypatch.setattr(app.m.GLib, "get_user_special_dir", lambda _d: str(tmp_path), raising=False)
    app.win.on_picture()
    assert FileDialog.last.props["initial_folder"].get_path() == str(tmp_path)
    monkeypatch.setattr(app.m.GLib, "get_user_special_dir", lambda _d: None, raising=False)
    app.win.on_picture()
    assert "initial_folder" not in FileDialog.last.props


def test_without_a_history_it_stays_in_the_window(app, monkeypatch):
    monkeypatch.setattr(app.m, "history_days", lambda: 0)
    win = app.win
    win.on_picture()
    app.ask("Was ist das?")
    Asked.last.on("Eine Katze.")
    Asked.last.done(None)
    assert not os.path.exists(app.m.HISTORY)
    assert app.chat() == [("p", (240, 140)), ("u", "Was ist das?"), ("a", "Eine Katze.")]
    app.ask("Welche Farbe?")
    assert len(Asked.last.messages) == 4  # it goes on
    Asked.last.done(None)
    win.on_delete()
    answer("delete")
    assert win.convs == [] and win.unsaved == {} and win.shown is None


def test_a_history_that_cannot_be_written(app, monkeypatch, capsys):
    win = app.win
    win.on_picture()
    app.ask("Was ist das?")

    def full(*_a, **_k):
        raise sqlite3.OperationalError("disk is full")
    monkeypatch.setattr(app.m, "add_turn", full)
    Asked.last.on("Eine Katze.")
    Asked.last.done(None)
    assert "disk is full" in capsys.readouterr().err
    assert [k for k, _t in app.chat()] == ["p", "u", "a"]


def test_a_picture_gone_from_the_history(app):
    win, m = app.win, app.m
    m.add_turn(5000, "p", "", 5, b"no jpeg")
    win.reload()
    win.open(5000)
    assert app.chat() == [("d", "✓ Picture")]
    with contextlib.closing(sqlite3.connect(m.HISTORY)) as db, db:
        db.execute("DELETE FROM pictures")
    Asked.last = None
    app.ask("Was ist das?")
    assert Asked.last is None


@pytest.mark.parametrize("everything", [True, False])
def test_deleting_the_conversation_ends_its_answer(app, everything):
    win = app.win
    win.on_picture()
    app.ask("Was ist das?")
    Asked.last.on("Eine")
    if everything:
        win.on_delete_all()
    else:
        win.on_delete()
    answer("delete")
    assert Asked.last.stopped and win.question is None and app.m.load() == [] and Dialog.shown == []


def test_deleting_another_conversation_leaves_the_answer(app):
    win, m = app.win, app.m
    write(m, [(RECENT, [("u", "Timer.")])])
    win.on_picture()
    app.ask("Was ist das?")
    win.remove({int(RECENT * 1000)})
    assert win.question is Asked.last and not Asked.last.stopped and len(m.load()) == 1


def test_closing_stops_the_question_and_the_model(app):
    win = app.win
    assert win.on_close() is False and app.bus.units == []  # nothing ran
    win.on_picture()
    app.ask("Was ist das?")
    win.on_close()
    assert Asked.last.stopped and app.bus.units == [("StopUnit", "plinius-ai-image.service")]
    Asked.last.done(None)
    timer = win.image_stop
    win.on_close()
    assert timer in app.m.GLib.removed and len(app.bus.units) == 2


def test_marking_hides_the_picture_button(app):
    write(app.m, [(RECENT, [("u", "Timer.")])])
    app.win.reload()
    app.win.selecting, app.win.selected = True, {int(RECENT * 1000)}
    app.win.update_selection()
    assert app.win.picture_button.props["visible"] is False and header(app.win)
