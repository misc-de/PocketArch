# Encrypted calls in Settings (pocketarch-gnome-control-center 0130):
# - cc-plinius-securecall-sim.c: on the page of a SIM card in Mobile Network, "Try Encrypted Calls
#   Automatically" and "For" (all mobile numbers or contacts only), the SIM's switch of
#   pocketarch-securecall (GetSim/SetSim with ModemManager's path of the modem);
# - cc-plinius-securecall.c: on the Privacy page the group "Encrypted Calls": receiving
#   (ReceiveOff, inverted, with a subtitle that follows Listening), hiding the IP address (HideIp),
#   the phone's own key with a copy button and the known phones with Forget.
# org.pocketarch.SecureCall1 is a fake on the test's session bus, with the interface taken from
# the service's own source. Without the service nothing shows.

import re

import pytest

from conftest import PKG
from gcc_harness import (build_panel, call, click, dump, gcc_session, gcc_world, select,  # noqa: F401
                         set_active, settle, wait_for)

NAME, PATH, IFACE = "org.pocketarch.SecureCall1", "/org/pocketarch/SecureCall1", "org.pocketarch.SecureCall1"
MODEM = "/org/freedesktop/ModemManager1/Modem/0"
KEY = "pocketarch-key:1/" + "ab" * 20 + "/" + "cd" * 32


def service_xml():
    """The service's interface, as service.cpp registers it (kApi)."""
    text = (PKG / "pocketarch-securecall" / "service.cpp").read_text()
    xml = re.search(r'kApi = R"\((.*?)\)";', text, re.S).group(1)
    assert f'interface name="{IFACE}"' in xml
    return xml


XML = service_xml()

SIM_GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-securecall-sim.h"

static GtkWidget *list;
static gboolean set_up;

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *group = adw_preferences_group_new ();
    const char *modem = gcc_test_param (t, "modem");

    list = gtk_list_box_new ();
    gtk_widget_add_css_class (list, "boxed-list");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), list);
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (group));
    set_up = cc_plinius_securecall_sim_setup (GTK_LIST_BOX (list), modem);
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "set_up")) {
        json_builder_add_boolean_value (result, set_up);
        return TRUE;
    }
    if (g_str_equal (name, "drop_rows")) {
        /* The SIM's page goes away while the service still has to answer */
        GtkWidget *row;

        while ((row = gtk_widget_get_first_child (list)) != NULL)
            gtk_list_box_remove (GTK_LIST_BOX (list), row);
        json_builder_add_boolean_value (result, TRUE);
        return TRUE;
    }
    return FALSE;
}
'''

PRIVACY_GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-securecall.h"

static gboolean added;
static AdwPreferencesPage *page;

void
gcc_test_setup (GccTest *t)
{
    page = t->page;
    added = cc_plinius_securecall_add (t->page);
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "added")) {
        json_builder_add_boolean_value (result, added);
        return TRUE;
    }
    if (g_str_equal (name, "clipboard")) {
        /* What the copy button put on the clipboard */
        GdkClipboard *clipboard = gtk_widget_get_clipboard (GTK_WIDGET (page));
        GdkContentProvider *content = gdk_clipboard_get_content (clipboard);
        g_auto(GValue) value = G_VALUE_INIT;

        g_value_init (&value, G_TYPE_STRING);
        if (content && gdk_content_provider_get_value (content, &value, NULL))
            json_builder_add_string_value (result, g_value_get_string (&value));
        else
            json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "drop_group")) {
        /* The panel goes away while the service still has to answer */
        GtkWidget *group = GTK_WIDGET (adw_preferences_page_get_group (page, 0));

        adw_preferences_page_remove (page, ADW_PREFERENCES_GROUP (group));
        json_builder_add_boolean_value (result, TRUE);
        return TRUE;
    }
    return FALSE;
}
'''


@pytest.fixture(scope="module")
def sim_program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("securecall-sim"), "securecall-sim",
                       ["cc-plinius-securecall-sim.c"], SIM_GLUE)


