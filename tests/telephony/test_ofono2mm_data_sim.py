# ofono2mm as built (pinned commit + our patches, from the source cache): which SIM carries mobile
# data (patches 0017 and 0030). With dual SIM oFono lets one SIM at a time carry it, the data SIM.
# A connection takes the SIM of its own modem when oFono has none (0017), and moves the data SIM
# to its own SIM once the SIM that has it gives it up (0030): Settings > Mobile Network > Data
# Connection switches mobile data off on the other SIM, then on for the chosen one. A SIM that
# keeps mobile data keeps it, and the connection fails at once instead of waiting for an attach.
# mm_modem_simple.py runs as it is, against stand-ins for dbus-next, the bus and the modem.

import asyncio
import shutil
import sys
import textwrap
import types

import pytest

from conftest import load_script
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

DBUS_NEXT = {
    "__init__.py": """\
        class Variant:
            def __init__(self, signature, value):
                self.signature, self.value = signature, value
        class DBusError(Exception):
            def __init__(self, type_, text, reply=None):
                super().__init__(text)
                self.type, self.text = type_, text
        class MessageType:
            METHOD_RETURN, ERROR = 'return', 'error'
        class Message:
            def __init__(self, destination=None, path=None, interface=None, member=None,
                         signature='', body=None):
                self.destination, self.path, self.interface = destination, path, interface
                self.member, self.signature, self.body = member, signature, body or []
        """,
    "service.py": """\
        class ServiceInterface:
            def __init__(self, name):
                self.name = name
            def emit_properties_changed(self, changed):
                pass
        def _decorator(*args, **kwargs):
            return lambda f: f
        method = dbus_property = signal = _decorator
        """,
    "constants.py": """\
        class PropertyAccess:
            READ, WRITE, READWRITE = 'read', 'write', 'readwrite'
        """,
}

