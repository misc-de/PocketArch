# Legal Notices (cc-plinius-legal.c): the row at the end of About, the page with PocketArch's
# license and source code, and the list of installed packages from a fake pacman database in
# the program's root (desc and files as pacman writes them), with a fake `pacman -Sl` naming
# our packages; a package's page with its links and license texts (its own files and the
# standard texts of the licenses package); links open through a fake OpenURI portal.

import pytest

from gcc_harness import (back, build_panel, call, click, dump, gcc_session, gcc_world,  # noqa: F401
                         set_text, settle, wait_for)

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_XML = """<node><interface name="org.freedesktop.portal.OpenURI">
 <method name="OpenURI"><arg type="s" name="parent_window" direction="in"/>
  <arg type="s" name="uri" direction="in"/><arg type="a{sv}" name="options" direction="in"/>
  <arg type="o" name="handle" direction="out"/></method>
 <property name="version" type="u" access="read"/>
</interface></node>"""

LOCAL = "/var/lib/pacman/local"
LICENSES = "/usr/share/licenses"
SPDX = "/usr/share/licenses/spdx"
OWN = "/usr/share/licenses/pocketarch-base/LICENSE"

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-legal.h"

void
gcc_test_setup (GccTest *t)
{
    GtkWidget *row = adw_action_row_new ();

    gtk_widget_set_visible (row, FALSE);
    gcc_test_add (t, row);
    if (gcc_test_param (t, "no_setup") == NULL)
        cc_plinius_legal_row_setup (ADW_ACTION_ROW (row));
}

static GtkWidget *
find_text_view (GtkWidget *w)
{
    if (GTK_IS_TEXT_VIEW (w))
        return w;
    for (GtkWidget *c = gtk_widget_get_first_child (w); c != NULL; c = gtk_widget_get_next_sibling (c)) {
        GtkWidget *hit = find_text_view (c);

        if (hit != NULL)
            return hit;
    }
    return NULL;
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "text")) {
        GtkWidget *view = find_text_view (GTK_WIDGET (adw_navigation_view_get_visible_page (t->nav)));
        GtkTextIter start, end;
        g_autofree char *text = NULL;

        if (view == NULL) {
            json_builder_add_null_value (result);
            return TRUE;
        }
        gtk_text_buffer_get_bounds (gtk_text_view_get_buffer (GTK_TEXT_VIEW (view)), &start, &end);
        text = gtk_text_buffer_get_text (gtk_text_view_get_buffer (GTK_TEXT_VIEW (view)), &start, &end, FALSE);
        json_builder_add_string_value (result, text);
        return TRUE;
    }
    if (g_str_equal (name, "page")) {
        json_builder_add_string_value (result,
                                       adw_navigation_page_get_title (adw_navigation_view_get_visible_page (t->nav)));
        return TRUE;
    }
    if (g_str_equal (name, "stack")) {
        /* The shown child of the list page's stack: loading, list, empty or error */
        GtkWidget *w = GTK_WIDGET (adw_navigation_view_get_visible_page (t->nav));
        GSList *todo = g_slist_prepend (NULL, w);

        w = NULL;
        while (todo != NULL && w == NULL) {
            GtkWidget *c0 = todo->data;

            todo = g_slist_delete_link (todo, todo);
            if (GTK_IS_STACK (c0))
                w = c0;
            for (GtkWidget *c = gtk_widget_get_first_child (c0); c != NULL; c = gtk_widget_get_next_sibling (c))
                todo = g_slist_append (todo, c);
        }
        g_slist_free (todo);
        if (w == NULL)
            json_builder_add_null_value (result);
        else
            json_builder_add_string_value (result, gtk_stack_get_visible_child_name (GTK_STACK (w)));
        return TRUE;
    }
    if (g_str_equal (name, "descriptions")) {
        /* The descriptions of the groups of the visible page, in order */
        GtkWidget *page = GTK_WIDGET (adw_navigation_view_get_visible_page (t->nav));
        GSList *todo = g_slist_prepend (NULL, page);

        json_builder_begin_array (result);
        while (todo != NULL) {
            GtkWidget *w = todo->data;
            GSList *children = NULL;

            todo = g_slist_delete_link (todo, todo);
            if (ADW_IS_PREFERENCES_GROUP (w) && adw_preferences_group_get_description (ADW_PREFERENCES_GROUP (w))
                && *adw_preferences_group_get_description (ADW_PREFERENCES_GROUP (w)) != '\0')
                json_builder_add_string_value (result,
                                               adw_preferences_group_get_description (ADW_PREFERENCES_GROUP (w)));
            for (GtkWidget *c = gtk_widget_get_first_child (w); c != NULL; c = gtk_widget_get_next_sibling (c))
                children = g_slist_prepend (children, c);
            todo = g_slist_concat (g_slist_reverse (children), todo);
        }
        json_builder_end_array (result);
        return TRUE;
    }
    if (g_str_equal (name, "page_new")) {
        /* The page on its own, outside a navigation view: activating its rows pushes nothing */
        GtkWidget *page = g_object_ref_sink (cc_plinius_legal_page_new ());

        json_builder_add_string_value (result, adw_navigation_page_get_title (ADW_NAVIGATION_PAGE (page)));
        g_object_unref (page);
        return TRUE;
    }
    return FALSE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    reps = [(f'#define {name} "{path}"', f'#define {name} "{{root}}{path}"')
            for name, path in (("PACMAN_LOCAL", LOCAL), ("LICENSES_DIR", LICENSES),
                               ("SPDX_DIR", SPDX), ("OWN_LICENSE", OWN))]
    # The defines are aligned with spaces in the source
    reps = [(old.replace("SPDX_DIR ", "SPDX_DIR     ").replace("OWN_LICENSE ", "OWN_LICENSE  "),
             new.replace("SPDX_DIR ", "SPDX_DIR     ").replace("OWN_LICENSE ", "OWN_LICENSE  "))
            for old, new in reps]
    reps.append(("#define MAX_TEXT (1024 * 1024)", "#define MAX_TEXT 64"))
    return build_panel(gcc_session, tmp_path_factory.mktemp("legal"), "legal",
                       ["cc-plinius-legal.c"], GLUE,
                       replacements={"cc-plinius-legal.c": reps})


