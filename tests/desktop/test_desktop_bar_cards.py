# The cards of plinius-desktop's bar icons for sound, Bluetooth and notifications, built
# against the recording GTK 3 stand-in (desk_fake_gtk3), and the notification daemon. pactl and
# the programs go to stubs, D-Bus (BlueZ, the daemon, the session bus) to stand-ins; nothing
# opens a window, nothing reaches a real bus.

import json
import os
import types

import pytest
from gi.repository import GLib

import desktop_fakes as fakes
from conftest import PKG, load_script
from desk_fake_gtk3 import Button, Grid, Label, Scale, Switch, ToggleButton
from test_desktop_menu_windows import by_namespace, common, pactl_stub, tk  # noqa: F401

DESK = PKG / "pocketarch-desktop"


def labels(widget):
    return [w.get_label() for w in widget.find(Label)]


# ===== desk_common: sections and more buttons =====

def test_info_popup_heads_sections_and_offers_more_buttons(common, tk, monkeypatch):
    started = fakes.recorder()
    monkeypatch.setattr(common, "start_in_scope", started)
    seen = {}

    def while_open():
        card = by_namespace(tk, "plinius-desk-info")
        grid, = card.find(Grid)
        seen["rows"] = grid.rows()
        seen["heading"] = grid.cells[(0, 0)]
        buttons = card.find(Button)
        seen["buttons"] = [b.get_label() for b in buttons]
        buttons[1].click()
    tk.on_main = while_open
    common.info_popup("plinius-desk-network.pid", "Network",
                      lambda: [("Wi-Fi", None), ("Signal", "70 %")], "Wi-Fi Settings",
                      ["gnome-control-center", "wifi"],
                      [("Mobile Network", ["gnome-control-center", "wwan"])])
    assert seen["rows"] == [("Wi-Fi", None), ("Signal", "70 %")]
    assert "desk-section" in seen["heading"].classes
    assert seen["buttons"] == ["Wi-Fi Settings", "Mobile Network"]
    assert started.calls == [("gnome-control-center", ["gnome-control-center", "wwan"])]


def test_refresh_bar_signals_waybar(common):
    common.fake_bin.stub("pkill")
    common.refresh_bar("bluetooth")
    assert common.fake_bin.calls("pkill") == [["-RTMIN+10", "-x", "waybar"]]


# ===== desk-sound.py =====

PACTL = r"""
case "$*" in
"list sinks short") printf '0\thal_output\n1\tplinius_desktop\n' ;;
"list sink-inputs short") printf '4\t0\t3\tPipeWire\n' ;;
"get-sink-volume @DEFAULT_SINK@") echo "Volume: front-left: 1 /  ${VOL:-40}% / 0 dB" ;;
"get-sink-mute @DEFAULT_SINK@") echo "Mute: ${MUTE:-no}" ;;
esac
exit 0"""


@pytest.fixture
def sound(common, tk):
    common.fake_bin.stub("pactl", PACTL)
    common.fake_bin.stub("pkill")
    mod = load_script(DESK / "desk-sound.py", "desk_sound_window_under_test")
    assert mod.common is common
    return mod


def open_card(mod, tk, action):
    """Runs the card's main() with action(card window) while it is open."""
    seen = {}

    def while_open():
        seen["card"] = by_namespace(tk, "plinius-desk-info")
        action(seen["card"])
    tk.on_main = while_open
    mod.main()
    return seen.get("card")


def test_sound_card_shows_volume_mute_and_output(sound, common, tk):
    common.save({"resolution": "1920x1080", "scale": "1.5", "sound": "desktop", "keyboard": "us"})
    card = open_card(sound, tk, lambda card: None)
    scale, = card.find(Scale)
    assert scale.range == ("horizontal", 0, 100, 5) and scale.get_value() == 40
    mute, phone, desktop = card.find(ToggleButton)
    assert not mute.get_active() and desktop.get_active() and not phone.get_active()
    assert labels(card)[:2] == ["Sound", "Output"]
    assert [b.get_label() for b in card.find(Button) if not isinstance(b, ToggleButton)] == [
        "Sound Settings"]
    assert not (common.runtime / "plinius-desk-sound.pid").exists()


def test_sound_card_volume_and_mute(sound, common, tk):
    def act(card):
        scale, = card.find(Scale)
        mute = card.find(ToggleButton)[0]
        mute.click()
        scale.set_value(65.2)  # turning it up unmutes
        assert not mute.get_active()
        mute.click()
    open_card(sound, tk, act)
    changes = [c for c in common.fake_bin.calls("pactl") if c[0].startswith("set-sink")]
    assert changes == [["set-sink-mute", "@DEFAULT_SINK@", "1"],
                       ["set-sink-volume", "@DEFAULT_SINK@", "65%"],
                       ["set-sink-mute", "@DEFAULT_SINK@", "0"],
                       ["set-sink-mute", "@DEFAULT_SINK@", "1"]]
    assert ["-RTMIN+8", "-x", "waybar"] in common.fake_bin.calls("pkill")


def test_sound_card_output_to_the_desktop_and_back(sound, common, tk):
    def act(card):
        _mute, phone, desktop = card.find(ToggleButton)
        desktop.click()
        assert desktop.get_active() and not phone.get_active()
        assert common.load()["sound"] == "desktop"
        phone.click()
        phone.click()  # unpressing the pressed one keeps it pressed
        assert phone.get_active() and not desktop.get_active()
    open_card(sound, tk, act)
    assert common.load()["sound"] == "phone"
    defaults = [c[1] for c in common.fake_bin.calls("pactl") if c[0] == "set-default-sink"]
    assert defaults == ["plinius_desktop", "hal_output"]
    # The new output's own volume shows, without setting it
    assert not [c for c in common.fake_bin.calls("pactl") if c[0] == "set-sink-volume"]


