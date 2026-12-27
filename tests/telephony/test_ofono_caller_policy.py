# ofono-sailfish 0005: only root and named programs may change anything through oFono. The bus
# lets every local user reach org.ofono, the Sailfish access rules let the group "privileged" (the
# phone's user, for NFC) do all they know of, and many methods have no rule at all (call
# forwarding, the SMS centre, USSD, SIM authentication). A filter in gdbus now asks the plugin
# caller_policy before every method call. Its code comes from the patch and runs in a harness
# (tests/telephony/c/ofono_caller_policy_harness.c) with stand-ins for gdbus, oFono's log and the
# bus's GetConnectionCredentials; the gdbus and Makefile hunks are checked in the patch itself.

import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

HERE = Path(__file__).parent
OFONO = PKG / "ofono-sailfish"
PATCH = OFONO / "0005-ofono-Let-only-root-and-named-programs-change-anything.patch"
PLUGIN = "ofono/plugins/caller-policy.c"
SANITIZE = ["-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-fno-sanitize-recover=undefined"]
DENIED = "refused org.ofono.Error.AccessDenied to serial 7"
USER = 1000


def patch_text():
    return PATCH.read_text().split("\n-- \n")[0]


def new_file(path):
    # A file the patch creates: every line of its hunk is an added one
    part = patch_text().split(f"diff --git a/{path} b/{path}\n", 1)[1].split("\ndiff --git ", 1)[0]
    assert "new file mode" in part.split("@@", 1)[0]
    body = part.split("\n@@", 1)[1].split("\n", 1)[1]
    return "".join(l[1:] + "\n" for l in body.splitlines())


def hunks(path):
    part = patch_text().split(f"diff --git a/{path} b/{path}\n", 1)[1].split("\ndiff --git ", 1)[0]
    return part


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("ofono-caller-policy")
    (d / "caller_policy_code.c").write_text(new_file(PLUGIN))
    for name in ("gdbus.h", "ofono.h"):
        (d / name).write_text("")
    (d / "ofono").mkdir()
    for name in ("plugin.h", "log.h"):
        (d / "ofono" / name).write_text("")
    return compile_c(d / "harness", [HERE / "c" / "ofono_caller_policy_harness.c"],
                     flags=[f"-I{d}", *SANITIZE], pkgs=["glib-2.0", "dbus-1"])


