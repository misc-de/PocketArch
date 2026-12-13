# phosh-plinius 0150/0151: an app of the main grid held and moved on is dragged; dropped on another
# app the two make a new folder named after their common category, dropped on a folder the app
# joins it; a folder's long-press menu offers "Rename Folder".
#
# Two parts are compiled for the host as the patch has them: the drag of app-grid-button.c
# (c/phosh_app_grid_drag_harness.c), which decides between menu and drag, and the folder name,
# autoscroll and drop of app-grid.c (c/phosh_app_grid_folders_harness.c), which run against
# folder-info.c of the prepared tree with GSettings' memory backend. The rest is checked in the
# prepared tree as it would be built.

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOSH = PKG / "phosh-plinius"
PATCH = next(PHOSH.glob("0150-app-grid-*.patch"))
PO_PATCH = next(PHOSH.glob("0151-po-*.patch"))
C = Path(__file__).parent / "c"
LANGS = ["de", "es", "fr", "it", "nl", "pl", "pt", "pt_BR", "ru"]
SCHEMA = Path("/usr/share/glib-2.0/schemas/org.gnome.desktop.app-folders.gschema.xml")
FOLDER_NAMES = ["Android", "Games", "Graphics", "Office", "Development", "Education", "Science",
                "Sound & Video", "Internet", "Settings", "System", "Utilities", "Folder"]


def file_part(patch, path):
    return patch.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]


def added(patch, path):
    return "\n".join(line[1:] for line in file_part(patch, path).splitlines()
                     if line.startswith("+")) + "\n"


def block(path, start, end):
    """The lines the patch adds to path from the comment start to the comment end"""
    code = added(PATCH, path)
    first = code.index(f"/* {start}")
    return code[first:code.index(f"/* {end} */", first)]


# --- The drag of the button --------------------------------------------------------------------

@pytest.fixture(scope="module")
def drag_harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("app-grid-drag")
    (d / "drag.c").write_text(block("src/app-grid-button.c", "Plinius drag:", "Plinius drag end"))
    return compile_c(d / "harness", [C / "phosh_app_grid_drag_harness.c"],
                     flags=[f'-DAPP_GRID_DRAG_SOURCE="{d / "drag.c"}"'], pkgs=["glib-2.0"])


