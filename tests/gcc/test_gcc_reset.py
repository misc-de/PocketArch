# Reset Account and Reset Phone (cc-plinius-reset.c) on an account's page of Local Accounts: which
# rows show for whom, the page that says what goes, the request through pkexec request-reset
# (pocketarch-account; here a fake that records the call and writes the request file), Undo, and the
# restart through a fake logind. The account comes from a fake accountsservice.

import os
import shutil
from pathlib import Path

import pytest

from gcc_harness import (build_panel, call, click, dump, gcc_session, gcc_world, settle,  # noqa: F401
                         wait_for)

ACCOUNTS = "org.freedesktop.Accounts"
ACCOUNTS_PATH = "/org/freedesktop/Accounts"
IFACES = Path("/usr/share/dbus-1/interfaces")
LOGIN1 = "org.freedesktop.login1"
LOGIN1_PATH = "/org/freedesktop/login1"
LOGIN1_XML = """<node><interface name="org.freedesktop.login1.Manager">
 <method name="Reboot"><arg type="b" name="interactive" direction="in"/></method>
</interface></node>"""
HELPER = "/usr/lib/pocketarch-account/request-reset"
REQUEST = "/var/lib/plinius-account/reset"
ME = os.getuid()
OTHER = ME + 1
NOT_MAIN = 4242

