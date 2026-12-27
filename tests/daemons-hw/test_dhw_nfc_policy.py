# Who may speak with a tag held to the phone past nfcd: the D-Bus policy nfcd installs (its patch
# 0001 on the pinned source), asked at a real dbus-daemon, and the two programs in the group it
# names, pocketarch-fido-nfc and NFC Lab's exchange program. The groups are those of the test's
# user: the policy's "nfc-tags" is written as one of them, or as one that does not exist.

import grp
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
from gi.repository import GLib

from conftest import PKG, load_script
from dhw_daemon_bus import FakeService, PrivateBus
from prepare_helper import Unavailable, run_prepare

NFCD = "org.sailfishos.nfc.daemon"
TAG = "/nfc0/tag0"
EXCHANGE = PKG / "pocketarch-nfc-lab" / "pocketarch-nfc-lab-exchange.py"
XML = """<node>
<interface name="org.sailfishos.nfc.Tag">
  <method name="GetAll"><arg type="i" direction="out"/></method>
  <method name="Acquire"><arg type="b" direction="in"/></method>
  <method name="Acquire2"><arg type="b" direction="in"/></method>
  <method name="Release"/><method name="Release2"/><method name="Deactivate"/>
  <method name="Transceive"><arg type="ay" direction="in"/><arg type="ay" direction="out"/></method>
</interface></node>"""
ISODEP_XML = """<node><interface name="org.sailfishos.nfc.IsoDep">
  <method name="GetInterfaceVersion"><arg type="i" direction="out"/></method>
  <method name="Transmit"><arg type="y" direction="in"/><arg type="y" direction="in"/>
    <arg type="y" direction="in"/><arg type="y" direction="in"/><arg type="ay" direction="in"/>
    <arg type="u" direction="in"/><arg type="ay" direction="out"/><arg type="y" direction="out"/>
    <arg type="y" direction="out"/></method>
  <method name="Reset"/>
</interface></node>"""
TYPE2_XML = """<node><interface name="org.sailfishos.nfc.TagType2">
  <method name="ReadAllData"><arg type="ay" direction="out"/></method>
  <method name="WriteData"><arg type="u" direction="in"/><arg type="ay" direction="in"/>
    <arg type="u" direction="out"/></method>
</interface></node>"""
V = GLib.Variant
APDU = V("(yyyyayu)", (0, 0xA4, 4, 0, b"\xa0\x00", 256))
# What only the group may, and what everyone may
SPEAK = [("Tag", "Acquire", V("(b)", (True,)), "()"), ("Tag", "Acquire2", V("(b)", (True,)), "()"),
         ("Tag", "Release", None, "()"), ("Tag", "Release2", None, "()"), ("Tag", "Deactivate", None, "()"),
         ("Tag", "Transceive", V("(ay)", (b"\x30\x00",)), "(ay)"),
         ("IsoDep", "Transmit", APDU, "(ayyy)"), ("IsoDep", "Reset", None, "()")]
READ = [("Tag", "GetAll", None, "(i)"), ("IsoDep", "GetInterfaceVersion", None, "(i)"),
        ("TagType2", "ReadAllData", None, "(ay)"), ("TagType2", "WriteData", V("(uay)", (0, b"\x03")), "(u)")]