def drag(harness, *commands):
    """What the button does for each command, a list per command"""
    r = subprocess.run([str(harness)], input="\n".join([*commands, "quit"]) + "\n",
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    assert lines[0] == "ready" and lines[-1] == "exit", lines
    steps, current = [], []
    for line in lines[1:-1]:
        if line == "done":
            steps.append(current)
            current = []
        else:
            current.append(line)
    assert len(steps) == len(commands), lines
    return steps


def test_held_and_lifted_keeps_the_menu(drag_harness):
    assert drag(drag_harness, "draggable 1", "long", "end") == [
        [],
        # The touch is the button's, the menu leaves it to the finger
        ["claim", "modal 0"],
        # Lifted: the menu as before
        ["modal 1"],
    ]


def test_held_and_moved_drags_the_app(drag_harness):
    assert drag(drag_harness, "draggable 1", "long", "move 20 0", "move 25 -4", "end", "closed") == [
        [],
        ["claim", "modal 0"],
        # The menu goes, the finger is reported from where the touch began (10, 20)
        ["popdown", "begin 30 20", "motion 30 20"],
        ["motion 35 16"],
        ["end 1"],
        # The closed menu is modal again for the next time
        ["modal 1"],
    ]


def test_a_wobbling_finger_keeps_the_menu(drag_harness):
    # GTK's drag threshold: up to 8 pixels either way the finger is still held
    assert drag(drag_harness, "draggable 1", "long", "move 5 -5", "move 8 8", "move -8 0",
                "end") == [[], ["claim", "modal 0"], [], [], [], ["modal 1"]]
    assert drag(drag_harness, "draggable 1", "long", "move 0 -9") == [
        [], ["claim", "modal 0"], ["popdown", "begin 10 11", "motion 10 11"]]


def test_a_cancelled_touch_drops_nothing(drag_harness):
    # GTK ends the gesture after cancelling it: that finds nothing left to do
    assert drag(drag_harness, "draggable 1", "long", "move 30 30", "cancel", "end") == [
        [], ["claim", "modal 0"], ["popdown", "begin 40 50", "motion 40 50"], ["end 0"], []]
    # Cancelled while only held, the menu stays as it would after lifting the finger
    assert drag(drag_harness, "draggable 1", "long", "cancel", "end") == [
        [], ["claim", "modal 0"], ["modal 1"], []]


def test_without_a_long_press_the_finger_is_the_grid_s(drag_harness):
    # Moving right away scrolls the grid: the button neither claims nor reports anything
    assert drag(drag_harness, "draggable 1", "move 40 0", "move 80 0", "end") == [[], [], [], []]


def test_folder_pages_and_favorites_keep_their_menu(drag_harness):
    # A button the grid didn't make draggable shows its menu as before, modal
    assert drag(drag_harness, "long", "move 40 0", "end") == [[], [], []]


def test_each_drag_starts_afresh(drag_harness):
    steps = drag(drag_harness, "draggable 1", "long", "move 20 0", "end",
                 "move 40 0", "end", "long", "move 0 20", "end")
    assert steps[4:6] == [[], []]
    assert steps[6:] == [["claim", "modal 0"], ["popdown", "begin 10 40", "motion 10 40"], ["end 1"]]


# --- Folders: name, autoscroll and drop --------------------------------------------------------

STUB_UTIL = """#pragma once
#include <gio/gio.h>
static inline GStrv
phosh_util_append_to_strv (GStrv array, const char *element)
{
  g_autoptr (GStrvBuilder) builder = g_strv_builder_new ();
  g_strv_builder_addv (builder, (const char **) array);
  g_strv_builder_add (builder, element);
  return g_strv_builder_end (builder);
}
static inline GStrv
phosh_util_remove_from_strv (GStrv array, const char *element)
{
  g_autoptr (GStrvBuilder) builder = g_strv_builder_new ();
  for (int i = 0; array[i] != NULL; i++)
    if (g_strcmp0 (array[i], element) != 0)
      g_strv_builder_add (builder, array[i]);
  return g_strv_builder_end (builder);
}
static inline gboolean
phosh_util_matches_app_info (GAppInfo *info, const char *search)
{
  return TRUE;
}
"""
STUB_FAVORITES = """#pragma once
#include <gio/gio.h>
typedef struct _PhoshFavoriteListModel PhoshFavoriteListModel;
static inline PhoshFavoriteListModel *phosh_favorite_list_model_get_default (void) { return NULL; }
static inline gboolean
phosh_favorite_list_model_app_is_favorite (PhoshFavoriteListModel *m, GAppInfo *info)
{
  return FALSE;
}
"""
STUB_GMOBILE = """#pragma once
#include <glib.h>
static inline gboolean gm_str_is_null_or_empty (const char *s) { return s == NULL || *s == 0; }
"""

APPS = {
    "game.one": "Game;ArcadeGame;",
    "game.two": "Game;Utility;",
    "util.one": "Utility;",
    "office.one": "Office;",
    "plain.one": None,
    "android.one": "X-WayDroid-App;Utility;",
    "android.two": "X-WayDroid-App;Utility;",
    "media.one": "AudioVideo;Audio;",
    "media.two": "AudioVideo;Video;Player;",
}


@pytest.fixture(scope="module")
def phosh(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-app-grid-drag")
    try:
        r = run_prepare("phosh-plinius", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phosh"


@pytest.fixture(scope="module")
def folders_harness(phosh, tmp_path_factory):
    d = tmp_path_factory.mktemp("app-grid-folders")
    src = phosh / "src"
    for name in ["folder-info.c", "folder-info.h"]:
        shutil.copy(src / name, d / name)
    (d / "gtk-list-models").mkdir()
    for name in ["gtkfilterlistmodel.c", "gtkfilterlistmodel.h", "gtkrbtree.c",
                 "gtkrbtreeprivate.h"]:
        shutil.copy(src / "gtk-list-models" / name, d / "gtk-list-models" / name)
    (d / "util.h").write_text(STUB_UTIL)
    (d / "favorite-list-model.h").write_text(STUB_FAVORITES)
    (d / "gmobile.h").write_text(STUB_GMOBILE)
    (d / "phosh-config.h").write_text('#define GETTEXT_PACKAGE "phosh"\n')
    for name, (start, end) in {
        "name.c": ("Plinius folder name:", "Plinius folder name end"),
        "autoscroll.c": ("Plinius autoscroll:", "Plinius autoscroll end"),
        "drop.c": ("Plinius drop:", "Plinius drop end"),
    }.items():
        (d / name).write_text(block("src/app-grid.c", start, end))
    return compile_c(d / "harness",
                     [C / "phosh_app_grid_folders_harness.c", d / "folder-info.c",
                      d / "gtk-list-models/gtkfilterlistmodel.c", d / "gtk-list-models/gtkrbtree.c"],
                     flags=[f"-I{d}", f"-I{d / 'gtk-list-models'}",
                            f'-DAPP_GRID_FOLDER_NAME_SOURCE="{d / "name.c"}"',
                            f'-DAPP_GRID_AUTOSCROLL_SOURCE="{d / "autoscroll.c"}"',
                            f'-DAPP_GRID_DROP_SOURCE="{d / "drop.c"}"'],
                     pkgs=["gio-unix-2.0", "gtk+-3.0"])


def po_fragment(lang):
    return ('msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n'
            + added(PO_PATCH, f"po/{lang}.po"))


@pytest.fixture
def world(folders_harness, tmp_path):
    if not SCHEMA.is_file() or not shutil.which("glib-compile-schemas"):
        pytest.skip("org.gnome.desktop.app-folders schema or glib-compile-schemas missing")
    schemas = tmp_path / "schemas"
    schemas.mkdir()
    shutil.copy(SCHEMA, schemas / SCHEMA.name)
    subprocess.run(["glib-compile-schemas", str(schemas)], check=True)
    apps = tmp_path / "data" / "applications"
    apps.mkdir(parents=True)
    for app_id, categories in APPS.items():
        text = f"[Desktop Entry]\nType=Application\nName={app_id}\nExec=true\n"
        if categories:
            text += f"Categories={categories}\n"
        (apps / f"{app_id}.desktop").write_text(text)
    locale = tmp_path / "locale" / "de" / "LC_MESSAGES"
    locale.mkdir(parents=True)
    (tmp_path / "de.po").write_text(po_fragment("de"))
    subprocess.run(["msgfmt", "-o", str(locale / "phosh.mo"), str(tmp_path / "de.po")], check=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": str(tmp_path),
           "GSETTINGS_BACKEND": "memory", "GSETTINGS_SCHEMA_DIR": str(schemas),
           "XDG_DATA_DIRS": str(tmp_path / "data"), "XDG_DATA_HOME": str(tmp_path / "home"),
           "LOCALEDIR": str(tmp_path / "locale"), "LC_ALL": "C.UTF-8"}

    def run(*commands, lang=None):
        e = dict(env)
        if lang:
            e.update(LC_ALL="de_DE.UTF-8", LANGUAGE=lang)
        r = subprocess.run([str(folders_harness)], input="\n".join([*commands, "quit"]) + "\n",
                           capture_output=True, text=True, timeout=30, env=e)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "CRITICAL" not in r.stderr and "WARNING" not in r.stderr, r.stderr
        lines = r.stdout.splitlines()
        assert lines[0] == "ready" and lines[-1] == "exit", lines
        return [line for line in lines[1:-1] if line != "done"]

    return run


@pytest.mark.parametrize("a,b,name", [
    ("game.one", "game.two", "Games"),
    # Games come before Utilities, which both of these have
    ("game.two", "util.one", "Utilities"),
    ("android.one", "android.two", "Android"),
    # Android apps say Utility too, an Android app with a Linux tool is in Utilities
    ("android.one", "util.one", "Utilities"),
    ("media.one", "media.two", "Sound & Video"),
    ("office.one", "game.one", "Folder"),
    ("plain.one", "plain.one", "Folder"),
    ("office.one", "office.one", "Office"),
])
def test_a_new_folder_is_named_after_the_common_category(world, a, b, name):
    assert world(f"name {a} {b}") == [f"name {name}"]


def test_folder_names_in_the_user_s_language(world):
    if "de_DE.utf8" not in subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout:
        pytest.skip("no German locale on the host")
    assert world("name game.one game.two", "name android.one android.two",
                 "name office.one game.one", "name media.one media.two", lang="de") == [
        "name Spiele", "name Android", "name Ordner", "name Multimedia"]


@pytest.mark.parametrize("y,height,speed", [
    (500, 1000, 0.0),
    # The edges: 15 % of the height, full speed right at the edge
    (0, 1000, -900.0),
    (75, 1000, -450.0),
    (150, 1000, 0.0),
    (850, 1000, 0.0),
    (925, 1000, 450.0),
    (999, 1000, 894.0),
    # Outside the grid (the folders at the bottom, the cards above) nothing scrolls
    (-1, 1000, 0.0),
    (1000, 1000, 0.0),
    (1200, 1000, 0.0),
    (0, 0, 0.0),
])
def test_autoscroll_speed(world, y, height, speed):
    assert world(f"speed {y} {height}") == [f"speed {speed:.1f}"]


def folders(lines):
    """{path: (name, [app ids])} of the "folders" answer"""
    out = {}
    for line in lines:
        m = re.fullmatch(r"folder (\S+) (.*)\|(.*)", line)
        assert m, line
        out[m.group(1)] = (m.group(2), m.group(3).split())
    return out


def test_an_app_dropped_on_another_makes_a_folder(world):
    out = world("folders", "drop-app game.two game.one", "folders")
    made = folders(out)
    assert len(made) == 1
    path, (name, apps) = next(iter(made.items()))
    # A new relative path of its own, both apps in it (listed by name)
    assert re.fullmatch(r"[0-9a-f-]{36}", path), path
    assert (name, apps) == ("Games", ["game.one.desktop", "game.two.desktop"])


def test_an_app_dropped_on_a_folder_joins_it(world):
    made = folders(world("drop-app android.one android.two", "drop-folder util.one 0", "folders"))
    assert len(made) == 1
    # The folder keeps its name, the app joins
    assert next(iter(made.values())) == (
        "Android", ["android.one.desktop", "android.two.desktop", "util.one.desktop"])


def test_more_drops_make_more_folders(world):
    made = folders(world("drop-app android.one android.two", "drop-app office.one plain.one",
                         "drop-folder media.one 1", "folders"))
    # In the order they were made, each with its apps
    assert list(made.values()) == [
        ("Android", ["android.one.desktop", "android.two.desktop"]),
        ("Folder", ["media.one.desktop", "office.one.desktop", "plain.one.desktop"]),
    ]


# --- The prepared tree ------------------------------------------------------------------------

def function(code, name):
    start = re.search(rf"^{name} \(", code, re.M).start()
    return code[start:code.index("\n}\n", start)]


def test_only_the_main_grid_s_apps_are_draggable(phosh):
    code = (phosh / "src/app-grid.c").read_text()
    assert "phosh_app_grid_button_plinius_set_draggable" in function(code, "create_launcher")
    for name in ["create_folder_app_launcher", "create_favorite_launcher"]:
        assert "draggable" not in function(code, name), name
    # The dragged icon is drawn over the grid, and a folder's rename opens its name for editing
    assert 'g_signal_connect_after (self, "draw", G_CALLBACK (on_plinius_drag_draw)' in code
    rename = function(code, "on_plinius_folder_rename")
    assert "folder_launched_cb" in rename and "folder_name_btn), TRUE" in rename


def test_the_folder_menu_offers_rename_before_dissolve(phosh):
    ui = (phosh / "src/ui/app-grid-folder-button.ui").read_text()
    assert ui.index("folder-btn.rename") < ui.index("folder-btn.dissolve")
    code = (phosh / "src/app-grid-folder-button.c").read_text()
    assert '{ .name = "rename", .activate = rename_activated }' in code
    assert "signals[PLINIUS_RENAME]" in function(code, "rename_activated")


def test_the_move_gesture_shares_the_long_press_claim(phosh):
    code = (phosh / "src/app-grid-button.c").read_text()
    init = function(code, "phosh_app_grid_button_init")
    assert "gtk_gesture_group (priv->plinius_move_gesture, priv->long_gesture)" in init
    assert "gtk_gesture_single_set_touch_only (GTK_GESTURE_SINGLE (priv->plinius_move_gesture), TRUE)" in init
    assert "plinius_drag_held (PHOSH_APP_GRID_BUTTON (self), gesture);\n  context_menu" in code


# --- Translations ------------------------------------------------------------------------------

def po_entries(lang):
    """{(msgctxt, msgid): msgstr} the po patch adds"""
    text = added(PO_PATCH, f"po/{lang}.po")
    out = {}
    for entry in text.strip().split("\n\n"):
        ctx = re.search(r'^msgctxt "(.*)"$', entry, re.M)
        mid = re.search(r'^msgid "(.*)"$', entry, re.M).group(1)
        out[(ctx.group(1) if ctx else None, mid)] = re.search(r'^msgstr "(.*)"$', entry, re.M).group(1)
    return out


def test_the_table_s_names_are_the_ones_translated():
    code = block("src/app-grid.c", "Plinius folder name:", "Plinius folder name end")
    names = re.findall(r'NC_\("app folder", "([^"]+)"\)', code)
    names += re.findall(r'(?<!N)C_\("app folder", "([^"]+)"\)', code)
    assert names == FOLDER_NAMES


@pytest.mark.parametrize("lang", LANGS)
def test_every_language_has_the_new_words(lang, tmp_path):
    entries = po_entries(lang)
    assert set(entries) == {(None, "_Rename Folder")} | {("app folder", n) for n in FOLDER_NAMES}
    assert all(entries.values()), lang
    rename = entries[(None, "_Rename Folder")]
    assert rename.count("_") == 1 and rename != "_Rename Folder", rename
    # Every category a name of its own
    names = [entries[("app folder", n)] for n in FOLDER_NAMES]
    assert len(set(names)) == len(names), names
    po = tmp_path / f"{lang}.po"
    po.write_text(po_fragment(lang))
    if shutil.which("msgfmt"):
        subprocess.run(["msgfmt", "-c", "-o", "/dev/null", str(po)], check=True)


@pytest.mark.parametrize("lang", LANGS)
def test_rename_and_dissolve_differ_in_their_mnemonic(phosh, lang):
    po = (phosh / "po" / f"{lang}.po").read_text()

    def msgstr(msgid):
        return re.search(rf'^msgid "{msgid}"\nmsgstr "(.*)"$', po, re.M).group(1)

    def key(label):
        return label[label.index("_") + 1].lower()

    assert key(msgstr("_Rename Folder")) != key(msgstr("_Dissolve Folder")), lang