class System:
    def __init__(self, root):
        self.root = root

    def path(self, path):
        return self.root / path.lstrip("/")

    def write(self, path, text="", data=None):
        f = self.path(path)
        f.parent.mkdir(parents=True, exist_ok=True)
        if data is not None:
            f.write_bytes(data)
        else:
            f.write_text(text)
        return f

    def clear(self):
        import shutil
        for d in list(self.root.iterdir()):
            shutil.rmtree(d) if d.is_dir() else d.unlink()

    def package(self, name, version, licenses=(), desc=None, url=None, base=None, files=None,
                raw=None):
        folder = f"{LOCAL}/{name}-{version}"
        if raw is not None:
            self.write(f"{folder}/desc", raw)
            return
        lines = ["%NAME%", name, "", "%VERSION%", version, ""]
        if base:
            lines += ["%BASE%", base, ""]
        if desc is not None:
            lines += ["%DESC%", desc, ""]
        if url is not None:
            lines += ["%URL%", url, ""]
        lines += ["%ARCH%", "aarch64", ""]
        if licenses:
            lines += ["%LICENSE%", *licenses, ""]
        self.write(f"{folder}/desc", "\n".join(lines) + "\n")
        if files is not None:
            self.write(f"{folder}/files", "%FILES%\n" + "".join(f + "\n" for f in files)
                       + "\n%BACKUP%\netc/x.conf\tabc\n")


@pytest.fixture
def system(program):
    s = System(program.root)
    s.clear()
    s.write(f"{LOCAL}/ALPM_DB_VERSION", "9\n")
    return s


@pytest.fixture
def world(gcc_world):
    gcc_world.service("session", PORTAL, PORTAL_PATH, PORTAL_XML, properties={"version": "uint32 5"})
    gcc_world.fake_bin.stub("pacman", 'if [ "$2" = pocketarch ]; then\n'
                            '  echo "pocketarch pocketarch-phoc 0.50.0-40 [installed]"\n'
                            '  echo "pocketarch bad"\n'
                            'elif [ "$2" = plinius ]; then\n'
                            '  echo "plinius plinius-device 1.0-125 [installed]"\n'
                            'else\n  exit 1\nfi')
    return gcc_world


