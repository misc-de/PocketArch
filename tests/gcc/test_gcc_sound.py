# "Enhanced Sound" on the Sound page (cc-plinius-sound.c): a switch on audio-hal-bridge's key
# enhance-speaker, shown only with the bridge's schema and on a phone with such a processing, where
# the bridge keeps a file in the runtime directory. The schema is the bridge's own file.

from pathlib import Path

import pytest

from fake_schemas import no_schemas, schemas_with, schemas_without
from gcc_harness import (build_panel, call, dump, gcc_session, gcc_world, set_active,  # noqa: F401
                         settle)

REPO = Path(__file__).resolve().parents[2]
SCHEMA = "org.pocketarch.sound"
SCHEMA_XML = (REPO / "pkgbuilds/audio-hal-bridge" / f"{SCHEMA}.gschema.xml").read_text()
AVAILABLE = "audio-hal-bridge-enhances"

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-sound.h"

static gboolean set_up;

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *output = adw_preferences_group_new ();
    GtkWidget *balance = adw_action_row_new ();

    adw_preferences_group_set_title (ADW_PREFERENCES_GROUP (output), "Output");
    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (balance), "Balance");
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (output), balance);
    adw_preferences_page_add (t->page, ADW_PREFERENCES_GROUP (output));
    set_up = cc_plinius_sound_setup (ADW_PREFERENCES_GROUP (output));
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    g_autoptr(GSettings) settings = NULL;

    if (g_str_equal (name, "set_up")) {
        json_builder_add_boolean_value (result, set_up);
        return TRUE;
    }
    settings = g_settings_new ("org.pocketarch.sound");
    if (g_str_equal (name, "key")) {
        json_builder_add_boolean_value (result, g_settings_get_boolean (settings, "enhance-speaker"));
        return TRUE;
    }
    if (g_str_equal (name, "set_key")) {
        g_settings_set_boolean (settings, "enhance-speaker", json_array_get_boolean_element (args, 0));
        g_settings_sync ();
        json_builder_add_null_value (result);
        return TRUE;
    }
    return FALSE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("sound"), "sound", ["cc-plinius-sound.c"], GLUE)


@pytest.fixture
def phone(gcc_session, gcc_world):
    """A phone with the processing, its bridge running"""
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(
        schemas_with(gcc_session, gcc_world.tmp / "schemas", {SCHEMA: SCHEMA_XML}))
    available = gcc_world.runtime / AVAILABLE
    available.touch()
    return available


def switch(screen):
    return screen.one(type="AdwSwitchRow", text="Enhanced Sound")


def test_last_row_of_the_output_on_from_the_start(program, gcc_world, phone):
    r = gcc_world.run(program, [call("set_up"), dump("main")])
    assert r.value("set_up") is True
    s = r.dump("main")
    row = switch(s)
    assert row["subtitle"] == "Louder and fuller music and videos on the phone's speaker"
    assert row["active"] is True
    assert [n["text"] for n in s.all() if n.get("type") in ("AdwActionRow", "AdwSwitchRow")] == [
        "Balance", "Enhanced Sound"]
    assert not r.warnings()


def test_the_switch_writes_the_key_and_follows_it(program, gcc_world, phone):
    r = gcc_world.run(program, [set_active(False, type="AdwSwitchRow"), settle(), call("key"),
                                call("set_key", True), settle(), dump("on")])
    assert r.value("key") is False
    assert switch(r.dump("on"))["active"] is True
    assert not r.warnings()


def test_nothing_on_a_phone_without_the_processing(program, gcc_world, phone):
    phone.unlink()
    r = gcc_world.run(program, [call("set_up"), dump("main")])
    assert r.value("set_up") is False
    assert not r.dump("main").has(type="AdwSwitchRow")


@pytest.mark.parametrize("schemas", ["without the bridge", "an older bridge", "none at all"])
def test_nothing_without_the_key(program, gcc_session, gcc_world, phone, schemas):
    directory = gcc_world.tmp / "other"
    if schemas == "without the bridge":
        schemas_without(gcc_session, directory, SCHEMA)
    elif schemas == "an older bridge":
        schemas_with(gcc_session, directory, {SCHEMA: SCHEMA_XML.replace("enhance-speaker", "something-else")})
    else:
        no_schemas(directory)
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(directory)
    r = gcc_world.run(program, [call("set_up"), dump("main")])
    assert r.value("set_up") is False
    assert not r.dump("main").has(type="AdwSwitchRow")
