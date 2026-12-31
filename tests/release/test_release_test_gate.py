# tools/test-gate.py: which package directories passed a full green test run, and the check
# tools/publish.sh makes before a package goes to beta. The script runs against a tree in
# tmp_path (its ROOT moved there); the result file is in tmp_path too (PLINIUS_TEST_PASS).

import hashlib
import json
import os
import shutil
import subprocess

import pytest

from conftest import TOOLS, load_script
from release_sim import write_db, write_tar

SCRIPT = TOOLS / "test-gate.py"


class Tree:
    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / "volla"
        self.pkgbuilds = self.root / "pkgbuilds"
        self.pkgbuilds.mkdir(parents=True)
        self.result = tmp_path / "test-pass.json"
        self.repo = tmp_path / "repo"
        self.beta = tmp_path / "beta"
        self.repo.mkdir()
        self.beta.mkdir()
        self.mod = load_script(SCRIPT)
        monkeypatch.setattr(self.mod, "ROOT", str(self.root))
        monkeypatch.setattr(self.mod, "PKGBUILDS", str(self.pkgbuilds))
        monkeypatch.setenv("PLINIUS_TEST_PASS", str(self.result))
        # A tree that is no checkout must not find the repository around tmp_path either
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        self.snap = tmp_path / "snap.json"

    def package(self, name, version="1.0-1", epoch=None, files=None):
        d = self.pkgbuilds / name
        d.mkdir(exist_ok=True)
        ver, rel = version.split("-")
        text = f"pkgname={name}\npkgver={ver}\npkgrel={rel}\n"
        if epoch:
            text += f"epoch={epoch}\n"
        (d / "PKGBUILD").write_text(text)
        for f, data in (files or {}).items():
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).write_text(data)
        return d

    def built(self, packages, in_beta=()):
        """packages: {file stem: (base, version)}; in_beta: stems beta already has identically."""
        entries = {}
        for stem, (base, version) in packages.items():
            fn = f"{stem}-aarch64.pkg.tar.zst"
            self.build(fn, base)
            if stem in in_beta:
                shutil.copy(self.repo / fn, self.beta / fn)
            entries[stem] = {"FILENAME": fn, "NAME": stem.rsplit("-", 2)[0], "BASE": base,
                             "VERSION": version}
        return write_db(self.repo / "plinius-local.db.tar.gz", entries)

    def build(self, fn, base, script=None):
        """The package file as makepkg leaves it: the PKGBUILD's checksum, the install script"""
        pkgbuild = self.pkgbuilds / base / "PKGBUILD"
        text = pkgbuild.read_bytes() if pkgbuild.exists() else b""
        members = {".BUILDINFO": f"format = 2\npkgbase = {base}\npkgbuild_sha256sum = "
                                 f"{hashlib.sha256(text).hexdigest()}\n".encode()}
        if script is not None:
            members[".INSTALL"] = script.encode()
        write_tar(self.repo / fn, members)

    def main(self, *args):
        return self.mod.main(list(args))

    def green_run(self, *wobbly, change_during=None):
        assert self.main("snapshot", str(self.snap)) == 0
        if change_during:
            change_during()
        return self.main("pass", str(self.snap), *wobbly)

    def check(self):
        return self.main("check", str(self.repo / "plinius-local.db.tar.gz"), str(self.beta))

    def passed(self):
        return json.loads(self.result.read_text())


@pytest.fixture
def tree(tmp_path, monkeypatch):
    return Tree(tmp_path, monkeypatch)


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    *args], check=True, capture_output=True)


# --- fingerprints ---------------------------------------------------------------------------------

def test_fingerprint_follows_path_content_and_exec_bit(tree):
    d = tree.package("foo", files={"a.c": "int a;", "sub/b.sh": "echo"})
    tree.package("bar")
    first = tree.mod.fingerprints()
    assert sorted(first) == ["bar", "foo"]
    assert tree.mod.fingerprints() == first
    (d / "a.c").write_text("int a = 1;")
    content = tree.mod.fingerprints()
    assert content["foo"] != first["foo"] and content["bar"] == first["bar"]
    (d / "sub/b.sh").chmod(0o755)
    mode = tree.mod.fingerprints()["foo"]
    assert mode != content["foo"]
    (d / "sub/b.sh").rename(d / "b.sh")
    assert tree.mod.fingerprints()["foo"] != mode


def test_fingerprint_of_a_symlink_is_its_target(tree):
    d = tree.package("foo", files={"x": "1", "y": "2"})
    (d / "link").symlink_to("x")
    first = tree.mod.fingerprints()["foo"]
    (d / "x").write_text("changed")
    after_target = tree.mod.fingerprints()["foo"]
    (d / "link").unlink()
    (d / "link").symlink_to("y")
    assert len({first, after_target, tree.mod.fingerprints()["foo"]}) == 3


