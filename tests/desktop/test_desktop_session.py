# plinius-desktop-session: the scale that keeps the desktop's layout, the event loop of one VNC
# session and of the desktop on a TV (--cast), sharing phoc's one virtual screen between them,
# capturing the new screen, the bar, the standby inhibitor and the teardown. The
# Session object is made without __init__ (that one connects to the buses); its programs, buses
# and clock are fakes.

import ast
import json
import os
import queue
import re
import subprocess
import types

import pytest
from gi.repository import GLib

import desktop_fakes as fakes
from conftest import PKG, load_script

DESK = PKG / "pocketarch-desktop"


@pytest.fixture(scope="module")
def mod(monkeypatch_module):
    monkeypatch_module.syspath_prepend(str(DESK))
    load_script(DESK / "desk_common.py", "desk_common")
    return load_script(DESK / "plinius-desktop-session", "plinius_desktop_session_under_test")


@pytest.fixture(scope="module")
def monkeypatch_module():
    with pytest.MonkeyPatch.context() as mp:
        yield mp


class Stopping:
    """threading.Event whose wait() answers from a list instead of waiting."""

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.flag = False
        self.waits = []

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.answers:
            return self.answers.pop(0)
        return True

    def is_set(self):
        return self.flag

    def set(self):
        self.flag = True


@pytest.fixture
def session(mod, tmp_path, monkeypatch):
    common = mod.common
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(common, "RUNTIME_DIR", str(run))
    screen = tmp_path / "screen"
    monkeypatch.setattr(common, "SCREEN_DIR", str(screen))
    monkeypatch.setattr(common, "OUTPUT_FILE", str(screen / "output"))
    monkeypatch.setattr(common, "MONITOR_FILE", str(screen / "monitor"))
    monkeypatch.setattr(common, "CLIENT_FILE", str(run / "client"))
    monkeypatch.setattr(common, "CTL_SOCKET", str(run / "wayvnc.sock"))
    s = mod.Session.__new__(mod.Session)
    s.events = queue.Queue()
    s.bus = s.system_bus = None
    s.wayvnc = s.waybar = s.apps_menu = s.notifications = s.output = s.inhibitor = None
    s.mirror = s.xwayland = s.x_session = s.fullscreen = s.shown = s.refused = None
    s.notification = 0
    s.mode, s.owner, s.tv_sound = "vnc", False, False
    s.stopping = Stopping()
    s.run_dir = run
    return s


# ----- wanted_scale -----

@pytest.mark.parametrize("mode, settings, scale", [
    ("1920x1080", {"resolution": "1920x1080", "scale": "1.5"}, 1.5),
    ("3840x2160", {"resolution": "1920x1080", "scale": "1.5"}, 3.0),
    ("960x540", {"resolution": "1920x1080", "scale": "1"}, 0.5),
    # A window of another shape: the side that fits less decides, nothing is cut off
    ("3840x1080", {"resolution": "1920x1080", "scale": "1.25"}, 1.25),
    ("1366x768", {"resolution": "1280x720", "scale": "1.75"}, round(1.75 * 768 / 720, 3)),
])
def test_wanted_scale(mod, mode, settings, scale):
    assert mod.wanted_scale(mode, settings) == scale


@pytest.mark.parametrize("mode, settings", [
    (None, {"resolution": "1920x1080", "scale": "1"}),
    ("1920x1080", {"resolution": "big", "scale": "1"}),
    ("1920x1080", {"resolution": "1920x1080", "scale": "x"}),
    ("19201080", {"resolution": "1920x1080", "scale": "1"}),
])
def test_wanted_scale_of_nonsense_is_none(mod, mode, settings):
    assert mod.wanted_scale(mode, settings) is None


# ----- keep_layout -----

def test_keep_layout_rescales_only_on_a_change(session, mod, monkeypatch):
    common = mod.common
    session.output = "HEADLESS-1"
    states = iter([
        {"HEADLESS-1": {"enabled": True, "mode": "3840x2160", "scale": 1.5}},
        {"HEADLESS-1": {"enabled": True, "mode": "3840x2160", "scale": 3.0}},  # applied
        {"HEADLESS-1": {"enabled": True, "mode": "3840x2160", "scale": 3.005}},  # noise
        {"HEADLESS-1": {"enabled": False, "mode": "1280x720", "scale": 1.0}},
        {},
    ])
    monkeypatch.setattr(common, "outputs", lambda: next(states))
    monkeypatch.setattr(common, "load", lambda: {"resolution": "1920x1080", "scale": "1.5"})
    runs = []
    monkeypatch.setattr(common, "run", runs.append)
    session.stopping = Stopping([False] * 5 + [True])
    session.keep_layout()
    assert runs == [["wlr-randr", "--output", "HEADLESS-1", "--scale", "3.0"]]
    assert session.stopping.waits == [mod.LAYOUT_POLL] * 6


# ----- capturing the new screen -----

def test_capture_screen_retries_until_wayvnc_knows_the_screen(session, mod, monkeypatch):
    session.output = "HEADLESS-3"
    answers = [1, 1, 0]
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, answers.pop(0), "No such output", "")
    monkeypatch.setattr(mod.subprocess, "run", run)
    session.stopping = Stopping([False, False])
    assert session.capture_screen() is True
    assert calls == [["wayvncctl", "-S", mod.common.CTL_SOCKET, "output-set", "HEADLESS-3"]] * 3
    assert session.stopping.waits == [mod.SWITCH_RETRY] * 2


def test_capture_screen_gives_up_at_the_deadline(session, mod, monkeypatch):
    session.output = "HEADLESS-3"
    clock = iter([100.0, 101.0, 106.0])
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(mod.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, "No such output", ""))
    session.stopping = Stopping([False])
    assert session.capture_screen() is False
    assert session.stopping.waits == [mod.SWITCH_RETRY]


def test_capture_screen_stops_with_the_session(session, mod, monkeypatch):
    session.output = "HEADLESS-3"
    monkeypatch.setattr(mod.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, "No such output", ""))
    session.stopping = Stopping([True])
    assert session.capture_screen() is False


# ----- screen_on -----

class FakeVariantReply:
    def __init__(self, value):
        self.value = value

    def unpack(self):
        return (self.value,)


def test_screen_on_creates_the_screen_from_the_settings(session, mod, monkeypatch):
    common = mod.common
    calls = []

    def virtual_call(method, args, reply=None):
        calls.append((method, args.unpack(), reply))
        return FakeVariantReply("HEADLESS-7")
    session.virtual_call = virtual_call
    session.capture_screen = lambda: True
    session.start_bar = lambda: calls.append("bar")
    monkeypatch.setattr(common, "load", lambda: {"resolution": "2560x1440", "scale": "1.25",
                                                 "sound": "desktop", "keyboard": "us"})
    monkeypatch.setattr(common, "set_sound", lambda t: calls.append(("sound", t)))
    started = []
    monkeypatch.setattr(mod.threading, "Thread",
                        lambda target, daemon: type("T", (), {"start": lambda s: started.append(
                            target.__name__)})())
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: calls.append(cmd) or "daemon")
    session.screen_on()
    assert calls[0] == ("Create", (2560, 1440, 1.25, 1100, 0), "(s)")
    # The notifications are kept from the start, before the bar asks for them
    assert calls[1:] == [[mod.NOTIFICATIONS, "--daemon"], "bar", ("sound", "desktop")]
    assert session.notifications == "daemon"
    with open(common.OUTPUT_FILE) as f:
        assert f.read() == "HEADLESS-7"
    assert started == ["watch_bar_position", "keep_layout", "keep_awake"]


def test_screen_on_stops_when_the_screen_cannot_be_captured(session, mod, monkeypatch):
    session.virtual_call = lambda *a, **k: FakeVariantReply("HEADLESS-7")
    session.capture_screen = lambda: False
    session.start_bar = lambda: pytest.fail("no bar without a picture")
    monkeypatch.setattr(mod.common, "load", lambda: {"resolution": "1920x1080", "scale": "1",
                                                     "sound": "phone", "keyboard": "us"})
    session.screen_on()
    assert session.events.get_nowait() == {"method": "stop"}


# ----- the bar -----

def test_start_bar_fills_in_output_and_edge(session, mod, monkeypatch):
    monkeypatch.setattr(mod, "WAYBAR_TEMPLATE", str(DESK / "waybar.jsonc"))
    monkeypatch.setattr(mod.common, "bar_position", lambda: "bottom")
    started = []
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: started.append(cmd) or cmd[0])
    session.output = "HEADLESS-4"
    os.makedirs(mod.common.SCREEN_DIR)
    session.start_bar()
    # Next to the screen's name, not in the VNC session's directory
    path = os.path.join(mod.common.SCREEN_DIR, "waybar.jsonc")
    # The app menu waits hidden from the start, its button only shows it
    assert started == [["waybar", "-c", path, "-s", mod.WAYBAR_STYLE],
                       [mod.APPS_MENU, "--resident"]]
    assert session.waybar == "waybar" and session.apps_menu == mod.APPS_MENU
    text = open(path).read()
    # waybar takes JSON with // comments
    config = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    assert config["output"] == "HEADLESS-4" and config["position"] == "bottom"
    # A click minimizes the active window and brings any other to the desktop; one active on the
    # phone phoc brings over instead of minimizing it (pocketarch-phoc 0045). Right click opens
    # the menu to minimize or close (pocketarch-waybar 0001), middle click closes
    taskbar = config["wlr/taskbar"]
    assert (taskbar["on-click"], taskbar["on-click-right"], taskbar["on-click-middle"]) == (
        "minimize-raise", "menu", "close")
    assert (taskbar["menu-minimize"], taskbar["menu-close"]) == ("Minimize", "Close")
    assert any(p.name.startswith("0045-view-The-desktop-s-task-bar")
               for p in (DESK.parent / "pocketarch-phoc").glob("0045-*.patch"))
    # The touchpad and keyboard on the phone is no window of the desktop
    remote = (DESK.parent / "pocketarch-remote" / "plinius-remote.py").read_text()
    app_id = re.search(r'^APP_ID = "([^"]+)"', remote, re.M).group(1)
    assert set(taskbar["ignore-list"]) == {app_id, app_id + ".Desktop"}
    assert 'DESKTOP_APP_ID = APP_ID + ".Desktop"' in remote
    assert "@" not in text
    # Over VNC the clock shows minutes
    assert config["clock"]["format"] == "{:%a %d %b  %H:%M}" and "interval" not in config["clock"]


def test_the_taskbar_menu_in_the_phone_s_language(session, mod, monkeypatch):
    """The labels go into the JSON as strings: a quote or a backslash in a translation must not
    break the config."""
    monkeypatch.setattr(mod, "WAYBAR_TEMPLATE", str(DESK / "waybar.jsonc"))
    monkeypatch.setattr(mod.common, "bar_position", lambda: "top")
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: cmd[0])
    words = {"Minimize": 'Minimieren "jetzt"', "Close": "Schlie\\ßen"}
    monkeypatch.setattr(mod, "_", lambda text: words.get(text, text))
    session.output = "HEADLESS-4"
    os.makedirs(mod.common.SCREEN_DIR)
    session.start_bar()
    text = open(os.path.join(mod.common.SCREEN_DIR, "waybar.jsonc")).read()
    taskbar = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))["wlr/taskbar"]
    assert taskbar["menu-minimize"] == 'Minimieren "jetzt"'
    assert taskbar["menu-close"] == "Schlie\\ßen"