def test_sound_card_output_without_a_viewer_is_not_stored(sound, common, tk):
    common.fake_bin.stub("pactl", PACTL.replace(r"1\tplinius_desktop\n", ""))
    common.fake_bin.stub("wayvncctl", "echo '[]'")

    def act(card):
        card.find(ToggleButton)[2].click()
    open_card(sound, tk, act)
    assert not os.path.exists(common.SETTINGS)


def test_sound_card_as_a_program_that_opens_nothing(common, tk):
    common.locked = True
    common.fake_bin.stub("pactl", PACTL)
    import runpy
    with pytest.raises(SystemExit):
        runpy.run_path(str(DESK / "desk-sound.py"), run_name="__main__")
    assert tk.windows == []


# ===== desk-bluetooth.py =====

class Reply:
    def __init__(self, value):
        self.value = value

    def unpack(self):
        return (self.value,)


class BlueZ:
    """A stand-in for the system bus with BlueZ on it."""

    def __init__(self, objects, fail=()):
        self.objects = objects
        self.fail = set(fail)
        self.subscriptions = []
        self.unsubscribed = []
        self.calls = []
        self.pending = []

    def call_sync(self, name, path, interface, method, params, *rest):
        self.calls.append((path, interface, method, params.unpack() if params else None))
        if method in self.fail:
            raise GLib.Error("refused")
        return Reply(self.objects)

    def call(self, name, path, interface, method, params, reply_type, flags, timeout, cancel,
             done):
        self.calls.append((path, interface, method, timeout))
        self.pending.append((method, done))

    def call_finish(self, result):
        if result == "failed":
            raise GLib.Error("le-connection-abort-by-local")

    def signal_subscribe(self, *args):
        self.subscriptions.append(args)
        return len(self.subscriptions)

    def signal_unsubscribe(self, subscription):
        self.unsubscribed.append(subscription)


def bt_objects(powered=True):
    return {
        "/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": powered}},
        "/org/bluez/hci0/dev_1": {"org.bluez.Device1": {"Paired": True, "Alias": "Headset",
                                                         "Icon": "audio-headset"}},
        "/org/bluez/hci0/dev_2": {"org.bluez.Device1": {"Paired": True, "Name": "Car",
                                                         "Connected": True},
                                  "org.bluez.Battery1": {"Percentage": 70}},
    }


@pytest.fixture
def bluetooth(common, tk):
    common.fake_bin.stub("pkill")
    return load_script(DESK / "desk-bluetooth.py", "desk_bluetooth_window_under_test")


def bt_card(mod, tk, bus):
    card = mod.BluetoothCard(tk.gtk, types.SimpleNamespace(
        DBusCallFlags=types.SimpleNamespace(NONE=0),
        DBusSignalFlags=types.SimpleNamespace(NONE=0)), GLib, bus)
    box, header = tk.gtk.Box(), tk.gtk.Box()
    card.build(box, header)
    return card, box, header


def test_bluetooth_card_stops_watching_when_it_goes(bluetooth, tk):
    """In the resident menus the process stays: the card's signals must go with the card."""
    bus = BlueZ(bt_objects())
    _card, box, _header = bt_card(bluetooth, tk, bus)
    assert len(bus.subscriptions) == 2 and bus.unsubscribed == []
    box.destroy()
    assert bus.unsubscribed == [1, 2]


def test_bluetooth_card_lists_the_known_devices(bluetooth, tk):
    bus = BlueZ(bt_objects())
    card, box, header = bt_card(bluetooth, tk, bus)
    switch, = header.find(Switch)
    assert switch.get_active() and switch.called("set_sensitive") == [(True,)]
    assert labels(card.list) == ["Car", "Connected · battery 70 %", "Headset", "Not connected"]
    assert [b.get_label() for b in card.list.find(Button)] == ["Disconnect", "Connect"]
    # Changes of BlueZ's objects and properties come in
    assert {s[1] for s in bus.subscriptions} == {"org.freedesktop.DBus.Properties",
                                                 "org.freedesktop.DBus.ObjectManager"}


def test_bluetooth_card_connects_one_device_and_keeps_the_others(bluetooth, common, tk):
    bus = BlueZ(bt_objects())
    card, _box, _header = bt_card(bluetooth, tk, bus)
    connect = card.list.find(Button)[1]
    connect.click()
    assert "Connecting…" in labels(card.list)
    assert [b.called("set_sensitive") for b in card.list.find(Button)] == [[(True,)], [(False,)]]
    method, done = bus.pending[-1]
    assert method == "Connect" and bus.calls[-1][2:] == ("Connect", 30000)
    bus.objects["/org/bluez/hci0/dev_1"]["org.bluez.Device1"]["Connected"] = True
    done(bus, "ok")
    # Both connected now: nothing was disconnected for it
    assert labels(card.list) == ["Car", "Connected · battery 70 %", "Headset", "Connected"]
    assert ["-RTMIN+10", "-x", "waybar"] in common.fake_bin.calls("pkill")


def test_bluetooth_card_shows_a_failed_connection(bluetooth, tk, capsys):
    bus = BlueZ(bt_objects())
    card, _box, _header = bt_card(bluetooth, tk, bus)
    card.list.find(Button)[1].click()
    bus.pending[-1][1](bus, "failed")
    assert "Could not connect" in labels(card.list)
    assert "le-connection-abort" in capsys.readouterr().out
    # Disconnecting a device that fails says nothing of connecting
    card.list.find(Button)[0].click()
    assert "Disconnecting…" in labels(card.list)
    method, done = bus.pending[-1]
    done(bus, "failed")
    assert method == "Disconnect" and labels(card.list).count("Could not connect") == 1