@pytest.fixture(scope="module")
def privacy_program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("securecall"), "securecall",
                       ["cc-plinius-securecall.c"], PRIVACY_GLUE)


def securecall(world, automatic=False, contacts_only=False, receive_off=False, hide_ip=False, listening=False,
               key=KEY, peers=(), own=True, replies=None, set_errors=None):
    listed = ", ".join(f"{{'number': <'{n}'>, 'trust': <'{t}'>}}" for n, t in peers)
    world.service("session", NAME, PATH, XML, own=own, set_errors=set_errors, properties={
        "MyKey": repr(key), "Listening": str(listening).lower(), "ReceiveOff": str(receive_off).lower(),
        "HideIp": str(hide_ip).lower()},
        replies={"GetSim": f"({str(automatic).lower()}, {str(contacts_only).lower()})",
                 "GetPeers": f"([{listed}],)" if peers else "(@aa{sv} [],)",
                 "Forget": "(true,)", **(replies or {})})


def calls(world, member):
    return [c["args"] for c in world.calls(NAME, member)]


AUTO = {"type": "AdwSwitchRow", "text": "Try Encrypted Calls Automatically"}
FOR = {"type": "AdwComboRow", "text": "For"}
GROUP = {"type": "AdwPreferencesGroup", "text": "Encrypted Calls"}
RECEIVE = {"type": "AdwSwitchRow", "text": "Receive Encrypted Calls"}
HIDE = {"type": "AdwSwitchRow", "text": "Hide My IP Address"}
KEY_ROW = {"type": "AdwActionRow", "text": "My Key"}
PEERS = {"type": "AdwExpanderRow", "text": "Known Phones"}


def sim_run(program, world, steps, modem=MODEM, **kw):
    return world.run(program, steps, params={"modem": modem}, **kw)


# ------------------------------------------------------------------ each SIM card


def test_sim_switch_off_by_default_without_for(sim_program, gcc_world):
    securecall(gcc_world)
    r = sim_run(sim_program, gcc_world, [call("set_up"), wait_for(**AUTO), dump("s")])
    assert r.value("set_up") is True
    s = r.dump("s")
    row = s.one(**AUTO)
    assert row["active"] is False
    assert row["subtitle"] == "Sends one SMS to each new number to find other PocketArch phones"
    assert not s.has(**FOR)
    assert calls(gcc_world, "GetSim") == [[MODEM]]
    assert calls(gcc_world, "SetSim") == []
    assert not r.warnings()


def test_sim_switch_on_shows_for_with_the_choice(sim_program, gcc_world):
    securecall(gcc_world, automatic=True, contacts_only=True)
    r = sim_run(sim_program, gcc_world, [wait_for(**FOR), dump("s")])
    s = r.dump("s")
    assert s.one(**AUTO)["active"] is True
    assert s.one(**FOR)["selected_text"] == "Contacts Only"
    assert calls(gcc_world, "SetSim") == []


def test_sim_turning_on_sends_it_and_reads_it_back(sim_program, gcc_world):
    securecall(gcc_world, replies={"GetSim": ["(false, false)", "(true, false)"]})
    r = sim_run(sim_program, gcc_world, [wait_for(**AUTO), set_active(True, **AUTO), wait_for(**FOR),
                                         settle(300), dump("s")])
    assert calls(gcc_world, "SetSim") == [[MODEM, True, False]]
    assert calls(gcc_world, "GetSim") == [[MODEM], [MODEM]]
    s = r.dump("s")
    assert s.one(**AUTO)["active"] is True
    assert s.one(**FOR)["selected_text"] == "All Mobile Numbers"
    assert s.one(**AUTO).get("sensitive", True) is True


def test_sim_choosing_contacts_only(sim_program, gcc_world):
    securecall(gcc_world, automatic=True, replies={"GetSim": ["(true, false)", "(true, true)"]})
    r = sim_run(sim_program, gcc_world, [wait_for(**FOR), select(item="Contacts Only", **FOR), settle(300),
                                         dump("s")])
    assert calls(gcc_world, "SetSim") == [[MODEM, True, True]]
    assert r.dump("s").one(**FOR)["selected_text"] == "Contacts Only"