def test_on_a_tv_a_pixel_ticks_instead_of_the_seconds(session, mod, monkeypatch):
    """The screencast only gets a frame when the screen changes: an idle desktop on the TV
    stayed black until the minute changed. One pixel changes every second; the clock shows
    minutes, as over VNC."""
    monkeypatch.setattr(mod, "WAYBAR_TEMPLATE", str(DESK / "waybar.jsonc"))
    monkeypatch.setattr(mod.common, "bar_position", lambda: "top")
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: cmd[0])
    session.output, session.mode = "HEADLESS-4", "cast"
    os.makedirs(mod.common.SCREEN_DIR)
    session.start_bar()
    text = open(os.path.join(mod.common.SCREEN_DIR, "waybar.jsonc")).read()
    config = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    assert config["clock"] == {"format": "{:%a %d %b  %H:%M}", "tooltip": False}
    assert config["modules-right"][-4:] == ["custom/battery", "custom/settings", "custom/tick",
                                            "clock"]
    assert config["custom/tick"] == {"exec": "/usr/lib/plinius-desktop/tick.sh",
                                     "return-type": "json", "tooltip": False}


def test_on_a_monitor_the_bar_has_no_settings_card(session, mod, monkeypatch):
    """Its resolution and scale are the virtual screen's, its keyboard the VNC viewer's: on a
    monitor none of them did anything, GNOME Settings › Displays sets the resolution there."""
    monkeypatch.setattr(mod, "WAYBAR_TEMPLATE", str(DESK / "waybar.jsonc"))
    monkeypatch.setattr(mod.common, "bar_position", lambda: "top")
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: cmd[0])
    session.output, session.mode = "DP-1", "monitor"
    os.makedirs(mod.common.SCREEN_DIR)
    session.start_bar()
    text = open(os.path.join(mod.common.SCREEN_DIR, "waybar-monitor.jsonc")).read()
    config = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    assert config["output"] == "DP-1"
    assert config["modules-right"] == ["custom/notifications", "custom/sound", "custom/wifi",
                                       "custom/bluetooth", "custom/cast", "custom/battery", "clock"]


def test_the_bar_s_icons_in_their_order(session, mod, monkeypatch):
    """Messages, sound left of the network, Bluetooth right of it, streaming after it, the
    battery, the settings' three dots right of it next to the clock; no fullscreen button."""
    monkeypatch.setattr(mod, "WAYBAR_TEMPLATE", str(DESK / "waybar.jsonc"))
    monkeypatch.setattr(mod.common, "bar_position", lambda: "top")
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: cmd[0])
    session.output = "HEADLESS-4"
    os.makedirs(mod.common.SCREEN_DIR)
    session.start_bar()
    text = open(os.path.join(mod.common.SCREEN_DIR, "waybar.jsonc")).read()
    config = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    assert config["modules-right"] == ["custom/notifications", "custom/sound", "custom/wifi",
                                       "custom/bluetooth", "custom/cast", "custom/battery",
                                       "custom/settings", "clock"]
    # The gaps are the modules' margins, 10 px between two icons (waybar.css)
    assert config["spacing"] == 0
    assert "custom/fullscreen" not in config and "custom/tick" not in config
    lib = "/usr/lib/plinius-desktop/"
    # Each icon opens its card in the menus' resident process; the menus' changes refresh it
    # through its signal
    for module, signal in (("notifications", 9), ("sound", 8), ("bluetooth", 10), ("cast", 11)):
        entry = config["custom/" + module]
        assert entry["on-click"] == lib + "desk-apps-toggle " + module
        assert entry["signal"] == signal and mod.common.BAR_SIGNALS[module] == signal
        assert os.path.exists(DESK / os.path.basename(entry["exec"]))
    for module, name in (("wifi", "network"), ("settings", "settings"), ("battery", "battery")):
        assert config["custom/" + module]["on-click"] == lib + "desk-apps-toggle " + name
    # Every name the bar gives is a menu of the resident process, with its script beside it
    names = [config[m]["on-click"].split()[1] for m in config["modules-right"]
             if m.startswith("custom/")]
    source = (DESK / "desk-apps.py").read_text()
    cards = ast.literal_eval(re.search(r"^CARDS = (\{.*?\})$", source, re.M | re.S).group(1))
    assert sorted(names) == sorted(cards)
    assert all(os.path.exists(DESK / f"desk-{n}.py") for n in names)
    assert config["custom/sound"]["on-scroll-up"] == lib + "volume.sh up"
    assert config["custom/sound"]["on-scroll-down"] == lib + "volume.sh down"


def test_move_bar_restarts_waybar_and_closes_the_menus(session, mod, monkeypatch):
    events = []

    class Child:
        def __init__(self, name, hangs):
            self.name, self.hangs = name, hangs

        def terminate(self):
            events.append(("terminate", self.name))

        def wait(self, timeout=None):
            events.append(("wait", self.name, timeout))
            if timeout and self.hangs:
                raise subprocess.TimeoutExpired(self.name, timeout)

        def kill(self):
            events.append(("kill", self.name))
    session.waybar = Child("waybar", hangs=True)
    session.apps_menu = Child("apps", hangs=False)
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: events.append("menus"))
    session.start_bar = lambda: events.append("start")
    session.move_bar()
    assert events == ["menus", ("terminate", "waybar"), ("wait", "waybar", 3), ("kill", "waybar"),
                      ("wait", "waybar", None), ("terminate", "apps"), ("wait", "apps", 3),
                      "start"]


def test_move_bar_without_an_app_menu(session, mod, monkeypatch):
    events = []
    session.waybar = types.SimpleNamespace(terminate=lambda: events.append("terminate"),
                                           wait=lambda timeout=None: events.append("wait"))
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: None)
    session.start_bar = lambda: events.append("start")
    session.move_bar()
    assert events == ["terminate", "wait", "start"]


def test_move_bar_does_nothing_while_stopping(session, mod, monkeypatch):
    session.waybar = object()
    session.stopping.set()
    session.start_bar = lambda: pytest.fail("no bar while stopping")
    session.move_bar()


# ----- the event loop -----

@pytest.fixture
def loop(session, mod, monkeypatch):
    """run() with wayvnc, the screen and the notification faked; no grace time to wait out."""
    monkeypatch.setattr(mod, "LOGIN_WAIT", 0.0)
    monkeypatch.setattr(mod, "GRACE", 0.0)
    monkeypatch.setattr(mod.signal, "signal", lambda *a: None)
    session.log = []
    session.start_wayvnc = lambda: session.log.append("wayvnc")

    def screen_on():
        session.log.append("screen")
        session.output = "HEADLESS-1"
    session.screen_on = screen_on
    session.notify = lambda address: session.log.append(("notify", address))
    session.move_bar = lambda: session.log.append("bar-moved")
    return session


def put(session, *events):
    for e in events:
        session.events.put(e)


def test_run_ends_without_a_login(loop):
    loop.run()
    assert loop.log == ["wayvnc"]


def test_run_brings_the_screen_up_once(loop, mod):
    put(loop, {"method": "client-connected", "params": {"address": "::ffff:10.1.2.3"}},
        {"method": "client-connected", "params": {"address": "10.9.9.9"}},
        {"method": "bar-moved"},
        {"method": "client-disconnected", "params": {"connection_count": 1}},
        {"method": "stop"})
    loop.run()
    assert loop.log == ["wayvnc", "screen", ("notify", "10.1.2.3"), "bar-moved"]
    with open(mod.common.CLIENT_FILE) as f:
        assert f.read() == "10.1.2.3"


def test_run_ends_after_the_last_viewer_left(loop):
    put(loop, {"method": "client-connected", "params": {}},
        {"method": "client-disconnected", "params": {"connection_count": 0}})
    loop.run()
    assert loop.log == ["wayvnc", "screen", ("notify", None)]


def test_run_ends_when_wayvnc_exits(loop):
    put(loop, {"method": "client-connected", "params": {"address": "10.0.0.1"}},
        {"method": "wayvnc-exited"}, {"method": "client-connected"})
    loop.run()
    assert loop.log == ["wayvnc", "screen", ("notify", "10.0.0.1")]


def test_start_wayvnc_needs_the_socket(session, monkeypatch):
    monkeypatch.delenv("LISTEN_FDS", raising=False)
    with pytest.raises(SystemExit):
        session.start_wayvnc()


def test_write_config_requires_login_and_encryption(session, mod):
    path = session.write_config()
    assert os.path.dirname(path) == mod.common.RUNTIME_DIR
    lines = open(path).read().splitlines()
    assert lines[:2] == ["enable_auth=true", "enable_pam=true"]
    keys = dict(line.split("=", 1) for line in lines)
    assert keys["private_key_file"].endswith("/plinius-desktop/tls_key.pem")
    assert keys["certificate_file"].endswith("/plinius-desktop/tls_cert.pem")
    assert keys["rsa_private_key_file"].endswith("/plinius-desktop/rsa_key.pem")


# ----- standby -----

class SystemBus:
    def __init__(self, on_battery):
        self.on_battery = list(on_battery)
        self.inhibits = 0
        self.fds = []

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        assert (name, method) == ("org.freedesktop.UPower", "Get")
        value = self.on_battery.pop(0)
        if value is None:
            raise GLib.Error("no UPower")
        return GLib.Variant("(v)", (GLib.Variant("b", value),))

    def call_with_unix_fd_list_sync(self, name, path, iface, method, params, reply, flags,
                                    timeout, fd_list, cancel):
        assert (method, params.unpack()[0], params.unpack()[3]) == ("Inhibit", "sleep", "block")
        self.inhibits += 1
        r, w = os.pipe()
        os.close(w)
        self.fds.append(r)
        return GLib.Variant("(h)", (0,)), type("L", (), {"get": lambda s, i: r})()


def fd_open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


@pytest.mark.parametrize("answer, expected", [(True, True), (False, False), (None, True)])
def test_on_battery(session, answer, expected):
    session.system_bus = SystemBus([answer])
    assert session.on_battery() is expected


def test_keep_awake_follows_the_power_supply(session):
    # Plugged in, still plugged in, on battery, plugged in again, then the session ends
    session.system_bus = bus = SystemBus([False, False, True, False])
    session.stopping = Stopping([False, False, False, True])
    seen = []
    real_wait = session.stopping.wait

    def wait(timeout=None):
        seen.append(session.inhibitor)
        return real_wait(timeout)
    session.stopping.wait = wait
    session.keep_awake()
    assert bus.inhibits == 2
    assert seen[0] == seen[1] == bus.fds[0] and seen[2] is None and seen[3] == bus.fds[1]
    # Both inhibitor fds are closed again, the second one when the session ended
    assert not fd_open(bus.fds[0]) and not fd_open(bus.fds[1])
    assert session.inhibitor is None


def test_keep_awake_on_battery_takes_no_inhibitor(session):
    session.system_bus = bus = SystemBus([True])
    session.stopping = Stopping([True])
    session.keep_awake()
    assert bus.inhibits == 0 and session.inhibitor is None


# ----- teardown -----

class Process:
    def __init__(self, log, name, running=True, hangs=False):
        self.log, self.name, self.running, self.hangs = log, name, running, hangs

    def poll(self):
        return None if self.running else 0

    def terminate(self):
        self.log.append(("terminate", self.name))

    def wait(self, timeout=None):
        if self.hangs:
            raise subprocess.TimeoutExpired(self.name, timeout)

    def kill(self):
        self.log.append(("kill", self.name))


def test_stop_undoes_everything_in_reverse(session, mod, monkeypatch):
    log = []
    session.waybar = Process(log, "waybar", hangs=True)
    session.apps_menu = Process(log, "apps")
    session.notifications = Process(log, "notifications")
    session.wayvnc = Process(log, "wayvnc", running=False)
    session.events_process = Process(log, "events")
    session.output = "HEADLESS-1"
    session.owner = True
    os.makedirs(mod.common.SCREEN_DIR)
    for name in ("output", "waybar.jsonc"):
        open(os.path.join(mod.common.SCREEN_DIR, name), "w").close()
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: log.append("menus"))
    monkeypatch.setattr(mod.common, "drop_desktop_sound", lambda: log.append("sound"))

    def virtual_call(method, args, reply=None):
        log.append(method)
        raise GLib.Error("phoc is gone")
    session.virtual_call = virtual_call
    session.unnotify = lambda: log.append("unnotify")
    session.stop()
    assert session.stopping.is_set()
    assert log == [("terminate", "waybar"), ("terminate", "apps"), ("terminate", "notifications"),
                   ("terminate", "events"), ("kill", "waybar"), "menus", "sound", "Destroy",
                   "unnotify"]
    # The screen's files go with it
    assert os.listdir(mod.common.SCREEN_DIR) == []


