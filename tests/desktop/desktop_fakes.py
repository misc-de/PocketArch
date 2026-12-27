# Fakes shared by the tests of the UI programs (tests/desktop).
#
# GTK 3 and GTK 4 cannot both be loaded into one process, and the whole test run is one process.
# So the toolkit namespaces (Gtk, Gdk, Adw, GtkLayerShell, Gsk, the Evolution libraries) are
# replaced by permissive stand-ins while a program is imported; GLib, Gio, Pango, Graphene and
# cairo stay real. Nothing here opens a window or talks to a bus.

import os
import sys
import types

import gi
import pytest
from gi.repository import GLib

from conftest import load_script

TOOLKITS = ("Gtk", "Gdk", "Adw", "GtkLayerShell", "Gsk")


class Stub:
    """Takes any use: attributes and calls give more stubs, so widget code runs without GTK."""

    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Stub()

    def __call__(self, *args, **kwargs):
        return Stub()

    def __iter__(self):
        return iter(())


class _Meta(type):
    """Class attributes of a fake namespace are classes again (Gtk.Window, Gtk.Align.END ...),
    created on first use and then the same object, so comparisons by identity work."""

    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        sub = _Meta(name, (Stub,), {})
        setattr(cls, name, sub)
        return sub


def namespace(name):
    return _Meta(name, (Stub,), {})


def load_gui(path, name, fakes=TOOLKITS, **extra):
    """Import a program with the toolkit namespaces faked; extra=namespace objects to use for
    other names (e.g. EBook=...). The module keeps its fakes after the import."""
    names = dict({n: namespace(n) for n in fakes}, **extra)
    with pytest.MonkeyPatch.context() as mp:
        real = gi.require_version
        # The real namespaces still get their version (no "imported without a version" warning)
        mp.setattr(gi, "require_version",
                   lambda ns, version: None if ns in names else real(ns, version))
        repository = sys.modules["gi.repository"]
        for n, obj in names.items():
            mp.setattr(repository, n, obj, raising=False)
            mp.setitem(sys.modules, "gi.repository." + n, obj)
        return load_script(path, name)


class Proxy:
    """A module with some attributes replaced, everything else from the real one."""

    def __init__(self, real, **overrides):
        self._real = real
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(self._real, name)


class FakeGLib(Proxy):
    """GLib with a hand-driven clock and main loop sources: nothing waits, nothing runs by
    itself. fire(id) runs a source like the main loop would."""

    def __init__(self, **overrides):
        super().__init__(GLib, **overrides)
        self.sources = {}
        self.next_id = 1
        self.now_us = 1_000_000_000
        self.removed = []
        self.slept = []

    def _add(self, kind, interval, func, args):
        if not isinstance(interval, (int, float)) or isinstance(interval, bool):
            # as the real GLib: "Must be number, not re.Pattern" (a constant shadowed by another of its name)
            raise TypeError(f"Must be number, not {type(interval).__name__}")
        sid = self.next_id
        self.next_id += 1
        self.sources[sid] = (kind, interval, func, args)
        return sid

    def timeout_add(self, interval, func, *args, **_kw):
        return self._add("timeout", interval, func, args)

    def timeout_add_seconds(self, interval, func, *args, **_kw):
        return self._add("seconds", interval, func, args)

    def idle_add(self, func, *args, **_kw):
        return self._add("idle", 0, func, args)

    def child_watch_add(self, _priority, pid, func, *args):
        return self._add("child", pid, func, args)

    def source_remove(self, sid):
        self.removed.append(sid)
        return self.sources.pop(sid, None) is not None

    def get_monotonic_time(self):
        return self.now_us

    def usleep(self, us):
        self.slept.append(us)

    def advance_ms(self, ms):
        self.now_us += int(ms * 1000)

    def of_kind(self, kind):
        return [sid for sid, s in self.sources.items() if s[0] == kind]

    def fire(self, sid, *extra):
        kind, interval, func, args = self.sources[sid]
        keep = func(*extra, *args)
        if not keep and sid in self.sources:
            del self.sources[sid]
        return keep


class Invocation:
    """A D-Bus method invocation that records its answer."""

    def __init__(self):
        self.value = self.error = None
        self.answered = 0

    def return_value(self, value):
        self.value = value
        self.answered += 1

    def return_dbus_error(self, name, message):
        self.error = (name, message)
        self.answered += 1


def gerror(message="failed"):
    return GLib.Error(message)


def recorder():
    """A callable that records its calls: rec.calls is a list of argument tuples."""
    calls = []

    def rec(*args, **kwargs):
        calls.append(args)
    rec.calls = calls
    return rec


def as_module(**attrs):
    return types.SimpleNamespace(**attrs)


class Logind:
    """The system bus as far as the lock state goes: the session in front on seat0, its user and
    its LockedHint. locked: True, False, or an exception for a logind that does not answer."""

    def __init__(self, locked=False, uid=None, path="/org/freedesktop/login1/session/_32"):
        self.locked, self.uid, self.path = locked, os.getuid() if uid is None else uid, path
        self.subscriptions = []

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        assert (name, iface, method) == ("org.freedesktop.login1",
                                         "org.freedesktop.DBus.Properties", "Get")
        if isinstance(self.locked, Exception):
            raise self.locked
        if path == "/":  # no session in front (a login prompt): logind has no such object
            raise GLib.Error("Unknown object '/'")
        value = {
            ("/org/freedesktop/login1/seat/seat0", "org.freedesktop.login1.Seat",
             "ActiveSession"): GLib.Variant("(so)", ("" if self.path == "/" else "2", self.path)),
            (self.path, "org.freedesktop.login1.Session", "User"):
                GLib.Variant("(uo)", (self.uid, "/org/freedesktop/login1/user/_1")),
            (self.path, "org.freedesktop.login1.Session", "LockedHint"):
                GLib.Variant("b", self.locked),
        }[(path, *params.unpack())]
        return GLib.Variant("(v)", (value,))

    def signal_subscribe(self, *args):
        self.subscriptions.append(args)
        return len(self.subscriptions)

    def change(self, **properties):
        """logind's PropertiesChanged of a session, to everyone who subscribed to it."""
        params = GLib.Variant("(sa{sv}as)", (
            "org.freedesktop.login1.Session",
            {k: GLib.Variant("b", v) for k, v in properties.items()}, []))
        for sender, iface, member, path, arg0, _flags, handler in self.subscriptions:
            if member != "PropertiesChanged":
                continue
            assert (sender, iface, arg0) == (
                "org.freedesktop.login1", "org.freedesktop.DBus.Properties",
                "org.freedesktop.login1.Session") and path in (None, self.path)
            handler(self, ":1.2", self.path, iface, member, params)


# How the phone can look to a program that asks whether it is locked: (Logind's arguments, locked).
# GetActive of org.gnome.ScreenSaver says "not active" in every one of them: the display is on.
LOCK_STATES = {
    "unlocked": ({"locked": False}, False),
    "lock screen lit": ({"locked": True}, True),
    "logind silent": ({"locked": GLib.Error("timeout")}, True),
    "another user in front": ({"locked": False, "uid": os.getuid() + 1}, True),
    "login prompt in front": ({"locked": False, "path": "/"}, True),
}
