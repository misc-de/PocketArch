# pkgbuilds/glibc stands in for ALARM's glibc under its name (doc/packaging.md, "Stand-ins"): an
# upgrade of libc on every phone, so what decides whether it is one is checked here.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, TOOLS, load_script

DIR = PKG / "glibc"
# The state of ALARM's glibc that lacks the fixes
ALARM = "2.43+r22+g8362e8ce10b2-2"


@pytest.fixture(scope="module")
def text():
    return (DIR / "PKGBUILD").read_text()


@pytest.fixture(scope="module")
def info():
    return load_script(TOOLS / "pkgbuild_data.py").srcinfo(DIR / "PKGBUILD", "aarch64")


def test_it_is_an_upgrade_of_alarms_packages(info, text):
    if not shutil.which("vercmp"):
        pytest.skip("pacman's vercmp missing on the host")
    # The same two packages: another set would leave glibc-locales behind, which wants its glibc
    assert info["pkgname"] == ["glibc", "glibc-locales"]
    version = f"{info['pkgver']}-{re.search(r'^pkgrel=(.+)$', text, re.M)[1]}"
    assert int(subprocess.check_output(["vercmp", version, ALARM])) > 0
    # and ALARM's next release branch is one of ours: phones go back to ALARM by themselves
    assert int(subprocess.check_output(["vercmp", version, "2.44-1"])) < 0
    assert not re.search(r"^\s*(replaces|conflicts|epoch)=", text, re.M)


def test_version_and_source_name_the_same_commit(info, text):
    commit = re.search(r"^_commit=([0-9a-f]{40})$", text, re.M)[1]
    assert info["pkgver"].endswith("+g" + commit[:12])
    assert info["source"][0] == f"git+https://sourceware.org/git/glibc.git#commit={commit}"


def test_the_tools_know_it_as_a_stand_in(info):
    status = load_script(TOOLS / "status.py")
    assert "glibc" in status.STAND_INS
    series = status.RELEASE_SERIES["glibc"]
    assert info["pkgver"].startswith(series + "+")
    assert status.FOLLOW_BRANCH["glibc"] == f"release/{series}/master"


def test_configured_for_the_phones(text):
    for flag in ("--prefix=/usr", "--host=aarch64-unknown-linux-gnu", "--enable-bind-now",
                 "--enable-memory-tagging", "--enable-stack-protector=strong", "--disable-nscd"):
        assert re.search(rf"^\t\t{flag}$", text, re.M), flag


def check(tmp_path, results):
    """Runs check() with a make that leaves these results: {test: first line or None}."""
    build = tmp_path / "glibc-build"
    build.mkdir()
    (build / "config.make").write_text("CFLAGS = -O2 -fno-plt -fexceptions -Werror=format-security\n")
    script = f"""
        source {DIR}/PKGBUILD
        srcdir={tmp_path}
        declare -A results=({' '.join(f"[{t}]='{r}'" for t, r in results.items())})
        make() {{
            local t=${{2#t=}}
            echo "log of $t"
            [[ -n ${{results[$t]-PASS: $t}} ]] || return 2
            mkdir -p "${{t%/*}}"
            echo "${{results[$t]-PASS: $t}}" > "$t.test-result"
        }}
        cd {tmp_path}
        check
    """
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60), build


def test_check_runs_the_tests_of_the_fixes(tmp_path):
    r, build = check(tmp_path, {"catgets/tst-catopen-path-traversal":
                                "UNSUPPORTED: catgets/tst-catopen-path-traversal"})
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert len(lines) >= 17 and len(set(lines)) == len(lines)
    # intl's test makes the locale catgets' test needs
    assert lines[:2] == ["PASS: intl/tst-gettext-path-traversal", "UNSUPPORTED: catgets/tst-catopen-path-traversal"]
    assert all(l.startswith("PASS: ") for l in lines[2:])
    assert (build / "config.make").read_text() == "CFLAGS = -O2   -Wformat-security\n"


@pytest.mark.parametrize("result", ["FAIL: posix/bug-regex40", ""])
def test_check_fails_with_a_failed_or_missing_test(tmp_path, result):
    r, _build = check(tmp_path, {"posix/bug-regex40": result})
    assert r.returncode == 1
    assert "failed: posix/bug-regex40" in r.stderr
    assert "log of posix/bug-regex40" in r.stdout
