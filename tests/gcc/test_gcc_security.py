# Device Security (cc-plinius-security.c): the checks of the panel's page from the files the
# system keeps (all of them in the program's root in tmp), the connections from a fake
# plinius-netlogd (org.plinius.NetLog1, interface from its C source), the known vulnerabilities
# from cve.json, the boot chain alarm with "Accept Changes" through a fake pkexec, the access
# control page with the mode per service (plinius-apparmor-set through a fake pkexec; how the page
# reads the owner's choices is checked against plinius-apparmor-load's own choice()), and the
# switch "Forward Between Networks" (plinius-forward-set through a fake pkexec; how the real tool
# reads its file is checked against its own get()).

import getpass
import json
import re
import subprocess
import time

import pytest

from conftest import PKG
from gcc_harness import (build_panel, click, dump, gcc_session, gcc_world, interface_xml,  # noqa: F401
                         push, select, set_active, settle, wait_for)

NETLOG = "org.plinius.NetLog1"
NETLOG_PATH = "/org/plinius/NetLog1"
NETLOG_XML = interface_xml(PKG / "pocketarch-netlog" / "plinius-netlogd.c", NETLOG)
PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_XML = """<node><interface name="org.freedesktop.portal.OpenURI">
 <method name="OpenURI"><arg type="s" name="parent_window" direction="in"/>
  <arg type="s" name="uri" direction="in"/><arg type="a{sv}" name="options" direction="in"/>
  <arg type="o" name="handle" direction="out"/></method>
 <property name="version" type="u" access="read"/>
</interface></node>"""

PATHS = ["/var/lib/plinius-security/lock", "/usr/bin/plinius-encrypt",
         "/var/lib/plinius-crypt/strength", "/run/plinius-bootcheck", "/usr/bin/plinius-bootcheck",
         "/usr/lib/security/pam_plinius_pinguard.so", "/etc/plinius-pinguard/enabled",
         "/var/lib/plinius-cve/cve.json", "/sys/kernel/security/lsm", "/sys/fs/selinux/enforce",
         "/sys/kernel/security/apparmor/profiles",
         "/sys/kernel/security/apparmor/policy/profiles",
         "/usr/share/plinius-apparmor/expected", "/etc/pam.d/phosh", "/etc/pacman.conf",
         "/usr/lib/plinius-forward/plinius-forward-set", "/etc/plinius-forward.conf",
         "/etc/plinius-apparmor/modes", "/etc/plinius-apparmor/off", "/etc/plinius-apparmor/next", "/usr/share/plinius-apparmor/units",
         "/usr/lib/plinius-apparmor/plinius-apparmor-set"]

GLUE = r'''
#include "gcc_driver.h"
#include "cc-plinius-security.h"

/* The pages of cc-security-panel.c the checks lead to, as stand-ins */
static void
add_stand_in (GccTest *t, const char *tag, const char *title)
{
    GtkWidget *label = gtk_label_new (title);

    cc_panel_add_subpage (t->panel, tag, adw_navigation_page_new_with_tag (label, title, tag));
}

void
gcc_test_setup (GccTest *t)
{
    add_stand_in (t, "lock", "Lock & Unlock");
    add_stand_in (t, "encryption", "Encryption Page");
    cc_plinius_security_setup_panel (t->panel);
}
'''


@pytest.fixture(scope="module")
def program(gcc_session, tmp_path_factory):
    reps = [(f'"{p}', f'"{{root}}{p}') for p in PATHS]
    return build_panel(gcc_session, tmp_path_factory.mktemp("security"), "security",
                       ["cc-plinius-security.c"], GLUE,
                       replacements={"cc-plinius-security.c": reps})


class System:
    """The files the checks read, in the program's root."""

    def __init__(self, root):
        self.root = root

    def write(self, path, text="", mode=0o644):
        f = self.root / path.lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        f.chmod(mode)
        return f

    def remove(self, path):
        f = self.root / path.lstrip("/")
        if f.is_dir():
            import shutil
            shutil.rmtree(f)
        elif f.exists() or f.is_symlink():
            f.unlink()

    def clear(self):
        import shutil
        for d in list(self.root.iterdir()):
            shutil.rmtree(d) if d.is_dir() else d.unlink()

    def good(self):
        """Everything rated good."""
        self.clear()
        self.write(f"/var/lib/plinius-security/lock/{getpass.getuser()}", "level=very-strong\nkind=password\n")
        self.write("/usr/lib/security/pam_plinius_pinguard.so")
        self.write("/etc/pam.d/phosh", "auth required pam_plinius_pinguard.so\n")
        self.write("/etc/plinius-pinguard/enabled")
        self.encryption("encrypted", "level=good\n")
        self.write("/usr/bin/plinius-bootcheck", "#!/bin/sh\n", 0o755)
        self.write("/run/plinius-bootcheck/done")
        self.write("/etc/pacman.conf", "[options]\nSigLevel = Required DatabaseOptional\n")
        self.write("/sys/kernel/security/lsm", "capability,landlock,apparmor\n")
        self.write("/sys/kernel/security/apparmor/profiles", "plinius.cupsd (enforce)\nplinius.ofono (enforce)\n")
        self.write("/usr/share/plinius-apparmor/expected", "plinius.cupsd\nplinius.ofono\n")
        self.write("/var/lib/plinius-cve/cve.json", json.dumps({"checked": 1767323040, "issues": []}))

    def encryption(self, state, strength=None):
        self.write("/usr/bin/plinius-encrypt", f"#!/bin/sh\n[ \"$1\" = --status ] && echo {state}\n", 0o755)
        if strength is None:
            self.remove("/var/lib/plinius-crypt/strength")
        else:
            self.write("/var/lib/plinius-crypt/strength", strength)


@pytest.fixture
def system(program):
    s = System(program.root)
    s.good()
    return s


def netlog(world, summary="(uint32 23, uint32 9, uint32 4, uint32 2)", query=None, own=True):
    replies = {"Summary": summary}
    if query is not None:
        replies["Query"] = query
    world.service("system", NETLOG, NETLOG_PATH, NETLOG_XML, replies=replies, own=own)


def checks(screen):
    group = screen.within(type="AdwPreferencesGroup", text="Checks")
    out = {}
    for row in group.find(type="AdwActionRow"):
        icons = [c for c in row.get("children", []) if c["type"] == "GtkImage"]
        out[row["text"]] = (row["subtitle"], icons[0]["icon"] if icons else None)
    return out


def overall(screen):
    row = screen.find(type="AdwActionRow")[0]
    return row["text"], row["subtitle"]


GOOD = "object-select-symbolic"
WARN = "dialog-warning-symbolic"
BAD = "dialog-error-symbolic"
INFO = "dialog-information-symbolic"


def test_all_good_is_protected(program, gcc_world, system):
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    s = r.dump("main")
    assert overall(s) == ("Protected", "All checks below are fine.")
    assert checks(s) == {
        "Screen Lock": ("Very good: at least 12 characters of at least three kinds (lower case, upper case, digits, symbols).", GOOD),
        "Encryption": ("Encrypted with a strong password.", GOOD),
        "Boot Chain": ("Bootloader, kernel and ramdisk are unchanged since the last accepted state.", GOOD),
        "Software Sources": ("Updates are only installed with a valid signature.", GOOD),
        "Access Control": ("AppArmor confines 2 services of the network and the radio.", GOOD),
        # Information only, it does not count
        "Bootloader": ("Unlocked, so that this system can start. Whoever has the phone in hand can "
                       "start a different system; the encryption keeps the data safe, the boot chain "
                       "check notices changes.", INFO),
    }
    assert s.one(type="AdwActionRow", text="Known Vulnerabilities")["subtitle"] == (
        "No known vulnerabilities in the installed packages.")
    assert s.one(type="AdwActionRow", text="Connections")["subtitle"] == (
        "Last hour, internet: 23 connections · 9 destinations · 4 apps")
    # The last hour (asked when the page is made and again when it shows)
    assert {tuple(c["args"]) for c in gcc_world.calls(NETLOG, "Summary")} == {(3600,)}
    assert not r.warnings()


MIN_PIN = ("Minimum: a PIN of at least 6 digits. Digits and letters mixed, from 8 characters, are "
           "good.")
MIN_PASSWORD = ("Minimum: as hard to guess as a PIN of 6 digits. Digits and letters mixed, from 8 "
                "characters, are good.")
NO_WAIT = " Wrong tries do not make the lock screen wait, a short PIN can be guessed by trying."