def test_stop_before_any_login(session, mod, monkeypatch):
    log = []
    session.wayvnc = Process(log, "wayvnc")
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: log.append("menus"))
    monkeypatch.setattr(mod.common, "drop_desktop_sound", lambda: pytest.fail("no sound"))
    session.virtual_call = lambda *a: pytest.fail("no screen to destroy")
    session.unnotify = lambda: log.append("unnotify")
    session.stop()
    assert log == [("terminate", "wayvnc"), "menus", "unnotify"]


def test_notify_tells_the_address(session, mod):
    class Bus:
        def call_sync(self, name, path, iface, method, params, reply, *rest):
            self.params = params.unpack()
            return GLib.Variant("(u)", (42,))
    session.bus = bus = Bus()
    session.notify("10.0.0.5")
    assert session.notification == 42
    assert "10.0.0.5" in bus.params[4]
    # Not resident: a tap on it closes it
    assert "resident" not in bus.params[6]


# ----- wiring: buses, wayvnc and its events, the bar's edge -----

def test_init_connects_to_both_buses(mod, monkeypatch):
    asked = []
    monkeypatch.setattr(mod.Gio, "bus_get_sync",
                        lambda kind, cancel: asked.append(kind) or f"bus-{kind.value_nick}")
    s = mod.Session()
    assert asked == [mod.Gio.BusType.SESSION, mod.Gio.BusType.SYSTEM]
    assert (s.bus, s.system_bus) == ("bus-session", "bus-system")
    assert s.wayvnc is s.waybar is s.output is s.inhibitor is None
    assert s.notification == 0 and not s.stopping.is_set() and s.events.empty()


class Threads:
    """threading with Thread recorded instead of started."""

    def __init__(self):
        self.started = []

    def Thread(self, target, daemon):
        assert daemon
        return type("T", (), {"start": lambda _s: self.started.append(target.__name__)})()


def test_start_wayvnc_hands_over_the_socket(session, mod, fake_bin, monkeypatch):
    keys = fake_bin.stub("plinius-desktop-keys", "echo made the keys")
    monkeypatch.setattr(mod, "KEYS_TOOL", str(keys))
    monkeypatch.setattr(mod.common, "load", lambda: {"keyboard": "de-nodeadkeys"})
    monkeypatch.setenv("LISTEN_FDS", "1")
    monkeypatch.setenv("LISTEN_PID", "123")
    monkeypatch.setenv("LISTEN_FDNAMES", "plinius-desktop.socket")
    started = []
    monkeypatch.setattr(mod, "subprocess", fakes.Proxy(
        subprocess, Popen=lambda cmd, **kw: started.append((cmd, kw)) or "wayvnc"))
    threads = Threads()
    monkeypatch.setattr(mod, "threading", threads)
    session.start_wayvnc()
    assert fake_bin.calls("plinius-desktop-keys") == [[]]
    (cmd, kw), = started
    assert cmd == ["wayvnc", "-C", os.path.join(mod.common.RUNTIME_DIR, "wayvnc.config"),
                   "-S", mod.common.CTL_SOCKET, "-n", GLib.get_host_name(),
                   "-k", "de-nodeadkeys", "-f", "60", "-x", "3"]
    assert kw["pass_fds"] == (3,)
    # wayvnc must not think the socket's variables are meant for it
    assert not {"LISTEN_FDS", "LISTEN_PID", "LISTEN_FDNAMES"} & set(kw["env"])
    assert session.wayvnc == "wayvnc"
    assert threads.started == ["watch_wayvnc", "read_events"]
    assert os.path.isfile(os.path.join(mod.common.RUNTIME_DIR, "wayvnc.config"))


def test_start_wayvnc_stops_when_the_keys_cannot_be_made(session, mod, fake_bin, monkeypatch):
    monkeypatch.setattr(mod, "KEYS_TOOL", str(fake_bin.stub("plinius-desktop-keys", "exit 1")))
    monkeypatch.setenv("LISTEN_FDS", "1")
    monkeypatch.setattr(mod, "subprocess", fakes.Proxy(
        subprocess, Popen=lambda *a, **k: pytest.fail("no wayvnc without keys")))
    with pytest.raises(subprocess.CalledProcessError):
        session.start_wayvnc()
    assert session.wayvnc is None


def test_watch_wayvnc_reports_its_end(session):
    session.wayvnc = type("P", (), {"wait": lambda s: 0})()
    session.watch_wayvnc()
    assert session.events.get_nowait() == {"method": "wayvnc-exited"}


def test_read_events_queues_wayvncs_json_lines(session, mod, fake_bin, monkeypatch):
    fake_bin.stub("wayvncctl", """cat <<'EOF'
{"method": "client-connected", "params": {"address": "10.0.0.2"}}
not json
{"method": "client-disconnected", "params": {"connection_count": 0}}
EOF""")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    session.read_events()
    assert fake_bin.calls("wayvncctl") == [["-S", mod.common.CTL_SOCKET, "-w", "-r", "-j",
                                            "event-receive"]]
    events = []
    while not session.events.empty():
        events.append(session.events.get_nowait())
    assert events == [{"method": "client-connected", "params": {"address": "10.0.0.2"}},
                      {"method": "client-disconnected", "params": {"connection_count": 0}}]
    assert session.events_process.returncode == 0


class PhocBus:
    def __init__(self):
        self.calls = []

    def call_sync(self, *args):
        self.calls.append(args)
        return GLib.Variant("(s)", ("HEADLESS-9",))


@pytest.mark.parametrize("reply", ["(s)", None])
def test_virtual_call_goes_to_phoc(session, mod, reply):
    session.bus = bus = PhocBus()
    args = GLib.Variant("(uudii)", (1920, 1080, 1.5, 1100, 0))
    session.virtual_call("Create", args, reply)
    (name, path, iface, method, params, reply_type, flags, timeout, cancel), = bus.calls
    assert (name, path, iface, method) == (
        "mobi.phosh.Phoc.VirtualOutput", "/mobi/phosh/Phoc/VirtualOutput",
        "mobi.phosh.Phoc.VirtualOutput", "Create")
    assert params is args and timeout == 10000
    assert (reply_type.dup_string() if reply_type else None) == reply


def test_screen_on_with_phone_sound_leaves_the_sound(session, mod, monkeypatch):
    session.virtual_call = lambda *a, **k: FakeVariantReply("HEADLESS-2")
    session.capture_screen = lambda: True
    session.start_bar = lambda: None
    monkeypatch.setattr(mod.common, "load", lambda: {"resolution": "1920x1080", "scale": "1",
                                                     "sound": "phone", "keyboard": "us"})
    monkeypatch.setattr(mod.common, "set_sound", lambda t: pytest.fail("sound stays"))
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: cmd[0])
    threads = Threads()
    monkeypatch.setattr(mod, "threading", threads)
    session.screen_on()
    assert session.output == "HEADLESS-2"
    assert threads.started == ["watch_bar_position", "keep_layout", "keep_awake"]


class SchemaSource:
    def __init__(self, known):
        self.known = known

    def lookup(self, schema, recursive):
        return object() if self.known else None


def test_watch_bar_position_follows_gsettings(session, mod, fake_bin, monkeypatch):
    fake_bin.stub("gsettings", "echo \"bar-position: 'bottom'\"; echo \"bar-position: 'top'\"")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    monkeypatch.setattr(mod, "Gio", fakes.Proxy(mod.Gio, SettingsSchemaSource=types.SimpleNamespace(
        get_default=lambda: SchemaSource(True))))
    session.watch_bar_position()
    assert fake_bin.calls("gsettings") == [["monitor", "org.plinius.desktop", "bar-position"]]
    assert [session.events.get_nowait() for _ in range(2)] == [{"method": "bar-moved"}] * 2
    assert session.events.empty() and session.monitor_process.returncode == 0


@pytest.mark.parametrize("source", [None, SchemaSource(False)])
def test_watch_bar_position_without_the_schema(session, mod, fake_bin, monkeypatch, source):
    fake_bin.stub("gsettings")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    monkeypatch.setattr(mod, "Gio", fakes.Proxy(mod.Gio, SettingsSchemaSource=types.SimpleNamespace(
        get_default=lambda: source)))
    session.watch_bar_position()
    assert fake_bin.calls("gsettings") == [] and session.events.empty()


def test_keep_awake_survives_a_refused_inhibitor(session, capsys):
    class Bus(SystemBus):
        def call_with_unix_fd_list_sync(self, *args):
            self.inhibits += 1
            raise GLib.Error("access denied")
    session.system_bus = bus = Bus([False, False])
    session.stopping = Stopping([False, True])
    session.keep_awake()
    # Asked again at the next poll, never holding anything
    assert bus.inhibits == 2 and session.inhibitor is None
    assert capsys.readouterr().out.count("inhibitor: access denied") == 2


class NotifyBus:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        self.calls.append((method, params.unpack() if params else None))
        if self.fail:
            raise GLib.Error("no notification daemon")
        return GLib.Variant("(u)", (7,))


def test_notify_without_a_notification_daemon(session, capsys):
    session.bus = NotifyBus(fail=True)
    session.notify(None)
    assert session.notification == 0
    method, params = session.bus.calls[0]
    assert method == "Notify" and "A computer at ? is using this phone." == params[4]
    assert "notification: no notification daemon" in capsys.readouterr().out


@pytest.mark.parametrize("fail", [False, True])
def test_unnotify_closes_the_notification(session, fail):
    session.bus = NotifyBus(fail=fail)
    session.notification = 42
    session.unnotify()
    assert session.bus.calls == [("CloseNotification", (42,))]


def test_unnotify_without_a_notification(session):
    session.bus = NotifyBus()
    session.unnotify()
    assert session.bus.calls == []


def test_main_always_stops_the_session(mod, monkeypatch):
    log = []

    class Fake:
        def __init__(self, mode):
            log.append(mode)

        def run(self):
            log.append("run")
            raise RuntimeError("wayvnc broke")

        def stop(self):
            log.append("stop")
    monkeypatch.setattr(mod, "Session", Fake)
    with pytest.raises(RuntimeError):
        mod.main([])
    assert log == ["vnc", "run", "stop"]


def test_as_a_program_without_the_socket(mod, monkeypatch, tmp_path):
    import runpy
    import signal
    common = mod.common  # the desk_common in sys.modules, which the program imports
    assert __import__("sys").modules["desk_common"] is common
    handlers = []
    monkeypatch.setattr(signal, "signal", lambda sig, handler: handlers.append(sig))
    monkeypatch.setattr(mod.Gio, "bus_get_sync", lambda kind, cancel: None)
    monkeypatch.delenv("LISTEN_FDS", raising=False)
    closed = []
    monkeypatch.setattr(common, "close_all_menus", lambda: closed.append(True))
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(DESK / "plinius-desktop-session"), run_name="__main__")
    assert "needs the socket of plinius-desktop.socket" in str(exit_.value.code)
    assert handlers == [signal.SIGTERM, signal.SIGINT]
    # The teardown ran: nothing was up, only the menus are closed
    assert closed == [True]


# ----- one virtual screen for VNC and the TV -----

def _create_fails(message):
    def virtual_call(method, args, reply=None):
        raise GLib.Error(message)
    return virtual_call


