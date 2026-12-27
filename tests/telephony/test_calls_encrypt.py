# pocketarch-gnome-calls 0009 and 0010: between two PocketArch phones a call can go on encrypted end
# to end (pocketarch-securecall). The call display gets an Encrypt button and a line saying how
# far it has come (0009, libcall-ui); the ModemManager provider follows the service and keeps a
# mobile call that an encrypted one replaced (0010, Calls). A changed key of the other phone waits
# for the person to accept it, a key no longer trusted greys the button out, and an encrypted call
# shows seven symbols to compare (0011 in the display, 0012 in Calls).
#
# Checked on the prepared tree, so what runs here is the code as shipped:
# - the place of the button and the line in the display's .ui, and their translations;
# - secure_look() of the display, compiled on its own: how each state looks;
# - the CallsMMCall part of 0010, compiled with the rest of Calls faked: what the service's notes,
#   answering, hanging up and the Encrypt button do to the call, timers fired by hand;
# - calls-mm-securecall.c against a dbus-daemon of the test's own, with a stand-in for the service
#   and a program that claims to be it.

import os
import re
import selectors
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

CALLS = PKG / "pocketarch-gnome-calls"
DISPLAY_PATCH = next(CALLS.glob("0009-call-display-*.patch"))
MM_PATCH = next(CALLS.glob("0010-mm-*.patch"))
KEY_DISPLAY_PATCH = next(CALLS.glob("0011-call-display-*.patch"))
KEY_MM_PATCH = next(CALLS.glob("0012-mm-*.patch"))
SERVICE = PKG / "pocketarch-securecall"
LANGS = ("de", "es", "fr", "it", "nl", "pl", "pt", "ru")
CALL = "/org/freedesktop/ModemManager1/Call/7"


