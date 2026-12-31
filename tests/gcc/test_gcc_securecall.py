# Encrypted calls in Settings (pocketarch-gnome-control-center 0130):
# - cc-plinius-securecall-sim.c: on the page of a SIM card in Mobile Network, "Try Encrypted Calls
#   Automatically" and "For" (all mobile numbers or contacts only), the SIM's switch of
#   pocketarch-securecall (GetSim/SetSim with ModemManager's path of the modem);
# - cc-plinius-securecall.c: on the Privacy page the row "Encrypted Calls" with a page of its own:
#   receiving (ReceiveOff, inverted, with a subtitle that follows Listening), hiding the IP address (HideIp),
#   the phone's own key with a copy button and as a QR code, the known phones with Forget, and
#   "Add Phone…" (AddKey) for another phone's key, typed or handed over as a scanned link (0131).
# org.pocketarch.SecureCall1 is a fake on the test's session bus, with the interface taken from
# the service's own source. Without the service nothing shows.

import re

import pytest

from conftest import PKG
from gcc_harness import (CDIR, build_panel, call, click, dump, gcc_session, gcc_world, select,  # noqa: F401
                         set_active, set_text, settle, wait_for)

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
static CcPanel *panel;

/* The options, on the page the row opens */
static AdwPreferencesPage *
options_page (void)
{
    g_autoptr(GList) subpages = cc_panel_get_subpages (panel);
    AdwNavigationPage *subpage = subpages->data;

    g_assert_cmpstr (adw_navigation_page_get_tag (subpage), ==, CC_PLINIUS_SECURECALL_TAG);
    return ADW_PREFERENCES_PAGE (adw_toolbar_view_get_content (ADW_TOOLBAR_VIEW (
        adw_navigation_page_get_child (subpage))));
}

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *row = cc_plinius_securecall_row_new (t->panel);

    panel = t->panel;
    page = t->page;
    added = row != NULL;
    if (row != NULL)
        gcc_test_add (t, row);
    /* A link handed over with the panel, before the service could answer */
    if (gcc_test_param (t, "open") != NULL)
        cc_plinius_securecall_open_key (panel, gcc_test_param (t, "open"));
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
    if (g_str_equal (name, "open_key")) {
        /* A key handed to the Privacy page (gnome-control-center privacy pocketarch-key:...) */
        json_builder_add_boolean_value (result,
                                        cc_plinius_securecall_open_key (panel, json_array_get_string_element (args, 0)));
        return TRUE;
    }
    if (g_str_equal (name, "drop_group")) {
        /* The panel goes away while the service still has to answer */
        AdwPreferencesPage *options = options_page ();
        GtkWidget *group = GTK_WIDGET (adw_preferences_page_get_group (options, 0));

        adw_preferences_page_remove (options, ADW_PREFERENCES_GROUP (group));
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
    # gnome-desktop's QR code widget is not on the host: a label with its text stands in
    return build_panel(gcc_session, tmp_path_factory.mktemp("securecall"), "securecall",
                       ["cc-plinius-securecall.c"], PRIVACY_GLUE,
                       sources=[CDIR / "gnome_qr_stub.c"], flags=[f"-I{CDIR / 'gnome-desktop'}"])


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
ROW = {"type": "CcListRow", "text": "Encrypted Calls"}
RECEIVE = {"type": "AdwSwitchRow", "text": "Receive Encrypted Calls"}
HIDE = {"type": "AdwSwitchRow", "text": "Hide My IP Address"}
KEY_ROW = {"type": "AdwActionRow", "text": "My Public Key"}
PEERS = {"type": "AdwExpanderRow", "text": "Known Phones"}
QR_ROW = {"type": "AdwButtonRow", "text": "Show My Public Key as QR Code"}
ADD_ROW = {"type": "AdwButtonRow", "text": "Add Phone…"}
# The row on the Privacy page opens the page with the options
OPEN = [wait_for(**ROW), click(**ROW), wait_for(**{"type": "AdwSwitchRow", "text": "Receive Encrypted Calls"})]
ADD_DIALOG = {"type": "AdwDialog", "text": "Add Phone"}
NUMBER = {"type": "AdwEntryRow", "text": "Phone Number"}
KEY_ENTRY = {"type": "AdwEntryRow", "text": "Key"}
SCANNED = {"type": "AdwSwitchRow", "text": "Scanned on the Other Phone"}
ADD = {"type": "GtkButton", "text": "Add"}
OTHER_KEY = "pocketarch-key:1/" + "12" * 20 + "/" + "34" * 32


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
    r = gcc_world.run(privacy_program, [call("added"), *OPEN, settle(300), dump("s")])
    assert r.value("added") is True
    s = r.dump("s")
    assert s.has(type="AdwPreferencesGroup",
                 subtitle="Calls between PocketArch phones, encrypted end to end. "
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
    r = gcc_world.run(privacy_program, [*OPEN, settle(200), dump("s")])
    receive = r.dump("s").one(**RECEIVE)
    assert receive["active"] is (not receive_off)
    assert receive["subtitle"] == text


def test_receive_off_and_on_again(privacy_program, gcc_world):
    securecall(gcc_world, listening=True)
    r = gcc_world.run(privacy_program, [*OPEN, set_active(False, **RECEIVE), settle(300), dump("off"),
                                        set_active(True, **RECEIVE), settle(300), dump("on")])
    assert calls(gcc_world, "Set") == [[IFACE, "ReceiveOff", True], [IFACE, "ReceiveOff", False]]
    assert r.dump("off").one(**RECEIVE)["subtitle"] == "Offers from other phones are ignored"
    on = r.dump("on").one(**RECEIVE)
    assert on["active"] is True
    assert on["subtitle"] == "Ready for offers from other PocketArch phones"
    assert on.get("sensitive", True) is True


def test_hide_ip(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [*OPEN, set_active(True, **HIDE), settle(300), dump("s")])
    assert calls(gcc_world, "Set") == [[IFACE, "HideIp", True]]
    assert r.dump("s").one(**HIDE)["active"] is True


def test_refused_change_reads_the_service_again(privacy_program, gcc_world):
    securecall(gcc_world, set_errors={"HideIp": ("org.freedesktop.DBus.Error.AccessDenied", "no")})
    r = gcc_world.run(privacy_program, [*OPEN, set_active(True, **HIDE), settle(500), dump("s")])
    hide = r.dump("s").one(**HIDE)
    assert hide["active"] is False
    assert hide.get("sensitive", True) is True
    assert [m["message"] for m in r.warnings()] == ["Cannot change encrypted calls: no"]


def test_follows_the_service(privacy_program, gcc_world):
    """A SIM's switch turned on elsewhere opens the port: the subtitle follows Listening."""
    securecall(gcc_world)
    control = gcc_world.control("session")
    r = gcc_world.run(privacy_program, [*OPEN, settle(200),
                                        control.set_property(PATH, IFACE, "Listening", "true"),
                                        control.set_property(PATH, IFACE, "HideIp", "true"),
                                        wait_for(subtitle="Ready for offers from other PocketArch phones", **RECEIVE),
                                        settle(200), dump("s")])
    s = r.dump("s")
    assert s.one(**HIDE)["active"] is True
    assert calls(gcc_world, "Set") == []


def test_copy_puts_the_key_on_the_clipboard(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [*OPEN, wait_for(**KEY_ROW), click(type="GtkButton", tooltip="Copy"),
                                        call("clipboard")])
    assert r.value("clipboard") == KEY


def test_no_key_no_row(privacy_program, gcc_world):
    securecall(gcc_world, key="")
    r = gcc_world.run(privacy_program, [*OPEN, settle(200), dump("s")])
    assert not r.dump("s").has(**KEY_ROW)
    assert not r.dump("s").has(**QR_ROW)
    assert r.dump("s").has(**ADD_ROW), "adding another phone needs no key of its own"


def test_the_key_as_a_qr_code(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [*OPEN, wait_for(**QR_ROW), click(**QR_ROW),
                                        wait_for(type="GnomeQrWidget"), dump("s")])
    dialog = r.dump("s").within(type="AdwDialog", text="My Public Key")
    # The stand-in of the QR code widget (waited for above) shows the text the code holds
    assert KEY in dialog.texts()
    assert any(t.startswith("Scan this code with the other phone: in its Settings under Privacy & Security, "
                            "Encrypted Calls, Add Phone,") for t in dialog.texts())
    assert not r.warnings()


def add_steps(number=None, key=None, scanned=False):
    steps = [*OPEN, wait_for(**ADD_ROW), click(**ADD_ROW), wait_for(**ADD_DIALOG)]
    if number is not None:
        steps.append(set_text(number, **NUMBER))
    if key is not None:
        steps.append(set_text(key, **KEY_ENTRY))
    if scanned:
        steps.append(set_active(True, **SCANNED))
    return steps


def test_add_phone_waits_for_a_number_and_a_key(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [*add_steps(), dump("empty"), set_text("+4915550009", **NUMBER),
                                        dump("number"), set_text("not a key", **KEY_ENTRY), dump("other"),
                                        set_text(f"  {OTHER_KEY}\n", **KEY_ENTRY), dump("both")])
    assert r.dump("empty").one(**ADD).get("sensitive", True) is False
    assert r.dump("number").one(**ADD).get("sensitive", True) is False
    assert r.dump("other").one(**ADD).get("sensitive", True) is False
    assert r.dump("both").one(**ADD).get("sensitive", True) is True
    scanned = r.dump("both").one(**SCANNED)
    assert scanned["active"] is False, "verified only when the person says so"
    assert scanned["subtitle"] == ("Only if the code came from the other phone's own screen: its key then counts "
                                   "as verified")
    assert calls(gcc_world, "AddKey") == []


@pytest.mark.parametrize("scanned", [False, True])
def test_add_phone_gives_the_service_number_and_key(privacy_program, gcc_world, scanned):
    securecall(gcc_world, replies={"AddKey": "()", "GetPeers": [
        "(@aa{sv} [],)", "([{'number': <'+4915550009'>, 'trust': <'verified'>}],)"]})
    r = gcc_world.run(privacy_program, [*add_steps(" +4915550009 ", f" {OTHER_KEY} ", scanned), click(**ADD),
                                        wait_for(gone=True, **ADD_DIALOG), wait_for(**PEERS), dump("s")])
    assert calls(gcc_world, "AddKey") == [["+4915550009", OTHER_KEY, scanned]]
    assert len(calls(gcc_world, "GetPeers")) == 2
    assert r.dump("s").one(**PEERS)["subtitle"] == "1 phone"
    assert not r.warnings()


@pytest.mark.parametrize("error, text", [
    ("org.pocketarch.SecureCall1.Error.BadKey", "This is not the key of a PocketArch phone"),
    ("org.pocketarch.SecureCall1.Error.OwnKey", "This is the key of this phone"),
    ("org.pocketarch.SecureCall1.Error.NotMobile", "Encrypted calls need a mobile number"),
])
def test_add_phone_says_why_the_service_refused(privacy_program, gcc_world, error, text):
    securecall(gcc_world, replies={"AddKey": {"error": error, "message": "no"}})
    r = gcc_world.run(privacy_program, [*add_steps("0301234567", OTHER_KEY), click(**ADD),
                                        wait_for(type="GtkLabel", text=text), dump("s"),
                                        set_text("+4915550009", **NUMBER), dump("typed")])
    s = r.dump("s")
    assert s.has(**ADD_DIALOG), "the dialog stays for another try"
    assert s.one(**ADD).get("sensitive", True) is True
    assert not r.dump("typed").has(type="GtkLabel", text=text), "typing again clears it"
    assert not r.warnings()


def test_add_phone_without_an_answer_is_logged(privacy_program, gcc_world):
    securecall(gcc_world, replies={"AddKey": {"error": "org.freedesktop.DBus.Error.Failed", "message": "db"}})
    r = gcc_world.run(privacy_program, [*add_steps("+4915550009", OTHER_KEY), click(**ADD),
                                        wait_for(type="GtkLabel", text="The phone could not be added")])
    assert [m["message"] for m in r.warnings()] == ["Cannot add the phone: db"]


def test_add_phone_cancelled_adds_nothing(privacy_program, gcc_world):
    securecall(gcc_world)
    gcc_world.run(privacy_program, [*add_steps("+4915550009", OTHER_KEY),
                                    click(type="GtkButton", text="Cancel"), wait_for(gone=True, **ADD_DIALOG)])
    assert calls(gcc_world, "AddKey") == []


def test_add_phone_closed_before_the_answer(privacy_program, gcc_world):
    securecall(gcc_world, replies={"AddKey": {"delay_ms": 400, "error": "org.pocketarch.SecureCall1.Error.BadKey",
                                              "message": "no"}})
    r = gcc_world.run(privacy_program, [*add_steps("+4915550009", OTHER_KEY), click(**ADD),
                                        call("drop_group"), settle(800), dump("s")])
    assert not r.dump("s").has(**ADD_DIALOG)
    assert not r.warnings()


def test_scan_code_opens_the_camera(privacy_program, gcc_world):
    gcc_world.fake_bin.stub("snapshot")
    (gcc_world.data_dir / "applications" / "org.gnome.Snapshot.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Camera\n"
        f"Exec={gcc_world.fake_bin.path / 'snapshot'}\n")
    securecall(gcc_world)
    gcc_world.run(privacy_program, [*add_steps(), click(type="AdwButtonRow", text="Scan Code"), settle(500)])
    assert gcc_world.fake_bin.calls("snapshot") == [[]]


def test_without_a_camera_no_scan(privacy_program, gcc_world):
    """Not installed, or its program is gone"""
    (gcc_world.data_dir / "applications" / "org.gnome.Snapshot.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Camera\nExec=/nonexistent/snapshot\n")
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [*add_steps(), dump("s")])
    assert not r.dump("s").has(type="AdwButtonRow", text="Scan Code")


def test_a_scanned_key_before_the_service_answers(privacy_program, gcc_world):
    """The link opens Settings: the page is there before the service answered"""
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [wait_for(**ADD_DIALOG), dump("s")], params={"open": f" {OTHER_KEY}\n"})
    s = r.dump("s")
    assert s.one(**KEY_ENTRY)["value"] == OTHER_KEY
    assert s.one(**ADD).get("sensitive", True) is False, "the number is still to be typed"