def test_bluetooth_card_switch_turns_the_adapter_off(bluetooth, common, tk, capsys):
    bus = BlueZ(bt_objects())
    card, _box, header = bt_card(bluetooth, tk, bus)
    switch, = header.find(Switch)
    bus.objects = bt_objects(powered=False)
    switch.click()
    set_call = [c for c in bus.calls if c[2] == "Set"][0]
    assert set_call[0] == "/org/bluez/hci0" and set_call[3][:2] == ("org.bluez.Adapter1", "Powered")
    assert set_call[3][2] is False
    assert labels(card.list) == ["Bluetooth is off"]
    # Blocked (airplane mode): it says so in the log and shows what is
    bus.fail.add("Set")
    switch.click()
    assert "refused" in capsys.readouterr().out


def test_bluetooth_card_without_adapter_or_devices(bluetooth, tk):
    bus = BlueZ({})
    card, _box, header = bt_card(bluetooth, tk, bus)
    assert labels(card.list) == ["No Bluetooth adapter"]
    assert header.find(Switch)[0].called("set_sensitive") == [(False,)]
    header.find(Switch)[0].click()  # nothing to switch
    assert not [c for c in bus.calls if c[2] == "Set"]
    bus.objects = {"/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": True}}}
    card.refresh()
    assert labels(card.list) == ["No known devices"]
    bus.fail.add("GetManagedObjects")
    card.refresh()
    assert labels(card.list) == ["No Bluetooth adapter"]


def test_bluetooth_card_ignores_signal_strength_changes(bluetooth, tk):
    bus = BlueZ(bt_objects())
    card, _box, _header = bt_card(bluetooth, tk, bus)
    loads = []
    card.load = lambda: loads.append(1)
    card.on_changed(None, None, None, None, "PropertiesChanged",
                    GLib.Variant("(sa{sv}as)", ("org.bluez.Device1", {"RSSI": GLib.Variant("n", -60)}, [])))
    card.on_changed(None, None, None, None, "PropertiesChanged",
                    GLib.Variant("(sa{sv}as)", ("org.bluez.GattService1", {"UUID": GLib.Variant("s", "x")}, [])))
    assert loads == []
    card.on_changed(None, None, None, None, "PropertiesChanged",
                    GLib.Variant("(sa{sv}as)", ("org.bluez.Device1", {"Connected": GLib.Variant("b", True)}, [])))
    card.on_changed(None, None, None, None, "InterfacesAdded", None)
    assert loads == [1, 1]


def test_bluetooth_main_builds_the_card(bluetooth, common, tk, monkeypatch):
    bus = BlueZ(bt_objects())
    gio = __import__("gi.repository", fromlist=["Gio"]).Gio
    monkeypatch.setattr(gio, "bus_get_sync", lambda *a: bus)
    card = open_card(bluetooth, tk, lambda card: None)
    assert labels(card)[0] == "Bluetooth"
    assert [b.get_label() for b in card.find(Button)][-1] == "Bluetooth Settings"
    common.locked = True
    tk.windows.clear()
    bluetooth.main()
    assert tk.windows == []


# ===== desk-notifications.py: the card =====

class Daemon:
    """A stand-in for the daemon on the session bus."""

    def __init__(self, items, missing=False):
        self.items = items
        self.missing = missing
        self.calls = []

    def call_sync(self, name, path, interface, method, params, *rest):
        self.calls.append((method, params.unpack() if params else None))
        if self.missing:
            raise GLib.Error("not there")
        if method == "List":
            return Reply(json.dumps(self.items))
        if method == "Clear":
            self.items = []
        if method in ("MarkRead", "MarkAllRead"):
            for item in self.items:
                if method == "MarkAllRead" or item["id"] == params.unpack()[0]:
                    item["read"] = True
        if method == "Remove":
            self.items = [i for i in self.items if i["id"] != params.unpack()[0]]
        return None


def note(nid, read=False, entry="org.example.Chats", body="Body", icon=""):
    return {"id": nid, "app": "Chats", "icon": icon, "entry": entry, "summary": f"Message {nid}",
            "body": body, "time": 0, "read": read}


class AppInfo:
    known = {"org.example.Chats.desktop": "chat-icon"}

    @classmethod
    def new(cls, name):
        if name not in cls.known:
            return None
        return types.SimpleNamespace(get_icon=lambda: cls.known[name])


@pytest.fixture
def notes(common, tk):
    return load_script(DESK / "desk-notifications.py", "desk_notifications_window_under_test")


def notes_card(mod, tk, bus):
    gio = types.SimpleNamespace(DBusCallFlags=types.SimpleNamespace(NONE=0), DesktopAppInfo=AppInfo)
    card = mod.NotificationsCard(tk.gtk, gio, GLib, bus)
    box = tk.gtk.Box()
    card.build(box)
    return card, box


def images(widget):
    return [w.__dict__.get("icon_name") or w.__dict__.get("gicon")
            for w in widget.walk() if "icon_size" in w.__dict__]