def test_acquire_screen_makes_and_owns_a_new_one(session, mod):
    calls = []
    session.virtual_call = lambda method, args, reply=None: (
        calls.append((method, args.unpack())) or FakeVariantReply("HEADLESS-3"))
    assert session.acquire_screen(1920, 1080, 1.125) == "HEADLESS-3"
    assert calls == [("Create", (1920, 1080, 1.125, 1100, 0))]
    assert session.owner
    assert os.stat(mod.common.SCREEN_DIR).st_mode & 0o777 == 0o700
    assert open(mod.common.OUTPUT_FILE).read() == "HEADLESS-3"


def test_acquire_screen_shares_the_one_of_the_other_session(session, mod):
    os.makedirs(mod.common.SCREEN_DIR)
    with open(mod.common.OUTPUT_FILE, "w") as f:
        f.write("HEADLESS-1\n")
    session.virtual_call = _create_fails("The virtual output HEADLESS-1 already exists")
    assert session.acquire_screen(1920, 1080, 1.0) == "HEADLESS-1"
    assert not session.owner
    # The owner's file stays as it is
    assert open(mod.common.OUTPUT_FILE).read() == "HEADLESS-1\n"


@pytest.mark.parametrize("message, name", [
    ("The virtual output HEADLESS-1 already exists", None),
    ("Invalid size, scale or position", "HEADLESS-1"),
])
def test_acquire_screen_without_a_screen_to_get(session, mod, message, name, capsys):
    if name:
        os.makedirs(mod.common.SCREEN_DIR)
        with open(mod.common.OUTPUT_FILE, "w") as f:
            f.write(name)
    session.virtual_call = _create_fails(message)
    assert session.acquire_screen(1920, 1080, 1.0) is None
    assert not session.owner
    assert "Create: " + message in capsys.readouterr().out


def test_screen_on_on_a_shared_screen_puts_nothing_on_it(session, mod, monkeypatch):
    def acquire(width, height, scale):
        assert (width, height, scale) == (1920, 1080, 1.0)
        return "HEADLESS-1"
    session.acquire_screen = acquire
    session.capture_screen = lambda: True
    session.start_bar = lambda: pytest.fail("the owner has the bar")
    monkeypatch.setattr(mod.common, "load", lambda: {"resolution": "1920x1080", "scale": "1",
                                                     "sound": "desktop", "keyboard": "us"})
    monkeypatch.setattr(mod.common, "set_sound", lambda t: pytest.fail("the TV keeps the sound"))
    threads = Threads()
    monkeypatch.setattr(mod, "threading", threads)
    session.screen_on()
    assert session.output == "HEADLESS-1"
    assert threads.started == ["watch_screen", "keep_awake"]


def test_screen_on_without_a_screen_stops(session, mod, monkeypatch):
    session.acquire_screen = lambda *a: None
    session.capture_screen = lambda: pytest.fail("nothing to capture")
    monkeypatch.setattr(mod.common, "load", lambda: {"resolution": "1920x1080", "scale": "1",
                                                     "sound": "phone", "keyboard": "us"})
    session.screen_on()
    assert session.events.get_nowait() == {"method": "stop"}


def test_watch_screen_ends_the_session_when_the_screen_is_gone(session, mod, monkeypatch):
    session.output = "HEADLESS-1"
    session.stopping = Stopping([False, False])
    layouts = [{"HEADLESS-1": {}, "DSI-1": {}}, {"DSI-1": {}}]
    monkeypatch.setattr(mod.common, "outputs", lambda: layouts.pop(0))
    session.watch_screen()
    assert session.events.get_nowait() == {"method": "screen-gone"}
    assert session.stopping.waits == [mod.LAYOUT_POLL, mod.LAYOUT_POLL]


def test_watch_screen_stops_with_the_session(session, mod, monkeypatch):
    session.output = "HEADLESS-1"
    monkeypatch.setattr(mod.common, "outputs", lambda: pytest.fail("stopped first"))
    session.watch_screen()
    assert session.events.empty()


@pytest.fixture
def cast(session, mod, monkeypatch):
    """run() in cast mode with the screen, the threads and systemd's socket faked."""
    session.mode = "cast"
    session.log = []
    monkeypatch.setattr(mod.signal, "signal", lambda *a: None)
    monkeypatch.setattr(mod.common, "load", lambda: {"resolution": "2560x1440", "scale": "1.5",
                                                     "sound": "desktop", "keyboard": "us"})
    session.threads = Threads()
    monkeypatch.setattr(mod, "threading", session.threads)
    monkeypatch.setattr(mod, "notify_ready", lambda: session.log.append("ready"))
    session.start_desktop = lambda: session.log.append("desktop")
    session.start_wayvnc = lambda: pytest.fail("no VNC server on a TV")
    monkeypatch.setattr(mod.common, "make_tv_sink", lambda: session.log.append("tv sink"))
    monkeypatch.setattr(mod.common, "set_sound", lambda t: session.log.append(("sound", t)))
    monkeypatch.setattr(mod.common, "sound_to_tv", lambda: session.log.append("sound to tv"))
    return session


def test_run_cast_owns_a_full_hd_desktop(cast, mod):
    def acquire(width, height, scale):
        cast.log.append((width, height, scale))
        cast.owner = True
        return "HEADLESS-1"
    cast.acquire_screen = acquire
    put(cast, {"method": "bar-moved"}, {"method": "stop"})
    assert cast.run() == 0
    # The desktop as set up for VNC (2560x1440 at 1.5), only in the TV's size; the TV's own
    # output, and the sound there as set ("Desktop": the phone stays silent)
    assert cast.log == [(1920, 1080, 1.125), "desktop", "tv sink", ("sound", "desktop"), "ready"]
    assert cast.threads.started == ["keep_awake"]
    assert cast.output == "HEADLESS-1"


def test_run_cast_with_the_sound_on_the_phone(cast, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "load", lambda: {"resolution": "1920x1080", "scale": "1",
                                                     "sound": "phone", "keyboard": "us"})

    def acquire(width, height, scale):
        cast.owner = True
        return "HEADLESS-1"
    cast.acquire_screen = acquire
    put(cast, {"method": "stop"})
    assert cast.run() == 0
    assert cast.log == ["desktop", "tv sink", "ready"]


def test_run_cast_shares_the_vnc_desktop_until_it_is_gone(cast):
    cast.acquire_screen = lambda *a: "HEADLESS-1"
    put(cast, {"method": "screen-gone"})
    assert cast.run() == 0
    # The TV mirrors the desktop over VNC and gets its sound before Schwupp picks a sink
    assert cast.log == ["sound to tv", "ready"] and cast.tv_sound
    assert cast.threads.started == ["watch_screen", "keep_awake"]


def test_run_cast_without_a_screen_fails_the_start(cast):
    cast.acquire_screen = lambda *a: None
    assert cast.run() == 1
    # systemd's start job fails, Schwupp shows no desktop
    assert cast.log == [] and cast.threads.started == []


def test_run_cast_with_settings_that_make_no_scale(cast, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "load", lambda: {"resolution": "big", "scale": "1"})
    cast.acquire_screen = lambda w, h, scale: cast.log.append(scale)
    assert cast.run() == 1
    assert cast.log == [1.0]


def test_run_vnc_ends_when_the_shared_screen_is_gone(loop):
    put(loop, {"method": "client-connected", "params": {"address": "10.0.0.1"}},
        {"method": "screen-gone"}, {"method": "client-connected"})
    loop.run()
    assert loop.log == ["wayvnc", "screen", ("notify", "10.0.0.1")]


def test_stop_of_the_tv_owner_takes_the_tv_sink_away(session, mod, monkeypatch):
    log = []
    session.mode, session.owner, session.output = "cast", True, "HEADLESS-1"
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: log.append("menus"))
    monkeypatch.setattr(mod.common, "drop_desktop_sound", lambda: pytest.fail("VNC's tunnel"))
    monkeypatch.setattr(mod.common, "drop_tv_sink", lambda *a: log.append(("tv sink",) + a))
    session.virtual_call = lambda method, args: log.append(method)
    session.unnotify = lambda: log.append("unnotify")
    # Nothing to remove is no failure
    session.stop()
    assert log == ["menus", ("tv sink",), "Destroy", "unnotify"]


def test_stop_of_a_shared_screen_leaves_it_to_its_owner(session, mod, monkeypatch):
    log = []
    session.output = "HEADLESS-1"
    os.makedirs(mod.common.SCREEN_DIR)
    open(mod.common.OUTPUT_FILE, "w").close()
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: log.append("menus"))
    monkeypatch.setattr(mod.common, "drop_desktop_sound", lambda: pytest.fail("owner's sound"))
    session.virtual_call = lambda *a: pytest.fail("the owner destroys it")
    session.unnotify = lambda: log.append("unnotify")
    session.stop()
    assert log == ["menus", "unnotify"]
    assert os.path.exists(mod.common.OUTPUT_FILE)


@pytest.mark.parametrize("sound", ["desktop", "phone"])
def test_stop_of_a_tv_on_the_vnc_desktop_gives_the_sound_back(session, mod, monkeypatch, sound):
    log = []
    session.mode, session.output, session.tv_sound = "cast", "HEADLESS-1", True
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: None)
    monkeypatch.setattr(mod.common, "load", lambda: {"sound": sound})
    monkeypatch.setattr(mod.common, "drop_tv_sink", lambda back: log.append(back))
    session.virtual_call = lambda *a: pytest.fail("the owner destroys it")
    session.unnotify = lambda: log.append("unnotify")
    session.stop()
    # Back where the desktop over VNC has its sound: the viewer's PC or the phone
    assert log == [sound, "unnotify"]


# ----- systemd's start job -----