GLUE = r'''
#include <stdlib.h>
#include <act/act.h>
#include "gcc_driver.h"
#include "cc-plinius-reset.h"

guint test_main_uid (void);
static guint main_uid;
static AdwPreferencesGroup *group;
static ActUser *user;

guint
test_main_uid (void)
{
    return main_uid;
}

void
gcc_test_setup (GccTest *t)
{
    ActUserManager *manager = act_user_manager_get_default ();
    gint64 end = g_get_monotonic_time () + 10 * G_USEC_PER_SEC;

    main_uid = atoi (gcc_test_param (t, "main"));
    user = act_user_manager_get_user (manager, "alice");
    while (!act_user_is_loaded (user) && g_get_monotonic_time () < end)
        if (!g_main_context_iteration (NULL, FALSE))
            g_usleep (1000);
    g_assert (act_user_is_loaded (user));

    group = ADW_PREFERENCES_GROUP (adw_preferences_group_new ());
    adw_preferences_group_set_separate_rows (group, TRUE);
    adw_preferences_page_add (t->page, group);
    cc_plinius_reset_update (group, user);
}

gboolean
gcc_test_call (GccTest *t, const char *name, JsonArray *args, JsonBuilder *result)
{
    if (g_str_equal (name, "update")) {
        /* As Settings does when the account changes */
        cc_plinius_reset_update (group, user);
        json_builder_add_null_value (result);
        return TRUE;
    }
    if (g_str_equal (name, "page")) {
        json_builder_add_string_value (result,
                                       adw_navigation_page_get_title (adw_navigation_view_get_visible_page (t->nav)));
        return TRUE;
    }
    if (g_str_equal (name, "group_visible")) {
        json_builder_add_boolean_value (result, gtk_widget_get_visible (GTK_WIDGET (group)));
        return TRUE;
    }
    if (g_str_equal (name, "leave")) {
        adw_navigation_view_pop_to_tag (t->nav, "test-panel");
        adw_preferences_page_remove (t->page, group);
        json_builder_add_null_value (result);
        return TRUE;
    }
    return FALSE;
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    if not (IFACES / f"{ACCOUNTS}.xml").exists():
        pytest.skip("no accountsservice interface files on the host")
    out = tmp_path_factory.mktemp("reset")
    reps = [(f'"{HELPER}"', f'"{{root}}{HELPER}"'), (f'"{REQUEST}"', f'"{{root}}{REQUEST}"')]
    return build_panel(gcc_session, out, "reset", ["cc-plinius-reset.c"], GLUE,
                       replacements={"cc-plinius-reset.c": reps}, pkgs=("accountsservice",),
                       flags=["-DMAIN_UID=test_main_uid()", "-include", str(_prototype(out))])


def _prototype(out):
    header = out / "main_uid.h"
    header.write_text("unsigned int test_main_uid (void);\n")
    return header


@pytest.fixture
def root(program):
    """The program's root, empty for each test, with an executable helper."""
    for d in list(program.root.iterdir()):
        shutil.rmtree(d) if d.is_dir() else d.unlink()
    helper = program.root / HELPER.lstrip("/")
    helper.parent.mkdir(parents=True)
    helper.write_text("#!/bin/sh\nexit 0\n")
    helper.chmod(0o755)
    return program.root


@pytest.fixture
def world(gcc_world, program):
    def show(steps, uid=ME, main=ME, local=True, homed=False, **kw):
        """The page of alice, whose user ID is uid; main is the phone's first user."""
        path = f"{ACCOUNTS_PATH}/User{uid}"
        gcc_world.service("system", ACCOUNTS, ACCOUNTS_PATH, (IFACES / f"{ACCOUNTS}.xml").read_text(),
                          replies={"ListCachedUsers": f"([objectpath '{path}'],)",
                                   "FindUserByName": f"(objectpath '{path}',)"},
                          properties={"DaemonVersion": "'23.13'"})
        gcc_world.service("system", ACCOUNTS, path, (IFACES / f"{ACCOUNTS}.User.xml").read_text(),
                          properties={"UserName": "'alice'", "RealName": "'Alice'", "Uid": f"uint64 {uid}",
                                      "HomeDirectory": "'/home/alice'", "LocalAccount": str(local).lower(),
                                      "UsesHomed": str(homed).lower()})
        return gcc_world.run(program, steps, params={"main": str(main)}, **kw)
    gcc_world.show = show
    return gcc_world


def pkexec(world, root, write=None, code=0, stderr=""):
    request = root / REQUEST.lstrip("/")
    lines = []
    if write is not None:
        lines.append(f"mkdir -p '{request.parent}'; printf '{write}' > '{request}'")
    elif code == 0:
        lines.append(f"rm -f '{request}'")
    if stderr:
        lines.append(f"printf '%s' '{stderr}' >&2")
    world.fake_bin.stub("pkexec", "\n".join([*lines, f"exit {code}"]))


def scheduled(root, text):
    f = root / REQUEST.lstrip("/")
    f.parent.mkdir(parents=True)
    f.write_text(text)


def rows(screen):
    return [t for t in ("Reset at the Next Restart", "Reset Account…", "Reset Phone…") if screen.has(text=t)]


ACCOUNT, PHONE, PENDING = "Reset Account…", "Reset Phone…", "Reset at the Next Restart"


@pytest.mark.parametrize("uid, main, shown", [
    (ME, ME, [ACCOUNT, PHONE]),          # the first user on their own page
    (ME, NOT_MAIN, [ACCOUNT]),           # anybody else on theirs
    (OTHER, ME, [ACCOUNT]),              # another account
    (OTHER, OTHER, []),                  # the first user's, seen by another one
])
def test_who_can_reset_what(world, root, uid, main, shown):
    r = world.show([settle(), dump("page"), call("group_visible"), call("update"), settle(), dump("again")],
                   uid=uid, main=main)
    assert rows(r.dump("page")) == rows(r.dump("again")) == shown
    # Without a row no gap
    assert r.value("group_visible") is bool(shown)
    assert not r.warnings()


@pytest.mark.parametrize("kw", [{"local": False}, {"homed": True}])
def test_only_local_accounts(world, root, kw):
    r = world.show([settle(), dump("page")], **kw)
    assert rows(r.dump("page")) == []


def test_nothing_without_the_helper(world, root):
    (root / HELPER.lstrip("/")).unlink()
    r = world.show([settle(), dump("page")])
    assert rows(r.dump("page")) == []


@pytest.mark.parametrize("text, uid, main, shown, subtitle", [
    (f"account {ME}\n", ME, ME, [PENDING, PHONE], "This account"),
    (f"account {ME}\n", ME, NOT_MAIN, [PENDING], "This account"),
    ("phone\n", ME, ME, [PENDING], "The whole phone"),
    ("phone\n", ME, NOT_MAIN, [ACCOUNT], None),
    (f"account {ME}1\n", ME, NOT_MAIN, [ACCOUNT], None),
    (f"account {ME}\naccount {OTHER}\n", OTHER, ME, [PENDING], "This account"),
])
def test_what_is_scheduled_shows(world, root, text, uid, main, shown, subtitle):
    scheduled(root, text)
    r = world.show([settle(), dump("page")], uid=uid, main=main)
    s = r.dump("page")
    assert rows(s) == shown
    if subtitle:
        assert s.one(type="AdwActionRow", text=PENDING)["subtitle"] == subtitle


@pytest.mark.parametrize("uid, row, button, command, write, after", [
    (ME, ACCOUNT, "Reset Account", ["own"], f"account {ME}\\n", [PENDING, PHONE]),
    (OTHER, ACCOUNT, "Reset Account", ["account", "alice"], f"account {OTHER}\\n", [PENDING]),
    (ME, PHONE, "Reset Phone", ["phone"], "phone\\n", [PENDING]),
])
def test_reset_and_restart(world, root, uid, row, button, command, write, after):
    pkexec(world, root, write=write)
    world.service("system", LOGIN1, LOGIN1_PATH, LOGIN1_XML)
    r = world.show([settle(), click(text=row, type="AdwButtonRow"), settle(400), call("page", label="opened"),
                    dump("explained"), click(text=button, type="AdwButtonRow"), wait_for(type="AdwAlertDialog"),
                    dump("asked"), click(type="GtkButton", text="Restart"), settle(400), call("page", label="back"),
                    dump("after")], uid=uid)
    assert r.value("opened") == button and r.value("back") == "Test Panel"
    explained = r.dump("explained").texts()
    assert "Deleted" in explained and "Kept" in explained
    assert world.fake_bin.calls("pkexec") == [[str(root) + HELPER, *command]]
    assert r.dump("asked").one(type="AdwAlertDialog")["text"] == "Restart Now?"
    assert [c["args"] for c in world.calls(LOGIN1, "Reboot")] == [[True]]
    assert rows(r.dump("after")) == after
    assert not r.warnings()


def confirm(*steps):
    return [settle(), click(text=ACCOUNT, type="AdwButtonRow"), settle(400),
            click(text="Reset Account", type="AdwButtonRow"), *steps]


def test_later_leaves_it_scheduled(world, root):
    pkexec(world, root, write=f"account {ME}\\n")
    world.service("system", LOGIN1, LOGIN1_PATH, LOGIN1_XML)
    r = world.show(confirm(wait_for(type="AdwAlertDialog"), click(type="GtkButton", text="Later"), settle(400),
                           dump("after")))
    assert not world.calls(LOGIN1)
    assert rows(r.dump("after")) == [PENDING, PHONE]


@pytest.mark.parametrize("code", [126, 127])
def test_no_pin_no_reset(world, root, code):
    pkexec(world, root, code=code)
    r = world.show(confirm(settle(400), call("page"), dump("after")))
    # Still on the page, without a word
    assert r.value("page") == "Reset Account"
    assert not r.dump("after").has(type="AdwAlertDialog")
    assert r.dump("after").one(text="Reset Account", type="AdwButtonRow").get("sensitive", True)


def test_a_failure_says_why(world, root):
    pkexec(world, root, code=1, stderr="only its owner can reset this account\n")
    r = world.show(confirm(wait_for(type="AdwAlertDialog"), dump("failed")))
    alert = r.dump("failed").one(type="AdwAlertDialog")
    assert (alert["text"], alert["subtitle"]) == ("Resetting failed", "only its owner can reset this account")


def test_a_refused_restart_says_why(world, root):
    pkexec(world, root, write=f"account {ME}\\n")
    world.service("system", LOGIN1, LOGIN1_PATH, LOGIN1_XML, replies={
        "Reboot": {"error": "org.freedesktop.DBus.Error.AccessDenied", "message": "Other users"}})
    r = world.show(confirm(wait_for(type="AdwAlertDialog"), click(type="GtkButton", text="Restart"),
                           wait_for(text="Restarting failed"), dump("failed")))
    assert any(a["subtitle"] == "Other users" for a in r.dump("failed").find(type="AdwAlertDialog"))


@pytest.mark.parametrize("uid, args", [(ME, ["cancel"]), (OTHER, ["cancel", "alice"])])
def test_undo(world, root, uid, args):
    scheduled(root, f"account {uid}\n")
    pkexec(world, root)
    r = world.show([settle(), click(type="GtkButton", text="Undo"), settle(400), dump("after")], uid=uid)
    assert world.fake_bin.calls("pkexec") == [[str(root) + HELPER, *args]]
    assert ACCOUNT in rows(r.dump("after")) and PENDING not in rows(r.dump("after"))
    assert not r.dump("after").has(type="AdwAlertDialog")


def test_a_failed_undo_says_why(world, root):
    scheduled(root, f"account {ME}\n")
    pkexec(world, root, code=1, stderr="no")
    r = world.show([settle(), click(type="GtkButton", text="Undo"), wait_for(type="AdwAlertDialog"), dump("failed")])
    assert r.dump("failed").one(type="AdwAlertDialog")["text"] == "Undoing failed"
    assert PENDING in rows(r.dump("failed"))


def test_leaving_the_page_while_the_pin_is_asked(world, root):
    world.fake_bin.stub("pkexec", "sleep 0.4")
    r = world.show(confirm(call("leave"), settle(900), dump("after")))
    assert not r.warnings()
