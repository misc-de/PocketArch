# desk_common.py of plinius-desktop: settings file, the virtual screen, sound through the tunnel,
# wlr-randr parsing, closing the menus. Programs come from stubs, files live in tmp_path.

import os
import subprocess
import types

import pytest
from gi.repository import Gio, GLib

import desktop_fakes as fakes
from desk_fake_gtk3 import spawn_marked
from conftest import PKG, load_script

DESK = PKG / "pocketarch-desktop"


@pytest.fixture(scope="module")
def common():
    # Imported under its real name: the session and the menus "import desk_common"
    return load_script(DESK / "desk_common.py", "desk_common")


@pytest.fixture
def desk(common, tmp_path, monkeypatch, fake_bin):
    """desk_common with every path in tmp_path and only stub programs in PATH."""
    runtime = tmp_path / "run"
    runtime.mkdir()
    conf = tmp_path / "config" / "plinius-desktop"
    monkeypatch.setattr(common, "DIR", str(conf))
    monkeypatch.setattr(common, "SETTINGS", str(conf / "settings.ini"))
    monkeypatch.setattr(common, "RUNTIME_DIR", str(runtime / "plinius-desktop"))
    monkeypatch.setattr(common, "CTL_SOCKET", str(runtime / "plinius-desktop" / "wayvnc.sock"))
    monkeypatch.setattr(common, "OUTPUT_FILE", str(runtime / "plinius-desktop" / "output"))
    monkeypatch.setattr(common, "MONITOR_FILE", str(runtime / "plinius-desktop" / "monitor"))
    monkeypatch.setattr(common, "CLIENT_FILE", str(runtime / "plinius-desktop" / "client"))
    (runtime / "plinius-desktop").mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    common.fake_bin = fake_bin
    common.runtime = runtime
    return common


# ----- settings.ini -----

def test_load_gives_defaults_and_the_phone_keyboard(desk, monkeypatch):
    monkeypatch.setattr(desk, "system_keyboard", lambda: "de-nodeadkeys")
    assert desk.load() == {"resolution": "1920x1080", "scale": "1.5", "sound": "phone",
                           "keyboard": "de-nodeadkeys"}


def test_save_and_load_round_trip(desk, monkeypatch):
    monkeypatch.setattr(desk, "system_keyboard", lambda: pytest.fail("keyboard is stored"))
    values = {"resolution": "2560x1440", "scale": "2", "sound": "desktop", "keyboard": "fr"}
    desk.save(values)
    assert os.path.isfile(desk.SETTINGS)
    assert desk.load() == values


def test_load_keeps_defaults_for_missing_keys(desk, monkeypatch):
    os.makedirs(desk.DIR)
    with open(desk.SETTINGS, "w") as f:
        f.write("[desktop]\nscale = 1.25\nkeyboard = ch\n")
    values = desk.load()
    assert values["scale"] == "1.25" and values["resolution"] == "1920x1080"
    assert values["keyboard"] == "ch"


def test_load_ignores_other_sections(desk, monkeypatch):
    monkeypatch.setattr(desk, "system_keyboard", lambda: "us")
    os.makedirs(desk.DIR)
    with open(desk.SETTINGS, "w") as f:
        f.write("[other]\nscale = 3\n")
    assert desk.load()["scale"] == "1.5"


class FakeSettings:
    values = {}

    def __init__(self, schema):
        self.schema = schema

    @classmethod
    def new(cls, schema):
        if schema not in cls.values:
            raise RuntimeError("no schema")
        return cls(schema)

    def get_value(self, key):
        return self.values[self.schema][key]

    def get_string(self, key):
        return self.values[self.schema][key]


def test_system_keyboard_takes_the_first_xkb_layout(desk, monkeypatch):
    FakeSettings.values = {"org.gnome.desktop.input-sources": {"sources": GLib.Variant(
        "a(ss)", [("ibus", "anthy"), ("xkb", "de+nodeadkeys"), ("xkb", "us")])}}
    monkeypatch.setattr(Gio, "Settings", FakeSettings)
    assert desk.system_keyboard() == "de-nodeadkeys"


@pytest.mark.parametrize("values", [
    {"org.gnome.desktop.input-sources": {"sources": GLib.Variant("a(ss)", [])}},
    {},  # Settings.new fails
])
def test_system_keyboard_falls_back_to_us(desk, monkeypatch, values):
    FakeSettings.values = values
    monkeypatch.setattr(Gio, "Settings", FakeSettings)
    assert desk.system_keyboard() == "us"


class FakeSchemaSource:
    known = True

    @classmethod
    def get_default(cls):
        return cls()

    def lookup(self, schema, recursive):
        return object() if self.known else None


@pytest.mark.parametrize("known, stored, expected", [
    (True, "bottom", "bottom"), (True, "top", "top"), (True, "left", "top"),
    (False, "bottom", "top")])
def test_bar_position(desk, monkeypatch, known, stored, expected):
    FakeSchemaSource.known = known
    FakeSettings.values = {"org.plinius.desktop": {"bar-position": stored}}
    monkeypatch.setattr(Gio, "SettingsSchemaSource", FakeSchemaSource)
    monkeypatch.setattr(Gio, "Settings", FakeSettings)
    assert desk.bar_position() == expected


@pytest.mark.parametrize("named, expected", [
    ("bottom", "bottom"), ("top", "top"), ("left", "top"), ("", "top")])
def test_bar_position_of_a_session_with_a_bar_of_its_own(desk, monkeypatch, named, expected):
    """labwc's bar stays at the bottom, wherever the bar of the phone's desktop is."""
    FakeSchemaSource.known = True
    FakeSettings.values = {"org.plinius.desktop": {"bar-position": "top"}}
    monkeypatch.setattr(Gio, "SettingsSchemaSource", FakeSchemaSource)
    monkeypatch.setattr(Gio, "Settings", FakeSettings)
    monkeypatch.setenv("PLINIUS_DESKTOP_BAR", named)
    assert desk.bar_position() == expected