def test_notify_ready_without_systemd(mod, monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    mod.notify_ready()


def _receive(sock):
    sock.settimeout(5)
    return sock.recv(64)


def test_notify_ready_on_a_socket_path(mod, monkeypatch, tmp_path):
    import socket
    path = str(tmp_path / "notify")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(path)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        mod.notify_ready()
        assert _receive(sock) == b"READY=1"


def test_notify_ready_on_an_abstract_socket(mod, monkeypatch):
    import socket
    name = f"plinius-desktop-test-{os.getpid()}"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind("\0" + name)
        monkeypatch.setenv("NOTIFY_SOCKET", "@" + name)
        mod.notify_ready()
        assert _receive(sock) == b"READY=1"


@pytest.mark.parametrize("argv, mode, code, result", [
    (["--cast"], "cast", 1, 1),
    (["--monitor"], "monitor", 0, 0),
    ([], "vnc", None, 0),
])
def test_main_picks_the_mode_and_passes_the_exit_code(mod, monkeypatch, argv, mode, code, result):
    log = []

    class Fake:
        def __init__(self, m):
            log.append(m)

        def run(self):
            return code

        def stop(self):
            log.append("stop")
    monkeypatch.setattr(mod, "Session", Fake)
    assert mod.main(argv) == result
    assert log == [mode, "stop"]


def test_main_reads_the_command_line(mod, monkeypatch):
    seen = []
    monkeypatch.setattr(mod, "Session", lambda m: seen.append(m) or types.SimpleNamespace(
        run=lambda: 0, stop=lambda: None))
    monkeypatch.setattr(mod.sys, "argv", ["plinius-desktop-session", "--cast"])
    assert mod.main() == 0
    assert seen == ["cast"]


# ----- the desktop on a monitor at the phone's port (--monitor) -----

def state(enabled=True, mode=None, scale=None, position=None, transform="normal", rate=None, modes=()):
    return {"enabled": enabled, "mode": mode, "scale": scale, "position": position,
            "transform": transform, "rate": rate, "modes": {m: f"{m}000Hz" for m in modes},
            "make": "Acme Inc.", "model": "Q27", "size": "550x310"}


# The Edge 50 Ultra in portrait at 240 % with a 1440p monitor, as phoc placed it by itself (on the
# portrait phone's rounded-down width: overlapping it by a fraction of a pixel)
ULTRA = {"DP-1": state(True, "2560x1440", 1.0, "508,0"),
         "DSI-1": state(True, "1220x2712", 2.398438, "0,0"),
         "Virtual-2": state(False), "Virtual-1": state(False)}


@pytest.fixture
def monitor(session, mod, monkeypatch):
    """A monitor session whose desktop and wlr-randr are recorded."""
    session.mode = "monitor"
    session.log = []
    session.start_desktop = lambda: session.log.append("desktop")
    session.end_desktop = lambda: session.log.append("end") or setattr(session, "output", None)
    monkeypatch.setattr(mod.common, "run", lambda cmd: session.log.append(cmd))
    monkeypatch.setattr(mod.common, "load", lambda: {"sound": "phone"})
    monkeypatch.setattr(mod.common, "set_sound", lambda target: session.log.append(("sound", target)))
    monkeypatch.setattr(mod.common, "monitor_setup", lambda: ("desktop", "phosh"))
    monkeypatch.setattr(mod.common, "monitor_resolution", lambda kind: None)
    return session


def test_follow_monitor_puts_the_desktop_on_the_first_monitor(monitor, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "outputs", lambda: ULTRA)
    monitor.follow_monitor()
    assert monitor.output == "DP-1"
    assert open(mod.common.MONITOR_FILE).read() == "DP-1"
    # Right next to the portrait phone, so a mouse goes over: 1220 / 2.398438 = 508.7, rounded up
    # so that no window lies on both (622 pixels between them before, and the pointer stuck on
    # the phone)
    assert monitor.log == ["desktop", ["wlr-randr", "--output", "DP-1", "--pos", "509,0"]]


class Monitor:
    """A monitor at the port as phoc has it: it follows wlr-randr's --mode (or refuses it), kept is
    what is kept for its type."""

    MODES = ("2560x1440@59.951", "1920x1080@60.000", "1920x1080@50.000")

    def __init__(self, session, mod, monkeypatch, kept=None, refuses=()):
        self.session, self.kept, self.refuses, self.forgotten = session, kept, refuses, []
        self.rate, self.enabled = self.MODES[0], True
        monkeypatch.setattr(mod.common, "outputs", self.outputs)
        monkeypatch.setattr(mod.common, "run", self.run)
        monkeypatch.setattr(mod.common, "monitor_resolution",
                            lambda kind: self.kept if kind == "Acme Inc. Q27" else None)
        monkeypatch.setattr(mod.common, "forget_resolution", self.forget)

    def outputs(self):
        return {"DSI-1": ULTRA["DSI-1"],
                "DP-1": state(self.enabled, self.rate.split("@")[0], 1.0, "509,0", rate=self.rate,
                              modes=self.MODES)}

    def run(self, cmd):
        self.session.log.append(cmd)
        mode = cmd[cmd.index("--mode") + 1][:-len("000Hz")]
        if mode not in self.refuses:
            self.rate = mode

    def forget(self, kind):
        self.forgotten.append(kind)
        self.kept = None


def gets(mode):
    return ["wlr-randr", "--output", "DP-1", "--mode", f"{mode}000Hz", "--scale", "1.0"]


def test_a_monitor_gets_the_resolution_kept_for_its_type(monitor, mod, monkeypatch):
    port = Monitor(monitor, mod, monkeypatch, kept="1920x1080@50.000")
    monitor.follow_monitor()
    # Before the desktop starts on it; and once: each change comes back as MonitorsChanged
    assert monitor.log == [gets("1920x1080@50.000"), "desktop"]
    monitor.follow_monitor()
    assert len(monitor.log) == 2
    # Switched off with the phone's screen it is left alone, back with its own mode it gets it again
    port.enabled, port.rate = False, "2560x1440@59.951"
    monitor.follow_monitor()
    assert len(monitor.log) == 2
    port.enabled = True
    monitor.follow_monitor()
    assert monitor.log[2:] == [gets("1920x1080@50.000")] and port.rate == "1920x1080@50.000"


def test_a_mode_that_cannot_be_set_is_tried_once(monitor, mod, monkeypatch):
    port = Monitor(monitor, mod, monkeypatch, kept="1920x1080@50.000", refuses=["1920x1080@50.000"])
    monitor.follow_monitor()
    monitor.follow_monitor()
    assert monitor.log == [gets("1920x1080@50.000"), "desktop"]
    # Kept all the same; plugged in anew it is tried again
    assert port.forgotten == [] and monitor.refused == "1920x1080@50.000"
    monkeypatch.setattr(mod.common, "outputs", lambda: {"DSI-1": ULTRA["DSI-1"]})
    monitor.follow_monitor()
    assert monitor.refused is None


def test_a_kept_mode_the_monitor_does_not_offer(monitor, mod, monkeypatch):
    port = Monitor(monitor, mod, monkeypatch, kept="3840x2160@60.000")
    monitor.follow_monitor()
    monitor.follow_setup()
    assert monitor.log == ["desktop"] and port.forgotten == []


def test_a_chosen_resolution_shows_at_once(monitor, mod, monkeypatch):
    port = Monitor(monitor, mod, monkeypatch)
    monitor.output, monitor.shown = "DP-1", ("desktop", "phosh")
    monitor.stop_monitor = lambda: pytest.fail("the desktop stays")
    port.kept = "1920x1080@60.000"
    monitor.follow_setup()
    assert monitor.log == [gets("1920x1080@60.000")] and port.forgotten == []


def test_a_chosen_resolution_that_cannot_be_set_is_not_kept(monitor, mod, monkeypatch):
    port = Monitor(monitor, mod, monkeypatch, kept="1920x1080@60.000", refuses=["1920x1080@60.000"])
    monitor.output, monitor.shown = "DP-1", ("desktop", "phosh")
    monitor.follow_setup()
    # GNOME Settings shows the mode the monitor has; chosen again it is tried again
    assert port.forgotten == ["Acme Inc. Q27"] and monitor.refused is None
    port.kept = "1920x1080@60.000"
    monitor.follow_setup()
    assert monitor.log == [gets("1920x1080@60.000")] * 2


def test_follow_monitor_takes_the_sound_there_when_set_so(monitor, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "outputs", lambda: ULTRA)
    monkeypatch.setattr(mod.common, "load", lambda: {"sound": "desktop"})
    monitor.follow_monitor()
    assert monitor.log[:2] == ["desktop", ("sound", "desktop")]


def test_follow_monitor_leaves_a_placed_monitor_alone(monitor, mod, monkeypatch):
    placed = dict(ULTRA, **{"DP-1": state(True, "2560x1440", 1.0, "509,0")})
    monkeypatch.setattr(mod.common, "outputs", lambda: placed)
    monitor.follow_monitor()
    monitor.follow_monitor()
    # One desktop, no wlr-randr: its MonitorsChanged would come back endlessly
    assert monitor.log == ["desktop"]


def test_follow_monitor_keeps_a_monitor_switched_off(monitor, mod, monkeypatch):
    """The phone's screen went off and phoc switched the monitor off with it: still the desktop's
    (waybar shows its bar again), nothing to place."""
    monitor.output = "DP-1"
    dark = {"DP-1": state(False), "DSI-1": state(False)}
    monkeypatch.setattr(mod.common, "outputs", lambda: dark)
    monitor.follow_monitor()
    assert monitor.output == "DP-1" and monitor.log == []


def test_follow_monitor_ends_the_desktop_when_the_monitor_is_pulled(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    monkeypatch.setattr(mod.common, "outputs", lambda: {"DSI-1": ULTRA["DSI-1"]})
    monitor.follow_monitor()
    assert monitor.log == ["end"] and monitor.output is None


def test_follow_monitor_without_a_monitor(monitor, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "outputs", lambda: {"DSI-1": ULTRA["DSI-1"], "HEADLESS-1": state()})
    monitor.follow_monitor()
    # The virtual screen of VNC is no monitor
    assert monitor.output is None and monitor.log == []


@pytest.mark.parametrize("outs, position", [
    # The phone turned to landscape, either way: right of its longer side now
    (dict(ULTRA, **{"DSI-1": state(True, "1220x2712", 2.398438, "0,0", "90")}), "1131,0"),
    (dict(ULTRA, **{"DSI-1": state(True, "1220x2712", 2.398438, "0,0", "flipped-270")}), "1131,0"),
    # Upside down it is as wide as upright
    (dict(ULTRA, **{"DSI-1": state(True, "1220x2712", 2.398438, "0,0", "180")}), "509,0"),
    # Back upright after landscape: the monitor comes back next to it
    (dict(ULTRA, **{"DP-1": state(True, "2560x1440", 1.0, "1131,0")}), "509,0"),
    # Phone switched off or without a usable mode: nothing to place against
    (dict(ULTRA, **{"DSI-1": state(False)}), None),
    (dict(ULTRA, **{"DSI-1": state(True, "1220x2712", 0, "0,0")}), None),
    (dict(ULTRA, **{"DSI-1": state(True, None, 2.0, "0,0")}), None),
    # A second monitor is no phone to keep clear of
    (dict(ULTRA, **{"HDMI-A-1": state(True, "3840x2160", 1.0, "4000,0")}), "509,0"),
])
def test_place_monitor(monitor, mod, outs, position):
    monitor.output = "DP-1"
    monitor.place_monitor(outs)
    assert monitor.log == ([["wlr-randr", "--output", "DP-1", "--pos", position]] if position else [])


def test_place_monitor_needs_the_monitor_switched_on(monitor, mod):
    monitor.output = "DP-1"
    monitor.place_monitor(dict(ULTRA, **{"DP-1": state(False)}))
    monitor.place_monitor({"DSI-1": ULTRA["DSI-1"]})
    assert monitor.log == []


# What the monitor shows (GNOME Settings › Displays)

XFCE = {"name": "xfce", "exec": "startxfce4", "desktop_names": "XFCE", "wayland": False}
GNOME = {"name": "gnome", "exec": "gnome-shell --devkit --no-x11", "desktop_names": "GNOME",
         "wayland": True, "window": "org.gnome.Mutter.Mdk"}
SWAY = {"name": "sway", "exec": "sway -c /run/sway-config", "desktop_names": "sway",
        "wayland": True, "window": "wlroots", "env": {}, "config": "/run/sway-config"}


@pytest.fixture
def shows(monitor, mod, monkeypatch):
    """start_monitor's choices recorded; the monitor is DP-1."""
    monitor.output = "DP-1"
    monitor.start_mirror = lambda outs: monitor.log.append(("mirror", sorted(outs)))
    monitor.start_x_session = lambda session: monitor.log.append(("x", session["name"])) or True
    monitor.start_nested_session = lambda session: monitor.log.append(("nested", session["name"])) or True
    return monitor


@pytest.mark.parametrize("setup, found, shown", [
    (("desktop", "phosh"), None, ["desktop"]),
    (("mirror", "phosh"), None, [("mirror", ["DP-1", "DSI-1", "Virtual-1", "Virtual-2"])]),
    # Mirroring wins over the session set for a screen of its own
    (("mirror", "xfce"), XFCE, [("mirror", ["DP-1", "DSI-1", "Virtual-1", "Virtual-2"])]),
    (("desktop", "xfce"), XFCE, [("x", "xfce")]),
    (("desktop", "gnome"), GNOME, [("nested", "gnome")]),
    (("mirror", "gnome"), GNOME, [("mirror", ["DP-1", "DSI-1", "Virtual-1", "Virtual-2"])]),
    (("desktop", "sway"), SWAY, [("nested", "sway")]),
    # A session that is gone (removed, or a Wayland one): the desktop
    (("desktop", "plasma"), None, ["desktop"]),
])
def test_start_monitor_shows_what_is_set(shows, mod, monkeypatch, setup, found, shown):
    monkeypatch.setattr(mod.common, "monitor_setup", lambda: setup)
    monkeypatch.setattr(mod.common, "find_session", lambda name: found)
    shows.start_monitor(ULTRA)
    assert shows.log == shown and shows.shown == setup


def test_start_monitor_falls_back_to_the_desktop_when_xwayland_fails(shows, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "monitor_setup", lambda: ("desktop", "xfce"))
    monkeypatch.setattr(mod.common, "find_session", lambda name: XFCE)
    shows.start_x_session = lambda session: shows.log.append("x") and False
    shows.start_monitor(ULTRA)
    assert shows.log == ["x", "desktop"]


def test_start_monitor_falls_back_to_the_desktop_when_a_nested_one_cannot_start(shows, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "monitor_setup", lambda: ("desktop", "sway"))
    monkeypatch.setattr(mod.common, "find_session", lambda name: SWAY)
    shows.start_nested_session = lambda session: shows.log.append("nested") and False
    # Never as an X session: it has none
    shows.start_x_session = lambda session: pytest.fail("not an X session")
    shows.start_monitor(ULTRA)
    assert shows.log == ["nested", "desktop"]


def test_start_monitor_asks_for_the_outputs_itself(shows, mod, monkeypatch):
    monkeypatch.setattr(mod.common, "monitor_setup", lambda: ("mirror", "phosh"))
    monkeypatch.setattr(mod.common, "outputs", lambda: {"DSI-1": ULTRA["DSI-1"]})
    monkeypatch.setattr(mod.common, "load", lambda: {"sound": "desktop"})
    shows.start_monitor()
    # The sound follows in every mode: the monitor's sink
    assert shows.log == [("mirror", ["DSI-1"]), ("sound", "desktop")]


def test_start_mirror_puts_the_phone_s_panel_on_the_monitor(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: monitor.log.append(cmd) or "wl-mirror")
    monitor.start_mirror(ULTRA)
    assert monitor.log == [["wl-mirror", "--fullscreen-output", "DP-1", "DSI-1"]]
    assert monitor.mirror == "wl-mirror"


def test_start_mirror_without_the_phone_s_panel(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: pytest.fail("nothing to mirror"))
    monitor.start_mirror({"DP-1": ULTRA["DP-1"], "HEADLESS-1": state()})
    assert monitor.mirror is None


class FakePopen:
    """Xwayland tells its display through -displayfd (or not), the session only records."""
    def __init__(self, log, number=b"7\n"):
        self.log, self.number = log, number

    def __call__(self, cmd, pass_fds=(), env=None, start_new_session=False):
        self.log.append(cmd)
        if cmd[0] == "Xwayland":
            fd = int(cmd[cmd.index("-displayfd") + 1])
            assert pass_fds == (fd,)
            if self.number:
                os.write(fd, self.number)
            return Process(self.log, "Xwayland")
        if env is not None:
            self.env, self.new_session = env, start_new_session
        return Process(self.log, cmd[0])


def test_start_x_session_on_the_monitor_only(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    popen = FakePopen(monitor.log)
    monkeypatch.setattr(mod.subprocess, "Popen", popen)
    threads = []
    monkeypatch.setattr(mod.threading, "Thread", lambda target, args, daemon: types.SimpleNamespace(
        start=lambda: threads.append((target.__name__, args))))
    for name, value in (("WAYLAND_DISPLAY", "wayland-0"), ("GDK_BACKEND", "wayland"),
                        ("QT_QPA_PLATFORM", "wayland"), ("XDG_RUNTIME_DIR", "/run/user/32011"),
                        ("XDG_MENU_PREFIX", "gnome-"), ("XDG_CONFIG_DIRS", "/etc/xdg")):
        monkeypatch.setenv(name, value)
    hidden = []
    monkeypatch.setattr(mod, "hide_autostarts", lambda base, names, dirs: hidden.append((names, dirs)) or base)
    assert monitor.start_x_session(XFCE) is True
    xwayland = monitor.log[0]
    # glamor on OpenGL ES: the phone's driver has no desktop OpenGL, which aborts Xwayland
    assert xwayland[0] == "Xwayland" and xwayland[3:] == ["-glamor", "es", "-fullscreen", "-output",
                                                          "DP-1", "-hidpi", "-noreset", "-nolisten",
                                                          "tcp"]
    assert monitor.log[1] == ["dbus-run-session", "--", "sh", "-c", "startxfce4"]
    # Its programs go to its X server, not to phoc; a group of its own to end it whole
    assert popen.new_session is True
    assert {k: popen.env.get(k) for k in ("DISPLAY", "WAYLAND_DISPLAY", "GDK_BACKEND", "QT_QPA_PLATFORM",
                                          "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DESKTOP_SESSION",
                                          "XDG_SESSION_DESKTOP", "XDG_RUNTIME_DIR", "XDG_MENU_PREFIX")} == {
        "DISPLAY": ":7", "WAYLAND_DISPLAY": None, "GDK_BACKEND": "x11", "QT_QPA_PLATFORM": "xcb",
        "XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "XFCE", "DESKTOP_SESSION": "xfce",
        "XDG_SESSION_DESKTOP": "xfce", "XDG_RUNTIME_DIR": "/run/user/32011", "XDG_MENU_PREFIX": None}
    # The phone's autostarts hidden from it, its own first in the config directories
    base = os.path.join(mod.common.SCREEN_DIR, "xsession-xdg")
    assert hidden == [("XFCE", ["/etc/xdg"])]
    assert popen.env["XDG_CONFIG_DIRS"] == f"{base}:/usr/share/plinius-desktop/xsession:/etc/xdg"
    assert threads == [("watch_x_session", (monitor.x_session,))]


def test_start_x_session_without_desktop_names(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    popen = FakePopen(monitor.log)
    monkeypatch.setattr(mod.subprocess, "Popen", popen)
    monkeypatch.delenv("XDG_CONFIG_DIRS", raising=False)
    monkeypatch.setattr(mod, "hide_autostarts", lambda base, names, dirs: base)
    monkeypatch.setattr(mod.threading, "Thread", lambda **k: types.SimpleNamespace(start=lambda: None))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Phosh:GNOME")
    assert monitor.start_x_session(dict(XFCE, desktop_names="")) is True
    # The phone's own stays: the session has none of its own to say
    assert popen.env["XDG_CURRENT_DESKTOP"] == "Phosh:GNOME"
    # The XDG default without the variable
    assert popen.env["XDG_CONFIG_DIRS"].endswith(":/etc/xdg")


def test_start_nested_session_in_a_fullscreen_window(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    popen = FakePopen(monitor.log)
    monkeypatch.setattr(mod.subprocess, "Popen", popen)
    threads = []
    monkeypatch.setattr(mod.threading, "Thread", lambda target, args, daemon: types.SimpleNamespace(
        start=lambda: threads.append((target.__name__, args))))
    for name, value in (("WAYLAND_DISPLAY", "wayland-0"), ("XDG_CURRENT_DESKTOP", "Phosh:GNOME"),
                        ("XDG_MENU_PREFIX", "gnome-"),
                        ("__EGL_VENDOR_LIBRARY_FILENAMES",
                         "/usr/share/glvnd/egl_vendor.d/10_libhybris.json")):
        monkeypatch.setenv(name, value)
    assert monitor.start_nested_session(GNOME) is True
    assert monitor.log == [
        ["dbus-run-session", "--", "sh", "-c", "gnome-shell --devkit --no-x11"],
        ["/usr/lib/plinius-desktop/plinius-desktop-fullscreen", "org.gnome.Mutter.Mdk", "DP-1", "60"]]
    # Its window is phoc's: phoc's display stays, the shell draws on the phone's GPU as its apps
    # do (libhybris; pocketarch-mutter takes glUnmapBuffer from GLES 3 core)
    assert popen.new_session is True
    assert {k: popen.env.get(k) for k in ("WAYLAND_DISPLAY", "__EGL_VENDOR_LIBRARY_FILENAMES",
                                          "XDG_CURRENT_DESKTOP", "DESKTOP_SESSION",
                                          "XDG_SESSION_DESKTOP", "XDG_MENU_PREFIX")} == {
        "WAYLAND_DISPLAY": "wayland-0",
        "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/10_libhybris.json",
        "XDG_CURRENT_DESKTOP": "GNOME", "DESKTOP_SESSION": "gnome", "XDG_SESSION_DESKTOP": "gnome",
        "XDG_MENU_PREFIX": "gnome-"}
    # The phone's own environment is not changed
    assert os.environ["XDG_CURRENT_DESKTOP"] == "Phosh:GNOME"
    assert monitor.x_session.name == "dbus-run-session"
    assert monitor.fullscreen.name == "/usr/lib/plinius-desktop/plinius-desktop-fullscreen"
    assert threads == [("watch_x_session", (monitor.x_session,))]


SWAY_DEFAULTS = """# Default config for sway
set $mod Mod4
set $term foot
include ~/.config/sway/extra
bindsym $mod+Return exec $term
include /etc/sway/config.d/*
   include   /etc/sway/config.d/50-systemd-user.conf
"""


def nested_env(monkeypatch):
    # The phone's session sets phoc's backends: never the nested compositor's
    for name, value in (("WAYLAND_DISPLAY", "wayland-0"), ("XDG_CURRENT_DESKTOP", "Phosh:GNOME"),
                        ("WLR_BACKENDS", "drm,libinput"), ("__EGL_VENDOR_LIBRARY_FILENAMES",
                         "/usr/share/glvnd/egl_vendor.d/10_libhybris.json")):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("WLR_RENDERER", raising=False)


def test_start_nested_session_sway_without_systemd_s_part(monitor, mod, monkeypatch, tmp_path):
    monitor.output = "DP-1"
    popen = FakePopen(monitor.log)
    monkeypatch.setattr(mod.subprocess, "Popen", popen)
    monkeypatch.setattr(mod.threading, "Thread", lambda **k: types.SimpleNamespace(start=lambda: None))
    nested_env(monkeypatch)
    defaults = tmp_path / "sway" / "config"
    defaults.parent.mkdir()
    defaults.write_text(SWAY_DEFAULTS)
    monkeypatch.setattr(mod.common, "SWAY_DEFAULTS", str(defaults))
    target = tmp_path / "screen" / "sway-config"
    sway = dict(mod.common.SWAY_SESSION, exec=f"sway -c {target}", config=str(target))
    assert monitor.start_nested_session(sway) is True
    assert monitor.log == [
        ["dbus-run-session", "--", "sh", "-c", f"sway -c {target}"],
        ["/usr/lib/plinius-desktop/plinius-desktop-fullscreen", "wlroots", "DP-1", "60"]]
    # Sway's defaults, without the files that would hand its display to systemd
    assert target.read_text() == (
        "# Default config for sway\nset $mod Mod4\nset $term foot\ninclude ~/.config/sway/extra\n"
        "bindsym $mod+Return exec $term\n")
    assert not (tmp_path / "screen" / "sway-config.new").exists()
    # In a window of phoc's (with drm Sway stopped: "Unable to create backend", phoc holds the
    # display), drawn on the GPU through libhybris, its apps too: their gralloc buffers come
    # over the EGL display
    assert {k: popen.env.get(k) for k in ("WAYLAND_DISPLAY", "WLR_BACKENDS", "WLR_RENDERER",
                                          "WLR_EGL_BIND_WAYLAND_DISPLAY", "LIBGL_ALWAYS_SOFTWARE",
                                          "__EGL_VENDOR_LIBRARY_FILENAMES", "XDG_CURRENT_DESKTOP",
                                          "DESKTOP_SESSION")} == {
        "WAYLAND_DISPLAY": "wayland-0", "WLR_BACKENDS": "wayland", "WLR_RENDERER": "gles2",
        "WLR_EGL_BIND_WAYLAND_DISPLAY": "1", "LIBGL_ALWAYS_SOFTWARE": None,
        "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/10_libhybris.json",
        "XDG_CURRENT_DESKTOP": "sway", "DESKTOP_SESSION": "sway"}
    # The phone's own environment is not changed
    assert "WLR_RENDERER" not in os.environ
    assert os.environ["WLR_BACKENDS"] == "drm,libinput"
    assert os.environ["__EGL_VENDOR_LIBRARY_FILENAMES"].endswith("10_libhybris.json")


def test_start_nested_session_labwc_with_its_bar(monitor, mod, monkeypatch, tmp_path):
    monitor.output = "HDMI-A-1"
    popen = FakePopen(monitor.log)
    monkeypatch.setattr(mod.subprocess, "Popen", popen)
    monkeypatch.setattr(mod.threading, "Thread", lambda **k: types.SimpleNamespace(start=lambda: None))
    nested_env(monkeypatch)
    monkeypatch.delenv("XDG_CONFIG_DIRS", raising=False)
    monkeypatch.setattr(mod.common, "SWAY_DEFAULTS", str(tmp_path / "gone"))
    assert monitor.start_nested_session(mod.common.LABWC_SESSION) is True
    assert monitor.log == [
        ["dbus-run-session", "--", "sh", "-c",
         "labwc -s '/usr/lib/plinius-desktop/labwc-bar.sh "
         "/usr/share/plinius-desktop/labwc/waybar.jsonc'"],
        ["/usr/lib/plinius-desktop/plinius-desktop-fullscreen", "labwc", "HDMI-A-1", "60"]]
    # It never hands its display to systemd and D-Bus
    assert popen.env["LABWC_UPDATE_ACTIVATION_ENV"] == "0"
    assert popen.env["WLR_BACKENDS"] == "wayland"
    assert popen.env["WLR_RENDERER"] == "gles2"
    assert popen.env["WLR_EGL_BIND_WAYLAND_DISPLAY"] == "1"
    assert popen.env["XDG_CURRENT_DESKTOP"] == "labwc:wlroots"
    # Our rc.xml (its theme) before the system's, without XDG_CONFIG_DIRS before /etc/xdg
    assert popen.env["XDG_CONFIG_DIRS"] == "/usr/share/plinius-desktop/labwc/xdg:/etc/xdg"
    # The phone's own environment is not changed
    assert "XDG_CONFIG_DIRS" not in os.environ


@pytest.mark.parametrize("name, expected", [
    ("labwc", "/usr/share/plinius-desktop/labwc/xdg:/etc/xdg:/usr/share/example"),
    ("sway", "/etc/xdg:/usr/share/example"),
    ("gnome", "/etc/xdg:/usr/share/example")])
def test_start_nested_session_config_dirs_of_the_phone(monitor, mod, monkeypatch, tmp_path,
                                                        name, expected):
    """Only labwc gets a directory of ours in front of the phone's XDG_CONFIG_DIRS."""
    monitor.output = "HDMI-A-1"
    popen = FakePopen(monitor.log)
    monkeypatch.setattr(mod.subprocess, "Popen", popen)
    monkeypatch.setattr(mod.threading, "Thread", lambda **k: types.SimpleNamespace(start=lambda: None))
    nested_env(monkeypatch)
    monkeypatch.setenv("XDG_CONFIG_DIRS", "/etc/xdg:/usr/share/example")
    defaults = tmp_path / "sway" / "config"
    defaults.parent.mkdir()
    defaults.write_text(SWAY_DEFAULTS)
    monkeypatch.setattr(mod.common, "SWAY_DEFAULTS", str(defaults))
    session = {"labwc": mod.common.LABWC_SESSION, "gnome": mod.common.GNOME_SESSION,
               "sway": dict(mod.common.SWAY_SESSION, config=str(tmp_path / "screen" / "sway-config"))}
    assert monitor.start_nested_session(session[name]) is True
    assert popen.env["XDG_CONFIG_DIRS"] == expected
    assert os.environ["XDG_CONFIG_DIRS"] == "/etc/xdg:/usr/share/example"


@pytest.mark.parametrize("defaults", [None, b"\xff\xfe not UTF-8\n"])
def test_start_nested_session_sway_without_its_defaults(monitor, mod, monkeypatch, tmp_path, capsys,
                                                       defaults):
    monitor.output = "DP-1"
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: pytest.fail("nothing to start"))
    path = tmp_path / "config"
    if defaults is not None:
        path.write_bytes(defaults)
    monkeypatch.setattr(mod.common, "SWAY_DEFAULTS", str(path))
    target = tmp_path / "screen" / "sway-config"
    assert monitor.start_nested_session(dict(SWAY, config=str(target))) is False
    assert not target.exists() and monitor.x_session is None
    assert "sway settings:" in capsys.readouterr().out


def test_write_sway_config_where_it_cannot_write(mod, tmp_path, capsys):
    source = tmp_path / "config"
    source.write_text(SWAY_DEFAULTS)
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert mod.write_sway_config(str(source), str(blocked / "sway-config")) is False
    assert "sway settings:" in capsys.readouterr().out


def test_labwc_s_bar_is_where_the_package_puts_it(mod):
    text = (DESK / "labwc-waybar.jsonc").read_text()
    bar = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    assert bar["modules-left"] == ["image#apps", "wlr/taskbar"]
    assert "clock" in bar["modules-right"]
    # At the edge the app menu opens at
    assert bar["position"] == mod.common.LABWC_SESSION["env"]["PLINIUS_DESKTOP_BAR"]
    pkgbuild = (DESK / "PKGBUILD").read_text()
    assert f'install -Dm644 labwc-waybar.jsonc "$pkgdir{mod.common.LABWC_BAR}"' in pkgbuild
    assert mod.common.LABWC_BAR in mod.common.LABWC_SESSION["exec"]


def test_labwc_s_theme_is_where_the_package_puts_it(mod):
    """labwc reads rc.xml from labwc/ in each of XDG_CONFIG_DIRS: the package puts ours there,
    with the window theme of labwc-themes, which it depends on, and the phone's icons."""
    import xml.etree.ElementTree as ET
    theme = ET.parse(DESK / "labwc-rc.xml").getroot().find("theme")
    assert theme.findtext("name") == "labAdwaita-dark"
    assert theme.findtext("icon") == "Adwaita"
    pkgbuild = (DESK / "PKGBUILD").read_text()
    rc = mod.common.LABWC_CONFIG + "/labwc/rc.xml"
    assert f'install -Dm644 labwc-rc.xml "$pkgdir{rc}"' in pkgbuild
    assert "\tlabwc-rc.xml\n" in pkgbuild
    depends = re.search(r"^depends=\((.*?)\)", pkgbuild, re.M | re.S).group(1).split()
    assert "labwc-themes" in depends


APP_MENU = "/usr/lib/plinius-desktop/desk-apps.py"


def test_labwc_opens_the_app_menu_from_bar_key_and_menu(mod):
    """In a process of its own, never through desk-apps-toggle: the menu that waits for that one
    belongs to the desktop over VNC or on a TV and would open there."""
    import xml.etree.ElementTree as ET
    bar = json.loads(re.sub(r"^\s*//.*$", "", (DESK / "labwc-waybar.jsonc").read_text(), flags=re.M))
    assert bar["image#apps"]["on-click"] == APP_MENU
    # The same picture as the button of the phone's desktop
    assert f'url("file://{bar["image#apps"]["path"]}")' in (DESK / "waybar.css").read_text()
    keyboard = ET.parse(DESK / "labwc-rc.xml").getroot().find("keyboard")
    # labwc's own keys stay: without <default /> a <keyboard> with keys replaces them
    assert keyboard.find("default") is not None
    keys = {k.get("key"): k.find("action").attrib for k in keyboard.findall("keybind")}
    assert keys == {"A-F1": {"name": "Execute", "command": APP_MENU}}
    menu = ET.parse(DESK / "labwc-menu.xml").getroot().find("menu")
    assert menu.get("id") == "root-menu"
    assert menu.get("execute") == "/usr/lib/plinius-desktop/labwc-menu.sh"


def test_labwc_s_menu_and_scripts_are_where_the_package_puts_them(mod):
    pkgbuild = (DESK / "PKGBUILD").read_text()
    menu = mod.common.LABWC_CONFIG + "/labwc/menu.xml"
    assert f'install -Dm644 labwc-menu.xml "$pkgdir{menu}"' in pkgbuild
    programs = re.search(r'install -Dm755 -t "\$lib" (.*?[^\\])\n', pkgbuild, re.S).group(1).split()
    assert {"labwc-menu.sh", "labwc-bar.sh", "desk-apps.py"} <= set(programs)
    assert mod.common.LABWC_START == "/usr/lib/plinius-desktop/labwc-bar.sh"


def test_hide_autostarts_leaves_only_the_session_s_own(mod, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for d in (first, second):
        (d / "autostart").mkdir(parents=True)
    (tmp_path / "third").mkdir()                                            # no autostart in it
    entries = {
        first / "autostart" / "sm.puri.Chatty-daemon.desktop": "[Desktop Entry]\nExec=chatty\n",
        first / "autostart" / "xfsettingsd.desktop": "[Desktop Entry]\nOnlyShowIn=XFCE;\n",
        first / "autostart" / "user-dirs-update-gtk.desktop":
            "[Desktop Entry]\nOnlyShowIn=GNOME;LXDE;Unity;MATE;XFCE;\n",
        first / "autostart" / "phosh-only.desktop": "[Desktop Entry]\nOnlyShowIn=Phosh;\n",
        first / "autostart" / "broken.desktop": "no section [",
        first / "autostart" / "latin1.desktop": b"[Desktop Entry]\nName=\xe9\n",
        first / "autostart" / "README": "not an entry",
        # The first directory decides: here meant for XFCE, below not
        first / "autostart" / "mine.desktop": "[Desktop Entry]\nOnlyShowIn=XFCE;\n",
        second / "autostart" / "mine.desktop": "[Desktop Entry]\nExec=mine\n",
        second / "autostart" / "org.gnome.Calls-daemon.desktop": "[Desktop Entry]\nExec=gnome-calls\n",
    }
    for path, text in entries.items():
        path.write_bytes(text) if isinstance(text, bytes) else path.write_text(text)
    base = tmp_path / "hidden"
    (base / "autostart").mkdir(parents=True)
    (base / "autostart" / "old.desktop").write_text("from the session before")
    assert mod.hide_autostarts(str(base), "XFCE", [str(first), str(second), str(tmp_path / "third")]) == str(base)
    hidden = sorted(os.listdir(base / "autostart"))
    # The phone's services and GNOME's folder renaming among them, XFCE's own not
    assert hidden == ["broken.desktop", "latin1.desktop", "org.gnome.Calls-daemon.desktop",
                      "phosh-only.desktop", "sm.puri.Chatty-daemon.desktop", "user-dirs-update-gtk.desktop"]
    assert (base / "autostart" / "sm.puri.Chatty-daemon.desktop").read_text() == \
        "[Desktop Entry]\nType=Application\nHidden=true\n"


def test_hide_autostarts_without_desktop_names_hides_all(mod, tmp_path):
    (tmp_path / "xdg" / "autostart").mkdir(parents=True)
    (tmp_path / "xdg" / "autostart" / "a.desktop").write_text("[Desktop Entry]\nOnlyShowIn=XFCE;\n")
    mod.hide_autostarts(str(tmp_path / "hidden"), "", [str(tmp_path / "xdg")])
    assert os.listdir(tmp_path / "hidden" / "autostart") == ["a.desktop"]


def test_start_x_session_when_xwayland_tells_no_display(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    monkeypatch.setattr(mod.subprocess, "Popen", FakePopen(monitor.log, number=b""))
    monkeypatch.setattr(mod, "XWAYLAND_WAIT", 0.05)
    assert monitor.start_x_session(XFCE) is False
    assert monitor.log[1:] == [("terminate", "Xwayland")] and monitor.xwayland is None


def test_start_x_session_without_xwayland(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    before = len(os.listdir("/proc/self/fd"))

    def missing(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])
    monkeypatch.setattr(mod.subprocess, "Popen", missing)
    assert monitor.start_x_session(XFCE) is False
    # The pipe for -displayfd is closed again
    assert len(os.listdir("/proc/self/fd")) == before


@pytest.mark.parametrize("writes, number", [
    ([b"7\n"], 7),
    ([b"1", b"2\n"], 12),       # in pieces
    ([b"x\n"], None),
    ([], None),                 # Xwayland ended without a word
])
def test_read_display(mod, writes, number):
    read_end, write_end = os.pipe()
    for data in writes:
        os.write(write_end, data)
    os.close(write_end)
    assert mod.read_display(read_end, 1.0) == number
    with pytest.raises(OSError):
        os.fstat(read_end)


def test_read_display_gives_up_in_time(mod):
    read_end, write_end = os.pipe()
    os.write(write_end, b"7")
    assert mod.read_display(read_end, 0.05) is None
    os.close(write_end)


def test_read_display_with_no_time_left(mod, monkeypatch):
    read_end, write_end = os.pipe()
    os.write(write_end, b"7")
    clock = iter([0.0, 0.0, 5.0])
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(clock))
    assert mod.read_display(read_end, 1.0) is None
    os.close(write_end)


def test_watch_x_session_tells_when_it_ended(session):
    process = types.SimpleNamespace(wait=lambda: 0)
    session.watch_x_session(process)
    assert session.events.get_nowait() == {"method": "session-ended", "process": process}


def test_session_ended_shows_the_desktop(monitor):
    monitor.output = "DP-1"
    monitor.x_session = process = object()
    monitor.shown = ("desktop", "xfce")
    monitor.stop_monitor = lambda: monitor.log.append("stop")
    monitor.session_ended(process)
    assert monitor.log == ["stop", "desktop"] and monitor.shown == ("desktop", "phosh")


def test_session_ended_of_an_old_session_or_without_the_monitor(monitor):
    monitor.stop_monitor = lambda: monitor.log.append("stop")
    monitor.output = "DP-1"
    monitor.x_session = object()
    monitor.session_ended(object())
    monitor.output = None
    monitor.session_ended(monitor.x_session)
    assert monitor.log == []


class MonitorSchema:
    def __init__(self, keys):
        self.keys = keys

    def has_key(self, key):
        return key in self.keys


def test_watch_setup_follows_the_monitor_s_keys(session, mod, fake_bin, monkeypatch):
    fake_bin.stub("gsettings", """
echo "monitor-mode: 'mirror'"
echo "bar-position: 'bottom'"
echo "monitor-session: 'xfce'"
""")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    monkeypatch.setattr(mod, "Gio", fakes.Proxy(mod.Gio, SettingsSchemaSource=types.SimpleNamespace(
        get_default=lambda: types.SimpleNamespace(lookup=lambda s, r: MonitorSchema({"monitor-mode"})))))
    session.watch_setup()
    assert fake_bin.calls("gsettings") == [["monitor", "org.plinius.desktop"]]
    # The bar's edge is watch_bar_position's
    assert [session.events.get_nowait() for _ in range(2)] == [{"method": "setup-changed"}] * 2
    assert session.events.empty() and session.setup_process.returncode == 0


@pytest.mark.parametrize("source", [
    None,
    types.SimpleNamespace(lookup=lambda s, r: None),
    # An older pocketarch-desktop's schema, without the monitor's keys
    types.SimpleNamespace(lookup=lambda s, r: MonitorSchema({"bar-position"})),
])
def test_watch_setup_without_the_keys(session, mod, fake_bin, monkeypatch, source):
    fake_bin.stub("gsettings")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    monkeypatch.setattr(mod, "Gio", fakes.Proxy(mod.Gio, SettingsSchemaSource=types.SimpleNamespace(
        get_default=lambda: source)))
    session.watch_setup()
    assert fake_bin.calls("gsettings") == [] and session.events.empty()


def test_follow_setup_shows_a_new_setting_at_once(monitor, mod, monkeypatch):
    monitor.output = "DP-1"
    monitor.shown = ("desktop", "phosh")
    monkeypatch.setattr(mod.common, "monitor_setup", lambda: ("mirror", "phosh"))
    monitor.stop_monitor = lambda: monitor.log.append("stop")
    monitor.start_monitor = lambda: monitor.log.append("start")
    monkeypatch.setattr(mod.common, "outputs", lambda: ULTRA)
    monitor.follow_setup()
    assert monitor.log == ["stop", "start"]


@pytest.mark.parametrize("output, shown", [
    (None, ("desktop", "phosh")),       # no monitor: it gets the setting when it comes
    ("DP-1", ("desktop", "phosh")),     # unchanged (another key changed)
])
def test_follow_setup_leaves_it(monitor, mod, monkeypatch, output, shown):
    monitor.output, monitor.shown = output, shown
    monkeypatch.setattr(mod.common, "outputs", lambda: ULTRA)
    monitor.stop_monitor = lambda: pytest.fail("nothing to change")
    monitor.follow_setup()


def test_stop_monitor_ends_the_x_session_whole(session, mod, monkeypatch):
    log = []
    session.mode = "monitor"
    session.x_session = Process(log, "session")
    session.x_session.pid = 4242
    session.xwayland = Process(log, "Xwayland")
    session.mirror = Process(log, "wl-mirror", running=False)
    session.fullscreen = Process(log, "fullscreen")
    killed = []
    monkeypatch.setattr(mod.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: log.append("menus"))
    session.stop_monitor()
    assert killed == [(4242, mod.signal.SIGTERM)]
    assert log == ["menus", ("terminate", "fullscreen"), ("terminate", "session"),
                   ("terminate", "Xwayland")]
    assert session.x_session is session.xwayland is session.mirror is session.fullscreen is None


def test_stop_monitor_when_the_session_group_is_gone(session, mod, monkeypatch):
    log = []
    session.x_session = Process(log, "session")
    session.x_session.pid = 4242

    def gone(pid, sig):
        raise ProcessLookupError(pid)
    monkeypatch.setattr(mod.os, "killpg", gone)
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: None)
    session.stop_monitor()
    assert log == [("terminate", "session")]


def test_stop_monitor_leaves_an_ended_session_s_group(session, mod, monkeypatch):
    session.x_session = Process([], "session", running=False)
    monkeypatch.setattr(mod.os, "killpg", lambda pid, sig: pytest.fail("ended already"))
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: None)
    session.stop_monitor()
    assert session.x_session is None


def test_end_desktop_takes_bar_menus_and_files_away(session, mod, monkeypatch):
    log = []
    session.mode = "monitor"
    session.output = "DP-1"
    session.waybar = Process(log, "waybar", hangs=True)
    session.apps_menu = Process(log, "apps")
    session.notifications = Process(log, "notifications", running=False)
    session.monitor_process = Process(log, "gsettings")
    os.makedirs(mod.common.SCREEN_DIR)
    for name in ("monitor", "waybar-monitor.jsonc", "output", "waybar.jsonc"):
        open(os.path.join(mod.common.SCREEN_DIR, name), "w").close()
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: log.append("menus"))
    session.shown = ("desktop", "phosh")
    session.end_desktop()
    assert log == ["menus", ("terminate", "waybar"), ("terminate", "apps"), ("terminate", "gsettings"),
                   ("kill", "waybar")]
    assert session.output is None and session.waybar is None and session.monitor_process is None
    assert session.shown is None
    # The virtual screen's files belong to VNC or the TV
    assert sorted(os.listdir(mod.common.SCREEN_DIR)) == ["output", "waybar.jsonc"]


def test_end_desktop_without_anything_running(session, mod, monkeypatch):
    session.mode = "monitor"
    monkeypatch.setattr(mod.common, "close_all_menus", lambda: None)
    session.end_desktop()
    assert session.output is None


def test_bar_config_of_each_screen(session, mod):
    assert session.bar_config() == os.path.join(mod.common.SCREEN_DIR, "waybar.jsonc")
    session.mode = "monitor"
    assert session.bar_config() == os.path.join(mod.common.SCREEN_DIR, "waybar-monitor.jsonc")


@pytest.mark.parametrize("mode, threads", [
    ("monitor", ["watch_bar_position"]),
    ("vnc", ["watch_bar_position", "keep_layout"]),
])
def test_start_desktop_rescales_only_a_virtual_screen(session, mod, monkeypatch, mode, threads):
    """A monitor has its own modes; the viewer's resizing only happens on the virtual screen."""
    session.mode = mode
    started = []
    monkeypatch.setattr(mod.subprocess, "Popen", lambda cmd: cmd[0])
    session.start_bar = lambda: None
    monkeypatch.setattr(mod.threading, "Thread", lambda target, daemon: types.SimpleNamespace(
        start=lambda: started.append(target.__name__)))
    session.start_desktop()
    assert started == threads and session.notifications == mod.NOTIFICATIONS


def test_watch_monitors_follows_phosh_s_display_config(session, mod, fake_bin, monkeypatch):
    fake_bin.stub("gdbus", """
echo "/org/gnome/Mutter/DisplayConfig: org.gnome.Mutter.DisplayConfig.MonitorsChanged ()"
echo "/org/gnome/Mutter/DisplayConfig: org.freedesktop.DBus.Properties.PropertiesChanged ('x', {}, [])"
echo "/org/gnome/Mutter/DisplayConfig: org.gnome.Mutter.DisplayConfig.MonitorsChanged ()"
""")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    session.watch_monitors()
    assert fake_bin.calls("gdbus") == [["monitor", "--session", "--dest", "org.gnome.Mutter.DisplayConfig",
                                        "--object-path", "/org/gnome/Mutter/DisplayConfig"]]
    assert [session.events.get_nowait() for _ in range(2)] == [{"method": "monitors-changed"}] * 2
    assert session.events.empty() and session.monitors_process.returncode == 0


def test_run_monitor_follows_the_monitors_until_stopped(session, mod, monkeypatch):
    session.mode = "monitor"
    log = []
    session.watch_monitors = lambda: log.append("watch")
    session.watch_setup = lambda: log.append("watch")
    session.follow_monitor = lambda: log.append("follow")
    session.follow_setup = lambda: log.append("setup")
    session.session_ended = lambda process: log.append(("ended", process))
    session.move_bar = lambda: log.append("move")
    for event in ("bar-moved", "monitors-changed", "setup-changed", "something-else"):
        session.events.put({"method": event})
    session.events.put({"method": "session-ended", "process": "xfce"})
    session.events.put({"method": "stop"})
    monkeypatch.setattr(mod.signal, "signal", lambda *a: None)
    assert session.run() == 0
    # The monitor that was there before it started first, then the events in their order
    assert [entry for entry in log if entry != "watch"] == ["follow", "move", "follow", "setup",
                                                            ("ended", "xfce")]


def test_stop_of_the_monitor_session_leaves_the_virtual_screen_alone(session, mod, monkeypatch):
    log = []
    session.mode = "monitor"
    session.monitors_process = Process(log, "gdbus")
    session.end_desktop = lambda: log.append("end")
    session.virtual_call = lambda *a: pytest.fail("no virtual screen of its own")
    session.unnotify = lambda: pytest.fail("nobody to tell")
    session.stop()
    assert session.stopping.is_set() and log == [("terminate", "gdbus"), "end"]


def test_stop_of_the_monitor_session_after_gdbus_ended(session, mod, monkeypatch):
    log = []
    session.mode = "monitor"
    session.monitors_process = Process(log, "gdbus", running=False)
    session.setup_process = Process(log, "gsettings")
    session.end_desktop = lambda: log.append("end")
    session.stop()
    assert log == [("terminate", "gsettings"), "end"]
