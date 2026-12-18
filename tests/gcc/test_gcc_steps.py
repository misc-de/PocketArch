# Steps (cc-steps-panel.c), a page of Health: today's steps against the daily goal, the last seven
# days with their total and average, the switch and the goal (org.plinius.steps), clearing the
# history. plinius-steps-daemon is a fake on the test's session bus with the interface of
# pkgbuilds/pocketarch-steps/plinius-steps-daemon.py. The panel is listed only with plinius-steps.

import datetime
import re

import pytest

from conftest import PKG
from fake_schemas import schemas_without
from gcc_harness import (build_panel, call, click, dump, gcc_session, gcc_world,  # noqa: F401
                         set_active, settle, wait, wait_for)

NAME = "org.plinius.Steps1"
PATH = "/org/plinius/Steps1"
SCHEMA = "org.plinius.steps"
XML = re.search(r'XML = """(.*?)"""', (PKG / "pocketarch-steps" / "plinius-steps-daemon.py").read_text(), re.S).group(1)

GLUE = r'''
#include "gcc_driver.h"
#include "cc-steps-panel.h"

GType gcc_test_panel_get_type (void);

CcPanel *
gcc_test_create_panel (GccTest *t)
{
    /* Without plinius-steps' schema the panel cannot be made: only the listing is asked */
    if (!g_strcmp0 (gcc_test_param (t, "panel"), "none"))
        return g_object_new (gcc_test_panel_get_type (), "window", t->window, NULL);
    /* The title as the panel loader gives it */
    return g_object_new (CC_TYPE_STEPS_PANEL, "window", t->window, "title", "Steps", NULL);
}

void
gcc_test_setup (GccTest *t)
{
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (!g_str_equal (name, "static_init"))
        return FALSE;
    cc_steps_panel_static_init_func ();
    json_builder_add_null_value (result);
    return TRUE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    # The check for a new day every 50 ms instead of every minute: it runs while the tests do
    return build_panel(gcc_session, tmp_path_factory.mktemp("steps"), "steps", ["cc-steps-panel.c"], GLUE,
                       replacements={"cc-steps-panel.c": [("g_timeout_add_seconds (60, on_minute, self)",
                                                            "g_timeout_add (50, on_minute, self)")]})


@pytest.fixture(scope="module")
def no_steps_schemas(gcc_session, tmp_path_factory):
    return schemas_without(gcc_session, tmp_path_factory.mktemp("steps-schemas"), SCHEMA)


def day(back=0):
    # The test runs with TZ=UTC
    return (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(back)).isoformat()


def days_text(days):
    if not days:
        return "(@a{su} {},)"
    return "({" + ", ".join(f"'{d}': uint32 {n}" for d, n in days.items()) + "},)"


def daemon(world, days=None, has_sensor=True, **replies):
    replies.setdefault("GetDays", days_text(days or {}))
    world.service("session", NAME, PATH, XML, properties={"HasSensor": "true" if has_sensor else "false"},
                  replies=replies)


def gset(key, value):
    return {"op": "gsettings_set", "schema": SCHEMA, "key": key, "value": value}


def gget(key, label=None):
    return {"op": "gsettings_get", "schema": SCHEMA, "key": key, "label": label or key}


def value_of(screen, title):
    row = screen.one(type="AdwActionRow", text=title)
    return [n["text"] for n in row.walk() if n.get("type") == "GtkLabel"][-1]


def labels(screen):
    return [n.get("text") for n in screen.find(type="GtkLabel")]


WEEK = {day(6): 4000, day(5): 9000, day(4): 0, day(3): 12000, day(2): 7999, day(1): 8000, day(0): 5200,
        # Older than a week: not in the chart, not in the total
        day(7): 30000}


# ----- Listing -----

@pytest.mark.parametrize("with_schema, shown", [(True, "visible"), (False, "hidden")])
def test_listed_only_with_plinius_steps(program, gcc_world, no_steps_schemas, with_schema, shown):
    if not with_schema:
        gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(no_steps_schemas)
    r = gcc_world.run(program, [call("static_init")], params={} if with_schema else {"panel": "none"})
    assert r.visibility == {"steps": shown}


# ----- The page -----

def test_today_and_the_week(program, gcc_world):
    daemon(gcc_world, WEEK)
    r = gcc_world.run(program, [settle(300), dump("page")])
    s = r.dump("page")
    texts = labels(s)
    assert "5200" in texts and "of 8000" in texts and "2800 to go" in texts
    assert s.has(type="AdwPreferencesGroup", text="Last 7 Days")
    # Seven days, today last and in bold
    assert value_of(s, "Total") == str(4000 + 9000 + 12000 + 7999 + 8000 + 5200)
    assert value_of(s, "Daily Average") == str(round((4000 + 9000 + 12000 + 7999 + 8000 + 5200) / 7))
    # The panel runs with LC_ALL=C.UTF-8 (gcc_harness): its names, not those of the test's locale
    c_names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    weekdays = [c_names[datetime.date.fromisoformat(day(b)).weekday()] for b in range(6, -1, -1)]
    caption = [n["text"] for n in s.find(type="GtkLabel") if n.get("text") in weekdays]
    assert caption[-7:] == weekdays
    assert s.one(type="AdwSwitchRow", text="Count Steps")["active"] is True
    assert s.one(type="AdwSpinRow", text="Daily Goal")["value"] == 8000
    assert not s.has(type="AdwActionRow", text="No Step Counter")
    assert s.has(type="AdwButtonRow", text="Clear History…")
    assert not r.warnings()


def test_the_same_day_asks_nothing_again(program, gcc_world):
    daemon(gcc_world, {day(): 100})
    gcc_world.run(program, [settle(300), wait(400)])
    # The check for a new day ran several times: GetDays once
    assert len(gcc_world.calls(NAME, "GetDays")) == 1


def test_goal_reached(program, gcc_world):
    daemon(gcc_world, {day(): 9100})
    s = gcc_world.run(program, [settle(300), dump("page")]).dump("page")
    assert "Goal reached" in labels(s) and "9100" in labels(s)


def test_nothing_counted_yet(program, gcc_world):
    daemon(gcc_world, {})
    s = gcc_world.run(program, [settle(300), dump("page")]).dump("page")
    assert "0" in labels(s) and "8000 to go" in labels(s)
    assert value_of(s, "Total") == "0"


def test_new_counts_follow(program, gcc_world):
    daemon(gcc_world, {day(): 100})
    c = gcc_world.control("session")
    r = gcc_world.run(program, [settle(300), c.emit(PATH, NAME, "Changed", f"('{day()}', uint32 2345)"), settle(300),
                                dump("after")])
    s = r.dump("after")
    assert "2345" in labels(s) and value_of(s, "Total") == "2345"


def test_a_count_of_another_kind_is_ignored(program, gcc_world):
    daemon(gcc_world, {day(): 100})
    c = gcc_world.control("session")
    r = gcc_world.run(program, [settle(300), c.emit_raw(PATH, NAME, "Changed", "('x',)"), settle(300),
                                dump("after")])
    assert "100" in labels(r.dump("after"))


def test_without_a_step_counter(program, gcc_world):
    daemon(gcc_world, {day(): 100}, has_sensor=False)
    s = gcc_world.run(program, [settle(300), dump("page")]).dump("page")
    row = s.one(type="AdwActionRow", text="No Step Counter")
    assert row["subtitle"] == "Steps cannot be counted on this phone right now."
    assert not s.has(type="AdwPreferencesGroup", text="Last 7 Days")
    assert not s.has(type="AdwActionRow", text="Total")
    # The switch and the goal stay
    assert s.has(type="AdwSwitchRow", text="Count Steps")


def test_a_step_counter_that_appears(program, gcc_world):
    daemon(gcc_world, {day(): 100}, has_sensor=False)
    c = gcc_world.control("session")
    r = gcc_world.run(program, [settle(300), c.set_property(PATH, NAME, "HasSensor", "true"), settle(300),
                                dump("after")])
    s = r.dump("after")
    assert not s.has(type="AdwActionRow", text="No Step Counter")
    assert "100" in labels(s)


def test_daemon_not_answering(program, gcc_world):
    daemon(gcc_world, GetDays={"error": "org.freedesktop.DBus.Error.Failed", "message": "broken"})
    r = gcc_world.run(program, [settle(300), dump("page")])
    s = r.dump("page")
    assert s.has(type="AdwActionRow", text="No Step Counter")
    assert any(w["message"].startswith("Steps: ") and "broken" in w["message"] for w in r.warnings())


def test_without_a_session_bus(program, gcc_world):
    r = gcc_world.run(program, [settle(300), dump("page")], session_bus=False)
    s = r.dump("page")
    assert s.has(type="AdwActionRow", text="No Step Counter")
    assert not s.has(type="AdwButtonRow", text="Clear History…")


# ----- Settings -----

def test_counting_off_shows_the_switch_only(program, gcc_world):
    daemon(gcc_world, WEEK)
    r = gcc_world.run(program, [gset("count", "false"), {"op": "setup"}, settle(300), dump("off")])
    s = r.dump("off")
    assert s.one(type="AdwSwitchRow", text="Count Steps")["active"] is False
    assert s.one(type="AdwSpinRow", text="Daily Goal").get("sensitive", True) is False
    assert not s.has(type="AdwPreferencesGroup", text="Last 7 Days")
    assert not s.has(type="AdwActionRow", text="No Step Counter")
    # Off, the daemon is not asked
    assert gcc_world.calls(NAME, "GetDays") == []


def test_switching_on_and_off(program, gcc_world):
    daemon(gcc_world, {day(): 300})
    r = gcc_world.run(program, [gset("count", "false"), {"op": "setup"}, settle(200),
                                set_active(True, type="AdwSwitchRow", text="Count Steps"), settle(300), dump("on"),
                                gget("count", "c1"),
                                set_active(False, type="AdwSwitchRow", text="Count Steps"), settle(300), dump("off"),
                                gget("count", "c2")])
    assert r.value("c1") == "true" and r.value("c2") == "false"
    assert "300" in labels(r.dump("on"))
    assert not r.dump("off").has(type="AdwPreferencesGroup", text="Last 7 Days")


def test_goal_from_the_row_and_from_outside(program, gcc_world):
    daemon(gcc_world, {day(): 5000})
    r = gcc_world.run(program, [settle(300),
                                {"op": "set_value", "target": {"type": "AdwSpinRow", "text": "Daily Goal"},
                                 "value": 10000}, settle(300), gget("goal", "g1"), dump("row"),
                                gset("goal", "uint32 4000"), settle(300), dump("outside")])
    assert r.value("g1") == "10000"
    assert "of 10000" in labels(r.dump("row")) and "5000 to go" in labels(r.dump("row"))
    assert r.dump("outside").one(type="AdwSpinRow", text="Daily Goal")["value"] == 4000
    assert "Goal reached" in labels(r.dump("outside"))


# ----- Clearing -----

def test_clear_asks_first_and_clears(program, gcc_world):
    daemon(gcc_world, GetDays=[days_text({day(): 700}), days_text({})])
    r = gcc_world.run(program, [settle(300), click(type="AdwButtonRow", text="Clear History…"),
                                wait_for(type="AdwAlertDialog"), dump("asked"), click(type="GtkButton", text="Clear"),
                                settle(500), dump("after")])
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Clear History?"
    assert alert["subtitle"] == "All counted steps are deleted from this phone."
    assert len(gcc_world.calls(NAME, "Clear")) == 1
    assert value_of(r.dump("after"), "Total") == "0"


def test_clear_cancelled(program, gcc_world):
    daemon(gcc_world, {day(): 700})
    r = gcc_world.run(program, [settle(300), click(type="AdwButtonRow", text="Clear History…"),
                                wait_for(type="AdwAlertDialog"), click(type="GtkButton", text="Cancel"), settle(300),
                                dump("after")])
    assert gcc_world.calls(NAME, "Clear") == []
    assert "700" in labels(r.dump("after"))


def test_clear_refused_is_logged(program, gcc_world):
    daemon(gcc_world, {day(): 700}, Clear={"error": "org.freedesktop.DBus.Error.Failed", "message": "no"})
    r = gcc_world.run(program, [settle(300), click(type="AdwButtonRow", text="Clear History…"),
                                wait_for(type="AdwAlertDialog"), click(type="GtkButton", text="Clear"), settle(500)])
    assert any(w["message"].startswith("Steps: ") and w["message"].endswith(": no") for w in r.warnings())
