# The Assistant panel (cc-ai-panel.c): the voice assistant of plinius-ai on and off (its user unit through a
# fake systemctl that makes or removes the link "systemctl enable" makes), the tasks and the choice
# of the assistant's model (the catalog, downloads through a fake curl that serves fetched(url), the
# link assistant.gguf in the test's home, model files of the user's own and llama.cpp's), how it talks and which data it may use: the settings
# org.plinius.ai (pkgbuilds/pocketarch-ai/org.plinius.ai.gschema.xml, compiled into the session's
# schemas). The catalog is compiled with small downloads: each model
# fetched(url) of 1000 bytes with its SHA-256, but Qwen3.5 2B with a SHA-256 no download has and
# Qwen3.5 4B too big for any storage. The hubs' rows (cc-plinius-hubs.c, tested in
# test_gcc_hubs.py) come from a stand-in that adds a group with one row named after the hub.

import hashlib
import os
import re
import stat
import struct
import time
from pathlib import Path

import pytest

from conftest import REPO
from fake_file_chooser import FileChooserPortal
from fake_input import ASSISTANT_KEYS, KEYS, input_device, replace_input_class
from fake_programs import Programs
from fake_schemas import schemas_without
from gcc_harness import (apply, build_panel, call, click, dump, gcc_session, gcc_world, push,  # noqa: F401
                         select, set_active, set_text, settle, wait, wait_for)

SCHEMA = "org.plinius.ai"
UNIT = "plinius-ai-assistant.service"
IMAGE_UNIT = "plinius-ai-image.service"
GB = 1000 * 1000 * 1000
SRC = REPO / "pkgbuilds/pocketarch-gnome-control-center/cc-ai-panel.c"
ENTRY = re.compile(r'\{ "([^"]+)", "([^"]+)",\s*"([^"]+)"\s*"([^"]+)",\s*"([0-9a-f]{64})", '
                   r'G_GUINT64_CONSTANT \((\d+)\),\s*"([^"]+)", (\d+), (\d+), (\d+), \{ (\d+), (\d+), (\d+) \} \}')
SMALL, MEDIUM, LARGE = range(3)


def read_catalog():
    return [{"name": m[0], "file": m[1], "url": m[2] + m[3], "sha256": m[4], "size": int(m[5]), "license": m[6],
             "understood": int(m[7]), "languages": int(m[8]), "details": int(m[9]),
             "rank": [int(x) for x in m[10:13]]}
            for m in ENTRY.findall(SRC.read_text())]


CATALOG = read_catalog()
BY_NAME = {m["name"]: m for m in CATALOG}
E2B, NEMO, E4B, Q9B, Q4B, Q2B = (m["name"] for m in CATALOG)


IMAGE_ENTRY = re.compile(r'\{ "([^"]+)", "([^"]+)",\s*"([^"]+)"\s*"([^"]+)",\s*"([0-9a-f]{64})", '
                         r'G_GUINT64_CONSTANT \((\d+)\),\s*"([^"]+)", 0, 0, 0, \{ (\d), (\d), (\d) \},\s*'
                         r'\{ "([^"]+)",\s*"([^"]+)"\s*"([^"]+)",\s*"([0-9a-f]{64})", G_GUINT64_CONSTANT \((\d+)\) \} \}')
# The models that see pictures: two files each
IMAGES = [{"name": m[0], "license": m[6], "rank": [int(x) for x in m[7:10]],
           "files": [{"file": m[1], "url": m[2] + m[3], "sha256": m[4], "size": int(m[5])},
                     {"file": m[10], "url": m[11] + m[12], "sha256": m[13], "size": int(m[14])}]}
          for m in IMAGE_ENTRY.findall(SRC.read_text())]
IMAGE_BY_NAME = {m["name"]: m for m in IMAGES}
LFM3, LFM25 = "LFM3-VL-2B", "LFM2.5-VL-450M"


def fetched(url):
    """What the fake curl downloads from url: 1000 bytes"""
    return f"data:{url}".encode().ljust(1000, b".")


def test_the_catalog():
    # Gemma 4 E2B first (the default on every phone), each from Hugging Face at a fixed
    # revision, the file named in the URL, with a SHA-256, a size and a license
    assert [m["name"] for m in CATALOG] == ["Gemma 4 E2B", "Nemotron 3.5 Bolt E4B", "Gemma 4 E4B", "Qwen3.5 9B",
                                            "Qwen3.5 4B", "Qwen3.5 2B"]
    for m in CATALOG:
        assert re.fullmatch(r"https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{40}/" + re.escape(m["file"]),
                            m["url"]), m["url"]
        assert m["file"].endswith(".gguf") and m["size"] > GB
        assert m["license"] in ("Apache-2.0", "OpenMDW-1.1")
        assert m["understood"] <= 116 and m["languages"] <= 116 and m["details"] <= 76
    # A place for each in the list of each kind of phone, the default one first
    for phone in (SMALL, MEDIUM, LARGE):
        assert sorted(m["rank"][phone] for m in CATALOG) == list(range(1, len(CATALOG) + 1))
        assert CATALOG[0]["rank"][phone] == 1


def test_the_models_that_see_pictures():
    # The assistant's default is the default here too, and the same file: downloaded once for both
    assert [m["name"] for m in IMAGES] == [E2B, LFM3, LFM25]
    assert IMAGES[0]["files"][0] == {k: CATALOG[0][k] for k in ("file", "url", "sha256", "size")}
    for i, m in enumerate(IMAGES):
        assert m["rank"] == [i + 1] * 3 and m["license"] in ("Apache-2.0", "LFM Open License 1.0")
        for f in m["files"]:
            assert re.fullmatch(r"https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{40}/" + re.escape(f["file"]),
                                f["url"]), f["url"]
        assert "mmproj" in m["files"][1]["file"] and "mmproj" not in m["files"][0]["file"]
        assert m["files"][0]["url"].rsplit("/", 1)[0] == m["files"][1]["url"].rsplit("/", 1)[0]  # one revision


def catalog_replacements():
    out = []
    for m in CATALOG:
        sha, size = hashlib.sha256(fetched(m["url"])).hexdigest(), 1000
        if m["name"] == Q2B:
            sha = "0" * 64
        if m["name"] == Q4B:
            sha, size = m["sha256"], 10 ** 15
        out.append((f'"{m["sha256"]}", G_GUINT64_CONSTANT ({m["size"]})', f'"{sha}", G_GUINT64_CONSTANT ({size})'))
    for m in IMAGES[1:] + [{"files": IMAGES[0]["files"][1:]}]:  # Gemma's first file is done above
        for f in m["files"]:
            sha = "0" * 64 if f["file"] == IMAGE_BY_NAME[LFM25]["files"][1]["file"] else \
                hashlib.sha256(fetched(f["url"])).hexdigest()
            out.append((f'"{f["sha256"]}", G_GUINT64_CONSTANT ({f["size"]})', f'"{sha}", G_GUINT64_CONSTANT (1000)'))
    # Whether plinius-ai has the server for pictures
    out.append(('#define IMAGE_UNIT_FILE "/usr/lib/systemd/user/" IMAGE_UNIT',
                '#define IMAGE_UNIT_FILE (g_getenv ("AI_TEST_IMAGE_UNIT"))'))
    # Memory and processor of the phone as the test writes them
    out.append(('#define MEMINFO "/proc/meminfo"', '#define MEMINFO (g_getenv ("AI_TEST_MEMINFO"))'))
    out.append(('#define DEVICE_CONF "/usr/share/plinius/device.conf"',
                '#define DEVICE_CONF (g_getenv ("AI_TEST_DEVICE_CONF"))'))
    return out