def test_anchor_to_bar_uses_the_bars_edge(desk, monkeypatch):
    shell = fakes.namespace("GtkLayerShell")
    shell.calls = []
    shell.set_anchor = staticmethod(lambda w, e, on: shell.calls.append(("anchor", e, on)))
    shell.set_margin = staticmethod(lambda w, e, m: shell.calls.append(("margin", e, m)))
    import gi.repository
    monkeypatch.setattr(gi.repository, "GtkLayerShell", shell, raising=False)
    monkeypatch.setattr(desk, "bar_position", lambda: "bottom")
    desk.anchor_to_bar("window", shell.Edge.LEFT)
    assert shell.calls == [("anchor", shell.Edge.LEFT, True), ("anchor", shell.Edge.BOTTOM, True),
                           ("margin", shell.Edge.LEFT, 8), ("margin", shell.Edge.BOTTOM, 6)]


# ----- virtual screen -----

def test_virtual_output(desk):
    assert desk.virtual_output() is None
    with open(desk.OUTPUT_FILE, "w") as f:
        f.write("")
    assert desk.virtual_output() is None
    with open(desk.OUTPUT_FILE, "w") as f:
        f.write("HEADLESS-1\n")
    assert desk.virtual_output() == "HEADLESS-1"


def test_set_resolution_only_with_a_virtual_screen(desk):
    desk.fake_bin.stub("wlr-randr")
    desk.set_resolution("1280x720")
    assert desk.fake_bin.calls("wlr-randr") == []
    with open(desk.OUTPUT_FILE, "w") as f:
        f.write("HEADLESS-2")
    desk.set_resolution("1280x720")
    assert desk.fake_bin.calls("wlr-randr") == [["--output", "HEADLESS-2", "--custom-mode",
                                                 "1280x720"]]


WLR_RANDR = """\
HWCOMPOSER-1 "Unknown Unknown (HWCOMPOSER-1)"
  Physical size: 68x151 mm
  Enabled: yes
  Modes:
    1080x2400 px, 60.000000 Hz (preferred)
  Position: 0,0
  Transform: 90
  Scale: 2.000000
HEADLESS-1 "Headless output 1"
  Enabled: yes
  Modes:
    3840x2160 px (current)
    1920x1080 px, 60.000000 Hz
  Position: 1100,0
  Transform: normal
  Scale: 1.500000
HEADLESS-2 "Headless output 2"
  Enabled: no
DSI-1 "QCM 0x0001 0x00000001 (DSI-1)"
  Enabled: yes
  Modes:
    1220x2712 px, 144.000000 Hz (preferred, current)
    1220x2712 px, 120.000000 Hz
  Position: 0,0
  Scale: 2.398438
DP-1 "Acme Inc. Q27 (DP-1)"
  Make: Acme Inc.
  Model: Q27
  Serial: 0001
  Physical size: 550x310 mm
  Enabled: yes
  Modes:
    2560x1440 px, 59.951000 Hz (preferred)
    1920x1080 px, 60.000000 Hz (current)
    1920x1080 px, 60.000000 Hz
    1920x1080 px, 59.939999 Hz
    1280x720 px, 60.000000 Hz (currently unused)
  Position: 1131,0
  Scale: 1.000000
"""


NO_NAME = {"make": "", "model": "", "size": None}


def test_outputs_parses_wlr_randr(desk):
    desk.fake_bin.stub("wlr-randr", f"cat <<'EOF'\n{WLR_RANDR}EOF")
    out = desk.outputs()
    assert out["HWCOMPOSER-1"] == dict(NO_NAME, enabled=True, position="0,0", mode=None, scale=2.0,
                                       transform="90", rate=None, size="68x151",
                                       modes={"1080x2400@60.000": "1080x2400@60.000000Hz"})
    # A virtual screen's own mode has no refresh rate: none to choose
    assert out["HEADLESS-1"] == dict(NO_NAME, enabled=True, position="1100,0", mode="3840x2160",
                                     scale=1.5, transform="normal", rate=None,
                                     modes={"1920x1080@60.000": "1920x1080@60.000000Hz"})
    assert out["HEADLESS-2"] == dict(NO_NAME, enabled=False, position=None, mode=None, scale=None,
                                     transform="normal", rate=None, modes={})
    # The current mode among other flags, a monitor's current mode not its preferred one; no
    # Transform line: not turned
    assert out["DSI-1"] == dict(NO_NAME, enabled=True, position="0,0", mode="1220x2712",
                                scale=2.398438, transform="normal", rate="1220x2712@144.000",
                                modes={"1220x2712@144.000": "1220x2712@144.000000Hz",
                                       "1220x2712@120.000": "1220x2712@120.000000Hz"})
    # Each mode as GNOME Settings writes it, with the text wlr-randr takes
    assert out["DP-1"] == {"enabled": True, "position": "1131,0", "mode": "1920x1080", "scale": 1.0,
                           "transform": "normal", "rate": "1920x1080@60.000", "make": "Acme Inc.",
                           "model": "Q27", "size": "550x310",
                           "modes": {"2560x1440@59.951": "2560x1440@59.951000Hz",
                                     "1920x1080@60.000": "1920x1080@60.000000Hz",
                                     "1920x1080@59.940": "1920x1080@59.939999Hz",
                                     "1280x720@60.000": "1280x720@60.000000Hz"}}


def test_outputs_without_wlr_randr_output(desk):
    desk.fake_bin.stub("wlr-randr", "exit 1")
    assert desk.outputs() == {}


# ----- the resolution kept per type of monitor -----

@pytest.mark.parametrize("make, model, kind", [
    ("Acme Inc.", "Q27", "Acme Inc. Q27"), ("", "Q27", "Q27"), ("Acme Inc.", "", "Acme Inc."),
    ("", "", "unknown")])
def test_monitor_type(desk, make, model, kind):
    assert desk.monitor_type({"make": make, "model": model}) == kind


class KeptModes:
    """org.plinius.desktop with monitor-resolutions, or without it (an older schema, none at all)."""

    def __init__(self, kept, there="key"):
        self.kept, self.there, self.synced = GLib.Variant("a{ss}", kept), there, 0
        source = types.SimpleNamespace(lookup=lambda schema, recursive: self if there != "source" else None)
        self.gio = fakes.Proxy(Gio, SettingsSchemaSource=types.SimpleNamespace(
            get_default=lambda: source if there != "nothing" else None),
            Settings=types.SimpleNamespace(new=lambda schema: self, sync=self.sync))

    def has_key(self, key):
        return self.there == "key" and key == "monitor-resolutions"

    def get_value(self, key):
        return self.kept

    def set_value(self, key, value):
        self.kept = value

    def sync(self):
        self.synced += 1