@pytest.mark.parametrize("files, subtitle, icon", [
    ({"pattern": True}, "Unlock pattern of at least 6 points.", GOOD),
    ({"level": None}, "The PIN is not rated yet. Set it again to rate it.", WARN),
    ({"level": "weak"}, "The PIN is shorter than 6 digits. Choose a longer one.", BAD),
    ({"level": "weak", "kind": "pin"}, "The PIN is shorter than 6 digits. Choose a longer one.", BAD),
    ({"level": "weak", "kind": "password"}, "The password is easy to guess. Choose a longer one.", BAD),
    ({"level": "something-else"}, "The PIN is shorter than 6 digits. Choose a longer one.", BAD),
    # Six digits are the minimum, not good: good needs digits and letters mixed
    ({"level": "minimum", "kind": "pin"}, MIN_PIN, GOOD),
    ({"level": "minimum", "kind": "password"}, MIN_PASSWORD, GOOD),
    # "good" of plinius-security before 0.1-24 meant six digits or as hard to guess
    ({"level": "good"}, MIN_PIN, GOOD),
    ({"level": "good", "kind": "password"}, MIN_PASSWORD, GOOD),
    ({"level": "strong", "kind": "password"}, "Good: digits and letters mixed, at least 8 characters.", GOOD),
    ({"level": "very-strong", "kind": "password"},
     "Very good: at least 12 characters of at least three kinds (lower case, upper case, digits, "
     "symbols).", GOOD),
    ({"level": "very-strong", "kind": "password", "pinguard": False},
     "Very good: at least 12 characters of at least three kinds (lower case, upper case, digits, "
     "symbols)." + NO_WAIT, WARN),
    ({"level": "minimum", "pinguard": False}, MIN_PIN + NO_WAIT, WARN),
    ({"level": "weak", "pinguard": False},
     "The PIN is shorter than 6 digits. Choose a longer one. Wrong tries do not make the lock "
     "screen wait, a short PIN can be guessed by trying.", BAD),
    ({"level": "good", "phosh": "auth required pam_unix.so\n"},
     MIN_PIN + NO_WAIT, WARN),
    ({"level": "good", "enabled": False},
     MIN_PIN + NO_WAIT, WARN),
])
def test_screen_lock(program, gcc_world, system, files, subtitle, icon):
    lock = f"/var/lib/plinius-security/lock/{getpass.getuser()}"
    if files.get("pattern"):
        (gcc_world.home / ".config/plinius").mkdir(parents=True)
        (gcc_world.home / ".config/plinius/unlock-pattern").write_text("x")
    if "level" in files:
        if files["level"] is None:
            system.remove(lock)
        else:
            kind = f"kind={files['kind']}\n" if "kind" in files else ""
            system.write(lock, f"level={files['level']}\n{kind}")
    if files.get("pinguard") is False:
        system.remove("/usr/lib/security/pam_plinius_pinguard.so")
    if "phosh" in files:
        system.write("/etc/pam.d/phosh", files["phosh"])
    if files.get("enabled") is False:
        system.remove("/etc/plinius-pinguard/enabled")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Screen Lock"] == (subtitle, icon)


@pytest.mark.parametrize("state, strength, subtitle, icon", [
    (None, None, "Not available: pocketarch-crypt is not installed. Whoever has the phone in hand can "
     "read its data.", BAD),
    ("off", None, "Not encrypted. Whoever has the phone in hand can read its data.", BAD),
    ("requested", None, "Encryption at the next restart. Until then the data can be read.", WARN),
    ("unsupported", None, "Not encrypted, and this system cannot be encrypted: it does not start "
     "with the encryption support.", BAD),
    ("encrypted", None, "Encrypted. The password is not rated yet. Change it once to rate it.", WARN),
    ("encrypted", "level=fair\n", "Encrypted, but the password could be found with enough "
     "computing power. Choose 12 or more mixed characters or 5 random words.", WARN),
    ("encrypted", "level=weak\ndictionary=word\n", "Encrypted, but the password is a dictionary "
     "word or close to one. Change the password.", BAD),
    ("encrypted", "level=weak\n", "Encrypted, but the password is too short or too simple. Change "
     "the password.", BAD),
])
def test_encryption(program, gcc_world, system, state, strength, subtitle, icon):
    if state is None:
        system.remove("/usr/bin/plinius-encrypt")
    else:
        system.encryption(state, strength)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Encryption"] == (subtitle, icon)


@pytest.mark.parametrize("changed, subtitle, icon", [
    (None, "Not checked at this start yet.", WARN),
    ("\n  \n", "Not checked at this start yet.", WARN),
    ("/dev/disk/by-partlabel/boot_b\n/dev/disk/by-partlabel/lk_a\n",
     "Tampering detected: Kernel (boot_b), Bootloader (lk_a) changed since the last accepted state.", BAD),
    ("abm:/db/entries/plinius.conf\nabm:/kernel-b\n/dev/disk/by-partlabel/vbmeta_system_a\n"
     "/dev/disk/by-partlabel/init_boot\n/dev/disk/by-partlabel/userdata\n",
     "Tampering detected: Boot menu entry “plinius”, Boot menu card: /kernel-b, Boot Verification "
     "Data (vbmeta_system_a), Ramdisk (init_boot), /dev/disk/by-partlabel/userdata changed since "
     "the last accepted state.", BAD),
    # The findings of plinius-bootcheck that are no paths
    ("luks:token\nramdisk:prompt\nboot:slot\n",
     "Tampering detected: Check data of the password prompt, Password prompt, Active slot (the phone "
     "started from the other one) changed since the last accepted state.", BAD),
])
def test_boot_chain(program, gcc_world, system, changed, subtitle, icon):
    system.remove("/run/plinius-bootcheck/done")
    if changed is not None:
        system.write("/run/plinius-bootcheck/changed", changed)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Boot Chain"] == (subtitle, icon)


def test_no_boot_check_no_row(program, gcc_world, system):
    system.remove("/usr/bin/plinius-bootcheck")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert "Boot Chain" not in checks(r.dump("main"))


@pytest.mark.parametrize("conf, subtitle, icon", [
    (None, "The package settings cannot be read.", WARN),
    ("[options]\nSigLevel = Never\n", "Packages without a valid signature are accepted (SigLevel in "
     "/etc/pacman.conf).", BAD),
    ("[core]\n  SigLevel = PackageOptional\n", "Packages without a valid signature are accepted "
     "(SigLevel in /etc/pacman.conf).", BAD),
    ("[options]\nSigLevel = Required DatabaseOptional\n# SigLevel = Never\n",
     "Updates are only installed with a valid signature.", GOOD),
])
def test_software_sources(program, gcc_world, system, conf, subtitle, icon):
    if conf is None:
        system.remove("/etc/pacman.conf")
    else:
        system.write("/etc/pacman.conf", conf)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Software Sources"] == (subtitle, icon)


def test_a_commented_never_is_no_weak_siglevel(program, gcc_world, system):
    system.write("/etc/pacman.conf", "[options]\n#SigLevel = Never\nSigLevel = Required\n"
                                     "LocalFileSigLevel = Optional\n")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Software Sources"][1] == GOOD


@pytest.mark.parametrize("siglevel", ["PackageOptional DatabaseOptional", "Optional DatabaseOptional"])
def test_optional_package_signatures_are_weak_even_with_optional_databases(program, gcc_world, system,
                                                                          siglevel):
    system.write("/etc/pacman.conf", f"[options]\nSigLevel = {siglevel}\n")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Software Sources"][1] == BAD


# Each word for packages and databases or, with Package/Database in front, for one of them; the
# last word for packages counts (as in pacman)
@pytest.mark.parametrize("line, icon", [
    ("SigLevel = DatabaseNever", GOOD),
    ("SigLevel = PackageNever DatabaseRequired", BAD),
    ("SigLevel = Optional PackageRequired", GOOD),
    ("SigLevel = PackageRequired Never", BAD),
    ("SigLevel=Never", BAD),
    ("SigLevel =\tRequired\tPackageOptional", BAD),
    ("SigLevel = Required TrustAll", GOOD),
    ("SigLevel", GOOD),
])
def test_siglevel_words(program, gcc_world, system, line, icon):
    system.write("/etc/pacman.conf", f"[options]\n{line}\n")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Software Sources"][1] == icon


def access(system, lsm=None, profiles=None, expected=None, enforce=None, policy=None):
    for p in ("/sys/kernel/security/lsm", "/sys/kernel/security/apparmor/profiles",
              "/usr/share/plinius-apparmor/expected", "/sys/fs/selinux/enforce",
              "/sys/kernel/security/apparmor/policy/profiles"):
        system.remove(p)
    if lsm is not None:
        system.write("/sys/kernel/security/lsm", lsm)
    if profiles is not None:
        system.write("/sys/kernel/security/apparmor/profiles", profiles)
    if expected is not None:
        system.write("/usr/share/plinius-apparmor/expected", expected)
    if enforce is not None:
        system.write("/sys/fs/selinux/enforce", enforce)
    for i, (name, mode) in enumerate(policy or []):
        if name is not None:
            system.write(f"/sys/kernel/security/apparmor/policy/profiles/{name}.{i}/name", f"{name}\n")
        if mode is not None:
            system.write(f"/sys/kernel/security/apparmor/policy/profiles/{name}.{i}/mode", f"{mode}\n")


@pytest.mark.parametrize("kw, subtitle, icon", [
    ({}, "No access control. A program that is taken over can reach everything its user can.", BAD),
    ({"lsm": "capability,selinux\n", "enforce": "1"}, "SELinux enforces its policy.", GOOD),
    ({"lsm": "selinux,apparmor\n", "enforce": "0"}, "SELinux is on but only logs.", WARN),
    ({"lsm": "selinux\n"}, "SELinux is on but only logs.", WARN),
    ({"lsm": "apparmor\n", "profiles": "", "expected": "plinius.a\n"},
     "AppArmor is on, but no program is confined yet.", WARN),
    ({"lsm": "apparmor\n", "profiles": "plinius.a (enforce)\nplinius.b (complain)\n",
      "expected": "plinius.a\nplinius.b\n"},
     "AppArmor confines 1 service; more only log what they do.", WARN),
    ({"lsm": "apparmor\n", "profiles": "plinius.a (enforce)\nplinius.b (enforce)\n",
      "expected": "plinius.a\nplinius.b\nplinius.c\n"},
     "AppArmor confines 2 services; more only log what they do.", WARN),
    ({"lsm": "apparmor\n", "profiles": "plinius.b (complain)\n", "expected": "plinius.b\n"},
     "AppArmor watches 1 service without blocking it yet.", WARN),
    ({"lsm": "apparmor\n", "profiles": "plinius.a (complain)\nplinius.b (complain)\n(nameless)\nbroken\n",
      "expected": "plinius.a\n\nplinius.b\n"},
     "AppArmor watches 2 services without blocking them yet.", WARN),
    ({"lsm": "apparmor\n", "profiles": "plinius.a (enforce)\n", "expected": "plinius.a\n"},
     "AppArmor confines 1 service of the network and the radio.", GOOD),
    # As a user: the profiles directory instead of the root-only file
    ({"lsm": "apparmor\n", "expected": "plinius.a\nplinius.b\n",
      "policy": [("plinius.a", "enforce"), ("plinius.b", "enforce"), ("other", None), (None, "x")]},
     "AppArmor confines 2 services of the network and the radio.", GOOD),
])
def test_access_control(program, gcc_world, system, kw, subtitle, icon):
    access(system, **kw)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert checks(r.dump("main"))["Access Control"] == (subtitle, icon)


