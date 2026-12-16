# Region & Language: the names of all locales (cc-plinius-locales.c) and the two choosers that show
# them (GNOME's cc-language-chooser.c and cc-format-chooser.c with our patch 0126). The main loop of
# Settings must not wait for gnome-desktop's check of every locale: a helper process
# (cc-plinius-locale-names.c) collects the names, a cache keeps them, and the rows come a screenful
# at a time. gnome-desktop is a stand-in over a small table (c/gnome_languages_stub.c) that counts
# the calls that are slow in the real library; the helper is the real one behind a shell script that
# records each run and waits or fails as the test asks.

import os

import pytest

from conftest import compile_c
from gcc_harness import (CDIR, GCC, UI, build_panel, call, compile_resources, gcc_session,  # noqa: F401
                         gcc_world, settle, wait)

GLUE = r'''
#include "gcc_driver.h"
#include "cc-format-chooser.h"
#include "cc-language-chooser.h"
#include "cc-plinius-locales.h"

#include <libgnome-desktop/gnome-languages.h>

static AdwDialog *dialog;
static int selected;

static void
selected_cb (void)
{
    selected++;
}

void
gcc_test_setup (GccTest *t)
{
}

static GtkWidget *
find (GtkWidget *w, GType type, const char *id)
{
    if (G_TYPE_CHECK_INSTANCE_TYPE (w, type)
        && (!id || !g_strcmp0 (gtk_buildable_get_buildable_id (GTK_BUILDABLE (w)), id)))
        return w;
    for (GtkWidget *c = gtk_widget_get_first_child (w); c; c = gtk_widget_get_next_sibling (c)) {
        GtkWidget *hit = find (c, type, id);

        if (hit)
            return hit;
    }
    return NULL;
}

/* The texts of a row, the checked one with a * */
static char *
row_text (GtkWidget *row)
{
    GString *text = g_string_new (NULL);
    GtkWidget *box = gtk_list_box_row_get_child (GTK_LIST_BOX_ROW (row));

    if (ADW_IS_SPINNER (box))
        return g_string_free (g_string_assign (text, "spinner"), FALSE);
    for (GtkWidget *c = gtk_widget_get_first_child (box); c; c = gtk_widget_get_next_sibling (c)) {
        if (GTK_IS_LABEL (c) && *gtk_label_get_text (GTK_LABEL (c)))
            g_string_append_printf (text, "%s%s", text->len ? " | " : "", gtk_label_get_text (GTK_LABEL (c)));
        if (GTK_IS_IMAGE (c) && gtk_widget_get_visible (c)
            && !g_strcmp0 (gtk_image_get_icon_name (GTK_IMAGE (c)), "object-select-symbolic"))
            g_string_append (text, " *");
    }
    return g_string_free (text, FALSE);
}

static void
open_chooser (const char *what, const char *id, GtkWidget *parent)
{
    if (g_str_equal (what, "language")) {
        dialog = ADW_DIALOG (cc_language_chooser_new ());
        if (id)
            cc_language_chooser_set_language (CC_LANGUAGE_CHOOSER (dialog), id);
    } else {
        dialog = ADW_DIALOG (cc_format_chooser_new ());
        cc_format_chooser_set_region (CC_FORMAT_CHOOSER (dialog), id);
    }
    g_signal_connect (dialog, "language-selected", G_CALLBACK (selected_cb), NULL);
    g_object_add_weak_pointer (G_OBJECT (dialog), (gpointer *) &dialog);
    adw_dialog_present (dialog, parent);
}

static int told;

static void
told_cb (GObject *owner, GPtrArray *locales)
{
    told += locales->len;
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    const char *a = args && json_array_get_length (args) > 0 ? json_array_get_string_element (args, 0) : NULL;
    const char *b = args && json_array_get_length (args) > 1 ? json_array_get_string_element (args, 1) : NULL;

    if (g_str_equal (name, "open")) {
        open_chooser (a, b, GTK_WIDGET (t->window));
        json_builder_add_null_value (result);
    } else if (g_str_equal (name, "close")) {
        adw_dialog_force_close (dialog);
        json_builder_add_null_value (result);
    } else if (g_str_equal (name, "gone")) {
        json_builder_add_boolean_value (result, dialog == NULL);
    } else if (g_str_equal (name, "rows") || g_str_equal (name, "made")) {
        /* The rows the filter shows; "made": how many there are */
        GtkWidget *box = find (GTK_WIDGET (dialog), GTK_TYPE_LIST_BOX, a);
        int n = 0;

        if (g_str_equal (name, "rows"))
            json_builder_begin_array (result);
        for (GtkWidget *c = gtk_widget_get_first_child (box); c; c = gtk_widget_get_next_sibling (c)) {
            g_autofree char *text = NULL;

            if (!GTK_IS_LIST_BOX_ROW (c))
                continue;
            n++;
            if (!g_str_equal (name, "rows") || !gtk_widget_get_child_visible (c))
                continue;
            text = row_text (c);
            json_builder_add_string_value (result, *text ? text : "more");
        }
        if (g_str_equal (name, "rows"))
            json_builder_end_array (result);
        else
            json_builder_add_int_value (result, n);
    } else if (g_str_equal (name, "activate")) {
        GtkWidget *box = find (GTK_WIDGET (dialog), GTK_TYPE_LIST_BOX, a);
        gboolean done = FALSE;

        for (GtkWidget *c = gtk_widget_get_first_child (box); c && !done; c = gtk_widget_get_next_sibling (c)) {
            g_autofree char *text = GTK_IS_LIST_BOX_ROW (c) ? row_text (c) : g_strdup ("-");

            if (g_str_has_prefix (*text ? text : "more", b)) {
                g_signal_emit_by_name (box, "row-activated", c);
                done = TRUE;
            }
        }
        json_builder_add_boolean_value (result, done);
    } else if (g_str_equal (name, "search")) {
        GtkWidget *entry = find (GTK_WIDGET (dialog), GTK_TYPE_SEARCH_ENTRY, NULL);

        gtk_editable_set_text (GTK_EDITABLE (entry), a);
        g_signal_emit_by_name (entry, "search-changed");
        json_builder_add_null_value (result);
    } else if (g_str_equal (name, "page")) {
        json_builder_add_string_value (
            result, gtk_stack_get_visible_child_name (
                        GTK_STACK (find (GTK_WIDGET (dialog), GTK_TYPE_STACK, "region_list_stack"))));
    } else if (g_str_equal (name, "visible") || g_str_equal (name, "sensitive")) {
        GtkWidget *w = find (GTK_WIDGET (dialog), GTK_TYPE_WIDGET, a);

        json_builder_add_boolean_value (result, g_str_equal (name, "visible") ? gtk_widget_get_visible (w)
                                                                              : gtk_widget_get_sensitive (w));
    } else if (g_str_equal (name, "title")) {
        json_builder_add_string_value (
            result,
            gtk_label_get_text (GTK_LABEL (find (GTK_WIDGET (dialog), GTK_TYPE_LABEL, "preview_title_label"))));
    } else if (g_str_equal (name, "selected")) {
        json_builder_add_int_value (result, selected);
    } else if (g_str_equal (name, "slow")) {
        json_builder_add_int_value (result, gnome_languages_slow_calls);
    } else if (g_str_equal (name, "ask")) {
        cc_plinius_locales_load (G_OBJECT (t->window), told_cb);
        json_builder_add_int_value (result, told);
    } else if (g_str_equal (name, "name")) {
        g_autofree char *title = cc_plinius_locales_title (a);
        g_autofree char *format = cc_plinius_locales_format (a);

        json_builder_begin_array (result);
        json_builder_add_boolean_value (result, cc_plinius_locales_loaded ());
        json_builder_add_boolean_value (result, cc_plinius_locales_find (a) != NULL);
        json_builder_add_string_value (result, title ? title : "");
        json_builder_add_string_value (result, format ? format : "");
        json_builder_end_array (result);
    } else
        return FALSE;
    return TRUE;
}
'''