@pytest.fixture
def kept(monkeypatch):
    def use(*args):
        settings = KeptModes(*args)
        monkeypatch.setattr("gi.repository.Gio", settings.gio)
        return settings
    return use


def test_monitor_resolution_is_the_one_kept_for_the_type(desk, kept):
    kept({"Acme Inc. Q27": "1920x1080@60.000", "unknown": "1280x720@60.000"})
    assert desk.monitor_resolution("Acme Inc. Q27") == "1920x1080@60.000"
    assert desk.monitor_resolution("Other") is None


def test_forget_resolution_keeps_the_other_monitors(desk, kept):
    settings = kept({"Acme Inc. Q27": "1920x1080@60.000", "unknown": "1280x720@60.000"})
    desk.forget_resolution("Other")
    assert settings.synced == 0 and len(settings.kept.unpack()) == 2
    desk.forget_resolution("Acme Inc. Q27")
    assert settings.kept.unpack() == {"unknown": "1280x720@60.000"} and settings.synced == 1


@pytest.mark.parametrize("there", ["schema", "source", "nothing"])
def test_no_resolution_without_the_key(desk, kept, there):
    settings = kept({"Acme Inc. Q27": "1920x1080@60.000"}, there)
    assert desk.monitor_resolution("Acme Inc. Q27") is None
    desk.forget_resolution("Acme Inc. Q27")
    assert settings.synced == 0


@pytest.mark.parametrize("size, mode, scale", [
    ("550x310", "2560x1440@59.951", 1.0),   # 118 dpi
    ("600x340", "3840x2160@60.000", 1.0),   # 161 dpi
    ("550x310", "3840x2160@60.000", 1.0),   # 177 dpi
    ("530x300", "3840x2160@60.000", 2.0),   # 183 dpi
    ("530x300", "1920x1080@60.000", 1.0),
    ("310x170", "3840x2160@60.000", 2.0),   # a portable one, 323 dpi
    ("310x170", "2560x1440@60.000", 2.0),
    ("150x80", "1920x1080@60.000", 2.0),    # never so large that nothing fits
    ("100x60", "1280x720@60.000", 1.25),
    ("60x30", "800x480@60.000", 1.0),
    ("160x90", "3840x2160@60.000", 1.0),    # the shape of a TV, not its size
    ("0x0", "3840x2160@60.000", 1.0),
    (None, "3840x2160@60.000", 1.0),
    ("unknown", "3840x2160@60.000", 1.0),
])
def test_monitor_scale_as_phoc_s(desk, size, mode, scale):
    assert desk.monitor_scale(size, mode) == scale


class FakeMonitor:
    def __init__(self, mm, x=0, y=0):
        self.mm, self.x, self.y = mm, x, y

    def get_width_mm(self):
        return self.mm

    def get_geometry(self):
        return types.SimpleNamespace(x=self.x, y=self.y)


class FakeDisplay:
    def __init__(self, *mms):
        self.monitors = [FakeMonitor(*m) if isinstance(m, tuple) else FakeMonitor(m) for m in mms]

    def get_n_monitors(self):
        return len(self.monitors)

    def get_monitor(self, i):
        return self.monitors[i]


def test_virtual_monitor_is_the_one_without_a_size(desk):
    display = FakeDisplay(68, 0)
    assert desk.virtual_monitor(display) is display.monitors[1]
    assert desk.virtual_monitor(FakeDisplay(68)) is None


# ----- viewer and sound -----

@pytest.mark.parametrize("address, plain", [
    ("::ffff:10.15.19.111", "10.15.19.111"), ("192.168.1.2", "192.168.1.2"),
    ("fe80::1", "fe80::1"), (None, None), ("", "")])
def test_plain_address(desk, address, plain):
    assert desk.plain_address(address) == plain


TCP_HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def tcp_row(local, remote, state, inode):
    return f"   0: {local} {remote} {state} 00000000:00000000 00:00000000 00000000  1000        0 {inode} 1\n"


def fake_proc(tmp_path, tcp="", tcp6="", procs=()):
    """A /proc with net/tcp, net/tcp6 and processes (pid, {fd: link}, environ, starttime)."""
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "tcp").write_text(TCP_HEAD + tcp)
    if tcp6 is not None:
        (proc / "net" / "tcp6").write_text(TCP_HEAD + tcp6)
    (proc / "self").mkdir()
    for pid, fds, environ, started in procs:
        (proc / pid / "fd").mkdir(parents=True)
        for fd, link in fds.items():
            os.symlink(link, proc / pid / "fd" / fd)
        if environ is not None:
            (proc / pid / "environ").write_bytes(b"\0".join(environ) + b"\0")
        if started is not None:
            (proc / pid / "stat").write_text(f"{pid} (python 3) S" + " 0" * 16 + f" {started} 0\n")
    return str(proc)


# The relay's end of a connection 127.0.0.1:35084 -> 127.0.0.1:5900 (0x170C), inode 4242, and
# wayvnc's end of it, which is not a relay
RELAY = tcp_row("0100007F:890C", "0100007F:170C", "01", 4242)
WAYVNC_END = tcp_row("0100007F:170C", "0100007F:890C", "01", 4243)


@pytest.mark.parametrize("address", ["127.0.0.1", "::ffff:127.0.0.1", "::1"])
def test_viewer_address_through_ssh_is_the_computer_of_the_login(desk, tmp_path, address):
    proc = fake_proc(tmp_path, tcp=RELAY + WAYVNC_END, procs=[
        ("300", {"0": "/dev/null", "3": "socket:[4242]"},
         [b"HOME=/home/user", b"SSH_CONNECTION=::ffff:192.0.2.24 51000 192.0.2.82 22"], 5),
        ("301", {"11": "socket:[4243]"}, [b"HOME=/home/user"], 6)])
    assert desk.viewer_address(address, proc=proc) == "192.0.2.24"