def test_access_control_page_lists_the_profiles_of_an_older_package(program, gcc_world, system):
    # plinius-apparmor without plinius-apparmor-set: the modes, nothing to choose
    access(system, lsm="apparmor\n", expected="plinius.cupsd\nplinius.ofono\nplinius.mm\nother\n",
           profiles="plinius.cupsd (enforce)\nplinius.ofono (complain)\nother (kill)\n")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Access Control"),
                                settle(), dump("mac")])
    page = r.dump("mac").within(type="AdwNavigationPage", tag="plinius-access-control")
    assert page.one(type="AdwActionRow", text="In the Kernel")["subtitle"] == "AppArmor"
    profiles = page.within(type="AdwPreferencesGroup", text="Profiles")
    assert [(x["text"], x["subtitle"]) for x in profiles.find(type="AdwActionRow")] == [
        ("cupsd", "Enforced"), ("ofono", "Logging only"), ("mm", "Not loaded"), ("other", "kill")]


@pytest.mark.parametrize("kw, what", [({"lsm": "selinux\n", "enforce": "1"}, "SELinux, enforcing"),
                                      ({"lsm": "selinux\n", "enforce": "0"}, "SELinux, only logging"),
                                      ({}, "None")])
def test_access_control_page_without_apparmor(program, gcc_world, system, kw, what):
    access(system, **kw)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Access Control"),
                                settle(), dump("mac")])
    page = r.dump("mac").within(type="AdwNavigationPage", tag="plinius-access-control")
    assert page.one(type="AdwActionRow", text="In the Kernel")["subtitle"] == what
    assert not page.has(type="AdwPreferencesGroup", text="Profiles")


@pytest.mark.parametrize("row, page", [("Screen Lock", "Lock & Unlock"),
                                       ("Encryption", "Encryption Page")])
def test_checks_lead_to_their_pages(program, gcc_world, system, row, page):
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text=row), settle(), dump("page")])
    assert r.dump("page").has(type="AdwNavigationPage", text=page)


def test_rows_without_a_page_do_nothing(program, gcc_world, system):
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Bootloader"), settle(),
                                dump("page")])
    assert r.dump("page").has(type="GccTestPanel", tag="test-panel")


def test_the_worst_check_decides(program, gcc_world, system):
    system.remove(f"/var/lib/plinius-security/lock/{getpass.getuser()}")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("warn")])
    assert overall(r.dump("warn")) == (
        "Needs Attention", "Nothing is open, but some of the checks below could be better.")
    system.encryption("off")
    r = gcc_world.run(program, [settle(), dump("bad")])
    assert overall(r.dump("bad")) == (
        "At Risk", "Some of the checks below leave the phone's data open. The red rows say what to "
        "change.")


def test_checks_are_read_again_on_showing(program, gcc_world, system):
    netlog(gcc_world)
    lock = program.root / "var/lib/plinius-security/lock" / getpass.getuser()
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Access Control"), settle(),
                                {"op": "write_file", "path": str(lock), "text": "level=weak\n"},
                                {"op": "back"}, settle(), dump("again")])
    assert checks(r.dump("again"))["Screen Lock"][1] == BAD
    # Made, shown, shown again
    assert len(gcc_world.calls(NETLOG, "Summary")) == 3


def test_without_the_recording_service(program, gcc_world, system):
    netlog(gcc_world, own=False)
    r = gcc_world.run(program, [settle(), dump("main"), push("plinius-connections"), settle(),
                                dump("conn")])
    assert r.dump("main").one(type="AdwActionRow", text="Connections")["subtitle"] == (
        "Not recorded: the recording service is not running.")
    page = r.dump("conn").within(type="AdwNavigationPage", tag="plinius-connections")
    assert page.has(type="AdwActionRow",
                    text="Connections are not recorded: the recording service is not running.")


def test_summary_in_the_singular(program, gcc_world, system):
    netlog(gcc_world, summary="(uint32 1, uint32 1, uint32 1, uint32 0)")
    r = gcc_world.run(program, [settle(), dump("main")])
    assert r.dump("main").one(type="AdwActionRow", text="Connections")["subtitle"] == (
        "Last hour, internet: 1 connection · 1 destination · 1 app")


# ----- Connections -----

def conn(app, exe, proto, port, addr, host, scope, count, last=1767323040):
    return (f"({app!r}, {exe!r}, uint32 {proto}, uint16 {port}, {addr!r}, {host!r}, uint32 {scope}, "
            f"uint32 {count}, int64 {last - 60}, int64 {last})")


def test_connections_by_app_internet_and_local(program, gcc_world, system):
    (gcc_world.data_dir / "applications" / "org.mozilla.firefox.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Firefox\nExec=/bin/true\nIcon=firefox\n")
    rows = [conn("org.mozilla.firefox", "/usr/lib/firefox/firefox", 6, 443, "192.0.2.10", "example.org", 2, 5),
            conn("org.mozilla.firefox", "/usr/lib/firefox/firefox", 17, 443, "192.0.2.11", "", 2, 1),
            conn("service:NetworkManager", "/usr/bin/NetworkManager", 17, 53, "192.168.1.1", "", 1, 9),
            conn("session", "/usr/bin/ssh", 6, 22, "192.0.2.20", "host.example", 2, 1),
            conn("session", "/usr/bin/curl", 1, 0, "192.0.2.21", "", 2, 1),
            conn("android", "/vendor/bin/x", 58, 0, "fe80::1", "", 1, 2),
            conn("unknown", "/opt/y", 99, 1, "192.0.2.22", "", 2, 1),
            conn("org.Example.Gone", "/usr/bin/gone", 6, 80, "192.0.2.23", "", 2, 1)]
    netlog(gcc_world, query=f"([{', '.join(rows)}],)")
    r = gcc_world.run(program, [settle(), push("plinius-connections"), settle(), dump("conn")])
    page = r.dump("conn").within(type="AdwNavigationPage", tag="plinius-connections")
    internet = page.within(type="AdwPreferencesGroup", text="Internet")
    groups = [(g["text"], g["subtitle"]) for g in internet.find(type="AdwExpanderRow")]
    assert groups == [
        ("Firefox", "6 connections · 2 destinations"),
        ("/opt/y", "Program · 1 connection · 1 destination"),
        ("/usr/bin/curl", "Program · 1 connection · 1 destination"),
        ("/usr/bin/ssh", "Program · 1 connection · 1 destination"),
        ("org.Example.Gone", "1 connection · 1 destination"),
    ]
    lan = page.within(type="AdwPreferencesGroup", text="Local Network")
    assert [(g["text"], g["subtitle"]) for g in lan.find(type="AdwExpanderRow")] == [
        ("NetworkManager", "Service · 9 connections · 1 destination"),
        ("Android Container", "Vendor services of the phone · 2 connections · 1 destination")]
    assert [c["args"] for c in gcc_world.calls(NETLOG, "Query")] == [[3600]]


def test_destinations_of_an_app(program, gcc_world, system):
    rows = [conn("org.mozilla.firefox", "/usr/lib/firefox/firefox", 6, 443, "192.0.2.10", "example.org", 2, 5),
            conn("org.mozilla.firefox", "/usr/lib/firefox/firefox", 17, 443, "192.0.2.11", "", 2, 1)]
    netlog(gcc_world, query=f"([{', '.join(rows)}],)")
    r = gcc_world.run(program, [settle(), push("plinius-connections"), settle(),
                                set_active(True, type="AdwExpanderRow", text="org.mozilla.firefox"),
                                settle(), dump("open")])
    page = r.dump("open").within(type="AdwNavigationPage", tag="plinius-connections")
    dest = [(x["text"], x["subtitle"]) for x in page.find(type="AdwActionRow")
            if x["text"] != "org.mozilla.firefox"]
    assert dest == [
        ("example.org", "192.0.2.10 · TCP 443 · /usr/lib/firefox/firefox · 5 times, last 01/02/26 03:04"),
        ("192.0.2.11", "UDP 443 · /usr/lib/firefox/firefox · 1 time, last 01/02/26 03:04")]


def test_no_connections_in_the_range(program, gcc_world, system):
    netlog(gcc_world, query="(@a(ssuqssuuxx) [],)")
    r = gcc_world.run(program, [settle(), push("plinius-connections"), settle(),
                                select(name="1w", type="AdwToggleGroup"), settle(), dump("conn")])
    page = r.dump("conn").within(type="AdwNavigationPage", tag="plinius-connections")
    assert page.has(type="AdwActionRow", text="No connections in this time.")
    assert [c["args"] for c in gcc_world.calls(NETLOG, "Query")] == [[3600], [604800]]
    assert page.one(type="AdwToggleGroup")["toggles"] == ["15 min", "30 min", "1 h", "Day", "Week"]


# ----- Known vulnerabilities -----

def cve_file(system, data):
    system.write("/var/lib/plinius-cve/cve.json", json.dumps(data) if not isinstance(data, str) else data)


