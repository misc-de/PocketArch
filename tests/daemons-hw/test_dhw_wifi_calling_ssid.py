# wifi-calling-bridge: what the vendor's side is told of the network's name and the two MAC
# addresses. Whoever runs a Wi-Fi chooses its name, and the radio extension may put the strings it
# gets into an AT command as they are (the address already goes there as "a","b"): a double quote,
# comma, semicolon, backslash or control character in a name goes as "_", on both phones, and what
# is no MAC address where one belongs goes empty. The Wi-Fi itself still counts. Same harness as
# test_dhw_wifi_calling.py.

import pytest

from test_dhw_wifi_calling import AP, AP_I, DEV, DEV_I, QTI, bridge, gb_lines, prop, ssid, state, \
    wifi, wifi_status  # noqa: F401

ASSOCIATED = "request 52;i32 2;i32 7;s16 wlan0;s16 1;s16 {name};s16 {bssid};s16 1500;s16 {mac};s16 1;i32 1;"
MAC, ROUTER = "02:00:00:00:00:01", "02:00:00:00:00:99"

ORDINARY = ["Example", "Café Müller", "My-Net_5G (2.4)", "A" * 32, "a'b", "Ünïcödé Wïfï ✓", "%s%n", " ",
            "\u0122\u012c"]   # their code points end in the bytes of '"' and ','
UNSAFE = [
    ('x",1;+CFUN=0', "x__1_+CFUN=0"),       # ends the string, adds a command
    ("net\r\nAT+CFUN=0", "net__AT+CFUN=0"),   # ends the command line
    ("Bar, 1st floor", "Bar_ 1st floor"), ("a;b", "a_b"), ("back\\slash", "back_slash"), ('"', "_"),
    ("tab\there", "tab_here"), ("bell\x07", "bell_"), ("del\x7f", "del_"),
    ("next\u0085line", "next_line"),          # a control character beyond ASCII
]


def sent(bridge, *replies):
    """The association MediaTek's radio extension gets"""
    r = bridge(*wifi(), *replies, "main", "--", "nm-up", "state", "gb")
    gb = gb_lines(r.stdout)[0]
    return r, gb[gb.index("request 52;"):gb.index("tx-oneway 52;")]


def told_cnd(bridge, *replies):
    """The Wi-Fi status Qualcomm's cnd gets"""
    r = bridge(QTI, *wifi(), *replies, "main", "--", "nm-up", "gb")
    return wifi_status(gb_lines(r.stdout)[0])


@pytest.mark.parametrize("name", ORDINARY)
def test_an_ordinary_name_goes_out_as_it_is(bridge, name):
    r, assoc = sent(bridge, prop(AP, AP_I, "Ssid", ssid(name)))
    assert assoc == ASSOCIATED.format(name=name, bssid=ROUTER, mac=MAC)
    assert f";i32 -55;s16 {name};s16 {ROUTER};i32 4;" in told_cnd(bridge, prop(AP, AP_I, "Ssid", ssid(name)))


@pytest.mark.parametrize("name, told", UNSAFE)
def test_a_character_that_could_end_the_string_is_replaced(bridge, name, told):
    r, assoc = sent(bridge, prop(AP, AP_I, "Ssid", ssid(name)))
    assert assoc == ASSOCIATED.format(name=told, bssid=ROUTER, mac=MAC)
    # The Wi-Fi still counts, and the name is still what tells one network from the next
    assert "wifi=1 if=wlan0 ssid=" in state(r.stdout)


@pytest.mark.parametrize("name, told", UNSAFE)
def test_cnd_gets_the_same_name(bridge, name, told):
    status = told_cnd(bridge, prop(AP, AP_I, "Ssid", ssid(name)))
    assert f";i32 -55;s16 {told};s16 {ROUTER};i32 4;" in status
    assert ";bool 1;" in status, "connected and validated all the same"


def test_a_name_longer_than_a_wifi_name_can_be_ends_there(bridge):
    # 34 bytes; the 32nd is not in the middle of a character
    assert f";s16 1;s16 {'é' * 16};s16 {ROUTER};" in sent(bridge, prop(AP, AP_I, "Ssid", ssid("é" * 17)))[1]
    # 33 bytes: the last character would lie across the limit
    assert f";s16 1;s16 a{'é' * 15};s16 {ROUTER};" in \
        sent(bridge, prop(AP, AP_I, "Ssid", ssid("a" + "é" * 16)))[1]


def test_two_networks_told_the_same_name_are_still_two(bridge):
    r = bridge(*wifi(), prop(AP, AP_I, "Ssid", ssid("a,b")), "main", "--", "nm-up", "gb",
               prop(AP, AP_I, "Ssid", ssid("a;b")), "changed|device", "gb")
    assert "request 52;" in gb_lines(r.stdout)[1], "the change is told, although both go as a_b"


@pytest.mark.parametrize("bssid", ["'02:00:00:00:00:9'", "'02:00:00:00:00:999'",
                                   "'02-00-00-00-00-99'", "'02:00:00:00:00:9g'",
                                   "'\"2:00:00:00:00:99'"])
def test_a_router_address_that_is_none_is_sent_empty(bridge, bssid):
    r, assoc = sent(bridge, prop(AP, AP_I, "HwAddress", bssid))
    assert assoc == ASSOCIATED.format(name="Example", bssid="", mac=MAC)
    assert ";s16 Example;s16 ;i32 4;" in told_cnd(bridge, prop(AP, AP_I, "HwAddress", bssid))


def test_an_own_address_that_is_none_is_sent_empty(bridge):
    r, assoc = sent(bridge, prop(DEV, DEV_I, "HwAddress", "'02:00:00:00:00:0,'"))
    assert assoc == ASSOCIATED.format(name="Example", bssid=ROUTER, mac="")


def test_upper_case_addresses_pass(bridge):
    r, assoc = sent(bridge, prop(AP, AP_I, "HwAddress", "'0A:BC:DE:F0:12:34'"))
    assert ";s16 0A:BC:DE:F0:12:34;" in assoc