def test_viewer_address_takes_the_newest_relay(desk, tmp_path):
    proc = fake_proc(tmp_path, tcp6=tcp_row("0000000000000000FFFF00000100007F:890C",
                                            "0000000000000000FFFF00000100007F:170C", "01", 7)
                     + tcp_row("0000000000000000FFFF00000100007F:890D",
                               "0000000000000000FFFF00000100007F:170C", "01", 8), procs=[
        ("400", {"3": "socket:[7]"}, [b"SSH_CONNECTION=192.0.2.5 1 192.0.2.82 22"], 900),
        ("40", {"3": "socket:[8]"}, [b"SSH_CONNECTION=192.0.2.6 1 192.0.2.82 22"], 1200)])
    assert desk.viewer_address("127.0.0.1", proc=proc) == "192.0.2.6"


def test_viewer_address_of_a_viewer_on_the_network_stays(desk, tmp_path):
    # /proc is not even looked at
    assert desk.viewer_address("::ffff:192.0.2.9", proc=str(tmp_path / "none")) == "192.0.2.9"
    assert desk.viewer_address(None, proc=str(tmp_path / "none")) is None


@pytest.mark.parametrize("tcp, procs", [
    # no relay connected: closed connection (06), another port, a row cut short
    (tcp_row("0100007F:890C", "0100007F:170C", "06", 4242)
     + tcp_row("0100007F:890C", "0100007F:0016", "01", 4242) + "   1: 0100007F:890C\n", [
        ("300", {"3": "socket:[4242]"}, [b"SSH_CONNECTION=192.0.2.24 1 192.0.2.82 22"], 5)]),
    # the relay not from an SSH login, an environ not readable, fds not readable
    (RELAY, [("300", {"3": "socket:[4242]"}, [b"HOME=/home/user"], 5),
             ("301", {"3": "socket:[4242]"}, None, 5)]),
])
def test_viewer_address_without_a_relay_stays_loopback(desk, tmp_path, tcp, procs):
    proc = fake_proc(tmp_path, tcp=tcp, tcp6=None, procs=procs)
    assert desk.viewer_address("127.0.0.1", proc=proc) == "127.0.0.1"


def test_viewer_address_skips_what_it_cannot_read(desk, tmp_path, monkeypatch):
    proc = fake_proc(tmp_path, tcp=RELAY, procs=[
        ("300", {"3": "socket:[4242]"}, [b"SSH_CONNECTION=192.0.2.24 1 192.0.2.82 22"], None),
        ("301", {"3": "socket:[9]"}, [], 1)])
    real_listdir, real_readlink = os.listdir, os.readlink

    def listdir(path):
        if str(path).endswith("/301/fd"):
            raise PermissionError(path)
        return real_listdir(path)

    def readlink(path):
        if str(path).endswith("/300/fd/0"):
            raise PermissionError(path)
        return real_readlink(path)
    os.symlink("/dev/null", tmp_path / "proc" / "300" / "fd" / "0")
    monkeypatch.setattr(desk.os, "listdir", listdir)
    monkeypatch.setattr(desk.os, "readlink", readlink)
    # Process 300 without a stat counts as started at 0, and is still the relay
    assert desk.viewer_address("127.0.0.1", proc=proc) == "192.0.2.24"


def test_client_address_of_a_relayed_viewer(desk, monkeypatch):
    seen = []
    monkeypatch.setattr(desk, "viewer_address", lambda a: seen.append(a) or "192.0.2.24")
    desk.fake_bin.stub("wayvncctl", "echo '[{\"id\": 1, \"address\": \"::ffff:127.0.0.1\"}]'")
    assert desk.client_address() == "192.0.2.24"
    assert seen == ["::ffff:127.0.0.1"]


@pytest.mark.parametrize("reply, address", [
    ('[{"id": 1, "address": "::ffff:10.0.0.7"}, {"address": "10.0.0.8"}]', "10.0.0.7"),
    ("[]", None),
    ("Failed to connect", None),
])
def test_client_address(desk, reply, address):
    desk.fake_bin.stub("wayvncctl", f"echo '{reply}'")
    assert desk.client_address() == address
    assert desk.fake_bin.calls("wayvncctl") == [["-S", desk.CTL_SOCKET, "-j", "client-list"]]


def pactl_stub(desk, sinks="0\thal_output\tmodule\n", inputs="", modules=""):
    desk.fake_bin.stub("pactl", f"""
case "$*" in
"list sinks short") printf '{sinks}' ;;
"list sink-inputs short") printf '{inputs}' ;;
"list modules short") printf '{modules}' ;;
esac
exit 0""")


def pactl_calls(desk):
    return [c for c in desk.fake_bin.calls("pactl") if c[0] != "list"]


def test_sound_to_the_phone_moves_every_stream(desk):
    pactl_stub(desk, inputs="12\t0\t3\tPipeWire\n15\t0\t4\tPipeWire\n")
    assert desk.set_sound("phone") is True
    assert pactl_calls(desk) == [["set-default-sink", "hal_output"],
                                 ["move-sink-input", "12", "hal_output"],
                                 ["move-sink-input", "15", "hal_output"]]


def test_sound_to_the_desktop_opens_a_tunnel_to_the_viewer(desk):
    pactl_stub(desk, inputs="7\t0\t3\tPipeWire\n")
    desk.fake_bin.stub("wayvncctl", """echo '[{"address": "::ffff:192.168.5.20"}]'""")
    assert desk.set_sound("desktop") is True
    assert pactl_calls(desk) == [
        ["load-module", "module-tunnel-sink", "server=tcp:192.168.5.20:4713",
         "sink_name=plinius_desktop", "sink_properties=device.description=Desktop"],
        ["set-default-sink", "plinius_desktop"],
        ["move-sink-input", "7", "plinius_desktop"]]


def test_sound_to_the_desktop_reuses_the_tunnel(desk):
    pactl_stub(desk, sinks="0\thal_output\n5\tplinius_desktop\n")
    desk.fake_bin.stub("wayvncctl", "exit 1")
    assert desk.set_sound("desktop") is True
    assert desk.fake_bin.calls("wayvncctl") == []
    assert pactl_calls(desk) == [["set-default-sink", "plinius_desktop"]]


def test_sound_to_the_desktop_without_a_viewer_changes_nothing(desk):
    pactl_stub(desk)
    desk.fake_bin.stub("wayvncctl", "echo '[]'")
    assert desk.set_sound("desktop") is False
    assert pactl_calls(desk) == []


