# "Power Options" of the Battery page (cc-plinius-power-options.c): GNOME's groups Power Mode and
# Automatic Power Saver move to a page of their own, below them the switches of
# pocketarch-power-saver, each only where the phone has something to switch (always-on display and
# animated background by their schemas, 60 Hz by Phosh's modes, LTE by ModemManager's), then rows
# to the other pages with settings that affect power. The glue stands in for cc-power-panel.c: a
# page with both groups and the proxy of the profile service.

import pytest

from fake_schemas import no_schemas, schemas_without
from gcc_harness import (build_panel, call, click, dump, gcc_session, gcc_world, push, set_active,  # noqa: F401
                         settle, wait_for)

PROFILES = "org.freedesktop.UPower.PowerProfiles"
PROFILES_PATH = "/org/freedesktop/UPower/PowerProfiles"
DISPLAY = "org.gnome.Mutter.DisplayConfig"
MM = "org.freedesktop.ModemManager1"
SAVER = "org.pocketarch.power-saver"
TAG = "plinius-power-options"

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-power-options.h"

static AdwPreferencesGroup *
group (GccTest *t, const char *title, const char *row_title)
{
    AdwPreferencesGroup *g = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    GtkWidget *row = adw_switch_row_new ();

    adw_preferences_group_set_title (g, title);
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), row_title);
    adw_preferences_group_add (g, row);
    adw_preferences_page_add (t->page, g);
    return g;
}

