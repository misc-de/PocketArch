# pocketarch-phosh 0179: with two SIM cards (a card and an eSIM, or two cards) each has its signal
# icon in the top bar. Before, the bar showed one modem only and the second SIM card looked as if
# it was not in use. The second icon follows a second modem tracker, which takes a modem with a
# SIM the first one doesn't track; the first prefers the modem with mobile data, as the data icon
# is its own. Each SIM card can be left out of the top bar in GNOME Settings
# (org.plinius.sim top-bar-hidden, GNOME Settings 0133).
#
# c/phosh_second_sim_harness.c runs the modem choice and the setting of the prepared
# src/wwan/phosh-wwan-mm.c and PhoshWWanInfo:shown of src/wwan-info.c, with ModemManager played
# by the harness.

import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

C = Path(__file__).parent / "c"
PHOSH = PKG / "pocketarch-phosh"
GCC = PKG / "pocketarch-gnome-control-center"
PATCH = next(PHOSH.glob("0179-top-panel-*.patch"))

A = "/org/freedesktop/ModemManager1/Modem/0"
B = "/org/freedesktop/ModemManager1/Modem/1"


@pytest.fixture(scope="module")
def src(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-second-sim")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh" / "src"


def block(text, start, end):
    first = text.index(start)
    return text[first:text.index(end, first)]


@pytest.fixture(scope="module")
def harness(src, tmp_path_factory):
    mm = (src / "wwan" / "phosh-wwan-mm.c").read_text()
    info = (src / "wwan-info.c").read_text()
    d = tmp_path_factory.mktemp("second-sim")
    blocks = {
        "WWAN_MM_LABEL_KEY": block(mm, "/* Settings keeps the ICCID without the filler F",
                                   "/* The user's label for the SIM card, if any */"),
        "WWAN_MM_SHOWN": block(mm, "/* Whether the SIM card is not one of those left out",
                               "/* The label of the SIM card, else the name the network gives */"),
        "WWAN_MM_SELECT": block(mm, "/* Whether the modem has a usable SIM.",
                                "static void\non_mm_object_added"),
        "WWAN_INFO_SHOWN": block(info, "/* PocketArch: present, unless the SIM card is one left",
                                 "static void\nupdate_icon_data"),
    }
    flags = []
    for name, text in blocks.items():
        (d / f"{name}.c").write_text(text)
        flags.append(f'-D{name}="{d / f"{name}.c"}"')
    return compile_c(d / "harness", [C / "phosh_second_sim_harness.c"], flags=flags,
                     pkgs=["glib-2.0"])


def run(harness, *args):
    r = subprocess.run([str(harness), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.splitlines()


def modems(harness, *steps):
    """The modems each tracker shows at the end, and the changes on the way."""
    lines = run(harness, "modems", *steps)
    return lines[-1], lines[:-1]


def end(p, s):
    return f"p={p or 'none'} s={s or 'none'}"


def test_pkgbuild_applies_the_patch_after_the_session_pick():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0178") + 1] == "0179"
    assert PATCH.name in pkgbuild


# The modem each icon shows

def test_one_sim_card_has_one_icon(harness):
    assert modems(harness, "add", A, "registered") == (end(A, None), [f"track p {A}"])


def test_a_card_and_an_esim_each_have_their_icon(harness):
    got, changes = modems(harness, "add", A, "registered", "add", B, "registered")
    assert got == end(A, B)
    assert changes == [f"track p {A}", f"track s {B}"]


def test_an_empty_slot_has_no_second_icon(harness):
    # A slot without a card (or an eSIM without an enabled profile) is a modem without a SIM
    assert modems(harness, "add", A, "registered", "add", B, "nosim")[0] == end(A, None)
    assert modems(harness, "add", A, "nosim", "add", B, "registered")[0] == end(B, None)


def test_the_sim_card_with_mobile_data_comes_first(harness):
    got, changes = modems(harness, "add", A, "registered", "add", B, "registered",
                          "state", B, "connected")
    assert got == end(B, A)
    # The second icon takes the other SIM card right away
    assert changes[-1] == f"track s {A}"


def test_mobile_data_moving_to_the_other_card_moves_the_icons(harness):
    steps = ["add", A, "registered", "add", B, "connected"]
    assert modems(harness, *steps)[0] == end(B, A)
    # While both are connected (the handover) nothing moves
    assert modems(harness, *steps, "state", A, "connected")[0] == end(B, A)
    assert modems(harness, *steps, "state", A, "connected", "state", B, "registered")[0] == \
        end(A, B)


def test_without_mobile_data_the_icons_stay_where_they_are(harness):
    steps = ["add", A, "registered", "add", B, "connected"]
    before = modems(harness, *steps)
    assert before[0] == end(B, A)
    assert modems(harness, *steps, "state", B, "registered") == before


def test_a_second_card_that_goes_away_takes_its_icon_along(harness):
    steps = ["add", A, "registered", "add", B, "registered"]
    assert modems(harness, *steps, "state", B, "nosim")[0] == end(A, None)
    assert modems(harness, *steps, "remove", B)[0] == end(A, None)


def test_without_the_first_card_the_second_one_is_the_first(harness):
    got, changes = modems(harness, "add", A, "registered", "add", B, "registered", "remove", A)
    assert got == end(B, None)
    assert "drop s" in changes


def test_the_trackers_signals_in_any_order(harness):
    steps = ["add", A, "registered", "add", B, "registered"]
    assert modems(harness, "order", "sp", *steps)[0] == end(A, B)
    assert modems(harness, "order", "sp", *steps, "state", B, "connected")[0] == end(B, A)
    assert modems(harness, "order", "sp", *steps, "remove", A)[0] == end(B, None)
    # The first tracker first: the second one still lists the modem that goes away and takes it
    # for a moment, until its own manager drops it
    got, changes = modems(harness, *steps, "remove", A)
    assert got == end(B, None)
    assert changes[-2:] == [f"track s {A}", "drop s"]


def test_a_tracker_whose_manager_comes_late(harness):
    steps = ["add", A, "registered", "add", B, "registered"]
    assert modems(harness, "wait", "s", *steps)[0] == end(A, None)
    assert modems(harness, "wait", "s", *steps, "ready", "s")[0] == end(A, B)
    # The second tracker waits for the first one's choice (0189): with one SIM card its icon would
    # come and go again at once, which left a gap in the top bar
    assert modems(harness, "wait", "p", *steps)[0] == end(None, None)
    assert modems(harness, "wait", "p", *steps, "ready", "p") == \
        (end(A, B), [f"track p {A}", f"track s {B}"])
    assert modems(harness, "wait", "p", "add", A, "registered", "ready", "p") == \
        (end(A, None), [f"track p {A}"])


def test_the_only_sim_card_never_has_the_second_icon(harness):
    # The first tracker leaves an empty slot for the card: between the two it has no modem
    got, changes = modems(harness, "add", B, "nosim", "add", A, "registered")
    assert got == end(A, None)
    assert changes == [f"track p {B}", "drop p", f"track p {A}"]


def test_one_tracker_alone_as_before(harness):
    # Without a second tracker: the modem with a SIM, kept while it has one
    assert modems(harness, "solo", "add", A, "nosim", "add", B, "registered")[0] == end(B, None)
    assert modems(harness, "solo", "add", A, "registered", "add", B, "registered",
                  "remove", A)[0] == end(B, None)
    # Without any SIM the first modem shows ("no SIM")
    assert modems(harness, "solo", "add", A, "nosim", "add", B, "nosim")[0] == end(A, None)


# A SIM card left out of the top bar

ICCID = "8949000000000000001"


def test_every_sim_card_shows_unless_left_out(harness):
    assert run(harness, "shown", ICCID + "F") == ["shown 1"]
    assert run(harness, "shown", ICCID + "F", "8949000000000000002") == ["shown 1"]
    assert run(harness, "shown", ICCID + "F", "8949000000000000002", ICCID) == \
        ["notify shown", "shown 0"]


def test_the_iccid_as_settings_keeps_it(harness):
    # Settings keeps it without the filler F, in upper case
    assert run(harness, "shown", ICCID.lower() + "f", ICCID) == ["notify shown", "shown 0"]


def test_without_an_iccid_or_the_key_the_card_shows(harness):
    assert run(harness, "shown", "-", ICCID) == ["shown 1"]
    assert run(harness, "shown", "FFFF", ICCID) == ["shown 1"]
    # An older GNOME Settings without top-bar-hidden
    assert run(harness, "shown", "nokey", ICCID, ICCID) == ["shown 1"]


def test_the_icon_shows_with_the_modem_and_its_setting(harness):
    assert run(harness, "info", "1", "1", "1") == ["notify shown", "info 1"]
    assert run(harness, "info", "1", "1", "0") == ["info 0"]
    assert run(harness, "info", "0", "1", "1") == ["info 0"]
    # Another backend than ModemManager has no such setting
    assert run(harness, "info", "1", "0", "0") == ["notify shown", "info 1"]
    assert run(harness, "info", "0", "0", "0") == ["info 0"]


def test_settings_and_phosh_share_the_key(src):
    schema = (GCC / "org.plinius.sim.gschema.xml").read_text()
    assert '<schema id="org.plinius.sim"' in schema
    assert re.search(r'<key name="top-bar-hidden" type="as">\s*<default>\[\]</default>', schema)
    mm = (src / "wwan" / "phosh-wwan-mm.c").read_text()
    assert '#define SIM_SCHEMA "org.plinius.sim"' in mm
    assert '#define SIM_TOP_BAR_HIDDEN_KEY "top-bar-hidden"' in mm
    # Looked up in the schema first: a schema without it doesn't abort the shell
    assert "g_settings_schema_has_key (schema, SIM_TOP_BAR_HIDDEN_KEY)" in mm


# How the second tracker and its icon are wired

def test_the_second_tracker_leaves_data_and_warnings_to_the_first(src):
    mm = (src / "wwan" / "phosh-wwan-mm.c").read_text()
    secondary = block(mm, "phosh_wwan_mm_get_secondary (PhoshWWanMM *self)\n{", "\n}\n")
    assert 'g_object_new (PHOSH_TYPE_WWAN_MM, "follow-data", FALSE, NULL)' in secondary
    assert '"notify::modem-path"' in secondary
    cbm = block(mm, "modem_init_cellbroadcast (PhoshWWanMM *self, MMObject *object)\n{", "\n}\n")
    assert "if (self->is_secondary)\n    return;" in cbm
    # Without follow-data there is no NetworkManager client, so data never shows as on
    manager = (src / "wwan" / "wwan-manager.c").read_text()
    constructed = block(manager, "phosh_wwan_manager_constructed (GObject *object)\n{", "\n}\n")
    assert "if (priv->follow_data)\n    nm_client_new_async" in constructed
    follow = block(manager, 'g_param_spec_boolean ("follow-data"', ";")
    assert "TRUE" in follow and "G_PARAM_CONSTRUCT_ONLY" in follow


def test_the_second_icon_sits_right_after_the_first(src):
    panel = (src / "top-panel.c").read_text()
    setup = block(panel, "setup_second_sim (PhoshTopPanel *self)\n{", "\n}\n")
    assert '"wwan", secondary' in setup
    assert 'g_object_bind_property (self->wwaninfo2, "shown", revealer, "show-child"' in setup
    assert "gtk_box_reorder_child (GTK_BOX (self->box_network), revealer, 1);" in setup
    constructed = block(panel, "phosh_top_panel_constructed (GObject *object)\n{", "\n}\n")
    assert constructed.index("setup_second_sim (self);") < constructed.index("setup_loaded (self);")
    # The lock screen waits for it as for the others (0121), the notch keeps both modems (0058)
    icons = block(panel, "static const TopBarIcon top_bar_icons[] = {", "};")
    assert icons.index('"wwan"') < icons.index('"wwan2"') < icons.index('"wifi"')
    assert "#define NETWORK_LEFT_ICONS 3" in panel
    ui = (src / "ui" / "top-panel.ui").read_text()
    assert 'bind-source="wwaninfo" bind-property="shown"' in ui
    assert 'bind-source="wwaninfo" bind-property="present"' not in ui


def test_the_satellite_stays_with_the_first_icon(src):
    info = (src / "wwan-info.c").read_text()
    constructed = block(info, "phosh_wwan_info_constructed (GObject *object)\n{", "\n}\n")
    assert "secondary = self->wwan != phosh_shell_get_wwan" in constructed
    assert constructed.index("if (secondary)\n    return;") < \
        constructed.index("g_dbus_proxy_new_for_bus")
    # The quick settings' modem tile keeps the shell's modem
    quick = (src / "ui" / "quick-settings.ui").read_text()
    assert 'bind-source="wwaninfo" bind-property="present"' in quick