def uris(world):
    return [c["args"][1] for c in world.calls(PORTAL, "OpenURI")]


OPEN = [settle(), click(type="AdwActionRow", text="Legal Notices"), settle(200)]
LIST = OPEN + [click(type="AdwActionRow", text="Packages and Licenses"),
               wait_for(type="GtkListView"), settle(200)]


def activate(n):
    return {"op": "action", "target": {"type": "GtkListView"}, "name": "list.activate-item",
            "value": f"uint32 {n}"}


def list_items(screen):
    """(name, subtitle) of the list's rows: a label followed by its dimmed subtitle"""
    labels = [n for n in screen.all() if n["type"] == "GtkLabel"]
    return [(a["text"], b["text"]) for a, b in zip(labels, labels[1:])
            if "dim-label" not in a.get("classes", []) and "dim-label" in b.get("classes", [])]


def list_names(screen):
    return [name for name, _ in list_items(screen)]


def list_subtitles(screen):
    return [subtitle for _, subtitle in list_items(screen)]


def test_row_at_end_of_about(world, program, system):
    r = world.run(program, [settle(), dump("about")])
    row = r.dump("about").one(type="AdwActionRow")
    assert (row["text"], row["subtitle"]) == ("Legal Notices", "Licenses and source code")


def test_row_hidden_until_set_up(world, program, system):
    r = world.run(program, [settle(), dump("about")], params={"no_setup": "1"})
    assert not r.dump("about").has(type="AdwActionRow")


def test_page_with_own_license_and_source(world, program, system):
    system.write(OWN, "MIT License\n\nCopyright (c) PocketArch\n")
    r = world.run(program, OPEN + [dump("legal"), call("page"), call("descriptions"),
                                   click(type="AdwActionRow", text="Source Code"), settle(200),
                                   click(type="AdwActionRow", text="License of PocketArch"), settle(200),
                                   call("page", label="text page"), call("text")])
    s = r.dump("legal")
    assert r.value("page") == "Legal Notices"
    own = s.within(type="AdwPreferencesGroup", text="PocketArch")
    assert [(n["text"], n.get("subtitle")) for n in own.find(type="AdwActionRow")] == [
        ("License of PocketArch", "MIT License"), ("Source Code", "github.com/misc-de/PocketArch")]
    assert s.has(type="AdwActionRow", text="Packages and Licenses",
                 subtitle="Every installed package with its license")
    descriptions = r.value("descriptions")
    assert descriptions[0].startswith("PocketArch is free software")
    assert "manufacturer" in descriptions[1]
    assert uris(world) == ["https://github.com/misc-de/PocketArch"]
    assert r.value("text page") == "License of PocketArch"
    assert r.value("text") == "MIT License\n\nCopyright (c) PocketArch\n"


def test_page_without_own_license_file(world, program, system):
    r = world.run(program, OPEN + [dump("legal")])
    own = r.dump("legal").within(type="AdwPreferencesGroup", text="PocketArch")
    assert [n["text"] for n in own.find(type="AdwActionRow")] == ["Source Code"]


def test_page_outside_a_navigation_view(world, program, system):
    r = world.run(program, [settle(), call("page_new")])
    assert r.value("page_new") == "Legal Notices"


def fill(system):
    system.package("zlib", "1:1.3.1-2", ["Zlib"], desc="Compression <library>", url="https://zlib.net",
                   files=["usr/", "usr/lib/libz.so", "usr/share/licenses/", "usr/share/licenses/zlib/",
                          "usr/share/licenses/zlib/LICENSE"])
    system.write(f"{LICENSES}/zlib/LICENSE", "zlib license text\n")
    system.package("pocketarch-phoc", "0.50.0-40", ["GPL-3.0-or-later", "MIT"], base="pocketarch-phoc",
                   desc="Compositor", url="https://phosh.mobi",
                   files=["usr/share/licenses/pocketarch-phoc/COPYING"])
    system.package("pocketarch-gnome-control-center-extra", "51.2.1-67", ["GPL-2.0-or-later"],
                   base="pocketarch-gnome-control-center", files=[])
    system.package("bash", "5.3-1", ["GPL-3.0-or-later WITH Bison-exception-2.2 AND (MIT OR ./x OR a/b)"],
                   url="")
    system.package("plinius-device", "1.0-125", [], desc="")
    system.package("broken", "1", raw="%NAME%\nbroken\n\n")
    system.write(f"{LOCAL}/empty-dir/.keep")
    system.write(f"{SPDX}/GPL-3.0-or-later.txt", "GPL text\n")
    system.write(f"{SPDX}/MIT.txt", "MIT text\n")
    system.write(f"{SPDX}/exceptions/Bison-exception-2.2.txt", "Bison text\n")


