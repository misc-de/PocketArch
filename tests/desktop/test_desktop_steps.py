# plinius-steps: the daemon that counts the steps of each day from sensor-proxy-bridge's step
# counter (what the counter grew by, a new boot, a counter that fell, counting switched off and on,
# storing). The steps show in GNOME Settings (tests/gcc/test_gcc_steps.py). The buses and the
# settings are fakes, the file lives in tmp_path.

import datetime
import json
import os
import stat

import pytest
from gi.repository import Gio, GLib

from conftest import PKG, load_script
from desktop_fakes import FakeGLib, Proxy
from desktop_mainrun import run_as_main

DIR = PKG / "pocketarch-steps"
DAEMON = DIR / "plinius-steps-daemon.py"
BOOT = "11111111-2222-3333-4444-555555555555"


class Settings:
    def __init__(self, **values):
        self.values = dict({"count": True, "goal": 8000}, **values)
        self.handlers, self.bound = [], []

    def get_boolean(self, key):
        return self.values[key]

    get_uint = get_boolean

    def set_boolean(self, key, value):
        self.values[key] = value
        for signal, handler in list(self.handlers):
            if signal in ("changed", f"changed::{key}"):
                handler(self, key)

    set_uint = set_boolean

    def connect(self, signal, handler):
        self.handlers.append((signal, handler))

    def bind(self, *args):
        self.bound.append(args)


# ---------------------------------------------------------------------------------------------------------------
# The daemon
# ---------------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def dmod():
    return load_script(DAEMON, "plinius_steps_daemon_under_test")


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "share" / "plinius-steps" / "steps.json")


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


def stored(path):
    with open(path) as f:
        return json.load(f)


def test_boot_id(dmod, tmp_path):
    (tmp_path / "boot_id").write_text(BOOT + "\n")
    assert dmod.boot_id(str(tmp_path / "boot_id")) == BOOT
    assert dmod.boot_id(str(tmp_path / "missing")) == ""


@pytest.mark.parametrize("key, ok", [("2026-12-11", True), ("2026-2-1", False), ("2026-02-30", False),
                                     ("today", False), (None, False)])
def test_valid_day(dmod, key, ok):
    assert dmod.valid_day(key) is ok


@pytest.mark.parametrize("value, ok", [(0, True), (12000, True), (-1, False), (True, False), (1.5, False),
                                       ("5", False)])
def test_valid_steps(dmod, value, ok):
    assert dmod.valid_steps(value) is ok


def test_today_is_iso(dmod):
    assert dmod.today() == datetime.date.today().isoformat()


@pytest.mark.parametrize("content", [None, "not json", "[1, 2]", {"days": [1]}])
def test_store_starts_empty_without_a_usable_file(dmod, path, content):
    if content is not None:
        write(path, content)
    s = dmod.Store(path, BOOT)
    assert s.days == {} and s.count is None


def test_store_keeps_the_good_days_and_the_count_of_this_boot(dmod, path):
    write(path, {"boot": BOOT, "count": 500,
                 "days": {"2026-12-10": 9000, "2026-12-11": 120, "bad": 5, "2026-12-09": -3, "2026-12-08": True}})
    s = dmod.Store(path, BOOT)
    assert s.days == {"2026-12-10": 9000, "2026-12-11": 120}
    assert s.count == 500
    # Another boot: the counter started anew, the old count means nothing
    assert dmod.Store(path, "another").count is None
    write(path, {"boot": BOOT, "count": "500", "days": {}})
    assert dmod.Store(path, BOOT).count is None


def test_store_adds_what_the_counter_grew_by(dmod, path):
    s = dmod.Store(path, BOOT)
    # The first count of a boot is all steps since the counter started
    assert s.add(40, "2026-12-11") == 40
    assert s.add(100, "2026-12-11") == 60
    assert s.add(100, "2026-12-11") == 0
    assert s.add(-1, "2026-12-11") == 0
    # Past midnight: to the new day
    assert s.add(130, "2026-12-12") == 30
    # The counter fell (the hub was reset): from nothing again
    assert s.add(7, "2026-12-12") == 7
    assert s.days == {"2026-12-11": 100, "2026-12-12": 37}
    assert s.count == 7


def test_store_sync_sets_the_start_only(dmod, path):
    s = dmod.Store(path, BOOT)
    s.sync(1000)
    assert s.count == 1000 and s.days == {}
    s.sync(-1)
    assert s.count == 1000
    assert s.add(1010, "2026-12-11") == 10