def test_fingerprint_follows_a_file_shared_from_another_package(tree):
    tree.package("owner", files={"shared.c": "1"})
    d = tree.package("user")
    (d / "shared.c").symlink_to("../owner/shared.c")
    first = tree.mod.fingerprints()
    (tree.pkgbuilds / "owner" / "shared.c").write_text("2")
    after = tree.mod.fingerprints()
    assert after["user"] != first["user"]
    assert after["owner"] != first["owner"]


def test_fingerprint_of_a_dangling_symlink(tree):
    d = tree.package("foo")
    (d / "link").symlink_to("gone")
    dangling = tree.mod.fingerprints()["foo"]
    (d / "gone").mkdir()
    (d / "gone" / "x").write_text("1")
    to_directory = tree.mod.fingerprints()["foo"]
    assert dangling != to_directory  # the directory's file counts on its own
    (d / "gone" / "x").unlink()
    (d / "gone").rmdir()
    assert tree.mod.fingerprints()["foo"] == dangling


def test_fingerprint_in_a_checkout_leaves_ignored_files_out(tree):
    d = tree.package("foo", files={"a.c": "int a;"})
    (tree.root / ".gitignore").write_text("/pkgbuilds/foo/mirror/\n")
    git(tree.root, "init", "-q")
    git(tree.root, "add", "-A")
    git(tree.root, "commit", "-q", "-m", "x")
    first = tree.mod.fingerprints()
    # A bare source mirror next to the PKGBUILD changes nothing, a new untracked file does
    (d / "mirror").mkdir()
    (d / "mirror/HEAD").write_text("ref: refs/heads/main\n")
    assert tree.mod.fingerprints() == first
    (d / "new.patch").write_text("patch")
    assert tree.mod.fingerprints()["foo"] != first["foo"]
    # A versioned file deleted in the tree counts as gone, not as an error
    (d / "a.c").unlink()
    (d / "new.patch").unlink()
    assert tree.mod.fingerprints()["foo"] != first["foo"]


def test_only_files_inside_a_package_directory_count(tree):
    (tree.pkgbuilds / "README").write_text("top level")
    tree.package("foo")
    fifo = tree.pkgbuilds / "foo" / "fifo"
    os.mkfifo(fifo)
    assert list(tree.mod.fingerprints()) == ["foo"]


# --- pass / fail ------------------------------------------------------------------------------------

def test_green_run_records_the_directories(tree):
    tree.package("foo")
    tree.package("bar")
    assert tree.green_run() == 0
    p = tree.passed()
    assert p["packages"] == tree.mod.fingerprints()
    assert p["changed_during_run"] == [] and p["wobbly"] == []
    assert p["commit"] is None  # no checkout
    assert p["time"].endswith("Z")


def test_green_run_leaves_out_what_changed_while_it_ran(tree, capsys):
    tree.package("foo")
    bar = tree.package("bar")

    def change():
        (bar / "x.c").write_text("new")
        tree.package("baz")
        import shutil
        shutil.rmtree(tree.pkgbuilds / "foo")

    tree.green_run(change_during=change)
    p = tree.passed()
    assert p["packages"] == {}
    assert p["changed_during_run"] == ["bar", "baz", "foo"]
    assert "not counted as tested: bar, baz, foo" in capsys.readouterr().err


def test_green_run_names_its_wobbly_tests_and_the_commit(tree):
    tree.package("foo")
    git(tree.root, "init", "-q")
    git(tree.root, "add", "-A")
    git(tree.root, "commit", "-q", "-m", "x")
    tree.green_run("tests/b.py::t", "tests/a.py::t[1]")
    p = tree.passed()
    assert p["wobbly"] == ["tests/a.py::t[1]", "tests/b.py::t"]
    assert len(p["commit"]) == 40


def test_red_run_takes_everything_back(tree, capsys):
    tree.package("foo")
    tree.green_run()
    assert tree.main("fail") == 0
    assert not tree.result.exists()
    assert tree.main("fail") == 0  # nothing to take back
    assert "no package counts as tested" in capsys.readouterr().err


# --- check ------------------------------------------------------------------------------------------

def test_check_nothing_new_for_beta(tree, capsys):
    tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")}, in_beta={"foo-1.0-1"})
    assert tree.check() == 0  # without any test run: beta has it already
    assert "nothing new for beta" in capsys.readouterr().err


def test_check_without_a_green_run(tree, capsys):
    tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    assert tree.check() == 1
    err = capsys.readouterr().err
    assert "Error: test gate: foo: no green full test run" in err
    assert "tools/run-tests.sh without arguments makes a full run" in err