GLUE = r'''
#include "gcc_driver.h"
#include "cc-ai-panel.h"

GType gcc_test_panel_get_type (void);

/* Stand-in for cc-plinius-hubs.c: a group with one row that names the hub, where the real one
 * puts its group */
void
cc_plinius_hub_add_rows (CcPanel *panel, AdwPreferencesPage *page, const char *hub_id)
{
    GtkWidget *group = adw_preferences_group_new ();
    GtkWidget *row = adw_action_row_new ();
    g_autofree char *title = g_strdup_printf ("Hub Rows of %s", hub_id);

    adw_preferences_row_set_title (ADW_PREFERENCES_ROW (row), title);
    adw_preferences_group_add (ADW_PREFERENCES_GROUP (group), row);
    adw_preferences_page_add (page, ADW_PREFERENCES_GROUP (group));
}

CcPanel *
gcc_test_create_panel (GccTest *t)
{
    /* Without plinius-ai's schema the panel cannot be made: only the listing is asked */
    if (!g_strcmp0 (gcc_test_param (t, "panel"), "none"))
        return g_object_new (gcc_test_panel_get_type (), "window", t->window, NULL);
    return g_object_new (CC_TYPE_AI_PANEL, "window", t->window, NULL);
}

void
gcc_test_setup (GccTest *t)
{
}

/* The panel left: its pages out of the window, as GNOME Settings does when another panel is shown */
static void
close_panel (GccTest *t)
{
    const char *tags[] = { "ai-language-model", "ai-dictation-model", "ai-image-model", "ai-data-access" };

    adw_navigation_view_replace (t->nav, NULL, 0);
    for (guint i = 0; i < G_N_ELEMENTS (tags); i++) {
        AdwNavigationPage *page = adw_navigation_view_find_page (t->nav, tags[i]);

        if (page)
            adw_navigation_view_remove (t->nav, page);
    }
}

/* The panel opened anew: a new one in place of the old */
static void
reopen_panel (GccTest *t)
{
    CcPanel *panel = g_object_new (CC_TYPE_AI_PANEL, "window", t->window, NULL);
    GPtrArray *stack = cc_panel_get_navigation_stack (panel);
    GList *subpages = cc_panel_get_subpages (panel);

    close_panel (t);
    adw_navigation_view_replace (t->nav, (AdwNavigationPage **) stack->pdata, stack->len);
    for (GList *l = subpages; l; l = l->next)
        adw_navigation_view_add (t->nav, l->data);
    g_list_free (subpages);
    t->panel = panel;
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "static_init"))
        cc_ai_panel_static_init_func ();
    else if (g_str_equal (name, "close"))
        close_panel (t);
    else if (g_str_equal (name, "reopen"))
        reopen_panel (t);
    else
        return FALSE;
    json_builder_add_null_value (result);
    return TRUE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    return build_panel(gcc_session, tmp_path_factory.mktemp("ai"), "ai",
                       ["cc-ai-panel.c", "cc-plinius-device.c"], GLUE,
                       replacements={"cc-ai-panel.c": catalog_replacements(),
                                     **replace_input_class("AI_TEST_INPUT")})


@pytest.fixture(scope="module")
def no_ai_schemas(gcc_session, tmp_path_factory):
    return schemas_without(gcc_session, tmp_path_factory.mktemp("ai-schemas"), SCHEMA)


class Phone:
    def __init__(self, world):
        self.world = world
        self.link = world.home / ".config/systemd/user/graphical-session.target.wants" / UNIT
        self.models = world.home / ".local/share/plinius-ai/models"
        self.progs = Programs(world.tmp / "programs")
        self.progs.program(world.fake_bin.path / "systemctl")
        self.progs.rule("systemctl", ["--user", "enable", "--now", UNIT], write={str(self.link): ""})
        self.progs.rule("systemctl", ["--user", "disable", "--now", UNIT], remove=[str(self.link)])
        # A phone of 12 GB (MemTotal as on one), its processor not named
        self.meminfo = world.tmp / "meminfo"
        self.conf = world.tmp / "device.conf"
        self.memory(11680728)
        world.extra_env["AI_TEST_MEMINFO"] = str(self.meminfo)
        world.extra_env["AI_TEST_DEVICE_CONF"] = str(self.conf)
        # Its plinius-ai answers questions about pictures
        self.image_unit = world.tmp / IMAGE_UNIT
        self.image_unit.write_text("")
        world.extra_env["AI_TEST_IMAGE_UNIT"] = str(self.image_unit)
        # Its keys: with the assistant button
        self.input = world.tmp / "input"
        input_device(self.input, "input0", ASSISTANT_KEYS)
        world.extra_env["AI_TEST_INPUT"] = str(self.input)

    def without_button(self):
        (self.input / "input0/capabilities/key").write_text(KEYS + "\n")

    def memory(self, kib):
        """MemTotal of the phone in kB; None: no MemTotal to read"""
        self.meminfo.write_text("MemFree: 1 kB\n" if kib is None else f"MemTotal:       {kib} kB\nMemFree: 1 kB\n")

    def processor(self, name):
        self.conf.write_text(f"[Device]\nProcessor={name}\n")

    def enabled(self, on=True):
        self.link.parent.mkdir(parents=True, exist_ok=True)
        if on:
            self.link.write_text("")
        elif self.link.exists():
            self.link.unlink()

    def model(self, name="gemma-4-E2B_q4_0-it.gguf", size=3 * GB + 349516256, link=True):
        """The model file somewhere in the home, assistant.gguf a link to it (or the file itself)"""
        store = self.world.home / "aimess/models"
        store.mkdir(parents=True, exist_ok=True)
        self.models.mkdir(parents=True, exist_ok=True)
        target = store / name if link else self.models / "assistant.gguf"
        with open(target, "wb") as f:
            f.truncate(size)  # sparse: the size counts, not the bytes
        if link:
            os.symlink(target, self.models / "assistant.gguf")
        return target

    def own(self, name, size=1000):
        """A model file of the user's own in the models folder"""
        self.models.mkdir(parents=True, exist_ok=True)
        path = self.models / name
        with open(path, "wb") as f:
            f.truncate(size)
        return path

    def curl_ended(self, timeout=5):
        """Whether the last fake curl has ended (gone, or a zombie nobody reaped yet)"""
        pid = int((self.world.tmp / "curl.pid").read_text())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
            except (FileNotFoundError, ProcessLookupError):
                return True
            time.sleep(0.05)
        return False

    def chosen(self):
        link = self.models / "assistant.gguf"
        return os.readlink(link) if link.is_symlink() else None

    def curl(self, mode="ok", amount=500):
        """curl ... -C - -o PART URL: appends to PART what fetched(URL) has beyond it; mode "fail"
        exits 22 at once, "slow" takes a second first, "hang" writes amount bytes and waits until it
        is killed. Its process id goes to curl.pid."""
        lines = [f'echo $$ > "{self.world.tmp}/curl.pid"', 'out=""; url=""; resume=""',
                 'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2;; -C) resume=1; shift 2;; '
                 '-*) shift;; *) url="$1"; shift;; esac; done',
                 'full=$(printf "%-1000s" "data:$url" | tr " " ".")',
                 'have=0; [ -n "$resume" ] && [ -e "$out" ] && have=$(stat -c %s "$out")']
        if mode == "fail":
            lines.append("exit 22")
        if mode == "slow":
            lines.append("sleep 1")
        if mode == "hang":
            lines += [f'printf "%s" "${{full:$have:{amount}}}" >> "$out"', "exec sleep 30"]
        lines.append('printf "%s" "${full:$have}" >> "$out"')
        self.world.fake_bin.stub("curl", "\n".join(lines))


@pytest.fixture
def phone(gcc_world):
    return Phone(gcc_world)


def get(key):
    return {"op": "gsettings_get", "schema": SCHEMA, "key": key, "label": key}


def put(key, value):
    return {"op": "gsettings_set", "schema": SCHEMA, "key": key, "value": value}


def switch(s, title):
    return s.one(type="AdwSwitchRow", text=title)


def combo(s, title):
    return s.one(type="AdwComboRow", text=title)


ASSISTANT = "Voice Assistant"
DATA = "Access to Your Data"
FOLLOW = "Wait for Follow-up Questions"
LOCK = "On the Lock Screen"


@pytest.mark.parametrize("with_schema, shown", [(True, "visible"), (False, "hidden")])
def test_listed_only_with_plinius_ai(program, gcc_world, no_ai_schemas, with_schema, shown):
    if not with_schema:
        gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(no_ai_schemas)
    r = gcc_world.run(program, [call("static_init")], params={} if with_schema else {"panel": "none"})
    assert r.visibility == {"ai": shown}


def models_page():
    return [settle(), click(type="AdwActionRow", text=ASSISTANT), settle()]


def model_row_subtitle(s):
    return s.one(type="AdwActionRow", text=ASSISTANT)["subtitle"]


def test_page_with_the_assistant_off_and_a_model(program, gcc_world, phone):
    phone.model()
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    groups = s.find(type="AdwPreferencesGroup")
    assert [g.get("subtitle") for g in groups] == [None, None, None, None]
    assert [g.get("text") for g in groups] == [None, "AI Models", "Conversation", "Online Sources"]
    # The assistant button first, the rows of the hub "ai"; then the tasks, each with its model
    def rows_of(group):
        return [n["text"] for n in group.walk() if n.get("type") in ("AdwActionRow", "AdwSwitchRow")]

    assert rows_of(groups[0]) == ["Hub Rows of ai"]
    assert rows_of(groups[1]) == [ASSISTANT, "Dictation", "Image Description", DATA]
    dictation = s.one(type="AdwActionRow", text="Dictation")
    assert dictation["subtitle"] == "Off"
    assert not s.has(type="AdwSwitchRow", text=ASSISTANT)
    assert model_row_subtitle(s) == "Off"
    # The settings' defaults
    assert switch(s, FOLLOW)["active"] is True
    assert switch(s, FOLLOW)["subtitle"].startswith("After a list of appointments the microphone stays open")
    assert switch(s, LOCK)["active"] is True
    assert combo(s, "Form of Address")["selected_text"] == "Automatic"
    assert combo(s, "Language")["selected_text"] == "Automatic"
    assert [i for i in combo(s, "Language")["items"]] == ["Automatic", "Deutsch", "English", "Français", "Español"]
    assert not phone.progs.calls("systemctl")
    assert not r.warnings()


def test_off_the_model_page_offers_no_model(program, gcc_world, phone):
    phone.model()
    r = gcc_world.run(program, [*models_page(), dump("models")])
    s = r.dump("models")
    sw = switch(s, ASSISTANT)
    assert sw["active"] is False and sw.get("sensitive", True) is True
    assert sw["subtitle"] == "Off: the button does what is set for it"
    # The switch only: no models, no Add
    assert not s.find(type="AdwPreferencesGroup", subtitle=MODELS)
    assert not s.has(type="GtkButton", tooltip="Add Language Model")
    assert [title for title, _ in s.rows()] == [ASSISTANT]
    assert not r.warnings()


def test_assistant_on_says_how_to_use_it(program, gcc_world, phone):
    phone.model(link=False)
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("page"), *models_page(), dump("models")])
    assert model_row_subtitle(r.dump("page")) == "assistant"
    s = r.dump("models")
    assert switch(s, ASSISTANT)["active"] is True
    assert switch(s, ASSISTANT)["subtitle"] == "Press the assistant button and speak"
    assert s.has(type="GtkButton", tooltip="Add Language Model")


def test_a_phone_without_an_assistant_button(program, gcc_world, phone):
    """The app is the way to it then; no word of a button, on or off"""
    phone.model()
    phone.without_button()
    r = gcc_world.run(program, [*models_page(), dump("off"),
                                set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(800), dump("on")])
    assert not switch(r.dump("off"), ASSISTANT).get("subtitle")
    assert switch(r.dump("on"), ASSISTANT)["subtitle"] == "Tap the microphone in the Assistant app and speak"
    assert not r.warnings()


def test_the_row_names_the_model(program, gcc_world, phone):
    phone.model()
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("page")])
    assert model_row_subtitle(r.dump("page")) == "Gemma 4 E2B"


def test_without_a_model_switching_on_waits_for_one(program, gcc_world, phone):
    phone.curl()
    r = gcc_world.run(program, [settle(), dump("main"), *models_page(), dump("off"),
                                set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(800), dump("on"),
                                *download(E2B), wait(1500), dump("done"), {"op": "back"}, settle(), dump("after")])
    assert model_row_subtitle(r.dump("main")) == "Off"
    sw = switch(r.dump("off"), ASSISTANT)
    assert sw["active"] is False and sw.get("sensitive", True) is True
    assert not r.dump("off").find(type="AdwPreferencesGroup", subtitle=MODELS)
    # On at once, no download asked for: the unit waits for the model (ConditionPathExists=); the models come
    assert not r.dump("on").has(type="AdwAlertDialog")
    assert switch(r.dump("on"), ASSISTANT)["active"] is True
    assert switch(r.dump("on"), ASSISTANT)["subtitle"] == "Waiting for a language model"
    assert [n["text"] for n in model_rows(r.dump("on"))][0] == E2B
    # The model downloaded and chosen: the assistant starts anew with it, ready at once
    m = BY_NAME[E2B]
    assert phone.chosen() == str(phone.models / m["file"])
    assert (phone.models / m["file"]).read_bytes() == fetched(m["url"])
    assert phone.progs.calls("systemctl") == [["--user", "enable", "--now", UNIT], ["--user", "restart", UNIT]]
    assert switch(r.dump("done"), ASSISTANT)["active"] is True
    assert switch(r.dump("done"), ASSISTANT)["subtitle"] == "Press the assistant button and speak"
    assert model_row_subtitle(r.dump("after")) == E2B
    assert not r.warnings()


def test_without_a_model_it_can_be_switched_off(program, gcc_world, phone):
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("main"), *models_page(), dump("on"),
                                set_active(False, type="AdwSwitchRow", text=ASSISTANT), wait(800), dump("after")])
    assert model_row_subtitle(r.dump("main")) == "Waiting for a language model"
    assert switch(r.dump("on"), ASSISTANT)["active"] is True
    assert switch(r.dump("on"), ASSISTANT)["subtitle"] == "Waiting for a language model"
    assert switch(r.dump("after"), ASSISTANT)["active"] is False
    # Off: the models go
    assert model_rows(r.dump("on")) and not r.dump("after").find(type="AdwPreferencesGroup", subtitle=MODELS)
    assert phone.progs.calls("systemctl") == [["--user", "disable", "--now", UNIT]]
    assert phone.chosen() is None


def test_a_dangling_link_is_no_model(program, gcc_world, phone):
    phone.model().unlink()
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("page")])
    assert model_row_subtitle(r.dump("page")) == "Waiting for a language model"


def test_switch_enables_and_disables_the_unit(program, gcc_world, phone):
    phone.model()
    r = gcc_world.run(program, [*models_page(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(800),
                                dump("on"), set_active(False, type="AdwSwitchRow", text=ASSISTANT), wait(800),
                                dump("off")])
    assert phone.progs.calls("systemctl") == [["--user", "enable", "--now", UNIT],
                                              ["--user", "disable", "--now", UNIT]]
    assert switch(r.dump("on"), ASSISTANT)["active"] is True
    assert switch(r.dump("on"), ASSISTANT)["subtitle"] == "Press the assistant button and speak"
    assert switch(r.dump("off"), ASSISTANT)["active"] is False and not phone.link.exists()
    assert not r.warnings()


def test_switch_waits_for_systemctl(program, gcc_world, phone):
    phone.model()
    phone.progs.rule("systemctl", ["--user", "enable", "--now", UNIT], first=True, sleep=1,
                     write={str(phone.link): ""})
    r = gcc_world.run(program, [*models_page(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(300),
                                dump("busy"), wait(1500), dump("done")])
    assert switch(r.dump("busy"), ASSISTANT).get("sensitive") is False
    assert switch(r.dump("done"), ASSISTANT).get("sensitive", True) is True


def test_switch_that_systemctl_refuses_goes_back(program, gcc_world, phone):
    phone.model()
    phone.progs.rule("systemctl", ["--user", "enable", "--now", UNIT], first=True, code=1)
    r = gcc_world.run(program, [*models_page(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(800),
                                dump("after")])
    assert switch(r.dump("after"), ASSISTANT)["active"] is False
    warnings = [m["message"] for m in r.warnings()]
    assert len(warnings) == 1 and warnings[0].startswith("systemctl failed: ")


def test_without_systemctl(program, gcc_world, phone):
    phone.model()
    (gcc_world.fake_bin.path / "systemctl").unlink()
    r = gcc_world.run(program, [*models_page(), set_active(True, type="AdwSwitchRow", text=ASSISTANT), wait(300),
                                dump("after")])
    assert switch(r.dump("after"), ASSISTANT)["active"] is False
    assert switch(r.dump("after"), ASSISTANT).get("sensitive", True) is True
    assert {m["message"].split(":")[0] for m in r.warnings()} == {"Cannot run systemctl"}


def test_conversation_rows_write_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), set_active(False, type="AdwSwitchRow", text=FOLLOW),
                                set_active(False, type="AdwSwitchRow", text=LOCK),
                                select(item="Formal", type="AdwComboRow", text="Form of Address"),
                                select(item="Español", type="AdwComboRow", text="Language"), settle(),
                                get("follow-up-listening"), get("lock-screen"), get("address"), get("language")])
    assert [r.value(k) for k in ("follow-up-listening", "lock-screen", "address", "language")] == [
        "false", "false", "'formal'", "'es'"]
    r = gcc_world.run(program, [settle(), select(item="Informal", type="AdwComboRow", text="Form of Address"),
                                select(item="Automatic", type="AdwComboRow", text="Language"), settle(),
                                get("address"), get("language")])
    assert (r.value("address"), r.value("language")) == ("'informal'", "'auto'")


def test_rows_follow_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), put("address", "'informal'"), put("language", "'de'"),
                                put("follow-up-listening", "false"), settle(), dump("changed")])
    s = r.dump("changed")
    assert combo(s, "Form of Address")["selected_text"] == "Informal"
    assert combo(s, "Language")["selected_text"] == "Deutsch"
    assert switch(s, FOLLOW)["active"] is False
    # Shown, not written back
    assert not phone.progs.calls("systemctl")


# --- Access to Your Data: a page with one switch per area of data-access ----------------------------------------
AREAS = [("contacts", "Contacts", "x-office-address-book-symbolic",
          "Numbers, addresses and birthdays; names for calls and messages"),
         ("calls", "Calls", "call-start-symbolic", "Calling, missed calls"),
         ("messages", "Messages", "chat-message-new-symbolic", "Unread SMS, reading them out, sending SMS"),
         ("email", "Email", "mail-unread-symbolic", "Reading and sending emails, notifications of mail apps"),
         ("calendar", "Calendar", "x-office-calendar-symbolic", "Reading, adding, moving and deleting appointments"),
         ("notifications", "Notifications", "preferences-system-notifications-symbolic",
          "What other apps report, for \u201cAnything new?\u201d"),
         ("media", "Music and Podcasts", "audio-x-generic-symbolic",
          "Library, stations, podcasts, YouTube and voice memos in Emilia; pausing and skipping always work"),
         ("files", "Files and Photos", "folder-pictures-symbolic", "Finding files and showing photos in your folders")]


def data_page():
    return [settle(), click(type="AdwActionRow", text=DATA), settle()]


def data_row_subtitle(s):
    return s.one(type="AdwActionRow", text=DATA)["subtitle"]


def test_no_data_area_is_on_by_default(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), dump("main"), *data_page(), dump("page")])
    main, s = r.dump("main"), r.dump("page")
    assert data_row_subtitle(main) == "Nothing allowed"
    # Chosen on the page, not beside its row
    assert not main.has(type="AdwSwitchRow", text="Contacts")
    (group,) = s.find(type="AdwPreferencesGroup")
    assert group["subtitle"] == "The assistant reads and uses only what is switched on here."
    rows = s.find(type="AdwSwitchRow")
    assert [row["text"] for row in rows] == [title for _, title, _, _ in AREAS]
    for row, (_, _, icon, subtitle) in zip(rows, AREAS):
        assert row["active"] is False and row["subtitle"] == subtitle
        assert [n["icon"] for n in row.walk() if n.get("type") == "GtkImage" and n.get("icon")] == [icon]
    assert not r.warnings()


def test_data_area_switches_write_the_list(program, gcc_world, phone):
    r = gcc_world.run(program, [*data_page(), set_active(True, type="AdwSwitchRow", text="Music and Podcasts"),
                                # In the order of the rows, not of the taps
                                set_active(True, type="AdwSwitchRow", text="Contacts"), settle(),
                                {**get("data-access"), "label": "two"}, {"op": "back"}, settle(), dump("row"),
                                *data_page(), set_active(False, type="AdwSwitchRow", text="Contacts"), settle(),
                                {**get("data-access"), "label": "one"}])
    assert (r.value("two"), r.value("one")) == ("['contacts', 'media']", "['media']")
    assert data_row_subtitle(r.dump("row")) == "Contacts, Music and Podcasts"
    r = gcc_world.run(program, [*data_page()] + [set_active(True, type="AdwSwitchRow", text=title)
                                                 for _, title, _, _ in AREAS] + [settle(), get("data-access")])
    assert r.value("data-access") == str([nick for nick, _, _, _ in AREAS])


def test_data_area_rows_follow_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), put("data-access", "['calendar', 'weather']"), settle(), dump("main"),
                                *data_page(), dump("changed"), get("data-access")])
    s = r.dump("changed")
    assert data_row_subtitle(r.dump("main")) == "Calendar"
    assert {title: switch(s, title)["active"] for _, title, _, _ in AREAS} == {
        title: nick == "calendar" for nick, title, _, _ in AREAS}
    # Shown, not written back: an area this panel does not know stays in the list
    assert r.value("data-access") == "['calendar', 'weather']"
    assert not r.warnings()


# --- reading out new SMS as they come (read-messages) ------------------------------------------------------------
READ = "Read Out New Messages"


def test_read_out_row_defaults_and_writes(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), put("data-access", "['messages']"), settle(), dump("page"),
                                select(item="Always", type="AdwComboRow", text=READ), settle(),
                                {**get("read-messages"), "label": "always"},
                                select(item="Off", type="AdwComboRow", text=READ), settle(),
                                {**get("read-messages"), "label": "off"}])
    row = combo(r.dump("page"), READ)
    assert row["items"] == ["Off", "Only with a Headset", "Always"]
    assert row["selected_text"] == "Only with a Headset" and row.get("sensitive", True) is True
    assert row["subtitle"] == "New SMS as they arrive, not during calls"
    assert (r.value("always"), r.value("off")) == ("'always'", "'off'")
    assert not r.warnings()


def test_read_out_row_needs_access_to_messages(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), dump("closed"), put("read-messages", "'always'"), *data_page(),
                                set_active(True, type="AdwSwitchRow", text="Messages"), settle(),
                                {"op": "back"}, settle(), dump("open")])
    closed, opened = combo(r.dump("closed"), READ), combo(r.dump("open"), READ)
    assert closed.get("sensitive") is False and closed["subtitle"] == "Needs access to messages"
    assert opened.get("sensitive", True) is True and opened["selected_text"] == "Always"
    assert opened["subtitle"] == "New SMS as they arrive, not during calls"


# --- Online Sources: services on the internet, off by default (online-sources) ---------------------------------
WEATHER = "Weather"


def test_online_sources_off_by_default(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), dump("page")])
    s = r.dump("page")
    assert s.one(type="AdwPreferencesGroup", text="Online Sources").get("subtitle") is None
    (row,) = s.within(type="AdwPreferencesGroup", text="Online Sources").find(type="AdwSwitchRow")
    assert row["text"] == WEATHER and row["active"] is False
    assert row["subtitle"] == "Open-Meteo, with the place you name or the phone's location rounded to about a kilometer"
    assert [n["icon"] for n in row.walk() if n.get("type") == "GtkImage" and n.get("icon")] == [
        "weather-few-clouds-symbolic"]
    assert not r.warnings()


def test_online_source_switch_writes_the_list(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=WEATHER), settle(),
                                {**get("online-sources"), "label": "on"},
                                set_active(False, type="AdwSwitchRow", text=WEATHER), settle(),
                                {**get("online-sources"), "label": "off"}])
    assert (r.value("on"), r.value("off")) == ("['weather']", "[]")


def test_online_source_rows_follow_the_settings(program, gcc_world, phone):
    r = gcc_world.run(program, [settle(), put("online-sources", "['weather', 'rates']"), settle(), dump("changed"),
                                get("online-sources")])
    assert switch(r.dump("changed"), WEATHER)["active"] is True
    # Shown, not written back: a source this panel does not know stays in the list
    assert r.value("online-sources") == "['weather', 'rates']"
    assert not r.warnings()




# --- The choice of the assistant's model: the catalog and files of one's own ------------------------------------------
def model_rows(s):
    """The models of the page shown: its last group"""
    assert s.has(type="GtkButton", tooltip="Add Language Model")
    group = s.find(type="AdwPreferencesGroup")[-1]
    return [n for n in group.walk() if n.matches(type="AdwActionRow")]


def row(s, name):
    return s.one(type="AdwActionRow", text=name)


def checked(s, name):
    return [n.get("active", False) for n in row(s, name).walk() if n.get("type") == "GtkCheckButton"]


def buttons(s, name):
    return [n["tooltip"] for n in row(s, name).walk() if n.get("type") == "GtkButton" and n.get("tooltip")]


MODELS = ("The assistant thinks with the model chosen here. The models are downloaded from Hugging Face and "
          "then work on the phone only.")
TOO_BIG = "Needs more memory than this phone has"


def subtitle(s, name):
    return row(s, name).get("subtitle") or ""


def download_button(s, name):
    return next(n for n in row(s, name).walk() if n.get("tooltip") == "Download")


def suffix_types(s, name):
    """What the row has on its right: its last widget of its own (choice or download)"""
    return [n["type"] for n in row(s, name).walk() if n.get("type") in ("GtkCheckButton", "GtkButton")]


@pytest.mark.parametrize("kib, order", [
    # Qwen3.5 4B is compiled too big for any phone's memory: last, not to download
    (11680728, [E2B, E4B, NEMO, Q9B, Q2B, Q4B]),
    (15751496, [E2B, NEMO, E4B, Q9B, Q2B, Q4B]),
    (7600000, [E2B, Q2B, E4B, NEMO, Q9B, Q4B]),
    # MemTotal unknown: as a phone of 12 GB, every model counts as fitting
    (None, [E2B, E4B, Q4B, NEMO, Q9B, Q2B]),
])
def test_model_page_offers_the_catalog_in_the_order_of_the_phone(program, gcc_world, phone, kib, order):
    phone.memory(kib)
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), dump("models")])
    s = r.dump("models")
    assert s.one(type="AdwNavigationPage")["text"] == ASSISTANT
    assert [n["text"] for n in model_rows(s)] == order
    for name in order:
        # The names only: the default marked, and why one cannot be downloaded
        fits = name != Q4B or kib is None
        assert subtitle(s, name) == ("Default" if name == E2B else "" if fits else TOO_BIG), name
        # On the right the download, the same column for all; nothing to choose yet
        assert buttons(s, name) == ["Download"] and checked(s, name) == []
        assert (download_button(s, name).get("sensitive", True) is True) == fits
    assert not r.warnings()


def test_model_page_with_models_chosen_and_of_ones_own(program, gcc_world, phone):
    phone.model()                      # Gemma 4 E2B, linked from outside the folder
    phone.own("my-model.gguf", 2 * GB)
    phone.own(BY_NAME[Q2B]["file"])    # Qwen3.5 2B, there
    phone.own("notes.txt")
    phone.own(".hidden.gguf")
    phone.own("half.gguf.part")
    os.symlink("/nonexistent.gguf", phone.models / "gone.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), dump("models")])
    s = r.dump("models")
    assert [n["text"] for n in model_rows(s)] == [E2B, E4B, NEMO, Q9B, Q2B, Q4B, "my-model"]
    # Chosen on the right, in the column of the downloads; no button to remove in the rows
    assert checked(s, E2B) == [True] and buttons(s, E2B) == []
    assert subtitle(s, E2B) == "Default" and subtitle(s, Q2B) == subtitle(s, "my-model") == ""
    assert checked(s, Q2B) == [False] and buttons(s, Q2B) == []
    assert checked(s, "my-model") == [False] and suffix_types(s, "my-model") == ["GtkCheckButton"]
    assert suffix_types(s, E4B) == ["GtkButton"]
    assert not r.warnings()


def test_a_model_file_in_place_of_the_link(program, gcc_world, phone):
    phone.model(link=False)
    phone.own("my-model.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), dump("models"),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                settle(), dump("chosen")])
    assert [n["text"] for n in model_rows(r.dump("models"))][-2:] == ["my-model", "assistant"]
    assert checked(r.dump("models"), "assistant") == [True]
    # Kept, not overwritten by the link
    assert (phone.models / "assistant-own.gguf").stat().st_size == 3 * GB + 349516256
    assert phone.chosen() == str(phone.models / "my-model.gguf")
    assert [n["text"] for n in model_rows(r.dump("chosen"))][-2:] == ["assistant-own", "my-model"]
    assert not r.warnings()


def test_a_model_file_in_place_of_the_link_that_cannot_be_kept(program, gcc_world, phone):
    phone.model(link=False)
    phone.own("my-model.gguf")
    phone.own("assistant-own.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                settle(), dump("after")])
    assert phone.chosen() is None and checked(r.dump("after"), "assistant") == [True]
    assert [m["message"] for m in r.warnings()] == [f"Cannot keep the model file {phone.models}/assistant.gguf"]


def test_choosing_a_model_links_it_and_restarts_the_assistant(program, gcc_world, phone):
    phone.model()
    phone.own(BY_NAME[Q2B]["file"])
    phone.enabled()
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": Q2B}), wait(500),
                                dump("chosen"), {"op": "back"}, settle(), dump("main")])
    assert phone.chosen() == str(phone.models / BY_NAME[Q2B]["file"])
    # It starts anew and its model server with it (PartOf=)
    assert phone.progs.calls("systemctl") == [["--user", "restart", UNIT]]
    s = r.dump("chosen")
    assert checked(s, Q2B) == [True] and checked(s, E2B) == []
    # Gemma lies outside the folder: chosen no longer, it is not listed as installed
    assert buttons(s, E2B) == ["Download"] and buttons(s, Q2B) == []
    assert model_row_subtitle(r.dump("main")) == Q2B
    assert not r.warnings()


def test_a_model_that_cannot_be_linked(program, gcc_world, phone):
    phone.own("my-model.gguf")
    phone.enabled()
    phone.models.chmod(0o555)
    try:
        r = gcc_world.run(program, [*models_page(),
                                    click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                    settle()])
    finally:
        phone.models.chmod(0o755)
    assert phone.chosen() is None
    assert [m["message"].split(":")[0] for m in r.warnings()] == [
        f"Cannot link {phone.models}/assistant.gguf to {phone.models}/my-model.gguf"]
    assert not phone.progs.calls("systemctl")


def test_without_systemctl_the_model_is_chosen_all_the_same(program, gcc_world, phone):
    phone.own("my-model.gguf")
    phone.enabled()
    (gcc_world.fake_bin.path / "systemctl").unlink()
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                settle()])
    assert phone.chosen() == str(phone.models / "my-model.gguf")
    assert {m["message"].split(":")[0] for m in r.warnings()} == {"Cannot run systemctl"}


def test_an_assistant_that_does_not_restart(program, gcc_world, phone):
    phone.own("my-model.gguf")
    phone.enabled()
    phone.progs.rule("systemctl", ["--user", "restart", UNIT], code=1)
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "my-model"}),
                                wait(800)])
    assert phone.chosen() == str(phone.models / "my-model.gguf")
    assert [m["message"].split(":")[0] for m in r.warnings()] == ["Cannot restart the language model"]


# --- What we know of a model: a tap on its row -----------------------------------------------------------------------
def facts(name, label="facts"):
    return [click(type="AdwActionRow", text=name), wait_for(type="AdwAlertDialog"), dump(label)]


def fact_rows(s):
    alert = s.within(type="AdwAlertDialog")
    return [(n["text"], n.get("subtitle")) for n in alert.find(type="AdwActionRow")]


def responses(s):
    alert = s.within(type="AdwAlertDialog")
    return [(n["text"], n.get("sensitive", True)) for n in alert.find(type="GtkButton") if n.get("text")]


TESTED = [("Understood", "111 of 116 requests in nine languages"), ("Language Recognized", "103 of 116 requests"),
          ("Details Right", "69 of 76 names, numbers, times and texts")]


@pytest.mark.parametrize("processor, speed", [
    ("Qualcomm Snapdragon 8s Gen 3 (1× Cortex-X4, 4× Cortex-A720, 3× Cortex-A520)",
     [("Speed on This Phone", "0.5 s to understand a request\nReads 233 and writes 21 tokens a second")]),
    ("MediaTek Dimensity 7300 (4× Cortex-A78, 4× Cortex-A55)",
     [("Speed on This Phone", "Reads 165 and writes 10 tokens a second")]),
    ("Some Other Chip", []),
    (None, []),
])
def test_a_tap_on_a_model_shows_what_we_know(program, gcc_world, phone, processor, speed):
    if processor:
        phone.processor(processor)
    phone.enabled()
    phone.curl()
    r = gcc_world.run(program, [*models_page(), *facts(E2B), click(type="GtkButton", text="Download"),
                                wait_for(type="AdwAlertDialog", text="Download Language Model?"), dump("asked")])
    s = r.dump("facts")
    alert = s.one(type="AdwAlertDialog")
    assert alert["text"] == E2B and alert["subtitle"] == "Default"
    assert fact_rows(s) == [*TESTED, *speed, ("Memory", "2.7\xa0GB while the assistant is on"),
                            ("Download", "1.0\xa0kB from Hugging Face"), ("License", "Apache-2.0")]
    assert responses(s) == [("Close", True), ("Download", True)]
    # Download asks first, as the button of the row does
    assert r.dump("asked").one(type="AdwAlertDialog")["subtitle"].startswith("Gemma 4 E2B is downloaded")
    assert not r.warnings()


def test_the_facts_of_a_model_installed_and_chosen(program, gcc_world, phone):
    phone.own(BY_NAME[E4B]["file"])
    phone.own(BY_NAME[Q2B]["file"])
    phone.enabled()
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": E4B}), settle(),
                                *facts(E4B), click(type="GtkButton", text="Close"), settle(), *facts(Q2B, "q2b")])
    s = r.dump("facts")
    # Chosen: nothing to remove; Qwen3.5 2B, not chosen: Remove
    assert fact_rows(s)[:3] == [("Understood", "112 of 116 requests in nine languages"),
                                ("Language Recognized", "107 of 116 requests"),
                                ("Details Right", "72 of 76 names, numbers, times and texts")]
    assert fact_rows(s)[3:] == [("Memory", "2.7\xa0GB while the assistant is on"), ("Size", "1.0\xa0kB"),
                                ("License", "Apache-2.0")]
    assert responses(s) == [("Close", True)]
    q2b = r.dump("q2b")
    assert fact_rows(q2b) == [("Understood", "103 of 116 requests in nine languages"),
                              ("Language Recognized", "106 of 116 requests"),
                              ("Details Right", "63 of 76 names, numbers, times and texts"),
                              ("Memory", "2.7\xa0GB while the assistant is on"), ("Size", "1.0\xa0kB"),
                              ("License", "Apache-2.0")]
    assert responses(q2b) == [("Close", True), ("Remove", True)]
    assert not r.warnings()


def test_the_facts_of_a_model_that_does_not_fit(program, gcc_world, phone):
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), *facts(Q4B)])
    s = r.dump("facts")
    assert s.one(type="AdwAlertDialog")["subtitle"] == TOO_BIG
    assert responses(s) == [("Close", True), ("Download", False)]


# --- Which files are offered, and the list that follows the folders ---------------------------------------------------
def header(*fields, cut=None):
    """A GGUF header (version 3) with these (key, value): a text, a number (uint32), a list of numbers or texts"""
    def text(t):
        return struct.pack("<Q", len(t.encode())) + t.encode()

    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(fields))
    for key, value in fields:
        out += text(key)
        if isinstance(value, str):
            out += struct.pack("<I", 8) + text(value)
        elif isinstance(value, int):
            out += struct.pack("<II", 4, value)
        elif value and isinstance(value[0], str):
            out += struct.pack("<IIQ", 9, 8, len(value)) + b"".join(text(v) for v in value)
        else:
            out += struct.pack("<IIQ", 9, 4, len(value)) + b"".join(struct.pack("<I", v) for v in value)
    return out[:cut]


ARCH, KIND = ("general.architecture", "lfm3"), ("general.type", "model")
WRITES = {
    "plain": header(ARCH, KIND, ("lfm3.block_count", 24), ("lfm3.sizes", [1, 2, 3]), ("tokenizer.ggml.tokens", ["a", "b"])),
    "says-nothing": header(("lfm3.block_count", 24)),
    "cut-in-a-text": header(ARCH, KIND, cut=40),
    "cut-in-a-key": header(ARCH, KIND, cut=30),
    "cut-in-the-counts": header(ARCH, cut=12),
    "long-array": header(ARCH, ("lfm3.sizes", [7] * 70000), ("lfm3.decision.type", "past what is read")),
}
WRITES_NOT = {
    "picture-part": header(("general.architecture", "clip"), ("general.type", "mmproj")),
    "old-picture-part": header(("general.architecture", "clip")),
    "adapter": header(ARCH, ("general.type", "adapter")),
    "decision": header(ARCH, KIND, ("lfm3.block_count", 24), ("lfm3.sizes", [1, 2]), ("lfm3.decision.type", "lfm3-d1")),
}


def test_only_models_that_write_text_are_offered(program, gcc_world, phone):
    for name, data in {**WRITES, **WRITES_NOT}.items():
        phone.own(f"{name}.gguf").write_bytes(data)
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), dump("models")])
    assert sorted(n["text"] for n in model_rows(r.dump("models"))[len(CATALOG):]) == sorted(WRITES)
    assert not r.warnings()


def hub_model(world, name, data=b"GGUF", revision="0" * 40):
    """A model as llama.cpp keeps its downloads: a link in the revision's folder into the blobs"""
    repo = world.home / ".cache/huggingface/hub" / f"models--someone--{name}"
    blob = repo / "blobs" / hashlib.sha256(data + name.encode()).hexdigest()
    link = repo / "snapshots" / revision / f"{name}.gguf"
    blob.parent.mkdir(parents=True, exist_ok=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(data)
    link.symlink_to(os.path.relpath(blob, link.parent))
    return link


def test_models_llama_cpp_downloaded_are_offered(program, gcc_world, phone):
    link = hub_model(gcc_world, "from-the-hub")
    hub_model(gcc_world, "from-the-hub", revision="1" * 40)  # a second revision with the same file: once
    hub_model(gcc_world, "eyes", WRITES_NOT["picture-part"])
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), dump("models"),
                                click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": "from-the-hub"}),
                                settle(), dump("chosen"), click(type="GtkCheckButton", within={
                                    "type": "AdwActionRow", "text": "from-the-hub"}), *facts("from-the-hub")])
    assert [n["text"] for n in model_rows(r.dump("models"))[len(CATALOG):]] == ["from-the-hub"]
    assert os.path.realpath(phone.chosen()) == os.path.realpath(link)
    assert [n["text"] for n in model_rows(r.dump("chosen"))[len(CATALOG):]] == ["from-the-hub"]
    assert checked(r.dump("chosen"), "from-the-hub") == [True]
    assert not r.warnings()


def test_what_llama_cpp_downloaded_is_not_removed_here(program, gcc_world, phone):
    hub_model(gcc_world, "from-the-hub")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), *facts("from-the-hub")])
    assert responses(r.dump("facts")) == [("Close", True)]


def write(path):
    return {"op": "write_file", "path": str(path), "text": "GGUF"}


def remove(path):
    return {"op": "remove_file", "path": str(path)}


def test_the_list_follows_the_folders(program, gcc_world, phone):
    phone.own("goes.gguf")
    phone.enabled()
    hub = gcc_world.home / ".cache/huggingface/hub"
    hub.mkdir(parents=True)
    files = hub / "models--someone--new/snapshots/1"
    r = gcc_world.run(program, [
        *models_page(), dump("before"),
        remove(phone.models / "goes.gguf"), write(phone.models / "comes.gguf"), wait(1200), dump("models"),
        {"op": "make_folder", "path": str(files)}, write(files / "hub.gguf"), wait(1200), dump("hub"),
        remove(files / "hub.gguf"), wait(1200), dump("after")])

    def own(label):
        return [n["text"] for n in model_rows(r.dump(label))[len(CATALOG):]]

    assert [own(x) for x in ("before", "models", "hub", "after")] == [["goes"], ["comes"], ["comes", "hub"], ["comes"]]
    assert not r.warnings()


@pytest.mark.parametrize("default_there", [True, False])
def test_a_chosen_model_that_goes_leaves_the_default(program, gcc_world, phone, default_there):
    mine = phone.own("my-model.gguf")
    if default_there:
        phone.own(BY_NAME[E2B]["file"])
    os.symlink(mine, phone.models / "assistant.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), dump("before"), remove(mine), wait(1200), dump("after"),
                                {"op": "back"}, settle(), dump("main")])
    assert checked(r.dump("before"), "my-model") == [True]
    assert not r.dump("after").has(type="AdwActionRow", text="my-model")
    if default_there:
        assert phone.chosen() == str(phone.models / BY_NAME[E2B]["file"])
        assert checked(r.dump("after"), E2B) == [True] and model_row_subtitle(r.dump("main")) == E2B
        assert phone.progs.calls("systemctl") == [["--user", "restart", UNIT]]
    else:
        assert phone.chosen() == str(mine) and not phone.progs.calls("systemctl")
        assert model_row_subtitle(r.dump("main")) == "Waiting for a language model"


def test_a_model_gone_before_the_panel_opens_leaves_the_default(program, gcc_world, phone):
    phone.own(BY_NAME[E2B]["file"])
    os.symlink(phone.models / "gone.gguf", phone.models / "assistant.gguf")
    r = gcc_world.run(program, [settle(), dump("main")])
    assert phone.chosen() == str(phone.models / BY_NAME[E2B]["file"])
    assert model_row_subtitle(r.dump("main")) == "Off" and not phone.progs.calls("systemctl")


# --- Dictation: a model of its own for spoken corrections ---------------------------------------------------------------
DICTATION, SAME = "Dictation", "Same as Voice Assistant"
CORRECTIONS = "Apply Spoken Corrections"
STOPPED = ["--user", "stop", "plinius-ai-dictation.service"]


def dictate(key, value=None):
    step = {"op": "gsettings_get" if value is None else "gsettings_set", "schema": "org.plinius.dictate", "key": key}
    return {**step, "label": key} if value is None else {**step, "value": value}


def dictation_page(*settings):
    return [settle(), *(dictate(k, "true") for k in settings), click(type="AdwActionRow", text=DICTATION), settle()]


def dictation_link(phone):
    link = phone.models / "dictation.gguf"
    return os.readlink(link) if link.is_symlink() else None


def choose(name):
    return [click(type="GtkCheckButton", within={"type": "AdwActionRow", "text": name}), settle()]


def test_dictation_offers_every_model(program, gcc_world, phone):
    phone.own(BY_NAME[E2B]["file"])
    phone.own("my-model.gguf")
    hub_model(gcc_world, "from-the-hub")
    os.symlink(phone.models / BY_NAME[E2B]["file"], phone.models / "assistant.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*dictation_page("enabled", "apply-corrections"), dump("dictation"), {"op": "back"},
                                settle(), dump("main"), *models_page(), dump("assistant")])
    s = r.dump("dictation")
    assert s.one(type="AdwNavigationPage")["text"] == DICTATION
    # First the assistant's model, whatever it is: the default here; then the same as on the assistant's page
    assert [n["text"] for n in model_rows(s)] == [SAME] + [n["text"] for n in model_rows(r.dump("assistant"))]
    assert checked(s, SAME) == [True] and subtitle(s, SAME) == "Default"
    assert checked(s, E2B) == [False] and subtitle(s, E2B) == ""
    assert switch(s, CORRECTIONS)["active"] is True
    assert r.dump("main").one(type="AdwActionRow", text=DICTATION)["subtitle"] == SAME
    assert not r.warnings()


def test_choosing_a_model_for_dictation_and_back(program, gcc_world, phone):
    mine = phone.own("my-model.gguf")
    phone.own(BY_NAME[E2B]["file"])
    os.symlink(phone.models / BY_NAME[E2B]["file"], phone.models / "assistant.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*dictation_page("enabled", "apply-corrections"), *choose("my-model"), dump("own"),
                                {"op": "back"}, settle(), dump("main")])
    assert dictation_link(phone) == str(mine)
    # The assistant's stays, and it is not restarted; dictation's server reads the new model the next time
    assert phone.chosen() == str(phone.models / BY_NAME[E2B]["file"])
    assert phone.progs.calls("systemctl") == [STOPPED]
    assert checked(r.dump("own"), "my-model") == [True] and checked(r.dump("own"), SAME) == [False]
    assert r.dump("main").one(type="AdwActionRow", text=DICTATION)["subtitle"] == "my-model"
    assert model_row_subtitle(r.dump("main")) == E2B
    # A tap on the row chooses, there are no facts to show
    r = gcc_world.run(program, [*dictation_page(), click(type="AdwActionRow", text=SAME), settle(), dump("same")])
    assert dictation_link(phone) is None and checked(r.dump("same"), SAME) == [True]
    assert phone.progs.calls("systemctl") == [STOPPED, STOPPED]
    assert not r.warnings()


def test_dictation_with_a_model_of_its_own_needs_no_assistant(program, gcc_world, phone):
    phone.own("my-model.gguf")
    r = gcc_world.run(program, [
        *dictation_page(), dump("no-key"), dictate("enabled", "true"), settle(), dump("no-model"),
        *choose("my-model"), dump("ready"), set_active(True, type="AdwSwitchRow", text=CORRECTIONS), settle(),
        dictate("apply-corrections"), {"op": "back"}, settle(), dump("main")])
    row = switch(r.dump("no-key"), CORRECTIONS)
    assert row.get("sensitive") is False
    assert row["subtitle"] == "Needs the microphone key: switch it on under Keyboard"
    row = switch(r.dump("no-model"), CORRECTIONS)
    assert row.get("sensitive") is False
    assert row["subtitle"] == "Needs the voice assistant, or another model chosen below"
    # The models can be chosen all the same: that is what helps
    assert "my-model" in [n["text"] for n in model_rows(r.dump("no-model"))]
    row = switch(r.dump("ready"), CORRECTIONS)
    assert row.get("sensitive") is None and row["subtitle"] == "“Two cucumbers, no, two peppers” becomes “two peppers”"
    assert r.value("apply-corrections") == "true"
    assert r.dump("main").one(type="AdwActionRow", text=DICTATION)["subtitle"] == "my-model"
    assert model_row_subtitle(r.dump("main")) == "Off"


def test_a_download_on_the_dictation_page_is_chosen_for_dictation(program, gcc_world, phone):
    phone.enabled()
    phone.curl()
    m = BY_NAME[E4B]
    r = gcc_world.run(program, [*dictation_page(), *download(E4B), wait(1500), dump("done")])
    assert dictation_link(phone) == str(phone.models / m["file"]) and phone.chosen() is None
    assert checked(r.dump("done"), E4B) == [True]
    assert not r.warnings()


def test_a_download_shows_on_both_pages(program, gcc_world, phone):
    phone.enabled()
    phone.curl("hang", amount=10)
    r = gcc_world.run(program, [*dictation_page(), *download(E4B), wait(700), dump("dictation"), {"op": "back"},
                                *models_page(), dump("assistant"), click(type="GtkButton", text="Cancel"), settle(),
                                dump("stopped")])
    for page in ("dictation", "assistant"):
        assert r.dump(page).one(type="AdwActionRow", contains="Step 1 of 2")["subtitle"].startswith("10 bytes")
    assert not r.dump("stopped").find(type="AdwActionRow", contains="Step")
    assert dictation_link(phone) is None


def test_adding_a_file_on_the_dictation_page(program, gcc_world, phone):
    src = gguf(gcc_world.home / "Downloads/small.gguf")
    r = gcc_world.run(program, [*dictation_page(), *add(gcc_world, src), dump("added")])
    assert dictation_link(phone) == str(phone.models / "small.gguf") and phone.chosen() is None
    assert checked(r.dump("added"), "small") == [True]


def test_a_model_in_use_for_either_task_is_not_removed(program, gcc_world, phone):
    mine = phone.own("my-model.gguf")
    os.symlink(mine, phone.models / "dictation.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), *facts("my-model")])
    assert responses(r.dump("facts")) == [("Close", True)]
    r = gcc_world.run(program, [*dictation_page(), *facts("my-model")])
    assert dict(fact_rows(r.dump("facts")))["Memory"].endswith(" while you dictate")


def test_dictations_model_gone_leaves_the_assistants(program, gcc_world, phone):
    mine = phone.own("my-model.gguf")
    os.symlink(mine, phone.models / "dictation.gguf")
    r = gcc_world.run(program, [*dictation_page(), remove(mine), wait(1200), dump("after")])
    assert dictation_link(phone) is None and checked(r.dump("after"), SAME) == [True]
    assert phone.chosen() is None


def test_no_dictation_without_spoken_corrections(program, gcc_world, phone, gcc_session, tmp_path):
    schemas = schemas_without(gcc_session, tmp_path / "schemas", "org.plinius.dictate")
    gcc_world.extra_env["GSETTINGS_SCHEMA_DIR"] = str(schemas)
    phone.own("my-model.gguf")
    phone.enabled()
    r = gcc_world.run(program, [settle(), dump("main"), *models_page(), dump("models")])
    assert not r.dump("main").has(type="AdwActionRow", text=DICTATION)
    assert "my-model" in [n["text"] for n in model_rows(r.dump("models"))]
    assert not r.warnings()


# --- Image Description: models of two files ------------------------------------------------------------------------
IMAGE = "Image Description"
IMAGE_STOPPED = ["--user", "stop", IMAGE_UNIT]


def image_page():
    return [settle(), click(type="AdwActionRow", text=IMAGE), settle()]


def image_files(phone, name):
    return [phone.models / f["file"] for f in IMAGE_BY_NAME[name]["files"]]


def image_links(phone):
    """Where the task's two links lead, None for one that is not there"""
    return [os.readlink(link) if (link := phone.models / n).is_symlink() else None
            for n in ("image.gguf", "image-mmproj.gguf")]


def have_image(phone, name, choose=False):
    files = image_files(phone, name)
    for f in files:
        phone.own(f.name)
    if choose:
        for f, link in zip(files, ("image.gguf", "image-mmproj.gguf"), strict=True):
            os.symlink(f, phone.models / link)
    return [str(f) for f in files]


def test_image_description_offers_the_models_that_see(program, gcc_world, phone):
    phone.own("my-model.gguf")  # writes only
    r = gcc_world.run(program, [settle(), dump("main"), *image_page(), dump("models"), *facts(E2B)])
    main, s = r.dump("main"), r.dump("models")
    tasks = [n["text"] for n in main.find(type="AdwActionRow") if n["text"] in (ASSISTANT, DICTATION, IMAGE, DATA)]
    assert tasks == [ASSISTANT, DICTATION, IMAGE, DATA]
    assert main.one(type="AdwActionRow", text=IMAGE)["subtitle"] == "Off"
    assert s.one(type="AdwNavigationPage")["text"] == IMAGE and not s.has(type="AdwSwitchRow")
    assert [(n["text"], n.get("subtitle") or "") for n in model_rows(s)] == [(E2B, "Default"), (LFM3, ""), (LFM25, "")]
    assert all(buttons(s, m) == ["Download"] for m in (E2B, LFM3, LFM25))
    # What was measured writing text says nothing here
    assert fact_rows(r.dump("facts")) == [("Memory", "1.3\xa0GB while you ask about a picture"),
                                          ("Download", "2.0\xa0kB from Hugging Face"), ("License", "Apache-2.0")]
    assert not r.warnings()


def test_no_image_description_without_its_server(program, gcc_world, phone):
    phone.image_unit.unlink()
    have_image(phone, LFM3, choose=True)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert not r.dump("main").has(type="AdwActionRow", text=IMAGE) and not r.warnings()


def test_downloading_both_files_of_a_model(program, gcc_world, phone):
    phone.curl()
    r = gcc_world.run(program, [*image_page(), *download(LFM3), wait(2000), dump("done"), {"op": "back"}, settle(),
                                dump("main")])
    assert "(2.0\xa0kB)" in r.dump("asked").one(type="AdwAlertDialog")["subtitle"]
    files = image_files(phone, LFM3)
    assert image_links(phone) == [str(f) for f in files]
    assert [f.read_bytes() for f in files] == [fetched(f["url"]) for f in IMAGE_BY_NAME[LFM3]["files"]]
    assert not list(phone.models.glob("*.part"))
    # The server reads the new model with the next question; the assistant is left alone
    assert phone.progs.calls("systemctl") == [IMAGE_STOPPED] and phone.chosen() is None
    assert checked(r.dump("done"), LFM3) == [True]
    assert r.dump("main").one(type="AdwActionRow", text=IMAGE)["subtitle"] == LFM3
    assert not r.warnings()


def test_the_assistants_model_needs_only_the_part_that_reads_pictures(program, gcc_world, phone):
    model, image = image_files(phone, E2B)
    phone.own(model.name)
    os.symlink(model, phone.models / "assistant.gguf")
    phone.curl("hang", amount=100)
    r = gcc_world.run(program, [*image_page(), *facts(E2B), click(type="GtkButton", text="Close"), settle(),
                                *download(E2B), wait(700), dump("going")])
    assert ("Download", "1.0\xa0kB from Hugging Face") in fact_rows(r.dump("facts"))
    assert r.dump("facts").one(type="AdwAlertDialog")["subtitle"].endswith("1.0\xa0kB of 2.0\xa0kB downloaded")
    going = r.dump("going").one(type="AdwActionRow", contains="Step")
    assert going["text"] == f"Step 1 of 2: Downloading {E2B}"
    phone.curl()
    r = gcc_world.run(program, [*image_page(), *download(E2B), wait(1500), dump("done")])
    assert image_links(phone) == [str(model), str(image)] and phone.chosen() == str(model)
    assert checked(r.dump("done"), E2B) == [True] and not r.warnings()


def test_the_steps_of_two_files(program, gcc_world, phone):
    phone.curl("hang", amount=100)
    step = {"type": "AdwActionRow", "contains": "Step"}
    r = gcc_world.run(program, [*image_page(), *download(LFM3), wait(700), dump("first"),
                                click(type="GtkButton", text="Cancel"), settle(), dump("stopped")])
    assert r.dump("first").one(**step)["text"] == f"Step 1 of 4: Downloading {LFM3}"
    assert subtitle(r.dump("stopped"), LFM3) == "100 bytes of 2.0\xa0kB downloaded"
    phone.own(image_files(phone, LFM3)[0].name)
    phone.curl("hang", amount=300)
    r = gcc_world.run(program, [*image_page(), *download(LFM3), wait(700), dump("second")])
    assert r.dump("second").one(**step)["text"] == f"Step 1 of 2: Downloading {LFM3}"
    assert image_links(phone) == [None, None]


def test_a_second_file_that_is_not_the_one(program, gcc_world, phone):
    phone.curl()
    r = gcc_world.run(program, [*image_page(), *download(LFM25), wait_for(type="AdwAlertDialog",
                                                                         text="Language Model Not Installed"),
                                click(type="GtkButton", text="Close"), settle(), dump("after")])
    model, image = image_files(phone, LFM25)
    # The first file is right and stays: only the other is missing the next time
    assert model.exists() and not image.exists() and image_links(phone) == [None, None]
    assert subtitle(r.dump("after"), LFM25) == "1.0\xa0kB of 2.0\xa0kB downloaded"
    assert [m["message"].split(" ", 1)[1] for m in r.warnings()] == ["is not the file it should be"]


def test_choosing_another_model_for_pictures(program, gcc_world, phone):
    have_image(phone, LFM3, choose=True)
    other = have_image(phone, LFM25)
    r = gcc_world.run(program, [*image_page(), dump("before"), *choose(LFM25), dump("after")])
    assert checked(r.dump("before"), LFM3) == [True]
    assert image_links(phone) == other and phone.progs.calls("systemctl") == [IMAGE_STOPPED]
    assert checked(r.dump("after"), LFM25) == [True] and checked(r.dump("after"), LFM3) == [False]
    assert not r.warnings()


def test_removing_both_files(program, gcc_world, phone):
    files = have_image(phone, LFM3)
    r = gcc_world.run(program, [*image_page(), *facts(LFM3), click(type="GtkButton", text="Remove"),
                                wait_for(type="AdwAlertDialog", text="Remove Language Model?"), dump("ask"),
                                click(type="GtkButton", text="Remove"), settle(), dump("after")])
    assert "frees 2.0\xa0kB" in r.dump("ask").one(type="AdwAlertDialog")["subtitle"]
    assert not any(os.path.exists(f) for f in files) and buttons(r.dump("after"), LFM3) == ["Download"]
    assert not r.warnings()


@pytest.mark.parametrize("page", [image_page, models_page])
def test_removing_leaves_what_another_task_uses(program, gcc_world, phone, page):
    """Gemma on the image page while the assistant uses it: only the part that reads pictures goes. On the
    assistant's page while pictures use it: nothing to remove."""
    model, image = have_image(phone, E2B, choose=page is models_page)
    phone.enabled()
    if page is image_page:
        os.symlink(model, phone.models / "assistant.gguf")
    r = gcc_world.run(program, [*page(), *facts(E2B)])
    if page is models_page:
        assert responses(r.dump("facts")) == [("Close", True)]
        return
    r = gcc_world.run(program, [*page(), *facts(E2B), click(type="GtkButton", text="Remove"),
                                wait_for(type="AdwAlertDialog", text="Remove Language Model?"), dump("ask"),
                                click(type="GtkButton", text="Remove"), settle()])
    assert "frees 1.0\xa0kB" in r.dump("ask").one(type="AdwAlertDialog")["subtitle"]
    assert os.path.exists(model) and not os.path.exists(image) and phone.chosen() == model


def test_removing_on_the_assistants_page_takes_the_part_for_pictures_along(program, gcc_world, phone):
    """Else a gigabyte would stay that no page can remove"""
    gemma = have_image(phone, E2B)
    mine = [phone.own("mine.gguf"), phone.own("mmproj-mine.gguf")]
    mine[1].write_bytes(WRITES_NOT["picture-part"])
    phone.enabled()
    for name in (E2B, "mine"):
        gcc_world.run(program, [*models_page(), *facts(name), click(type="GtkButton", text="Remove"),
                                wait_for(type="AdwAlertDialog", text="Remove Language Model?"),
                                click(type="GtkButton", text="Remove"), settle()])
    assert not any(os.path.exists(f) for f in (*gemma, *mine))


def test_models_of_ones_own_that_see(program, gcc_world, phone):
    see = WRITES_NOT["picture-part"]
    for name in ("mine", "blind"):
        phone.own(f"{name}.gguf")
    phone.own("mmproj-mine.gguf").write_bytes(see)
    # llama.cpp's own downloads: the part lies beside the model under any name, two of them say nothing
    one = hub_model(gcc_world, "one-eye")
    hub_model(gcc_world, "two-eyes")
    for repo, names in (("one-eye", ["mmproj-f16"]), ("two-eyes", ["mmproj-f16", "mmproj-q8"])):
        folder = gcc_world.home / f".cache/huggingface/hub/models--someone--{repo}/snapshots" / ("0" * 40)
        for n in names:
            (folder / f"{n}.gguf").write_bytes(see)
    r = gcc_world.run(program, [*image_page(), dump("models"), *choose("one-eye"), dump("hub"), *choose("mine"),
                                dump("mine")])
    assert [n["text"] for n in model_rows(r.dump("models"))[len(IMAGES):]] == ["mine", "one-eye"]
    assert checked(r.dump("hub"), "one-eye") == [True] and one.exists()
    assert image_links(phone) == [str(phone.models / "mine.gguf"), str(phone.models / "mmproj-mine.gguf")]
    assert checked(r.dump("mine"), "mine") == [True] and not r.warnings()


def test_a_model_for_pictures_chosen_where_it_lies(program, gcc_world, phone):
    """Links set by hand, out of the folder: a catalog model and one of one's own; not this page's to remove"""
    store = gcc_world.home / "store"
    phone.models.mkdir(parents=True)
    for names, title in (([f["file"] for f in IMAGE_BY_NAME[LFM3]["files"]], LFM3), (["x.gguf", "y.gguf"], "x")):
        for name, link in zip(names, ("image.gguf", "image-mmproj.gguf"), strict=True):
            gguf(store / name)
            (phone.models / link).unlink(missing_ok=True)
            (phone.models / link).symlink_to(store / name)
        r = gcc_world.run(program, [*image_page(), *facts(title)])
        assert responses(r.dump("facts")) == [("Close", True)]
        assert ("Size", "2.0\xa0kB") in fact_rows(r.dump("facts"))


@pytest.mark.parametrize("default_there", [True, False])
@pytest.mark.parametrize("gone", [0, 1])
def test_a_model_for_pictures_that_loses_a_file(program, gcc_world, phone, default_there, gone):
    files = have_image(phone, LFM3, choose=True)
    default = have_image(phone, E2B) if default_there else [None, None]
    os.unlink(files[gone])
    r = gcc_world.run(program, [settle(), dump("main")])
    assert image_links(phone) == default
    assert r.dump("main").one(type="AdwActionRow", text=IMAGE)["subtitle"] == (E2B if default_there else "Off")
    assert not r.warnings()


def test_files_in_place_of_the_links_for_pictures_are_kept(program, gcc_world, phone):
    phone.own("image.gguf").write_bytes(b"GGUF mine")
    phone.own("image-mmproj.gguf").write_bytes(WRITES_NOT["picture-part"])
    have_image(phone, LFM3)
    r = gcc_world.run(program, [*image_page(), *choose(LFM3), dump("after")])
    assert (phone.models / "image-own.gguf").read_bytes() == b"GGUF mine"
    assert (phone.models / "mmproj-image-own.gguf").exists()
    assert "image-own" in [n["text"] for n in model_rows(r.dump("after"))] and not r.warnings()


def test_links_for_pictures_that_cannot_be_set(program, gcc_world, phone):
    have_image(phone, LFM3)
    phone.models.chmod(0o555)
    try:
        r = gcc_world.run(program, [*image_page(), *choose(LFM3), dump("after")])
    finally:
        phone.models.chmod(0o755)
    assert image_links(phone) == [None, None] and phone.progs.calls("systemctl") == []
    assert [m["message"].split(" ")[1] for m in r.warnings()] == ["link"]


@pytest.mark.parametrize("name, there", [("mmproj-eyes.gguf", True), ("mmproj-F16.gguf", True), (None, False)])
def test_adding_a_model_for_pictures(program, gcc_world, phone, name, there):
    src = gguf(gcc_world.home / "Downloads/eyes.gguf")
    if name:
        gguf(src.parent / name, WRITES_NOT["picture-part"])
    r = gcc_world.run(program, [*image_page(), *add(gcc_world, src), dump("added")])
    if there:
        assert image_links(phone) == [str(phone.models / "eyes.gguf"), str(phone.models / "mmproj-eyes.gguf")]
        assert checked(r.dump("added"), "eyes") == [True]
    else:
        assert r.dump("added").one(type="AdwAlertDialog", text="Model Not Added")["subtitle"] == \
            "The part of the model that reads pictures (mmproj) is not in the same folder."
        assert image_links(phone) == [None, None] and not (phone.models / "eyes.gguf").exists()
    assert not r.warnings()


def test_adding_a_model_for_pictures_whose_part_has_a_name_taken(program, gcc_world, phone):
    phone.own("mmproj-eyes.gguf")
    src = gguf(gcc_world.home / "Downloads/eyes.gguf")
    gguf(src.parent / "mmproj-eyes.gguf", WRITES_NOT["picture-part"])
    r = gcc_world.run(program, [*image_page(), *add(gcc_world, src), dump("refused")])
    assert r.dump("refused").one(type="AdwAlertDialog")["subtitle"] == "A model file of this name is there already."
    assert not (phone.models / "eyes.gguf").exists()


def test_adding_a_model_for_pictures_from_other_storage(program, gcc_world, phone):
    shm = Path("/dev/shm") / f"ai-test-{os.getpid()}-{time.monotonic_ns()}"
    try:
        src = gguf(shm / "eyes.gguf")
        gguf(shm / "mmproj-eyes.gguf", WRITES_NOT["picture-part"])
        r = gcc_world.run(program, [*image_page(), *add(gcc_world, src), wait(700), settle(), dump("added")])
    finally:
        for f in shm.glob("*"):
            f.unlink()
        shm.rmdir()
    assert (phone.models / "eyes.gguf").read_bytes() == GGUF
    assert (phone.models / "mmproj-eyes.gguf").read_bytes() == WRITES_NOT["picture-part"]
    assert image_links(phone) == [str(phone.models / "eyes.gguf"), str(phone.models / "mmproj-eyes.gguf")]
    assert checked(r.dump("added"), "eyes") == [True] and not list(phone.models.glob("*.part"))
    assert not r.warnings()


@pytest.mark.parametrize("answer", ["Remove", "Cancel"])
def test_removing_a_model(program, gcc_world, phone, answer):
    path = phone.own("my-model.gguf", 2 * GB)
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), *facts("my-model"), click(type="GtkButton", text="Remove"),
                                wait_for(type="AdwAlertDialog", text="Remove Language Model?"), dump("asked"),
                                click(type="GtkButton", text=answer), settle(), dump("after")])
    assert fact_rows(r.dump("facts")) == [("Memory", "4.7\xa0GB while the assistant is on"), ("Size", "2.0\xa0GB")]
    assert not r.dump("facts").one(type="AdwAlertDialog").get("subtitle")
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["subtitle"] == "my-model is removed from the phone and frees 2.0\xa0GB. It can be downloaded again."
    assert path.exists() == (answer == "Cancel")
    assert r.dump("after").has(type="AdwActionRow", text="my-model") == (answer == "Cancel")
    assert not r.warnings()


def test_removing_a_model_that_cannot_be_removed(program, gcc_world, phone):
    path = phone.own("my-model.gguf")
    phone.enabled()
    phone.models.chmod(0o555)
    try:
        r = gcc_world.run(program, [*models_page(), *facts("my-model"), click(type="GtkButton", text="Remove"),
                                    wait_for(type="AdwAlertDialog", text="Remove Language Model?"),
                                    click(type="GtkButton", text="Remove"), settle()])
    finally:
        phone.models.chmod(0o755)
    assert path.exists()
    assert [m["message"].split(":")[0] for m in r.warnings()] == [f"Cannot remove {path}"]


# --- Adding a model file of one's own ------------------------------------------------------------------------------
GGUF = b"GGUF" + b"\x03\x00\x00\x00" + b"x" * 992


def gguf(path, data=GGUF):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def add(world, path):
    FileChooserPortal(world, [{"uris": [path.as_uri()]}]).start()
    return [click(type="GtkButton", tooltip="Add Language Model"), wait(400), settle()]


def test_adding_a_model_file_from_the_same_storage(program, gcc_world, phone):
    """A second name of the file in the models folder: at once, no storage more"""
    src = gguf(gcc_world.home / "Downloads/tiny-model.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), *add(gcc_world, src), dump("added")])
    dest = phone.models / "tiny-model.gguf"
    assert dest.stat().st_ino == src.stat().st_ino
    assert phone.chosen() == str(dest)
    assert phone.progs.calls("systemctl") == [["--user", "restart", UNIT]]
    assert checked(r.dump("added"), "tiny-model") == [True]
    calls = gcc_world.calls("org.freedesktop.portal.Desktop", "OpenFile")
    assert len(calls) == 1 and calls[0]["args"][1] == "Add Language Model"
    assert bytes(calls[0]["args"][2]["current_folder"]).rstrip(b"\0") == os.fsencode(gcc_world.home)
    assert not r.warnings()


def test_adding_a_model_file_from_other_storage_copies_it(program, gcc_world, phone):
    """Another file system (here /dev/shm): copied, by way of <file>.part"""
    shm = Path("/dev/shm") / f"ai-test-{os.getpid()}-{time.monotonic_ns()}"
    try:
        src = gguf(shm / "card-model")
        phone.enabled()
        r = gcc_world.run(program, [*models_page(), *add(gcc_world, src), wait(500), settle(), dump("added")])
    finally:
        for f in shm.glob("*"):
            f.unlink()
        shm.rmdir()
    dest = phone.models / "card-model.gguf"
    assert dest.read_bytes() == GGUF and not (phone.models / "card-model.gguf.part").exists()
    assert phone.chosen() == str(dest)
    s = r.dump("added")
    assert checked(s, "card-model") == [True]
    assert not s.find(type="AdwActionRow", contains="Adding")
    assert not r.warnings()


@pytest.mark.parametrize("name, data, message", [
    ("notes.gguf", b"just some text", "The file is no language model in the GGUF format."),
    ("short.gguf", b"GG", "The file is no language model in the GGUF format."),
    ("assistant.gguf", GGUF, "A model file of this name is there already."),
    ("gemma-4-E2B_q4_0-it.gguf", GGUF, "A model file of this name is there already."),
    ("my-model.gguf", GGUF, "A model file of this name is there already."),
])
def test_a_file_that_is_not_added(program, gcc_world, phone, name, data, message):
    phone.own("my-model.gguf")
    phone.enabled()
    src = gguf(gcc_world.home / "Downloads" / name, data)
    r = gcc_world.run(program, [*models_page(), *add(gcc_world, src),
                                wait_for(type="AdwAlertDialog", text="Model Not Added"), dump("refused")])
    assert r.dump("refused").one(type="AdwAlertDialog")["subtitle"] == message
    assert phone.chosen() is None
    assert sorted(p.name for p in phone.models.iterdir()) == ["my-model.gguf"]
    assert not r.warnings()


def test_adding_the_file_that_is_there_only_chooses_it(program, gcc_world, phone):
    src = gguf(phone.models / "mine.gguf")
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), *add(gcc_world, src), dump("added")])
    assert phone.chosen() == str(src)
    assert checked(r.dump("added"), "mine") == [True]
    assert not r.warnings()


def test_a_model_file_that_cannot_be_stored(program, gcc_world, phone):
    src = gguf(gcc_world.home / "Downloads/tiny-model.gguf")
    phone.enabled()
    phone.models.mkdir(parents=True, exist_ok=True)
    phone.models.chmod(0o555)
    try:
        r = gcc_world.run(program, [*models_page(), *add(gcc_world, src),
                                    wait_for(type="AdwAlertDialog", text="Model Not Added"), dump("refused")])
    finally:
        phone.models.chmod(0o755)
    assert r.dump("refused").one(type="AdwAlertDialog")["subtitle"] == "The model could not be stored on the phone."
    assert phone.chosen() is None and list(phone.models.iterdir()) == []
    assert [m["message"].split(":")[0] for m in r.warnings()] == [f"Cannot copy {src}"]


# --- Downloading a model ------------------------------------------------------------------------------------------
CURL = ["-fsSL", "--proto", "=https", "--proto-redir", "=https", "--retry", "2", "--connect-timeout", "20", "-C", "-"]


def download(name, answer="Download"):
    return [click(type="GtkButton", tooltip="Download", within={"type": "AdwActionRow", "text": name}),
            wait_for(type="AdwAlertDialog"), dump("asked"), click(type="GtkButton", text=answer)]


def test_downloading_a_model_checks_it_and_chooses_it(program, gcc_world, phone):
    phone.enabled()
    phone.model()
    phone.curl()
    m = BY_NAME[E4B]
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(1500), dump("done")])
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Download Language Model?" and alert["subtitle"].startswith("Gemma 4 E4B is downloaded")
    part = phone.models / (m["file"] + ".part")
    assert gcc_world.fake_bin.calls("curl") == [[*CURL, "-o", str(part), m["url"]]]
    assert (phone.models / m["file"]).read_bytes() == fetched(m["url"]) and not part.exists()
    assert phone.chosen() == str(phone.models / m["file"])
    # The assistant is on: it starts anew with the model
    assert phone.progs.calls("systemctl") == [["--user", "restart", UNIT]]
    s = r.dump("done")
    assert checked(s, E4B) == [True] and buttons(s, E4B) == []
    assert not s.find(type="AdwActionRow", contains="Step")
    assert not r.warnings()


def test_a_download_goes_on_where_it_stopped(program, gcc_world, phone):
    phone.enabled()
    phone.curl()
    m = BY_NAME[E4B]
    part = phone.own(m["file"] + ".part")
    part.write_bytes(fetched(m["url"])[:500])
    r = gcc_world.run(program, [*models_page(), dump("before"), *download(E4B), wait(1500)])
    assert row(r.dump("before"), E4B)["subtitle"] == f"500 bytes of 1.0\xa0kB downloaded"
    assert (phone.models / m["file"]).read_bytes() == fetched(m["url"])
    assert not r.warnings()


def test_a_download_that_was_all_there_is_only_checked(program, gcc_world, phone):
    phone.enabled()
    phone.curl()
    m = BY_NAME[E4B]
    phone.own(m["file"] + ".part").write_bytes(fetched(m["url"]))
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(1500)])
    assert gcc_world.fake_bin.calls("curl") == []
    assert phone.chosen() == str(phone.models / m["file"])
    assert not r.warnings()


def test_while_downloading(program, gcc_world, phone):
    phone.enabled()
    phone.curl("hang", amount=10)
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(700), dump("early"), wait(2300), dump("rate"),
                                click(type="GtkButton", text="Cancel"), settle(), dump("stopped")])
    early = r.dump("early")
    progress = early.one(type="AdwActionRow", text="Step 1 of 2: Downloading Gemma 4 E4B")
    assert progress["subtitle"] == "10 bytes of 1.0\xa0kB"
    # One download at a time
    assert all(n.get("sensitive") is False for m in CATALOG
               for n in row(early, m["name"]).walk() if n.get("tooltip") == "Download")
    assert early.one(type="GtkButton", tooltip="Add Language Model").get("sensitive") is False
    # Bytes came: rate and time left
    assert r.dump("rate").one(type="AdwActionRow", contains="Step 1 of 2")["subtitle"].startswith(
        "10 bytes of 1.0\xa0kB · ")
    assert "minutes left" in r.dump("rate").one(type="AdwActionRow", contains="Step 1 of 2")["subtitle"]
    # Stopped: what came stays for the next time
    stopped = r.dump("stopped")
    assert not stopped.find(type="AdwActionRow", contains="Step")
    assert row(stopped, E4B)["subtitle"] == f"10 bytes of 1.0\xa0kB downloaded"
    assert not stopped.has(type="AdwAlertDialog") and phone.chosen() is None
    assert not r.warnings()


def test_closing_while_downloading(program, gcc_world, phone):
    """curl ends with GNOME Settings: no download goes on unseen, beside the next one on the same file"""
    phone.enabled()
    phone.curl("hang")
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(700)])
    assert (phone.models / (BY_NAME[E4B]["file"] + ".part")).stat().st_size == 500
    assert phone.curl_ended()
    assert not r.warnings()


def test_a_panel_opened_again_shows_the_download_going_on(program, gcc_world, phone):
    """The download is the program's, not the panel's: left and opened again, the panel shows it and
    starts no second curl on the same file (that spoilt a 5 GB download)"""
    phone.enabled()
    phone.curl("hang", amount=10)
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait(700), call("close"), wait(300),
                                call("reopen"), *models_page(), dump("again"), click(type="GtkButton", text="Cancel"),
                                settle(), dump("stopped")])
    again = r.dump("again")
    assert again.one(type="AdwActionRow", text="Step 1 of 2: Downloading Gemma 4 E4B")["subtitle"].startswith(
        "10 bytes of 1.0\xa0kB")
    assert all(n.get("sensitive") is False for m in CATALOG
               for n in row(again, m["name"]).walk() if n.get("tooltip") == "Download")
    assert len(gcc_world.fake_bin.calls("curl")) == 1
    # Stopped from the new panel: curl ends, what came stays
    stopped = r.dump("stopped")
    assert not stopped.find(type="AdwActionRow", contains="Step")
    assert row(stopped, E4B)["subtitle"] == f"10 bytes of 1.0\xa0kB downloaded"
    assert phone.curl_ended()
    assert not r.warnings()


@pytest.mark.parametrize("name", [E4B, Q2B])
def test_a_download_that_ends_with_the_panel_closed(program, gcc_world, phone, name):
    """Done with no panel open: chosen and the assistant started anew; not the file: only in the log"""
    phone.enabled()
    phone.curl("slow")
    m = BY_NAME[name]
    r = gcc_world.run(program, [*models_page(), *download(name), call("close"), wait(2500), call("reopen"),
                                settle(), dump("main")])
    main = r.dump("main")
    assert not main.has(type="AdwAlertDialog")
    assert not main.find(type="AdwActionRow", contains="Step")
    if name == E4B:
        assert phone.chosen() == str(phone.models / m["file"])
        assert phone.progs.calls("systemctl") == [["--user", "restart", UNIT]]
        assert model_row_subtitle(main) == E4B
        assert not r.warnings()
    else:
        assert phone.chosen() is None and not (phone.models / (m["file"] + ".part")).exists()
        assert model_row_subtitle(main) == "Waiting for a language model"
        assert [x["message"] for x in r.warnings()] == [f"{m['url']} is not the file it should be"]


def test_a_download_that_fails(program, gcc_world, phone):
    phone.enabled()
    phone.curl("fail")
    r = gcc_world.run(program, [*models_page(), *download(E4B), wait_for(type="AdwAlertDialog", text="Download Failed"),
                                dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == (
        "Check the internet connection and try again. The download goes on where it stopped.")
    assert phone.chosen() is None
    assert [m["message"].split(":")[0] for m in r.warnings()] == ["Download failed"]


def test_a_download_that_is_not_the_model(program, gcc_world, phone):
    phone.enabled()
    phone.curl()
    m = BY_NAME[Q2B]
    r = gcc_world.run(program, [*models_page(), *download(Q2B),
                                wait_for(type="AdwAlertDialog", text="Language Model Not Installed"), dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == (
        "The downloaded file is not the one expected. Try again later.")
    assert not (phone.models / (m["file"] + ".part")).exists() and not (phone.models / m["file"]).exists()
    assert [x["message"] for x in r.warnings()] == [f"{m['url']} is not the file it should be"]


def test_a_downloaded_model_that_cannot_be_put_in_place(program, gcc_world, phone):
    phone.enabled()
    phone.curl()
    m = BY_NAME[E4B]
    (phone.models / m["file"]).mkdir(parents=True)
    (phone.models / m["file"] / "x").write_text("")
    r = gcc_world.run(program, [*models_page(), *download(E4B),
                                wait_for(type="AdwAlertDialog", text="Language Model Not Installed"), dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == "The model could not be stored on the phone."
    assert [x["message"].split(":")[0] for x in r.warnings()] == [f"Cannot put {phone.models}/{m['file']} in place"]


def test_without_curl(program, gcc_world, phone):
    phone.enabled()
    r = gcc_world.run(program, [*models_page(), *download(E4B),
                                wait_for(type="AdwAlertDialog", text="Download Failed"), dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["subtitle"] == "The download could not be started."
    assert [x["message"].split(":")[0] for x in r.warnings()] == ["Cannot run curl"]


def test_a_model_too_big_for_the_storage(program, gcc_world, phone):
    phone.enabled()
    phone.memory(2 * 10 ** 12)  # memory enough for it
    r = gcc_world.run(program, [*models_page(),
                                click(type="GtkButton", tooltip="Download", within={"type": "AdwActionRow", "text": Q4B}),
                                wait_for(type="AdwAlertDialog"), dump("asked")])
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Not Enough Storage"
    assert re.fullmatch(r"Qwen3\.5 4B needs 1\.0\xa0PB of free storage, .* are free\. Remove files or apps first\.",
                        alert["subtitle"])
    assert gcc_world.fake_bin.calls("curl") == []


def test_the_panel_is_called_assistant():
    """In the sidebar as "Assistant" in every language of the phone; the old name stays a search word"""
    desktop = (REPO / "pkgbuilds/pocketarch-gnome-control-center/gnome-ai-panel.desktop").read_text()
    keys = dict(line.split("=", 1) for line in desktop.splitlines() if "=" in line)
    names = {k[5:-1]: v for k, v in keys.items() if k.startswith("Name[")}
    assert keys["Name"] == "Assistant"
    assert names == {"de": "Assistent", "fr": "Assistant", "es": "Asistente", "it": "Assistente",
                     "pt": "Assistente", "nl": "Assistent", "pl": "Asystent", "ru": "Ассистент"}
    assert keys["Keywords"].startswith("AI;") and keys["Keywords[de]"].startswith("KI;")
    assert 'P_("Assistant")' in SRC.read_text()
