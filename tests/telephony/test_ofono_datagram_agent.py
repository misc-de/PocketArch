# ofono-sailfish 0004: port-addressed SMS (ports 16000-16999) reach an agent on the bus, for
# encrypted calls between PocketArch phones (pocketarch-securecall). The plugin's code comes from
# the patch and runs in a harness against stand-ins for oFono (tests/telephony/c/
# ofono_datagram_harness.c), with AddressSanitizer: who may register, which ports, one agent per
# port, what reaches the agent, and that every agent and watch goes away with its owner.

import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import PKG, compile_c

HERE = Path(__file__).parent
OFONO = PKG / "ofono-sailfish"
PATCH = OFONO / "0004-ofono-Hand-port-addressed-SMS-to-agents-on-the-bus.patch"
PLUGIN = "ofono/plugins/datagram-agent.c"
MANAGER = "org.pocketarch.ofono.DatagramManager"
AGENT = "org.pocketarch.ofono.DatagramAgent"
SANITIZE = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-fno-sanitize-recover=undefined"]


def new_file(patch, path):
    # A file the patch creates: every line of its hunk is an added one
    text = patch.read_text().split("\n-- \n")[0]
    part = text.split(f"diff --git a/{path} b/{path}\n", 1)[1].split("\ndiff --git ", 1)[0]
    assert "new file mode" in part.split("@@", 1)[0]
    body = part.split("\n@@", 1)[1].split("\n", 1)[1]
    return "".join(l[1:] + "\n" for l in body.splitlines())


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("ofono-datagram")
    (d / "datagram_agent_code.c").write_text(new_file(PATCH, PLUGIN))
    # The plugin's own includes: the harness declares all of it before including the code
    for name in ("gdbus.h", "ofono.h", "smsagent.h"):
        (d / name).write_text("")
    (d / "ofono").mkdir()
    for name in ("plugin.h", "log.h", "modem.h", "dbus.h", "dbus-access.h"):
        (d / "ofono" / name).write_text("")
    return compile_c(d / "harness", [HERE / "c" / "ofono_datagram_harness.c"],
                     flags=[f"-I{d}", *SANITIZE], pkgs=["glib-2.0", "dbus-1"])