def function(text, signature):
    """One function of a C file, from its return type to the brace that closes it."""
    start = text.index(signature)
    depth = 0
    for i in range(text.index("{", start), len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if not depth:
                return text[start:i + 1]
    raise AssertionError(f"{signature} does not end")


def block(text, start, end):
    """From the line that starts with start to the end of the first end after it"""
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


def members(enum):
    return re.findall(r"^\s*([A-Z_]+)(?:\s*=\s*\d+)?,?\s*$", enum, re.M)


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("calls-encrypt")
    try:
        r = run_prepare("pocketarch-gnome-calls", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src"


def ui_objects(prepared):
    root = ET.parse(prepared / "libcall-ui" / "src" / "cui-call-display.ui").getroot()
    return root, {o.get("id"): o for o in root.iter("object") if o.get("id")}


def props(obj):
    return {p.get("name"): p.text for p in obj.findall("property")}


# ---- the package ----

def test_the_pkgbuild_applies_the_patches_where_they_belong():
    pkgbuild = (CALLS / "PKGBUILD").read_text()
    sources = pkgbuild.split("sha256sums")[0]
    for patch, tree in ((DISPLAY_PATCH, "libcall-ui"), (MM_PATCH, "calls"),
                        (KEY_DISPLAY_PATCH, "libcall-ui"), (KEY_MM_PATCH, "calls")):
        assert f'patch -d {tree} -Np1 -i "$srcdir/{patch.name}"' in pkgbuild
        assert patch.name in sources


def test_every_phone_gets_the_service():
    """On the phone Calls brings the service along; the x86_64 preview, without a modem, does
    without, and Calls shows no button there (test_without_the_service_the_button_goes)."""
    pkgbuild = (CALLS / "PKGBUILD").read_text()
    assert "depends_aarch64=(pocketarch-securecall)" in pkgbuild
    assert "pocketarch-securecall" not in block(pkgbuild, "\ndepends=(", ")")
    assert "depends_x86_64" not in pkgbuild


def service_methods():
    """name → (types in, types out) of the service's D-Bus interface"""
    service = (SERVICE / "service.cpp").read_text()
    found = {}
    for name, body in re.findall(r'<method name="(\w+)"(?:/>|>(.*?)</method>)', service, re.S):
        args = re.findall(r'type="([^"]+)" direction="(in|out)"', body)
        found[name] = ("".join(t for t, d in args if d == "in"),
                       "".join(t for t, d in args if d == "out"))
    return service, found


def test_calls_speaks_the_service_s_interface(prepared):
    """Name, path, the methods and the signal 0010 uses are the ones the service offers."""
    mm = prepared / "calls" / "plugins" / "provider" / "mm"
    client = (mm / "calls-mm-securecall.c").read_text()
    call = (mm / "calls-mm-call.c").read_text()
    service, methods = service_methods()
    assert 'kName = "org.pocketarch.SecureCall1"' in service
    assert 'kPath = "/org/pocketarch/SecureCall1"' in service
    assert '#define SECURECALL_NAME  "org.pocketarch.SecureCall1"' in client
    assert '#define SECURECALL_PATH  "/org/pocketarch/SecureCall1"' in client
    assert '#define SECURECALL_IFACE "org.pocketarch.SecureCall1"' in client
    used = {name: args for name, args in
            re.findall(r'calls_mm_securecall_call \("(\w+)",\s*g_variant_new \("\((\w+)\)"', call)}
    assert used == {"Encrypt": "ob", "Answer": "o", "Hangup": "o", "AcceptKey": "o",
                    "Compare": "o", "Confirm": "ob", "GetSymbols": "o"}
    for name, args in used.items():
        assert methods[name][0] == args, name
    # Read as (b), the symbols as (ay)
    for name in ("Hangup", "Encrypt", "AcceptKey", "Compare", "Confirm"):
        assert methods[name][1] == "b", name
    assert methods["GetSymbols"][1] == "ay"
    assert 'g_variant_is_of_type (reply, G_VARIANT_TYPE ("(ay)"))' in call
    assert methods["GetCall"] == ("o", "ss")
    assert '"GetCall", g_variant_new ("(o)", path), G_VARIANT_TYPE ("(ss)")' in client
    assert re.search(r'<signal name="Note"><arg name="\w+" type="s"/><arg name="\w+" type="o"/>',
                     service), "Note(s what, o call)"


def test_the_notes_calls_knows_are_the_ones_the_service_sends(prepared):
    call = (prepared / "calls" / "plugins" / "provider" / "mm" / "calls-mm-call.c").read_text()
    after = function(call, "static CallsCallSecureState\nsecure_after (")
    known = set(re.findall(r'g_strcmp0 \(note, "([a-z-]+)"\)', after)) - {"gone"}
    service = (SERVICE / "service.cpp").read_text()
    sent = set(re.findall(r'"([a-z-]+)"', block(service, "const char* const kNotes[] = {", "};")))
    assert sent, "the service's names of its notes"
    # Ended and key-offer don't change the button: ended ends the call (on_secure_note)
    assert known <= sent
    assert sent - known == {"ended", "key-offer"}


def test_the_states_mean_the_same_in_calls_and_in_the_display(prepared):
    """CallsUiCallData hands the state over by its number."""
    calls_h = (prepared / "calls" / "src" / "calls-call.h").read_text()
    cui_h = (prepared / "libcall-ui" / "src" / "cui-call.h").read_text()
    ours = members(block(calls_h, "typedef enum {\n  CALLS_CALL_SECURE_HIDDEN", "} CallsCallSecureState;"))
    theirs = members(block(cui_h, "typedef enum {\n  CUI_CALL_SECURE_HIDDEN", "} CuiCallSecureState;"))
    assert [m.removeprefix("CALLS_CALL_SECURE_") for m in ours] == \
        [m.removeprefix("CUI_CALL_SECURE_") for m in theirs]
    assert len(ours) == 11
    for enum, calls_first, cui_first, count in (
            ("Compare", "CALLS_CALL_COMPARE_NONE", "CUI_CALL_COMPARE_NONE", 6),
            ("SecureAction", "CALLS_CALL_SECURE_ACCEPT_KEY", "CUI_CALL_SECURE_ACCEPT_KEY", 4)):
        ours = members(block(calls_h, f"typedef enum {{\n  {calls_first}", f"}} CallsCall{enum};"))
        theirs = members(block(cui_h, f"typedef enum {{\n  {cui_first}", f"}} CuiCall{enum};"))
        assert [m.removeprefix("CALLS_CALL_") for m in ours] == \
            [m.removeprefix("CUI_CALL_") for m in theirs]
        assert len(ours) == count, enum
    assert "#define CALLS_CALL_SYMBOLS 7" in calls_h and "#define CUI_CALL_SYMBOLS 7" in cui_h


# ---- the display: where the button and the line are ----

def test_the_button_takes_the_free_cell_of_the_grid(prepared):
    root, objs = ui_objects(prepared)
    grid = objs["gsm_controls"]
    cells = {}
    for child in grid.findall("child"):
        obj = child.find("object")
        assert obj is not None, "no placeholder left in the grid"
        lay = {p.get("name"): p.text for p in obj.find("layout").findall("property")}
        cell = (lay["column"], lay["row"])
        assert cell not in cells, f"two widgets in cell {cell}"
        cells[cell] = obj
    assert "blank" not in objs
    assert cells[("2", "0")].get("id") == "encrypt"
    assert cells[("2", "1")].get("id") == "encrypt_label"
    assert sorted(cells) == [(c, r) for c in "012" for r in "01"]


def test_the_button_looks_like_its_neighbours_and_starts_hidden(prepared):
    root, objs = ui_objects(prepared)
    button, hold = objs["encrypt"], objs["hold"]
    assert button.get("class") == "GtkToggleButton"
    assert props(button)["visible"] == "False", "shown only once the call says so"
    for size in ("width-request", "height-request"):
        assert props(button)[size] == props(hold)[size]
    assert [c.get("name") for c in button.find("style")] == \
        [c.get("name") for c in hold.find("style")]
    signal_ = button.find("signal")
    assert (signal_.get("name"), signal_.get("handler")) == ("toggled", "encrypt_toggled_cb")
    assert props(objs["encrypt_icon"])["icon-name"] == "channel-secure-symbolic"
    assert objs["encrypt_spinner"].get("class") == "AdwSpinner"
    assert props(objs["encrypt_spinner"])["visible"] == "False"
    label = objs["encrypt_label"]
    assert props(label)["visible"] == "False"
    text = [p for p in label.findall("property") if p.get("name") == "label"][0]
    assert (text.text, text.get("translatable")) == ("Encrypt", "True")


def test_the_line_sits_under_the_network(prepared):
    root, objs = ui_objects(prepared)
    status = objs["call_status"]
    children = [c.find("object").get("id") for c in status.findall("child")]
    assert children == ["status", "encryption_indicator", "network", "secure_note", "compare"]
    note = objs["secure_note"]
    assert props(note)["visible"] == "False"
    assert props(note)["wrap"] == "True", "the longest note takes two lines"


def test_the_button_to_compare_symbols_sits_under_the_line(prepared):
    root, objs = ui_objects(prepared)
    button = objs["compare"]
    assert button.get("class") == "GtkButton"
    assert props(button)["visible"] == "False", "shown only in an encrypted call"
    text = [p for p in button.findall("property") if p.get("name") == "label"][0]
    assert (text.text, text.get("translatable")) == ("Compare Symbols", "True")
    signal_ = button.find("signal")
    assert (signal_.get("name"), signal_.get("handler")) == ("clicked", "compare_clicked_cb")


def test_every_widget_is_bound_and_the_handler_exists(prepared):
    source = (prepared / "libcall-ui" / "src" / "cui-call-display.c").read_text()
    for name in ("encrypt", "encrypt_icon", "encrypt_spinner", "encrypt_label", "secure_note",
                 "compare"):
        assert f"gtk_widget_class_bind_template_child (widget_class, CuiCallDisplay, {name});" \
            in source
    for handler in ("encrypt_toggled_cb", "compare_clicked_cb"):
        assert f"gtk_widget_class_bind_template_callback (widget_class, {handler});" in source
    # The display follows the call: when it changes, when the call is set, when its state changes
    assert source.count("update_secure (self);") >= 3
    assert re.search(r'g_signal_connect_object \(call, "secure-changed",\s*'
                     r'G_CALLBACK \(update_secure\)', source)


def test_the_offer_pulses_and_a_changed_key_warns(prepared):
    css = (prepared / "libcall-ui" / "src" / "style.css").read_text()
    assert re.search(r"\.secure-offered \{\s*animation: cui-secure-offered", css)
    assert "@keyframes cui-secure-offered" in css
    assert re.search(r"\.secure-warning \{\s*color: @warning_color;", css)
    # The symbols sit in a dialog, outside the display: not under cui-call-display
    assert re.search(r"^\.secure-symbol \{\s*font-size: 32px;", css, re.M)


# ---- the display: a changed key and comparing symbols ----

def test_a_tap_on_a_changed_key_asks_before_it_is_used(prepared):
    source = (prepared / "libcall-ui" / "src" / "cui-call-display.c").read_text()
    toggled = function(source, "static void\nencrypt_toggled_cb (CuiCallDisplay *self)\n{")
    assert re.search(r"cui_call_get_secure_state \(self->call\) == CUI_CALL_SECURE_KEY_CHANGED\)\s*"
                     r"ask_about_key \(self\);\s*else if", toggled), "never set_secure() for it"
    ask = function(source, "static void\nask_about_key (CuiCallDisplay *self)")
    assert 'adw_alert_dialog_set_response_appearance (dialog, "use", ADW_RESPONSE_DESTRUCTIVE);' in ask
    assert 'adw_alert_dialog_set_default_response (dialog, "cancel");' in ask
    assert 'adw_alert_dialog_set_close_response (dialog, "cancel");' in ask
    response = function(source, "static void\non_key_dialog_response (")
    # Only while the call still waits for it: the dialog may outlive a change of the call
    assert re.search(r'g_strcmp0 \(response, "use"\) == 0 && self->call &&\s*'
                     r'cui_call_get_secure_state \(self->call\) == CUI_CALL_SECURE_KEY_CHANGED\)\s*'
                     r'cui_call_secure_action \(self->call, CUI_CALL_SECURE_ACCEPT_KEY\);', response)
    update = function(source, "static void\nupdate_secure (CuiCallDisplay *self)")
    assert re.search(r"if \(state != CUI_CALL_SECURE_KEY_CHANGED\)\s*"
                     r"close_dialog \(self, &self->key_dialog\);", update)


def test_the_comparison_dialog_follows_the_call(prepared):
    source = (prepared / "libcall-ui" / "src" / "cui-call-display.c").read_text()
    update = function(source, "static void\nupdate_compare_dialog (CuiCallDisplay *self, CuiCallCompare compare)\n{")
    # Opens by itself only when the other phone asks, once
    assert re.search(r"compare == CUI_CALL_COMPARE_REQUESTED && self->last_compare != "
                     r"CUI_CALL_COMPARE_REQUESTED &&\s*!self->compare_dialog\)", update)
    # Goes once there is nothing left to compare
    assert re.search(r"if \(compare != CUI_CALL_COMPARE_REQUESTED && compare != "
                     r"CUI_CALL_COMPARE_WAITING && !shown\) \{\s*close_dialog \(self, "
                     r"&self->compare_dialog\);", update)
    # The answers only once there are symbols to answer about
    assert 'adw_alert_dialog_set_response_enabled (dialog, "differ", shown);' in update
    assert 'adw_alert_dialog_set_response_enabled (dialog, "match", shown);' in update
    assert "symbol_widget (symbols[i] % 64)" in update
    response = function(source, "static void\non_compare_dialog_response (")
    assert "cui_call_get_compare (self->call) != CUI_CALL_COMPARE_SHOWN" in response
    assert re.search(r'"match"\) == 0\)\s*cui_call_secure_action \(self->call, CUI_CALL_SECURE_MATCH\)',
                     response)
    assert re.search(r'"differ"\) == 0\)\s*cui_call_secure_action \(self->call, '
                     r'CUI_CALL_SECURE_NO_MATCH\)', response)
    assert "close_response (dialog, \"close\")" in function(
        source, "static void\nshow_compare_dialog (CuiCallDisplay *self)")
    clicked = function(source, "static void\ncompare_clicked_cb (CuiCallDisplay *self)")
    assert re.search(r"if \(compare == CUI_CALL_COMPARE_NONE \|\| compare == CUI_CALL_COMPARE_FAILED\)"
                     r"\s*cui_call_secure_action \(self->call, CUI_CALL_SECURE_COMPARE\);", clicked)
    # Neither dialog outlives the display or its call
    for fn in ("static void\ncui_call_display_dispose (GObject *object)",
               "void\ncui_call_display_set_call (CuiCallDisplay *self, CuiCall *call)"):
        body = function(source, fn)
        assert "close_dialog (self, &self->key_dialog);" in body, fn
        assert "close_dialog (self, &self->compare_dialog);" in body, fn


# Matrix's emoji verification (spec.matrix.org, "SAS method: emoji"), in its order
MATRIX_SYMBOLS = [
    ("🐶", "Dog"), ("🐱", "Cat"), ("🦁", "Lion"), ("🐎", "Horse"), ("🦄", "Unicorn"), ("🐷", "Pig"),
    ("🐘", "Elephant"), ("🐰", "Rabbit"), ("🐼", "Panda"), ("🐓", "Rooster"), ("🐧", "Penguin"),
    ("🐢", "Turtle"), ("🐟", "Fish"), ("🐙", "Octopus"), ("🦋", "Butterfly"), ("🌷", "Flower"),
    ("🌳", "Tree"), ("🌵", "Cactus"), ("🍄", "Mushroom"), ("🌏", "Globe"), ("🌙", "Moon"),
    ("☁️", "Cloud"), ("🔥", "Fire"), ("🍌", "Banana"), ("🍎", "Apple"), ("🍓", "Strawberry"),
    ("🌽", "Corn"), ("🍕", "Pizza"), ("🎂", "Cake"), ("❤️", "Heart"), ("😀", "Smiley"),
    ("🤖", "Robot"), ("🎩", "Hat"), ("👓", "Glasses"), ("🔧", "Spanner"), ("🎅", "Santa"),
    ("👍", "Thumbs Up"), ("☂️", "Umbrella"), ("⌛", "Hourglass"), ("⏰", "Clock"), ("🎁", "Gift"),
    ("💡", "Light Bulb"), ("📕", "Book"), ("✏️", "Pencil"), ("📎", "Paperclip"), ("✂️", "Scissors"),
    ("🔒", "Lock"), ("🔑", "Key"), ("🔨", "Hammer"), ("☎️", "Telephone"), ("🏁", "Flag"),
    ("🚂", "Train"), ("🚲", "Bicycle"), ("✈️", "Aeroplane"), ("🚀", "Rocket"), ("🏆", "Trophy"),
    ("⚽", "Ball"), ("🎸", "Guitar"), ("🎺", "Trumpet"), ("🔔", "Bell"), ("⚓", "Anchor"),
    ("🎧", "Headphones"), ("📁", "Folder"), ("📌", "Pin"),
]


def display_symbols(prepared):
    source = (prepared / "libcall-ui" / "src" / "cui-call-display.c").read_text()
    table = block(source, "} cui_symbols[64] = {", "};")
    return re.findall(r'\{ "([^"]+)", NC_\("symbol", "([^"]+)"\) \}', table)


def test_the_symbols_are_matrix_s_sixty_four(prepared):
    """The service gives seven numbers below 64 (pocketarch-securecall sas.cpp); the phones of
    both sides show the same symbol for each, whatever their language."""
    assert display_symbols(prepared) == MATRIX_SYMBOLS


# ---- the display: how each state looks ----

LOOK_HARNESS = r"""
#include <glib.h>
#include <stdio.h>
#define _(s) (s)
@ENUM@
@COMPARE@
@STRUCT@
@SECURE_LOOK@
int main(int argc, char **argv)
{
	for (int state = 0; state <= 11; state++)
		for (int ringing = 0; ringing < 2; ringing++)
			for (int verified = 0; verified < 2; verified++)
				for (int compare = 0; compare <= 6; compare++) {
					CuiSecureLook l = secure_look(state, ringing, verified, compare);
					printf("%d|%d|%d|%d|%d|%d|%d|%d|%d|%d|%d|%s\n", state, ringing, verified,
					       compare, l.visible, l.sensitive, l.active, l.busy, l.offered,
					       l.warning, l.compare, l.note ? l.note : "");
				}
	return 0;
}
"""

STATES = ["HIDDEN", "UNAVAILABLE", "OFF", "OFFERED", "TRYING", "CONNECTING", "ON", "KEY_CHANGED",
          "NOT_POSSIBLE", "FAILED", "UNTRUSTED", "UNKNOWN"]
COMPARES = ["NONE", "REQUESTED", "WAITING", "SHOWN", "MISMATCH", "FAILED", "UNKNOWN"]
FLAGS = ("visible", "sensitive", "active", "busy", "offered", "warning", "compare")


@pytest.fixture(scope="module")
def looks(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("secure-look")
    source = (prepared / "libcall-ui" / "src" / "cui-call-display.c").read_text()
    header = (prepared / "libcall-ui" / "src" / "cui-call.h").read_text()
    text = (LOOK_HARNESS
            .replace("@ENUM@", block(header, "typedef enum {\n  CUI_CALL_SECURE_HIDDEN",
                                     "} CuiCallSecureState;"))
            .replace("@COMPARE@", block(header, "typedef enum {\n  CUI_CALL_COMPARE_NONE",
                                        "} CuiCallCompare;"))
            .replace("@STRUCT@", block(source, "typedef struct {\n  gboolean    visible;",
                                       "} CuiSecureLook;"))
            .replace("@SECURE_LOOK@", function(source, "static CuiSecureLook\nsecure_look (")))
    (d / "look.c").write_text(text)
    exe = compile_c(d / "look", [d / "look.c"], pkgs=("glib-2.0",))
    out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout
    table = {}
    for line in out.splitlines():
        state, ringing, verified, compare, *flags, note = line.split("|")
        table[(STATES[int(state)], ringing == "1", verified == "1", COMPARES[int(compare)])] = (
            dict(zip(FLAGS, (f == "1" for f in flags))), note)
    return table


def look(looks, state, ringing=False, verified=False, compare="NONE"):
    flags, note = looks[(state, ringing, verified, compare)]
    return {k for k, v in flags.items() if v}, note


def test_only_an_encrypted_call_tells_its_key_and_comparison(looks):
    """Outside an encrypted call nothing was checked of a key: neither changes how it looks."""
    for state in STATES:
        if state == "ON":
            continue
        for ringing in (False, True):
            for verified in (False, True):
                for compare in COMPARES:
                    assert look(looks, state, ringing, verified, compare) == \
                        look(looks, state, ringing), (state, ringing, verified, compare)
                    assert "compare" not in look(looks, state, ringing)[0]


@pytest.mark.parametrize("state", ["HIDDEN", "UNKNOWN"])
def test_no_button_where_the_call_has_nothing_to_offer(looks, state):
    """SIP calls, emergency calls, calls without the service; a state it doesn't know as well"""
    for ringing in (False, True):
        assert look(looks, state, ringing) == ({"sensitive"}, "")


def test_numbers_it_cannot_be_done_with_grey_it_out(looks):
    assert look(looks, "UNAVAILABLE") == ({"visible"}, "")


def test_a_mobile_number_can_be_tapped(looks):
    assert look(looks, "OFF") == ({"visible", "sensitive"}, "")


def test_an_offer_invites_a_tap_and_says_what_accepts_it(looks):
    flags, ringing = look(looks, "OFFERED", True)
    assert flags == {"visible", "sensitive", "offered"}
    assert ringing == "Encryption offered – answering accepts it"
    flags, talking = look(looks, "OFFERED", False)
    assert flags == {"visible", "sensitive", "offered"}
    assert talking == "Encryption offered – tap Encrypt to accept"


def test_asking_presses_the_button_and_a_second_tap_gives_up(looks):
    assert look(looks, "TRYING") == ({"visible", "sensitive", "active"}, "Trying to encrypt…")


def test_while_it_is_set_up_a_spinner_turns(looks):
    flags, note = look(looks, "CONNECTING")
    assert flags == {"visible", "sensitive", "active", "busy"}
    assert note == "Setting up an encrypted connection…"


def test_once_on_it_stays_on_and_says_whether_the_key_is_verified(looks):
    """The indicator above says it; turning it off would mean another mobile call."""
    assert look(looks, "ON") == ({"visible", "active", "compare"}, "Key not verified")
    assert look(looks, "ON", verified=True) == ({"visible", "active"}, "Key verified")


@pytest.mark.parametrize("compare,note", [
    ("REQUESTED", "The other phone asks to compare symbols"),
    ("WAITING", "Comparing symbols – waiting for the other phone…"),
    ("SHOWN", "Compare the symbols with the other person"),
    ("FAILED", "Comparing symbols did not work out"),
])
def test_while_symbols_are_compared_the_button_opens_them(looks, compare, note):
    """Closed meanwhile, the dialog opens again from the button, verified or not."""
    for verified in (False, True):
        assert look(looks, "ON", verified=verified, compare=compare) == \
            ({"visible", "active", "compare"}, note)


def test_symbols_that_differed_are_said_in_the_warning_color(looks):
    for verified in (False, True):
        assert look(looks, "ON", verified=verified, compare="MISMATCH") == (
            {"visible", "active", "warning"},
            "The symbols differed: someone may be listening in. The key is no longer trusted")


def test_a_comparison_it_does_not_know_is_none(looks):
    assert look(looks, "ON", compare="UNKNOWN") == look(looks, "ON")
    assert look(looks, "ON", True, True, "UNKNOWN") == look(looks, "ON", True, True)


def test_a_changed_key_is_not_encrypted_and_a_tap_checks_it(looks):
    flags, note = look(looks, "KEY_CHANGED")
    assert flags == {"visible", "sensitive", "warning"}
    assert note == "The other phone's key changed – tap Encrypt to check it"
    flags, note = look(looks, "KEY_CHANGED", True)
    assert note == "The other phone's key changed – answer, then tap Encrypt to check it"


def test_a_key_no_longer_trusted_greys_the_button_out(looks):
    for ringing in (False, True):
        assert look(looks, "UNTRUSTED", ringing) == (
            {"visible", "warning"}, "Not encrypted: you no longer trust this phone's key")


@pytest.mark.parametrize("state,note", [
    ("NOT_POSSIBLE", "Encryption not possible: the other phone is not a PocketArch phone or did "
                     "not accept"),
    ("FAILED", "The encrypted connection did not come about"),
])
def test_what_went_wrong_is_said_and_the_button_can_be_tapped_again(looks, state, note):
    assert look(looks, state) == ({"visible", "sensitive"}, note)


def po_entries(path):
    """msgid → (msgstr, fuzzy) of a .po file"""
    entries, fuzzy, key, cur = {}, False, None, {}
    def unquote(s):
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), s)
    for line in path.read_text().splitlines() + [""]:
        if line.startswith("#,"):
            fuzzy = "fuzzy" in line
        elif line.startswith(("msgctxt ", "msgid ", "msgstr ")):
            key = line.split(" ", 1)[0]
            cur[key] = unquote(line.split(" ", 1)[1][1:-1])
        elif line.startswith('"') and key:
            cur[key] += unquote(line[1:-1])
        elif not line.strip():
            if "msgid" in cur and "msgstr" in cur:
                # A text with a context as gettext keeps it: context EOT text
                key_ = cur["msgctxt"] + "\x04" + cur["msgid"] if "msgctxt" in cur else cur["msgid"]
                entries[key_] = (cur["msgstr"], fuzzy)
            cur, key, fuzzy = {}, None, False
    return entries


@pytest.mark.parametrize("lang", LANGS)
def test_every_word_of_it_is_translated(prepared, looks, lang):
    entries = po_entries(prepared / "libcall-ui" / "po" / f"{lang}.po")
    source = (prepared / "libcall-ui" / "src" / "cui-call-display.c").read_text()
    dialogs = set()
    for fn in ("static void\nask_about_key (", "static void\nshow_compare_dialog (",
               "static void\nupdate_compare_dialog (CuiCallDisplay *self, CuiCallCompare compare)\n{"):
        dialogs |= c_texts(function(source, fn))
    texts = {note for _, note in looks.values() if note} | {"Encrypt", "Compare Symbols"} | dialogs
    assert len(texts) == 27
    for text in texts:
        assert text in entries, f"{lang}: {text}"
        translation, fuzzy = entries[text]
        assert translation and not fuzzy, f"{lang}: {text}"


@pytest.mark.parametrize("lang", LANGS)
def test_every_symbol_has_a_name_of_its_own(prepared, lang):
    """Read out by name as well: two symbols with one name would hide a difference."""
    entries = po_entries(prepared / "libcall-ui" / "po" / f"{lang}.po")
    names = []
    for _, name in display_symbols(prepared):
        translation, fuzzy = entries.get("symbol\x04" + name, ("", False))
        assert translation and not fuzzy, f"{lang}: {name}"
        names.append(translation.casefold())
    assert len(set(names)) == 64, lang


def c_texts(code):
    """The texts of _() in C code, with their pieces put together"""
    found = set()
    for pieces in re.findall(r'\b_\(((?:\s*"(?:[^"\\]|\\.)*")+)\s*\)', code):
        found.add("".join(re.findall(r'"((?:[^"\\]|\\.)*)"', pieces)))
    return found


def test_the_translations_are_valid(prepared):
    if subprocess.run(["sh", "-c", "command -v msgfmt"], capture_output=True).returncode:
        pytest.skip("no msgfmt")
    for lang in LANGS:
        r = subprocess.run(["msgfmt", "-c", "-o", os.devnull,
                            str(prepared / "libcall-ui" / "po" / f"{lang}.po")],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


# ---- Calls: what the service's notes do to a call ----

CALL_HARNESS = r"""
#include <gio/gio.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct _MMCall MMCall;
typedef struct _CallsCall CallsCall;
typedef int MMCallStateReason;
/* libmm-glib's (ModemManager-enums.h) */
typedef enum { MM_CALL_STATE_RINGING_IN = 3, MM_CALL_STATE_ACTIVE = 4, MM_CALL_STATE_WAITING = 6,
               MM_CALL_STATE_TERMINATED = 7 } MMCallState;
#define MM_CALL_STATE_REASON_TERMINATED 99
@CALL_STATE@
@SECURE_STATE@
@COMPARE@
@ACTION@
#define CALLS_CALL_SYMBOLS 7
typedef struct _CallsMMCall CallsMMCall;
@STRUCT@

static const char *SECURE[] = { @SECURE_NAMES@ };
static const char *STATE[] = { @STATE_NAMES@ };
static const char *COMPARE[] = { @COMPARE_NAMES@ };
static const char *ACTION[] = { @ACTION_NAMES@ };

/* The call as the rest of Calls sees it */
static CallsCallState state;
static CallsCallSecureState secure;
static int refs;

static gpointer fake_ref(gpointer p) { refs++; return p; }
static void fake_unref(CallsMMCall *c) { refs--; }
G_DEFINE_AUTOPTR_CLEANUP_FUNC(CallsMMCall, fake_unref)
#undef g_object_ref
#define g_object_ref(x) fake_ref(x)
#define CALLS_CALL(x) ((CallsCall *)(x))
#define CALLS_MM_CALL(x) ((CallsMMCall *)(x))
#define CALLS_IS_MM_CALL(x) ((x) != NULL)

static CallsCallState calls_call_get_state(CallsCall *c) { return state; }
static void calls_call_set_state(CallsCall *c, CallsCallState s)
{ state = s; printf("state=%s\n", STATE[s]); }
static CallsCallSecureState calls_call_get_secure_state(CallsCall *c) { return secure; }
static void calls_call_set_secure_state(CallsCall *c, CallsCallSecureState s)
{ if (s != secure) printf("secure=%s\n", SECURE[s]); secure = s; }
static void calls_call_set_encrypted(CallsCall *c, gboolean on) { printf("encrypted=%d\n", on); }
static gboolean verified;
static CallsCallCompare compare;
static guint8 symbols[CALLS_CALL_SYMBOLS];
static void calls_call_set_secure_verified(CallsCall *c, gboolean v)
{ if (v != verified) printf("verified=%d\n", v); verified = v; }
static CallsCallCompare calls_call_get_compare(CallsCall *c) { return compare; }
static void calls_call_set_compare(CallsCall *c, CallsCallCompare k, const guint8 *s)
{
	guint8 now[CALLS_CALL_SYMBOLS] = { 0 };
	if (s)
		memcpy(now, s, sizeof now);
	if (k == compare && !memcmp(now, symbols, sizeof now))
		return;
	compare = k;
	memcpy(symbols, now, sizeof now);
	printf("compare=%s", COMPARE[k]);
	for (int i = 0; s && i < CALLS_CALL_SYMBOLS; i++)
		printf(" %u", s[i]);
	printf("\n");
}
static void set_disconnect_reason(CallsMMCall *self, MMCallStateReason r) { printf("reason=%d\n", r); }
static const char *mm_call_get_path(MMCall *m) { return "@CALL@"; }
static void calls_mm_call_do_answer(CallsCall *c) { puts("mm=accept"); }
static void calls_mm_call_do_hang_up(CallsCall *c) { puts("mm=hangup"); }

/* Timers, fired by hand */
typedef struct { guint secs; GSourceFunc fn; gpointer data; gboolean live; } Timer;
static Timer timers[64];
static guint n_timers;
static guint fake_timeout(guint secs, GSourceFunc fn, gpointer data)
{
	timers[n_timers] = (Timer) { secs, fn, data, TRUE };
	printf("timer+%u\n", secs);
	return ++n_timers;
}
static gboolean fake_remove(guint id)
{
	timers[id - 1].live = FALSE;
	printf("timer-%u\n", timers[id - 1].secs);
	return TRUE;
}
#define g_timeout_add_seconds fake_timeout
#define g_source_remove fake_remove

/* ModemManager's own state of the call: rings unless told otherwise (mm:STATE) */
static MMCallState mm_state = MM_CALL_STATE_RINGING_IN;
static MMCallState mm_call_get_state(MMCall *c) { return mm_state; }

/* The service */
static void (*watcher)(const char *, const char *, gpointer);
static gpointer watcher_data;
static GAsyncReadyCallback pending_cb[8];
static gpointer pending_data[8];
static int n_pending;
static GVariant *reply;
static void calls_mm_securecall_watch(const char *path, void (*fn)(const char *, const char *, gpointer),
                                      gpointer data)
{ watcher = fn; watcher_data = data; printf("watch=%s\n", path); }
static void calls_mm_securecall_ask(const char *path) { printf("ask=%s\n", path); }
static void calls_mm_securecall_call(const char *method, GVariant *args, GAsyncReadyCallback cb,
                                     gpointer data)
{
	g_autofree char *text = g_variant_print(g_variant_ref_sink(args), FALSE);
	g_variant_unref(args);
	printf("service=%s %s\n", method, text);
	pending_cb[n_pending] = cb;
	pending_data[n_pending++] = data;
}
static GVariant *calls_mm_securecall_call_finish(GAsyncResult *res, GError **error)
{
	if (!reply)
		g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_FAILED, "no such method");
	return reply;
}

/* ---- the part of calls-mm-call.c ---- */
@SECTION@
/* ---- */

int main(int argc, char **argv)
{
	CallsMMCall call = { 0 };

	state = CALLS_CALL_STATE_INCOMING;
	for (int i = 1; i < argc; i++) {
		char *a = argv[i];
		if (!strcmp(a, "watch"))
			calls_mm_call_watch_secure(&call);
		else if (!strncmp(a, "note:", 5)) {
			char *kind = a + 5, *note = strchr(kind, ':');
			*note++ = 0;
			watcher(strcmp(kind, "-") ? kind : NULL, note, watcher_data);
		} else if (!strncmp(a, "state:", 6)) {
			for (guint s = 0; s < G_N_ELEMENTS(STATE); s++)
				if (!strcmp(STATE[s], a + 6))
					state = s;
		} else if (!strncmp(a, "mm:", 3))
			mm_state = !strcmp(a + 3, "active") ? MM_CALL_STATE_ACTIVE :
				!strcmp(a + 3, "waiting") ? MM_CALL_STATE_WAITING : MM_CALL_STATE_TERMINATED;
		else if (!strcmp(a, "end"))
			printf("holds=%d\n", secure_holds_end(&call, 5));
		else if (!strcmp(a, "carried"))
			printf("carried=%d\n", calls_mm_call_get_carried(&call));
		else if (!strcmp(a, "answer"))
			calls_mm_call_answer(CALLS_CALL(&call));
		else if (!strcmp(a, "hangup"))
			calls_mm_call_hang_up(CALLS_CALL(&call));
		else if (!strncmp(a, "encrypt:", 8))
			calls_mm_call_set_secure(CALLS_CALL(&call), a[8] == '1');
		else if (!strncmp(a, "action:", 7)) {
			for (guint k = 0; k < G_N_ELEMENTS(ACTION); k++)
				if (!strcmp(ACTION[k], a + 7))
					calls_mm_call_secure_action(CALLS_CALL(&call), k);
		}
		else if (!strncmp(a, "fire:", 5)) {
			for (guint t = 0; t < n_timers; t++)
				if (timers[t].live && timers[t].secs == (guint) atoi(a + 5)) {
					timers[t].live = FALSE;
					printf("fired=%u\n", timers[t].secs);
					timers[t].fn(timers[t].data);
					break;
				}
		} else if (!strncmp(a, "reply:", 6)) {
			GAsyncReadyCallback cb = pending_cb[0];
			gpointer data = pending_data[0];
			memmove(pending_cb, pending_cb + 1, sizeof(pending_cb) - sizeof(*pending_cb));
			memmove(pending_data, pending_data + 1, sizeof(pending_data) - sizeof(*pending_data));
			n_pending--;
			if (!strcmp(a + 6, "error"))
				reply = NULL;
			else if (!strncmp(a + 6, "ay:", 3)) {
				/* The symbols: numbers, comma between */
				guint8 bytes[16];
				gsize n = 0;
				for (char *s = a + 9; *s && n < sizeof bytes; s += strcspn(s, ","), s += !!*s)
					bytes[n++] = atoi(s);
				reply = g_variant_ref_sink(g_variant_new("(@ay)", g_variant_new_fixed_array(
					G_VARIANT_TYPE_BYTE, bytes, n, 1)));
			} else if (!strcmp(a + 6, "s"))
				reply = g_variant_ref_sink(g_variant_new("(s)", "not what was asked"));
			else
				reply = g_variant_ref_sink(g_variant_new("(b)", !strcmp(a + 6, "true")));
			cb(NULL, (GAsyncResult *) &call, data);
		} else {
			fprintf(stderr, "unknown step %s\n", a);
			return 2;
		}
	}
	/* An unanswered method call holds the call */
	printf("refs=%d pending=%d\n", refs - n_pending, n_pending);
	return 0;
}
"""


@pytest.fixture(scope="module")
def call_harness(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("mm-call-secure")
    source = (prepared / "calls" / "plugins" / "provider" / "mm" / "calls-mm-call.c").read_text()
    header = (prepared / "calls" / "src" / "calls-call.h").read_text()
    call_state = block(header, "typedef enum {\n  CALLS_CALL_STATE_UNKNOWN", "} CallsCallState;")
    secure_state = block(header, "typedef enum {\n  CALLS_CALL_SECURE_HIDDEN", "} CallsCallSecureState;")
    compare = block(header, "typedef enum {\n  CALLS_CALL_COMPARE_NONE", "} CallsCallCompare;")
    action = block(header, "typedef enum {\n  CALLS_CALL_SECURE_ACCEPT_KEY", "} CallsCallSecureAction;")
    start = source.index("/* ----- end-to-end encryption (pocketarch-securecall) ----- */")
    end_fn = function(source, "gboolean\ncalls_mm_call_get_carried (CallsMMCall *self)\n{")
    section = source[start:source.index(end_fn) + len(end_fn)]
    names = lambda enum, prefix: ", ".join(f'"{m.removeprefix(prefix)}"' for m in members(enum))
    text = (CALL_HARNESS
            .replace("@CALL_STATE@", call_state)
            .replace("@SECURE_STATE@", secure_state)
            .replace("@COMPARE@", compare)
            .replace("@ACTION@", action)
            .replace("@COMPARE_NAMES@", names(compare, "CALLS_CALL_COMPARE_"))
            .replace("@ACTION_NAMES@", names(action, "CALLS_CALL_SECURE_"))
            .replace("@STRUCT@", block(source, "struct _CallsMMCall {", "};"))
            .replace("@SECURE_NAMES@", names(secure_state, "CALLS_CALL_SECURE_"))
            .replace("@STATE_NAMES@", names(call_state, "CALLS_CALL_STATE_"))
            .replace("@CALL@", CALL)
            .replace("@SECTION@", section))
    (d / "call.c").write_text(text)
    return compile_c(d / "call", [d / "call.c"], pkgs=("gio-2.0",),
                     flags=("-Wno-unused-variable", "-Wno-unused-but-set-variable",
                            "-Wno-unused-function"))


def steps(harness, *args):
    """What the call does, step by step; the references it took are all given back"""
    r = subprocess.run([str(harness), "watch", *args], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[0] == f"watch={CALL}", "watched by its ModemManager path"
    assert lines[-1].startswith("refs=0 "), "a reference left behind"
    return lines[1:-1]


def test_a_landline_greys_the_button_out(call_harness):
    assert steps(call_harness, "note:other:") == ["secure=UNAVAILABLE"]


def test_a_mobile_number_shows_the_button(call_harness):
    assert steps(call_harness, "note:mobile:") == ["secure=OFF"]


def test_an_offer_that_came_before_the_call_shows_at_once(call_harness):
    assert steps(call_harness, "note:mobile:offer-for-call") == ["secure=OFFERED"]


def test_a_call_the_service_does_not_know_yet_is_asked_about_three_times(call_harness):
    """The service hears of a new call from ModemManager as well, maybe a moment later."""
    out = steps(call_harness, "note:none:", "fire:1", "note:none:", "fire:1", "note:none:",
                "fire:1", "note:none:")
    assert out == ["timer+1", "fired=1", f"ask={CALL}"] * 3
    assert steps(call_harness, "note:none:", "fire:1", "note:mobile:") == \
        ["timer+1", "fired=1", f"ask={CALL}", "secure=OFF"]


def test_a_note_newer_than_the_answer_to_the_question_stands(call_harness):
    assert steps(call_harness, "note:-:trying", "note:mobile:") == ["secure=TRYING"]
    assert steps(call_harness, "note:-:trying", "note:mobile:connecting") == ["secure=TRYING"]


def test_answering_takes_an_offer(call_harness):
    """The mobile call keeps ringing; the service answers it itself should Jami fail."""
    out = steps(call_harness, "note:mobile:offer-for-call", "answer")
    assert out == ["secure=OFFERED", f"service=Answer ('{CALL}',)", "secure=CONNECTING",
                   "state=ACTIVE"]
    assert steps(call_harness, "note:mobile:offer-for-call", "answer", "reply:true")[-1] == \
        "state=ACTIVE"


@pytest.mark.parametrize("mm", ["", "mm:waiting"])
def test_a_service_that_does_not_answer_leaves_no_call_ringing(call_harness, mm):
    """The call shows as active already: Calls answers the mobile call itself, once."""
    ringing = ["note:mobile:offer-for-call", *([mm] if mm else []), "answer"]
    # Refused, no answer in time, or gone before it could answer
    out = steps(call_harness, *ringing, "reply:error")
    assert out[-3:] == ["state=ACTIVE", "secure=OFF", "mm=accept"]
    # Gone after it took the answer (it crashed while the encrypted call came up)
    out = steps(call_harness, *ringing, "reply:true", "note:-:gone")
    assert out[-3:] == ["state=ACTIVE", "secure=HIDDEN", "mm=accept"]
    for both in (("reply:error", "note:-:gone"), ("note:-:gone", "reply:error")):
        assert steps(call_harness, *ringing, *both).count("mm=accept") == 1


def test_a_call_the_service_does_not_tell_calls_about_is_answered(call_harness):
    """The service refuses GetCall and Answer to a Calls whose profile is not enforced, but its notes
    are signals and come all the same: the offer after the last question shows, answering it works."""
    asked = ["note:none:", "fire:1"] * 3 + ["note:none:"]
    out = steps(call_harness, *asked, "note:-:offer-for-call", "answer", "reply:error")
    assert out[-6:] == ["secure=OFFERED", f"service=Answer ('{CALL}',)", "secure=CONNECTING",
                        "state=ACTIVE", "secure=OFF", "mm=accept"]


def test_only_a_call_that_still_rings_is_answered_after_all(call_harness):
    ringing = ["note:mobile:offer-for-call", "answer"]
    # The service answered it itself as Jami failed, or the other side gave up
    for mm in ("mm:active", "mm:terminated"):
        for end in (["reply:error"], ["reply:true", "note:-:gone"]):
            assert "mm=accept" not in steps(call_harness, *ringing, mm, *end)
    # Hung up here meanwhile
    out = steps(call_harness, *ringing, "hangup", "reply:error")
    assert out[-2:] == ["mm=hangup", "secure=OFF"]
    # Replaced: the encrypted call goes with the service, the mobile one is not touched
    assert "mm=accept" not in steps(call_harness, *ringing, "reply:true", "note:-:replaced", "note:-:gone")
    # Not answered: nobody but the person does that
    assert "mm=accept" not in steps(call_harness, ringing[0], "note:-:gone")


def test_without_an_offer_answering_is_as_before(call_harness):
    assert steps(call_harness, "note:mobile:", "answer") == ["secure=OFF", "mm=accept"]
    assert steps(call_harness, "answer") == ["mm=accept"]


def test_the_encrypted_call_carries_the_mobile_one_on(call_harness):
    out = steps(call_harness, "note:mobile:offer-for-call", "answer", "end", "carried",
                "note:-:replaced", "carried", "end", "note:-:ended", "carried")
    assert out == [
        "secure=OFFERED", f"service=Answer ('{CALL}',)", "secure=CONNECTING", "state=ACTIVE",
        # The service hung up the mobile call: held back while the encrypted one comes up
        "timer+3", "holds=1", "carried=1",
        "timer-3", "encrypted=1", "secure=ON", "carried=1",
        # Once replaced, the end of the mobile call is not the end of the call
        "holds=1",
        "reason=99", "state=DISCONNECTED", "carried=0",
    ]


def test_a_call_made_shows_up_active_when_replaced(call_harness):
    out = steps(call_harness, "state:ALERTING", "note:mobile:", "note:-:trying",
                "note:-:connecting", "note:-:replaced")
    assert out == ["secure=OFF", "secure=TRYING", "secure=CONNECTING", "encrypted=1",
                   "state=ACTIVE", "secure=ON"]
    out = steps(call_harness, "state:ACTIVE", "note:mobile:", "note:-:replaced")
    assert out == ["secure=OFF", "encrypted=1", "secure=ON"], "already active: left so"


def test_the_mobile_call_ends_after_all_when_the_encrypted_one_does_not_come(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:connecting", "end", "fire:3")
    assert out == ["secure=OFF", "secure=CONNECTING", "timer+3", "holds=1", "fired=3",
                   "reason=5", "state=DISCONNECTED"]


@pytest.mark.parametrize("note,shown", [("failed", "FAILED"), ("not-possible", "NOT_POSSIBLE"),
                                        ("unencrypted", "OFF")])
def test_word_that_it_failed_ends_the_held_back_call_at_once(call_harness, note, shown):
    out = steps(call_harness, "note:mobile:", "note:-:connecting", "end", f"note:-:{note}")
    assert out[:4] == ["secure=OFF", "secure=CONNECTING", "timer+3", "holds=1"]
    assert out[4:7] == ["timer-3", "reason=5", "state=DISCONNECTED"]
    assert out[7] == f"secure={shown}"


@pytest.mark.parametrize("note", ["ended", "gone"])
def test_the_held_back_call_ends_when_the_service_ends_or_goes(call_harness, note):
    out = steps(call_harness, "note:mobile:", "note:-:connecting", "end", f"note:-:{note}")
    assert out[4:7] == ["timer-3", "reason=5", "state=DISCONNECTED"]


def test_a_mobile_call_that_ends_otherwise_just_ends(call_harness):
    assert steps(call_harness, "note:mobile:", "end", "carried") == ["secure=OFF", "holds=0",
                                                                     "carried=0"]
    assert steps(call_harness, "end") == ["holds=0"]
    # Held back once only: its second end is not held back again
    out = steps(call_harness, "note:mobile:", "note:-:connecting", "end", "end")
    assert out[-1] == "holds=0"


def test_an_encrypted_call_ends_with_the_service(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:gone", "carried")
    assert out[-3:] == ["reason=99", "state=DISCONNECTED", "carried=0"]
    assert "secure=HIDDEN" not in out, "it was encrypted to the end"


def test_without_the_service_the_button_goes(call_harness):
    assert steps(call_harness, "note:mobile:", "note:-:gone") == ["secure=OFF", "secure=HIDDEN"]


def test_a_changed_key_is_not_encrypted_until_the_person_accepts_it(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:key-changed", "action:ACCEPT_KEY",
                "reply:true", "note:-:trying", "note:-:replaced")
    assert out == ["secure=OFF", "secure=KEY_CHANGED", f"service=AcceptKey ('{CALL}',)",
                   "secure=TRYING", "encrypted=1", "state=ACTIVE", "secure=ON"]
    # A ringing call with a changed key is answered as a mobile call
    assert steps(call_harness, "note:mobile:key-changed", "answer") == \
        ["secure=KEY_CHANGED", "mm=accept"]
    # Without the service the warning goes with the button: nothing is encrypted
    assert steps(call_harness, "note:mobile:key-changed", "note:-:gone")[-1] == "secure=HIDDEN"


@pytest.mark.parametrize("answer", ["false", "error"])
def test_a_new_key_the_service_could_not_use_is_not_possible(call_harness, answer):
    out = steps(call_harness, "note:mobile:key-changed", "action:ACCEPT_KEY", f"reply:{answer}")
    assert out == ["secure=KEY_CHANGED", f"service=AcceptKey ('{CALL}',)", "secure=NOT_POSSIBLE",
                   "timer+8"]


def test_only_a_changed_key_is_accepted(call_harness):
    assert steps(call_harness, "note:mobile:", "action:ACCEPT_KEY") == ["secure=OFF"]
    assert steps(call_harness, "action:ACCEPT_KEY") == []


def test_a_key_no_longer_trusted_is_said(call_harness):
    assert steps(call_harness, "note:mobile:", "note:-:untrusted") == \
        ["secure=OFF", "secure=UNTRUSTED"]
    assert steps(call_harness, "note:mobile:untrusted") == ["secure=UNTRUSTED"]
    # Encrypt asks the service, which refuses with a note of its own
    out = steps(call_harness, "note:mobile:untrusted", "encrypt:1", "note:-:untrusted", "reply:false")
    assert out == ["secure=UNTRUSTED", f"service=Encrypt ('{CALL}', true)", "secure=NOT_POSSIBLE",
                   "timer+8"]


def test_a_verified_key_is_said_until_the_encrypted_call_ends(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:verified", "note:-:ended")
    assert out == ["secure=OFF", "encrypted=1", "state=ACTIVE", "secure=ON", "verified=1",
                   "verified=0", "reason=99", "state=DISCONNECTED"]


def test_the_answer_to_the_question_tells_no_comparison(call_harness):
    """GetCall gives the latest note: how far the call got, not what was compared"""
    for note in ("verified", "compare-request", "symbols", "mismatch", "compare-failed"):
        assert steps(call_harness, f"note:mobile:{note}") == ["secure=ON"], note


def test_comparing_symbols_started_here(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "action:COMPARE", "reply:true",
                "note:-:symbols", "reply:ay:1,2,3,4,5,6,63", "action:MATCH", "reply:true",
                "note:-:verified")
    assert out[3:] == [
        "secure=ON", "compare=WAITING", f"service=Compare ('{CALL}',)",
        f"service=GetSymbols ('{CALL}',)", "compare=SHOWN 1 2 3 4 5 6 63",
        # They match here: waiting for the other phone to say so too
        "compare=WAITING", f"service=Confirm ('{CALL}', true)",
        "verified=1", "compare=NONE",
    ]


def test_comparing_symbols_the_other_phone_asked_for(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:compare-request",
                "note:-:symbols", "reply:ay:9,8,7,6,5,4,3", "action:NO_MATCH", "reply:true",
                "note:-:mismatch")
    assert out[4:] == [
        "compare=REQUESTED", "compare=WAITING", f"service=GetSymbols ('{CALL}',)",
        "compare=SHOWN 9 8 7 6 5 4 3",
        # Other symbols: the service says what follows of it
        f"service=Confirm ('{CALL}', false)", "compare=MISMATCH",
    ]
    # A key verified before is no longer
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:verified",
                "note:-:mismatch")
    assert out[-2:] == ["verified=0", "compare=MISMATCH"]


@pytest.mark.parametrize("answer", ["error", "s", "ay:1,2,3"])
def test_symbols_the_service_does_not_give_fail_the_comparison(call_harness, answer):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:symbols", f"reply:{answer}")
    assert out[-2:] == [f"service=GetSymbols ('{CALL}',)", "compare=FAILED"]


def test_symbols_that_come_after_the_comparison_ended_are_left(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:symbols",
                "note:-:compare-failed", "reply:ay:1,2,3,4,5,6,7")
    assert out[-1] == "compare=FAILED"


@pytest.mark.parametrize("answer", ["false", "error"])
def test_a_comparison_the_service_refuses_fails(call_harness, answer):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "action:COMPARE", f"reply:{answer}")
    assert out[-1] == "compare=FAILED"
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:symbols",
                "reply:ay:1,2,3,4,5,6,7", "action:NO_MATCH", f"reply:{answer}")
    assert out[-2:] == [f"service=Confirm ('{CALL}', false)", "compare=FAILED"]
    # Ended meanwhile: left so
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "action:COMPARE",
                "note:-:verified", f"reply:{answer}")
    assert out[-1] == "compare=NONE"


def test_a_failed_comparison_can_start_again(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "note:-:compare-failed",
                "action:COMPARE")
    assert out[-3:] == ["compare=FAILED", "compare=WAITING", f"service=Compare ('{CALL}',)"]


def test_symbols_are_compared_only_in_an_encrypted_call_and_once(call_harness):
    assert steps(call_harness, "note:mobile:", "action:COMPARE") == ["secure=OFF"]
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "action:COMPARE", "reply:true",
                "action:COMPARE", "action:MATCH", "action:NO_MATCH")
    assert out[-2:] == ["compare=WAITING", f"service=Compare ('{CALL}',)"]
    assert steps(call_harness, "action:COMPARE") == []


def test_the_ended_note_of_a_call_never_replaced_changes_nothing(call_harness):
    assert steps(call_harness, "note:mobile:", "note:-:ended", "note:-:key-offer") == ["secure=OFF"]


def test_hanging_up_an_encrypted_call_goes_to_the_service(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "hangup", "reply:true")
    assert out[-1] == f"service=Hangup ('{CALL}',)"
    # The service had no encrypted call to end: the call is over all the same
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "hangup", "reply:false")
    assert out[-3:] == [f"service=Hangup ('{CALL}',)", "reason=99", "state=DISCONNECTED"]
    out = steps(call_harness, "note:mobile:", "note:-:replaced", "hangup", "reply:error")
    assert out[-2:] == ["reason=99", "state=DISCONNECTED"]


def test_hanging_up_a_mobile_call_is_as_before(call_harness):
    assert steps(call_harness, "note:mobile:", "hangup") == ["secure=OFF", "mm=hangup"]
    assert steps(call_harness, "note:mobile:", "note:-:connecting", "hangup")[-1] == "mm=hangup"


def test_the_button_asks_the_service(call_harness):
    out = steps(call_harness, "note:mobile:", "encrypt:1", "reply:true")
    assert out == ["secure=OFF", f"service=Encrypt ('{CALL}', true)"], \
        "the service's notes move the button on"


@pytest.mark.parametrize("answer", ["false", "error"])
def test_a_refusal_without_a_note_says_it_is_not_possible(call_harness, answer):
    out = steps(call_harness, "note:mobile:", "encrypt:1", f"reply:{answer}", "fire:8")
    assert out == ["secure=OFF", f"service=Encrypt ('{CALL}', true)", "secure=NOT_POSSIBLE",
                   "timer+8", "fired=8", "secure=OFF"]


def test_a_refusal_the_service_explained_is_not_said_twice(call_harness):
    out = steps(call_harness, "note:mobile:", "encrypt:1", "note:-:not-possible", "reply:false")
    assert out == ["secure=OFF", f"service=Encrypt ('{CALL}', true)", "secure=NOT_POSSIBLE",
                   "timer+8"]


def test_what_went_wrong_shows_for_a_while(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:failed", "note:-:not-possible", "fire:8")
    assert out == ["secure=OFF", "secure=FAILED", "timer+8", "secure=NOT_POSSIBLE", "timer-8",
                   "timer+8", "fired=8", "secure=OFF"]
    # Moved on meanwhile: left as it is
    out = steps(call_harness, "note:mobile:", "note:-:failed", "note:-:trying", "fire:8")
    assert out[-2:] == ["secure=TRYING", "fired=8"]


def test_tapping_again_gives_up_at_once(call_harness):
    out = steps(call_harness, "note:mobile:", "note:-:trying", "encrypt:0")
    assert out == ["secure=OFF", "secure=TRYING", "secure=OFF",
                   f"service=Encrypt ('{CALL}', false)"]
    out = steps(call_harness, "note:mobile:offer-for-call", "encrypt:0")
    assert out[-2:] == ["secure=OFF", f"service=Encrypt ('{CALL}', false)"], "declining an offer"


def test_a_tap_where_there_is_nothing_to_encrypt_asks_nobody(call_harness):
    assert steps(call_harness, "encrypt:1") == []
    assert steps(call_harness, "note:other:", "encrypt:1") == ["secure=UNAVAILABLE"]


def test_watching_twice_is_watching_once(call_harness):
    assert steps(call_harness, "watch") == []


def test_never_for_an_emergency_call(prepared):
    """The emergency call stays a mobile call; encrypted calls are hung up before it is dialed."""
    origin = (prepared / "calls" / "plugins" / "provider" / "mm" / "calls-mm-origin.c").read_text()
    add = function(origin, "static void\nadd_call (CallsMMOrigin *self,")
    assert re.search(r"if \(emergency\) \{.*?\} else \{\s*/\*[^*]*\*/\s*"
                     r"calls_mm_call_watch_secure \(call\);\s*\}", add, re.S)
    assert add.count("calls_mm_call_watch_secure") == 1
    dial = function(origin, "static void\nemergency_dial (CallsMMOrigin *self,")
    hang_carried = dial.index("g_hash_table_iter_init (&iter, self->carried);")
    assert hang_carried < dial.index("emergency_start_dial (self);"), "before it is dialed"


def test_the_origin_keeps_a_replaced_call_until_it_ends(prepared):
    origin = (prepared / "calls" / "plugins" / "provider" / "mm" / "calls-mm-origin.c").read_text()
    deleted = function(origin, "static void\ncall_deleted_cb (MMModemVoice *voice,")
    keep = deleted.index("if (calls_mm_call_get_carried (CALLS_MM_CALL (call))) {")
    assert "g_hash_table_insert (self->carried, key, call);" in deleted[keep:]
    assert keep < deleted.index('"call-removed"'), "kept, not removed"
    changed = function(origin, "static void\ncall_state_changed_cb (CallsCall     *call,")
    assert changed.index("g_hash_table_steal_extended (self->carried") < \
        changed.index("delete_call (self"), "removed by Calls, not deleted from ModemManager again"
    assert '"call-removed"' in changed
    # A second call while one goes on encrypted is hung up, as with two mobile calls
    add = function(origin, "static void\nadd_call (CallsMMOrigin *self,")
    assert "g_hash_table_size (self->calls) + g_hash_table_size (self->carried) > 1" in add
    removed = function(origin, "static void\nremove_calls (CallsMMOrigin *self, const char *reason)")
    assert "self->carried" in removed, "a modem that goes takes its encrypted calls along"


def test_the_plugin_builds_the_client(prepared):
    meson = (prepared / "calls" / "plugins" / "provider" / "mm" / "meson.build").read_text()
    assert "'calls-mm-securecall.c'" in meson


# ---- calls-mm-securecall.c on a bus ----

CLIENT_HARNESS = r"""
#include <gio/gio.h>
#include <stdio.h>
#include <string.h>
#include "calls-mm-securecall.h"

static void on_note(const char *kind, const char *note, gpointer data)
{
	printf("note %s %s %s\n", (char *) data, kind ? kind : "-", note);
	fflush(stdout);
}

static void on_reply(GObject *source, GAsyncResult *res, gpointer data)
{
	g_autoptr(GError) error = NULL;
	g_autoptr(GVariant) reply = calls_mm_securecall_call_finish(res, &error);
	g_autofree char *text = reply ? g_variant_print(reply, FALSE) : NULL;

	printf("reply %s\n", text ? text : error->message);
	fflush(stdout);
}

static gboolean on_line(GIOChannel *in, GIOCondition cond, gpointer loop)
{
	g_autofree char *line = NULL;
	char *path;

	if (g_io_channel_read_line(in, &line, NULL, NULL, NULL) != G_IO_STATUS_NORMAL) {
		g_main_loop_quit(loop);
		return G_SOURCE_REMOVE;
	}
	g_strchomp(line);
	path = strchr(line, ' ');
	if (path)
		*path++ = 0;
	if (!strcmp(line, "watch"))
		calls_mm_securecall_watch(path, on_note, g_strdup(path));
	else if (!strcmp(line, "unwatch"))
		calls_mm_securecall_unwatch(path);
	else if (!strcmp(line, "ask"))
		calls_mm_securecall_ask(path);
	else if (!strcmp(line, "encrypt"))
		calls_mm_securecall_call("Encrypt", g_variant_new("(ob)", path, TRUE), on_reply, NULL);
	else if (!strcmp(line, "ping")) {
		puts("pong");
		fflush(stdout);
	}
	return G_SOURCE_CONTINUE;
}

int main(void)
{
	GMainLoop *loop = g_main_loop_new(NULL, FALSE);
	GIOChannel *in = g_io_channel_unix_new(0);

	g_io_add_watch(in, G_IO_IN | G_IO_HUP, on_line, loop);
	puts("ready");
	fflush(stdout);
	g_main_loop_run(loop);
	return 0;
}
"""

# A stand-in for the service: owns the name when told, answers GetCall and Encrypt, sends Note.
# Started without owning anything it is the program that claims to be the service.
FAKE_SERVICE = r"""
import sys
from gi.repository import Gio, GLib

NAME = "org.pocketarch.SecureCall1"
PATH = "/org/pocketarch/SecureCall1"
XML = '''<node><interface name="org.pocketarch.SecureCall1">
<method name="GetCall"><arg type="o" direction="in"/><arg type="s" direction="out"/>
<arg type="s" direction="out"/></method>
<method name="Encrypt"><arg type="o" direction="in"/><arg type="b" direction="in"/>
<arg type="b" direction="out"/></method>
<signal name="Note"><arg type="s"/><arg type="o"/></signal></interface></node>'''

conn = Gio.DBusConnection.new_for_address_sync(
    sys.argv[1], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
    Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
calls = {}


def say(*words):
    print(*words, flush=True)


def method(conn, sender, path, iface, name, params, invocation):
    if name == "GetCall":
        call = params.unpack()[0]
        say("asked", call)
        if call.endswith("/9"):
            invocation.return_dbus_error("org.pocketarch.SecureCall1.Error.Failed", "broken")
            return
        invocation.return_value(GLib.Variant("(ss)", calls.get(call, ("none", ""))))
    else:
        call, on = params.unpack()
        say("encrypt", call, on)
        invocation.return_value(GLib.Variant("(b)", (True,)))


conn.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], method, None, None)


def bus(method, *args):
    return conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          method, GLib.Variant("(su)" if method == "RequestName" else "(s)", args),
                          None, Gio.DBusCallFlags.NONE, -1, None)


def line(channel, condition):
    words = sys.stdin.readline().split()
    if not words:
        loop.quit()
        return False
    if words[0] == "own":
        bus("RequestName", NAME, 4)
    elif words[0] == "release":
        bus("ReleaseName", NAME)
    elif words[0] == "call":
        calls[words[1]] = (words[2], words[3] if len(words) > 3 else "")
    elif words[0] == "emit-odd":
        conn.emit_signal(None, PATH, NAME, "Note", GLib.Variant("(s)", (words[1],)))
        conn.flush_sync(None)
    elif words[0] == "emit":
        conn.emit_signal(None, PATH, NAME, "Note", GLib.Variant("(so)", (words[1], words[2])))
        # The bus handles a connection's messages in order: the signal is passed on once this is
        # answered, before anything another program sends after it
        conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                       "GetId", None, None, Gio.DBusCallFlags.NONE, -1, None)
    say("done", words[0])
    return True


GLib.io_add_watch(sys.stdin.fileno(), GLib.IO_IN | GLib.IO_HUP, line)
loop = GLib.MainLoop()
say("ready")
loop.run()
"""


class Program:
    """A program spoken to line by line"""

    def __init__(self, cmd, env):
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, env=env)
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.proc.stdout, selectors.EVENT_READ)
        # Read from the pipe itself: lines that come together must not hide in a file's buffer
        # while select() waits for more
        self.buf = b""
        assert self.read() == "ready"

    def send(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def read(self, timeout=10):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError("no answer")
            if self.sel.select(left):
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                assert chunk, f"ended: {self.proc.stderr.read()}"
                self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode()

    def nothing_more(self, mark):
        """Nothing came before this round trip through the harness's own main loop"""
        self.send("ping")
        assert self.read() == "pong", f"before {mark}"

    def stop(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()


@pytest.fixture(scope="module")
def client(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("securecall-client")
    mm = prepared / "calls" / "plugins" / "provider" / "mm"
    (d / "main.c").write_text(CLIENT_HARNESS)
    return compile_c(d / "client", [d / "main.c", mm / "calls-mm-securecall.c"],
                     flags=(f"-I{mm}",), pkgs=("gio-2.0",))


@pytest.fixture
def bus(tmp_path):
    sys.path.insert(0, str(PKG.parent / "tests" / "daemons-hw"))
    try:
        from dhw_audio_helpers import Bus
    finally:
        sys.path.pop(0)
    b = Bus(tmp_path / "bus")
    yield b
    b.stop()


PYTHON = "/usr/bin/python3"


@pytest.fixture
def on_bus(bus, client, tmp_path):
    if subprocess.run([PYTHON, "-I", "-c", "from gi.repository import Gio"],
                      capture_output=True).returncode:
        pytest.skip("no PyGObject for the stand-in service")
    (tmp_path / "service.py").write_text(FAKE_SERVICE)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DBUS_SESSION_BUS_ADDRESS": bus.address,
           "G_MESSAGES_DEBUG": ""}
    started = []

    def start(what):
        if what == "client":
            p = Program([str(client)], env)
        else:
            p = Program([PYTHON, "-I", str(tmp_path / "service.py"), bus.address], env)
        started.append(p)
        return p

    yield start
    for p in started:
        p.stop()


def told(program, line):
    program.send(line)
    assert program.read() == f"done {line.split()[0]}"


def test_a_watched_call_hears_what_the_service_knows_and_says(on_bus):
    service, calls = on_bus("service"), on_bus("client")
    told(service, "own")
    told(service, f"call {CALL} mobile offer-for-call")
    calls.send(f"watch {CALL}")
    assert service.read() == f"asked {CALL}"
    assert calls.read() == f"note {CALL} mobile offer-for-call"
    told(service, f"emit connecting {CALL}")
    assert calls.read() == f"note {CALL} - connecting"
    # A note that isn't (so) is no note
    told(service, "emit-odd connecting")
    calls.nothing_more("a note without a call")
    # With the service known, a call is asked about the moment it is watched
    calls.send("watch /org/freedesktop/ModemManager1/Call/8")
    assert service.read() == "asked /org/freedesktop/ModemManager1/Call/8"
    assert calls.read() == "note /org/freedesktop/ModemManager1/Call/8 none "
    # A service that fails to answer has nothing to offer for that call
    calls.send("watch /org/freedesktop/ModemManager1/Call/9")
    assert service.read() == "asked /org/freedesktop/ModemManager1/Call/9"
    assert calls.read() == "note /org/freedesktop/ModemManager1/Call/9 none "
    # Another call's notes are not this one's
    told(service, "emit trying /org/freedesktop/ModemManager1/Call/6")
    calls.nothing_more("a note of another call")
    calls.send(f"unwatch {CALL}")
    told(service, f"emit ended {CALL}")
    calls.nothing_more("a note after unwatching")


def test_nobody_else_can_claim_a_call_encrypted(on_bus):
    """Any program on the session bus may send a signal named Note: only the service's count."""
    service, impostor, calls = on_bus("service"), on_bus("service"), on_bus("client")
    told(service, "own")
    told(service, f"call {CALL} mobile")
    calls.send(f"watch {CALL}")
    assert service.read() == f"asked {CALL}"
    assert calls.read() == f"note {CALL} mobile "
    told(impostor, f"emit replaced {CALL}")
    told(service, f"emit trying {CALL}")
    assert calls.read() == f"note {CALL} - trying", "the impostor's note was taken"


def test_the_service_coming_and_going(on_bus):
    calls, service = on_bus("client"), on_bus("service")
    # Not there: nothing to ask, the button stays away
    calls.send(f"watch {CALL}")
    calls.nothing_more("a note without the service")
    told(service, f"call {CALL} mobile trying")
    told(service, "own")
    # Started: asked again about every call watched
    assert service.read() == f"asked {CALL}"
    assert calls.read() == f"note {CALL} mobile trying"
    told(service, "release")
    assert calls.read() == f"note {CALL} - gone"
    calls.nothing_more("gone said twice")
    # A call watched now while it is away is asked about when it is back
    calls.send("watch /org/freedesktop/ModemManager1/Call/8")
    calls.nothing_more("a question without the service")
    told(service, "own")
    assert sorted([service.read(), service.read()]) == \
        [f"asked {CALL}", "asked /org/freedesktop/ModemManager1/Call/8"]
    assert sorted([calls.read(), calls.read()]) == \
        [f"note {CALL} mobile trying", "note /org/freedesktop/ModemManager1/Call/8 none "]


def test_methods_reach_the_service(on_bus):
    service, calls = on_bus("service"), on_bus("client")
    told(service, "own")
    calls.send(f"encrypt {CALL}")
    assert service.read() == f"encrypt {CALL} True"
    assert calls.read() == "reply (true,)"


def test_without_the_service_a_method_fails(on_bus):
    calls = on_bus("client")
    calls.send(f"encrypt {CALL}")
    assert calls.read().startswith("reply GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown")


def test_without_a_session_bus_nothing_is_watched_and_methods_fail(client, tmp_path):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={tmp_path}/no-bus"}
    calls = Program([str(client)], env)
    try:
        calls.send(f"watch {CALL}")
        calls.send(f"ask {CALL}")
        calls.nothing_more("a note without a bus")
        calls.send(f"encrypt {CALL}")
        assert calls.read() == "reply No session bus"
    finally:
        calls.stop()
