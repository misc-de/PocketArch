# ctwo-modem-watch (ctwo-device): the Ultra's radio switched off and on once when the modem finds
# no network after a start of the phone. A busctl of its own plays oFono and NetworkManager, with
# their answers as the phone's busctl prints them.

import configparser
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from conftest import PKG, load_script

CTWO = PKG / "ctwo-device"
SCRIPT = CTWO / "ctwo-modem-watch"
watch_mod = load_script(SCRIPT)

# State in a JSON file: {"modems": {path: {online, sim, pin, status, calls, emergency}}, "wwan": …,
# "cures": …, "ignore": [values of Online that are not taken], "dead": …, "log": […]}
BUSCTL = f"""#!{sys.executable}
import json, os, sys
path = os.environ["FAKE_BUS"]
s = json.load(open(path))
a = [x for x in sys.argv[1:] if not x.startswith("--")]
def v(t, d): return {{"type": t, "data": d}}
def out(t, d):
    print(json.dumps({{"type": t, "data": d}})); sys.exit(0)
if a[0] == "get-property":
    out("b", s["wwan"]) if s["wwan"] is not None else sys.exit(1)
assert a[:2] == ["call", "org.ofono"], a
if s.get("dead"):
    print("Call failed: no such name", file=sys.stderr); sys.exit(1)
modem, method = a[2], a[3].removeprefix("org.ofono.") + "." + a[4]
if method == "Manager.GetModems":
    out("a(oa{{sv}})", [[[p, {{"Online": v("b", m["online"]), "Emergency": v("b", m["emergency"])}}]
                       for p, m in s["modems"].items()]])
m = s["modems"][modem]
if method == "SimManager.GetProperties":
    out("a{{sv}}", [{{"Present": v("b", m["sim"]), "PinRequired": v("s", m["pin"])}}])
if method == "NetworkRegistration.GetProperties":
    if not m["online"]: sys.exit(1)
    out("a{{sv}}", [{{"Status": v("s", m["status"]), "Name": v("s", "")}}])
if method == "Modem.GetProperties":
    out("a{{sv}}", [{{"Online": v("b", m["online"])}}])
if method == "VoiceCallManager.GetCalls":
    if m["calls"] is None: sys.exit(1)
    out("a(oa{{sv}})", [[[modem + "/voicecall01", {{}}]] * m["calls"]])
assert method == "Modem.SetProperty" and a[5:8] == ["sv", "Online", "b"], a
on = a[8] == "true"
s["log"].append([modem, on])
if on not in s["ignore"]:
    m["online"] = on
    if on and s["cures"]: m["status"] = "registered"
json.dump(s, open(path, "w"))
"""
INHIBIT = """#!/bin/sh
echo "$*" >> "$FAKE_BUS.inhibit"
while case ${1:-} in --*) true ;; *) false ;; esac; do shift; done
exec "$@"
"""


class Phone:
    def __init__(self, tmp_path, monkeypatch):
        self.file = tmp_path / "bus.json"
        self.now = 1000.0
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name, text in (("busctl", BUSCTL), ("systemd-inhibit", INHIBIT)):
            (bin_dir / name).write_text(text)
            (bin_dir / name).chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_BUS", str(self.file))
        self.write({"modems": {"/ril_0": self.modem(), "/ril_1": self.modem(online=False, sim=False)},
                    "wwan": True, "cures": True, "ignore": [], "log": []})
        # The switch in this process: no eight seconds, and coverage sees it
        self.slept = []
        monkeypatch.setattr(watch_mod, "reset",
                            lambda path: watch_mod.switch(path, sleep=self.slept.append))
        self.watch = watch_mod.Watch(self.now)

    @staticmethod
    def modem(**kw):
        return {"online": True, "sim": True, "pin": "none", "status": "searching", "calls": 0,
                "emergency": False, **kw}

    def read(self):
        return json.loads(self.file.read_text())

    def write(self, state):
        self.file.write_text(json.dumps(state))

    def set(self, modem=None, **kw):
        state = self.read()
        (state["modems"][modem] if modem else state).update(kw)
        self.write(state)

    def run(self, seconds, step=watch_mod.POLL):
        """A look every @step seconds; True when the watch has ended."""
        end = self.now + seconds
        while self.now <= end:
            if self.watch.step(self.now):
                return True
            self.now += step
        return False

    @property
    def switches(self):
        return self.read()["log"]


@pytest.fixture
def phone(tmp_path, monkeypatch):
    return Phone(tmp_path, monkeypatch)


