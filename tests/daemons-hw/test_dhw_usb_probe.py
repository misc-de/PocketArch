# plinius-usb: a USB-C partner charger detection cannot tell apart (USB PD from a computer and
# from a wall charger look the same, as on the Motorola Edge 50 Ultra: type USB_PD for both) is
# asked once per plug-in: the gadget is bound for a moment, a computer configures it, a charger
# never does. With the network preset the probe is the network, which stays for the computer;
# without it a serial port that goes again. The port, the supplies and the controller's state are
# files in tmp (dhw_usb_phone.py), changed during a run with "put"/"rm".

import os

import pytest

from dhw_usb_phone import Phone, build

CONFIGURED = r"put udc/11201000.usb/state configured\n"
ASKING = "Charger detection cannot tell what the USB-C partner is: offering {} to see whether a computer takes it"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("usb-probe")
    return d, build(d)


@pytest.fixture
def phone(built):
    return Phone(*built).reset()


def pd_supply(phone, kind="USB_PD", online="1", usb_type=None):
    """The phone's USB supply as the Ultra's charger driver shows it: USB PD, no data type"""
    phone.put("power_supply/usb/type", kind + "\n")
    phone.put("power_supply/usb/online", online + "\n")
    phone.put("power_supply/usb/usb_type", (usb_type or "C [PD] PD_PPS") + "\n")


def plugged(phone, *commands, **typec):
    """A USB PD partner the phone takes power from, as main() finds it; the cable looked at"""
    phone.typec(**typec)
    return phone.run("init_power", *commands)


def links(phone):
    cfg = phone.gadget("configs/c.1")
    return {p.name for p in cfg.iterdir() if p.is_symlink()} if cfg.is_dir() else set()


def probe_line(r, nth=0):
    return r.of("state", nth)[3]


def unbound(phone):
    udc = phone.gadget("UDC")
    return not udc.exists() or udc.read_text() == "\n"


# ---- A computer takes it ----

def test_a_computer_takes_the_network_and_keeps_it(phone):
    pd_supply(phone)
    r = plugged(phone, "advance 1000", "state", "timers",
                # What the probe bound stays as it is: nothing writes the binding again
                r"put cfg/usb_gadget/plinius/UDC probe\n", CONFIGURED, "advance 250", "state", "timers")
    assert r.of("advance 1000") == []
    assert probe_line(r) == "probe function=ncm.usb0 done=1 host=0 kept=0"
    assert "probe:250" in r.of("timers")[0]
    assert links(phone) == {"ncm.usb0"}
    assert phone.get("cfg/usb_gadget/plinius/idProduct") == "0x2004\n"
    assert r.of("advance 250") == ["changed Connected true", "changed Error ''", "changed Functions ['ncm']"]
    assert r.of("state", 1)[0].startswith("state connected=1 functions=ncm ")
    assert probe_line(r, 1) == "probe function=- done=1 host=1 kept=0"
    assert "probe" not in r.of("timers", 1)[0]
    assert phone.get("cfg/usb_gadget/plinius/UDC") == "probe\n"
    assert links(phone) == {"ncm.usb0"}
    assert ASKING.format("the network") in r.stderr
    assert "The USB-C partner took the gadget: a computer" in r.stderr


def test_without_the_network_preset_a_serial_port_asks(phone):
    pd_supply(phone)
    r = plugged(phone, "set network_on_connect 0", "advance 1000", "state")
    assert probe_line(r) == "probe function=acm.probe done=1 host=0 kept=0"
    assert links(phone) == {"acm.probe"}
    assert phone.gadget("functions/acm.probe").is_dir()
    assert phone.get("cfg/usb_gadget/plinius/idProduct") == "0x2020\n"
    assert phone.get("cfg/usb_gadget/plinius/UDC") == "11201000.usb"
    assert ASKING.format("a serial port") in r.stderr


def test_the_serial_port_goes_once_a_computer_took_it(phone):
    pd_supply(phone)
    r = plugged(phone, "set network_on_connect 0", "advance 1000", CONFIGURED, "advance 250", "state")
    # The computer stays, nothing is offered it was not asked for
    assert r.of("advance 250") == ["changed Connected true", "changed Error ''"]
    assert r.of("state")[0].startswith("state connected=1 functions=charging only ")
    assert unbound(phone)
    assert links(phone) == set()
    assert not phone.gadget("functions/acm.probe").exists()