def issue(cve, severity="Medium", status=None, package="openssl", installed="3.0-1", group="AVG-1",
          type_="arbitrary code execution", fixed=None, affected=None, note=None):
    i = {"cve": cve, "severity": severity, "package": package, "installed": installed,
         "group": group, "type": type_}
    if fixed:
        i["fixed"] = fixed
    if affected:
        i["affected"] = affected
    if status:
        i["assessment"] = {"status": status, **({"note": note} if note else {})}
    return i


@pytest.mark.parametrize("data, subtitle, icon", [
    (None, "Not checked yet. The list is loaded four times a day.", WARN),
    ("not json", "Not checked yet. The list is loaded four times a day.", WARN),
    ({"issues": []}, "No known vulnerabilities in the installed packages.", GOOD),
    # One assessed as no concern for this phone is not counted
    ({"issues": [issue("CVE-1", "High", "affected"), issue("CVE-2"), issue("CVE-3", status="not_affected")]},
     "2 known vulnerabilities in installed packages, 1 not assessed", BAD),
    ({"issues": [issue("CVE-1", "Low", "mitigated")]},
     "1 known vulnerability in installed packages, 0 not assessed", WARN),
    ({"issues": [issue("CVE-3", status="fixed")]},
     "No known vulnerabilities in the installed packages.", GOOD),
    ({"issues": [], "kernel": {"cves": {"issues": [issue("CVE-9", "High", "not_affected")]}}},
     "No known vulnerabilities in the installed packages.", GOOD),
    ({"issues": [], "kernel": {"cves": {"issues": [issue("CVE-9", "High", "affected")]}}},
     "1 known vulnerability (0 in installed packages, 1 in the kernel), 0 not assessed",
     WARN),
])
def test_vulnerabilities_row(program, gcc_world, system, data, subtitle, icon):
    if data is None:
        system.remove("/var/lib/plinius-cve/cve.json")
    else:
        cve_file(system, data)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    row = r.dump("main").one(type="AdwActionRow", text="Known Vulnerabilities")
    icons = [c["icon"] for c in row["children"] if c["type"] == "GtkImage"]
    assert (row["subtitle"], icons[0]) == (subtitle, icon)


def test_vulnerabilities_page_sorted_by_assessment_and_severity(program, gcc_world, system):
    cve_file(system, {"checked": 1767323040, "downloaded": 1767323040, "issues": [
        issue("CVE-2026-0001", "Low", "affected", fixed="3.1-1", note="Reachable from the network."),
        issue("CVE-2026-0002", "Critical", "mitigated", affected="3.0-1"),
        issue("CVE-2026-0003", "Unknown", type_="unknown", group="", installed=None),
        issue("CVE-2026-0004", "High", "not_affected"),
        issue("CVE-2026-0005", "High", "fixed"),
        issue("XSA-7", "Medium")]})
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), push("plinius-vulnerabilities"), settle(), dump("vuln")])
    page = r.dump("vuln").within(type="AdwNavigationPage", tag="plinius-vulnerabilities")
    assert page.one(type="AdwActionRow", text="Last Checked")["subtitle"] == (
        "01/02/26 03:04, list of the tracker from 01/02/26 03:04")
    sections = {}
    for title in ("Affect This System", "Not Assessed"):
        g = page.within(type="AdwPreferencesGroup", text=title)
        sections[title] = [(x["text"], x["subtitle"]) for x in g.find(type="AdwExpanderRow")]
    assert sections == {
        "Affect This System": [
            ("CVE-2026-0002", "openssl 3.0-1 · Critical · arbitrary code execution"),
            ("CVE-2026-0001", "openssl 3.0-1 · Low · arbitrary code execution")],
        "Not Assessed": [("XSA-7", "openssl 3.0-1 · Medium · arbitrary code execution"),
                         ("CVE-2026-0003", "openssl")],
    }
    # Fixed here or no concern for this phone: not listed at all
    assert not page.has(type="AdwExpanderRow", text="CVE-2026-0004")
    assert not page.has(type="AdwExpanderRow", text="CVE-2026-0005")
    assert not page.has(type="AdwPreferencesGroup", text="Do Not Affect This System")
    labels = {x["text"]: x.get("classes") for x in page.find(type="GtkLabel")
              if x["text"] in ("Affects this system", "Mitigated", "Not assessed")}
    assert labels == {"Affects this system": ["error"], "Mitigated": ["warning"],
                      "Not assessed": ["dimmed"]}


def test_vulnerabilities_page_with_only_harmless_issues(program, gcc_world, system):
    cve_file(system, {"checked": 1767323040, "issues": [issue("CVE-2026-0004", "High", "not_affected")]})
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), push("plinius-vulnerabilities"), settle(), dump("vuln")])
    page = r.dump("vuln").within(type="AdwNavigationPage", tag="plinius-vulnerabilities")
    assert page.has(type="AdwActionRow", text="No known vulnerabilities in the installed packages.")
    assert not page.has(type="AdwExpanderRow", text="CVE-2026-0004")


def test_an_issue_opened(program, gcc_world, system):
    cve_file(system, {"checked": 1767323040, "issues": [
        issue("CVE-2026-0001", "Low", "affected", fixed="3.1-1", note="Reachable from the network."),
        issue("CVE-2026-0002", "Low", "mitigated", affected="3.0-1", group="X-1"),
        issue("CVE-2026-0003", "Low")]})
    netlog(gcc_world)
    gcc_world.service("session", PORTAL, PORTAL_PATH, PORTAL_XML, properties={"version": "uint32 5"})
    r = gcc_world.run(program, [settle(), push("plinius-vulnerabilities"), settle(),
                                set_active(True, type="AdwExpanderRow", text="CVE-2026-0001"),
                                set_active(True, type="AdwExpanderRow", text="CVE-2026-0002"),
                                set_active(True, type="AdwExpanderRow", text="CVE-2026-0003"),
                                settle(), dump("open"),
                                click(type="AdwActionRow", text="CVE Record",
                                      within={"type": "AdwExpanderRow", "text": "CVE-2026-0001"}),
                                settle(),
                                click(type="AdwActionRow", text="Arch Linux Security Tracker",
                                      within={"type": "AdwExpanderRow", "text": "CVE-2026-0001"}),
                                settle()])
    page = r.dump("open").within(type="AdwNavigationPage", tag="plinius-vulnerabilities")

    def inner(cve):
        rows = page.within(type="AdwExpanderRow", text=cve).find(type="AdwActionRow")
        return [(x["text"], x["subtitle"]) for x in rows if x["text"] != cve]

    assert inner("CVE-2026-0001") == [
        ("Affects this system", "Reachable from the network."), ("Fix", "Fixed in 3.1-1; an update is due."),
        ("CVE Record", "https://www.cve.org/CVERecord?id=CVE-2026-0001"),
        ("Arch Linux Security Tracker", "https://security.archlinux.org/AVG-1")]
    assert inner("CVE-2026-0002") == [
        ("Mitigated", "Nobody has checked yet whether and how this issue affects this system."),
        ("Fix", "Affected since 3.0-1, no fixed version known."),
        ("CVE Record", "https://www.cve.org/CVERecord?id=CVE-2026-0002")]
    assert inner("CVE-2026-0003")[1] == ("Fix", "No fixed version known.")
    uris = [c["args"][1] for c in gcc_world.calls(PORTAL, "OpenURI")]
    assert uris == ["https://www.cve.org/CVERecord?id=CVE-2026-0001",
                    "https://security.archlinux.org/AVG-1"]


def test_vulnerabilities_page_without_a_list(program, gcc_world, system):
    system.remove("/var/lib/plinius-cve/cve.json")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), push("plinius-vulnerabilities"), settle(), dump("vuln")])
    page = r.dump("vuln").within(type="AdwNavigationPage", tag="plinius-vulnerabilities")
    assert page.one(type="AdwActionRow", text="Last Checked")["subtitle"] == (
        "Not yet. The list is loaded four times a day while online.")


def test_vulnerabilities_page_with_an_error_and_no_issues(program, gcc_world, system):
    cve_file(system, {"checked": 1767323040, "error": "tracker not reachable", "issues": []})
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), push("plinius-vulnerabilities"), settle(), dump("vuln")])
    page = r.dump("vuln").within(type="AdwNavigationPage", tag="plinius-vulnerabilities")
    assert page.one(type="AdwActionRow", text="Last Checked")["subtitle"] == (
        "01/02/26 03:04. Last download failed: tracker not reachable")
    assert page.has(type="AdwActionRow", text="No known vulnerabilities in the installed packages.")


# ----- Boot chain -----

CHANGED = "/dev/disk/by-partlabel/boot_b\nabm:/db/entries/plinius.conf\n"


def boot_alarm(system):
    system.remove("/run/plinius-bootcheck/done")
    system.write("/run/plinius-bootcheck/changed", CHANGED)


def test_boot_chain_page_explains_the_alarm(program, gcc_world, system):
    boot_alarm(system)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Boot Chain"), settle(),
                                dump("boot")])
    page = r.dump("boot").within(type="AdwNavigationPage", tag="plinius-boot-chain")
    assert page.find(type="AdwActionRow")[0]["text"] == "Tampering Detected"
    parts = page.within(type="AdwPreferencesGroup", text="Changed Parts")
    assert [(x["text"], x["subtitle"]) for x in parts.find(type="AdwActionRow")] == [
        ("Kernel (boot_b)", "/dev/disk/by-partlabel/boot_b"),
        ("Boot menu entry “plinius”", "abm:/db/entries/plinius.conf")]
    todo = page.within(type="AdwPreferencesGroup", text="What to Do")
    assert [x["text"] for x in todo.find(type="AdwActionRow")] == ["You Changed It", "You Did Not"]
    assert page.has(type="GtkButton", text="Accept Changes")