def test_notifications_card_lists_them_unread_in_bold(notes, tk):
    bus = Daemon([note(2), note(1, read=True, entry="", body="", icon="mail-unread")])
    card, box = notes_card(notes, tk, bus)
    rows = card.list.get_children()
    assert len(rows) == 2
    first, second = (labels(r) for r in rows)
    assert first[0].startswith("Chats · ") and first[1:] == ["Message 2", "Body"]
    assert second[1:] == ["Message 1"]
    assert "desk-unread" in rows[0].find(Label)[1].classes
    assert "desk-unread" not in rows[1].find(Label)[1].classes
    # The app's own icon, else the one the notification named
    assert images(rows[0])[0] == "chat-icon" and images(rows[1])[0] == "mail-unread"
    # Unread ones can be marked read; every one can be deleted
    assert images(rows[0])[1:] == ["object-select-symbolic", "window-close-symbolic"]
    assert images(rows[1])[1:] == ["window-close-symbolic"]
    read_all, clear = box.find(Button)[:2]
    assert read_all.called("set_sensitive") == [(True,)] and clear.called("set_sensitive") == [(True,)]


def test_notifications_card_marks_read_deletes_and_clears(notes, tk):
    bus = Daemon([note(2), note(1)])
    card, box = notes_card(notes, tk, bus)
    row = card.list.get_children()[0]
    read, remove = row.find(Button)[1:]
    read.click()
    assert ("MarkRead", (2,)) in bus.calls
    card.list.get_children()[1].find(Button)[-1].click()
    assert ("Remove", (1,)) in bus.calls and len(card.list.get_children()) == 1
    read_all, clear = box.find(Button)[:2]
    read_all.click()
    clear.click()
    assert [c[0] for c in bus.calls if c[0] != "List"] == ["MarkRead", "Remove", "MarkAllRead",
                                                          "Clear"]
    assert labels(card.list) == ["No notifications"]
    assert read_all.called("set_sensitive")[-1] == (False,)


def test_notifications_card_click_opens_the_app(notes, common, tk, monkeypatch):
    started = fakes.recorder()
    monkeypatch.setattr(common, "start_in_scope", started)
    bus = Daemon([note(3), note(4, entry="")])
    card, _box = notes_card(notes, tk, bus)
    card.list.get_children()[0].find(Button)[0].click()
    assert ("MarkRead", (3,)) in bus.calls
    assert started.calls == [("org.example.Chats", ["gtk-launch", "org.example.Chats"])]
    assert tk.quits == 1
    # Without a desktop entry it is only read
    card.list.get_children()[1].find(Button)[0].click()
    assert len(started.calls) == 1 and ("MarkRead", (4,)) in bus.calls


def test_notifications_card_without_the_daemon(notes, tk, capsys):
    card, box = notes_card(notes, tk, Daemon([], missing=True))
    assert labels(card.list) == ["Notifications are not available"]
    assert "not there" in capsys.readouterr().out


def test_notifications_icon_of_an_unknown_app_or_a_file(notes, tk):
    bus = Daemon([note(5, entry="org.example.Gone", icon="/tmp/picture.png")])
    card, _box = notes_card(notes, tk, bus)
    assert images(card.list)[0] == "preferences-system-notifications-symbolic"


def test_notifications_main_opens_the_card(notes, common, tk, monkeypatch):
    bus = Daemon([note(1)])
    gio = __import__("gi.repository", fromlist=["Gio"]).Gio
    monkeypatch.setattr(gio, "bus_get_sync", lambda *a: bus)
    monkeypatch.setattr(notes, "desktop_app_info", lambda: AppInfo)
    card = open_card(notes, tk, lambda card: None)
    assert labels(card)[0] == "Notifications"
    assert [b.get_label() for b in card.find(Button)][-1] == "Notification Settings"
    common.locked = True
    tk.windows.clear()
    assert notes.main([]) == 0 and tk.windows == []


# ===== desk-notifications.py: the daemon =====

class SessionBus:
    def __init__(self):
        self.signals = []
        self.calls = []
        self.registered = []

    def emit_signal(self, *args):
        self.signals.append(args)

    def call(self, *args):
        self.calls.append(args[:5])

    def register_object(self, path, info, method, *rest):
        self.registered.append((path, info.name, method))


class MonitorConnection:
    instances = []

    def __init__(self):
        self.filters = []
        self.calls = []
        self.closed = False
        MonitorConnection.instances.append(self)

    def add_filter(self, func):
        self.filters.append(func)

    def call_sync(self, *args):
        self.calls.append(args)

    def close_sync(self, cancel):
        self.closed = True


class Message:
    def __init__(self, kind, member="", sender=":1.5", serial=0, destination=None,
                 reply_serial=0, body=None):
        self.kind, self.member, self.sender, self.serial = kind, member, sender, serial
        self.destination, self.reply_serial, self.body = destination, reply_serial, body

    def get_message_type(self):
        return self.kind

    def get_member(self):
        return self.member

    def get_sender(self):
        return self.sender

    def get_serial(self):
        return self.serial

    def get_destination(self):
        return self.destination

    def get_reply_serial(self):
        return self.reply_serial

    def get_body(self):
        return self.body


class Invocation:
    def __init__(self):
        self.returned = []

    def return_value(self, value):
        self.returned.append(value)