def test_a_partner_that_answered_stays_a_computer(phone):
    pd_supply(phone)
    r = plugged(phone, "set network_on_connect 0", "advance 1000", CONFIGURED, "advance 250",
                # Unbound, the controller is no longer configured; the partner is the same
                r"put udc/11201000.usb/state not attached\n", "uevent power_supply USB_PD", "advance 1000",
                "read_connected", "call SetFunctions ncm", "state")
    assert r.of("advance 1000", 1) == []
    assert r.of("read_connected") == ["read_connected 1"]
    assert r.of("call SetFunctions ncm")[-1] == "reply SetFunctions ok"
    assert r.of("state")[0].startswith("state connected=1 functions=ncm ")
    assert phone.get("cfg/usb_gadget/plinius/idProduct") == "0x2004\n"


def test_the_preset_switched_off_while_asking(phone):
    pd_supply(phone)
    r = plugged(phone, "advance 1000", "set network_on_connect 0", CONFIGURED, "advance 250", "state")
    # The network the probe offered goes with the preset
    assert r.of("advance 250") == ["changed Connected true", "changed Error ''"]
    assert probe_line(r) == "probe function=- done=1 host=1 kept=0"
    assert unbound(phone)
    assert links(phone) == set()


# ---- A charger does not ----

def test_a_charger_does_not_answer(phone):
    pd_supply(phone)
    r = plugged(phone, "advance 1000", "advance 3999", "state", "advance 1", "state", "timers",
                "uevent power_supply USB_PD", "advance 1000", "state", "timers")
    assert probe_line(r) == "probe function=ncm.usb0 done=1 host=0 kept=0"
    assert r.of("advance 1") == []
    assert r.of("state", 1)[0].startswith("state connected=0 functions=charging only ")
    assert probe_line(r, 1) == "probe function=- done=1 host=0 kept=0"
    assert "probe" not in r.of("timers")[0]
    assert unbound(phone)
    assert links(phone) == set()
    assert not phone.gadget("functions/ncm.usb0").exists()
    assert "The USB-C partner did not answer: a charger" in r.stderr
    # Asked once: the cable looked at again asks nothing
    assert probe_line(r, 2) == "probe function=- done=1 host=0 kept=0"
    assert "probe" not in r.of("timers", 1)[0]
    assert r.stderr.count("Charger detection cannot tell") == 1


def test_a_new_partner_is_asked_again(phone):
    pd_supply(phone)
    r = plugged(phone, "advance 1000", "advance 4000",
                "rm typec/port0-partner", "uevent typec", "advance 200", "state", "advance 1000",
                r"put typec/port0-partner/supports_usb_power_delivery yes\n", "uevent typec", "advance 200",
                "advance 1000", "state")
    assert probe_line(r) == "probe function=- done=0 host=0 kept=0"
    assert probe_line(r, 1) == "probe function=ncm.usb0 done=1 host=0 kept=0"
    assert r.stderr.count("Charger detection cannot tell") == 2


def test_unplugged_while_asking(phone):
    pd_supply(phone)
    r = plugged(phone, "advance 1000", "rm typec/port0-partner", "uevent typec", "advance 200", "state", "timers",
                "advance 1000", "state")
    assert probe_line(r) == "probe function=- done=0 host=0 kept=0"
    assert "probe" not in r.of("timers")[0]
    assert unbound(phone)
    assert not phone.gadget("functions/ncm.usb0").exists()
    assert r.of("state", 1)[0].startswith("state connected=0 ")
    assert "The USB-C partner" not in r.stderr


def test_the_cable_looked_at_while_asking_waits_for_the_answer(phone):
    pd_supply(phone)
    r = plugged(phone, "advance 1000", "uevent power_supply USB_PD", "advance 1000", "state", "timers")
    assert r.of("advance 1000", 1) == []
    assert probe_line(r) == "probe function=ncm.usb0 done=1 host=0 kept=0"
    assert "probe:" in r.of("timers")[0]


# ---- Not asked ----

@pytest.mark.parametrize("kind,online,usb_type,commands,typec", [
    # USB switched off
    ("USB_PD", "1", None, ["set enabled 0"], {}),
    # Charger detection could tell: a wall charger
    ("USB_DCP", "1", None, [], {}),
    ("USB", "1", "Unknown SDP CDP [DCP]", [], {}),
    # Nothing takes power: no supply online
    ("USB_PD", "0", None, [], {}),
    # The phone powers the partner, or is its host
    ("USB_PD", "1", None, [], {"role": "source", "data": "host"}),
    ("USB_PD", "1", None, [], {"data": "host"}),
    # The power is changing direction
    ("USB_PD", "1", None, ["set hold 5000"], {}),
])
def test_what_is_not_asked(phone, kind, online, usb_type, commands, typec):
    pd_supply(phone, kind, online, usb_type)
    r = plugged(phone, *commands, "advance 1000", "state", "timers", **typec)
    assert probe_line(r) == "probe function=- done=0 host=0 kept=0"
    assert "probe" not in r.of("timers")[0]
    assert not phone.gadget("UDC").exists()
    assert "Charger detection cannot tell" not in r.stderr