def test_a_scanned_key_goes_into_the_dialog_that_is_open(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [*add_steps("+4915550009"), call("open_key", OTHER_KEY), dump("s")])
    s = r.dump("s")
    assert len(s.find(**ADD_DIALOG)) == 1
    assert s.one(**NUMBER)["value"] == "+4915550009"
    assert s.one(**KEY_ENTRY)["value"] == OTHER_KEY


def test_other_texts_are_not_keys(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [*OPEN, call("open_key", "location", label="subpage"),
                                        call("open_key", "pocketarch-keys", label="almost"), settle(200),
                                        call("drop_group"), call("open_key", OTHER_KEY, label="gone"), dump("s")])
    assert r.value("subpage") is False
    assert r.value("almost") is False
    assert r.value("gone") is False
    assert not r.dump("s").has(**ADD_DIALOG)


def test_known_phones_with_their_state(privacy_program, gcc_world):
    securecall(gcc_world, peers=[("+4915550001", "verified"), ("+4915550002", "unverified"),
                                 ("+4915550003", "changed"), ("+4915550004", "untrusted")])
    r = gcc_world.run(privacy_program, [*OPEN, wait_for(**PEERS), click(**PEERS), settle(400), dump("s")])
    s = r.dump("s")
    assert s.one(**PEERS)["subtitle"] == "4 phones"
    shown = {n["text"]: n["subtitle"] for n in s.find(type="AdwActionRow") if n["text"].startswith("+49")}
    assert shown == {"+4915550001": "Verified", "+4915550002": "Key not verified",
                     "+4915550003": "Key changed", "+4915550004": "Not trusted"}