# The helper as the tests run it: what it should do first is in the environment of Settings
HELPER = """#!/bin/sh
echo run >> "{root}/runs"
[ -z "$TEST_HELPER_TOUCH" ] || touch -d @1 "{root}/locale"
[ -z "$TEST_HELPER_DELAY" ] || sleep "$TEST_HELPER_DELAY"
[ -z "$TEST_HELPER_SAYS" ] || {{ printf '%s\\n' "$TEST_HELPER_SAYS"; exit 0; }}
[ -z "$TEST_HELPER_FAILS" ] || exit 3
exec "{real}"
"""

N_MADE = 60
N_LOCALES = 12 + N_MADE      # in c/gnome_languages_stub.c
N_FORMATS = N_LOCALES - 1    # Esperanto has no country
LANGUAGES = "language_listbox"
FORMATS = "region_listbox"
COMMON = "common_region_listbox"
# GNOME's first languages and those of plinius.cais.de, as far as the stub has them
FIRST = ["Deutsch | Deutschland", "English | United Kingdom", "English | United States",
         "Español | España", "Français | France", "Italiano | Italia", "Polski | Polska", "Русский | Россия",
         "Українська | Україна"]


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    out = tmp_path_factory.mktemp("locales")
    stub = CDIR / "gnome-desktop"
    root = out / "locales-root"
    p = build_panel(
        gcc_session, out, "locales", ["cc-plinius-locales.c"], GLUE,
        replacements={"cc-plinius-locales.c": [("/usr/lib/locale", "{root}/locale"),
                                               ("/usr/share/xml/iso-codes", "{root}/iso-codes")]},
        upstream=["panels/common/cc-language-chooser.c", "panels/common/cc-language-row.c",
                  "panels/common/cc-common-language.c", "panels/common/cc-util.c",
                  "panels/system/region/cc-format-chooser.c", "panels/system/region/cc-format-preview.c",
                  "shell/cc-object-storage.c"],
        sources=[CDIR / "gnome_languages_stub.c", compile_resources(out, UI / "region.gresource.xml", "region")],
        flags=[f"-I{stub}", f'-DPLINIUS_LOCALE_NAMES="{root}/helper"'], pkgs=("fontconfig",))
    p.real = compile_c(out / "names", [GCC / "cc-plinius-locale-names.c", out / "locales" / "cc-plinius-locales.c",
                                       CDIR / "gnome_languages_stub.c"],
                       flags=[f"-I{stub}", f"-I{GCC}", '-DPLINIUS_LOCALE_NAMES="unused"'], pkgs=("gio-2.0",))
    return p