def test_check_passes_what_the_green_run_saw(tree, capsys):
    tree.package("foo")
    tree.package("bar")
    tree.built({"foo-1.0-1": ("foo", "1.0-1"), "bar-1.0-1": ("bar", "1.0-1")},
               in_beta={"bar-1.0-1"})
    tree.green_run("tests/x.py::t")
    assert tree.check() == 0
    err = capsys.readouterr().err
    assert f"1 new for beta, all from sources of the green full test run of {tree.passed()['time']}" in err
    assert "wobbly test (failed among the others, passed alone): tests/x.py::t" in err


def test_check_a_package_beta_has_in_another_build(tree):
    tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    built = (tree.repo / "foo-1.0-1-aarch64.pkg.tar.zst").read_bytes()
    (tree.beta / "foo-1.0-1-aarch64.pkg.tar.zst").write_bytes(built[:-1] + b"X")  # same size
    assert tree.check() == 1
    (tree.beta / "foo-1.0-1-aarch64.pkg.tar.zst").write_bytes(b"other size")
    assert tree.check() == 1
    (tree.beta / "foo-1.0-1-aarch64.pkg.tar.zst").write_bytes(built)
    assert tree.check() == 0


def test_check_large_identical_packages_are_compared_in_full(tree):
    tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    data = os.urandom(3 << 20)
    (tree.repo / "foo-1.0-1-aarch64.pkg.tar.zst").write_bytes(data)
    (tree.beta / "foo-1.0-1-aarch64.pkg.tar.zst").write_bytes(data)
    assert tree.check() == 0
    (tree.beta / "foo-1.0-1-aarch64.pkg.tar.zst").write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    assert tree.check() == 1


def test_check_a_directory_changed_after_the_run(tree, capsys):
    d = tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    tree.green_run()
    (d / "fix.patch").write_text("later")
    assert tree.check() == 1
    assert f"foo: changed since the last green full test run ({tree.passed()['time']})" in \
        capsys.readouterr().err


def test_check_a_package_the_green_run_did_not_have(tree, capsys):
    tree.green_run()
    tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    assert tree.check() == 1
    assert "foo: not in the last green full test run" in capsys.readouterr().err


def test_check_a_package_built_from_another_version(tree, capsys):
    tree.package("foo", "1.0-2")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    tree.green_run()
    assert tree.check() == 1
    assert "foo: built as 1.0-1, the tree has 1.0-2: rebuild it from the tree" in \
        capsys.readouterr().err


def test_check_split_packages_and_epoch(tree, capsys):
    tree.package("biomd", "0.3-4", epoch=1)
    tree.built({"biomd-1:0.3-4": ("biomd", "1:0.3-4"), "biomd-tools-1:0.3-4": ("biomd", "1:0.3-4")})
    tree.green_run()
    assert tree.check() == 0
    assert "1 new for beta" in capsys.readouterr().err


def test_check_split_packages_from_two_versions(tree, capsys):
    tree.package("biomd", "0.3-4")
    tree.built({"biomd-0.3-4": ("biomd", "0.3-4"), "biomd-tools-0.3-3": ("biomd", "0.3-3")})
    tree.green_run()
    assert tree.check() == 1
    assert "biomd: built as 0.3-3, 0.3-4, the tree has 0.3-4" in capsys.readouterr().err


def test_check_without_a_pkgbuild_or_with_a_broken_one(tree, capsys):
    tree.package("broken")
    (tree.pkgbuilds / "broken" / "PKGBUILD").write_text("pkgver=1\nexit 1\n")
    tree.built({"gone-1-1": ("gone", "1-1"), "broken-1-1": ("broken", "1-1")})
    tree.green_run()
    assert tree.check() == 1
    err = capsys.readouterr().err
    assert "gone: no pkgbuilds/gone/PKGBUILD" in err
    assert "broken: built as 1-1, the tree has a PKGBUILD that does not load" in err


def test_check_database_without_base_takes_the_name(tree):
    tree.package("foo")
    fn = "foo-1.0-1-aarch64.pkg.tar.zst"
    tree.build(fn, "foo")
    write_db(tree.repo / "plinius-local.db.tar.gz",
             {"foo-1.0-1": {"FILENAME": fn, "NAME": "foo", "VERSION": "1.0-1",
                            "DEPENDS": ["glib2", "bash"]}})
    tree.green_run()
    assert tree.check() == 0


# --- built from these sources -------------------------------------------------------------------------

FOO = "foo-1.0-1-aarch64.pkg.tar.zst"


def test_check_same_version_from_another_pkgbuild(tree, capsys):
    """The sources changed and passed the tests, but the package is from before (no new pkgrel)."""
    d = tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    with open(d / "PKGBUILD", "a") as f:
        f.write("sha256sums=(0123)\n")
    tree.green_run()
    assert tree.check() == 1
    assert f"foo: {FOO} was not built from the PKGBUILD in the tree: rebuild it" in \
        capsys.readouterr().err
    tree.build(FOO, "foo")
    assert tree.check() == 0