def test_sound_to_the_desktop_on_a_tv_goes_to_the_tv_sink(desk):
    """No VNC viewer, but the desktop is on a TV: the TV's sink, the phone stays silent."""
    pactl_stub(desk, sinks="0\thal_output\n8\tplinius_tv\n", inputs="4\t0\t3\tPipeWire\n")
    desk.fake_bin.stub("wayvncctl", "echo '[]'")
    assert desk.set_sound("desktop") is True
    assert pactl_calls(desk) == [["set-default-sink", "plinius_tv"],
                                 ["move-sink-input", "4", "plinius_tv"]]


def test_the_tv_sink_is_made_once(desk):
    pactl_stub(desk)
    desk.make_tv_sink()
    assert pactl_calls(desk) == [["load-module", "module-null-sink", "sink_name=plinius_tv",
                                  "sink_properties=device.description=TV"]]
    pactl_stub(desk, sinks="0\thal_output\n8\tplinius_tv\n")
    desk.make_tv_sink()
    assert pactl_calls(desk) == [["load-module", "module-null-sink", "sink_name=plinius_tv",
                                  "sink_properties=device.description=TV"]]


def test_drop_tv_sink_unloads_only_ours(desk):
    pactl_stub(desk, modules=(
        "4\tmodule-null-sink\tsink_name=plinius_tv sink_properties=device.description=TV\n"
        "6\tmodule-null-sink\tsink_name=plinius_tv_other\n"
        "7\tmodule-tunnel-sink\tsink_name=plinius_tv\n"
        "9\tmodule-x\n"))
    desk.drop_tv_sink()
    assert pactl_calls(desk) == [["set-default-sink", "hal_output"], ["unload-module", "4"]]


def test_sound_to_a_tv_that_joins_the_vnc_desktop(desk):
    """The TV mirrors the desktop over VNC: its sink, made first, gets the sound, also the
    streams that play already."""
    pactl_stub(desk, inputs="4\t0\t3\tPipeWire\n")
    desk.sound_to_tv()
    assert pactl_calls(desk) == [["load-module", "module-null-sink", "sink_name=plinius_tv",
                                  "sink_properties=device.description=TV"],
                                 ["set-default-sink", "plinius_tv"],
                                 ["move-sink-input", "4", "plinius_tv"]]


def test_drop_tv_sink_gives_the_sound_back_to_the_vnc_viewer(desk):
    pactl_stub(desk, sinks="0\thal_output\n7\tplinius_desktop\n8\tplinius_tv\n",
               modules="4\tmodule-null-sink\tsink_name=plinius_tv\n")
    desk.drop_tv_sink("desktop")
    assert pactl_calls(desk) == [["set-default-sink", "plinius_desktop"], ["unload-module", "4"]]


def test_drop_tv_sink_to_the_phone_once_the_viewer_s_output_is_gone(desk):
    """The VNC session ended first and took its tunnel: the phone, never the TV's sink that
    goes away."""
    pactl_stub(desk, sinks="0\thal_output\n8\tplinius_tv\n",
               modules="4\tmodule-null-sink\tsink_name=plinius_tv\n")
    desk.drop_tv_sink("desktop")
    assert pactl_calls(desk) == [["set-default-sink", "hal_output"], ["unload-module", "4"]]


def test_drop_desktop_sound_unloads_only_our_tunnel(desk):
    pactl_stub(desk, modules=(
        "3\tmodule-tunnel-sink\tserver=tcp:10.0.0.9:4713 sink_name=other\\n"
        "9\tmodule-tunnel-sink\tserver=tcp:10.0.0.7:4713 sink_name=plinius_desktop\\n"
        "11\tmodule-null-sink\tsink_name=plinius_desktop_x\\n"))
    desk.drop_desktop_sound()
    assert pactl_calls(desk) == [["set-default-sink", "hal_output"], ["unload-module", "9"]]


# ----- closing the menus -----

@pytest.fixture
def children():
    procs = []

    def spawn(*marker):
        # A process of our own whose command line carries the marker, like a menu would
        p = spawn_marked(*marker)
        procs.append(p)
        return p
    yield spawn
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()


def write_pid(desk, name, pid):
    with open(os.path.join(desk.runtime, name), "w") as f:
        f.write(f"{pid}\n")


def test_close_other_menus_ends_only_other_menus(desk, children):
    apps = children("desk-apps.py")
    settings = children("desk-settings.py")
    stranger = children("no-menu")
    write_pid(desk, "plinius-desk-apps.pid", apps.pid)
    write_pid(desk, "plinius-desk-settings.pid", settings.pid)
    # A stale pid file that now names an unrelated process must not end it
    write_pid(desk, "plinius-desk-network.pid", stranger.pid)
    with open(os.path.join(desk.runtime, "plinius-desk-battery.pid"), "w") as f:
        f.write("garbage")
    desk.close_other_menus("plinius-desk-settings.pid")
    assert apps.wait(timeout=10) == -15
    assert settings.poll() is None and stranger.poll() is None


def test_close_other_menus_only_hides_the_resident_app_menu(desk, children):
    resident = children("desk-apps.py", "--resident")
    write_pid(desk, desk.RESIDENT_APPS_PIDFILE, resident.pid)
    # Its own opening leaves it alone
    desk.close_other_menus("plinius-desk-apps.pid")
    assert resident.poll() is None
    # Another menu opening hides it: SIGUSR2, not the end
    desk.close_other_menus("plinius-desk-settings.pid")
    assert resident.wait(timeout=10) == -12


def test_close_other_menus_leaves_a_one_shot_app_menu_in_the_resident_file(desk, children):
    # A stale resident pid file naming a menu without --resident must not reach it
    apps = children("desk-apps.py")
    write_pid(desk, desk.RESIDENT_APPS_PIDFILE, apps.pid)
    desk.close_other_menus("plinius-desk-apps.pid")
    assert apps.poll() is None


# ----- the app button -----

def run_toggle(desk, env_extra=None):
    menu = desk.fake_bin.stub("desk-apps.py", "echo started")
    env = desk.fake_bin.env(isolated=True, XDG_RUNTIME_DIR=str(desk.runtime),
                            DESK_APPS=str(menu), **(env_extra or {}))
    return subprocess.run([str(DESK / "desk-apps-toggle")], env=env, capture_output=True,
                          text=True, timeout=30)


