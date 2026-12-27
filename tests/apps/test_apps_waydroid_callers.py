# Who in Android may call Waydroid's services on the container's binder.
#
# pocketarch-waydroid 0015: any app gets waydroidhardware, waydroidnotifications,
# waydroidusermonitor and waydroidclipboard from Android's servicemanager, so each service looks at
# the caller's user id: Android's root and system server only. No transaction replaces Android's
# images. The interfaces of the prepared tree run against a stand-in for gbinder.

import importlib
import logging
import re
import sys
import types

import pytest

from conftest import PKG
from prepare_helper import Unavailable, run_prepare

WAYDROID = PKG / "pocketarch-waydroid"
# Android's user ids: root, system, the audio HAL, shell, an app, the same app of a second Android user
ROOT, SYSTEM = 0, 1000
OTHERS = (1041, 2000, 10123, 1010123)
DENIED = (None, -1)


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("waydroid-callers")
    try:
        r = run_prepare("pocketarch-waydroid", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "waydroid"


class Reader:
    """What a caller sends: every string "/x", every number 7"""

    def read_string16(self):
        return "/x"

    def __getattr__(self, name):
        if name.startswith("read_"):
            return lambda *a: (True, 7)
        raise AttributeError(name)


class Request:
    def __init__(self, uid):
        self.uid = uid

    # gbinder-python's RemoteRequest: a method, not a property
    def sender_euid(self):
        return self.uid

    def init_reader(self):
        return Reader()

    def read_remote_object(self):
        return None


class Reply:
    def __init__(self):
        self.values = []

    def __getattr__(self, name):
        if name.startswith("append_"):
            return lambda *a: self.values.append((name, *a))
        raise AttributeError(name)


class LocalObject:
    def __init__(self, handler):
        self.handler = handler

    def new_reply(self):
        return Reply()


class ServiceManager:
    made = {}

    def __init__(self, *_):
        pass

    def new_local_object(self, interface, handler):
        ServiceManager.made[interface] = LocalObject(handler)
        return ServiceManager.made[interface]

    def is_present(self):
        return True

    def add_service_sync(self, name, obj):
        return 0

    def add_presence_handler(self, handler):
        return 1

    def remove_handler(self, status):
        pass


class Loop:
    def run(self):
        pass

    def quit(self):
        pass


@pytest.fixture
def interfaces(tree, monkeypatch):
    """The prepared tree's tools.interfaces with stand-ins for gbinder, GLib and tools.helpers"""
    ServiceManager.made = {}
    tools = types.ModuleType("tools")
    tools.__path__ = [str(tree / "tools")]
    tools.helpers = types.SimpleNamespace(
        drivers=types.SimpleNamespace(loadBinderNodes=lambda a: None, loadHostBinderNodes=lambda a: None))
    repository = types.ModuleType("gi.repository")
    repository.GLib = types.SimpleNamespace(MainLoop=Loop)
    gbinder = types.ModuleType("gbinder")
    gbinder.ServiceManager = ServiceManager
    gi = types.ModuleType("gi")
    gi.repository = repository
    for name in [m for m in sys.modules if m == "tools" or m.startswith("tools.")]:
        monkeypatch.delitem(sys.modules, name)
    for name, module in {"tools": tools, "gbinder": gbinder, "gi": gi, "gi.repository": repository}.items():
        monkeypatch.setitem(sys.modules, name, module)
    yield lambda name: importlib.import_module("tools.interfaces." + name)
    for name in [m for m in sys.modules if m.startswith("tools.interfaces")]:
        del sys.modules[name]


ARGS = types.SimpleNamespace(BINDER_DRIVER="anbox-binder", SERVICE_MANAGER_PROTOCOL="aidl6", BINDER_PROTOCOL="aidl6")
# Interface -> number of callbacks of add_service, its transactions
SERVICES = {"IHardware": (5, (1, 2, 3, 4, 7)), "INotifications": (3, (1, 2, 3)), "IUserMonitor": (2, (1, 2)),
            "IClipboard": (2, (1, 2))}


def service(interfaces, name):
    """The handler the service gives libgbinder, and the callbacks it ran"""
    module = interfaces(name)
    calls = []
    count = SERVICES[name][0]
    module.add_service(ARGS, *[lambda *a, i=i: calls.append(i) for i in range(count)])
    return ServiceManager.made[module.INTERFACE].handler, calls


@pytest.mark.parametrize("name", SERVICES)
def test_only_android_s_system_is_answered(interfaces, name, caplog):
    handler, calls = service(interfaces, name)
    codes = SERVICES[name][1]
    for uid in OTHERS:
        for code in codes:
            for _ in range(3):
                assert handler(Request(uid), code, 0) == DENIED
    assert calls == []
    # Each refused caller is in the log once, not once per call
    refused = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert len(refused) == len(OTHERS)
    assert all(str(uid) in line for uid, line in zip(OTHERS, refused))


@pytest.mark.parametrize("name", SERVICES)
@pytest.mark.parametrize("uid", [ROOT, SYSTEM])
def test_android_s_system_calls_as_before(interfaces, name, uid, caplog):
    handler, calls = service(interfaces, name)
    for code in SERVICES[name][1]:
        try:
            reply, status = handler(Request(uid), code, 0)
        except (TypeError, ValueError, AttributeError) as e:
            # The stand-in's arguments are no real parcel: the call reached the service's own code
            logging.info("%s %d: %s", name, code, e)
            calls.append("reached")
            continue
        assert status == 0 and reply is not None
    assert calls and "refused" not in caplog.text


@pytest.mark.parametrize("uid", [ROOT, SYSTEM, 10123])
def test_no_call_replaces_android_s_images(interfaces, uid):
    # Transactions 5 and 6 took two paths of the phone, which the service deleted as root
    handler, calls = service(interfaces, "IHardware")
    for code in (5, 6):
        handler(Request(uid), code, 0)
    assert calls == []


def test_nothing_of_the_upgrade_is_left(tree):
    for path in ("tools/interfaces/IHardware.py", "tools/services/hardware_manager.py"):
        assert "def upgrade" not in (tree / path).read_text() and "upgrade(" not in (tree / path).read_text()
    images = (tree / "tools/helpers/images.py").read_text()
    assert "def replace(" not in images and "os.remove(system_zip)" not in images
    # Every service on the container's binder asks for the caller
    for path in (tree / "tools/interfaces").glob("*.py"):
        text = path.read_text()
        if "new_local_object(INTERFACE" in text and "add_service_sync" in text:
            assert re.search(r"new_local_object\(INTERFACE, system_only\(", text), path.name