def run(harness, *commands):
    r = subprocess.run([str(harness)], input="\n".join(("init",) + commands) + "\n",
                       capture_output=True, text=True, timeout=30,
                       env={"ASAN_OPTIONS": "detect_leaks=1"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stderr == ""
    out = r.stdout.splitlines()
    assert out[:2] == ["filter set", "plugin caller_policy, priority 100: 0"]
    return out[2:]


def verdict(harness, sender_creds, interface, member):
    out = run(harness, f"creds :1.5 {sender_creds}", f"call :1.5 {interface} {member}")
    return [l for l in out if not l.startswith("bus ")]


# ----- what stays open -----

@pytest.mark.parametrize("interface,member", [
    ("org.ofono.Manager", "GetModems"),
    ("org.ofono.SimManager", "GetProperties"),
    ("org.ofono.ConnectionManager", "GetContexts"),
    ("org.ofono.NetworkMonitor", "GetServingCellInformation"),
    ("org.nemomobile.ofono.ModemManager", "GetDefaultDataModem"),
    ("org.freedesktop.DBus.Introspectable", "Introspect"),
    ("org.freedesktop.DBus.Properties", "GetAll"),
    # The SIM's contacts: folks reads them for Calls and Contacts (the bus audit found it)
    ("org.ofono.Phonebook", "Import"),
])
def test_reading_is_open_to_everyone_without_asking_the_bus(harness, interface, member):
    # Not even the bus is asked: reading costs nothing more than before
    assert run(harness, f"call :1.5 {interface} {member}") == ["allowed"]


@pytest.mark.parametrize("interface,member", [
    ("org.ofono.SimManager", "Import"),
    ("org.ofono.Phonebook", "ImportAll"),
])
def test_only_the_phonebook_s_import_counts_as_reading(harness, interface, member):
    assert verdict(harness, f"{USER} unconfined", interface, member) == [
        f"warn {interface}.{member} refused for uid {USER} (unconfined)", DENIED]


def test_the_euicc_channels_keep_their_own_check(harness):
    # sim-euicc.c lets root and plinius-esim through and refuses everyone else itself
    for member in ("Open", "Transmit", "Close"):
        assert run(harness, f"call :1.5 org.plinius.ofono.EuiccChannel {member}") == ["allowed"]


def test_a_message_without_interface_or_member_is_left_to_gdbus(harness):
    assert run(harness, "call :1.5 - SendMessage") == ["allowed"]


# ----- root and the rest -----

@pytest.mark.parametrize("interface,member", [
    ("org.ofono.MessageManager", "SendMessage"),
    ("org.ofono.VoiceCallManager", "Dial"),
    ("org.ofono.CallForwarding", "SetProperty"),
    ("org.ofono.SupplementaryServices", "Initiate"),
])
def test_root_may_do_everything(harness, interface, member):
    out = run(harness, f"creds :1.5 0 -", f"call :1.5 {interface} {member}")
    assert out == ["bus org.freedesktop.DBus.GetConnectionCredentials(:1.5) within 2000 ms",
                   "allowed"]


@pytest.mark.parametrize("interface,member", [
    # Past the consent of ModemManager's API (ofono2mm)
    ("org.ofono.MessageManager", "SendMessage"),
    ("org.ofono.VoiceCallManager", "Dial"),
    ("org.ofono.SupplementaryServices", "Initiate"),
    ("org.ofono.SupplementaryServices", "Respond"),
    # No access rule of Sailfish's at all
    ("org.ofono.CallForwarding", "SetProperty"),
    ("org.ofono.MessageManager", "SetProperty"),
    ("org.ofono.SimAuthentication", "GsmAuthenticate"),
    ("org.ofono.PushNotification", "RegisterAgent"),
    ("org.ofono.CallBarring", "SetProperty"),
    # Rules that let the group "privileged" through
    ("org.ofono.SimManager", "EnterPin"),
    ("org.ofono.ConnectionContext", "SetProperty"),
    ("org.ofono.RadioSettings", "SetProperty"),
    ("org.ofono.Modem", "SetProperty"),
    ("org.ofono.VoiceCall", "Answer"),
    ("org.freedesktop.DBus.Properties", "Set"),
    ("org.nemomobile.ofono.ModemManager", "SetDefaultDataSim"),
])
def test_a_program_of_the_user_changes_nothing(harness, interface, member):
    assert verdict(harness, f"{USER} unconfined", interface, member) == [
        f"warn {interface}.{member} refused for uid {USER} (unconfined)", DENIED]


def test_without_label_the_journal_says_so(harness):
    assert verdict(harness, f"{USER} -", "org.ofono.VoiceCallManager", "Dial") == [
        f"warn org.ofono.VoiceCallManager.Dial refused for uid {USER} (no label)", DENIED]


# ----- the named programs -----

MMSD = [("org.ofono.ConnectionContext", "SetProperty"),
        ("org.ofono.PushNotification", "RegisterAgent"),
        ("org.ofono.PushNotification", "UnregisterAgent")]
SECURECALL = [("org.ofono.MessageManager", "SendDataMessage"),
              ("org.pocketarch.ofono.DatagramManager", "RegisterAgent"),
              ("org.pocketarch.ofono.DatagramManager", "UnregisterAgent")]


@pytest.mark.parametrize("label", ["plinius.mmsd", "plinius.mmsd (complain)",
                                   "plinius.mmsd (enforce)"])
@pytest.mark.parametrize("interface,member", MMSD)
def test_mmsd_may_switch_its_context_and_take_wap_push(harness, label, interface, member):
    assert verdict(harness, f"{USER} {label}", interface, member) == ["allowed"]


@pytest.mark.parametrize("interface,member", SECURECALL)
def test_the_encrypted_call_service_may_send_its_offer_and_listen_on_its_port(
        harness, interface, member):
    assert verdict(harness, f"{USER} plinius.securecall (enforce)", interface, member) == [
        "allowed"]


@pytest.mark.parametrize("label,interface,member", [
    # Each only what it needs
    ("plinius.mmsd", "org.ofono.MessageManager", "SendDataMessage"),
    ("plinius.mmsd", "org.ofono.MessageManager", "SendMessage"),
    ("plinius.mmsd", "org.ofono.ConnectionManager", "SetProperty"),
    ("plinius.securecall", "org.ofono.MessageManager", "SendMessage"),
    ("plinius.securecall", "org.ofono.PushNotification", "RegisterAgent"),
    # Trusted elsewhere, not here
    ("plinius.chatty", "org.ofono.MessageManager", "SendMessage"),
    ("plinius.calls", "org.ofono.VoiceCallManager", "Dial"),
    ("plinius.ssh", "org.ofono.VoiceCallManager", "Dial"),
    # A label that only begins like a granted one
    ("plinius.mmsdx", "org.ofono.ConnectionContext", "SetProperty"),
    ("plinius.mmsd-helper", "org.ofono.ConnectionContext", "SetProperty"),
    ("plinius.mms", "org.ofono.ConnectionContext", "SetProperty"),
])
def test_labels_get_exactly_their_grants(harness, label, interface, member):
    assert verdict(harness, f"{USER} {label}", interface, member) == [
        f"warn {interface}.{member} refused for uid {USER} ({label})", DENIED]


def test_a_grant_needs_the_label_not_the_uid(harness):
    # A system account of its own does not help without the label either
    assert verdict(harness, "961 -", "org.ofono.MessageManager", "SendDataMessage") == [
        "warn org.ofono.MessageManager.SendDataMessage refused for uid 961 (no label)", DENIED]


# ----- what the bus answers -----

@pytest.mark.parametrize("answer", ["nouid", "error", "string", "oddtypes"])
def test_a_caller_the_bus_cannot_name_is_refused(harness, answer):
    assert verdict(harness, answer, "org.ofono.VoiceCallManager", "Dial") == [
        "warn org.ofono.VoiceCallManager.Dial refused: the bus does not know the caller", DENIED]


def test_a_caller_unknown_to_the_bus_is_refused(harness):
    out = run(harness, "call :1.9 org.ofono.VoiceCallManager Dial")
    assert out == ["bus org.freedesktop.DBus.GetConnectionCredentials(:1.9) within 2000 ms",
                   "warn org.ofono.VoiceCallManager.Dial refused: the bus does not know the caller",
                   DENIED]


def test_no_memory_for_the_question_is_a_refusal(harness):
    out = run(harness, "creds :1.5 0 -", "oom", "call :1.5 org.ofono.VoiceCallManager Dial")
    assert out == [
        "warn org.ofono.VoiceCallManager.Dial refused: the bus does not know the caller", DENIED]


def test_without_sender_nothing_is_asked(harness):
    assert run(harness, "call - org.ofono.VoiceCallManager Dial") == [
        "warn org.ofono.VoiceCallManager.Dial refused: the bus does not know the caller", DENIED]


def test_a_label_without_uid_is_not_enough(harness):
    assert verdict(harness, "nouid plinius.mmsd", "org.ofono.ConnectionContext",
                   "SetProperty")[-1] == DENIED


def test_the_filter_goes_with_the_plugin(harness):
    out = run(harness, "exit", "call :1.5 org.ofono.VoiceCallManager Dial")
    assert out == ["filter cleared", "no filter"]


# ----- gdbus and the build -----

def test_gdbus_asks_the_filter_before_any_handler(harness):
    obj = hunks("ofono/gdbus/object.c")
    added = "\n".join(l[1:] for l in obj.splitlines() if l.startswith("+"))
    assert "static GDBusMethodFilter method_filter = NULL;" in added
    assert "void g_dbus_set_method_filter(GDBusMethodFilter filter)" in added
    # In generic_message: after the method and its signature are found, before the privilege
    # check and before process_message runs the handler; a refusal is sent and ends there
    body = obj.split("@@ static DBusHandlerResult generic_message(", 1)[1].split("\n@@", 1)[0]
    assert body.index("+\t\tif (method_filter != NULL) {") < body.index(
        "if (check_privilege(connection, message, method,")
    assert "+\t\t\t\tg_dbus_send_message(connection, refusal);\n" \
           "+\t\t\t\treturn DBUS_HANDLER_RESULT_HANDLED;" in body
    header = hunks("ofono/gdbus/gdbus.h")
    assert "+void g_dbus_set_method_filter(GDBusMethodFilter filter);" in header


def test_the_plugin_is_built_in():
    make = hunks("ofono/Makefile.am")
    assert "+builtin_modules += caller_policy\n+builtin_sources += plugins/caller-policy.c" in make


def test_the_pkgbuild_applies_it_after_the_patches_that_add_methods():
    pkgbuild = (OFONO / "PKGBUILD").read_text()
    assert PATCH.name in pkgbuild.split("source=(", 1)[1].split(")", 1)[0]
    prepare = pkgbuild.split("prepare() {", 1)[1].split("\n}", 1)[0]
    applied = [l for l in prepare.splitlines() if "patch -d ofono" in l]
    before = applied[:[PATCH.name in l for l in applied].index(True)]
    adding = [p.name for p in sorted(OFONO.glob("*.patch"))
              if p != PATCH and "\n+\t{ GDBUS_" in p.read_text()]
    assert adding
    assert all(any(name in l for l in before) for name in adding)