def test_boot_chain_page_without_changes(program, gcc_world, system):
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), push("plinius-boot-chain"), settle(), dump("boot")])
    page = r.dump("boot").within(type="AdwNavigationPage", tag="plinius-boot-chain")
    assert [x["text"] for x in page.find(type="AdwActionRow")] == ["No Changes"]
    assert not page.has(type="GtkButton", text="Accept Changes")


def test_accept_changes_ends_the_alarm(program, gcc_world, system):
    boot_alarm(system)
    done = program.root / "run/plinius-bootcheck/done"
    changed = program.root / "run/plinius-bootcheck/changed"
    gcc_world.fake_bin.stub("pkexec", f'rm -f "{changed}"; touch "{done}"; exit 0')
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Boot Chain"), settle(),
                                click(type="GtkButton", text="Accept Changes"), settle(300),
                                dump("after")])
    assert gcc_world.fake_bin.calls("pkexec") == [[
        str(program.root / "usr/bin/plinius-bootcheck"), "accept",
        "/dev/disk/by-partlabel/boot_b", "abm:/db/entries/plinius.conf"]]
    s = r.dump("after")
    # Back on the checks, which say so
    assert s.has(type="GccTestPanel", tag="test-panel")
    assert checks(s)["Boot Chain"][1] == GOOD


@pytest.mark.parametrize("exit, stderr, message", [
    (126, "", None),
    (127, "", "Not accepted: not authorized."),
    (1, "accept: cannot write the state", "Not accepted: accept: cannot write the state"),
    (2, "", "Not accepted: ?"),
])
def test_accept_refused(program, gcc_world, system, exit, stderr, message):
    boot_alarm(system)
    gcc_world.fake_bin.stub("pkexec", f'echo "{stderr}" >&2; exit {exit}')
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Boot Chain"), settle(),
                                click(type="GtkButton", text="Accept Changes"), settle(300),
                                dump("after")])
    page = r.dump("after").within(type="AdwNavigationPage", tag="plinius-boot-chain")
    group = [g for g in page.find(type="AdwPreferencesGroup") if g.get("subtitle", "").startswith(
        ("Takes the current", "Not accepted"))]
    expected = message or "Takes the current state as the accepted one and ends the alarm. Asks for your PIN."
    assert [g["subtitle"] for g in group] == [expected]
    # The button can be pressed again
    assert page.one(type="GtkButton", text="Accept Changes").get("sensitive", True)


def test_accept_without_pkexec(program, gcc_world, system):
    boot_alarm(system)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Boot Chain"), settle(),
                                click(type="GtkButton", text="Accept Changes"), settle(),
                                dump("after")])
    page = r.dump("after").within(type="AdwNavigationPage", tag="plinius-boot-chain")
    subtitles = [g.get("subtitle", "") for g in page.find(type="AdwPreferencesGroup")]
    assert any(s.startswith("Not accepted: ") and "pkexec" in s for s in subtitles)


# ----- The kernel's vulnerabilities -----

def kissue(cve, score=None, title=None, type_=None, fixed=None, status=None, note=None):
    i = {"cve": cve}
    if score is not None:
        i["score"] = score
    if title:
        i["title"] = title
    if type_:
        i["type"] = type_
    if fixed:
        i["fixed"] = fixed
    if status:
        i["assessment"] = {"status": status, **({"note": note} if note else {})}
    return i


def kernel_data(release="6.1.192-g1234", **cves):
    k = {"release": release}
    if cves:
        k["cves"] = cves
    return k


def vuln_page(program, world, system, data, env=None):
    cve_file(system, {"checked": 1767323040, "issues": [], **data})
    netlog(world)
    if env:
        world.extra_env.update(env)
    r = world.run(program, [settle(), push("plinius-vulnerabilities"), settle(), dump("vuln")])
    return r.dump("vuln").within(type="AdwNavigationPage", tag="plinius-vulnerabilities")


def props(page, group=None):
    g = page.within(type="AdwPreferencesGroup", text=group) if group else page
    return {x["text"]: x.get("subtitle") for x in g.find(type=("AdwActionRow", "AdwExpanderRow"))}


def test_a_kernel_that_is_not_ours_is_only_named(program, gcc_world, system):
    page = vuln_page(program, gcc_world, system, {"kernel": {
        "release": "4.19.191-vendor", "vendor_security_patch": "2025-06-05"}})
    p = props(page)
    assert p["Kernel"] == "4.19.191-vendor"
    assert p["Vendor System"] == ("Security patch level 2025-06-05, firmware and drivers from the "
                                  "phone maker")
    # No list of the kernel's own issues: no section
    assert not page.has(type="AdwPreferencesGroup", text="Kernel")


@pytest.fixture(scope="module")
def shim(tmp_path_factory):
    from gcc_harness import uname_shim
    return uname_shim(tmp_path_factory.mktemp("uname"))


@pytest.mark.parametrize("version, built", [
    ("#1 SMP PREEMPT Sat Nov  8 19:40:00 CET 2026", ", own build of 11/08/26"),
    ("#1 SMP PREEMPT Sat Nov 18 19:40:00 CET 2026", ", own build of 11/18/26"),
    ("#1 SMP PREEMPT Sat Nov", ", own build"),
    ("#1 SMP PREEMPT Sat Nov 99 19:40:00 CET 2026", ", own build"),
    ("#1 SMP PREEMPT 2026", ", own build"),
])
def test_own_kernel_with_the_day_it_was_built(program, gcc_world, system, shim, version, built):
    release = "6.1.192-plinius20"
    page = vuln_page(program, gcc_world, system,
                     {"kernel": {"release": release, "security_patch": "2025-06-05"}},
                     env={"LD_PRELOAD": str(shim), "PLINIUS_TEST_UNAME_RELEASE": release,
                          "PLINIUS_TEST_UNAME_VERSION": version})
    p = props(page)
    assert p["Kernel"] == release + built
    assert p["Vendor System"].startswith("Security patch level 2025-06-05")


@pytest.mark.parametrize("package", ["plinius-kernel", "ctwo-kernel"])
def test_every_kernel_of_ours_is_an_own_build(program, gcc_world, system, package):
    # The release each PKGBUILD gives its kernel (LOCALVERSION)
    suffix, = set(re.findall(r"LOCALVERSION=(-\w+)\$pkgrel", (PKG / package / "PKGBUILD").read_text()))
    page = vuln_page(program, gcc_world, system, {"kernel": {"release": f"6.1.196{suffix}7"}})
    assert props(page)["Kernel"] == f"6.1.196{suffix}7, own build"


def test_own_kernel_that_no_longer_runs(program, gcc_world, system, shim):
    page = vuln_page(program, gcc_world, system, {"kernel": {"release": "6.1.192-plinius20"}},
                     env={"LD_PRELOAD": str(shim), "PLINIUS_TEST_UNAME_RELEASE": "6.1.192-plinius21",
                          "PLINIUS_TEST_UNAME_VERSION": "#1 SMP PREEMPT Sat Nov 8 19:40:00 CET 2026"})
    assert props(page)["Kernel"] == "6.1.192-plinius20, own build"


def test_the_kernels_list_that_could_not_be_loaded_is_told_at_the_top(program, gcc_world, system):
    page = vuln_page(program, gcc_world, system, {"kernel": {"release": "6.1.192-x", "cves_error": "HTTP 503"}})
    assert props(page)["Last Checked"] == "01/02/26 03:04. Last download failed: HTTP 503"
    assert not page.has(type="AdwPreferencesGroup", text="Kernel")


def test_the_trackers_error_comes_before_the_kernels(program, gcc_world, system):
    page = vuln_page(program, gcc_world, system, {"error": "tracker not reachable", "kernel": {
        "release": "6.1.192-x", "cves_error": "HTTP 503"}})
    assert props(page)["Last Checked"].endswith(". Last download failed: tracker not reachable")


def test_a_kernel_without_high_rated_issues(program, gcc_world, system):
    page = vuln_page(program, gcc_world, system, {"kernel": {
        "release": "6.1.192-plinius20",
        "cves": {"generated": 1767323040, "built": 120, "listed": 0, "other": 120, "issues": []}}})
    assert page.has(type="AdwActionRow", text="No known vulnerabilities in the installed packages.")
    assert not page.has(type="AdwPreferencesGroup", text="Kernel")