OFF_ON = [["/ril_0", False], ["/ril_0", True]]


def test_a_stuck_modem_is_switched_off_and_on_once(phone, capfd):
    assert not phone.run(165)
    assert phone.switches == []
    assert phone.run(60)
    assert phone.switches == OFF_ON and phone.slept == [watch_mod.OFF]
    err = capfd.readouterr().err
    assert "/ril_0: no network for 180 s, switching the radio off and on" in err
    assert "/ril_0: registered after the switch" in err


def test_a_normal_start_ends_the_watch_without_a_switch(phone, capfd):
    phone.watch.step(phone.now)
    phone.set("/ril_0", status="registered")
    assert phone.run(15)
    assert phone.switches == [] and capfd.readouterr().err == ""


@pytest.mark.parametrize("state", ["registered", "roaming"])
def test_registered_at_the_first_look(phone, state):
    phone.set("/ril_0", status=state)
    assert phone.watch.step(phone.now)


def test_no_network_at_all_costs_one_switch(phone, capfd):
    phone.set(cures=False)
    assert phone.run(3600, step=100)
    assert phone.switches == OFF_ON
    assert phone.now - 1000 == watch_mod.WATCH
    assert "the watch ends" in capfd.readouterr().err


def test_a_gap_in_the_search_starts_the_time_anew(phone):
    # Two SIM cards, so that the registered one does not end the watch
    phone.set("/ril_1", online=True, sim=True, status="denied")
    phone.run(165)
    phone.set("/ril_0", status="registered")
    phone.run(0)
    phone.set("/ril_0", status="searching")
    assert not phone.run(165)
    assert phone.switches == []
    phone.run(30)
    assert phone.switches == OFF_ON


@pytest.mark.parametrize("state", [
    {"online": False}, {"sim": False}, {"pin": "pin"}, {"status": "denied"}, {"emergency": True}])
def test_left_alone(phone, state, capfd):
    phone.set("/ril_0", **state)
    assert phone.run(3600, step=100)
    assert phone.switches == [] and capfd.readouterr().err == ""


@pytest.mark.parametrize("calls", [1, None])
def test_not_during_a_call_but_after_it(phone, calls):
    phone.set("/ril_0", calls=calls)
    phone.run(600)
    assert phone.switches == []
    phone.set("/ril_0", calls=0)
    phone.run(15)
    assert phone.switches == OFF_ON


def test_a_call_that_comes_up_just_before_the_switch(phone, capfd):
    phone.set("/ril_0", calls=1)
    assert not watch_mod.switch("/ril_0", sleep=phone.slept.append)
    assert phone.switches == [] and "a call is up" in capfd.readouterr().err


def test_ofono_away_then_back(phone):
    phone.set(dead=True)
    assert not phone.run(600)
    phone.set(dead=False)
    assert not phone.run(165)
    assert phone.switches == []


def test_each_sim_card_has_its_own_switch(phone):
    phone.set("/ril_1", online=True, sim=True)
    assert phone.run(240)
    assert phone.switches == OFF_ON + [["/ril_1", False], ["/ril_1", True]]


def test_airplane_mode_meanwhile_keeps_the_radio_off(phone, capfd):
    def user(_seconds):
        phone.set(wwan=False)
    assert not watch_mod.switch("/ril_0", sleep=user)
    assert phone.switches == [["/ril_0", False]]
    assert "airplane mode" in capfd.readouterr().err


def test_without_networkmanager_the_radio_comes_back(phone):
    phone.set(wwan=None)
    assert watch_mod.switch("/ril_0", sleep=phone.slept.append)
    assert phone.switches == OFF_ON


def test_a_radio_that_does_not_switch_off_is_switched_on_all_the_same(phone, capfd):
    phone.set(ignore=[False])
    assert watch_mod.switch("/ril_0", sleep=phone.slept.append)
    assert phone.switches == OFF_ON and phone.slept == []
    assert "did not switch off" in capfd.readouterr().err


def test_switching_on_is_tried_again(phone, capfd):
    phone.set(ignore=[True], cures=False)
    phone.run(180)
    assert phone.switches == [["/ril_0", False]] + [["/ril_0", True]] * watch_mod.ON_TRIES
    err = capfd.readouterr().err
    assert "did not switch on again" in err and "the switch failed" in err