@pytest.fixture
def system(program, gcc_world):
    """The directories the names depend on, the helper, and what is kept between two starts."""
    root = program.root
    (root / "runs").unlink(missing_ok=True)
    for d in ("locale", "iso-codes"):
        (root / d).mkdir(exist_ok=True)
        os.utime(root / d, (1000, 1000))
    helper = root / "helper"
    helper.write_text(HELPER.format(root=root, real=program.real))
    helper.chmod(0o755)
    # The isolated PATH has no sleep and touch
    gcc_world.extra_env["PATH"] = "/usr/bin:/bin"

    class System:
        cache = gcc_world.home / ".cache" / "gnome-control-center" / "locale-names"

        def runs(self):
            f = root / "runs"
            return len(f.read_text().splitlines()) if f.exists() else 0

        def run(self, steps, **env):
            gcc_world.extra_env.update(env)
            r = gcc_world.run(program, steps)
            for k in env:
                del gcc_world.extra_env[k]
            return r

    s = System()
    s.root, s.helper, s.world = root, helper, gcc_world
    return s


def filled(system):
    """A cache from an earlier start of Settings."""
    system.run([call("ask"), wait(400)])
    assert system.cache.exists() and system.runs() == 1


# ----- The names -----

def test_helper_collects_once_and_the_cache_keeps(system):
    r = system.run([call("ask", label="first"), call("ask", label="second"), wait(400), call("ask", label="later"),
                    call("slow")])
    # Two that asked before the names were there are told by one run; afterwards at once
    assert r.value("first") == 0 and r.value("second") == 0
    assert r.value("later") == 3 * N_LOCALES
    assert system.runs() == 1
    assert r.value("slow") == 0
    assert not r.warnings()
    stamp, *lines = system.cache.read_text().splitlines()
    assert stamp.startswith("v2 1000 1000 ")
    assert len(lines) == N_LOCALES
    assert lines[1].split("\t") == ["de_DE.UTF-8", "Deutsch", "German", "Deutschland", "Germany",
                                    "Deutsch (Deutschland)", "Deutschland (Deutsch)", "Germany (German)",
                                    "Germany (German)"]
    serbian = next(x for x in lines if x.startswith("sr_RS")).split("\t")
    assert serbian[1:3] == ["Srpski — LATIN", "Serbian — LATIN"]
    esperanto = next(x for x in lines if x.startswith("eo")).split("\t")
    assert esperanto[3:] == ["", "", "Esperanto", "", "", ""]
    # The next start of Settings
    r = system.run([call("ask"), call("slow")])
    assert r.value("ask") == N_LOCALES and r.value("slow") == 0
    assert system.runs() == 1