@pytest.fixture
def daemon(notes, common, tk, monkeypatch, tmp_path):
    common.fake_bin.stub("pkill")
    monkeypatch.setattr(notes, "COUNT_FILE", str(tmp_path / "screen" / "notifications-unread"))
    bus = SessionBus()
    MonitorConnection.instances = []
    owned, watched = [], []
    gio = types.SimpleNamespace(
        BusType=types.SimpleNamespace(SESSION="session"),
        bus_get_sync=lambda *a: bus,
        dbus_address_get_for_bus_sync=lambda *a: "unix:path=/run/bus",
        DBusConnectionFlags=types.SimpleNamespace(AUTHENTICATION_CLIENT=1,
                                                  MESSAGE_BUS_CONNECTION=2),
        DBusConnection=types.SimpleNamespace(
            new_for_address_sync=lambda address, flags, *a: MonitorConnection()),
        DBusCallFlags=types.SimpleNamespace(NONE=0),
        DBusMessageType=types.SimpleNamespace(METHOD_CALL=1, METHOD_RETURN=2, SIGNAL=4),
        DBusNodeInfo=__import__("gi.repository", fromlist=["Gio"]).Gio.DBusNodeInfo,
        BusNameOwnerFlags=types.SimpleNamespace(NONE=0),
        BusNameWatcherFlags=types.SimpleNamespace(NONE=0),
        bus_own_name_on_connection=lambda *a: owned.append(a[1]),
        bus_watch_name_on_connection=lambda bus_, name, flags, appeared, vanished:
            watched.append((name, appeared)))
    loops = []

    class Loop:
        def run(self):
            loops.append("run")

        def quit(self):
            loops.append("quit")
    glib = fakes.Proxy(GLib, idle_add=lambda func, *args: func(*args), MainLoop=Loop,
                       unix_signal_add=lambda *a: None)
    d = notes.Daemon(gio, glib)
    d.bus_, d.owned, d.watched, d.loops = bus, owned, watched, loops
    return d


def test_daemon_starts_with_no_unread(daemon, notes):
    with open(notes.COUNT_FILE) as f:
        assert f.read() == "0\n"


def test_daemon_records_notify_and_its_answer(daemon, notes, common):
    hints = {"desktop-entry": GLib.Variant("s", "org.example.Chats")}
    body = GLib.Variant("(susssasa{sv}i)", ("Chats", 0, "", "Hi", "Text", [], hints, -1))
    daemon.on_message(None, Message(1, "Notify", sender=":1.9", serial=12, body=body), True)
    assert daemon.store.items == {}
    daemon.on_message(None, Message(2, destination=":1.9", reply_serial=12,
                                    body=GLib.Variant("(u)", (77,))), True)
    item = daemon.store.items[77]
    assert (item["summary"], item["entry"], item["read"]) == ("Hi", "org.example.Chats", False)
    with open(notes.COUNT_FILE) as f:
        assert f.read() == "1\n"
    assert daemon.bus_.signals[-1][1:4] == (notes.PATH, notes.NAME, "Changed")
    assert ["-RTMIN+9", "-x", "waybar"] in common.fake_bin.calls("pkill")
    # Gone on the phone: gone here
    daemon.on_message(None, Message(4, "NotificationClosed",
                                    body=GLib.Variant("(uu)", (77, 2))), True)
    assert daemon.store.items == {}
    # Other calls and empty answers pass by
    assert daemon.on_message(None, Message(1, "GetCapabilities"), True) is None
    daemon.on_message(None, Message(2, destination=":1.9", reply_serial=99), True)


def test_daemon_answers_the_card(daemon, notes):
    daemon.store.add(1, "Chats", "", "A", "", {}, now=1)
    daemon.store.add(2, "Mail", "", "B", "", {}, now=2)
    inv = Invocation()
    daemon.on_method(None, None, None, None, "List", None, inv)
    assert [i["id"] for i in json.loads(inv.returned[0].unpack()[0])] == [2, 1]
    daemon.on_method(None, None, None, None, "MarkRead", GLib.Variant("(u)", (1,)), Invocation())
    assert daemon.store.unread() == 1
    daemon.on_method(None, None, None, None, "MarkAllRead", None, Invocation())
    assert daemon.store.unread() == 0
    daemon.on_method(None, None, None, None, "Remove", GLib.Variant("(u)", (1,)), Invocation())
    assert list(daemon.store.items) == [2]
    daemon.store.add(3, "Chats", "", "C", "", {}, now=3)
    inv = Invocation()
    daemon.on_method(None, None, None, None, "Clear", None, inv)
    assert daemon.store.items == {} and inv.returned == [None]
    # Deleting here closes them on the phone too
    closed = [c[4].unpack() for c in daemon.bus_.calls if c[3] == "CloseNotification"]
    assert closed == [(1,), (2,), (3,)]
    assert all(c[0] == notes.SERVER for c in daemon.bus_.calls)


def test_daemon_watches_the_server_and_starts_again_with_it(daemon, notes):
    daemon.watch(":1.42")
    first, = MonitorConnection.instances
    (name, path, iface, method, params, *_), = first.calls
    assert (iface, method) == ("org.freedesktop.DBus.Monitoring", "BecomeMonitor")
    rules, flags = params.unpack()
    assert rules == ["type='method_call',interface='org.freedesktop.Notifications',member='Notify'",
                     "type='method_return',sender=':1.42'",
                     "type='signal',sender=':1.42',interface='org.freedesktop.Notifications',"
                     "member='NotificationClosed'"]
    assert first.filters == [daemon.on_message]
    daemon.watch(":1.50")
    assert first.closed and len(MonitorConnection.instances) == 2


def test_daemon_runs_its_service_until_it_ends(daemon, notes):
    daemon.run()
    assert daemon.owned == [notes.NAME]
    assert daemon.bus_.registered == [(notes.PATH, notes.NAME, daemon.on_method)]
    name, appeared = daemon.watched[0]
    assert name == notes.SERVER
    appeared(None, name, ":1.7")
    assert MonitorConnection.instances
    assert daemon.loops == ["run"] and not os.path.exists(notes.COUNT_FILE)
    daemon.run()  # the count file gone already


def test_daemon_as_main(notes, monkeypatch):
    ran = []
    monkeypatch.setattr(notes, "Daemon", lambda gio, glib: types.SimpleNamespace(
        run=lambda: ran.append("run")))
    assert notes.main(["--daemon"]) == 0 and ran == ["run"]


