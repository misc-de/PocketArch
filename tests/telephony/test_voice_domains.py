# ofono-binder-plugin-ext-mtk patch 0001: the voice domains of a SIM slot (GSM, LTE, 5G, Wi-Fi)
# and what of them reaches the modem. The modem is asked what it allows (getImsCfgResourceCapValue)
# and only then told what to use (setImsCfgFeatureValue, setVoiceDomainPreference, and with
# Wi-Fi calling on the Wi-Fi preference setWfcProfile ahead of them, as Volla OS sends it) - sending
# earlier would say "Wi-Fi calling off" first and turn it on seconds later, and the modem drops a
# hand-over it is in the middle of on the first of those two messages.
#
# mtk_voice.c is compiled as the package ships it, with the radio extension faked
# (c/mtk_voice_harness.c), the capability retries shortened, and its two config files in tmp.

import contextlib
import os
import subprocess
import time
import xml.etree.ElementTree as ET

import pytest
from gi.repository import GLib

from gi.repository import Gio

from app_bus import Bus, remote_error
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

MTK = PKG / "ofono-binder-plugin-ext-mtk"
PATCH = MTK / "0001-Voice-domains-per-slot-GSM-LTE-5G-Wi-Fi.patch"
HERE = __file__.rsplit("/", 1)[0]