@pytest.mark.parametrize("content", [b"no archive", None])
def test_check_a_package_that_does_not_say_what_it_is_from(tree, capsys, content):
    tree.package("foo")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    if content is None:
        write_tar(tree.repo / FOO, {".PKGINFO": b"pkgname = foo\n"})
    else:
        (tree.repo / FOO).write_bytes(content)
    tree.green_run()
    assert tree.check() == 1
    assert "was not built from the PKGBUILD in the tree" in capsys.readouterr().err


def test_check_every_part_of_a_split_package(tree, capsys):
    tree.package("biomd", "0.3-4")
    tree.built({"biomd-0.3-4": ("biomd", "0.3-4"), "biomd-tools-0.3-4": ("biomd", "0.3-4")})
    write_tar(tree.repo / "biomd-tools-0.3-4-aarch64.pkg.tar.zst",
              {".BUILDINFO": b"pkgbuild_sha256sum = 00\n"})
    tree.green_run()
    assert tree.check() == 1
    err = capsys.readouterr().err
    assert "biomd: biomd-tools-0.3-4-aarch64.pkg.tar.zst was not built" in err
    assert "biomd: biomd-0.3-4" not in err


def test_check_the_install_script_is_the_trees(tree, capsys):
    d = tree.package("foo", files={"foo.install": "post_install() { :; }\n",
                                   "foo-tools.install": "post_install() { true; }\n"})
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    tree.green_run()
    assert tree.check() == 0  # a part without a script
    for script in ("post_install() { :; }\n", "post_install() { true; }\n"):
        tree.build(FOO, "foo", script)
        assert tree.check() == 0
    (d / "foo-tools.install").write_text("post_install() { false; }\n")
    tree.green_run()
    assert tree.check() == 1
    assert f"foo: {FOO} has another install script than the tree: rebuild it" in \
        capsys.readouterr().err


@pytest.mark.parametrize("arrays, unchecked", [
    ("source=(a.c)\nsha256sums=(12)\n", None),
    ("source=(a.c b.c)\nsha256sums=(12 SKIP)\n", "b.c"),
    ("source=(a.c b.c)\nsha256sums=(SKIP SKIP)\n", "a.c, b.c"),
    ("source=(a.c)\nsha256sums=(SKIP)\nb2sums=(12)\n", None),
    ("source=(a.c)\n", "a.c"),
    ("files=(x y)\nsums=(1)\nsource=(a.c)\nsha256sums=(SKIP)\n", "a.c"),
    # What comes from the network is another matter: a git commit names its content
    ("source=(git+https://example.org/x.git#commit=1 x::https://example.org/y)\n"
     "sha256sums=(SKIP SKIP)\n", None),
    ("source=(a.c)\nsha256sums=(12)\nsource_aarch64=(b.bin)\nsha256sums_aarch64=(SKIP)\n", "b.bin"),
    ("source=(a.c)\nsha256sums=(SKIP)\nsource_aarch64=(b.bin)\nsha256sums_aarch64=(12)\n", "a.c"),
])
def test_check_local_sources_need_a_checksum(tree, capsys, arrays, unchecked):
    d = tree.package("foo")
    with open(d / "PKGBUILD", "a") as f:
        f.write(arrays)
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    tree.green_run()
    assert tree.check() == (1 if unchecked else 0)
    err = capsys.readouterr().err
    if unchecked:
        assert f"foo: no checksum in the PKGBUILD for {unchecked}: the package cannot be" in err


def test_check_sources_that_cannot_be_read(tree, capsys):
    d = tree.package("foo")
    with open(d / "PKGBUILD", "a") as f:
        f.write("readonly files=x\nsource=(a.c)\nsha256sums=(SKIP)\n")
    tree.built({"foo-1.0-1": ("foo", "1.0-1")})
    tree.green_run()
    assert tree.check() == 1
    assert "foo: the sources of its PKGBUILD cannot be read: " in capsys.readouterr().err


# --- command line -----------------------------------------------------------------------------------

@pytest.mark.parametrize("args", [[], ["snapshot"], ["pass"], ["fail", "x"], ["check", "db"],
                                  ["other"]])
def test_usage(tree, args, capsys):
    assert tree.main(*args) == 2
    assert "usage: tools/test-gate.py" in capsys.readouterr().err


def test_command_line_on_the_repository(tmp_path):
    """The script as publish.sh and run-tests.sh call it, on this checkout (only reads it)."""
    snap = tmp_path / "snap.json"
    env = dict(os.environ, PLINIUS_TEST_PASS=str(tmp_path / "pass.json"))
    r = subprocess.run(["python3", str(SCRIPT), "snapshot", str(snap)], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "pocketarch-keyring" in json.loads(snap.read_text())["packages"]
    r = subprocess.run(["python3", str(SCRIPT)], env=env, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 2