def test_forget_a_phone(privacy_program, gcc_world):
    securecall(gcc_world, peers=[("+4915550001", "verified")],
               replies={"GetPeers": ["([{'number': <'+4915550001'>, 'trust': <'verified'>}],)", "(@aa{sv} [],)"]})
    r = gcc_world.run(privacy_program, [*OPEN, wait_for(**PEERS), click(**PEERS), settle(300),
                                        click(type="GtkButton", tooltip="Forget"), wait_for(gone=True, **PEERS),
                                        dump("s")])
    assert not r.dump("s").has(**PEERS)
    assert calls(gcc_world, "Forget") == [["+4915550001"]]
    assert len(calls(gcc_world, "GetPeers")) == 2


def test_one_phone_and_odd_entries(privacy_program, gcc_world):
    securecall(gcc_world, replies={"GetPeers": "([{'number': <'+4915550001'>}, {'trust': <'verified'>}, "
                                               "{'number': <''>}],)"})
    r = gcc_world.run(privacy_program, [*OPEN, wait_for(**PEERS), click(**PEERS), settle(300), dump("s")])
    s = r.dump("s")
    assert s.one(**PEERS)["subtitle"] == "1 phone"
    assert [n["subtitle"] for n in s.find(type="AdwActionRow") if n["text"].startswith("+49")] == ["Key not verified"]