# What the modem is told, from mtk_voice.c: feature ids and the networks they belong to
VOLTE = "feature 0 13"
VONR = "feature 6 20"
VOWIFI = "feature 2 18"
# setWfcProfile with 1: Wi-Fi preferred
WIFI_PREFERRED = "wfc-profile 1"


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("voice-domains")
    try:
        r = run_prepare("ofono-binder-plugin-ext-mtk", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "ofono-binder-plugin-ext-mtk" / "src"


ADMIN = "#define VOICE_ADMIN_UID    0\n"


def build(prepared, d, admin_uid):
    """The file as shipped, with the paths it writes to moved out of the system, the capability
    retry shortened from ten seconds to five milliseconds, and the one uid that may change the
    domains (root on the phone) set to admin_uid."""
    source = (prepared / "mtk_voice.c").read_text()
    assert source.count(ADMIN) == 1, "the uid that may change the domains moved"
    source = source.replace(ADMIN, f"#define VOICE_ADMIN_UID    {admin_uid}\n")
    for path, where in (("/var/lib/ofono/plinius-voice.conf", d / "state.conf"),
                        ("/etc/ofono/plinius-voice.conf", d / "config.conf")):
        assert f'"{path}"' in source, f"{path} is not where the code looks any more"
        source = source.replace(f'"{path}"', f'"{where}"')
    assert source.count("g_timeout_add_seconds(CAP_RETRY_SECONDS,") == 1, \
        "the retry no longer waits where the test shortens it"
    source = source.replace("g_timeout_add_seconds(CAP_RETRY_SECONDS,", "g_timeout_add(5,")
    (d / "mtk_voice.c").write_text(source)
    program = compile_c(d / "voice", [d / "mtk_voice.c", f"{HERE}/c/mtk_voice_harness.c"],
                        flags=(f"-I{prepared}", f"-I{HERE}/fakes"), pkgs=("gio-2.0",))
    return program, d


@pytest.fixture(scope="module")
def built(prepared, tmp_path_factory):
    """Built so that the test's own uid stands in for root."""
    return build(prepared, tmp_path_factory.mktemp("voice-domains-build"), os.getuid())


@pytest.fixture(scope="module")
def built_as_shipped(prepared, tmp_path_factory):
    """Only root may change the domains, as on the phone."""
    if os.getuid() == 0:
        pytest.skip("the test runs as root")
    return build(prepared, tmp_path_factory.mktemp("voice-domains-root"), 0)


class Voice:
    """The harness as a running program: a command in, the lines it printed out."""

    def __init__(self, program, env):
        self.proc = subprocess.Popen([str(program)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True, env=env)

    def send(self, command):
        """Hand over a command without waiting for it: while the harness works on a run its
        main loop answers D-Bus calls, which is when the test can make them."""
        self.proc.stdin.write(command + "\n")
        self.proc.stdin.flush()

    def collect(self):
        out = []
        while True:
            line = self.proc.stdout.readline()
            assert line, "the harness died"
            if line.strip() == "done":
                return out
            out.append(line.strip())

    def __call__(self, *commands):
        out = []
        for command in commands:
            self.send(command)
            out += self.collect()
        return out

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=20)


def start(built, tmp_path, state="[ril_0]\nwifi=true\n", config="[Settings]\nWifiCalling=true\n",
          address=None):
    """The harness with a phone's two files written out. Without an address there is no system
    bus to reach: the plugin says so and carries on, as it does when oFono starts before dbus."""
    program, d = built
    (d / "config.conf").write_text(config)
    (d / "state.conf").write_text(state)
    return Voice(program, {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "LC_ALL": "C.UTF-8",
                           "DBUS_SYSTEM_BUS_ADDRESS":
                           address or f"unix:path={tmp_path / 'no-bus'}"})


@pytest.fixture
def voice(built, tmp_path):
    """Wi-Fi calling allowed on this phone and switched on by its user: what Wi-Fi calls need."""
    v = start(built, tmp_path)
    yield v
    v.close()


def modem(lines):
    """Only what the modem would see, logging left out."""
    return [line for line in lines
            if line.startswith(("wfc-profile ", "feature ", "vdp ", "cancel ", "capability-request "))]


def sent(lines):
    """Only the configuration itself: the Wi-Fi preference, the three features and the domain
    preference."""
    return [line for line in lines if line.startswith(("wfc-profile ", "feature ", "vdp "))]


# ---- the service the settings talk to ----

IFACE = "org.plinius.Voice1"
SERVICE = "org.plinius.Voice"


@pytest.fixture
def bus(tmp_path):
    b = Bus(tmp_path)
    yield b
    b.stop()


@pytest.fixture
def on_bus(built, tmp_path, bus):
    """The same plugin, with a system bus of the test's own to publish itself on."""
    v = start(built, tmp_path, address=bus.address)
    yield v
    v.close()


@contextlib.contextmanager
def serving(v, ms=400):
    """A D-Bus call is answered while the harness works its main loop, so the calls go inside.
    What it printed meanwhile is appended to the list the block is given."""
    v.send(f"run {ms}")
    lines = []
    yield lines
    lines += v.collect()


def wait_for_the_name(bus):
    deadline = time.monotonic() + 10
    while not bus.owned(SERVICE):
        assert time.monotonic() < deadline, f"{SERVICE} never appeared on the bus"
        time.sleep(0.01)


def get(bus, name, slot=0):
    return bus.call(SERVICE, f"/org/plinius/Voice/ril_{slot}",
                    "org.freedesktop.DBus.Properties", "Get",
                    GLib.Variant("(ss)", (IFACE, name)))[0]


def set_enabled(bus, domain, on, slot=0):
    return bus.call(SERVICE, f"/org/plinius/Voice/ril_{slot}", IFACE, "SetEnabled",
                    GLib.Variant("(sb)", (domain, on)))


def test_each_sim_slot_gets_its_own_object(on_bus, bus):
    on_bus("new", "new 1")
    with serving(on_bus):
        wait_for_the_name(bus)
        assert get(bus, "Gsm", slot=0) is True
        assert get(bus, "Gsm", slot=1) is True


def test_wi_fi_is_not_offered_before_the_modem_allows_it(on_bus, bus):
    """The settings would show a switch the modem refuses, and the user would turn on nothing."""
    on_bus("new", "caps 1 0 1", "ims on")
    with serving(on_bus):
        wait_for_the_name(bus)
        assert get(bus, "WifiAvailable") is False
        assert get(bus, "LteAvailable") is True, "VoLTE has always worked on this phone"
        assert get(bus, "NrAvailable") is False
    assert f"{VOWIFI} 1 1" in modem(on_bus("answer"))
    with serving(on_bus):
        assert get(bus, "WifiAvailable") is True
        assert get(bus, "NrAvailable") is False, "this modem says no to 5G"


def test_wi_fi_cannot_be_switched_on_while_it_is_not_offered(on_bus, bus):
    on_bus("new", "caps 1 0 1", "ims on")
    with serving(on_bus):
        wait_for_the_name(bus)
        with pytest.raises(GLib.Error) as e:
            set_enabled(bus, "wifi", True)
    assert remote_error(e.value) == "org.plinius.Voice.Error.NotAvailable"


def test_switching_wi_fi_off_reaches_the_modem_and_is_remembered(on_bus, bus, built):
    on_bus("new", "caps 1 0 1", "ims on", "answer")
    with serving(on_bus) as lines:
        wait_for_the_name(bus)
        set_enabled(bus, "wifi", False)
    assert modem(lines) == [f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 0 1", "vdp 3"]
    assert "wifi=false" in (built[1] / "state.conf").read_text(), "it survives a restart"


def test_switching_wi_fi_on_asks_the_modem_to_prefer_wi_fi_first(built, tmp_path, bus):
    """The modem keeps a preference of its own; with cellular preferred it takes every Wi-Fi
    report and starts no hand-over. Volla OS sends the preference ahead of the features."""
    v = start(built, tmp_path, state="", address=bus.address)
    try:
        assert WIFI_PREFERRED not in modem(v("new", "caps 1 0 1", "ims on", "answer")), \
            "with Wi-Fi calling off the preference is left alone"
        with serving(v) as lines:
            wait_for_the_name(bus)
            set_enabled(bus, "wifi", True)
        assert modem(lines) == [WIFI_PREFERRED, f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 1 1",
                                "vdp 3"]
    finally:
        v.close()


def test_the_last_way_for_a_call_cannot_be_switched_off(on_bus, bus):
    """GSM alone is left: turning it off too would leave a phone that cannot call."""
    on_bus("new", "caps 0 0 0", "ims on", "answer")
    with serving(on_bus):
        wait_for_the_name(bus)
        with pytest.raises(GLib.Error) as e:
            set_enabled(bus, "gsm", False)
    assert remote_error(e.value) == "org.plinius.Voice.Error.LastDomain"


def test_a_domain_nobody_knows_and_a_method_nobody_has(on_bus, bus):
    """A method outside the interface never reaches the plugin: GDBus answers that itself."""
    on_bus("new")
    with serving(on_bus):
        wait_for_the_name(bus)
        with pytest.raises(GLib.Error) as domain:
            set_enabled(bus, "satellite", True)
        with pytest.raises(GLib.Error) as method:
            bus.call(SERVICE, "/org/plinius/Voice/ril_0", IFACE, "Reset", None)
    assert remote_error(domain.value) == "org.plinius.Voice.Error.InvalidArgs"
    assert remote_error(method.value) == "org.freedesktop.DBus.Error.UnknownMethod"


def test_a_property_nobody_has(on_bus, bus):
    on_bus("new")
    with serving(on_bus):
        wait_for_the_name(bus)
        with pytest.raises(GLib.Error) as e:
            get(bus, "Satellite")
    assert "Satellite" in e.value.message


def test_the_settings_are_told_when_the_modem_has_answered(on_bus, bus):
    """A switch that was greyed out becomes usable: the settings only learn that from here."""
    seen = []
    bus.conn.signal_subscribe(None, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                              "/org/plinius/Voice/ril_0", None, Gio.DBusSignalFlags.NONE,
                              lambda *a: seen.append(a[5].unpack()))
    on_bus("new", "caps 1 0 1", "ims on")
    with serving(on_bus):
        wait_for_the_name(bus)
    on_bus("answer")
    deadline = time.monotonic() + 10
    while not seen and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
        time.sleep(0.01)
    assert seen, "the settings hear nothing about the answer"
    iface, changed, _ = seen[0]
    assert iface == IFACE
    assert changed["WifiAvailable"] is True and changed["Wifi"] is True


def test_the_service_goes_when_the_last_slot_does(on_bus, bus):
    on_bus("new", "new 1")
    with serving(on_bus):
        wait_for_the_name(bus)
    on_bus("free")
    with serving(on_bus, 200):
        pass
    assert not bus.owned(SERVICE), "nothing of it is left on the bus"


def test_nothing_reaches_the_modem_before_it_says_what_it_allows(voice):
    """The heart of it: an answer is waited for, not guessed at."""
    assert modem(voice("new")) == []
    out = voice("ims on")
    assert modem(out) == ["capability-request 1", "capability-request 2", "capability-request 3"]
    assert not sent(out)
    assert "debug voice ril_0: waiting for the modem's IMS capabilities" in out


def test_the_answer_brings_one_round_of_settings_with_wi_fi_on(voice):
    voice("new", "caps 1 0 1", "ims on")
    out = voice("answer")
    assert modem(out) == [WIFI_PREFERRED, f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 1 1", "vdp 3"]
    assert "info voice ril_0: modem allows VoLTE 1, VoNR 0, VoWiFi 1" in out
    assert "info voice ril_0: VoLTE 1, VoNR 0, VoWiFi 1 (Wi-Fi preferred), domain preference 3" in out


def test_wi_fi_stays_off_when_the_modem_refuses_it(voice):
    voice("new", "caps 1 0 0", "ims on")
    out = voice("answer")
    assert modem(out) == [f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 0 1", "vdp 3"]


def test_the_last_message_is_the_one_the_modem_acts_on(voice):
    """isLast on the final feature: the RIL writes the whole set to the modem then."""
    features = [line for line in sent(voice("new", "caps 1 1 1", "ims on", "answer"))
                if line.startswith("feature ")]
    assert [line.endswith(" 1") for line in features] == [False, False, True], \
        "only the last of the three features is marked"


def test_a_modem_that_never_answers_is_given_up_on(voice):
    """Twelve tries, then the phone is set up with what has always worked here: VoLTE on,
    the domains the modem never spoke about off. Waiting longer would leave it on GSM."""
    voice("new", "caps 1 1 1", "ims on")
    out = voice("run 300")
    assert "warn voice ril_0: the modem never said what it allows" in out
    assert sent(out) == [f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 0 1", "vdp 3"], \
        "sent once, not twelve times"


def test_it_keeps_asking_until_it_has_an_answer(voice):
    """The modem knows its IMS configuration some seconds after the RIL does, and says so with
    an error until then. A request still out is waited for, not put twice."""
    voice("new", "ims on")
    assert not [line for line in voice("run 60") if line.startswith("capability-request ")], \
        "the three open requests are left alone"
    voice("fail")
    asked = [line for line in voice("run 60") if line.startswith("capability-request ")]
    assert len(asked) >= 3, "after a refusal the question is put again"


def test_an_answer_that_comes_late_still_counts(voice):
    """The modem answers on the fourth try: that is the configuration the phone gets."""
    voice("new", "caps 1 0 1", "ims on", "run 30")
    out = voice("answer")
    assert "info voice ril_0: modem allows VoLTE 1, VoNR 0, VoWiFi 1" in out
    assert modem(out) == [WIFI_PREFERRED, f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 1 1", "vdp 3"]


def test_an_error_from_the_modem_is_no_answer(voice):
    """A refused request says nothing about what the modem allows: it is asked again."""
    voice("new", "ims on")
    out = voice("fail")
    assert not sent(out)
    assert [line for line in voice("run 30") if line.startswith("capability-request ")]


def test_a_radio_extension_that_takes_no_request_does_not_stop_calls(voice):
    """HIDL instead of AIDL, where the capability call does not exist: VoLTE as before."""
    voice("new", "norequest", "ims on")
    out = voice("run 300")
    assert "warn voice ril_0: the modem never said what it allows" in out
    assert sent(out) == [f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 0 1", "vdp 3"]


def test_with_ims_off_only_gsm_is_left(voice):
    """oFono's IMS switch off: no feature is on and the modem is sent to circuit switched."""
    out = voice("new", "caps 1 1 1", "ims off", "answer")
    assert sent(out) == [f"{VOLTE} 0 0", f"{VONR} 0 0", f"{VOWIFI} 0 1", "vdp 1"]


def test_the_switch_is_what_starts_it(voice):
    """Before oFono says whether IMS may be used at all, nothing is sent and nothing is asked."""
    out = voice("new", "caps 1 1 1")
    assert modem(out) == []
    assert out == ["error voice: no system bus: Could not connect: No such file or directory"], \
        "without a system bus the plugin says so and goes on"


def test_going_away_cancels_what_is_still_open(voice):
    """The requests the modem never answered are given back, no answer lands in freed memory."""
    voice("new", "ims on")
    out = voice("free")
    assert modem(out) == ["cancel 1", "cancel 2", "cancel 3"]


def test_without_the_config_key_wi_fi_calling_stays_away(built, tmp_path):
    """/etc/ofono/plinius-voice.conf is what allows it on a phone at all: without the key the
    modem is never told about Wi-Fi, whatever the modem would allow."""
    v = start(built, tmp_path, config="[Settings]\nWifiCalling=false\n")
    try:
        assert sent(v("new", "caps 1 0 1", "ims on", "answer")) == \
            [f"{VOLTE} 1 0", f"{VONR} 0 0", f"{VOWIFI} 0 1", "vdp 3"]
    finally:
        v.close()


def test_a_user_who_never_switched_wi_fi_on_gets_none(built, tmp_path):
    """Wi-Fi calling is the one domain that starts off: it is the user's choice, not a default."""
    v = start(built, tmp_path, state="")
    try:
        out = sent(v("new", "caps 1 0 1", "ims on", "answer"))
        assert f"{VOWIFI} 0 1" in out
        assert f"{VOLTE} 1 0" in out, "VoLTE on the other hand is on from the start"
    finally:
        v.close()


# ---- who may change them ----

@pytest.mark.parametrize("domain,on", [("lte", False), ("nr", False), ("gsm", False),
                                       ("wifi", True), ("satellite", True)])
def test_only_root_may_change_the_domains(built_as_shipped, tmp_path, bus, domain, on):
    """LTE and 5G off is kept across restarts and leaves GSM, gone in many networks: an app of
    the user would leave the phone without calls. The answer comes before any argument is looked
    at, and nothing reaches the modem or the state file."""
    v = start(built_as_shipped, tmp_path, address=bus.address)
    try:
        v("new", "caps 1 1 1", "ims on", "answer")
        state = (built_as_shipped[1] / "state.conf").read_text()
        with serving(v) as lines:
            wait_for_the_name(bus)
            with pytest.raises(GLib.Error) as e:
                set_enabled(bus, domain, on)
            assert get(bus, "Lte") is True, "reading stays open"
        assert remote_error(e.value) == "org.freedesktop.DBus.Error.AccessDenied"
        assert modem(lines) == []
        assert any("SetEnabled refused for :" in line for line in lines)
        assert (built_as_shipped[1] / "state.conf").read_text() == state
    finally:
        v.close()


def test_the_caller_is_checked_before_anything_else(prepared):
    source = (prepared / "mtk_voice.c").read_text()
    body = source.split("\nmtk_voice_method_call(", 1)[1].split("\n}\n", 1)[0]
    check = body.index("if (!mtk_voice_caller_allowed(connection, sender)) {")
    assert check < body.index('g_variant_get(parameters, "(&sb)", &key, &on);')
    assert check < body.index("mtk_voice_save(self);")
    helper = source.split("\nmtk_voice_caller_allowed(", 1)[1].split("\n}\n", 1)[0]
    # The bus says who the sender is; an unknown sender or no answer is a refusal
    assert '"GetConnectionUnixUser"' in helper
    assert "if (!reply) {\n        return FALSE;" in helper
    assert "return uid == VOICE_ADMIN_UID;" in helper


def test_the_bus_lets_the_group_radio_read_and_nothing_else():
    root = ET.parse(MTK / "org.plinius.Voice.conf").getroot()
    radio = root.find("policy[@group='radio']")
    rules = [(r.tag, r.get("send_interface"), r.get("send_member")) for r in radio]
    assert rules == [("allow", "org.freedesktop.DBus.Properties", "Get"),
                     ("allow", "org.freedesktop.DBus.Properties", "GetAll"),
                     ("allow", "org.freedesktop.DBus.Introspectable", None)]
    assert all(r.get("send_destination") == SERVICE for r in radio)
    # Only root owns the name and calls SetEnabled
    owners = [p.get("user") for p in root.iter("policy") if p.find("allow[@own]") is not None]
    assert owners == ["root"]


def test_the_source_says_why_the_wait_is_there(prepared):
    """A later reader has to find the reason, not just the condition."""
    source = (prepared / "mtk_voice.c").read_text()
    apply_body = source.split("mtk_voice_apply(", 2)[1]
    assert "caps_known && !self->caps_given_up" in apply_body
    reason = apply_body[:apply_body.index("if (!self->caps_known")]
    assert "hand-over" in reason, "the comment names what a premature zero costs"


def test_the_capability_queries_are_not_memory_of_their_own(prepared):
    """A request the extension cannot send is destroyed with its user data, a request it never
    took is not: memory of our own would be freed twice on the one path."""
    source = (prepared / "mtk_voice.c").read_text()
    query = source.split("mtk_voice_query_caps(", 2)[1]
    assert "g_free" not in query and "g_new" not in query
    assert "self->cap_query + d" in query, "the query belongs to the slot"