def test_store_keeps_a_year(dmod, path):
    s = dmod.Store(path, BOOT)
    start = datetime.date(2025, 1, 1)
    for i in range(dmod.KEEP_DAYS + 5):
        s.add(i + 1, (start + datetime.timedelta(i)).isoformat())
    assert len(s.days) == dmod.KEEP_DAYS
    assert min(s.days) == (start + datetime.timedelta(5)).isoformat()


def test_store_saves_privately_and_loads_again(dmod, path):
    s = dmod.Store(path, BOOT)
    s.add(250, "2026-12-11")
    s.save()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
    assert stored(path) == {"boot": BOOT, "count": 250, "days": {"2026-12-11": 250}}
    assert not os.path.exists(path + ".tmp")
    again = dmod.Store(path, BOOT)
    assert again.days == s.days and again.count == 250
    again.clear()
    assert again.days == {} and again.count == 250


class SystemBus:
    """The system bus with sensor-proxy-bridge on it."""

    def __init__(self, has=True, fail=()):
        self.calls, self.subs, self.has, self.fail = [], [], has, set(fail)

    def signal_subscribe(self, sender, iface, member, path, arg0, flags, callback):
        self.subs.append((sender, iface, member, path, callback))
        return 1

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancellable):
        assert name == "net.hadess.SensorProxy" and path == "/net/hadess/SensorProxy/Steps"
        self.calls.append(("Get",) + params.unpack() if method == "Get" else method)
        if method in self.fail:
            raise GLib.Error(f"{method} failed")
        if method == "Get":
            return GLib.Variant("(v)", (GLib.Variant("b", self.has),))
        return None

    def steps(self, count):
        """The bridge sends a count."""
        for sender, iface, member, path, callback in self.subs:
            callback(self, ":1.9", path, iface, member, GLib.Variant("(x)", (count,)))


class SessionBus:
    def __init__(self):
        self.signals, self.objects = [], []

    def emit_signal(self, dest, path, iface, name, params):
        self.signals.append((dest, path, iface, name, params.unpack()))

    def register_object(self, path, info, call, get, set_):
        self.objects.append((path, info.name, call, get))
        return 1


class Loop:
    def __init__(self):
        self.quit_called = 0
        self.ran = 0

    def quit(self):
        self.quit_called += 1

    def run(self):
        self.ran += 1


class Invocation:
    def __init__(self):
        self.value = self.error = None

    def return_value(self, value):
        self.value = value

    def return_dbus_error(self, name, message):
        self.error = (name, message)


@pytest.fixture
def daemon(dmod, path, monkeypatch):
    glib = FakeGLib()
    watches = []
    gio = Proxy(Gio, bus_watch_name_on_connection=lambda *a: watches.append(a) or 3)
    monkeypatch.setattr(dmod, "GLib", glib)
    monkeypatch.setattr(dmod, "Gio", gio)
    monkeypatch.setattr(dmod, "today", lambda: "2026-12-11")

    def make(settings=None, bus=None, store=None):
        bus = bus or SystemBus()
        d = dmod.Daemon(store or dmod.Store(path, BOOT), settings or Settings(), bus, Loop())
        d.glib, d.watches = glib, watches
        session = SessionBus()
        d.on_session(session, "org.plinius.Steps1")
        return d, bus, session
    return make


def appear(d, bus):
    """The bridge's name appears on the system bus."""
    appeared = d.watches[-1][3]
    appeared(bus, "net.hadess.SensorProxy", ":1.9")


def test_daemon_claims_when_the_bridge_appears(daemon):
    d, bus, session = daemon()
    assert d.watches[-1][1] == "net.hadess.SensorProxy"
    assert bus.subs[0][:4] == ("net.hadess.SensorProxy", "org.plinius.SensorProxyBridge.Steps", "Steps",
                               "/net/hadess/SensorProxy/Steps")
    assert session.objects[0][:2] == ("/org/plinius/Steps1", "org.plinius.Steps1")
    appear(d, bus)
    assert bus.calls == [("Get", "org.plinius.SensorProxyBridge.Steps", "HasSteps"), "ClaimSteps"]
    assert d.claimed and d.has_sensor
    assert session.signals == [(None, "/org/plinius/Steps1", "org.freedesktop.DBus.Properties",
                                "PropertiesChanged", ("org.plinius.Steps1", {"HasSensor": True}, []))]