def test_toggle_signals_the_resident_menu(desk, children):
    resident = children("desk-apps.py", "--resident")
    write_pid(desk, desk.RESIDENT_APPS_PIDFILE, resident.pid)
    result = run_toggle(desk)
    assert result.returncode == 0 and result.stdout == ""
    assert resident.wait(timeout=10) == -10
    assert desk.fake_bin.calls("desk-apps.py") == []


@pytest.mark.parametrize("pidfile", [None, "garbage", "stranger", "gone"])
def test_toggle_starts_the_menu_without_a_resident(desk, children, pidfile):
    if pidfile == "stranger":
        stranger = children("no-menu")
        write_pid(desk, desk.RESIDENT_APPS_PIDFILE, stranger.pid)
    elif pidfile == "gone":
        gone = children("desk-apps.py", "--resident")
        gone.kill()
        gone.wait()
        write_pid(desk, desk.RESIDENT_APPS_PIDFILE, gone.pid)
    elif pidfile:
        with open(os.path.join(desk.runtime, desk.RESIDENT_APPS_PIDFILE), "w") as f:
            f.write(pidfile)
    result = run_toggle(desk)
    assert result.returncode == 0 and result.stdout == "started\n"
    assert desk.fake_bin.calls("desk-apps.py") == [[]]
    if pidfile == "stranger":
        assert stranger.poll() is None


def test_close_all_menus(desk, children):
    battery = children("desk-battery.py")
    write_pid(desk, "plinius-desk-battery.pid", battery.pid)
    desk.close_all_menus()
    assert battery.wait(timeout=10) == -15


# ----- the lock screen -----

@pytest.mark.parametrize("state", fakes.LOCK_STATES)
def test_screen_locked(desk, state):
    args, locked = fakes.LOCK_STATES[state]
    assert desk.screen_locked(fakes.Logind(**args)) is locked


@pytest.mark.parametrize("state", fakes.LOCK_STATES)
def test_close_when_locked(desk, monkeypatch, state):
    args, locked = fakes.LOCK_STATES[state]
    bus = fakes.Logind(**args)
    monkeypatch.setattr(Gio, "bus_get_sync",
                        lambda kind, _c: bus if kind == Gio.BusType.SYSTEM else None)
    quit = fakes.recorder()
    assert desk.close_when_locked(quit) is not locked
    # Subscribed in every case: the resident app menu outlives a lock at its start
    assert len(bus.subscriptions) == 1 and quit.calls == []


def test_a_menu_closes_once_the_phone_locks(desk, monkeypatch):
    bus = fakes.Logind()
    monkeypatch.setattr(Gio, "bus_get_sync", lambda *a: bus)
    quit = fakes.recorder()
    assert desk.close_when_locked(quit) is True
    bus.change(IdleHint=True)
    bus.change(LockedHint=False)
    assert quit.calls == []
    bus.locked = True
    bus.change(LockedHint=True)
    assert quit.calls == [()]
    # Another session comes to the front (a text console)
    bus.locked, bus.path = False, "/"
    bus.change(Active=False)
    assert quit.calls == [(), ()]


# ----- programs started from the desktop: a scope of their own -----

@pytest.mark.parametrize("app_id, unit", [
    ("org.mozilla.firefox.desktop", "app-desktop-org.mozilla.firefox-4242.scope"),
    ("gnome-control-center", "app-desktop-gnome\\x2dcontrol\\x2dcenter-4242.scope"),
    ("my app/ä.desktop", "app-desktop-my\\x20app\\x2f\\xc3\\xa4-4242.scope"),
    (".desktop", "app-desktop-app-4242.scope"),
])
def test_scope_name_escapes_like_systemd(desk, app_id, unit):
    assert desk.scope_name(app_id, 4242) == unit


