# ofono2mm as built (pinned commit + our patches, from the source cache): which of oFono's modems
# become ModemManager modems (patch 0026). oFono also adds a modem for each paired phone that
# offers hands-free (/hfp/org/bluez/...); those arrive with ModemAdded once Bluetooth is up, and
# exported they showed in Settings as further SIM cards. The functions run as they are in main.py,
# taken out of it (main.py itself needs dbus-next and GObject introspection), against stand-ins.

import ast
import asyncio
import shutil

import pytest

from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

HFP = "/hfp/org/bluez/hci0/dev_00_00_5E_00_53_01"
METHODS = ("ofono_modem_added", "find_ofono_modems")


class DBusError(Exception):
    pass


@pytest.fixture(scope="module")
def main(tmp_path_factory):
    work = tmp_path_factory.mktemp("ofono2mm-modems")
    try:
        r = run_prepare("ofono2mm", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    path = work / "src" / "oFono2MM" / "main.py"
    module = ast.parse(path.read_text())
    rule = next(n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == "is_phone_modem")
    cls = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == "MMInterface")
    methods = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in METHODS]
    assert sorted(m.name for m in methods) == sorted(METHODS)
    for m in methods:
        # @async_locked only serialises calls
        m.decorator_list = []
    namespace = {"asyncio": asyncio, "DBusError": DBusError}
    exec(compile(ast.Module(body=[rule, *methods], type_ignores=[]), str(path), "exec"), namespace)
    yield namespace
    shutil.rmtree(work, ignore_errors=True)


class Manager:
    def __init__(self, modems):
        self.modems = modems

    async def call_get_modems(self):
        return [(path, {}) for path in self.modems]


class Interface:
    """The part of MMInterface the two methods use."""

    def __init__(self, main, modems=()):
        self.loop = asyncio.get_running_loop()
        self.ofono_manager_interface = Manager(list(modems))
        self.mm_modem_objects = []
        self.exported = []
        self.tasks = []
        self.ofono_modem_added = main["ofono_modem_added"].__get__(self)
        self.find_ofono_modems = main["find_ofono_modems"].__get__(self)

    async def export_new_modem(self, path, mprops):
        self.exported.append(path)

    async def request_bus_name(self):
        pass


@pytest.mark.parametrize("path, phone", [("/ril_0", True), ("/ril_1", True), ("/phonesim", True),
                                         (HFP, False), ("/hfp/org/bluez/hci0", False), ("/usb_0", False)])
def test_only_the_phones_own_modems_count(main, path, phone):
    assert main["is_phone_modem"](path) is phone


@pytest.mark.parametrize("path, exported", [(HFP, []), ("/ril_1", ["/ril_1"])])
def test_a_modem_added_later_is_exported_only_if_it_is_the_phones(main, path, exported):
    async def scenario():
        interface = Interface(main)
        interface.ofono_modem_added(path, {})
        # The export runs as a task of its own
        await asyncio.sleep(0)
        return interface.exported

    assert asyncio.run(scenario()) == exported


def test_the_modems_at_start_leave_out_paired_phones(main):
    async def scenario():
        interface = Interface(main, ["/ril_0", HFP, "/ril_1"])
        await interface.find_ofono_modems()
        return interface.exported

    assert asyncio.run(scenario()) == ["/ril_0", "/ril_1"]
