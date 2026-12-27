# Who may choose an AppArmor profile (doc/confinement.md#labels), patch 0007 of both kernels: services
# trust a program's label, so no program a person runs may pick one, not even through a profile that
# only logs, as obexd's: anybody's code runs under it (LD_PRELOAD). The code under test is the
# kernel's own, cut out of the patched source as in test_release_kernel_modem_access.py, down to the
# audit that turns a refusal in complain mode into success.

import errno
import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from test_release_kernel_modem_access import definition, tree  # noqa: F401 (fixture)

pytestmark = pytest.mark.slow

HARNESS = Path(__file__).parent / "c" / "kernel_apparmor_complain_harness.c"
APPARMOR = "security/apparmor"
UIDGID = "include/linux/uidgid.h"
CHATTY = "plinius.chatty"  # a label services trust
OBEXD = "plinius.obexd"
# The phone's user, the first of systemd's range, systemd-homed's, an id of /etc/subuid
PEOPLE = [32011, 1000, 60001, 100000]
SERVICES = [0, 971, 61184]  # root, a system account, a DynamicUser= service
WAYS = ["current", "exec", "stack", "stack-exec"]


@pytest.fixture(scope="module")
def run(tree, tmp_path_factory):  # noqa: F811
    domain = (tree / APPARMOR / "domain.c").read_text()
    work = tmp_path_factory.mktemp("harness")
    (work / "extracted.h").write_text("\n".join([
        definition((tree / UIDGID).read_text(), "uid_is_login_or_app"),
        definition((tree / APPARMOR / "include/audit.h").read_text(), "complain_error"),
        definition((tree / APPARMOR / "audit.c").read_text(), "aa_audit"),
        definition((tree / APPARMOR / "file.c").read_text(), "aa_audit_file"),
        *(definition(domain, name) for name in (
            "change_profile_perms_wrapper", "aa_regular_user", "aa_change_profile"))]))
    program = compile_c(work / "harness", [HARNESS], flags=["-I", str(work)])

    def call(*args):
        """(result, label, label of the next exec, log message)"""
        r = subprocess.run([str(program), *map(str, args)], capture_output=True, text=True, timeout=10)
        assert r.returncode == 0, r.stderr
        result, label, onexec, log = r.stdout.strip("\n").split(" ", 3)
        return int(result), label, onexec, log.strip()
    return call


@pytest.mark.parametrize("how", WAYS)
@pytest.mark.parametrize("mode", ["complain", "learning", "global", "complain+enforce",
                                  "ssh-complain+complain"])
def test_a_persons_program_gets_no_label_through_a_profile_that_only_logs(run, mode, how):
    for uid in PEOPLE:
        before = run(uid, mode, "test", CHATTY)[1]
        for target in (CHATTY, "plinius.waydroid"):
            result, label, onexec, _ = run(uid, mode, how, target)
            assert result == -errno.EACCES
            assert (label, onexec) == (before, "-")


@pytest.mark.parametrize("how", WAYS)
def test_unconfined_and_enforced_programs_of_a_person_choose_as_little(run, how):
    for uid in PEOPLE:
        assert run(uid, "unconfined", how, CHATTY)[:3] == (-errno.EPERM, "unconfined", "-")
        assert run(uid, "enforce", how, CHATTY)[:3] == (-errno.EACCES, OBEXD, "-")


def test_the_log_says_that_complain_mode_did_not_let_it_pass(run):
    # AppArmor's word for a profile in complain mode is ALLOWED
    assert run(32011, "complain", "current", CHATTY)[3] == (
        "ALLOWED regular user, refused in complain mode too")
    assert run(32011, "enforce", "current", CHATTY)[3] == "DENIED"
    assert run(0, "complain", "current", CHATTY)[3] == "ALLOWED"


@pytest.mark.parametrize("mode", ["ssh", "ssh-complain"])
def test_an_ssh_session_follows_its_rules_in_both_modes(run, mode):
    for target in ("unconfined", "plinius.waydroid"):
        assert run(32011, mode, "current", target) == (0, target, "-", "-")
        assert run(32011, mode, "exec", target) == (0, "plinius.ssh", target, "-")
    assert run(32011, mode, "current", CHATTY)[:3] == (-errno.EACCES, "plinius.ssh", "-")
    # Out of the label, it is an unconfined program like any other
    assert run(32011, "unconfined", "current", "plinius.ssh")[0] == -errno.EPERM


def test_a_name_without_a_profile_is_refused_a_person(run):
    # Complain mode makes up a learning profile for others
    assert run(32011, "complain", "current", "nothing")[:3] == (-errno.ENOENT, OBEXD, "-")
    assert run(971, "complain", "current", "nothing")[:3] == (0, f"{OBEXD}//null-nothing", "-")


@pytest.mark.parametrize("mode", ["complain", "learning", "unconfined"])
def test_root_and_system_accounts_choose_as_before(run, mode):
    # systemd enters AppArmorProfile= as the service's account, LXC as root
    for uid in [*SERVICES, "32011+"]:
        assert run(uid, mode, "current", CHATTY)[:3] == (0, CHATTY, "-")
        assert run(uid, mode, "exec", CHATTY)[2] == CHATTY
        assert run(uid, "enforce", "current", CHATTY)[0] == -errno.EACCES


def test_a_question_about_a_change_changes_nothing(run):
    for mode in ("complain", "unconfined"):
        result, label, onexec, _ = run(32011, mode, "test", CHATTY)
        assert (result, onexec) == (0, "-") and label != CHATTY


def test_nothing_else_sets_a_label_a_rule_did_not_allow(tree):  # noqa: F811
    domain = (tree / APPARMOR / "domain.c").read_text()
    # The one place that replaces the task's own label, and the one that sets that of the next exec
    assert len(re.findall(r"\baa_replace_current_label\(", domain)) == 1
    assert len(re.findall(r"\baa_set_current_onexec\(", domain)) == 1
    change = definition(domain, "aa_change_profile")
    check = change.index("change_profile_perms_wrapper(op")
    assert check < change.index("aa_replace_current_label(") < change.index("aa_set_current_onexec(")
    # A hat is a child of the program's own profile, in complain mode as well
    assert re.findall(r"= aa_find_child\((\w+), name\)", definition(domain, "change_hat")) == ["root"]


def test_both_kernels_apply_it():
    name = "0007-apparmor-No-choice-of-a-profile-through-one-in-complain-mode.patch"
    texts = [(PKG / k / name).read_bytes() for k in ("plinius-kernel", "ctwo-kernel")]
    assert texts[0] == texts[1]