@pytest.fixture(scope="module")
def policy(tmp_path_factory):
    """The policy file nfcd's PKGBUILD installs"""
    work = tmp_path_factory.mktemp("nfcd")
    try:
        r = run_prepare("nfcd", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    (conf,) = work.glob("src/nfcd-*/plugins/dbus_service/org.sailfishos.nfc.daemon.conf")
    return conf.read_text()


class Bus(PrivateBus):
    """A system bus with nfcd's policy file and otherwise what the system bus allows"""

    def __init__(self, tmp, policy):
        from dhw_daemon_bus import BUS_CONFIG
        (tmp / "nfcd.conf").write_text(policy)
        base = (BUS_CONFIG.replace('<allow send_destination="*" eavesdrop="true"/>',
                                   '<allow send_type="method_return"/><allow send_type="error"/>'
                                   '<allow send_type="signal"/><deny send_type="method_call"/>'
                                   '<allow send_destination="org.freedesktop.DBus"/>')
                .replace("</busconfig>", f"<include>{tmp}/nfcd.conf</include></busconfig>"))
        import dhw_daemon_bus
        old, dhw_daemon_bus.BUS_CONFIG = dhw_daemon_bus.BUS_CONFIG, base
        try:
            super().__init__(tmp)
        finally:
            dhw_daemon_bus.BUS_CONFIG = old


@pytest.fixture
def nfcd(policy, tmp_path):
    """nfcd's stand-in on a bus with its policy; in_group: the caller is in nfc-tags"""
    started = []

    def make(in_group):
        name = grp.getgrgid(os.getgid()).gr_name if in_group else "no-such-group-here"
        assert 'group="nfc-tags"' in policy
        bus = Bus(tmp_path, policy.replace('"nfc-tags"', f'"{name}"'))
        started.append(bus)
        services = []
        for xml, methods in (
                (XML, {"GetAll": lambda p: V("(i)", (3,)), "Transceive": lambda p: V("(ay)", (b"\x04\x11",)),
                       **{m: lambda p: None for m in ("Acquire", "Acquire2", "Release", "Release2", "Deactivate")}}),
                (ISODEP_XML, {"GetInterfaceVersion": lambda p: V("(i)", (1,)), "Reset": lambda p: None,
                              "Transmit": lambda p: V("(ayyy)", (b"\x6f\n", 0x90, 0))}),
                (TYPE2_XML, {"ReadAllData": lambda p: V("(ay)", (b"\x03",)), "WriteData": lambda p: V("(u)", (1,))})):
            iface = ET.fromstring(xml)[0].get("name").rsplit(".", 1)[1]
            service = FakeService(bus, NFCD if not services else f"{NFCD}.{iface}", TAG, xml, methods)
            services.append(service)
            started.insert(0, service)
        bus.services = dict(zip(("Tag", "IsoDep", "TagType2"), services))
        return bus
    yield make
    for x in started:
        x.close()


def allowed(bus, calls):
    """Which of the calls to nfcd's name the bus let through"""
    out = []
    for iface, method, params, reply in calls:
        try:
            bus.call(NFCD, TAG, f"org.sailfishos.nfc.{iface}", method, params, reply)
        except GLib.Error as e:
            if "AccessDenied" in e.message:
                continue
            # Let through: the stand-in has each interface on a connection of its own
            assert "UnknownMethod" in e.message or "UnknownInterface" in e.message, e.message
        out.append(method)
    return out


@pytest.mark.skipif(os.getuid() == 0, reason="root may")
def test_programs_of_the_person_only_read(nfcd):
    bus = nfcd(in_group=False)
    assert allowed(bus, SPEAK) == []
    assert allowed(bus, READ) == [m for _i, m, _p, _r in READ]


def test_the_group_speaks_with_the_tag(nfcd):
    bus = nfcd(in_group=True)
    assert allowed(bus, SPEAK + READ) == [m for _i, m, _p, _r in SPEAK + READ]


def exchange(bus, lines):
    r = subprocess.run([sys.executable, "-I", str(EXCHANGE)], input="".join(x + "\n" for x in lines), text=True,
                       capture_output=True, timeout=60,
                       env={**os.environ, "DBUS_SYSTEM_BUS_ADDRESS": bus.address})
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def test_nfc_labs_exchange_program(nfcd):
    bus = nfcd(in_group=True)
    out = exchange(bus, [f"Transceive {TAG} ([byte 0x30, 0x00],)", f"Acquire {TAG} (true,)",
                         f"Transceive {TAG}/../x (b'a',)", f"Transceive {TAG} (1, 2)", "", f"Transceive {TAG}"])
    assert GLib.Variant.parse(None, out[0].removeprefix("ok "), None, None).unpack() == ([4, 0x11],)
    assert out[1:3] == ["error not a request"] * 2
    assert all(x.startswith("error ") for x in out[3:]) and len(out) == 6
    # Only the real frame reached nfcd
    assert bus.services["Tag"].calls == [("Transceive", ([0x30, 0],))]


def test_nfc_labs_exchange_program_outside_the_group(nfcd):
    if os.getuid() == 0:
        pytest.skip("root may")
    bus = nfcd(in_group=False)
    (line,) = exchange(bus, [f"Transceive {TAG} (b'0',)"])
    assert line.startswith("error ") and "AccessDenied" in line
    assert bus.services["Tag"].calls == []


def test_exchange_sends_apdus_as_nfc_lab_writes_them():
    mod = load_script(EXCHANGE, "nfc_lab_exchange_under_test")
    sent = []

    class Conn:
        def call_sync(self, name, path, iface, method, params, reply, *a):
            sent.append((name, path, iface, method, params.unpack(), reply.dup_string()))
            return V("(ayyy)", (b"\x6f\n", 0x90, 0))
    line = mod.answer(Conn(), f"Transmit {TAG} {APDU.print_(False)}\n")
    assert sent == [(NFCD, TAG, "org.sailfishos.nfc.IsoDep", "Transmit", (0, 0xA4, 4, 0, [0xA0, 0], 256), "(ayyy)")]
    assert "\n" not in line
    assert GLib.Variant.parse(GLib.VariantType("(ayyy)"), line[3:], None, None).unpack() == ([0x6F, 10], 0x90, 0)


# --- the accounts ---------------------------------------------------------------------------------

def test_accounts_with_the_group_as_their_own(tmp_path):
    conf = tmp_path / "usr/lib/sysusers.d"
    conf.mkdir(parents=True)
    for name, src in (("nfcd", "nfcd/nfcd"), ("pocketarch-fido-nfc", "pocketarch-fido-nfc/pocketarch-fido-nfc"),
                      ("pocketarch-nfc-lab", "pocketarch-nfc-lab/pocketarch-nfc-lab")):
        (conf / f"{name}.conf").write_text((PKG / f"{src}.sysusers").read_text())
        assert f'usr/lib/sysusers.d/{name}.conf"' in (PKG / src.split("/")[0] / "PKGBUILD").read_text()
    r = subprocess.run(["systemd-sysusers", f"--root={tmp_path}", "--dry-run"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    gid = {}
    for line in r.stderr.splitlines() + r.stdout.splitlines():
        w = line.replace("'", "").replace(".", "").split()
        if w[:2] == ["Creating", "group"]:
            gid[w[2]] = w[-1]
        elif w[:2] == ["Creating", "user"]:
            gid["user " + w[2]] = w[-1]
    assert gid["user pocketarch-fido-nfc"] == gid["user pocketarch-nfc-lab"] == gid["nfc-tags"]


def test_the_fido_bridge_runs_in_the_group():
    unit = (PKG / "pocketarch-fido-nfc/plinius-fido-nfc.service").read_text().splitlines()
    assert "User=pocketarch-fido-nfc" in unit and "Group=nfc-tags" in unit
    # A dynamic user is in no group the policy could name
    assert "DynamicUser=yes" not in unit


def test_nfc_lab_asks_an_administrator_each_time():
    mod_text = (PKG / "pocketarch-nfc-lab/nfc-lab.py").read_text()
    root = ET.parse(PKG / "pocketarch-nfc-lab/org.pocketarch.nfc-lab.policy").getroot()
    (action,) = root.findall("action")
    assert [action.find(f"defaults/{k}").text for k in ("allow_any", "allow_inactive", "allow_active")] == [
        "no", "no", "auth_admin"]
    (path,) = [a.text for a in action.findall("annotate")]
    assert f'"{path}"' in mod_text and '"--user", "pocketarch-nfc-lab"' in mod_text
    pkgbuild = (PKG / "pocketarch-nfc-lab/PKGBUILD").read_text()
    assert f'install -Dm755 pocketarch-nfc-lab-exchange.py "$pkgdir{path}"' in pkgbuild
    lang = "{http://www.w3.org/XML/1998/namespace}lang"
    for tag in ("description", "message"):
        assert [e.get(lang) for e in action.findall(tag)] == [None, "de", "es", "fr", "it", "nl", "pl", "pt", "ru"]