def test_kernel_issues_stand_among_the_packages_ones(program, gcc_world, system):
    def k(cve, score, **kw):
        # as kernel_issues() of plinius-cve-update writes them
        return {**kissue(cve, score, **kw), "package": "kernel", "installed": "6.1.192", "group": None,
                "affected": None, "status": None, "severity": "Critical" if score >= 9 else "High"}

    cve_file(system, {"checked": 1767323040, "issues": [
        issue("CVE-2026-0500", "High", "affected", note="Reachable from the network."),
        issue("CVE-2026-0501", "Medium", "mitigated")], "kernel": {
        "release": "6.1.192-g1", "cves": {
            "generated": 1767323040, "built": 5, "listed": 5, "other": 9, "issues": [
                k("CVE-2026-1000", 7.1, title="net: fix a leak", type_="network", fixed="6.1.193"),
                k("CVE-2026-1001", 9.8, title="bt: fix overflow", status="affected"),
                k("CVE-2026-1003", 8.8, title="drm: fix a race", status="mitigated", fixed="6.1.194",
                  note="Only the compositor can reach it."),
                k("CVE-2026-1004", 9.9, title="bpf: fix a check", status="not_affected")]}}})
    netlog(gcc_world)
    gcc_world.service("session", PORTAL, PORTAL_PATH, PORTAL_XML, properties={"version": "uint32 5"})
    r = gcc_world.run(program, [settle(), dump("main"), push("plinius-vulnerabilities"), settle(),
                                set_active(True, type="AdwExpanderRow", text="CVE-2026-1003"),
                                set_active(True, type="AdwExpanderRow", text="CVE-2026-1001"),
                                settle(), dump("open"),
                                click(type="AdwActionRow", text="CVE Record",
                                      within={"type": "AdwExpanderRow", "text": "CVE-2026-1003"}), settle()])
    assert r.dump("main").one(type="AdwActionRow", text="Known Vulnerabilities")["subtitle"] == (
        "5 known vulnerabilities (2 in installed packages, 3 in the kernel), 1 not assessed")
    page = r.dump("open").within(type="AdwNavigationPage", tag="plinius-vulnerabilities")
    assert not page.has(type="AdwPreferencesGroup", text="Kernel")

    def rows(title):
        return [(x["text"], x["subtitle"]) for x in
                page.within(type="AdwPreferencesGroup", text=title).find(type="AdwExpanderRow")]

    # Without a note of ours the subject of the fix says what it is; no concern for this phone: left out
    assert rows("Affect This System") == [
        ("CVE-2026-1001", "kernel 6.1.192 · Critical · CVSS 9.8\nbt: fix overflow"),
        ("CVE-2026-1003", "kernel 6.1.192 · High · CVSS 8.8"),
        ("CVE-2026-0500", "openssl 3.0-1 · High · arbitrary code execution"),
        ("CVE-2026-0501", "openssl 3.0-1 · Medium · arbitrary code execution")]
    assert rows("Not Assessed") == [
        ("CVE-2026-1000", "kernel 6.1.192 · High · network · CVSS 7.1\nnet: fix a leak")]

    def inner(cve):
        found = page.within(type="AdwExpanderRow", text=cve).find(type="AdwActionRow")
        return [(x["text"], x["subtitle"]) for x in found if x["text"] != cve]

    assert inner("CVE-2026-1003") == [
        ("Mitigated", "Only the compositor can reach it."), ("Fix", "fixed in 6.1.194"),
        ("CVE Record", "https://www.cve.org/CVERecord?id=CVE-2026-1003")]
    assert inner("CVE-2026-1001")[1] == ("Fix", "No fixed version known.")
    assert [c["args"][1] for c in gcc_world.calls(PORTAL, "OpenURI")] == [
        "https://www.cve.org/CVERecord?id=CVE-2026-1003"]


# ----- Edges -----

def test_without_a_system_bus_no_connections_are_asked(program, gcc_world, system):
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main"), push("plinius-connections"), settle()],
                      system_bus=False)
    assert "subtitle" not in r.dump("main").one(type="AdwActionRow", text="Connections")
    assert not gcc_world.calls(NETLOG)


def test_answers_still_on_their_way_when_the_panel_goes(program, gcc_world, system):
    netlog(gcc_world, summary={"delay_ms": 3000, "reply": "(uint32 1, uint32 1, uint32 1, uint32 0)"},
           query={"delay_ms": 3000, "reply": "(@a(ssuqssuuxx) [],)"})
    r = gcc_world.run(program, [settle(), push("plinius-connections"), settle()])
    assert not r.warnings()


def test_accept_still_running_when_the_panel_goes(program, gcc_world, system):
    boot_alarm(system)
    gcc_world.fake_bin.stub("pkexec", "sleep 3")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Boot Chain"), settle(),
                                click(type="GtkButton", text="Accept Changes"), settle(), dump("busy")])
    page = r.dump("busy").within(type="AdwNavigationPage", tag="plinius-boot-chain")
    # Pressed once: not again until pkexec is done
    assert page.one(type="GtkButton", text="Accept Changes")["sensitive"] is False


def test_accept_after_the_alarm_ended_elsewhere(program, gcc_world, system):
    boot_alarm(system)
    netlog(gcc_world)
    changed = program.root / "run/plinius-bootcheck/changed"
    gcc_world.run(program, [settle(), click(type="AdwActionRow", text="Boot Chain"), settle(),
                            {"op": "remove_file", "path": str(changed)},
                            click(type="GtkButton", text="Accept Changes"), settle()])
    assert gcc_world.fake_bin.calls("pkexec") == []


def test_times_of_today_and_out_of_range(program, gcc_world, system):
    now = int(time.time())
    if 86400 - now % 86400 < 10:
        time.sleep(11)
        now = int(time.time())
    rows = [conn("org.a", "/a", 6, 1, "192.0.2.1", "", 2, 1, last=now),
            conn("org.b", "/b", 6, 1, "192.0.2.2", "", 2, 1, last=2**40)]
    netlog(gcc_world, query=f"([{', '.join(rows)}],)")
    r = gcc_world.run(program, [settle(), push("plinius-connections"), settle(),
                                set_active(True, type="AdwExpanderRow", text="org.a"),
                                set_active(True, type="AdwExpanderRow", text="org.b"), settle(),
                                dump("conn")])
    page = r.dump("conn").within(type="AdwNavigationPage", tag="plinius-connections")
    subs = {x["text"]: x["subtitle"] for x in page.find(type="AdwActionRow")}
    assert subs["192.0.2.1"] == f"TCP 1 · /a · 1 time, last {time.strftime('%H:%M', time.gmtime(now))}"
    assert subs["192.0.2.2"] == "TCP 1 · /b · 1 time, last "



# --- Forward Between Networks (plinius-forward) ---

FORWARD_TOOL = "/usr/lib/plinius-forward/plinius-forward-set"
FORWARD_CONF = "/etc/plinius-forward.conf"
REAL_FORWARD_TOOL = PKG / "pocketarch-forward" / "plinius-forward-set"
FORWARD = "Forward Between Networks"


def forward_tool(system, code=0):
    """plinius-forward-set as the panel sees it: appends forward=yes|no (the last line counts)."""
    conf = system.root / FORWARD_CONF.lstrip("/")
    system.write(FORWARD_TOOL, "#!/bin/sh\n"
                 f'mkdir -p "{conf.parent}"\n'
                 f'if [ "$1" = allow ]; then echo forward=yes >> "{conf}"; else echo forward=no >> "{conf}"; fi\n'
                 f"exit {code}\n", 0o755)


def forward_row(screen):
    row = screen.one(type="AdwSwitchRow", text=FORWARD)
    return row["active"], row.get("sensitive", True)


def real_tool_reads(text, tmp_path):
    conf = tmp_path / "plinius-forward.conf"
    conf.write_text(text)
    script = (f'conf="{conf}"\n'
              f'eval "$(sed -n "/^get() {{/,/^}}/p" "{REAL_FORWARD_TOOL}")"\n'
              "get\n")
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
    return out.strip() == "yes"


def test_no_forward_switch_without_plinius_forward(program, gcc_world, system):
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert not r.dump("main").has(text=FORWARD)


def test_forward_switch_off_by_default(program, gcc_world, system):
    forward_tool(system)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    s = r.dump("main")
    group = s.within(type="AdwPreferencesGroup", text="Network and Software")
    row = group.one(type="AdwSwitchRow", text=FORWARD)
    assert row["subtitle"] == ("Devices in one of the phone's networks reach its other networks through it. "
                               "The hotspot, the USB network and Android apps work without it.")
    assert forward_row(s) == (False, True)


@pytest.mark.parametrize("text", [
    "forward=yes\n", "forward=no\n", "  forward = yes  # by hand\n", "forward=YES\n",
    "forward=yesplease\n", "forward=no\nforward=yes\n", "forward=yes\nforward=no\n",
    "# forward=yes\n", "forwarding=yes\n", "forward yes\n", "forward=\n", "",
])
def test_forward_switch_reads_the_file_as_the_tool_does(program, gcc_world, system, tmp_path, text):
    forward_tool(system)
    system.write(FORWARD_CONF, text)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), dump("main")])
    assert forward_row(r.dump("main"))[0] is real_tool_reads(text, tmp_path)


@pytest.mark.parametrize("before, active, arg", [("forward=no\n", True, "allow"), ("forward=yes\n", False, "deny")])
def test_forward_switch_runs_the_tool(program, gcc_world, system, before, active, arg):
    forward_tool(system)
    system.write(FORWARD_CONF, before)
    gcc_world.fake_bin.stub("pkexec", 'sleep 0.3\nexec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), set_active(active, type="AdwSwitchRow", text=FORWARD), settle(),
                                dump("busy"), wait_for(type="AdwSwitchRow", text=FORWARD, sensitive=True),
                                settle(), dump("done")])
    assert gcc_world.fake_bin.calls("pkexec") == [[str(system.root / FORWARD_TOOL.lstrip("/")), arg]]
    # One change at a time while pkexec (and its PIN prompt) runs
    assert forward_row(r.dump("busy")) == (active, False)
    assert forward_row(r.dump("done")) == (active, True)
    assert not r.warnings()


@pytest.mark.parametrize("code", [126, 127, 1])
def test_forward_refused_or_failed_shows_the_file(program, gcc_world, system, code):
    forward_tool(system)
    gcc_world.fake_bin.stub("pkexec", f"sleep 0.3\nexit {code}")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=FORWARD), settle(),
                                wait_for(type="AdwSwitchRow", text=FORWARD, sensitive=True), settle(),
                                dump("done")])
    assert forward_row(r.dump("done")) == (False, True)


def test_forward_without_pkexec(program, gcc_world, system):
    forward_tool(system)
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=FORWARD), settle(),
                                dump("after")])
    assert forward_row(r.dump("after")) == (False, True)
    assert any("Cannot run pkexec" in m["message"] for m in r.messages)