def test_desktop_app_info_from_giounix_or_gio(notes, monkeypatch):
    import gi
    info = notes.desktop_app_info()
    assert info.__name__ == "DesktopAppInfo"
    # A GLib before 2.86 has no GioUnix
    monkeypatch.setattr(gi, "require_version", lambda ns, v: (_ for _ in ()).throw(ValueError(ns)))
    gio = __import__("gi.repository", fromlist=["Gio"]).Gio
    assert notes.desktop_app_info() is gio.DesktopAppInfo


def test_sound_card_shows_the_new_output_s_volume_without_setting_it(sound, common, tk):
    def act(card):
        common.fake_bin.stub("pactl", "VOL=70 MUTE=yes\n" + PACTL)
        card.find(ToggleButton)[2].click()
        scale, = card.find(Scale)
        assert scale.get_value() == 70 and card.find(ToggleButton)[0].get_active()
    open_card(sound, tk, act)
    assert not [c for c in common.fake_bin.calls("pactl")
                if c[0] in ("set-sink-volume", "set-sink-mute")]


@pytest.mark.parametrize("program", ["desk-bluetooth.py", "desk-notifications.py", "desk-cast.py"])
def test_cards_as_programs_open_nothing_when_locked(common, tk, program, monkeypatch):
    import runpy
    import sys
    common.locked = True
    monkeypatch.setattr(sys, "argv", [program])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(DESK / program), run_name="__main__")
    assert exit_.value.code in (None, 0) and tk.windows == []


def test_notifications_card_scrolls_only_when_there_are_many(notes, tk):
    bus = Daemon([note(n) for n in range(1, 4)])
    card, _box = notes_card(notes, tk, bus)
    assert card.scroller.called("set_policy")[-1] == ("never", "never")
    assert card.scroller.called("set_min_content_height")[-1] == (0,)
    bus.items = [note(n) for n in range(1, 8)]
    card.refresh()
    assert card.scroller.called("set_policy")[-1] == ("never", "automatic")
    assert card.scroller.called("set_min_content_height")[-1] == (notes.SCROLL_HEIGHT,)


def test_daemon_lets_its_own_call_and_the_bus_s_answer_through(daemon):
    """The filter sees outgoing messages too: dropping them lost BecomeMonitor itself."""
    out = Message(1, "BecomeMonitor")
    assert daemon.on_message(None, out, False) is out
    answer = Message(2, sender="org.freedesktop.DBus", reply_serial=1)
    assert daemon.on_message(None, answer, True) is answer
    assert daemon.store.items == {} and daemon.watcher.pending == {}


# ===== desk-cast.py =====

CAST_FLAGS = types.SimpleNamespace(DBusCallFlags=types.SimpleNamespace(NONE=0, NO_AUTO_START=1),
                                   DBusSignalFlags=types.SimpleNamespace(NONE=0))


class Schwupp:
    """A stand-in for the session bus with Schwupp's de.cais.Schwupp.Cast1 on it."""

    def __init__(self, props, fail=(), hold=False):
        self.props = props
        self.fail = set(fail)
        # hold: Schwupp is still starting, its answers to GetAll wait in held
        self.hold = hold
        self.held = []
        self.subscriptions = []
        self.unsubscribed = []
        self.calls = []
        self.pending = []

    def call(self, name, path, interface, method, params, reply_type, flags, timeout, cancel,
             done):
        if method == "GetAll":
            self.calls.append((name, path, interface, method, params.unpack()))
            if self.hold:
                self.held.append(done)
            else:
                self.answer(done)
            return
        self.calls.append((method, params.unpack() if params else None, flags, timeout))
        if done:
            self.pending.append((method, done))

    def answer(self, done):
        done(self, "unavailable" if "GetAll" in self.fail else Reply(dict(self.props)))

    def call_finish(self, result):
        if result == "failed":
            raise GLib.Error("No such device")
        if result == "unavailable":
            raise GLib.Error("The name is not activatable")
        return result

    def signal_subscribe(self, *args):
        self.subscriptions.append(args)
        return len(self.subscriptions)

    def signal_unsubscribe(self, subscription):
        self.unsubscribed.append(subscription)

    def methods(self):
        return [c[0] for c in self.calls if c[0] != "de.cais.Schwupp"]


def cast_props(**changes):
    props = {
        "DesktopAvailable": True, "Discovering": True, "State": "idle", "Source": "",
        "ActiveDevice": "", "Error": "",
        "Devices": [("cast:lg", "Living Room", "Chromecast", "video-display-symbolic"),
                    ("airplay:tv", "bedroom tv", "AirPlay", ""),
                    ("sonos:1", "Kitchen", "Sonos", "audio-speakers-symbolic")],
        "Actions": {"cast:lg": ["mirror", "youtube", "desktop"], "airplay:tv": ["mirror", "desktop"],
                    "sonos:1": []},
    }
    props.update(changes)
    return props


@pytest.fixture
def cast(common, tk):
    common.fake_bin.stub("pkill")
    return load_script(DESK / "desk-cast.py", "desk_cast_window_under_test")


def cast_card(mod, tk, bus):
    card = mod.CastCard(tk.gtk, CAST_FLAGS, GLib, bus)
    box, header = tk.gtk.Box(), tk.gtk.Box()
    card.build(box, header)
    return card, box