SIM_1, SIM_2 = "/ril_0", "/ril_1"
IMSI = {SIM_1: "001010000000001", SIM_2: "001010000000002"}
APN = "internet.example"


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    work = tmp_path_factory.mktemp("ofono2mm-data-sim")
    try:
        r = run_prepare("ofono2mm", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    yield work / "src" / "oFono2MM"
    shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def simple(tree, tmp_path_factory):
    # dbus-next as a stand-in; of ofono2mm's package only the two modules this one imports (its
    # __init__ imports every interface, which needs GObject introspection)
    fake = tmp_path_factory.mktemp("fake-modules")
    (fake / "dbus_next").mkdir()
    for name, text in DBUS_NEXT.items():
        (fake / "dbus_next" / name).write_text(textwrap.dedent(text))
    (fake / "ofono2mm").mkdir()
    (fake / "ofono2mm" / "__init__.py").write_text("")
    for name in ("logger.py", "mm_types.py"):
        shutil.copy(tree / "ofono2mm" / name, fake / "ofono2mm" / name)
    sys.path.insert(0, str(fake))
    try:
        yield load_script(tree / "ofono2mm" / "mm_modem_simple.py", "ofono2mm_mm_modem_simple")
    finally:
        sys.path.remove(str(fake))
        for mod in [m for m in sys.modules
                    if m.split(".")[0] in ("dbus_next", "ofono2mm") or m == "ofono2mm_mm_modem_simple"]:
            del sys.modules[mod]


class Phone:
    """oFono's side of both slots: the data SIM, each modem's contexts and its attach"""

    def __init__(self, simple, data_modem=""):
        self.simple = simple
        self.data_modem = data_modem
        self.contexts = {SIM_1: [], SIM_2: []}
        self.calls = []
        self.sleeps = 0
        self.on_sleep = None
        self.modems = {}

    def reply(self, body):
        return types.SimpleNamespace(message_type=self.simple.MessageType.METHOD_RETURN, body=body)

    async def call(self, msg):
        self.calls.append((msg.path, msg.member, list(msg.body)))
        if msg.member == "GetDefaultDataModem":
            return self.reply([self.data_modem])
        if msg.member == "SetDefaultDataSim":
            self.data_modem = next(p for p, i in IMSI.items() if i == msg.body[0])
            for path, modem in self.modems.items():
                modem.attached(path == self.data_modem)
            return self.reply([])
        if msg.member == "GetContexts":
            V = self.simple.Variant
            return self.reply([[(f"{msg.path}/context{n}", {"Type": V("s", kind), "Active": V("b", active)})
                                for n, (kind, active) in enumerate(self.contexts[msg.path])]])
        return types.SimpleNamespace(message_type=self.simple.MessageType.ERROR, body=["unknown"])

    def set_data(self, iface, active):
        """The modem's bearer as NetworkManager left it: connected (wanted) or not"""
        for bearer in iface.mm_modem.bearers.values():
            bearer.active = active

    async def sleep(self, _seconds):
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep(self.sleeps)


class Bearer:
    def __init__(self):
        self.active = False
        self.connected = 0

    def update_properties(self, properties):
        self.properties = properties

    async def doConnect(self):
        self.connected += 1
        self.active = True


class Modem:
    def __init__(self, simple, phone, path, imsi=True):
        self.simple, self.phone, self.modem_name = simple, phone, path
        self.bus = phone
        self.bearers = {}
        self.props = {"State": simple.Variant("i", simple.ModemManagerState.REGISTERED)}
        V = simple.Variant
        self.ofono_props = {"org.ofono.SimManager": {"SubscriberIdentity": V("s", IMSI[path] if imsi else "")},
                            "org.ofono.ConnectionManager": {"Attached": V("b", False)}}
        phone.modems[path] = self
        self.iface = simple.MMModemSimpleInterface(self, {}, self.ofono_props)

    def attached(self, value):
        self.ofono_props["org.ofono.ConnectionManager"]["Attached"] = self.simple.Variant("b", value)

    def get_bearer_path_for_apn(self, apn):
        return next(iter(self.bearers), None)

    async def doCreateBearer(self, properties):
        path = f"/org/freedesktop/ModemManager1/Bearer/{self.modem_name[-1]}"
        self.bearers[path] = Bearer()
        return path

    def connect(self):
        return asyncio.run(self.iface.Connect({"apn": self.simple.Variant("s", APN)}))

    @property
    def bearer(self):
        return next(iter(self.bearers.values()))


@pytest.fixture
def world(simple, monkeypatch):
    simple.MMModemSimpleInterface.modems.clear()

    def make(data_modem="", **imsi):
        phone = Phone(simple, data_modem)
        # The module's own asyncio: only its waits are counted, nothing else of the test run
        monkeypatch.setattr(simple, "asyncio", types.SimpleNamespace(sleep=phone.sleep))
        sim1 = Modem(simple, phone, SIM_1, imsi.get("sim1", True))
        sim2 = Modem(simple, phone, SIM_2, imsi.get("sim2", True))
        if data_modem:
            phone.modems[data_modem].attached(True)
        return phone, sim1, sim2
    yield make
    simple.MMModemSimpleInterface.modems.clear()


def set_calls(phone):
    return [c for c in phone.calls if c[1] == "SetDefaultDataSim"]


def test_without_a_data_sim_the_connecting_sim_becomes_it(world):
    phone, sim1, sim2 = world()
    sim2.connect()
    assert set_calls(phone) == [("/", "SetDefaultDataSim", [IMSI[SIM_2]])]
    assert sim2.bearer.connected == 1
    assert not sim2.iface.connecting


def test_a_sim_without_an_imsi_changes_nothing(world):
    # The eSIM chip without a profile, or a SIM still being read
    phone, sim1, sim2 = world(sim2=False)
    sim2.connect()
    assert set_calls(phone) == []


def test_the_data_sim_itself_connects_without_a_change(world):
    phone, sim1, sim2 = world(data_modem=SIM_1)
    sim1.connect()
    assert set_calls(phone) == []
    assert sim1.bearer.connected == 1
    assert phone.sleeps == 0


def test_data_moves_to_the_chosen_sim_once_the_other_gave_it_up(world):
    # Settings switched mobile data off on SIM 1 (NetworkManager disconnected it), then on for SIM 2
    phone, sim1, sim2 = world(data_modem=SIM_1)
    phone.contexts[SIM_1] = [("internet", False), ("ims", True)]
    sim2.connect()
    assert set_calls(phone) == [("/", "SetDefaultDataSim", [IMSI[SIM_2]])]
    assert phone.data_modem == SIM_2
    assert sim2.bearer.connected == 1
    assert phone.sleeps == 0


def test_data_moves_after_the_other_sim_lets_go_within_the_handover(world, simple):
    # The page's switch connects SIM 2 while Settings is still switching SIM 1 off
    phone, sim1, sim2 = world(data_modem=SIM_1)
    sim1.connect()
    assert sim1.bearer.active

    def let_go(n):
        if n == 3:
            phone.set_data(sim1.iface, False)
    phone.on_sleep = let_go
    sim2.connect()
    assert phone.sleeps == 3
    assert phone.data_modem == SIM_2
    assert sim2.bearer.connected == 1


def test_a_sim_that_keeps_mobile_data_keeps_it(world, simple):
    # Mobile data on for both SIMs: the second connection fails at once, the first keeps the data
    phone, sim1, sim2 = world(data_modem=SIM_1)
    sim1.connect()
    with pytest.raises(simple.DataSimBusy) as e:
        sim2.connect()
    assert e.value.type == "org.freedesktop.ModemManager1.Error.Core.WrongState"
    assert e.value.modem == SIM_1
    assert isinstance(e.value, simple.DBusError)
    assert phone.sleeps == simple.DATA_HANDOVER_S
    assert set_calls(phone) == []
    assert phone.data_modem == SIM_1
    assert sim2.bearer.connected == 0
    assert not sim2.iface.connecting


def test_a_connection_in_progress_keeps_the_data_sim(world, simple):
    # At boot both connect: the data SIM still waits for its network, the other one must not take it
    phone, sim1, sim2 = world(data_modem=SIM_1)
    sim1.iface.connecting = True
    with pytest.raises(simple.DataSimBusy):
        sim2.connect()
    assert phone.data_modem == SIM_1


def test_an_internet_context_up_in_ofono_keeps_the_data_sim(world, simple):
    # Up without ofono2mm (a modem it does not export, or one brought up by another client)
    phone, sim1, sim2 = world(data_modem=SIM_1)
    del simple.MMModemSimpleInterface.modems[SIM_1]
    phone.contexts[SIM_1] = [("ims", True), ("internet", True)]
    with pytest.raises(simple.DataSimBusy):
        sim2.connect()
    assert [c[:2] for c in phone.calls if c[1] == "GetContexts"][0] == (SIM_1, "GetContexts")


def test_an_ims_context_alone_does_not_keep_the_data_sim(world):
    # IMS (VoLTE) stays up on both SIMs; only the internet context carries mobile data
    phone, sim1, sim2 = world(data_modem=SIM_1)
    phone.contexts[SIM_1] = [("ims", True), ("mms", False)]
    sim2.connect()
    assert phone.data_modem == SIM_2


def test_a_failed_context_query_counts_as_given_up(world, simple, monkeypatch):
    phone, sim1, sim2 = world(data_modem=SIM_1)
    real = phone.call

    async def call(msg):
        if msg.member == "GetContexts":
            return types.SimpleNamespace(message_type=simple.MessageType.ERROR, body=["gone"])
        return await real(msg)
    sim2.bus = types.SimpleNamespace(call=call)
    sim2.connect()
    assert phone.data_modem == SIM_2


def test_the_data_sim_waits_for_the_attach_before_connecting(world):
    phone, sim1, sim2 = world(data_modem=SIM_1)
    attach = sim2.attached
    sim2.attached = lambda value: None
    phone.on_sleep = lambda n: attach(True) if n == 2 else None
    sim2.connect()
    assert phone.sleeps == 2
    assert sim2.bearer.connected == 1


def test_an_error_of_the_data_sim_choice_still_connects(world, simple):
    # As before: without oFono's manager the bearer is tried anyway
    phone, sim1, sim2 = world()

    async def call(msg):
        return types.SimpleNamespace(message_type=simple.MessageType.ERROR, body=["no manager"])
    sim2.bus = types.SimpleNamespace(call=call)
    sim2.connect()
    assert sim2.bearer.connected == 1