def test_forward_changed_elsewhere_shows_on_showing(program, gcc_world, system):
    forward_tool(system)
    netlog(gcc_world)
    conf = system.root / FORWARD_CONF.lstrip("/")
    r = gcc_world.run(program, [settle(), dump("before"), click(type="AdwActionRow", text="Access Control"),
                                settle(), {"op": "write_file", "path": str(conf), "text": "forward=yes\n"},
                                {"op": "back"}, settle(), dump("after")])
    assert forward_row(r.dump("before"))[0] is False
    assert forward_row(r.dump("after"))[0] is True
    assert gcc_world.fake_bin.calls("pkexec") == []


def test_forward_still_running_when_the_panel_goes(program, gcc_world, system):
    forward_tool(system)
    gcc_world.fake_bin.stub("pkexec", "sleep 3")
    netlog(gcc_world)
    r = gcc_world.run(program, [settle(), set_active(True, type="AdwSwitchRow", text=FORWARD), settle(),
                                dump("busy")])
    assert forward_row(r.dump("busy")) == (True, False)
    assert not r.warnings()


# --- Access Control: the mode per service (plinius-apparmor-set) ---

AA_SET = "/usr/lib/plinius-apparmor/plinius-apparmor-set"
AA_MODES = "/etc/plinius-apparmor/modes"
AA_UNITS = "/usr/share/plinius-apparmor/units"
REAL_AA_SET = PKG / "pocketarch-apparmor" / "plinius-apparmor-set"
REAL_AA_LOAD = PKG / "pocketarch-apparmor" / "plinius-apparmor-load"
MODES = ["Recommended", "On", "Learning", "Off"]


def aa_tool(system, code=0, stderr=""):
    """plinius-apparmor-set as the page sees it: appends "NAME MODE" (the last line counts)."""
    modes = system.root / AA_MODES.lstrip("/")
    system.write(AA_SET, "#!/bin/sh\n"
                 f'mkdir -p "{modes.parent}"\n'
                 f'[ {code} -eq 0 ] && echo "$1 $2" >> "{modes}"\n'
                 + (f'echo "{stderr}" >&2\n' if stderr else "")
                 + f"exit {code}\n", 0o755)


def aa_system(system, profiles="plinius.cupsd (enforce)\nplinius.ofonod (complain)\nplinius.ssh (enforce)\n",
              expected="plinius.ssh\nplinius.cupsd\nplinius.ofonod\nplinius.gnss-nmea-bridge\nplinius.new\n",
              units="cups plinius.cupsd\nofono plinius.ofonod\ngnss-nmea-bridge plinius.gnss-nmea-bridge\n"):
    access(system, lsm="apparmor\n", profiles=profiles, expected=expected)
    system.write(AA_UNITS, units)
    aa_tool(system)


def open_mac(*steps):
    return [settle(), click(type="AdwActionRow", text="Access Control"), settle(), *steps]


def mac_page(screen):
    return screen.within(type="AdwNavigationPage", tag="plinius-access-control")


def mac_rows(screen):
    """{title: (subtitle, choice, sensitive)} of the mode rows"""
    return {r["text"]: (r["subtitle"], r["selected_text"], r.get("sensitive", True))
            for r in mac_page(screen).find(type="AdwComboRow")}


def test_services_by_area_with_their_mode_and_the_owners_choice(program, gcc_world, system):
    aa_system(system)
    system.write(AA_MODES, "plinius.ssh off\nplinius.ssh complain\nplinius.cupsd enforce\nplinius.new kill\n")
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(dump("mac")))
    page = mac_page(r.dump("mac"))
    groups = [g.get("text") for g in page.find(type="AdwPreferencesGroup") if g.get("text")]
    assert groups == ["Services", "Network", "Phone and Messages", "Location", "Remote Access", "Other Services"]
    assert page.one(type="AdwPreferencesGroup", text="Services")["subtitle"].startswith("“Recommended” follows")
    assert mac_rows(r.dump("mac")) == {
        "Printing": ("Enforced", "On", True),
        "Modem": ("Logging only", "Recommended", True),
        "Satellite Positioning": ("Not loaded", "Recommended", True),
        "Secure Shell": ("Enforced", "Learning", True),
        "new": ("Not loaded", "Recommended", True),
    }
    row = page.one(type="AdwComboRow", text="Printing")
    assert row["items"] == MODES
    assert row["tooltip"] == "plinius.cupsd"
    assert not page.has(type="AdwPreferencesGroup", text="Profiles")


# --- Use AppArmor: all profiles on or off from the next start on (plinius-apparmor-set --all) ---

AA_OFF, AA_NEXT = "/etc/plinius-apparmor/off", "/etc/plinius-apparmor/next"


def all_tool(system):
    """pkexec with the package's own plinius-apparmor-set, its directory in the program's root"""
    conf = system.root / "etc/plinius-apparmor"
    text = REAL_AA_SET.read_text()
    assert text.count("conf=/etc/plinius-apparmor\n") == 1
    system.write(AA_SET, text.replace("conf=/etc/plinius-apparmor\n", f'conf="{conf}"\n'), 0o755)


def all_row(screen):
    row = mac_page(screen).one(type="AdwSwitchRow", text="Use AppArmor")
    return row["active"], row["subtitle"], row.get("sensitive", True)


@pytest.mark.parametrize("off, next_, active, subtitle", [
    (False, None, True, "A change applies after a restart."),
    (True, None, False, "A change applies after a restart."),
    (False, "off\n", False, "Off after the next restart."),
    (True, "on\n", True, "On after the next restart."),
    (False, "on\n", True, "A change applies after a restart."),
    (True, "typo\n", False, "A change applies after a restart."),
])
def test_the_switch_shows_how_it_will_be(program, gcc_world, system, off, next_, active, subtitle):
    aa_system(system)
    if off:
        system.write(AA_OFF)
    if next_:
        system.write(AA_NEXT, next_)
    netlog(gcc_world)
    s = gcc_world.run(program, open_mac(dump("mac"))).dump("mac")
    assert all_row(s) == (active, subtitle, True)
    # Modes to choose only while the profiles are on and stay on
    assert mac_page(s).has(type="AdwComboRow") is (not off and active)
    assert mac_page(s).has(type="AdwPreferencesGroup", text="Services") is (not off and active)


def test_switching_off_asks_and_waits_for_the_restart(program, gcc_world, system):
    aa_system(system)
    all_tool(system)
    gcc_world.fake_bin.stub("pkexec", 'exec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(set_active(False, type="AdwSwitchRow", text="Use AppArmor"),
                                        wait_for(type="AdwAlertDialog"), dump("asked"),
                                        click(type="GtkButton", text="Cancel"), settle(300), dump("cancelled"),
                                        set_active(False, type="AdwSwitchRow", text="Use AppArmor"),
                                        wait_for(type="AdwAlertDialog"),
                                        click(type="GtkButton", text="Switch Off"), settle(300), dump("off"),
                                        set_active(True, type="AdwSwitchRow", text="Use AppArmor"),
                                        settle(300), dump("on")))
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Switch Off AppArmor?"
    assert "Android, the assistant, speech to text, MMS" in alert["subtitle"]
    assert all_row(r.dump("cancelled")) == (True, "A change applies after a restart.", True)
    assert all_row(r.dump("off")) == (False, "Off after the next restart.", True)
    # Back before the restart: no question, nothing left to do
    assert all_row(r.dump("on")) == (True, "A change applies after a restart.", True)
    assert not r.dump("on").has(type="AdwAlertDialog")
    tool = str(system.root / AA_SET.lstrip("/"))
    assert gcc_world.fake_bin.calls("pkexec") == [[tool, "--all", "off"], [tool, "--all", "on"]]
    assert not (system.root / AA_NEXT.lstrip("/")).exists()
    assert not r.warnings()


def test_switching_on_that_is_refused_says_so(program, gcc_world, system):
    aa_system(system, profiles="")
    system.write(AA_OFF)
    gcc_world.fake_bin.stub("pkexec", "exit 127")
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(set_active(True, type="AdwSwitchRow", text="Use AppArmor"),
                                        settle(300), dump("done")))
    s = r.dump("done")
    assert all_row(s)[0] is False
    assert "Not changed: not authorized." in [g.get("subtitle") for g in
                                              mac_page(s).find(type="AdwPreferencesGroup")]


@pytest.mark.parametrize("profiles, subtitle, icon", [
    ("", "AppArmor is switched off.", WARN),
    # Made by hand: what is loaded holds until the restart
    ("plinius.cupsd (enforce)\n", "AppArmor confines 1 service; more only log what they do.", WARN)])
def test_the_check_with_all_profiles_off(program, gcc_world, system, profiles, subtitle, icon):
    aa_system(system, profiles=profiles)
    system.write(AA_OFF)
    netlog(gcc_world)
    s = gcc_world.run(program, [settle(), dump("main")]).dump("main")
    assert checks(s)["Access Control"] == (subtitle, icon)
    # Off is the owner's choice: it shows, but the rating of the phone stays
    assert overall(s)[0] == ("Needs Attention" if profiles else "Protected")


def real_choice(tmp_path, text, name):
    conf = tmp_path / "conf"
    conf.mkdir(exist_ok=True)
    (conf / "modes").write_text(text)
    script = (f'conf="{conf}"\n'
              f'eval "$(sed -n "/^choice() {{/,/^}}/p" "{REAL_AA_LOAD}")"\n'
              f'choice "{name}"\n')
    out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout.strip()
    return {"": "Recommended", "enforce": "On", "complain": "Learning", "off": "Off"}[out]