void
gcc_test_setup (GccTest *t)
{
    AdwPreferencesGroup *mode = group (t, "Power Mode", "Mode Row");
    AdwPreferencesGroup *saver = group (t, "Power Saving", "Automatic Power Saver");
    static GDBusProxy *profiles; /* held, as the panel holds its own */
    GtkWidget *row;

    if (!gcc_test_param (t, "no_profiles"))
        profiles = g_dbus_proxy_new_for_bus_sync (G_BUS_TYPE_SYSTEM, G_DBUS_PROXY_FLAGS_NONE, NULL,
                                                  "org.freedesktop.UPower.PowerProfiles",
                                                  "/org/freedesktop/UPower/PowerProfiles",
                                                  "org.freedesktop.UPower.PowerProfiles", NULL, NULL);
    row = cc_plinius_power_options_row_new (t->panel, t->page, mode, saver, profiles);
    if (row)
        gcc_test_add (t, row);
}
'''

PROFILES_XML = f"""<node><interface name="{PROFILES}">
 <property name="ActiveProfile" type="s" access="readwrite"/></interface></node>"""
DISPLAY_XML = f"""<node><interface name="{DISPLAY}"><method name="GetCurrentState">
 <arg type="u" name="serial" direction="out"/>
 <arg type="a((ssss)a(siiddada{{sv}})a{{sv}})" name="monitors" direction="out"/>
 <arg type="a(iiduba(ssss)a{{sv}})" name="logical_monitors" direction="out"/>
 <arg type="a{{sv}}" name="properties" direction="out"/></method></interface></node>"""
OM_XML = """<node><interface name="org.freedesktop.DBus.ObjectManager">
 <method name="GetManagedObjects"><arg type="a{oa{sa{sv}}}" name="objects" direction="out"/></method>
</interface></node>"""

# MMModemMode
G4, G5 = 8, 16
WITH_5G, WITH_LTE = (2 | 4 | G4 | G5, G5), (2 | 4 | G4, G4)

AOD, LIVE = "Turn Off Always-On Display", "Turn Off Animated Background"
RATE, LTE = "Limit Refresh Rate to 60 Hz", "LTE Instead of 5G"
SWITCHES = (AOD, LIVE, RATE, LTE)


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("power-options"), "power_options",
                       ["cc-plinius-power-options.c"], GLUE)


def monitor(connector, rates, builtin):
    modes = ", ".join(f"('m{r}', 1080, 2400, {float(r)}, 1.0, [1.0], @a{{sv}} {{}})" for r in rates)
    props = "{'is-builtin': <true>}" if builtin else "@a{sv} {}"
    return f"(('{connector}', '', '', ''), [{modes}], {props})"


def displays(*monitors):
    return f"(uint32 1, [{', '.join(monitors)}], @a(iiduba(ssss)a{{sv}}) [], @a{{sv}} {{}})"


def modems(*supported):
    """One object per entry: a modem with these SupportedModes, None for an object that is none."""
    if not supported:
        return "(@a{oa{sa{sv}}} {},)"
    objects = []
    for i, modes in enumerate(supported):
        if modes is None:
            interfaces = "{'org.example.Other': @a{sv} {}}"
        else:
            text = ", ".join(f"({a}, {p})" for a, p in modes)
            interfaces = f"{{'{MM}.Modem': {{'SupportedModes': <@a(uu) [{text}]>}}}}"
        objects.append(f"objectpath '/org/freedesktop/ModemManager1/Modem/{i}': {interfaces}")
    return f"({{{', '.join(objects)}}},)"


def phone(world, profile="balanced", display=displays(monitor("DSI-1", (60, 120), True)),
          modem=modems([WITH_5G, WITH_LTE])):
    world.service("system", PROFILES, PROFILES_PATH, PROFILES_XML, {"ActiveProfile": f"'{profile}'"})
    if display:
        world.service("session", DISPLAY, "/org/gnome/Mutter/DisplayConfig", DISPLAY_XML,
                      replies={"GetCurrentState": display})
    if modem:
        world.service("system", MM, "/org/freedesktop/ModemManager1", OM_XML,
                      replies={"GetManagedObjects": modem})


def opened(world, program, *steps, **kw):
    return world.run(program, [push(TAG), settle(300), *steps], **kw)


def setting(key, label=None):
    return {"op": "gsettings_get", "schema": SAVER, "key": key, "label": label or key}


def shown(screen):
    return [t for t in SWITCHES if screen.has(type="AdwSwitchRow", text=t)]


def test_groups_move_to_the_page(program, gcc_world):
    phone(gcc_world)
    r = gcc_world.run(program, [dump("battery"), click(type="CcListRow", text="Power Options"), settle(300)])
    battery = r.dump("battery")
    assert battery.has(text="Power Options", subtitle="Balanced")
    assert not battery.has(text="Mode Row") and not battery.has(text="Automatic Power Saver")
    texts = r.screen.texts()
    order = [texts.index(t) for t in ("Power Mode", "Mode Row", "Automatic Power Saver", "While Saving Power",
                                      *SWITCHES, "More Settings That Affect Power")]
    assert order == sorted(order)
    # The second group's own title is gone: it sits right below the modes
    assert "Power Saving" not in texts
    assert r.warnings() == []


@pytest.mark.parametrize("profile, name", [("power-saver", "Power Saver"), ("balanced", "Balanced"),
                                           ("performance", "Performance"), ("something-new", "")])
def test_the_row_names_the_mode(program, gcc_world, profile, name):
    phone(gcc_world, profile)
    r = gcc_world.run(program, [])
    assert (r.screen.one(text="Power Options").get("subtitle") or "") == name


def test_the_row_follows_the_mode(program, gcc_world):
    phone(gcc_world)
    r = gcc_world.run(program, [
        gcc_world.control().set_property(PROFILES_PATH, PROFILES, "ActiveProfile", "'power-saver'"),
        wait_for(text="Power Options", subtitle="Power Saver")])
    assert r.warnings() == []


def test_without_the_profile_service_nothing_moves(program, gcc_world):
    r = gcc_world.run(program, [], params={"no_profiles": "1"})
    assert r.screen.has(text="Mode Row") and r.screen.has(text="Power Saving")
    assert not r.screen.has(text="Power Options")


def test_switches_are_the_service_s_settings(program, gcc_world):
    phone(gcc_world)
    keys = ("always-on-display-off", "live-background-off", "low-refresh-rate", "no-5g")
    r = opened(gcc_world, program, *(setting(k, f"before {k}") for k in keys),
               *(set_active(on, type="AdwSwitchRow", text=t) for t, on in zip(SWITCHES, (False, False, True, True))),
               *(setting(k, f"after {k}") for k in keys),
               {"op": "gsettings_set", "schema": SAVER, "key": "no-5g", "value": "false"}, settle(), dump("reset"))
    # As delivered: what one hardly notices is on, what changes the phone's feel is off
    assert [r.value(f"before {k}") for k in keys] == ["true", "true", "false", "false"]
    assert [r.value(f"after {k}") for k in keys] == ["false", "false", "true", "true"]
    assert r.dump("reset").one(type="AdwSwitchRow", text=LTE)["active"] is False


@pytest.mark.parametrize("display, there", [
    (displays(monitor("DSI-1", (60, 90, 120), True)), True),
    (displays(monitor("DSI-1", ("59.95", "120.02"), True)), True),
    (displays(monitor("DSI-1", (60,), True)), False),
    (displays(monitor("DSI-1", (90, 120), True)), False),
    # Only the phone's own display counts
    (displays(monitor("HDMI-A-1", (60, 120), False), monitor("DSI-1", (60,), True)), False),
    (displays(monitor("HDMI-A-1", (60,), False), monitor("DSI-1", (60, 120), True)), True),
    (displays(monitor("HDMI-A-1", (60, 120), False)), False),
    (None, False),
])
def test_60_hz_only_where_the_display_has_it_and_more(program, gcc_world, display, there):
    phone(gcc_world, display=display)
    r = opened(gcc_world, program)
    assert shown(r.screen) == [AOD, LIVE] + [RATE] * there + [LTE]


@pytest.mark.parametrize("modem, lte, mobile", [
    (modems([WITH_5G, WITH_LTE]), True, True),
    (modems([WITH_LTE]), False, True),
    (modems([WITH_5G]), False, True),
    (modems([]), False, True),
    # The second modem decides too; an object that is no modem does not
    (modems([WITH_LTE], [WITH_5G, WITH_LTE]), True, True),
    (modems(None), False, False),
    (modems(), False, False),
    (None, False, False),
])
def test_lte_only_where_the_modem_has_5g(program, gcc_world, modem, lte, mobile):
    phone(gcc_world, modem=modem)
    r = opened(gcc_world, program)
    assert (LTE in shown(r.screen)) is lte
    assert r.screen.has(text="Mobile Network") is mobile


def test_asked_again_each_time_the_page_opens(program, gcc_world):
    phone(gcc_world, modem=modems())
    r = opened(gcc_world, program, dump("first"), {"op": "back"}, settle(300),
               gcc_world.control().set_reply("/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager",
                                             "GetManagedObjects", modems([WITH_5G, WITH_LTE])),
               push(TAG), wait_for(text=LTE))
    assert not r.dump("first").has(text="Mobile Network")
    assert r.screen.has(text="Mobile Network")


def test_only_what_is_installed(program, gcc_world, gcc_session, tmp_path):
    phone(gcc_world)
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(schemas_without(
        gcc_session, tmp_path / "schemas", "org.plinius.display", "org.plinius.ambient"))
    assert shown(opened(gcc_world, program).screen) == [RATE, LTE]


@pytest.mark.parametrize("none_at_all", [False, True])
def test_without_the_service_the_modes_stay(program, gcc_world, gcc_session, tmp_path, none_at_all):
    phone(gcc_world)
    d = tmp_path / "schemas"
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(
        no_schemas(d) if none_at_all else schemas_without(gcc_session, d, SAVER))
    r = opened(gcc_world, program)
    assert r.screen.has(text="Mode Row") and r.screen.has(text="Mobile Network")
    assert not r.screen.has(text="While Saving Power") and shown(r.screen) == []
    assert gcc_world.calls(DISPLAY) == []


def test_rows_open_the_other_pages(program, gcc_world):
    phone(gcc_world)
    r = opened(gcc_world, program, *(click(type="CcListRow", text=t) for t in ("Display", "Mobile Network", "Location")))
    assert [a["action"] for a in r.app_actions] == ["launch-panel"] * 3
    assert [a["parameter"] for a in r.app_actions] == ["('display', @av [])", "('wwan', @av [])",
                                                       "('privacy', [<'location'>])"]


def test_without_a_session_bus(program, gcc_world):
    phone(gcc_world)
    r = opened(gcc_world, program, session_bus=False)
    assert shown(r.screen) == [AOD, LIVE, LTE]


def test_closing_while_the_answers_are_out(program, gcc_world):
    late = {"delay_ms": 400, "reply": displays(monitor("DSI-1", (60, 120), True))}
    phone(gcc_world, display=late, modem={"delay_ms": 400, "reply": modems([WITH_5G, WITH_LTE])})
    r = gcc_world.run(program, [push(TAG), settle(50)])
    assert shown(r.screen) == [AOD, LIVE]
    assert r.warnings() == []