def test_a_computer_charger_detection_knows_is_not_asked(phone):
    pd_supply(phone, "USB_CDP")
    r = plugged(phone, "advance 1000", "state")
    assert r.of("advance 1000") == ["changed Connected true", "changed Error ''", "changed Functions ['ncm']"]
    assert probe_line(r) == "probe function=- done=0 host=0 kept=0"


def test_no_partner_no_question(phone):
    pd_supply(phone)
    r = plugged(phone, "uevent power_supply USB_PD", "advance 1000", "state", partner=False)
    assert probe_line(r) == "probe function=- done=0 host=0 kept=0"


# ---- USB switched off and on ----

def test_usb_off_ends_the_question(phone):
    pd_supply(phone)
    r = plugged(phone, "advance 1000", "setprop Enabled false", "state", "timers")
    assert r.of("setprop Enabled false") == ["changed Enabled false", "setprop ok"]
    assert probe_line(r) == "probe function=- done=1 host=0 kept=0"
    assert "probe" not in r.of("timers")[0]
    assert unbound(phone)


def test_usb_on_asks_a_partner_not_asked_while_off(phone):
    pd_supply(phone)
    r = plugged(phone, "set enabled 0", "advance 1000", "setprop Enabled true", "timers", "advance 1000", "state")
    assert "settle:1000" in r.of("timers")[0]
    assert probe_line(r) == "probe function=ncm.usb0 done=1 host=0 kept=0"


# ---- The probe cannot ask ----

@pytest.mark.parametrize("network,commands,why", [
    (1, ["fail write /UDC"], "The USB controller is busy"),
    (1, ["rm udc/11201000.usb"], "No USB controller found"),
    (0, ["fail mkdir acm.probe"], "the function could not be made"),
    (1, ["fail mkdirp strings/0x409"], "the function could not be made"),
])
def test_the_probe_cannot_ask(phone, network, commands, why):
    pd_supply(phone)
    r = plugged(phone, f"set network_on_connect {network}", *commands, "advance 1000", "state", "timers")
    assert probe_line(r) == "probe function=- done=1 host=0 kept=0"
    assert "probe" not in r.of("timers")[0]
    assert r.of("state")[0].startswith("state connected=0 functions=charging only user=0 error= ")
    assert f"Cannot ask the USB-C partner: {why}" in r.stderr
    assert links(phone) == set()
    assert not phone.gadget("functions/acm.probe").exists()
    assert not phone.gadget("functions/ncm.usb0").exists()


# ---- The port and the supplies ----

def test_a_port_registered_later_is_found(phone):
    # UCSI: the port comes from the DSP, after the service started
    pd_supply(phone)
    os.rmdir(phone.d / "typec")
    r = phone.run("init_power", "state")
    assert r.of("state")[1].startswith("power port=- partner=0 ")
    phone.typec()
    r = phone.run("init_power", "set port -", "uevent typec", "uevent typec", "advance 200", "advance 1000",
                  "state")
    assert r.of("state")[1].startswith(f"power port={phone.d}/typec/port0 partner=1 ")
    assert probe_line(r) == "probe function=ncm.usb0 done=1 host=0 kept=0"
    assert r.stderr.count(f"Type-C port: {phone.d}/typec/port0") == 1


@pytest.mark.parametrize("kind,settles", [
    ("USB_PD", True), ("USB_DCP", True), ("USB_C", True), ("USB", True),
    ("Battery", False), ("USBX", False), ("", False),
])
def test_which_supply_events_count(phone, kind, settles):
    r = phone.run(f"uevent power_supply {kind}".rstrip(), "timers")
    assert ("settle:1000" in r.of("timers")[0]) == settles


@pytest.mark.parametrize("kind,online,connected", [
    ("USB_CDP", "1", 1),
    ("USB_DCP", "1", 0),
    ("USB_PD", "1", 0),
    ("USB_CDP", "0", 0),
])
def test_older_supply_types(phone, kind, online, connected):
    pd_supply(phone, kind, online)
    assert phone.run("read_connected").of("read_connected") == [f"read_connected {connected}"]


def test_the_strongest_supply_counts(phone):
    # The PD supply knows nothing, the other one sees a computer's port
    pd_supply(phone)
    phone.put("power_supply/usb2/type", "USB\n")
    phone.put("power_supply/usb2/online", "1\n")
    phone.put("power_supply/usb2/usb_type", "Unknown [SDP] CDP DCP\n")
    assert phone.run("read_connected").of("read_connected") == ["read_connected 1"]
