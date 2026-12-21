# plinius-desktop-fullscreen: GNOME's nested shell (mutter-devkit) fullscreen on the monitor,
# asked of phoc through wlr-foreign-toplevel-management. pywayland's display, registry, outputs
# and toplevel handles are fakes that answer like phoc: globals in the first round, the screens'
# names in the second, windows while the helper waits.

import os
import subprocess
import sys
import types

import pytest

from conftest import PKG, load_script

TOOL = PKG / "pocketarch-desktop" / "plinius-desktop-fullscreen"


@pytest.fixture(scope="module")
def mod():
    return load_script(TOOL, "plinius_desktop_fullscreen_under_test")


class Proxy:
    def __init__(self, kind, log):
        self.kind, self.log = kind, log
        self.dispatcher = {}

    def set_fullscreen(self, output):
        self.log.append(("set_fullscreen", output.name))


class Registry(Proxy):
    """Binds make proxies named by the global's name; they are kept for the later rounds."""

    def __init__(self, log):
        super().__init__("registry", log)
        self.bound = []

    def bind(self, name, cls, version):
        self.log.append(("bind", cls, version))
        proxy = Proxy(cls, self.log)
        proxy.name = name
        self.bound.append(proxy)
        return proxy


class Display:
    """phoc: the globals (name, interface, version) in the first round, the screens' names
    ({global name: screen name}) in the second, then each round the next list of windows
    (their app_ids, None for a window without one)."""

    def __init__(self, globals_, outputs, windows=()):
        self.log = []
        self.globals, self.outputs, self.windows = globals_, outputs, list(windows)
        self.rounds = 0
        self.registry = Registry(self.log)

    def get_registry(self):
        return self.registry

    def flush(self):
        self.log.append("flush")

    def roundtrip(self):
        self.rounds += 1
        bound = self.registry.bound
        if self.rounds == 1:
            for name, interface, version in self.globals:
                self.registry.dispatcher["global"](self.registry, name, interface, version)
        elif self.rounds == 2:
            for proxy in bound:
                if proxy.kind == "output" and proxy.name in self.outputs:
                    proxy.dispatcher["name"](proxy, self.outputs[proxy.name])
        elif self.windows:
            manager = next(proxy for proxy in bound if proxy.kind == "manager")
            for app_id in self.windows.pop(0):
                handle = Proxy("handle", self.log)
                manager.dispatcher["toplevel"](manager, handle)
                if app_id is not None:
                    handle.dispatcher["app_id"](handle, app_id)
                handle.dispatcher["done"](handle)


@pytest.fixture
def phoc():
    return Display


PHOC = [(1, "wl_compositor", 6), (2, "wl_output", 4), (3, "wl_output", 4),
        (4, "zwlr_foreign_toplevel_manager_v1", 3)]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def fullscreen(mod, display, app_id="org.gnome.Mutter.Mdk", output="DP-1"):
    return mod.Fullscreen(display, "output", "manager", app_id, output)


def test_the_window_goes_fullscreen_on_the_monitor(mod, phoc):
    display = phoc(PHOC, {2: "DSI-1", 3: "DP-1"},
                   windows=[["org.gnome.Console"], [None, "org.gnome.Mutter.Mdk"]])
    helper = fullscreen(mod, display)
    clock = Clock()
    assert helper.run(30, clock=clock, sleep=clock.sleep) is True
    # Screens from version 4 on (their names), the manager at most at version 3
    assert [entry for entry in display.log if entry[0] == "bind"] == [
        ("bind", "output", 4), ("bind", "output", 4), ("bind", "manager", 3)]
    # Only the shell's window, on the monitor's screen, once
    assert display.log[-2:] == [("set_fullscreen", 3), "flush"]
    assert sum(1 for entry in display.log if entry[0] == "set_fullscreen") == 1


def test_a_second_window_of_the_shell_stays_as_it_is(mod, phoc):
    display = phoc(PHOC, {2: "DSI-1", 3: "DP-1"},
                   windows=[["org.gnome.Mutter.Mdk", "org.gnome.Mutter.Mdk"]])
    helper = fullscreen(mod, display)
    clock = Clock()
    assert helper.run(30, clock=clock, sleep=clock.sleep) is True
    assert sum(1 for entry in display.log if entry[0] == "set_fullscreen") == 1


def test_an_old_phoc_without_screen_names(mod, phoc):
    # wl_output below version 4 tells no name: never bound, the monitor never found
    display = phoc([(2, "wl_output", 3), (4, "zwlr_foreign_toplevel_manager_v1", 2)], {},
                   windows=[["org.gnome.Mutter.Mdk"]])
    helper = fullscreen(mod, display)
    clock = Clock()
    assert helper.run(1, clock=clock, sleep=clock.sleep) is False
    assert [entry for entry in display.log if entry[0] == "bind"] == [("bind", "manager", 2)]