def test_forget_refused_is_logged(privacy_program, gcc_world):
    securecall(gcc_world, peers=[("+4915550001", "verified")],
               replies={"Forget": {"error": "org.freedesktop.DBus.Error.Failed", "message": "busy"}})
    r = gcc_world.run(privacy_program, [*OPEN, wait_for(**PEERS), click(**PEERS), settle(300),
                                        click(type="GtkButton", tooltip="Forget"), settle(400), dump("s")])
    assert r.dump("s").has(**PEERS)
    assert [m["message"] for m in r.warnings()] == ["Cannot forget the phone: busy"]


def test_peers_not_listed_is_logged(privacy_program, gcc_world):
    securecall(gcc_world, replies={"GetPeers": {"error": "org.freedesktop.DBus.Error.Failed", "message": "db"}})
    r = gcc_world.run(privacy_program, [*OPEN, settle(400), dump("s")])
    assert not r.dump("s").has(**PEERS)
    assert [m["message"] for m in r.warnings()] == ["Cannot list the known phones: db"]


def test_without_the_service_nothing_shows(privacy_program, gcc_world):
    securecall(gcc_world, own=False)
    r = gcc_world.run(privacy_program, [call("added"), settle(500), dump("s")])
    assert r.value("added") is True
    assert not r.dump("s").has(**ROW)
    assert not r.warnings()