def test_cast_card_lists_the_tvs_that_can_show_the_desktop(cast, tk):
    bus = Schwupp(cast_props())
    card, _box = cast_card(cast, tk, bus)
    # Speakers and TVs without the desktop are not offered; by name, whatever the case
    assert labels(card.list) == ["bedroom tv", "AirPlay", "Living Room", "Chromecast"]
    assert [b.get_label() for b in card.list.find(Button)] == ["Stream", "Stream"]
    icons = [w.icon_name for w in card.list.walk() if "icon_name" in vars(w)]
    assert icons == ["video-display-symbolic", "video-display-symbolic"]
    # Schwupp's properties, its search (it may start for it) and its changes while the card is open
    assert bus.calls[0][2:] == ("org.freedesktop.DBus.Properties", "GetAll",
                                ("de.cais.Schwupp.Cast1",))
    assert ("StartDiscovery", None, 0, cast.CALL_TIMEOUT_MS) in bus.calls
    assert bus.subscriptions[0][:4] == ("de.cais.Schwupp", "org.freedesktop.DBus.Properties",
                                        "PropertiesChanged", "/de/cais/Schwupp/Cast")


def test_cast_card_streams_the_desktop_to_a_tv(cast, common, tk):
    bus = Schwupp(cast_props())
    card, _box = cast_card(cast, tk, bus)
    card.list.find(Button)[1].click()
    assert bus.calls[-1] == ("ConnectDesktop", ("cast:lg",), 0, cast.CALL_TIMEOUT_MS)
    bus.props.update(ActiveDevice="cast:lg", Source="desktop", State="connecting")
    method, done = bus.pending[-1]
    done(bus, "ok")
    assert labels(card.list)[2:] == ["Living Room", "Connecting…"]
    assert [b.get_label() for b in card.list.find(Button)] == ["Stream", "Stop"]
    assert ["-RTMIN+11", "-x", "waybar"] in common.fake_bin.calls("pkill")
    bus.props["State"] = "starting"
    card.refresh()
    assert labels(card.list)[3] == "Starting…"


def test_cast_card_stops_the_tv_that_shows_the_desktop(cast, tk):
    bus = Schwupp(cast_props(ActiveDevice="airplay:tv", Source="desktop", State="streaming"))
    card, _box = cast_card(cast, tk, bus)
    title = card.list.find(Label)[0]
    assert labels(card.list)[:2] == ["bedroom tv", "Showing the desktop"]
    assert "desk-unread" in title.classes
    stop = card.list.find(Button)[0]
    assert stop.get_label() == "Stop"
    stop.click()
    # Stopping never starts Schwupp
    assert bus.calls[-1] == ("Disconnect", None, 1, cast.CALL_TIMEOUT_MS)


def test_cast_card_shows_a_tv_busy_with_something_else(cast, tk):
    bus = Schwupp(cast_props(ActiveDevice="cast:lg", Source="screen", State="streaming"))
    card, _box = cast_card(cast, tk, bus)
    assert labels(card.list)[2:] == ["Living Room", "In use"]
    # A tap takes the TV over for the desktop
    card.list.find(Button)[1].click()
    assert bus.calls[-1][:2] == ("ConnectDesktop", ("cast:lg",))


def test_cast_card_takes_the_pin_the_tv_shows(cast, tk):
    from desk_fake_gtk3 import Entry
    bus = Schwupp(cast_props(ActiveDevice="airplay:tv", Source="desktop", State="pin"))
    card, box = cast_card(cast, tk, bus)
    assert labels(card.list)[1] == "Enter the PIN shown on the TV"
    entry, = card.list.find(Entry)
    assert entry.focused and entry.called("set_input_purpose") == [("digits",)]
    # The card asks for the keyboard (layer surfaces get none by themselves)
    assert ("shell", "set_keyboard_mode", None, ("on-demand",)) in tk.log
    entry.text = "  "
    entry.emit("activate")
    assert "SubmitPin" not in bus.methods()
    entry.text = "12"
    entry.emit("changed")
    # A change Schwupp reports builds the rows anew: what was typed stays
    card.refresh()
    entry, = card.list.find(Entry)
    assert entry.get_text() == "12"
    entry.text = "1234"
    entry.emit("changed")
    ok = [b for b in card.list.find(Button) if b.get_label() == "OK"][0]
    ok.click()
    assert bus.calls[-1] == ("SubmitPin", ("1234",), 1, cast.CALL_TIMEOUT_MS)
    assert card.pin == ""


def test_cast_card_without_schwupp_or_without_the_desktop(cast, tk):
    bus = Schwupp(cast_props(), fail={"GetAll"})
    card, box = cast_card(cast, tk, bus)
    assert labels(card.list) == ["Streaming is not available"]
    assert "StartDiscovery" not in bus.methods()
    box.destroy()
    # Nothing searched, nothing to stop; the signal goes with the card
    assert "StopDiscovery" not in bus.methods() and bus.unsubscribed == [1]
    bus = Schwupp(cast_props(DesktopAvailable=False))
    card, _box = cast_card(cast, tk, bus)
    assert labels(card.list) == ["Streaming is not available"]


def test_cast_card_while_searching_and_after(cast, tk):
    bus = Schwupp(cast_props(Devices=[], Actions={}))
    card, _box = cast_card(cast, tk, bus)
    assert labels(card.list) == ["Looking for TVs…"]
    bus.props.update(Discovering=False, Error="The TV did not answer")
    card.refresh()
    assert labels(card.list) == ["No TVs found", "The TV did not answer"]