def test_sim_turning_off_hides_for(sim_program, gcc_world):
    securecall(gcc_world, automatic=True, contacts_only=True,
               replies={"GetSim": ["(true, true)", "(false, true)"]})
    r = sim_run(sim_program, gcc_world, [wait_for(**FOR), set_active(False, **AUTO), wait_for(gone=True, **FOR),
                                         settle(300), dump("s")])
    # The choice stays with the service for the next time
    assert calls(gcc_world, "SetSim") == [[MODEM, False, True]]
    assert not r.dump("s").has(**FOR)


def test_sim_refused_change_shows_what_the_service_keeps(sim_program, gcc_world):
    securecall(gcc_world, replies={"SetSim": {"error": "org.freedesktop.DBus.Error.AccessDenied",
                                              "message": "no"}})
    r = sim_run(sim_program, gcc_world, [wait_for(**AUTO), set_active(True, **AUTO), settle(500), dump("s")])
    s = r.dump("s")
    assert s.one(**AUTO)["active"] is False
    assert not s.has(**FOR)
    assert [m["message"] for m in r.warnings()] == ["Cannot change encrypted calls of the SIM card: no"]


def test_sim_without_a_sim_in_the_modem_shows_nothing(sim_program, gcc_world):
    securecall(gcc_world, replies={"GetSim": {"error": "org.pocketarch.SecureCall1.Error.NoSim",
                                              "message": "no SIM in this modem"}})
    r = sim_run(sim_program, gcc_world, [call("set_up"), settle(500), dump("s")])
    assert r.value("set_up") is True
    assert not r.dump("s").has(**AUTO)
    assert not r.warnings()


def test_sim_without_the_service_shows_nothing(sim_program, gcc_world):
    securecall(gcc_world, own=False)
    r = sim_run(sim_program, gcc_world, [settle(500), dump("s")])
    assert not r.dump("s").has(**AUTO)
    assert not r.warnings()


def test_sim_without_a_modem_asks_nothing(sim_program, gcc_world):
    securecall(gcc_world)
    r = sim_run(sim_program, gcc_world, [call("set_up"), settle(300), dump("s")], modem="")
    assert r.value("set_up") is False
    assert calls(gcc_world, "GetSim") == []


def test_sim_without_a_session_bus(sim_program, gcc_world):
    r = sim_run(sim_program, gcc_world, [call("set_up")], session_bus=False)
    assert r.value("set_up") is False
    assert [m["message"] for m in r.warnings()][0].startswith("No session bus for encrypted calls: ")


def test_sim_page_gone_before_the_answer(sim_program, gcc_world):
    securecall(gcc_world, replies={"GetSim": {"delay_ms": 400, "reply": "(true, false)"}})
    r = sim_run(sim_program, gcc_world, [call("drop_rows"), settle(800), dump("s")])
    assert not r.dump("s").has(**AUTO)
    assert not r.warnings()


# ------------------------------------------------------------------ Privacy


def test_group_shows_the_settings_and_the_key(privacy_program, gcc_world):
    securecall(gcc_world, hide_ip=True, listening=True)
    r = gcc_world.run(privacy_program, [call("added"), wait_for(**GROUP), settle(300), dump("s")])
    assert r.value("added") is True
    s = r.dump("s")
    group = s.one(**GROUP)
    assert group["subtitle"] == ("Calls between PocketArch phones, encrypted end to end. "
                                 "Each SIM card's switch is in Mobile Network.")
    receive = s.one(**RECEIVE)
    assert receive["active"] is True
    assert receive["subtitle"] == "Ready for offers from other PocketArch phones"
    hide = s.one(**HIDE)
    assert hide["active"] is True
    assert hide["subtitle"] == ("Looks for other phones through Jami's proxy. During a call, the other phone "
                                "may still see the address")
    assert s.one(**KEY_ROW)["subtitle"] == KEY
    assert not s.has(**PEERS)
    assert calls(gcc_world, "Set") == []
    assert not r.warnings()