def test_a_program_starts_in_its_scope_before_it_runs(desk, tmp_path):
    """Attack review 2026-11-22, V2: moved into its scope only after it was started, a program
    left the children it made before in plinius-desktop.service (a user service, allowed
    everything by plinius-appaccess). systemd-run --scope runs it once it is in the scope."""
    ran = tmp_path / "ran"
    # systemd-run as it is: the program only after the scope is there (the stub: after its log)
    desk.fake_bin.stub("systemd-run", 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"')
    desk.fake_bin.stub("firefox", f'printf "%s %s" "$*" "$DESK_TEST" > "{ran}"')
    env = dict(os.environ, DESK_TEST="token")
    p = desk.start_in_scope("org.mozilla.firefox.desktop", ["firefox", "--new-window"], env)
    assert p.wait(timeout=10) == 0
    (call,) = desk.fake_bin.calls("systemd-run")
    unit = call[4]
    assert call[:4] == ["--user", "--scope", "--collect", "--quiet"]
    assert call[5:] == ["--", "firefox", "--new-window"]
    prefix = f"--unit=app-desktop-org.mozilla.firefox-{os.getpid()}"
    assert unit.startswith(prefix) and unit.endswith(".scope")
    # Only digits after the app id: plinius-appaccess and plinius-netlog read it up to the last dash
    assert unit[len("--unit=app-desktop-org.mozilla.firefox-"):-len(".scope")].isdigit()
    assert ran.read_text() == "--new-window token"
    # A second start gets a scope of its own
    desk.start_in_scope("org.mozilla.firefox.desktop", ["firefox"]).wait(timeout=10)
    assert desk.fake_bin.calls("systemd-run")[1][4] != unit


def test_a_program_that_cannot_be_started_only_says_so(desk, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(desk.fake_bin.path))   # no systemd-run at all
    assert desk.start_in_scope("gnome-control-center", ["gnome-control-center"]) is None
    assert "launch failed:" in capsys.readouterr().out


# ----- the desktop on a monitor at the phone's port -----

def test_external_outputs_are_the_monitors_at_the_port(desk, monkeypatch):
    outs = {"DP-1": {}, "DSI-1": {}, "Virtual-1": {}, "HEADLESS-2": {}, "HDMI-A-1": {}, "eDP-1": {}}
    assert desk.external_outputs(outs) == ["DP-1", "HDMI-A-1"]
    monkeypatch.setattr(desk, "outputs", lambda: {"DVI-I-1": {}, "DSI-1": {}})
    assert desk.external_outputs() == ["DVI-I-1"]


def test_monitor_output(desk):
    assert desk.monitor_output() is None
    with open(desk.MONITOR_FILE, "w") as f:
        f.write("DP-1\n")
    assert desk.monitor_output() == "DP-1"
    open(desk.MONITOR_FILE, "w").close()
    assert desk.monitor_output() is None


def test_desktop_monitor_is_the_virtual_screen_first(desk, monkeypatch):
    with open(desk.MONITOR_FILE, "w") as f:
        f.write("DP-1")
    monkeypatch.setattr(desk, "outputs", lambda: pytest.fail("the virtual screen needs no layout"))
    display = FakeDisplay((68, 0, 0), (0, 1100, 0))
    assert desk.desktop_monitor(display) is display.monitors[1]


def test_desktop_monitor_finds_the_monitor_by_its_place(desk, monkeypatch):
    with open(desk.MONITOR_FILE, "w") as f:
        f.write("DP-1")
    monkeypatch.setattr(desk, "outputs", lambda: {"DSI-1": {"position": "0,0"},
                                                  "DP-1": {"position": "1131,0"}})
    display = FakeDisplay((69, 0, 0), (550, 1131, 0))
    assert desk.desktop_monitor(display) is display.monitors[1]


@pytest.mark.parametrize("monitor, outs", [
    (None, {"DP-1": {"position": "1131,0"}}),                  # no monitor desktop: never the phone
    ("DP-1", {"DSI-1": {"position": "0,0"}}),                 # the monitor just pulled
    ("DP-1", {"DP-1": {"position": None}}),                   # switched off: no place
    ("DP-1", {"DP-1": {"position": "x,y"}}),
    ("DP-1", {"DP-1": {"position": "2000,0"}}),               # GTK does not know it yet
])
def test_desktop_monitor_never_the_phone(desk, monkeypatch, monitor, outs):
    if monitor:
        with open(desk.MONITOR_FILE, "w") as f:
            f.write(monitor)
    monkeypatch.setattr(desk, "outputs", lambda: outs)
    assert desk.desktop_monitor(FakeDisplay((69, 0, 0), (550, 1131, 0))) is None


def test_sound_to_the_desktop_on_a_monitor_goes_to_its_sink(desk):
    """No tunnel, no TV: the monitor's own sink (audio-hal-bridge) while the desktop is on it."""
    with open(desk.MONITOR_FILE, "w") as f:
        f.write("DP-1")
    pactl_stub(desk, sinks="0\thal_output\n9\thal_display\n", inputs="4\t0\t3\tPipeWire\n")
    desk.fake_bin.stub("wayvncctl", "exit 1")
    assert desk.set_sound("desktop") is True
    assert desk.fake_bin.calls("wayvncctl") == []
    assert pactl_calls(desk) == [["set-default-sink", "hal_display"],
                                 ["move-sink-input", "4", "hal_display"]]


def test_sound_to_the_desktop_on_a_monitor_without_its_sink(desk):
    """A monitor without sound (no sink from the bridge): as without the monitor."""
    with open(desk.MONITOR_FILE, "w") as f:
        f.write("DP-1")
    pactl_stub(desk)
    desk.fake_bin.stub("wayvncctl", "echo '[]'")
    assert desk.set_sound("desktop") is False
    assert pactl_calls(desk) == []


def test_the_monitor_s_sink_is_no_desktop_without_the_monitor(desk):
    pactl_stub(desk, sinks="0\thal_output\n9\thal_display\n")
    desk.fake_bin.stub("wayvncctl", "echo '[]'")
    assert desk.set_sound("desktop") is False


# ----- what a monitor at the phone's port shows (GNOME Settings › Displays) -----

class MonitorSchemaSource:
    keys = {"bar-position", "monitor-mode", "monitor-session"}

    @classmethod
    def get_default(cls):
        return cls()

    def lookup(self, schema, recursive):
        keys = self.keys
        return types.SimpleNamespace(has_key=lambda key: key in keys) if keys is not None else None


@pytest.mark.parametrize("keys, mode, session, expected", [
    ({"bar-position", "monitor-mode", "monitor-session"}, "mirror", "xfce", ("mirror", "xfce")),
    ({"bar-position", "monitor-mode", "monitor-session"}, "desktop", "", ("desktop", "phosh")),
    ({"bar-position", "monitor-mode", "monitor-session"}, "sideways", "xfce", ("desktop", "xfce")),
    # An older schema without the monitor's keys, or none at all: the defaults
    ({"bar-position"}, "mirror", "xfce", ("desktop", "phosh")),
    (None, "mirror", "xfce", ("desktop", "phosh")),
])
def test_monitor_setup(desk, monkeypatch, keys, mode, session, expected):
    MonitorSchemaSource.keys = keys
    FakeSettings.values = {"org.plinius.desktop": {"monitor-mode": mode, "monitor-session": session}}
    monkeypatch.setattr(Gio, "SettingsSchemaSource", MonitorSchemaSource)
    monkeypatch.setattr(Gio, "Settings", FakeSettings)
    assert desk.monitor_setup() == expected


def test_monitor_setup_without_any_schemas(desk, monkeypatch):
    monkeypatch.setattr(Gio, "SettingsSchemaSource", types.SimpleNamespace(get_default=lambda: None))
    assert desk.monitor_setup() == ("desktop", "phosh")


@pytest.fixture
def xsessions(desk, tmp_path, monkeypatch, fake_bin):
    path = tmp_path / "xsessions"
    path.mkdir()
    monkeypatch.setattr(desk, "XSESSIONS", str(path))
    fake_bin.stub("startxfce4")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    return path


def test_find_session_reads_the_x_session_file(desk, xsessions):
    (xsessions / "xfce.desktop").write_text(
        "[Desktop Entry]\nName=Xfce Session\nExec=startxfce4\nTryExec=startxfce4\n"
        "DesktopNames=XFCE;\nType=Application\n")
    assert desk.find_session("xfce") == {"name": "xfce", "exec": "startxfce4", "desktop_names": "XFCE",
                                         "wayland": False}


def test_find_session_without_tryexec_or_desktop_names(desk, xsessions):
    (xsessions / "mate.desktop").write_text("[Desktop Entry]\nExec=mate-session --x\n")
    assert desk.find_session("mate") == {"name": "mate", "exec": "mate-session --x", "desktop_names": "",
                                         "wayland": False}


@pytest.fixture
def gnome(desk, tmp_path, monkeypatch, fake_bin):
    """gnome-shell on PATH, mutter-devkit where the test puts it."""
    fake_bin.stub("gnome-shell")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    devkit = tmp_path / "mutter-devkit"
    monkeypatch.setattr(desk, "MUTTER_DEVKIT", str(devkit))
    return devkit


def test_find_session_gnome_runs_nested(desk, gnome):
    gnome.write_text("#!/bin/sh\n")
    gnome.chmod(0o755)
    found = desk.find_session("gnome")
    assert found == {"name": "gnome", "exec": "gnome-shell --devkit --no-x11", "desktop_names": "GNOME",
                     "wayland": True, "window": "org.gnome.Mutter.Mdk"}
    # A copy: the caller cannot change the next one
    found["exec"] = "changed"
    assert desk.find_session("gnome")["exec"] == "gnome-shell --devkit --no-x11"


def test_find_session_gnome_without_mutter_devkit(desk, gnome):
    assert desk.find_session("gnome") is None
    gnome.write_text("not a program\n")                             # there, but not runnable
    assert desk.find_session("gnome") is None


def test_find_session_gnome_without_its_shell(desk, gnome, monkeypatch, tmp_path):
    gnome.write_text("#!/bin/sh\n")
    gnome.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert desk.find_session("gnome") is None


def test_find_session_labwc_runs_nested(desk, fake_bin, monkeypatch):
    fake_bin.stub("labwc")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    found = desk.find_session("labwc")
    assert found["exec"] == ("labwc -s '/usr/lib/plinius-desktop/labwc-bar.sh "
                             "/usr/share/plinius-desktop/labwc/waybar.jsonc'")
    # The app menu opens at labwc's bar, wherever the bar of the phone's desktop is
    assert found["env"]["PLINIUS_DESKTOP_BAR"] == "bottom"
    assert (found["wayland"], found["window"], found["desktop_names"]) == (True, "labwc", "labwc:wlroots")
    assert found["env"]["LABWC_UPDATE_ACTIVATION_ENV"] == "0"
    # With our defaults (its theme) before the system's
    assert found["config_dirs"] == desk.LABWC_CONFIG == "/usr/share/plinius-desktop/labwc/xdg"
    # On the GPU, its apps' gralloc buffers taken over the EGL display
    assert found["env"]["WLR_RENDERER"] == "gles2"
    assert found["env"]["WLR_EGL_BIND_WAYLAND_DISPLAY"] == "1"
    # A copy down to its environment: the caller cannot change the next one
    found["env"]["WLR_RENDERER"] = "pixman"
    assert desk.find_session("labwc")["env"]["WLR_RENDERER"] == "gles2"
    assert desk.GPU_ENV["WLR_RENDERER"] == "gles2"


def test_find_session_labwc_not_installed(desk, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert desk.find_session("labwc") is None


@pytest.fixture
def sway(desk, tmp_path, monkeypatch, fake_bin):
    """sway on PATH, its defaults where the test puts them."""
    fake_bin.stub("sway")
    monkeypatch.setenv("PATH", fake_bin.env(isolated=True)["PATH"])
    defaults = tmp_path / "sway-config"
    monkeypatch.setattr(desk, "SWAY_DEFAULTS", str(defaults))
    return defaults


def test_find_session_sway_runs_nested_with_a_copy_of_its_defaults(desk, sway):
    sway.write_text("set $mod Mod4\n")
    found = desk.find_session("sway")
    assert found["exec"] == f"sway -c {desk.SWAY_CONFIG}" and found["config"] == desk.SWAY_CONFIG
    assert desk.SWAY_CONFIG.startswith(desk.SCREEN_DIR + "/")
    assert (found["wayland"], found["window"], found["desktop_names"]) == (True, "wlroots", "sway")
    assert found["env"] == desk.GPU_ENV and "LABWC_UPDATE_ACTIVATION_ENV" not in found["env"]
    assert "config_dirs" not in found
    assert desk.GPU_ENV == {"WLR_BACKENDS": "wayland", "WLR_RENDERER": "gles2",
                            "WLR_EGL_BIND_WAYLAND_DISPLAY": "1"}


def test_find_session_sway_without_its_defaults(desk, sway):
    assert desk.find_session("sway") is None


def test_find_session_sway_not_installed(desk, sway, tmp_path, monkeypatch):
    sway.write_text("set $mod Mod4\n")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert desk.find_session("sway") is None


@pytest.mark.parametrize("name, text", [
    ("xfce", None),                                                  # no such file
    ("xfce", "[Desktop Entry]\nExec=startxfce4\nTryExec=gone-program\n"),  # its program is gone
    ("xfce", "[Desktop Entry]\nName=Xfce\n"),                        # nothing to run
    ("xfce", "Name=Xfce\n"),                                          # no section
    ("xfce", "[Desktop Entry]\nExec=a\n[Desktop Entry]\nExec=b\n=\n[x"),  # not readable
    ("xfce", b"\xff\xfe[Desktop Entry]"),                             # not UTF-8
    ("phosh", "[Desktop Entry]\nExec=phosh-session\n"),               # Phosh is the bar's desktop
    ("../xfce", "[Desktop Entry]\nExec=startxfce4\n"),                # no path out of the directory
    ("", None),
])
def test_find_session_without_a_session(desk, xsessions, name, text):
    if text is not None:
        target = xsessions / (name.replace("../", "") + ".desktop")
        target.write_bytes(text) if isinstance(text, bytes) else target.write_text(text)
    assert desk.find_session(name) is None


def test_panel_output_is_the_phone_s_own(desk):
    assert desk.panel_output({"DP-1": {}, "Virtual-1": {}, "DSI-1": {}}) == "DSI-1"
    assert desk.panel_output({"eDP-1": {}}) == "eDP-1"
    assert desk.panel_output({"DP-1": {}, "HEADLESS-1": {}}) is None