def run(harness, *commands):
    """The harness's events for the commands (without the echoed commands)."""
    r = subprocess.run([str(harness)], input="\n".join(commands) + "\n", capture_output=True,
                       text=True, timeout=30, env={"ASAN_OPTIONS": "detect_leaks=1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stderr == ""
    events = [l for l in r.stdout.splitlines() if not l.startswith("> ")]
    # What follows is the modem going away for good, checked by its own test
    return events[:events.index("end of input")]


def replies(events):
    return [e.split(" ", 1)[1] for e in events if e.startswith("reply ")]


UP = ("init", "sms up")


def test_interface_comes_and_goes_with_the_sms_atom(harness):
    events = run(harness, *UP, "sms down", "exit")
    assert events == [
        "atom watch /ril_0 sms",
        f"method {MANAGER}.RegisterAgent(oq)",
        f"method {MANAGER}.UnregisterAgent(oq)",
        f"interface add /ril_0 {MANAGER}",
        f"unregister interface /ril_0 {MANAGER}",
        f"interface remove /ril_0 {MANAGER}",
        "modemwatch remove 42",
    ]


def test_an_agent_gets_the_datagrams_of_its_port_from_any_source_port(harness):
    events = run(harness, *UP, "register :1.7 /securecall 16180", "deliver 16180 16180 77",
                 "deliver 16180 9200 1")
    assert "access :1.7 SendDataMessage" in events
    assert f"agent new {AGENT} :1.7 /securecall" in events
    assert "watch add dst 16180 src -1" in events
    assert replies(events) == ["ok"]
    assert [e for e in events if e.startswith("dispatch")] == [
        f"dispatch {AGENT}.Receive to :1.7 /securecall from +15550100 len 77 starts 00010203",
        f"dispatch {AGENT}.Receive to :1.7 /securecall from +15550100 len 1 starts 00",
    ]


def test_other_ports_never_reach_the_agent(harness):
    events = run(harness, *UP, "register :1.7 /securecall 16180", "deliver 16181 16180 77",
                 "deliver 9204 16180 77")
    assert not [e for e in events if e.startswith("dispatch")]
    assert "not delivered 16181" in events and "not delivered 9204" in events


@pytest.mark.parametrize("length,delivered", [(0, True), (133, True), (134, False), (1000, False)])
def test_only_what_one_sms_carries_reaches_the_agent(harness, length, delivered):
    events = run(harness, *UP, "register :1.7 /a 16180", f"deliver 16180 16180 {length}")
    dispatched = [e for e in events if e.startswith("dispatch")]
    assert bool(dispatched) == delivered
    if not delivered:
        assert f"info: Datagram to port 16180 dropped: {length} bytes" in events


def test_without_the_right_to_send_datagrams_no_agent(harness):
    events = run(harness, *UP, "deny", "register :1.9 /a 16180", "deliver 16180 16180 77")
    assert replies(events) == ["org.ofono.Error.AccessDenied"]
    assert not [e for e in events if e.startswith(("agent new", "watch add", "dispatch"))]
    assert "not delivered 16180" in events


@pytest.mark.parametrize("port,reply", [(15999, "org.ofono.Error.InvalidFormat"),
                                        (16000, "ok"), (16999, "ok"),
                                        (17000, "org.ofono.Error.InvalidFormat"),
                                        (2948, "org.ofono.Error.InvalidFormat"),
                                        (9204, "org.ofono.Error.InvalidFormat")])
def test_only_the_application_ports_of_3gpp(harness, port, reply):
    # 2948 (WAP push: MMS) and 9204 (Smart Messaging) belong to oFono itself
    assert replies(run(harness, *UP, f"register :1.7 /a {port}")) == [reply]


def test_missing_arguments_are_refused(harness):
    events = run(harness, *UP, "call :1.7 RegisterAgent", "call :1.7 UnregisterAgent")
    assert replies(events) == ["org.ofono.Error.InvalidArguments"] * 2
    assert not [e for e in events if e.startswith("agent new")]


def test_one_agent_per_port(harness):
    events = run(harness, *UP, "register :1.7 /a 16180", "register :1.8 /b 16180",
                 "register :1.8 /b 16181", "deliver 16180 16180 3", "deliver 16181 16180 3")
    assert replies(events) == ["ok", "org.ofono.Error.InProgress", "ok"]
    assert [e.split(" from")[0] for e in events if e.startswith("dispatch")] == [
        f"dispatch {AGENT}.Receive to :1.7 /a", f"dispatch {AGENT}.Receive to :1.8 /b"]


def test_only_the_owner_unregisters(harness):
    events = run(harness, *UP, "register :1.7 /a 16180",
                 "unregister :1.8 /a 16180",      # another peer
                 "unregister :1.7 /b 16180",      # another path
                 "unregister :1.7 /a 16181",      # another port, nobody there
                 "deliver 16180 16180 2",
                 "unregister :1.7 /a 16180",
                 "deliver 16180 16180 2")
    assert replies(events) == ["ok"] + ["org.ofono.Error.Failed"] * 3 + ["ok"]
    assert len([e for e in events if e.startswith("dispatch")]) == 1
    i = events.index("reply ok", events.index("reply ok") + 1)
    assert events[i - 2:i] == ["release :1.7 /a", "watch remove dst 16180"]
    assert events[-1] == "not delivered 16180"


def test_an_agent_that_leaves_the_bus_frees_its_port(harness):
    events = run(harness, *UP, "register :1.7 /a 16180", "register :1.7 /b 16181",
                 "leave :1.7", "deliver 16180 16180 2", "register :1.8 /c 16180")
    # Gone from the bus: no Release to it, both watches away, the port is free again
    assert not [e for e in events if e.startswith("release")]
    assert sorted(e for e in events if e.startswith("watch remove")) == [
        "watch remove dst 16180", "watch remove dst 16181"]
    assert "not delivered 16180" in events
    assert replies(events) == ["ok", "ok", "ok"]


def test_when_the_sms_atom_goes_every_agent_is_released(harness):
    events = run(harness, *UP, "register :1.7 /a 16180", "register :1.8 /b 16181", "sms down",
                 "sms up", "register :1.9 /c 16180", "deliver 16180 16180 1")
    down = events[events.index(f"unregister interface /ril_0 {MANAGER}"):]
    released = down[:down.index(f"interface remove /ril_0 {MANAGER}")]
    # sms.c drops its watches with the atom: the plugin does not touch them any more
    assert sorted(released[1:]) == ["release :1.7 /a", "release :1.8 /b"]
    # The atom comes back: the interface again, and a new agent works
    assert replies(events) == ["ok", "ok", "ok"]
    assert [e.split(" from")[0] for e in events if e.startswith("dispatch")] == [
        f"dispatch {AGENT}.Receive to :1.9 /c"]


@pytest.mark.parametrize("failing", ["agent", "watch"])
def test_a_failing_agent_or_watch_leaves_nothing_behind(harness, failing):
    events = run(harness, *UP, f"fail {failing}", "register :1.7 /a 16180",
                 "deliver 16180 16180 2", "register :1.7 /a 16180")
    assert replies(events) == ["org.ofono.Error.Failed", "ok"]
    first = events[:events.index("reply org.ofono.Error.Failed")]
    if failing == "watch":
        # The agent made for the port is freed again
        assert first[-2:] == ["watch add failed", "release :1.7 /a"]
    assert "not delivered 16180" in events


def test_without_the_interface_nothing_is_offered(harness):
    events = run(harness, "init", "fail iface", "sms up", "register :1.7 /a 16180")
    assert f"error: Could not create {MANAGER} interface" in events
    assert not [e for e in events if e.startswith("interface add")]
    assert "no interface" in events


def test_a_modem_that_goes_away_is_left_alone(harness):
    # The modem watch's "gone" changes nothing: the SMS atom going away does the cleaning
    events = run(harness, *UP, "modem gone")
    assert events[-1] == f"interface add /ril_0 {MANAGER}"


def test_agents_left_when_the_modem_goes_away_are_released(harness):
    r = subprocess.run([str(harness)], input="\n".join([*UP, "register :1.7 /a 16180"]) + "\n",
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stderr == ""
    after = r.stdout.split("end of input\n", 1)[1].splitlines()
    assert after == [f"unregister interface /ril_0 {MANAGER}", "release :1.7 /a",
                     f"interface remove /ril_0 {MANAGER}"]


# ----- the package -----

def test_package_applies_0004_in_order_and_installs_the_bus_rule():
    pkgbuild = (OFONO / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d ofono -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[:4] == ["0001", "0002", "0003", "0004"]
    assert applied == sorted(applied)
    assert 'install -Dm644 "$srcdir/pocketarch-datagram.conf" -t ' \
        '"$pkgdir/usr/share/dbus-1/system.d"' in pkgbuild


def test_plugin_is_built_in():
    makefile = PATCH.read_text().split("diff --git a/ofono/Makefile.am", 1)[1].split("diff --git", 1)[0]
    assert "+builtin_modules += datagram_agent" in makefile
    assert "+builtin_sources += plugins/datagram-agent.c" in makefile


def test_only_ofono_may_call_the_agents():
    root = ET.parse(OFONO / "pocketarch-datagram.conf").getroot()
    assert [(p.attrib, [a.attrib for a in p]) for p in root.findall("policy")] == [
        ({"user": "root"}, [{"send_interface": AGENT}])]
    # Registering is decided in oFono, by the rule for SendDataMessage: no bus rule opens it
    opened = [f.relative_to(PKG).as_posix() for f in PKG.glob("*/*.conf") if MANAGER in f.read_text()]
    assert opened == []