@pytest.mark.parametrize("receive_off, listening, text", [
    (False, False, "Ready once a SIM card tries encrypted calls or another phone is known"),
    (True, False, "Offers from other phones are ignored"),
    (True, True, "Offers from other phones are ignored"),
])
def test_receive_says_whether_offers_are_taken(privacy_program, gcc_world, receive_off, listening, text):
    securecall(gcc_world, receive_off=receive_off, listening=listening)
    r = gcc_world.run(privacy_program, [wait_for(**GROUP), settle(200), dump("s")])
    receive = r.dump("s").one(**RECEIVE)
    assert receive["active"] is (not receive_off)
    assert receive["subtitle"] == text


def test_receive_off_and_on_again(privacy_program, gcc_world):
    securecall(gcc_world, listening=True)
    r = gcc_world.run(privacy_program, [wait_for(**GROUP), set_active(False, **RECEIVE), settle(300), dump("off"),
                                        set_active(True, **RECEIVE), settle(300), dump("on")])
    assert calls(gcc_world, "Set") == [[IFACE, "ReceiveOff", True], [IFACE, "ReceiveOff", False]]
    assert r.dump("off").one(**RECEIVE)["subtitle"] == "Offers from other phones are ignored"
    on = r.dump("on").one(**RECEIVE)
    assert on["active"] is True
    assert on["subtitle"] == "Ready for offers from other PocketArch phones"
    assert on.get("sensitive", True) is True


def test_hide_ip(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [wait_for(**GROUP), set_active(True, **HIDE), settle(300), dump("s")])
    assert calls(gcc_world, "Set") == [[IFACE, "HideIp", True]]
    assert r.dump("s").one(**HIDE)["active"] is True


def test_refused_change_reads_the_service_again(privacy_program, gcc_world):
    securecall(gcc_world, set_errors={"HideIp": ("org.freedesktop.DBus.Error.AccessDenied", "no")})
    r = gcc_world.run(privacy_program, [wait_for(**GROUP), set_active(True, **HIDE), settle(500), dump("s")])
    hide = r.dump("s").one(**HIDE)
    assert hide["active"] is False
    assert hide.get("sensitive", True) is True
    assert [m["message"] for m in r.warnings()] == ["Cannot change encrypted calls: no"]


def test_follows_the_service(privacy_program, gcc_world):
    """A SIM's switch turned on elsewhere opens the port: the subtitle follows Listening."""
    securecall(gcc_world)
    control = gcc_world.control("session")
    r = gcc_world.run(privacy_program, [wait_for(**GROUP), settle(200),
                                        control.set_property(PATH, IFACE, "Listening", "true"),
                                        control.set_property(PATH, IFACE, "HideIp", "true"),
                                        wait_for(subtitle="Ready for offers from other PocketArch phones", **RECEIVE),
                                        settle(200), dump("s")])
    s = r.dump("s")
    assert s.one(**HIDE)["active"] is True
    assert calls(gcc_world, "Set") == []


def test_copy_puts_the_key_on_the_clipboard(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [wait_for(**KEY_ROW), click(type="GtkButton", tooltip="Copy"),
                                        call("clipboard")])
    assert r.value("clipboard") == KEY


def test_no_key_no_row(privacy_program, gcc_world):
    securecall(gcc_world, key="")
    r = gcc_world.run(privacy_program, [wait_for(**GROUP), settle(200), dump("s")])
    assert not r.dump("s").has(**KEY_ROW)