def test_names_of_single_locales(system):
    filled(system)
    r = system.run([call("name", "de_DE.UTF-8", label="before"), call("slow", label="slow before"), call("ask"),
                    call("name", "de_DE.UTF-8", label="de"), call("name", "en_US.utf8", label="en"),
                    call("name", "sr_RS.utf-8@latin", label="sr"), call("name", "eo.UTF-8", label="eo"),
                    call("slow"), call("name", "xx_XX.UTF-8", label="unknown")])
    # Before the names are loaded gnome-desktop gives them, as it did always
    assert r.value("before") == [False, False, "Deutsch (Deutschland)", "Deutschland (Deutsch)"]
    assert r.value("de") == [True, True, "Deutsch (Deutschland)", "Deutschland (Deutsch)"]
    assert r.value("en") == [True, True, "English (United States)", "United States (English)"]
    assert r.value("sr") == [True, True, "Srpski (Srbija)", "Srbija (Srpski)"]
    assert r.value("eo") == [True, True, "Esperanto", ""]
    assert r.value("slow") == r.value("slow before") == 2
    assert r.value("unknown") == [True, False, "", ""]


@pytest.mark.parametrize("change", ["locales", "iso-codes", "language", "garbage", "short line", "empty", "no line"])
def test_cache_of_something_else_is_not_used(system, change):
    filled(system)
    env = {}
    text = system.cache.read_text()
    if change == "locales":
        os.utime(system.root / "locale", (2000, 2000))
    elif change == "iso-codes":
        os.utime(system.root / "iso-codes", (2000, 2000))
    elif change == "language":
        env["LANGUAGE"] = "de"
    elif change == "garbage":
        system.cache.write_text("v2 something else\n")
    elif change == "short line":
        system.cache.write_text(text[:-40])
    elif change == "empty":
        system.cache.write_text(text.splitlines()[0] + "\n")
    else:
        system.cache.write_text(text.splitlines()[0])
    r = system.run([call("ask", label="first"), wait(400), call("ask")], **env)
    assert r.value("first") == 0 and r.value("ask") == 2 * N_LOCALES
    assert system.runs() == 2
    assert len(system.cache.read_text().splitlines()) == N_LOCALES + 1


def test_locales_installed_while_the_helper_runs_are_not_kept(system):
    r = system.run([call("ask", label="first"), wait(400), call("name", "de_DE.UTF-8")], TEST_HELPER_TOUCH="1")
    assert r.value("name")[1] is True
    assert not system.cache.exists()


@pytest.mark.parametrize("how, env", [("missing", {}), ("fails", {"TEST_HELPER_FAILS": "1"}),
                                      ("nonsense", {"TEST_HELPER_SAYS": "cannot open locale"})])
def test_without_the_helper_settings_collects_itself(system, how, env):
    if how == "missing":
        system.helper.unlink()
    r = system.run([call("ask", label="first"), wait(400), call("ask"), call("slow")], **env)
    assert r.value("ask") == 2 * N_LOCALES
    assert r.value("slow") > 0
    assert "collecting" in r.warnings()[0]["message"]
    assert not system.cache.exists()


def test_cache_that_cannot_be_written(system):
    system.cache.parent.write_text("a file, no directory")
    r = system.run([call("ask", label="first"), wait(400), call("ask")])
    assert r.value("ask") == 2 * N_LOCALES
    assert "Could not keep the names" in r.warnings()[0]["message"]


# ----- Language -----

def test_language_shows_a_spinner_until_the_names_are_there(system):
    r = system.run([call("open", "language", "de_DE.UTF-8"), call("rows", LANGUAGES, label="waiting"),
                    call("sensitive", "select_button", label="select waiting"), wait(900),
                    call("rows", LANGUAGES), call("sensitive", "select_button"), call("slow")],
                   TEST_HELPER_DELAY="0.4")
    assert r.value("waiting") == ["spinner"]
    assert r.value("select waiting") is False
    assert r.value("rows") == ["Deutsch * | Deutschland", *FIRST[1:], "more"]
    assert r.value("sensitive") is True
    assert r.value("slow") == 0


def test_language_closed_before_the_names_are_there(system):
    r = system.run([call("open", "language", "de_DE.UTF-8"), call("close"), settle(100), call("gone"), wait(900),
                    call("ask")], TEST_HELPER_DELAY="0.4")
    assert r.value("gone") is True
    assert r.value("ask") == N_LOCALES
    assert not r.warnings()


def test_language_makes_the_other_rows_only_with_more(system):
    filled(system)
    r = system.run([call("open", "language", "sr_RS.UTF-8@latin"), call("rows", LANGUAGES, label="first"),
                    call("made", LANGUAGES, label="made first"), call("activate", LANGUAGES, "more"),
                    call("made", LANGUAGES, label="made at once"), wait(1500), call("made", LANGUAGES),
                    call("rows", LANGUAGES), call("slow")])
    # The selected one is among the first, whatever it is
    assert r.value("first") == [*FIRST[:7], "Srpski — LATIN * | Srbija", *FIRST[7:], "more"]
    assert r.value("made first") == len(FIRST) + 2
    assert r.value("made at once") == len(FIRST) + 2 + 16
    assert r.value("made") == N_LOCALES + 1
    rows = r.value("rows")
    assert len(rows) == N_LOCALES and "more" not in rows
    assert len(set(rows)) == N_LOCALES
    assert rows == sorted(rows) and rows.count("Srpski — LATIN * | Srbija") == 1
    assert "Esperanto" in rows
    assert r.value("slow") == 0


