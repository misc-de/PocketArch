# The bar's menus in one resident process (desk-apps.py --resident): the cards of the other
# icons open there by name (desk-apps-toggle NAME and its request file), one menu at a time,
# built anew each time and gone when closed; the details of network and battery follow the
# card (desk_common.info_rows and gather); the app lists show a pointing hand. Against the
# recording GTK 3 stand-in, nothing opens a window.

import subprocess
import threading
import time
import types

import pytest
from gi.repository import GLib

from conftest import load_script
from desk_fake_gtk3 import Button, Grid, Label
from test_desktop_menu_windows import (DESK, apps_mod, by_namespace, common,  # noqa: F401
                                       resident_mod, tk)


def fake_card(name, built):
    def build(card, header):
        built.append((name, card, header))
        card.pack_start(Label(label=name + " content"))
    return types.SimpleNamespace(TITLE=name.title(), build=build)


@pytest.fixture
def cards(resident_mod, monkeypatch):
    """Stand-ins for the card scripts: each records its builds; "settings" brings its own
    window and style, like desk-settings.py."""
    built, loaded, styled = [], [], []
    modules = {name: fake_card(name, built) for name in resident_mod.CARDS}
    settings_windows = []

    def build_window(monitor):
        window = resident_mod.Gtk.Window()
        settings_windows.append((window, monitor))
        return window
    modules["settings"] = types.SimpleNamespace(build_window=build_window,
                                                style=lambda: styled.append("settings"))

    def load(name):
        loaded.append(name)
        return modules[name]
    monkeypatch.setattr(resident_mod, "load_card", load)
    return types.SimpleNamespace(built=built, loaded=loaded, styled=styled,
                                 settings=settings_windows)


def providers(tk, common):
    return [e[1].data for e in tk.log if e[0] == "add_provider_for_screen"]


def test_a_card_opens_by_name_in_a_window_of_its_own(resident_mod, cards, common, tk):
    resident = resident_mod.Resident(tk.monitors[1])
    assert common.CLOSE == resident.hide
    resident.toggle("battery")
    window = by_namespace(tk, "plinius-desk-info")
    assert resident.open and resident.current == "battery" and resident.window is window
    assert window.shown and not resident.menu.shown
    (name, card, header), = cards.built
    assert name == "battery" and header.texts() == ["Battery"]
    assert tk.placement(window)["set_monitor"] == [(tk.monitors[1],)]
    # The catcher came first, so the card is above it
    catcher = by_namespace(tk, "plinius-desk-catcher")
    assert tk.windows.index(catcher) < tk.windows.index(window)
    # Its own process's menus close, this one stays
    assert common.closed_others == ["plinius-desk-apps.pid"]
    # The cards' style once, for every card
    assert providers(tk, common) == [common.INFO_CSS]
    # A second click on the icon: the card goes, built anew next time
    resident.toggle("battery")
    assert not resident.open and resident.window is None and resident.current is None
    assert window.called("destroy") == [()] and catcher.called("hide") == [()]
    resident.toggle("battery")
    assert len(cards.built) == 2 and cards.loaded == ["battery"]
    assert providers(tk, common) == [common.INFO_CSS]
    assert tk.quits == 0


def test_another_icon_takes_the_place_of_the_open_menu(resident_mod, cards, tk):
    resident = resident_mod.Resident(tk.monitors[1])
    resident.toggle("network")
    first = resident.window
    resident.toggle("sound")
    assert first.called("destroy") == [()] and resident.current == "sound"
    assert resident.window is not first and resident.window.shown
    # The app button over a card: the card goes, the app menu comes
    card = resident.window
    resident.toggle()
    assert card.called("destroy") == [()] and resident.current == "apps"
    assert resident.menu.shown and resident.window is None
    # And a card over the app menu
    resident.toggle("bluetooth")
    assert resident.menu.called("hide") and resident.current == "bluetooth"


def test_the_settings_menu_brings_its_own_window_and_style(resident_mod, cards, common, tk):
    resident = resident_mod.Resident(tk.monitors[1])
    resident.toggle("settings")
    (window, monitor), = cards.settings
    assert resident.window is window and window.shown and monitor is tk.monitors[1]
    assert cards.styled == ["settings"] and providers(tk, common) == []