@pytest.mark.parametrize("text", [
    "plinius.cupsd off\n", "plinius.cupsd complain", "  plinius.cupsd \t enforce  extra\n",
    "plinius.cupsd off\nplinius.cupsd\n", "plinius.cupsd off\nplinius.cupsd kill\n",
    "plinius.cupsdx off\n", "plinius.cupsd OFF\n", "\n\nplinius.cupsd enforce\n\n", "",
])
def test_the_page_reads_the_choices_as_the_loader_does(program, gcc_world, system, tmp_path, text):
    aa_system(system)
    system.write(AA_MODES, text)
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(dump("mac")))
    assert mac_rows(r.dump("mac"))["Printing"][1] == real_choice(tmp_path, text, "plinius.cupsd")


@pytest.mark.parametrize("item, mode", [("Learning", "complain"), ("Off", "off"), ("On", "enforce")])
def test_a_choice_runs_the_tool_and_the_page_shows_what_holds(program, gcc_world, system, item, mode):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", 'sleep 0.3\nexec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item=item, type="AdwComboRow", text="Secure Shell"), settle(),
                                        dump("busy"), wait_for(type="AdwComboRow", text="Printing", sensitive=True),
                                        settle(), dump("done")))
    assert gcc_world.fake_bin.calls("pkexec") == [[str(system.root / AA_SET.lstrip("/")), "plinius.ssh", mode]]
    # Every row waits while pkexec (and its PIN prompt) runs
    assert {v[2] for v in mac_rows(r.dump("busy")).values()} == {False}
    assert mac_rows(r.dump("done"))["Secure Shell"] == ("Enforced", item, True)
    assert {v[2] for v in mac_rows(r.dump("done")).values()} == {True}
    assert not r.warnings()


def test_recommended_again(program, gcc_world, system):
    aa_system(system)
    system.write(AA_MODES, "plinius.cupsd off\n")
    gcc_world.fake_bin.stub("pkexec", 'exec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="Recommended", type="AdwComboRow", text="Printing"),
                                        settle(300), dump("done")))
    assert gcc_world.fake_bin.calls("pkexec")[0][1:] == ["plinius.cupsd", "recommended"]


@pytest.mark.parametrize("code, stderr, message", [
    (126, "", None),
    (127, "", "Not changed: not authorized."),
    (1, "plinius-apparmor-set: cannot write", "Not changed: plinius-apparmor-set: cannot write"),
    (2, "", "Not changed: ?"),
])
def test_a_refused_or_failed_choice_goes_back(program, gcc_world, system, code, stderr, message):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", f'echo "{stderr}" >&2; exit {code}')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="Off", type="AdwComboRow", text="Secure Shell"),
                                        settle(300), dump("done")))
    s = r.dump("done")
    assert mac_rows(s)["Secure Shell"] == ("Enforced", "Recommended", True)
    subtitle = mac_page(s).one(type="AdwPreferencesGroup", text="Services")["subtitle"]
    if message:
        assert subtitle == message
    else:
        assert subtitle.startswith("“Recommended” follows")


def test_a_choice_without_pkexec(program, gcc_world, system):
    aa_system(system)
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="Off", type="AdwComboRow", text="Secure Shell"),
                                        settle(300), dump("done")))
    s = r.dump("done")
    assert mac_rows(s)["Secure Shell"][1] == "Recommended"
    assert mac_page(s).one(type="AdwPreferencesGroup", text="Services")["subtitle"].startswith("Not changed: ")
    assert any("Cannot run pkexec" in m["message"] for m in r.messages)


def test_the_message_goes_with_the_next_change(program, gcc_world, system):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", '[ -e "$0.once" ] && exec "$@"; touch "$0.once"; exit 127')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="Off", type="AdwComboRow", text="Secure Shell"), settle(300),
                                        dump("refused"),
                                        select(item="Off", type="AdwComboRow", text="Secure Shell"), settle(300),
                                        dump("done")))
    services = lambda s: mac_page(s).one(type="AdwPreferencesGroup", text="Services")["subtitle"]
    assert services(r.dump("refused")) == "Not changed: not authorized."
    assert services(r.dump("done")).startswith("“Recommended” follows")
    assert mac_rows(r.dump("done"))["Secure Shell"][1] == "Off"


def test_enforcing_the_modem_asks_first(program, gcc_world, system):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", 'exec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="On", type="AdwComboRow", text="Modem"),
                                        wait_for(type="AdwAlertDialog"), dump("asked"),
                                        click(type="GtkButton", text="Cancel"), settle(300), dump("cancelled"),
                                        select(item="On", type="AdwComboRow", text="Modem"),
                                        wait_for(type="AdwAlertDialog"),
                                        click(type="GtkButton", text="Enforce"), settle(300), dump("done")))
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Enforce for the Modem?"
    assert alert["subtitle"].startswith("Emergency calls run in this service.")
    assert mac_rows(r.dump("cancelled"))["Modem"][1] == "Recommended"
    assert gcc_world.fake_bin.calls("pkexec") == [[str(system.root / AA_SET.lstrip("/")), "plinius.ofonod", "enforce"]]
    assert mac_rows(r.dump("done"))["Modem"][1] == "On"
    assert not r.warnings()


def test_learning_for_the_modem_does_not_ask(program, gcc_world, system):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", 'exec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="Learning", type="AdwComboRow", text="Modem"),
                                        settle(300), dump("done")))
    assert not r.dump("done").has(type="AdwAlertDialog")
    assert gcc_world.fake_bin.calls("pkexec")[0][1:] == ["plinius.ofonod", "complain"]


def test_a_service_that_ran_without_its_profile_asks_before_it_restarts(program, gcc_world, system):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", 'exec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="On", type="AdwComboRow", text="Satellite Positioning"),
                                        wait_for(type="AdwAlertDialog"), dump("asked"),
                                        click(type="GtkButton", text="Restart"), settle(300), dump("done")))
    alert = r.dump("asked").one(type="AdwAlertDialog")
    assert alert["text"] == "Restart Satellite Positioning?"
    assert alert["subtitle"].startswith("The service restarts to run in its profile.")
    assert gcc_world.fake_bin.calls("pkexec")[0][1:] == ["plinius.gnss-nmea-bridge", "enforce"]


@pytest.mark.parametrize("row, item", [("Satellite Positioning", "Off"),   # stays out
                                       ("new", "On"),                       # no system service
                                       ("Printing", "Learning")])           # loaded: changes in place
def test_no_restart_question(program, gcc_world, system, row, item):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", 'exec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item=item, type="AdwComboRow", text=row), settle(300), dump("done")))
    assert not r.dump("done").has(type="AdwAlertDialog")
    assert len(gcc_world.fake_bin.calls("pkexec")) == 1


def test_without_the_units_list_nothing_restarts(program, gcc_world, system):
    aa_system(system)
    system.remove(AA_UNITS)
    gcc_world.fake_bin.stub("pkexec", 'exec "$@"')
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="On", type="AdwComboRow", text="Satellite Positioning"),
                                        settle(300), dump("done")))
    assert not r.dump("done").has(type="AdwAlertDialog")
    assert gcc_world.fake_bin.calls("pkexec")[0][1:] == ["plinius.gnss-nmea-bridge", "enforce"]


def test_a_dialog_closed_without_an_answer_changes_nothing(program, gcc_world, system):
    aa_system(system)
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="On", type="AdwComboRow", text="Modem"),
                                        wait_for(type="AdwAlertDialog"), {"op": "close_dialog"},
                                        settle(300), dump("after")))
    assert gcc_world.fake_bin.calls("pkexec") == []
    assert mac_rows(r.dump("after"))["Modem"][1] == "Recommended"


def test_a_change_still_running_when_the_panel_goes(program, gcc_world, system):
    aa_system(system)
    gcc_world.fake_bin.stub("pkexec", "sleep 3")
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(select(item="Off", type="AdwComboRow", text="Secure Shell"), settle(),
                                        dump("busy")))
    assert mac_rows(r.dump("busy"))["Secure Shell"][2] is False
    assert not r.warnings()


def test_services_in_the_order_of_their_area(program, gcc_world, system):
    aa_system(system, expected="plinius.avahi-daemon\nplinius.cupsd\nplinius.dnsfilter\nplinius.wpa_supplicant\n"
                               "plinius.zzz\nplinius.aaa\n\n")
    netlog(gcc_world)
    r = gcc_world.run(program, open_mac(dump("mac")))
    page = mac_page(r.dump("mac"))
    network = page.within(type="AdwPreferencesGroup", text="Network")
    assert [x["text"] for x in network.find(type="AdwComboRow")] == [
        "Wi-Fi", "DNS Filter", "Network Discovery", "Printing"]
    other = page.within(type="AdwPreferencesGroup", text="Other Services")
    assert [x["text"] for x in other.find(type="AdwComboRow")] == ["zzz", "aaa"]


def test_every_profile_of_the_package_has_a_name(program, gcc_world, system):
    # A profile the page does not know would stand under "Other Services" as "dictated" or "remote"
    expected = (PKG / "pocketarch-apparmor/expected").read_text()
    aa_system(system, expected=expected)
    netlog(gcc_world)
    page = mac_page(gcc_world.run(program, open_mac(dump("mac"))).dump("mac"))
    assert "Other Services" not in [g.get("text") for g in page.find(type="AdwPreferencesGroup")]
    remote = page.within(type="AdwPreferencesGroup", text="Remote Access")
    assert [x["text"] for x in remote.find(type="AdwComboRow")] == ["Secure Shell", "Remote Input"]
    assistant = page.within(type="AdwPreferencesGroup", text="Assistant")
    assert [x["text"] for x in assistant.find(type="AdwComboRow")] == [
        "Assistant", "Assistant Conversations", "Assistant Button", "Speech Recognition", "Speech Output"]