def test_list_of_packages(world, program, system):
    fill(system)
    r = world.run(program, LIST + [dump("list"), call("page")])
    s = r.dump("list")
    assert r.value("page") == "Packages and Licenses"
    assert list_names(s) == ["bash", "plinius-device", "pocketarch-gnome-control-center-extra",
                             "pocketarch-phoc", "zlib"]
    assert list_subtitles(s) == [
        "5.3-1 · GPL-3.0-or-later WITH Bison-exception-2.2 AND (MIT OR ./x OR a/b)", "1.0-125",
        "51.2.1-67 · GPL-2.0-or-later", "0.50.0-40 · GPL-3.0-or-later, MIT", "1:1.3.1-2 · Zlib"]
    assert world.fake_bin.calls("pacman") == [["-Sl", "pocketarch"], ["-Sl", "plinius"]]


def test_search_by_name_and_license(world, program, system):
    fill(system)
    r = world.run(program, LIST + [set_text("  ZLIB ", type="GtkSearchEntry"), settle(400), dump("zlib"),
                                   set_text("mit", type="GtkSearchEntry"), settle(400), dump("mit"),
                                   set_text("nothing-like-this", type="GtkSearchEntry"), settle(400),
                                   dump("none"),
                                   set_text("", type="GtkSearchEntry"), settle(400), dump("all")])
    assert list_names(r.dump("zlib")) == ["zlib"]
    assert list_names(r.dump("mit")) == ["bash", "pocketarch-phoc"]
    none = r.dump("none")
    assert none.has(type="AdwStatusPage", text="No Results Found")
    assert list_names(none) == []
    assert len(list_names(r.dump("all"))) == 5


def test_search_while_loading_waits_for_the_list(world, program, system):
    fill(system)
    world.fake_bin.stub("pacman", "sleep 1")
    r = world.run(program, OPEN + [click(type="AdwActionRow", text="Packages and Licenses"),
                                   # No settle: the spinner keeps the main loop busy until the list is read
                                   set_text("zlib", type="GtkSearchEntry"), call("stack"),
                                   wait_for(type="GtkListView", timeout=8000), settle(200), dump("list")])
    assert r.value("stack") == "loading"
    assert list_names(r.dump("list")) == ["zlib"]


def test_unreadable_database(world, program, system):
    import shutil
    shutil.rmtree(system.path(LOCAL))
    r = world.run(program, OPEN + [click(type="AdwActionRow", text="Packages and Licenses"),
                                   wait_for(type="AdwStatusPage"), dump("error")])
    assert r.dump("error").has(type="AdwStatusPage", text="The installed packages could not be read")


def test_leaving_while_loading(world, program, system):
    fill(system)
    world.fake_bin.stub("pacman", "sleep 1")
    r = world.run(program, OPEN + [click(type="AdwActionRow", text="Packages and Licenses"), settle(100),
                                   back(), settle(1500), call("page")])
    assert r.value("page") == "Legal Notices"
    assert not r.warnings()


def package_page(world, program, n, *extra):
    return world.run(program, LIST + [activate(n), settle(300), dump("package"), call("page"),
                                      call("descriptions"), *extra])


