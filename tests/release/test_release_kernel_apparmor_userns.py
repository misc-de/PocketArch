# AppArmor in a user namespace (doc/confinement.md#labels), patch 0006 of both kernels: there any
# program can mount its file over a trusted one, so a path gives no label, and the ids /etc/subuid
# gives a person choose no profile. The code under test is the kernel's own, cut out of the patched
# source as in test_release_kernel_modem_access.py. The person's programs with a label must therefore
# start outside such a namespace: their units are read as well.

import errno
import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from test_release_kernel_modem_access import definition, tree  # noqa: F401 (fixture)

pytestmark = pytest.mark.slow

HARNESS = Path(__file__).parent / "c" / "kernel_apparmor_userns_harness.c"
DOMAIN, UIDGID = "security/apparmor/domain.c", "include/linux/uidgid.h"
CHATTY = "/usr/bin/chatty"  # a path with a trusted label
HELPER = "/usr/bin/helper"  # a path the task's profile has a child profile for
OTHER = "/usr/bin/other"  # a path without a profile
DENIED = f"error {errno.EACCES}"


@pytest.fixture(scope="module")
def run(tree, tmp_path_factory):  # noqa: F811
    source = (tree / DOMAIN).read_text()
    work = tmp_path_factory.mktemp("harness")
    (work / "extracted.h").write_text("\n".join([
        definition((tree / UIDGID).read_text(), "uid_is_login_or_app"),
        *(definition(source, name) for name in (
            "find_attach", "find_attach_by_path", "next_name", "x_table_lookup", "x_to_label",
            "profile_transition", "aa_regular_user"))]))
    program = compile_c(work / "harness", [HARNESS], flags=["-I", str(work)])

    def call(*args):
        r = subprocess.run([str(program), *map(str, args)], capture_output=True, text=True, timeout=10)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()
    return call


def test_outside_a_namespace_the_path_gives_the_label(run):
    assert run("exec", "init", "unconfined", CHATTY) == CHATTY
    assert run("exec", "init", "unconfined", OTHER) == "unconfined"
    # A confined program that starts one with a label (Phosh starts Messages)
    assert run("exec", "init", "pux", CHATTY) == CHATTY
    assert run("exec", "init", "pix", CHATTY) == f"{CHATTY} scrubbed"
    assert run("exec", "init", "px", CHATTY) == f"{CHATTY} scrubbed"


def test_in_a_namespace_an_unconfined_program_stays_unconfined(run):
    assert run("exec", "own", "unconfined", CHATTY) == "unconfined"
    assert run("exec", "own", "unconfined", OTHER) == "unconfined"


@pytest.mark.parametrize("rule", ["none", "px", "pux", "pix"])
def test_in_a_namespace_a_confined_program_gets_what_a_path_without_a_profile_gets(run, rule):
    # No label, and no freedom either: the same as for any other file it may start
    there = run("exec", "own", rule, CHATTY)
    assert there == run("exec", "own", rule, OTHER) == run("exec", "init", rule, OTHER)
    assert there == {"none": DENIED, "px": DENIED, "pux": "unconfined", "pix": "app"}[rule]


@pytest.mark.parametrize("namespace", ["init", "own"])
def test_what_the_profile_itself_names_holds_everywhere(run, namespace):
    # Child profiles only restrict what the program starts: a namespace must not shake them off
    assert run("exec", namespace, "cx", HELPER) == f"{HELPER} scrubbed"
    assert run("exec", namespace, "cix", HELPER) == f"{HELPER} scrubbed"
    assert run("exec", namespace, "cx", OTHER) == DENIED
    assert run("exec", namespace, "named", OTHER) == f"{CHATTY} scrubbed"


@pytest.mark.parametrize("namespace", ["init", "own"])
def test_a_file_of_another_mount_namespace_gives_no_label(run, namespace):
    # /proc/PID/root/usr/bin/chatty, or a file handed over with its descriptor
    assert run("exec", namespace, "unconfined", CHATTY, "hidden") == "unconfined"
    assert run("exec", namespace, "pux", CHATTY, "hidden") == "unconfined"


def test_the_ids_of_a_persons_namespace_choose_no_profile(run):
    # The first users, systemd-homed's, /etc/subuid's
    people = [1000, 9999, 32011, 60000, 60001, 61183, 100000, 165535, 2000000]
    # root, system accounts and DynamicUser= services: systemd enters AppArmorProfile= as these
    services = [0, 1, 971, 999, 61184, 65519, 65534]
    assert run("uid", *people).split() == ["1"] * len(people)
    assert run("uid", *services).split() == ["0"] * len(services)


def test_no_way_to_a_profile_by_path_goes_past_the_namespace(tree):  # noqa: F811
    source = (tree / DOMAIN).read_text()
    # Every search among all profiles goes through the one function; the other call looks among the
    # children of the program's own profile
    calls = re.findall(r"= find_attach\(([^;]*)\);|return find_attach\(([^;]*)\);", source)
    assert sorted(re.sub(r"\s+", " ", a or b) for a, b in calls) == [
        "bprm, ns, &ns->base.profiles, name, info", "bprm, ns, &profile->base.profiles, name, info"]
    gate = definition(source, "find_attach_by_path")
    assert gate.index("current_user_ns() != &init_user_ns") < gate.index("find_attach(bprm")
    # systemd and LXC enter a profile with change_onexec, which asks no path
    assert "find_attach" not in definition(source, "handle_onexec")


def test_no_rule_names_a_trusted_label():
    # "px -> label" would give it by a path in a namespace too
    for f in sorted((PKG / "pocketarch-apparmor").glob("plinius.*")):
        rules = [line for line in f.read_text().splitlines() if not line.lstrip().startswith("#")]
        named = [line.split() for line in rules if " -> " in line and "change_profile" not in line
                 and "mount" not in line]
        assert all(words[1].startswith("C") for words in named), (f.name, named)


def test_units_of_labelled_programs_make_no_user_namespace():
    # A user unit with one of these gets a user namespace of its own from systemd (systemd.exec(5)),
    # and its program would lose the label
    makes_one = re.compile(r"^(Private(?!Network=no)\w+|Protect\w+|ReadOnlyPaths|ReadWritePaths|"
                           r"InaccessiblePaths|ExecPaths|NoExecPaths|Bind\w*Paths|TemporaryFileSystem|"
                           r"RootDirectory|RootImage|MountAPIVFS|DynamicUser)=", re.M)
    labelled = {m.group(1) for f in (PKG / "pocketarch-apparmor").glob("plinius.*")
                if (m := re.search(r"^profile \S+ (/\S+)", f.read_text(), re.M))}
    assert CHATTY in labelled
    units = [u for u in PKG.glob("*/*.service") if any(
        path in labelled for path in re.findall(r"^ExecStart=[-@:+!]*(\S+)", u.read_text(), re.M))]
    assert {u.name for u in units} >= {"pocketarch-securecall.service", "plinius-ai-assistant.service"}
    for unit in units:
        assert not makes_one.search(unit.read_text()), unit