def test_a_card_s_button_closes_it_but_not_the_process(resident_mod, cards, common, tk):
    resident = resident_mod.Resident(tk.monitors[1])
    resident.toggle("sound")
    window = resident.window
    common.close_menu()
    assert not resident.open and window.called("destroy") == [()] and tk.quits == 0
    # A click next to it, through the catcher
    resident.toggle("sound")
    resident.catcher.emit("button-release-event", None)
    assert not resident.open


def test_no_card_while_locked(resident_mod, cards, common, tk):
    resident = resident_mod.Resident(tk.monitors[1])
    common.locked = True
    resident.toggle("battery")
    assert not resident.open and cards.built == [] and resident.window is None


def test_the_warm_up_loads_every_card(resident_mod, cards, common, tk):
    resident = resident_mod.Resident(tk.monitors[1])
    resident.warm_up()
    assert cards.loaded == list(resident_mod.CARDS)
    assert cards.styled == ["settings"] and providers(tk, common) == [common.INFO_CSS]


def test_a_card_during_the_warm_up(resident_mod, cards, tk):
    resident = resident_mod.Resident(tk.monitors[1])
    resident.warm_up()
    resident.toggle("battery")
    menu = resident.menu
    # The invisible app menu goes, the card comes, everything clickable again
    assert not resident.warming and menu.called("hide") == [()]
    assert menu.called("input_shape_combine_region")[-1] == (None,)
    assert resident.current == "battery" and resident.window.shown


@pytest.mark.parametrize("request_text, opened", [
    ("battery\n", "battery"), ("network", "network"), ("cast\n", "cast"), ("apps\n", "apps"),
    ("../../evil\n", "apps"), (None, "apps")])
def test_the_signal_opens_the_menu_named_in_the_request(resident_mod, cards, common, tk,
                                                        request_text, opened):
    resident = resident_mod.Resident(tk.monitors[1])
    path = common.runtime / resident_mod.REQUEST
    if request_text is not None:
        path.write_text(request_text)
    assert resident.on_request() is True
    assert resident.current == opened and not path.exists()


def test_the_cards_load_from_the_scripts_beside_the_menu(resident_mod, common, tk):
    module = resident_mod.load_card("battery")
    assert module.TITLE == "Battery" and callable(module.build)
    assert module.__name__ == "desk_card_battery"


# ===== the cards' build() in the resident menus =====

@pytest.fixture
def gathered(common, monkeypatch):
    """gather() without a thread: (rows, show) are kept for the test to answer."""
    calls = []
    monkeypatch.setattr(common, "gather", lambda rows, show: calls.append((rows, show)))
    return calls


@pytest.mark.parametrize("script, buttons", [
    ("desk-battery.py", ["Power Settings"]),
    ("desk-network.py", ["Wi-Fi Settings", "Mobile Network"])])
def test_details_cards_are_there_at_once_and_fill_in(common, tk, gathered, script, buttons):
    mod = load_script(DESK / script, "desk_card_under_test")
    card, header = tk.gtk.Box(), tk.gtk.Box()
    mod.build(card, header)
    # A spinner where the details go, the buttons already there
    holder = card.children[0]
    assert [type(w).__name__ for w in holder.children] == ["Widget"]
    assert holder.children[0].called("start") == [()]
    assert [b.get_label() for b in card.find(Button)] == buttons
    (rows, show), = gathered
    assert rows is getattr(mod, "details", None) or rows is getattr(mod, "content", None)
    show([("Level", "57 %")])
    grid, = holder.find(Grid)
    assert grid.rows() == [("Level", "57 %")] and holder.shown


def test_info_rows_takes_a_text_and_nothing_after_the_card_went(common, tk):
    card = tk.gtk.Box()
    show = common.info_rows(card, "Not connected", "Wi-Fi Settings", ["true"])
    holder = card.children[0]
    assert holder.texts() == ["Not connected"]
    show(None)
    assert holder.children[0].called("start") == [()]
    card.destroy()
    before = list(holder.children)
    show([("Signal", "70 %")])
    assert holder.children == before


def run_main_loop_until(done, timeout=10):
    context = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while not done() and time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.005)
    assert done()


def test_gather_asks_in_a_thread_and_shows_in_the_main_loop(common):
    shown = []
    asked_in = []

    def rows():
        asked_in.append(threading.current_thread())
        return [("Level", "57 %")]
    thread = common.gather(rows, lambda content: shown.append((content, threading.current_thread())))
    thread.join(10)
    assert asked_in == [thread] and shown == []
    run_main_loop_until(lambda: shown)
    assert shown == [([("Level", "57 %")], threading.main_thread())]