def test_daemon_counts_signals_and_saves_a_minute_later(daemon, path):
    d, bus, session = daemon()
    bus.steps(5)            # before the claim: not ours
    assert d.store.days == {}
    appear(d, bus)
    bus.steps(120)
    bus.steps(150)
    bus.steps(150)          # no new step: nothing to tell
    changed = [s[4] for s in session.signals if s[3] == "Changed"]
    assert changed == [("2026-12-11", 120), ("2026-12-11", 150)]
    # One timer for both changes
    timers = d.glib.of_kind("seconds")
    assert len(timers) == 1 and d.glib.sources[timers[0]][1] == 60
    assert not os.path.exists(path)
    d.glib.fire(timers[0])
    assert stored(path)["days"] == {"2026-12-11": 150}
    assert d.save_id == 0 and not d.dirty


def test_daemon_without_a_counter(daemon):
    d, bus, session = daemon(bus=SystemBus(has=False))
    appear(d, bus)
    assert bus.calls == [("Get", "org.plinius.SensorProxyBridge.Steps", "HasSteps")]
    assert not d.claimed and not d.has_sensor
    assert session.signals == []


def test_daemon_bridge_that_cannot_be_asked(daemon, capsys):
    d, bus, session = daemon(bus=SystemBus(fail={"Get"}))
    appear(d, bus)
    assert not d.has_sensor and not d.claimed
    assert "no step counter: Get failed" in capsys.readouterr().err


def test_daemon_claim_that_fails(daemon, capsys):
    d, bus, session = daemon(bus=SystemBus(fail={"ClaimSteps"}))
    appear(d, bus)
    assert d.has_sensor and not d.claimed
    assert "ClaimSteps: ClaimSteps failed" in capsys.readouterr().err


def test_daemon_bridge_gone_and_back(daemon):
    d, bus, session = daemon()
    appear(d, bus)
    d.watches[-1][4](bus, "net.hadess.SensorProxy")
    assert not d.claimed and not d.has_sensor
    assert session.signals[-1][4] == ("org.plinius.Steps1", {"HasSensor": False}, [])
    bus.steps(50)
    assert d.store.days == {}
    appear(d, bus)
    assert bus.calls.count("ClaimSteps") == 2 and d.claimed


def test_daemon_switched_off_and_on(daemon):
    settings = Settings()
    d, bus, session = daemon(settings=settings)
    appear(d, bus)
    bus.steps(100)
    settings.set_boolean("count", False)
    assert bus.calls[-1] == "ReleaseSteps" and not d.claimed
    bus.steps(400)          # someone else kept it running: not ours
    settings.set_boolean("count", False)
    assert bus.calls.count("ReleaseSteps") == 1
    settings.set_boolean("count", True)
    assert bus.calls[-1] == "ClaimSteps"
    # The bridge's count at the claim only sets the start
    bus.steps(400)
    assert d.store.days == {"2026-12-11": 100} and d.store.count == 400
    bus.steps(430)
    assert d.store.days == {"2026-12-11": 130}


def test_daemon_off_from_the_start(daemon):
    d, bus, session = daemon(settings=Settings(count=False))
    appear(d, bus)
    assert "ClaimSteps" not in bus.calls and d.has_sensor


def test_daemon_session_methods(daemon, path):
    d, bus, session = daemon()
    appear(d, bus)
    bus.steps(300)
    call, get = session.objects[0][2], session.objects[0][3]
    inv = Invocation()
    call(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "GetDays", None, inv)
    assert inv.value.unpack() == ({"2026-12-11": 300},)
    inv = Invocation()
    call(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "Clear", None, inv)
    assert inv.value is None and inv.error is None
    assert stored(path)["days"] == {} and d.store.count == 300
    assert session.signals[-1][3:] == ("Changed", ("2026-12-11", 0))
    inv = Invocation()
    call(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "Reset", None, inv)
    assert inv.error == ("org.freedesktop.DBus.Error.UnknownMethod", "Reset")
    assert get(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "HasSensor").unpack() is True
    assert get(session, ":1.20", "/org/plinius/Steps1", "org.plinius.Steps1", "Other") is None


def test_daemon_save_failure_keeps_it_dirty(daemon, path, capsys):
    d, bus, session = daemon()
    appear(d, bus)
    bus.steps(10)
    os.makedirs(os.path.dirname(path))
    os.mkdir(path + ".tmp")     # the file cannot be written
    d.save()
    assert d.dirty and "cannot save" in capsys.readouterr().err
    d.dirty = False
    d.save()                    # nothing changed: nothing written