def test_page_of_a_foreign_package(world, program, system):
    fill(system)
    r = package_page(world, program, 4, click(type="AdwActionRow", text="Project Website"), settle(200),
                     click(type="AdwActionRow", text="zlib/LICENSE"), settle(300), call("page", label="text page"),
                     call("text"))
    s = r.dump("package")
    assert r.value("page") == "zlib"
    assert r.value("descriptions") == ["Compression &lt;library&gt;"]
    rows = [(n["text"], n.get("subtitle")) for n in s.find(type="AdwActionRow")]
    assert rows == [("Version", "1:1.3.1-2"), ("License", "Zlib"), ("Project Website", "https://zlib.net"),
                    ("zlib/LICENSE", None)]
    assert not s.has(type="AdwActionRow", text="Source and Our Changes")
    assert uris(world) == ["https://zlib.net"]
    assert r.value("text page") == "zlib/LICENSE"
    assert r.value("text") == "zlib license text\n"


def test_page_of_our_package_links_its_folder(world, program, system):
    fill(system)
    r = package_page(world, program, 3, click(type="AdwActionRow", text="Source and Our Changes"), settle(200),
                     click(type="AdwActionRow", text="MIT"), settle(300), call("text"))
    s = r.dump("package")
    assert s.has(type="AdwActionRow", text="Source and Our Changes",
                 subtitle="PKGBUILD and patches of PocketArch on GitHub")
    texts = s.within(type="AdwPreferencesGroup", text="License Texts")
    assert [(n["text"], n.get("subtitle")) for n in texts.find(type="AdwActionRow")] == [
        ("pocketarch-phoc/COPYING", None), ("GPL-3.0-or-later", "Standard text of this license"),
        ("MIT", "Standard text of this license")]
    assert uris(world) == ["https://github.com/misc-de/PocketArch/tree/main/pkgbuilds/pocketarch-phoc"]
    assert r.value("text") == "MIT text\n"


def test_missing_license_file_is_said(world, program, system):
    fill(system)
    r = package_page(world, program, 3, click(type="AdwActionRow", text="pocketarch-phoc/COPYING"),
                     settle(300), call("text"))
    assert r.value("text") == "This text could not be read."


def test_our_package_by_its_old_repo_and_base(world, program, system):
    fill(system)
    world.fake_bin.stub("pacman", 'if [ "$2" = pocketarch ]; then\n'
                        '  echo "pocketarch pocketarch-gnome-control-center-extra 51.2.1-67"\nfi')
    r = package_page(world, program, 2, click(type="AdwActionRow", text="Source and Our Changes"), settle(200))
    s = r.dump("package")
    assert s.has(type="AdwActionRow", text="No license text on this phone")
    assert uris(world) == ["https://github.com/misc-de/PocketArch/tree/main/pkgbuilds/pocketarch-gnome-control-center"]


def test_package_without_license_url_or_description(world, program, system):
    fill(system)
    r = package_page(world, program, 1)
    s = r.dump("package")
    assert [(n["text"], n.get("subtitle")) for n in s.find(type="AdwActionRow")] == [
        ("Version", "1.0-125"), ("License", "Unknown"), ("Source and Our Changes",
                                                         "PKGBUILD and patches of PocketArch on GitHub"),
        ("No license text on this phone", None)]


def test_standard_texts_and_exceptions(world, program, system):
    fill(system)
    r = package_page(world, program, 0, click(type="AdwActionRow", text="Bison-exception-2.2"), settle(300),
                     call("text"))
    s = r.dump("package")
    texts = s.within(type="AdwPreferencesGroup", text="License Texts")
    assert [n["text"] for n in texts.find(type="AdwActionRow")] == ["GPL-3.0-or-later", "Bison-exception-2.2",
                                                                      "MIT"]
    assert not s.has(type="AdwActionRow", text="Project Website")
    assert r.value("text") == "Bison text\n"


def test_long_and_broken_text_is_cut_and_made_valid(world, program, system):
    fill(system)
    system.write(f"{LICENSES}/zlib/LICENSE", data=b"ok \xff\xfe" + b"x" * 100)
    r = package_page(world, program, 4, click(type="AdwActionRow", text="zlib/LICENSE"), settle(500), call("text"))
    text = r.value("text")
    assert text.startswith("ok \ufffd")
    assert "\xff" not in text
    # The test program shows at most 64 bytes (MAX_TEXT)
    assert text == "ok \ufffd\ufffd" + "x" * 59