@pytest.mark.parametrize("answer", ["", "nonsense", "[]", '{"type": "b"}'])
def test_answers_that_are_none(tmp_path, monkeypatch, answer):
    tool = tmp_path / "busctl"
    tool.write_text(f"#!/bin/sh\necho '{answer}'\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    assert watch_mod.modems() == {} and watch_mod.in_call("/ril_0")


def test_an_answer_that_never_comes(monkeypatch):
    def run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    monkeypatch.setattr(watch_mod.subprocess, "run", run)
    assert watch_mod.busctl("call") is None


def spawn(tmp_path, off, *args):
    """The script itself, with the seconds off and between two looks set for the test."""
    script = tmp_path / "ctwo-modem-watch"
    text = SCRIPT.read_text()
    for name, value in (("OFF = 8", f"OFF = {off}"), ("POLL = 15", "POLL = 0.05"),
                        ("STUCK = 180", "STUCK = 0.1")):
        assert f"\n{name}\n" in text
        text = text.replace(f"\n{name}\n", f"\n{value}\n")
    script.write_text(text)
    return subprocess.Popen([sys.executable, str(script), *args], stderr=subprocess.PIPE, text=True,
                            start_new_session=True)


def test_the_whole_service_switches_with_standby_held_off(phone, tmp_path):
    p = spawn(tmp_path, 0.1)
    err = p.communicate(timeout=60)[1]
    assert p.returncode == 0, err
    assert phone.switches == OFF_ON and "registered after the switch" in err
    held = (tmp_path / "bus.json.inhibit").read_text()
    assert held.count("\n") == 1 and "--what=sleep" in held and held.rstrip().endswith("switch /ril_0")


def test_stopped_while_the_radio_is_off_it_comes_back(phone, tmp_path):
    p = spawn(tmp_path, 60)
    end = time.monotonic() + 30
    while phone.file.read_text().count("false]") == 0 and time.monotonic() < end:
        time.sleep(0.05)
    # As systemd does: every process of the service
    time.sleep(0.5)
    os.killpg(p.pid, signal.SIGTERM)
    p.communicate(timeout=30)
    while len(phone.switches) < 2 and time.monotonic() < end:
        time.sleep(0.05)
    assert phone.switches[-1] == ["/ril_0", True] and phone.read()["modems"]["/ril_0"]["online"]


def inhibit(tmp_path, monkeypatch, body):
    tool = tmp_path / "systemd-inhibit"
    tool.write_text(f"#!/bin/sh\n{body}\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


@pytest.mark.parametrize("code", [0, 1])
def test_the_switch_reports_how_it_went(tmp_path, monkeypatch, code):
    inhibit(tmp_path, monkeypatch, f"exit {code}")
    before = signal.getsignal(signal.SIGTERM)
    assert watch_mod.reset("/ril_0") is (code == 0)
    assert signal.getsignal(signal.SIGTERM) == before


def test_stopped_during_the_switch_it_waits_and_then_ends(tmp_path, monkeypatch):
    done = tmp_path / "done"
    inhibit(tmp_path, monkeypatch, f"kill -TERM $PPID; sleep 0.3; touch '{done}'")
    with pytest.raises(SystemExit):
        watch_mod.reset("/ril_0")
    assert done.exists()


def test_main(phone, monkeypatch, capfd):
    monkeypatch.setattr(watch_mod.signal, "signal", lambda *_: None)
    monkeypatch.setattr(watch_mod.time, "sleep", lambda _s: phone.set("/ril_0", status="registered"))
    assert watch_mod.main([]) == 0 and phone.switches == []
    assert watch_mod.main(["switch", "/ril_0"]) == 0 and phone.switches == OFF_ON
    phone.set("/ril_0", calls=1)
    assert watch_mod.main(["switch", "/ril_0"]) == 1
    assert watch_mod.main(["now"]) == 2 and "usage" in capfd.readouterr().err


def test_unit():
    unit = configparser.ConfigParser(strict=False, interpolation=None)
    unit.optionxform = str
    unit.read(CTWO / "ctwo-modem-watch.service")
    service = unit["Service"]
    assert service["ExecStart"] == "/usr/lib/ctwo/ctwo-modem-watch" and service["Restart"] == "no"
    assert "ofono.service" in unit["Unit"]["After"].split()
    assert service["CapabilityBoundingSet"] == "" and service["RestrictAddressFamilies"] == "AF_UNIX"
    # The journal of the phones keeps notice and above
    assert service["SyslogLevel"] == "notice"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-modem-watch -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert ('ln -s ../ctwo-modem-watch.service '
            '"$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"') in pkgbuild