def test_daemon_stop_saves_and_releases(daemon, path):
    d, bus, session = daemon()
    appear(d, bus)
    bus.steps(77)
    timer = d.save_id
    d.stop()
    assert timer in d.glib.removed and d.save_id == 0
    assert stored(path)["count"] == 77
    assert bus.calls[-1] == "ReleaseSteps" and not d.claimed
    # Nothing claimed, nothing pending: stopping again does nothing
    d.stop()
    assert bus.calls.count("ReleaseSteps") == 1


def test_daemon_signals_wait_for_the_session(dmod, path, monkeypatch):
    monkeypatch.setattr(dmod, "Gio", Proxy(Gio, bus_watch_name_on_connection=lambda *a: 3))
    d = dmod.Daemon(dmod.Store(path, BOOT), Settings(), SystemBus(), Loop())
    d.set_has_sensor(True)
    d.emit_changed("2026-12-11")
    assert d.has_sensor


def test_daemon_name_lost_quits(daemon, capsys):
    d, bus, session = daemon()
    d.on_name_lost(session, "org.plinius.Steps1")
    assert d.loop.quit_called == 1
    assert "lost org.plinius.Steps1" in capsys.readouterr().err


class MainFakes:
    """Gio and GLib for main(): the buses, the settings, the loop."""

    def __init__(self, system_fails=False):
        self.system = SystemBus()
        self.owned, self.unowned, self.signals = [], [], []
        self.loop = Loop()
        fakes = self

        def bus_get_sync(kind):
            if system_fails:
                raise GLib.Error("no bus")
            assert kind == Gio.BusType.SYSTEM
            return fakes.system

        def own(kind, name, flags, acquired, name_acquired, lost):
            fakes.owned.append((kind, name))
            return 9

        self.gio = Proxy(Gio, bus_get_sync=bus_get_sync, bus_own_name=own,
                         bus_unown_name=lambda i: fakes.unowned.append(i),
                         bus_watch_name_on_connection=lambda *a: 3,
                         Settings=Proxy(Gio.Settings, new=lambda schema: Settings()))
        self.glib = Proxy(GLib, MainLoop=lambda: fakes.loop,
                          unix_signal_add=lambda prio, signum, fn: fakes.signals.append(fn))


def test_daemon_main(dmod, monkeypatch, tmp_path):
    f = MainFakes()
    monkeypatch.setattr(dmod, "Gio", f.gio)
    monkeypatch.setattr(dmod, "GLib", f.glib)
    monkeypatch.setattr(dmod, "FILE", str(tmp_path / "steps.json"))
    assert dmod.main() == 0
    assert f.owned == [(Gio.BusType.SESSION, "org.plinius.Steps1")] and f.unowned == [9]
    assert f.loop.ran == 1 and len(f.signals) == 2
    assert f.signals[0]() is False and f.loop.quit_called == 1


def test_daemon_main_without_system_bus(dmod, monkeypatch, capsys):
    f = MainFakes(system_fails=True)
    monkeypatch.setattr(dmod, "Gio", f.gio)
    assert dmod.main() == 1
    assert "no system bus: no bus" in capsys.readouterr().err


def test_daemon_runs_as_a_program(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    f = MainFakes()
    assert run_as_main(DAEMON, Gio=f.gio, GLib=f.glib) == 0
    assert f.loop.ran == 1


# ---------------------------------------------------------------------------------------------------------------
# The package
# ---------------------------------------------------------------------------------------------------------------

def test_units_and_activation():
    unit = (DIR / "plinius-steps.service").read_text()
    assert "BusName=org.plinius.Steps1" in unit and "python3 -I /usr/lib/plinius-steps/plinius-steps-daemon" in unit
    activation = (DIR / "org.plinius.Steps1.service").read_text()
    assert "SystemdService=plinius-steps.service" in activation
    pkgbuild = (DIR / "PKGBUILD").read_text()
    assert "default.target.wants/plinius-steps.service" in pkgbuild
    # No app of its own: the steps are a page of GNOME Settings, whose launcher names the service for
    # GNOME Usage
    assert not list(DIR.glob("*.desktop")) and not list(DIR.glob("*.po"))
    assert "X-Usage-Services=plinius-steps.service;" in (
        PKG / "pocketarch-gnome-control-center" / "gnome-steps-panel.desktop").read_text()