def test_language_search_and_choice(system):
    filled(system)
    r = system.run([call("open", "language", "de_DE.UTF-8"), call("activate", LANGUAGES, "more"),
                    call("search", "austria"), wait(1500), call("rows", LANGUAGES, label="country"),
                    call("search", "polish"), call("rows", LANGUAGES, label="language"),
                    call("activate", LANGUAGES, "Polski"), call("search", ""), call("rows", LANGUAGES),
                    call("selected", label="not yet"), call("activate", LANGUAGES, "Polski", label="again"),
                    call("selected")])
    # Found by the names in the language of Settings, also while rows are still being made
    assert r.value("country") == ["Deutsch | Österreich"]
    assert r.value("language") == ["Polski | Polska"]
    assert [x for x in r.value("rows") if "*" in x] == ["Polski * | Polska"]
    assert r.value("not yet") == 0 and r.value("selected") == 1


def test_language_closed_while_rows_are_made(system):
    filled(system)
    r = system.run([call("open", "language", "de_DE.UTF-8"), call("activate", LANGUAGES, "more"), call("close"),
                    wait(300), call("gone")])
    assert r.value("gone") is True
    assert not r.warnings()


# ----- Formats -----

def test_formats_show_a_spinner_until_the_names_are_there(system):
    r = system.run([call("open", "formats", "de_DE.UTF-8"), call("rows", FORMATS, label="waiting"),
                    call("visible", "common_region_group", label="common waiting"), call("search", "aust"),
                    call("page", label="page waiting"), call("rows", FORMATS, label="searching"), wait(1500),
                    call("rows", FORMATS), call("search", ""), call("visible", "common_region_group"),
                    call("rows", COMMON, label="common"), call("slow")], TEST_HELPER_DELAY="0.4")
    assert r.value("waiting") == ["spinner"] and r.value("searching") == ["spinner"]
    assert r.value("common waiting") is False
    assert r.value("page waiting") == "region_list_page"
    # What was typed meanwhile holds
    assert r.value("rows") == ["Österreich (Deutsch)"]
    assert r.value("visible") is True
    assert r.value("common") == ["Deutschland (Deutsch) *", "España (Español)", "France (Français)",
                                 "Italia (Italiano)", "Polska (Polski)", "United Kingdom (English)",
                                 "United States (English)", "Россия (Русский)", "Україна (Українська)"]
    assert r.value("slow") == 0


def test_formats_come_a_screenful_at_a_time(system):
    filled(system)
    r = system.run([call("open", "formats", "ru_RU.UTF-8"), call("rows", FORMATS, label="first"), wait(1500),
                    call("rows", FORMATS), call("title"), call("slow")])
    first, rows = r.value("first"), r.value("rows")
    # In the order of the list, so that nothing moves when the others come
    assert len(first) == 16 and rows[:16] == first
    assert len(rows) == N_FORMATS and rows == sorted(rows)
    assert [x for x in rows if "*" in x] == ["Россия (Русский) *"]
    assert r.value("title") == "Россия (Русский)"
    assert r.value("slow") == 0


def test_formats_search_and_choice(system):
    filled(system)
    r = system.run([call("open", "formats", "de_DE.UTF-8"), call("search", "nothing like it"),
                    call("page", label="rows to come"), wait(1500), call("page", label="nothing"),
                    call("search", "russia"), call("page", label="found"), call("rows", FORMATS),
                    call("activate", FORMATS, "Россия"), call("title"), call("selected", label="not yet"),
                    call("activate", FORMATS, "Россия", label="again"), call("selected")])
    # "No Results" only once all rows were looked at
    assert r.value("rows to come") == "region_list_page"
    assert r.value("nothing") == "empty_results_page"
    assert r.value("found") == "region_list_page"
    assert r.value("rows") == ["Россия (Русский)"]
    assert r.value("title") == "Россия (Русский)"
    assert r.value("not yet") == 0 and r.value("selected") == 1


def test_formats_closed_while_rows_are_made(system):
    filled(system)
    r = system.run([call("open", "formats", "de_DE.UTF-8"), call("close"), wait(300), call("gone")])
    assert r.value("gone") is True
    assert not r.warnings()