def test_cast_card_opens_at_once_while_schwupp_starts(cast, tk):
    from desk_fake_gtk3 import Widget
    # Schwupp starts through D-Bus activation on the first click: seconds on the phone
    bus = Schwupp(cast_props(), hold=True)
    card, _box = cast_card(cast, tk, bus)
    spinner, = [w for w in card.list.walk() if type(w) is Widget and w.called("start")]
    assert labels(card.list) == ["Looking for TVs…"] and card.list.shown
    assert card.list.find(Button) == [] and "StartDiscovery" not in bus.methods()
    # A change Schwupp reports before its answer waits for that answer
    changed = GLib.Variant("(sa{sv}as)", ("de.cais.Schwupp.Cast1",
                                          {"State": GLib.Variant("s", "idle")}, []))
    card.on_changed(None, None, None, None, "PropertiesChanged", changed)
    assert labels(card.list) == ["Looking for TVs…"] and len(bus.held) == 1
    bus.answer(bus.held.pop())
    assert labels(card.list) == ["bedroom tv", "AirPlay", "Living Room", "Chromecast"]
    assert ("StartDiscovery", None, 0, cast.CALL_TIMEOUT_MS) in bus.calls
    # Its search answers too: once searching, the card does not start it again
    bus.hold = False
    _method, done = bus.pending[-1]
    done(bus, "ok")
    assert bus.methods().count("StartDiscovery") == 1


def test_cast_card_closed_before_schwupp_answers(cast, tk):
    bus = Schwupp(cast_props(), hold=True)
    card, box = cast_card(cast, tk, bus)
    box.destroy()
    shown = list(card.list.children)
    bus.answer(bus.held.pop())
    # Nothing searched, nothing drawn into the card that is gone, nothing to stop
    assert card.list.children == shown
    assert "StartDiscovery" not in bus.methods() and "StopDiscovery" not in bus.methods()
    # A call that answers after the card went does not ask Schwupp again
    card.call("Disconnect", start=False)
    loads = len(bus.calls)
    bus.pending[-1][1](bus, "ok")
    assert len(bus.calls) == loads


def test_cast_card_takes_the_values_schwupp_sends(cast, common, tk):
    bus = Schwupp(cast_props())
    card, _box = cast_card(cast, tk, bus)
    loads = len(bus.calls)
    # The new values come with the signal: the rows change without asking Schwupp
    changed = GLib.Variant("(sa{sv}as)", ("de.cais.Schwupp.Cast1", {
        "ActiveDevice": GLib.Variant("s", "cast:lg"), "Source": GLib.Variant("s", "desktop"),
        "State": GLib.Variant("s", "streaming")}, []))
    card.on_changed(None, None, None, None, "PropertiesChanged", changed)
    assert labels(card.list)[2:] == ["Living Room", "Showing the desktop"]
    assert len(bus.calls) == loads
    assert ["-RTMIN+11", "-x", "waybar"] in common.fake_bin.calls("pkill")
    # A property only named as changed (invalidated) is asked for
    gone = GLib.Variant("(sa{sv}as)", ("de.cais.Schwupp.Cast1", {}, ["Devices"]))
    bus.props.update(Devices=[], Actions={}, Discovering=False)
    card.on_changed(None, None, None, None, "PropertiesChanged", gone)
    assert labels(card.list) == ["No TVs found"]
    # Schwupp switching the desktop off
    off = GLib.Variant("(sa{sv}as)", ("de.cais.Schwupp.Cast1",
                                      {"DesktopAvailable": GLib.Variant("b", False)}, []))
    card.on_changed(None, None, None, None, "PropertiesChanged", off)
    assert labels(card.list) == ["Streaming is not available"]


def test_cast_card_follows_schwupp_and_stops_searching_when_it_goes(cast, common, tk):
    bus = Schwupp(cast_props())
    card, box = cast_card(cast, tk, bus)
    loads = len(bus.calls)
    changed = GLib.Variant("(sa{sv}as)", ("de.cais.Schwupp.Cast1", {}, []))
    other = GLib.Variant("(sa{sv}as)", ("org.gtk.Application", {}, []))
    card.on_changed(None, None, None, None, "PropertiesChanged", other)
    assert len(bus.calls) == loads
    bus.props["Devices"] = bus.props["Devices"][:1]
    card.on_changed(None, None, None, None, "PropertiesChanged", changed)
    assert labels(card.list) == ["Living Room", "Chromecast"]
    assert ["-RTMIN+11", "-x", "waybar"] in common.fake_bin.calls("pkill")
    box.destroy()
    assert bus.unsubscribed == [1]
    assert bus.calls[-1] == ("StopDiscovery", None, 1, cast.CALL_TIMEOUT_MS)


def test_cast_card_reports_a_failed_call(cast, tk, capsys):
    bus = Schwupp(cast_props())
    card, _box = cast_card(cast, tk, bus)
    card.list.find(Button)[0].click()
    _method, done = bus.pending[-1]
    done(bus, "failed")
    assert "cast ConnectDesktop: No such device" in capsys.readouterr().out


def test_cast_card_status_of_an_unknown_state(cast):
    props = cast_props(ActiveDevice="cast:lg", Source="desktop", State="paused")
    assert cast.tv_status(props, "cast:lg", "Chromecast") == "Chromecast"
    assert cast.streaming_here(props, "cast:lg")
    assert not cast.streaming_here(dict(props, State="idle"), "cast:lg")


def test_cast_main_builds_the_card(cast, common, tk, monkeypatch):
    bus = Schwupp(cast_props())
    gio = __import__("gi.repository", fromlist=["Gio"]).Gio
    monkeypatch.setattr(gio, "bus_get_sync", lambda *a: bus)
    card = open_card(cast, tk, lambda card: None)
    assert labels(card)[0] == "Stream to a TV"
    settings = [b for b in card.find(Button)][-1]
    assert settings.get_label() == "Streaming Settings"
    started = fakes.recorder()
    monkeypatch.setattr(common, "start_in_scope", started)
    settings.click()
    assert started.calls == [("gnome-control-center", ["gnome-control-center", "streaming"])]
    common.locked = True
    tk.windows.clear()
    cast.main()
    assert tk.windows == []