def test_gather_says_so_when_the_details_fail(common, capsys):
    shown = []

    def rows():
        raise RuntimeError("nmcli is gone")
    common.gather(rows, shown.append).join(10)
    run_main_loop_until(lambda: shown)
    assert shown == ["Not available"]
    assert "details: nmcli is gone" in capsys.readouterr().out


def test_close_menu_ends_the_process_without_a_resident(common, tk, monkeypatch):
    monkeypatch.setattr(common, "CLOSE", None)
    common.close_menu()
    assert tk.quits == 1
    closed = []
    monkeypatch.setattr(common, "CLOSE", lambda: closed.append(True))
    common.close_menu()
    assert closed == [True] and tk.quits == 1


def test_the_app_lists_show_a_pointing_hand(apps_mod, tk):
    menu = apps_mod.Menu()
    for listbox in (menu.app_list, menu.category_list):
        listbox.emit("realize")
        assert listbox.called("set_cursor") == [(("cursor", "pointer"),)]


# ===== desk-apps-toggle with a name =====

def write_pid(runtime, pid):
    (runtime / "plinius-desk-apps.resident").write_text(str(pid))


def toggle(common, *args):
    lib = common.fake_bin.path / "lib"
    lib.mkdir(exist_ok=True)
    for name in ("apps", "battery", "settings", "cast"):
        script = lib / f"desk-{name}.py"
        script.write_text(f"#!/bin/sh\necho started {name}\n")
        script.chmod(0o755)
    env = common.fake_bin.env(isolated=True, XDG_RUNTIME_DIR=str(common.runtime),
                              DESK_APPS=str(lib / "desk-apps.py"), DESK_DIR=str(lib))
    return subprocess.run([str(DESK / "desk-apps-toggle"), *args], env=env, capture_output=True,
                          text=True, timeout=30)


@pytest.fixture
def resident_process():
    """A process that looks like the resident menus and reports the signals it gets."""
    code = ("import signal, sys, time\n"
            "signal.signal(signal.SIGUSR1, lambda *a: (print('usr1', flush=True), sys.exit(0)))\n"
            "print('ready', flush=True)\n"
            "time.sleep(30)\n")
    proc = subprocess.Popen(["python3", "-c", code, "desk-apps.py", "--resident"],
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline() == "ready\n"
    yield proc
    proc.kill()
    proc.wait()


def test_toggle_names_the_menu_for_the_resident_process(common, resident_process):
    write_pid(common.runtime, resident_process.pid)
    result = toggle(common, "battery")
    assert result.returncode == 0 and result.stdout == ""
    assert resident_process.wait(timeout=10) == 0
    assert resident_process.stdout.read() == "usr1\n"
    assert (common.runtime / "plinius-desk-menu.request").read_text() == "battery\n"


def test_toggle_without_a_name_is_the_app_menu(common, resident_process):
    write_pid(common.runtime, resident_process.pid)
    assert toggle(common).returncode == 0
    assert (common.runtime / "plinius-desk-menu.request").read_text() == "apps\n"


@pytest.mark.parametrize("args, started", [(["battery"], "started battery\n"),
                                           (["settings"], "started settings\n"),
                                           (["cast"], "started cast\n"),
                                           ([], "started apps\n")])
def test_toggle_without_the_resident_starts_the_menu_s_own_program(common, args, started):
    result = toggle(common, *args)
    assert result.returncode == 0 and result.stdout == started
    assert not (common.runtime / "plinius-desk-menu.request").exists()


def test_toggle_refuses_an_unknown_menu(common):
    result = toggle(common, "../../bin/sh")
    assert result.returncode == 2 and "no menu ../../bin/sh" in result.stderr
    assert result.stdout == ""


def test_the_settings_menu_s_window_for_the_resident_menus(common, tk):
    mod = load_script(DESK / "desk-settings.py", "desk_settings_resident_under_test")
    window = mod.build_window(tk.monitors[1])
    assert isinstance(window, mod.Menu) and not window.shown
    mod.style()
    (_, provider, _prio), = [e for e in tk.log if e[0] == "add_provider_for_screen"]
    assert provider.data == mod.CSS