def test_without_a_session_bus(privacy_program, gcc_world):
    r = gcc_world.run(privacy_program, [call("added")], session_bus=False)
    assert r.value("added") is False
    assert [m["message"] for m in r.warnings()][0].startswith("No session bus for encrypted calls: ")


def test_panel_gone_before_the_answer(privacy_program, gcc_world):
    securecall(gcc_world)
    r = gcc_world.run(privacy_program, [call("drop_group"), settle(500), dump("s")])
    assert not r.dump("s").has(**RECEIVE)
    assert not r.warnings()


def test_odd_signal_is_ignored(privacy_program, gcc_world):
    securecall(gcc_world)
    control = gcc_world.control("session")
    r = gcc_world.run(privacy_program, [
        *OPEN, settle(200),
        control.emit_raw(PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged", "('x',)"),
        control.emit_raw(PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                         "('org.other', {'HideIp': <true>}, @as [])"),
        settle(300), dump("s")])
    assert r.dump("s").one(**HIDE)["active"] is False
    assert not r.warnings()


# ------------------------------------------------------------------ the link of a scanned key

PARAMETERS_HARNESS = r'''
#include <glib-object.h>
#include <stdio.h>

/* CcPanel as far as the Privacy panel's parameters go: a subpage by name */
typedef struct { GObject parent; } CcPanel;
typedef struct { GObjectClass parent; } CcPanelClass;
G_DEFINE_TYPE (CcPanel, cc_panel, G_TYPE_OBJECT)
static void
panel_set (GObject *o, guint id, const GValue *v, GParamSpec *p)
{
    GVariant *params = g_value_get_variant (v);
    g_autoptr(GVariant) first = NULL;

    if (params == NULL || g_variant_n_children (params) == 0) {
        printf ("no subpage\n");
        return;
    }
    g_variant_get_child (params, 0, "v", &first);
    printf ("subpage %s\n", g_variant_get_string (first, NULL));
}
static void cc_panel_init (CcPanel *self) {}
static void
cc_panel_class_init (CcPanelClass *klass)
{
    G_OBJECT_CLASS (klass)->set_property = panel_set;
    g_object_class_install_property (G_OBJECT_CLASS (klass), 7,
        g_param_spec_variant ("parameters", NULL, NULL, G_VARIANT_TYPE ("av"), NULL, G_PARAM_WRITABLE));
}

typedef struct { CcPanel parent; gpointer privacy_page; } CcPrivacyPanel;
typedef struct { CcPanelClass parent; } CcPrivacyPanelClass;
static GType cc_privacy_panel_get_type (void);
#define CC_PRIVACY_PANEL(o) ((CcPrivacyPanel *) (o))
#define CC_PANEL(o) ((CcPanel *) (o))
#define CC_PLINIUS_SECURECALL_TAG "encrypted-calls"
static gpointer cc_privacy_panel_parent_class;

static gboolean
cc_plinius_securecall_open_key (CcPanel *panel, const char *text)
{
    gboolean key = g_str_has_prefix (text, "pocketarch-key:");

    printf ("open_key %s %s\n", text, key ? "taken" : "not a key");
    return key;
}

/* Our own way into CcPanel's parameters */
static void
cc_panel_set_parameters (CcPanel *panel, GVariant *parameters)
{
    g_auto(GValue) value = G_VALUE_INIT;

    g_value_init (&value, G_TYPE_VARIANT);
    g_value_set_variant (&value, parameters);
    panel_set (G_OBJECT (panel), 0, &value, NULL);
}

@ENUM@
@SET_PROPERTY@

static void cc_privacy_panel_init (CcPrivacyPanel *self) {}
static void
cc_privacy_panel_class_init (CcPrivacyPanelClass *klass)
{
    GObjectClass *object_class = G_OBJECT_CLASS (klass);

    cc_privacy_panel_parent_class = g_type_class_peek_parent (klass);
@OVERRIDE@
}
G_DEFINE_TYPE (CcPrivacyPanel, cc_privacy_panel_x, cc_panel_get_type ())
static GType cc_privacy_panel_get_type (void) { return cc_privacy_panel_x_get_type (); }
static void cc_privacy_panel_x_init (CcPrivacyPanel *self) { cc_privacy_panel_init (self); }
static void cc_privacy_panel_x_class_init (CcPrivacyPanelClass *klass) { cc_privacy_panel_class_init (klass); }

int
main (int argc, char **argv)
{
    GVariantBuilder b;

    g_variant_builder_init (&b, G_VARIANT_TYPE ("av"));
    for (int i = 1; i < argc; i++)
        g_variant_builder_add (&b, "v", g_variant_new_string (argv[i]));
    g_object_unref (g_object_new (cc_privacy_panel_get_type (), "parameters", g_variant_builder_end (&b), NULL));
    return 0;
}
'''


def function(text, signature):
    """One function of a C file, from its signature to the brace that closes it"""
    start = text.index(signature)
    depth = 0
    for i in range(text.index("{", start), len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if text[i] == "}" and not depth:
            return text[start:i + 1]
    raise AssertionError(f"{signature} does not end")


def block(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


@pytest.fixture(scope="module")
def parameters_program(gcc_session, tmp_path_factory):
    from conftest import compile_c

    source = (gcc_session.tree.root / "panels" / "privacy" / "cc-privacy-panel.c").read_text()
    init = function(source, "static void\ncc_privacy_panel_class_init (CcPrivacyPanelClass *klass)")
    override = "\n".join(line for line in init.splitlines()
                         if "set_property" in line or "override_property" in line)
    d = tmp_path_factory.mktemp("privacy-parameters")
    text = (PARAMETERS_HARNESS
            .replace("@ENUM@", block(source, "enum {\n    PROP_0,", "};"))
            .replace("@SET_PROPERTY@", function(source, "static void\ncc_privacy_panel_set_property ("))
            .replace("@OVERRIDE@", override))
    (d / "parameters.c").write_text(text)
    return compile_c(d / "parameters", [d / "parameters.c"], pkgs=("gobject-2.0",))


def parameters(program, *args):
    import subprocess
    r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=10)
    assert r.returncode == 0 and not r.stderr, r.stderr
    return r.stdout.splitlines()


def test_a_scanned_key_s_link_opens_add_phone(parameters_program):
    """gnome-control-center privacy pocketarch-key:...: the key goes to the page of encrypted calls,
    which opens"""
    assert parameters(parameters_program, OTHER_KEY) == [f"open_key {OTHER_KEY} taken", "subpage encrypted-calls"]


def test_other_parameters_of_the_privacy_panel_name_a_subpage_as_before(parameters_program):
    assert parameters(parameters_program, "location") == ["open_key location not a key", "subpage location"]
    # Nothing given: nothing to show, as before
    assert parameters(parameters_program) == ["no subpage"]


def test_the_link_of_a_key_opens_settings(gcc_session):
    """The camera app opens the code's link with the app for its scheme: this one"""
    entry = (PKG / "pocketarch-gnome-control-center" / "pocketarch-key-handler.desktop").read_text()
    lines = dict(line.split("=", 1) for line in entry.splitlines() if "=" in line)
    assert lines["MimeType"] == "x-scheme-handler/pocketarch-key;"
    assert lines["Exec"] == "gnome-control-center privacy %u"
    assert lines["NoDisplay"] == "true"
    pkgbuild = (PKG / "pocketarch-gnome-control-center" / "PKGBUILD").read_text()
    assert 'install -Dm644 pocketarch-key-handler.desktop -t "$pkgdir/usr/share/applications"' in pkgbuild
    for lang in ("de", "es", "fr", "it", "nl", "pl", "pt", "ru"):
        assert f"Name[{lang}]" in lines and f"Comment[{lang}]" in lines, lang
    # The QR code is drawn by gnome-desktop's widget, which the panel links
    meson = (gcc_session.tree.root / "panels" / "privacy" / "meson.build").read_text()
    assert "gnome_qr_gtk_dep," in meson


@pytest.mark.parametrize("lang", ["de", "es", "fr", "it", "nl", "pl", "pt", "ru"])
def test_every_string_is_translated(lang):
    """Each string of both parts, plurals included, has a translation: msgfmt does not miss one that
    the .po file lacks altogether"""
    package = PKG / "pocketarch-gnome-control-center"
    text = r'((?:"(?:[^"\\]|\\.)*"\s*)+)'

    def joined(literals):
        return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', literals))

    strings = set()
    for name in ("cc-plinius-securecall.c", "cc-plinius-securecall-sim.c"):
        source = (package / name).read_text(encoding="utf-8")
        strings |= {joined(s) for s in re.findall(r"\bP_\s*\(\s*" + text + r"\)", source)}
        strings |= {joined(s) for s in re.findall(r"g_dngettext \(PLINIUS_DOMAIN, " + text, source)}
    assert {"Known Phones", "%u phone", "Try Encrypted Calls Automatically"} <= strings
    po = (package / f"{lang}.po").read_text(encoding="utf-8")
    translated = {joined(i) for i, s in re.findall(
        r"^msgid " + text + r'(?:msgid_plural (?:"(?:[^"\\]|\\.)*"\s*)+)?msgstr(?:\[0\])? ' + text, po, re.M) if joined(s)}
    assert strings <= translated, sorted(strings - translated)