def test_known_phones_with_their_state(privacy_program, gcc_world):
    securecall(gcc_world, peers=[("+4915550001", "verified"), ("+4915550002", "unverified"),
                                 ("+4915550003", "changed"), ("+4915550004", "untrusted")])
    r = gcc_world.run(privacy_program, [wait_for(**PEERS), click(**PEERS), settle(400), dump("s")])
    s = r.dump("s")
    assert s.one(**PEERS)["subtitle"] == "4 phones"
    shown = {n["text"]: n["subtitle"] for n in s.find(type="AdwActionRow") if n["text"].startswith("+49")}
    assert shown == {"+4915550001": "Verified", "+4915550002": "Key not verified",
                     "+4915550003": "Key changed", "+4915550004": "Not trusted"}


def test_forget_a_phone(privacy_program, gcc_world):
    securecall(gcc_world, peers=[("+4915550001", "verified")],
               replies={"GetPeers": ["([{'number': <'+4915550001'>, 'trust': <'verified'>}],)", "(@aa{sv} [],)"]})
    r = gcc_world.run(privacy_program, [wait_for(**PEERS), click(**PEERS), settle(300),
                                        click(type="GtkButton", tooltip="Forget"), wait_for(gone=True, **PEERS),
                                        dump("s")])
    assert not r.dump("s").has(**PEERS)
    assert calls(gcc_world, "Forget") == [["+4915550001"]]
    assert len(calls(gcc_world, "GetPeers")) == 2


def test_one_phone_and_odd_entries(privacy_program, gcc_world):
    securecall(gcc_world, replies={"GetPeers": "([{'number': <'+4915550001'>}, {'trust': <'verified'>}, "
                                               "{'number': <''>}],)"})
    r = gcc_world.run(privacy_program, [wait_for(**PEERS), click(**PEERS), settle(300), dump("s")])
    s = r.dump("s")
    assert s.one(**PEERS)["subtitle"] == "1 phone"
    assert [n["subtitle"] for n in s.find(type="AdwActionRow") if n["text"].startswith("+49")] == ["Key not verified"]


def test_forget_refused_is_logged(privacy_program, gcc_world):
    securecall(gcc_world, peers=[("+4915550001", "verified")],
               replies={"Forget": {"error": "org.freedesktop.DBus.Error.Failed", "message": "busy"}})
    r = gcc_world.run(privacy_program, [wait_for(**PEERS), click(**PEERS), settle(300),
                                        click(type="GtkButton", tooltip="Forget"), settle(400), dump("s")])
    assert r.dump("s").has(**PEERS)
    assert [m["message"] for m in r.warnings()] == ["Cannot forget the phone: busy"]


def test_peers_not_listed_is_logged(privacy_program, gcc_world):
    securecall(gcc_world, replies={"GetPeers": {"error": "org.freedesktop.DBus.Error.Failed", "message": "db"}})
    r = gcc_world.run(privacy_program, [wait_for(**GROUP), settle(400), dump("s")])
    assert not r.dump("s").has(**PEERS)
    assert [m["message"] for m in r.warnings()] == ["Cannot list the known phones: db"]


def test_without_the_service_nothing_shows(privacy_program, gcc_world):
    securecall(gcc_world, own=False)
    r = gcc_world.run(privacy_program, [call("added"), settle(500), dump("s")])
    assert r.value("added") is True
    assert not r.dump("s").has(**GROUP)
    assert not r.warnings()


def test_without_a_session_bus(privacy_program, gcc_world):
    r = gcc_world.run(privacy_program, [call("added")], session_bus=False)
    assert r.value("added") is False
    assert [m["message"] for m in r.warnings()][0].startswith("No session bus for encrypted calls: ")


def test_panel_gone_before_the_answer(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [call("drop_group"), settle(500), dump("s")])
    assert not r.dump("s").has(**GROUP)
    assert not r.warnings()


def test_odd_signal_is_ignored(privacy_program, gcc_world):
    securecall(gcc_world)
    control = gcc_world.control("session")
    r = gcc_world.run(privacy_program, [
        wait_for(**GROUP), settle(200),
        control.emit_raw(PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged", "('x',)"),
        control.emit_raw(PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                         "('org.other', {'HideIp': <true>}, @as [])"),
        settle(300), dump("s")])
    assert r.dump("s").one(**HIDE)["active"] is False
    assert not r.warnings()