def test_the_monitor_is_gone(mod, phoc, capsys):
    display = phoc(PHOC, {2: "DSI-1"}, windows=[["org.gnome.Mutter.Mdk"]])
    helper = fullscreen(mod, display)
    clock = Clock()
    assert helper.run(1, clock=clock, sleep=clock.sleep) is False
    assert "no window of org.gnome.Mutter.Mdk on DP-1" in capsys.readouterr().out
    # It waited as long as it was told, a round each 0.2 s
    assert clock.now == pytest.approx(1.0)


def test_phoc_without_foreign_toplevels(mod, phoc, capsys):
    display = phoc([(2, "wl_output", 4)], {2: "DP-1"})
    assert fullscreen(mod, display).run(5) is False
    assert "phoc offers no foreign toplevels" in capsys.readouterr().out
    assert display.rounds == 2


# main: arguments, pywayland and the generated protocol modules, phoc's display

@pytest.fixture
def wayland(monkeypatch):
    """pywayland and desk_protocol as modules of fakes; connect() as the test sets it."""
    state = {"connect": lambda: None, "run": True, "made": []}

    class FakeDisplay:
        def connect(self):
            state["connect"]()

    pywayland = types.ModuleType("pywayland")
    client = types.ModuleType("pywayland.client")
    client.Display = FakeDisplay
    protocol = types.ModuleType("desk_protocol")
    core = types.ModuleType("desk_protocol.wayland")
    core.WlOutput = "WlOutput"
    toplevel = types.ModuleType("desk_protocol.wlr_foreign_toplevel_management_unstable_v1")
    toplevel.ZwlrForeignToplevelManagerV1 = "Manager"
    for name, module in (("pywayland", pywayland), ("pywayland.client", client),
                         ("desk_protocol", protocol), ("desk_protocol.wayland", core),
                         ("desk_protocol.wlr_foreign_toplevel_management_unstable_v1", toplevel)):
        monkeypatch.setitem(sys.modules, name, module)
    return state


def test_main_asks_phoc(mod, wayland, monkeypatch):
    made = []

    def run(self, wait):
        made.append((self.output_class, self.manager_class, self.app_id, self.output_name, wait))
        return wayland["run"]
    monkeypatch.setattr(mod.Fullscreen, "run", run)
    assert mod.main(["tool", "org.gnome.Mutter.Mdk", "DP-1", "60"]) == 0
    assert made == [("WlOutput", "Manager", "org.gnome.Mutter.Mdk", "DP-1", 60.0)]
    wayland["run"] = False
    assert mod.main(["tool", "org.gnome.Mutter.Mdk", "DP-1", "60"]) == 1


def test_main_without_phoc(mod, wayland, capsys):
    def refuse():
        raise ValueError("Unable to connect to display")
    wayland["connect"] = refuse
    assert mod.main(["tool", "app", "DP-1", "1"]) == 2
    assert "no Wayland display: Unable to connect to display" in capsys.readouterr().err


def test_main_without_the_protocol_modules(mod, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "desk_protocol", None)
    monkeypatch.setitem(sys.modules, "desk_protocol.wayland", None)
    assert mod.main(["tool", "app", "DP-1", "1"]) == 2
    assert capsys.readouterr().err


def test_main_wants_three_arguments(mod, capsys):
    assert mod.main(["tool", "app", "DP-1"]) == 2
    assert "usage: plinius-desktop-fullscreen APP_ID OUTPUT SECONDS" in capsys.readouterr().err


def test_the_program_ends_without_pywayland_s_teardown(tmp_path):
    # Run as a program: no compositor to reach (an empty runtime directory), exit status 2
    env = {"PATH": os.environ["PATH"], "XDG_RUNTIME_DIR": str(tmp_path), "WAYLAND_DISPLAY": "none",
           "PYTHONPATH": str(tmp_path)}
    result = subprocess.run([sys.executable, str(TOOL), "app", "DP-1", "1"], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2
    assert result.stderr


def test_the_program_block_exits_hard(monkeypatch):
    # The same in this process: the status goes to os._exit (measured here, a child's
    # os._exit leaves no coverage data)
    import runpy
    exits = []

    class Exited(Exception):
        pass

    def hard_exit(code):
        exits.append(code)
        raise Exited
    monkeypatch.setattr(os, "_exit", hard_exit)
    monkeypatch.setattr(sys, "argv", ["plinius-desktop-fullscreen"])
    with pytest.raises(Exited):
        runpy.run_path(str(TOOL), run_name="__main__")
    assert exits == [2]
