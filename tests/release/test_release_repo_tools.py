# The release tooling around the signed repo [pocketarch]: tools/lib.sh (helpers), publish.sh
# (local repo -> beta), release.sh (beta -> stable), upload-repo.sh (to the server), stamp.sh
# (freshness stamps) and candidate.sh (argument handling and the result step).
#
# Every script runs as a copy in tmp_path/volla/tools, so VOLLA_DIR and with it build/ lie in
# tmp_path; the real build/ and the signing key are never touched. gpg is a stub whose
# "signature" is "sig:" + the file's sha256 (verify checks exactly that), rsync, ssh, curl,
# repo-add and unshare are stubs as well. bsdtar is the real one (it only reads).

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import time
import types

import pytest

from conftest import PKG, TOOLS, device_files, load_script
from release_sim import write_db, write_tar

FPR = "0123456789ABCDEF0123456789ABCDEF01234567"
SCRIPTS = ("lib.sh", "publish.sh", "release.sh", "upload-repo.sh", "stamp.sh", "candidate.sh",
           "publish-android.sh", "remote-build.sh", "package-changes.sh")

GPG = r'''
last=${@: -1}
case " $* " in
*" --list-secret-keys "*)
	[[ -e $GNUPGHOME/secret ]] || exit 0  # like gpg: no keys, no output
	echo "sec:u:255:22:89ABCDEF01234567:1700000000::::::scESC:::+:::ed25519:::0:"
	echo "fpr:::::::::$(cat "$GNUPGHOME/secret"):" ;;
*" --verify "*)
	sig=${@: -2:1}
	[[ -f $sig && $(cat "$sig") == "sig:$(sha256sum < "$last" | cut -c1-64)" ]] ;;
*" --detach-sign "*)
	out=
	while (($#)); do [[ $1 == -o ]] && out=$2; shift; done
	[[ -e $GNUPGHOME/secret ]] || exit 2
	echo "sig:$(sha256sum < "$last" | cut -c1-64)" > "$out" ;;
*) exit 2 ;;
esac
'''

REPO_ADD = r'''
db= files=()
while (($#)); do
	case $1 in
	-q | --sign | --verify) ;;
	--key) shift ;;
	*) if [[ -z $db ]]; then db=$1; else files+=("$1"); fi ;;
	esac
	shift
done
for f in "${files[@]}"; do [[ -e $f ]] || { echo "repo-add: $f missing" >&2; exit 1; }; done
cp "$FAKE_DB" "$db"
fdb=${db%/*}/pocketarch.files.tar.gz
cp "$FAKE_DB" "$fdb"
for f in "$db" "$fdb"; do echo "sig:$(sha256sum < "$f" | cut -c1-64)" > "$f.sig"; done
'''


def sig(path):
    return "sig:" + hashlib.sha256(path.read_bytes()).hexdigest() + "\n"


class Repo:
    def __init__(self, tmp_path, fake_bin):
        self.tmp = tmp_path
        self.volla = tmp_path / "volla"
        self.tools = self.volla / "tools"
        self.tools.mkdir(parents=True)
        for s in SCRIPTS:
            shutil.copy(TOOLS / s, self.tools / s)
        self.build = self.volla / "build"
        self.local = self.build / "repo/local"
        self.pub = self.build / "repo/plinius"
        self.beta = self.pub / "beta/aarch64"
        self.stable = self.pub / "aarch64"
        self.gnupg = tmp_path / "gnupg"
        self.gnupg.mkdir()
        (self.gnupg / "secret").write_text(FPR)
        self.fake_bin = fake_bin
        fake_bin.stub("gpg", GPG)
        fake_bin.stub("repo-add", REPO_ADD)
        fake_bin.stub("rsync")
        fake_bin.stub("ssh")
        fake_bin.stub("curl", 'cat "$FAKE_REMOTE"')
        fake_bin.stub("unshare")
        fake_bin.stub("uname", '[[ $1 == -m ]] && echo aarch64')
        bsdtar = shutil.which("bsdtar")
        if not bsdtar:
            pytest.skip("bsdtar missing on the host")
        fake_bin.stub("bsdtar", f'exec {bsdtar} "$@"')
        fake_bin.stub("rmdir", f'exec {shutil.which("rmdir")} "$@"')
        self.freigabe(0)
        self.gate(0)

    def freigabe(self, status):
        f = self.tools / "freigabe.py"
        f.write_text(f"#!/bin/bash\n[[ $1 == --check ]] || exit 9\nexit {status}\n")
        f.chmod(0o755)

    def gate(self, status):
        """tools/test-gate.py as a stand-in: logs its arguments, answers check with status."""
        f = self.tools / "test-gate.py"
        f.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{self.tmp}/gate.log"\n'
                     f'[[ $1 == check ]] || exit 9\nexit {status}\n')
        f.chmod(0o755)

    def gate_calls(self):
        log = self.tmp / "gate.log"
        return log.read_text().splitlines() if log.exists() else []

    def local_repo(self, packages, keyring_fpr=FPR):
        """packages: {name: version}; pocketarch-keyring is added with keyring_fpr (None: left out)."""
        self.local.mkdir(parents=True, exist_ok=True)
        entries = {}
        for name, version in packages.items():
            fn = f"{name}-{version}-aarch64.pkg.tar.zst"
            (self.local / fn).write_bytes(f"package {name} {version}".encode())
            entries[f"{name}-{version}"] = {"FILENAME": fn, "NAME": name, "VERSION": version}
        if keyring_fpr is not None:
            fn = "pocketarch-keyring-1-1-any.pkg.tar.zst"
            write_tar(self.local / fn, {".PKGINFO": "pkgname = pocketarch-keyring\n",
                                        "usr/share/pacman/keyrings/plinius-trusted":
                                            f"{keyring_fpr}:4:\n"})
            entries["pocketarch-keyring-1-1"] = {"FILENAME": fn, "NAME": "pocketarch-keyring",
                                              "VERSION": "1-1"}
        write_db(self.local / "plinius-local.db.tar.gz", entries)
        return entries

    def env(self, **extra):
        values = dict(HOME=self.tmp, SIGN_GNUPG=self.gnupg,
                      FAKE_DB=self.local / "plinius-local.db.tar.gz")
        values.update(extra)
        return self.fake_bin.env(isolated=True, **values)

    def run(self, script, *args, **extra):
        return subprocess.run(["bash", str(self.tools / script), *args], env=self.env(**extra),
                              capture_output=True, text=True, timeout=60, cwd=self.tmp)

    def lib(self, code, **extra):
        return subprocess.run(["bash", "-c", f'set -euo pipefail\n. "{self.tools / "lib.sh"}"\n{code}'],
                              env=self.env(**extra), capture_output=True, text=True, timeout=60)

    def signed(self):
        return [c[c.index("-o") + 1] for c in self.fake_bin.calls("gpg") if "--detach-sign" in c]


@pytest.fixture
def repo(tmp_path, fake_bin):
    return Repo(tmp_path, fake_bin)


def ok(r):
    assert r.returncode == 0, f"exit {r.returncode}\n{r.stdout}\n{r.stderr}"
    return r


def fails(r, text=None):
    assert r.returncode != 0, f"unexpected success\n{r.stdout}\n{r.stderr}"
    if text:
        assert text in r.stderr, r.stderr
    return r


# --- lib.sh ------------------------------------------------------------------------------------

def test_lib_paths_follow_the_checkout(repo):
    r = ok(repo.lib('echo "$VOLLA_DIR $PUBREPO $LOCALREPO $SIGN_GNUPG"'))
    assert r.stdout.split() == [str(repo.volla), str(repo.pub), str(repo.local), str(repo.gnupg)]


def test_channel_dir(repo):
    r = ok(repo.lib('channel_dir stable /srv/repo; channel_dir beta /srv/repo'))
    assert r.stdout.split() == ["/srv/repo/aarch64", "/srv/repo/beta/aarch64"]
    r = ok(repo.lib('channel_dir beta "u@h:/r"', ARCH="x86_64"))
    assert r.stdout.strip() == "u@h:/r/beta/x86_64"
    fails(repo.lib("channel_dir nightly /srv/repo"), "unknown channel: nightly")


def test_unsupported_arch_stops(repo):
    fails(repo.lib("true", ARCH="riscv64"), "ARCH=riscv64 not supported")


def test_mirrorlist(repo):
    r = ok(repo.lib('mirrorlist; echo "first $MIRROR"', MIRRORS="https://a http://b"))
    assert r.stdout.splitlines() == ["Server = https://a/$arch/$repo", "Server = http://b/$arch/$repo",
                                     "first https://a"]
    r = ok(repo.lib("mirrorlist | head -1", ARCH="x86_64"))
    assert r.stdout.strip() == "Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch"


def test_phone_mirrorlist_is_https_only(repo):
    # Whatever the builder uses for the chroot
    r = ok(repo.lib("phone_mirrorlist", MIRRORS="http://printer.local/alarm"))
    lines = r.stdout.splitlines()
    assert len(lines) >= 2 and all(line.startswith("Server = https://") for line in lines)
    r = ok(repo.lib("phone_mirrorlist", PHONE_MIRRORS="https://mirror.example.org/alarm"))
    assert r.stdout == "Server = https://mirror.example.org/alarm/$arch/$repo\n"
    fails(repo.lib("phone_mirrorlist", PHONE_MIRRORS="https://a.example.org http://b.example.org"),
          "http://b.example.org is not https")


def test_db_versions_sorted_by_name(repo, tmp_path):
    db = write_db(tmp_path / "x.db.tar.gz", {
        "zlib-1.3-1": {"NAME": "zlib", "VERSION": "1.3-1"},
        "avahi-1:0.9-2": {"NAME": "avahi", "VERSION": "1:0.9-2"},
        "Mesa-1-1": {"NAME": "Mesa", "VERSION": "1-1"}})
    r = ok(repo.lib(f'db_versions "{db}"'))
    assert r.stdout.splitlines() == ["Mesa 1-1", "avahi 1:0.9-2", "zlib 1.3-1"]


def test_sign_key(repo):
    assert ok(repo.lib("sign_key")).stdout.strip() == FPR
    assert ok(repo.lib("sign_key", SIGN_GNUPG=repo.tmp / "none")).stdout == ""


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def channel_with_database(tmp_path):
    """A channel directory as publish.sh leaves it: pocketarch.db(.sig) link to the tar.gz files."""
    out = tmp_path / "chan"
    out.mkdir()
    (out / "pocketarch.db.tar.gz").write_bytes(b"the database")
    (out / "pocketarch.db.tar.gz.sig").write_bytes(b"its signature")
    os.symlink("pocketarch.db.tar.gz", out / "pocketarch.db")
    os.symlink("pocketarch.db.tar.gz.sig", out / "pocketarch.db.sig")
    return out


def test_write_stamp(repo, tmp_path):
    out = channel_with_database(tmp_path)
    before = int(time.time())
    ok(repo.lib(f'write_stamp beta "{out}" {FPR}', ))
    fields = dict(line.split("=", 1) for line in (out / "pocketarch.stamp").read_text().splitlines())
    assert list(fields) == ["channel", "time", "db", "db_sha256", "sig_sha256"]
    assert fields["channel"] == "beta" and before <= int(fields["time"]) <= time.time()
    # It names the file pocketarch.db links to, what pacman downloads as pocketarch.db
    assert fields["db"] == "pocketarch.db.tar.gz"
    assert fields["db_sha256"] == sha256(out / "pocketarch.db.tar.gz")
    assert fields["sig_sha256"] == sha256(out / "pocketarch.db.tar.gz.sig")
    assert (out / "pocketarch.stamp.sig").read_text() == sig(out / "pocketarch.stamp")
    assert sorted(p.name for p in out.iterdir()) == ["plinius.db", "plinius.db.sig", "plinius.stamp",
                                                    "plinius.stamp.sig", "pocketarch.db",
                                                    "pocketarch.db.sig", "pocketarch.db.tar.gz",
                                                    "pocketarch.db.tar.gz.sig", "pocketarch.stamp",
                                                    "pocketarch.stamp.sig"]
    # The phones not yet renamed to [pocketarch] fetch the same files under the old names
    for old, new in (("plinius.db", "pocketarch.db.tar.gz"), ("plinius.db.sig", "pocketarch.db.tar.gz.sig"),
                     ("plinius.stamp", "pocketarch.stamp"), ("plinius.stamp.sig", "pocketarch.stamp.sig")):
        assert os.readlink(out / old) == new


@pytest.mark.parametrize("missing, error", [("pocketarch.db.tar.gz", "write_stamp: no database"),
                                            ("pocketarch.db.tar.gz.sig", "write_stamp: no signature")])
def test_write_stamp_needs_the_database_and_its_signature(repo, tmp_path, missing, error):
    # A stamp without its database would warn on every device; the dangling link left counts as
    # missing
    out = channel_with_database(tmp_path)
    (out / missing).unlink()
    fails(repo.lib(f'write_stamp stable "{out}" {FPR}'), error)
    assert not (out / "pocketarch.stamp").exists() and not (out / "pocketarch.stamp.sig").exists()
    assert repo.signed() == []


def test_stamp_of_write_stamp_passes_the_device_check(repo, tmp_path, monkeypatch):
    # What tools/lib.sh writes is what plinius-repo-stamp (plinius-software) reads: the database
    # pacman fetched as sync/pocketarch.db matches, another one does not. The fake gpg signs nothing
    # real, so only the signature check is left out.
    out = channel_with_database(tmp_path)
    ok(repo.lib(f'write_stamp stable "{out}" {FPR}'))
    stamp = load_script(PKG / "pocketarch-software" / "plinius-repo-stamp", "repo_stamp_for_tools")
    conf = tmp_path / "pacman.conf"
    conf.write_text("[pocketarch]\nServer = https://plinius.example/repo/$arch\n")
    files = {"pocketarch.stamp": (out / "pocketarch.stamp").read_bytes(), "pocketarch.stamp.sig": b"sig"}
    monkeypatch.setattr(stamp, "PACMAN_CONF", str(conf))
    monkeypatch.setattr(stamp, "SYSTEM_STATE", str(tmp_path / "state" / "repo-stamp"))
    monkeypatch.setattr(stamp, "signed", lambda data, signature: data == files["pocketarch.stamp"])
    monkeypatch.setattr(stamp, "fetch", lambda server, repo: [files[f"{repo}.stamp"], files[f"{repo}.stamp.sig"]])
    monkeypatch.setattr(stamp, "time", types.SimpleNamespace(time=time.time, sleep=lambda s: None))
    monkeypatch.setattr(stamp.os, "geteuid", lambda: 1000)
    sync = tmp_path / "sync"
    sync.mkdir()
    shutil.copy(out / "pocketarch.db.tar.gz", sync / "pocketarch.db")
    shutil.copy(out / "pocketarch.db.tar.gz.sig", sync / "pocketarch.db.sig")
    assert stamp.check(str(sync / "pocketarch.db"))["result"] == "ok"
    (sync / "pocketarch.db").write_bytes(b"an older database")
    assert stamp.check(str(sync / "pocketarch.db"))["result"] == "mismatch"
    assert json.dumps(stamp.check(str(sync / "pocketarch.db")))  # the verdict is JSON for plinius-software


@pytest.mark.parametrize("hour,battery,jobs", [("21", True, 6), ("05", True, 6), ("12", True, 8),
                                               ("21", False, 8), ("08", True, 8)])
def test_build_jobs(repo, fake_bin, tmp_path, hour, battery, jobs):
    # The battery test reads /sys/class/power_supply: a copy of the function with that path moved
    lib = (repo.tools / "lib.sh").read_text()
    assert "/sys/class/power_supply/BAT*" in lib
    ps = tmp_path / "power_supply"
    ps.mkdir()
    if battery:
        (ps / "BAT0").mkdir()
    (repo.tools / "lib.sh").write_text(lib.replace("/sys/class/power_supply/BAT*", f"{ps}/BAT*"))
    fake_bin.stub("nproc", "echo 8")
    fake_bin.stub("date", f'[[ $1 == +%H ]] && echo {hour}')
    assert ok(repo.lib("build_jobs")).stdout.strip() == str(jobs)
    fake_bin.stub("nproc", "echo 1")
    assert ok(repo.lib("build_jobs")).stdout.strip() == "1"


# --- publish.sh ---------------------------------------------------------------------------------

def package_checkout(repo, tmp_path):
    """A checkout with a package whose directory holds what makepkg and caches leave there; the
    scripts get the real git."""
    if not (repo.fake_bin.path / "git").exists():
        (repo.fake_bin.path / "git").symlink_to(shutil.which("git"))
    top = tmp_path / "checkout"
    d = top / "pkgbuilds" / "foo"
    (d / "mirror" / "objects").mkdir(parents=True)
    (d / "__pycache__").mkdir()
    (top / ".gitignore").write_text("*.tar.gz\n*.tflite\n__pycache__/\n/pkgbuilds/foo/mirror/\n")
    (d / "PKGBUILD").write_text(
        "pkgname=foo\npkgver=1\npkgrel=1\narch=(any)\n"
        "source=(foo.c model.tflite 'foo-1.tar.gz::https://example.org/foo/1.tar.gz' "
        "'mirror::git+https://example.org/foo.git')\n")
    for f in ("foo.c", "model.tflite", "foo-1.tar.gz", "foo-0.tar.gz", "mirror/objects/x",
              "__pycache__/a.pyc"):
        (d / f).write_text(f)
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    subprocess.run(["git", "-C", str(top), "add", "."], check=True)
    return d


def test_pkg_copy_excludes_leaves_out_what_git_ignores_but_local_sources(repo, tmp_path):
    d = package_checkout(repo, tmp_path)
    r = ok(repo.lib(f'pkg_copy_excludes "{d}"'))
    # The model is ignored but a local source, foo-1.tar.gz the file of a download, which makepkg
    # takes before it downloads; the older archive is no source any more, the git mirror lives in
    # the source cache
    assert sorted(r.stdout.split()) == ["./__pycache__", "./foo-0.tar.gz", "./mirror"]


def test_pkg_copy_excludes_outside_a_checkout(repo, tmp_path):
    d = tmp_path / "plain"
    d.mkdir()
    (d / "PKGBUILD").write_text("pkgname=foo\npkgver=1\npkgrel=1\n")
    (d / "foo-1.tar.gz").write_text("x")
    r = ok(repo.lib(f'pkg_copy_excludes "{d}"', GIT_CEILING_DIRECTORIES=str(tmp_path)))
    assert r.stdout == ""


def test_pkg_copy_excludes_with_a_tar_copy(repo, tmp_path):
    """As tools/build.sh copies: tar with the list, links followed."""
    d = package_checkout(repo, tmp_path)
    (d / "LICENSE").symlink_to("../../.gitignore")
    out = tmp_path / "copy"
    out.mkdir()
    ok(repo.lib(f'pkg_copy_excludes "{d}" > "{tmp_path}/ex"\n'
                f'tar -C "{d}" --anchored --no-wildcards --exclude-from="{tmp_path}/ex" -chf - . '
                f'| tar -C "{out}" -xf -'))
    assert sorted(p.name for p in out.iterdir()) == ["LICENSE", "PKGBUILD", "foo-1.tar.gz", "foo.c",
                                                     "model.tflite"]
    assert not (out / "LICENSE").is_symlink()


def test_tree_copy_excludes_for_rsync(repo, tmp_path):
    """As tools/remote-build.sh sends the tree: per package what pkg_copy_excludes leaves out,
    anchored at the tree; a directory git ignores as a whole goes whole."""
    d = package_checkout(repo, tmp_path)
    top = d.parent.parent
    (top / "pkgbuilds" / "bar").mkdir()
    (top / "pkgbuilds" / "bar" / "PKGBUILD").write_text("pkgname=bar\npkgver=1\npkgrel=1\n")
    (top / "pkgbuilds" / "old" / "src").mkdir(parents=True)
    (top / "pkgbuilds" / "old" / "src" / "x.o").write_text("x")
    with open(top / ".gitignore", "a") as f:
        f.write("/pkgbuilds/old/\n")
    r = ok(repo.lib(f'PKGBUILDS="{top}/pkgbuilds"\ntree_copy_excludes'))
    assert sorted(r.stdout.split()) == ["/pkgbuilds/foo/__pycache__", "/pkgbuilds/foo/foo-0.tar.gz",
                                        "/pkgbuilds/foo/mirror", "/pkgbuilds/old/"]
    # rsync with that list: the local source that git ignores goes along
    if shutil.which("rsync"):
        out = tmp_path / "remote"
        ok(repo.lib(f'PKGBUILDS="{top}/pkgbuilds"\ntree_copy_excludes > "{tmp_path}/ex"\n'
                    f'{shutil.which("rsync")} -a --exclude-from="{tmp_path}/ex" "{top}/" "{out}/"'))
        assert sorted(p.name for p in (out / "pkgbuilds" / "foo").iterdir()) == [
            "PKGBUILD", "foo-1.tar.gz", "foo.c", "model.tflite"]
        assert sorted(p.name for p in (out / "pkgbuilds").iterdir()) == ["bar", "foo"]


def test_tree_copy_excludes_outside_a_checkout(repo, tmp_path):
    (tmp_path / "plain" / "foo").mkdir(parents=True)
    (tmp_path / "plain" / "foo" / "foo-1.tar.gz").write_text("x")
    r = ok(repo.lib(f'PKGBUILDS="{tmp_path}/plain"\ntree_copy_excludes',
                    GIT_CEILING_DIRECTORIES=str(tmp_path)))
    assert r.stdout == ""


# overlay_mount: the kernel's overlay, fuse-overlayfs where the kernel allows none in a user
# namespace (older than 5.11, such as a phone's vendor kernel on an aarch64 build host)

def test_overlay_mount_takes_the_kernel_overlay(repo):
    repo.fake_bin.stub("mount")
    repo.fake_bin.stub("fuse-overlayfs")
    ok(repo.lib("overlay_mount /lo /up /wk /mg"))
    assert repo.fake_bin.calls("mount") == [
        ["-t", "overlay", "overlay", "-o", "userxattr,lowerdir=/lo,upperdir=/up,workdir=/wk", "/mg"]]
    assert repo.fake_bin.calls("fuse-overlayfs") == []


def test_overlay_mount_falls_back_to_fuse_overlayfs(repo):
    repo.fake_bin.stub("mount", "echo 'mount: /mg: permission denied.' >&2; exit 32")
    repo.fake_bin.stub("fuse-overlayfs")
    r = ok(repo.lib("overlay_mount /lo /up /wk /mg"))
    assert repo.fake_bin.calls("fuse-overlayfs") == [
        ["-o", "allow_other,lowerdir=/lo,upperdir=/up,workdir=/wk", "/mg"]]
    # the kernel's refusal is expected there and says nothing
    assert r.stderr == ""


def test_overlay_mount_stops_without_fuse_overlayfs(repo):
    repo.fake_bin.stub("mount", "echo 'mount: /mg: permission denied.' >&2; exit 32")
    fails(repo.lib("overlay_mount /lo /up /wk /mg; echo went on"),
          "the kernel allows no overlay here (mount: /mg: permission denied.) and fuse-overlayfs is missing")


def test_overlay_mount_failing_fuse_overlayfs_stops(repo):
    repo.fake_bin.stub("mount", "exit 32")
    repo.fake_bin.stub("fuse-overlayfs", "exit 1")
    r = fails(repo.lib("overlay_mount /lo /up /wk /mg\necho went on"))
    assert "went on" not in r.stdout


def test_ns_run_scripts_have_overlay_mount_and_die(repo, tmp_path):
    """The scripts of tools/build.sh and the others run in a bash of their own in the namespace."""
    # unshare as a pass-through: runs the command after --
    repo.fake_bin.stub("unshare", 'while [[ $1 != -- ]]; do shift; done; shift; exec "$@"')
    repo.fake_bin.stub("mount")
    ok(repo.lib(f"PKGCACHE={tmp_path}/cache\n"
                "ns_run 'overlay_mount \"$1\" /up /wk /mg; msg \"mounted $1\"' /lo"))
    assert repo.fake_bin.calls("mount")[0][-2:] == ["userxattr,lowerdir=/lo,upperdir=/up,workdir=/wk", "/mg"]
    r = fails(repo.lib(f"PKGCACHE={tmp_path}/cache\nns_run 'die \"stopped in $1\"; echo went on' here"),
              "Error: stopped in here")
    assert "went on" not in r.stdout


def test_every_chroot_overlay_goes_through_overlay_mount():
    """A mount of its own in one script would break that script on an older kernel."""
    scripts = [*TOOLS.glob("*.sh"), *(TOOLS.parent / "image").glob("*.sh")]
    own = [s.name for s in scripts if s.name != "lib.sh" and "mount -t overlay" in s.read_text()]
    assert own == []
    users = {s.name for s in scripts if "overlay_mount " in s.read_text()}
    assert {"build.sh", "devtree.sh", "candidate.sh", "mkimage.sh", "mkpreview.sh"} <= users


# repo_send_filter: what tools/remote-build.sh sends of the local repo

def local_repo_with_old_builds(repo):
    repo.local_repo({"foo": "2-1", "bar": "1:0.5-3"}, keyring_fpr=None)
    for f in ("foo-2-1-aarch64.pkg.tar.zst.sig", "foo-1-1-aarch64.pkg.tar.zst",
              "foo-1-1-aarch64.pkg.tar.zst.sig", "bar-1:0.5-2-aarch64.pkg.tar.zst", ".lock"):
        (repo.local / f).write_text("x")
    (repo.local / "plinius-local.db").symlink_to("plinius-local.db.tar.gz")


def test_repo_send_filter(repo):
    local_repo_with_old_builds(repo)
    r = ok(repo.lib(f'repo_send_filter "{repo.local}"'))
    lines = r.stdout.splitlines()
    assert lines[0] == "+ /plinius-local.*" and lines[-1] == "- *"
    assert sorted(lines[1:-1]) == ["+ /bar-1:0.5-3-aarch64.pkg.tar.zst", "+ /bar-1:0.5-3-aarch64.pkg.tar.zst.sig",
                                   "+ /foo-2-1-aarch64.pkg.tar.zst", "+ /foo-2-1-aarch64.pkg.tar.zst.sig"]


def test_repo_send_filter_without_a_database(repo):
    repo.local.mkdir(parents=True)
    r = ok(repo.lib(f'repo_send_filter "{repo.local}"'))
    assert r.stdout.splitlines() == ["+ /plinius-local.*", "- *"]


@pytest.mark.skipif(not shutil.which("rsync"), reason="rsync missing on the host")
def test_repo_send_filter_with_rsync(repo, tmp_path):
    """As tools/remote-build.sh sends: the newest builds go, older ones on the host go away."""
    local_repo_with_old_builds(repo)
    host = tmp_path / "host"
    host.mkdir()
    for f in ("foo-0-1-aarch64.pkg.tar.zst", "plinius-local.db.tar.gz"):
        (host / f).write_text("old")
    ok(repo.lib(f'repo_send_filter "{repo.local}" > "{tmp_path}/filter"\n'
                f'{shutil.which("rsync")} -a --delete --delete-excluded --filter=". {tmp_path}/filter" '
                f'"{repo.local}/" "{host}/"'))
    assert sorted(p.name for p in host.iterdir()) == [
        "bar-1:0.5-3-aarch64.pkg.tar.zst", "foo-2-1-aarch64.pkg.tar.zst", "foo-2-1-aarch64.pkg.tar.zst.sig",
        "plinius-local.db", "plinius-local.db.tar.gz"]
    assert (host / "plinius-local.db.tar.gz").read_bytes() == (repo.local / "plinius-local.db.tar.gz").read_bytes()


def foo_pkgbuild(repo, extra=""):
    d = repo.volla / "pkgbuilds" / "foo"
    d.mkdir(parents=True, exist_ok=True)
    (d / "PKGBUILD").write_text("pkgname=foo\npkgver=3\npkgrel=1\narch=(aarch64)\n" + extra)
    (d / "foo.install").write_text("post_install() { :; }\n")


RETURNS = """
last=${@: -1}
case $last in
builder@*) exit 0 ;;
*/remote-in.*) cp -a "$HOST/." "$last" ;;
esac
"""


class RemoteHost:
    """The build host's repo directory: whatever is put there comes back, as from an rsync that
    the host controls (the options that ask it for less do not bind it)."""

    def __init__(self, repo, tmp_path):
        self.repo, self.dir = repo, tmp_path / "hostrepo"
        self.dir.mkdir()
        repo.fake_bin.stub("rsync", RETURNS)
        # The names repo-add was given, one a line
        repo.fake_bin.stub("repo-add", f'printf "%s\\n" "${{@:3}}" >> "{tmp_path}/added"')
        self.added = tmp_path / "added"

    def package(self, name="foo", version="3-1", arch="aarch64", file=None, info=None, members=None):
        write_tar(self.dir / (file or f"{name}-{version}-{arch}.pkg.tar.xz"),
                  {".PKGINFO": info or f"pkgname = {name}\npkgbase = foo\npkgver = {version}\narch = {arch}\n",
                   **(members or {})})

    def run(self, *args):
        self.repo.local.mkdir(parents=True, exist_ok=True)
        return self.repo.run("remote-build.sh", *(args or ("foo",)), REMOTE="builder@host.example", HOST=self.dir)

    def taken(self):
        return [os.path.basename(p) for p in self.added.read_text().splitlines()] if self.added.exists() else []


@pytest.fixture
def host(repo, tmp_path):
    foo_pkgbuild(repo)
    return RemoteHost(repo, tmp_path)


def no_leftovers(repo):
    assert not list(repo.build.glob("remote-in.*"))


def test_remote_build_sends_only_what_the_database_names(repo, tmp_path):
    local_repo_with_old_builds(repo)
    foo_pkgbuild(repo)
    # the filter file is gone when the script ends: the rsync stand-in keeps a copy
    repo.fake_bin.stub("rsync", f'for a; do [[ $a != "--filter=. "* ]] || cp "${{a#--filter=. }}" "{tmp_path}/sent"; done')
    fails(repo.run("remote-build.sh", "foo", REMOTE="builder@host.example"),
          "foo-3-1-aarch64 is not there")  # the stand-in brings nothing back
    send = [c for c in repo.fake_bin.calls("rsync") if c[-1] == "builder@host.example:.build/build/repo/local/"]
    assert len(send) == 1
    assert "--delete-excluded" in send[0] and send[0][-2] == f"{repo.local}/"
    assert (tmp_path / "sent").read_text().splitlines() == ok(repo.lib(f'repo_send_filter "{repo.local}"')).stdout.splitlines()
    assert [c for c in repo.fake_bin.calls("ssh") if "tools/build.sh foo" in c[-1]]


@pytest.mark.skipif(not shutil.which("rsync"), reason="needs rsync")
def test_remote_build_from_a_worktree_keeps_the_host_s_build_directory(repo, tmp_path):
    """A git worktree has build/ as a link to the main tree's and .git as a file: the tree sent
    from there must neither replace the host's build directory (its chroot and repo) nor its .git."""
    repo.fake_bin.stub("rsync")
    ok(repo.run("remote-build.sh", "--init", REMOTE="builder@host.example"))
    tree = [c for c in repo.fake_bin.calls("rsync") if c[-1] == "builder@host.example:.build/"]
    assert len(tree) == 1
    # The same options with the real rsync, from a worktree to the host's directory
    args = [a for a in tree[0][:-2] if not a.startswith("--exclude-from=")]
    args = [a for i, a in enumerate(args) if a != "-e" and (i == 0 or args[i - 1] != "-e")]
    worktree, host = tmp_path / "worktree", tmp_path / "host"
    (worktree / "pkgbuilds" / "foo").mkdir(parents=True)
    (worktree / "pkgbuilds" / "foo" / "PKGBUILD").write_text("pkgname=foo\n")
    (worktree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/w\n")
    (tmp_path / "main-build").mkdir()
    (worktree / "build").symlink_to(tmp_path / "main-build")
    (host / "build" / "chroot").mkdir(parents=True)
    (host / "build" / "chroot" / "keep").write_text("x")
    (host / ".git").mkdir()
    (host / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (host / "gone.txt").write_text("old")
    subprocess.run([shutil.which("rsync"), *args, f"{worktree}/", f"{host}/"], check=True)
    assert (host / "build" / "chroot" / "keep").read_text() == "x"
    assert (host / ".git" / "HEAD").is_file()
    assert (host / "pkgbuilds" / "foo" / "PKGBUILD").is_file()
    # The rest of the tree follows the sender's
    assert not (host / "gone.txt").exists()


def test_remote_build_takes_only_the_packages_of_the_run(repo, host):
    """A host that returns another package, one of another version or architecture, odd names and
    links: only the one asked for reaches the local repo and its database."""
    local_repo_with_old_builds(repo)
    (repo.local / "pocketarch-base-1-1-any.pkg.tar.xz").write_text("ours")
    before = {p.name: p.read_bytes() for p in repo.local.iterdir() if p.is_file() and p.name != ".lock"}
    host.package()
    host.package("pocketarch-base", "1-1", "any")
    host.package("foo", "4-1")
    host.package("foo", "3-1", "any")
    host.package(file="foo-3-1-aarch64.pkg.tar.xz.pkg.tar.xz")
    host.package(file="x y.pkg.tar.xz")
    (host.dir / ".hidden").write_text("x")
    (host.dir / "sub").mkdir()
    r = fails(host.run(), "not taken")
    assert host.taken() == ["foo-3-1-aarch64.pkg.tar.xz"]
    after = {p.name: p.read_bytes() for p in repo.local.iterdir() if p.is_file() and p.name != ".lock"}
    assert set(after) - set(before) == {"foo-3-1-aarch64.pkg.tar.xz"}
    assert all(after[n] == before[n] for n in before)
    assert r.stderr.count("Refused, not a package of this run") == 7
    no_leftovers(repo)


def test_remote_build_asks_the_host_for_these_names_alone(repo, host):
    host.package()
    ok(host.run())
    back, = [c for c in repo.fake_bin.calls("rsync") if c[-2] == "builder@host.example:.build/build/repo/local/"]
    includes = sorted(a for a in back if a.startswith("--include="))
    assert includes == sorted(f"--include=/foo{d}-3-1-aarch64.pkg.tar.{e}" for d in ("", "-debug") for e in ("xz", "zst"))
    assert "--exclude=*" in back and "--no-links" in back
    assert not {"-a", "--update", "-l"} & set(back)


@pytest.mark.parametrize("case", ["link", "name", "version", "arch", "twice", "install", "second-info", "garbage"])
def test_remote_build_refuses_a_package_that_is_not_what_its_name_says(repo, host, tmp_path, case):
    base = "pkgname = foo\npkgver = 3-1\narch = aarch64\n"
    name = "foo-3-1-aarch64.pkg.tar.xz"
    if case == "link":
        host.package(file="../elsewhere.pkg.tar.xz")
        (host.dir / name).symlink_to(tmp_path / "elsewhere.pkg.tar.xz")
    elif case == "garbage":
        (host.dir / name).write_text("no archive")
    elif case == "install":
        host.package(members={".INSTALL": "post_install() { evil; }\n"})
    elif case == "second-info":
        host.package(members={"./.PKGINFO": base})
    else:
        host.package(info={"name": base.replace("= foo", "= pocketarch-base"), "version": base.replace("3-1", "9-1"),
                           "arch": base.replace("aarch64", "any"), "twice": base + "pkgname = glibc\n"}[case])
    fails(host.run(), "not taken")
    assert host.taken() == [] and not (repo.local / name).exists()


def test_remote_build_takes_split_debug_and_install(repo, host):
    foo_pkgbuild(repo, "pkgbase=foobase\npkgname=(foo foo-data)\nepoch=1\ninstall=foo.install\n"
                       "options=(debug)\n")
    script = (repo.volla / "pkgbuilds/foo/foo.install").read_text()
    for n in ("foo", "foo-data", "foobase-debug"):
        host.package(n, "1:3-1", members=None if n == "foobase-debug" else {".INSTALL": script})
    ok(host.run())
    assert sorted(host.taken()) == [f"{n}-1:3-1-aarch64.pkg.tar.xz" for n in ("foo", "foo-data", "foobase-debug")]


def test_remote_build_refuses_a_package_without_the_install_script_of_the_tree(repo, host):
    foo_pkgbuild(repo, "install=foo.install\n")
    host.package()
    r = fails(host.run(), "not taken")
    assert "the install script of the tree is missing" in r.stderr
    assert host.taken() == []


def test_remote_build_replaces_its_own_package_and_the_signature_of_the_old_one(repo, host):
    repo.local.mkdir(parents=True)
    name = "foo-3-1-aarch64.pkg.tar.xz"
    (repo.local / name).write_text("the build before")
    (repo.local / f"{name}.sig").write_text("of the build before")
    host.package()
    ok(host.run())
    assert (repo.local / name).read_bytes() == (host.dir / name).read_bytes()
    assert not (repo.local / f"{name}.sig").exists()
    # What comes back as it is here is no new package
    host.added.unlink()
    ok(host.run())
    assert host.taken() == []


def test_remote_build_keeps_what_was_built_here_meanwhile(repo, host):
    host.package()
    name = "foo-3-1-aarch64.pkg.tar.xz"
    repo.local.mkdir(parents=True)
    repo.fake_bin.stub("ssh", f'echo local > "{repo.local / name}"')
    r = ok(host.run())
    assert "was built here in the meantime" in r.stderr
    assert (repo.local / name).read_text() == "local\n" and host.taken() == []


def test_remote_build_failed_build_keeps_its_status_and_the_earlier_packages(repo, host):
    d = repo.volla / "pkgbuilds" / "bar"
    d.mkdir()
    (d / "PKGBUILD").write_text("pkgname=bar\npkgver=1\npkgrel=1\narch=(any)\n")
    host.package()
    repo.fake_bin.stub("ssh", '[[ $* != *tools/build.sh* ]] || exit 7')
    assert host.run("foo", "bar").returncode == 7
    assert host.taken() == ["foo-3-1-aarch64.pkg.tar.xz"]
    fails(host.run("../foo"), "no package")
    fails(host.run("nothere"), "no package pkgbuilds/nothere")
    foo_pkgbuild(repo, "arch=(x86_64)\n")
    fails(host.run(), "not made for aarch64")


def test_remote_build_shows_what_differs_from_the_published_package(repo, host):
    entry = {"FILENAME": "foo-2-1-aarch64.pkg.tar.xz", "NAME": "foo", "VERSION": "2-1"}
    repo.beta.mkdir(parents=True)
    write_db(repo.beta / "pocketarch.db.tar.gz", {"foo-2-1": entry})
    write_tar(repo.beta / entry["FILENAME"], {".PKGINFO": "pkgname = foo\npkgver = 2-1\narch = aarch64\n",
                                              "usr/bin/foo": "a"})
    host.package(members={"usr/bin/foo": "b", "etc/sudoers.d/foo": "ALL"},
                 info="pkgname = foo\npkgver = 3-1\narch = aarch64\nreplaces = glibc\n")
    r = ok(host.run())
    assert "foo-3-1-aarch64.pkg.tar.xz against foo-2-1-aarch64.pkg.tar.xz:" in r.stdout
    assert "+replaces = glibc" in r.stdout and "+./etc/sudoers.d/foo" in r.stdout
    assert "usr/bin/foo" not in r.stdout
    assert "the word of that host" in r.stderr


def test_package_changes(repo, tmp_path):
    def package(name, mode, script, extra=""):
        write_tar(tmp_path / name, {".PKGINFO": f"pkgname = foo\npkgver = {name}\n{extra}", ".INSTALL": script,
                                    "usr/bin/foo": "x"})
        with tarfile.open(tmp_path / name) as t:
            members = [(m, t.extractfile(m).read()) for m in t.getmembers() if m.isfile()]
        with tarfile.open(tmp_path / name, "w:gz") as t:
            for m, data in members:
                m.mode = mode if m.name == "usr/bin/foo" else m.mode
                t.addfile(m, io.BytesIO(data))
    package("1", 0o755, "a\n")
    package("2", 0o4755, "a\x1b[2Jb\n")
    package("3", 0o755, "a\n")
    r = ok(repo.run("package-changes.sh", tmp_path / "1", tmp_path / "2"))
    assert "mode=4755" in r.stdout and "\x1b" not in r.stdout and "+a^[[2Jb" in r.stdout
    assert "same dependencies, install script and list of files" in ok(
        repo.run("package-changes.sh", tmp_path / "1", tmp_path / "3")).stdout
    fails(repo.run("package-changes.sh", tmp_path / "1"), "usage")


def test_pkg_info_takes_a_path(repo, tmp_path):
    d = package_checkout(repo, tmp_path)
    r = ok(repo.lib(f'pkg_info "{d}"'))
    lines = r.stdout.splitlines()
    assert "name foo" in lines and "src model.tflite" in lines
    # Downloads by their file name, a VCS source not at all
    assert "dl foo-1.tar.gz" in lines and not [line for line in lines if "mirror" in line]
    (d / "PKGBUILD").write_text("pkgname=foo\npkgver=1\npkgrel=1\n"
                                "source=(https://example.org/foo/foo-2.tar.xz ftp://example.org/b.zip)\n")
    lines = ok(repo.lib(f'pkg_info "{d}"')).stdout.splitlines()
    assert [line for line in lines if line.startswith("dl ")] == ["dl foo-2.tar.xz", "dl b.zip"]
    (d / "PKGBUILD").write_text("exit 3\n")
    fails(repo.lib(f'pkg_info "{d}"'), "pkgbuilds/foo/PKGBUILD does not load")


def test_publish_usage(repo):
    fails(repo.run("publish.sh", "--beta"), "usage: tools/publish.sh [--stable] [--force] [--untested] [--no-android]")


def test_publish_needs_the_key(repo):
    (repo.gnupg / "secret").unlink()
    repo.local_repo({"foo": "1-1"})
    fails(repo.run("publish.sh"), "no signing key")
    assert not repo.pub.exists()


def test_publish_needs_a_local_repo(repo):
    fails(repo.run("publish.sh"), "local repo empty")


def test_publish_needs_the_keyring_package_with_this_key(repo):
    repo.local_repo({"foo": "1-1"}, keyring_fpr=None)
    fails(repo.run("publish.sh"), "pocketarch-keyring missing")
    repo.local_repo({"foo": "1-1"}, keyring_fpr="F" * 40)
    fails(repo.run("publish.sh"), "does not contain the key")
    assert not repo.pub.exists()


def test_publish_refuses_when_the_approval_does_not_match(repo):
    repo.local_repo({"foo": "1-1"})
    repo.freigabe(1)
    fails(repo.run("publish.sh"), "approval does not match")
    assert not repo.pub.exists()
    r = ok(repo.run("publish.sh", "--force"))
    assert "publishing anyway" in r.stderr
    assert (repo.beta / "pocketarch.db").exists()


def test_publish_asks_the_test_gate_about_beta(repo):
    repo.local_repo({"foo": "1-1"})
    ok(repo.run("publish.sh"))
    assert repo.gate_calls() == [f"check {repo.local / 'plinius-local.db.tar.gz'} {repo.beta}"]


def test_publish_refuses_what_has_not_passed_the_test_gate(repo):
    repo.local_repo({"foo": "1-1"})
    repo.gate(1)
    fails(repo.run("publish.sh"), "have not passed the test gate, or use --untested")
    assert not repo.pub.exists()
    fails(repo.run("publish.sh", "--stable"), "have not passed the test gate")
    assert not repo.pub.exists()
    # The approval is checked first: a mismatch there stops before the gate is asked
    repo.freigabe(1)
    (repo.tmp / "gate.log").unlink()
    fails(repo.run("publish.sh"), "approval does not match")
    assert repo.gate_calls() == []


def test_publish_untested_on_purpose(repo):
    repo.local_repo({"foo": "1-1"})
    repo.gate(1)
    r = ok(repo.run("publish.sh", "--untested"))
    assert "have not passed the test gate (--untested)" in r.stderr
    assert (repo.beta / "pocketarch.db").exists()
    # --force covers the approval only, not the gate
    fails(repo.run("publish.sh", "--force"), "have not passed the test gate")


def test_publish_to_beta(repo):
    repo.local_repo({"foo": "1-1", "bar": "2-1"})
    repo.beta.mkdir(parents=True)
    (repo.beta / "old-0-1-aarch64.pkg.tar.zst").write_text("old")
    (repo.beta / "old-0-1-aarch64.pkg.tar.zst.sig").write_text("old sig")
    r = ok(repo.run("publish.sh"))
    pkgs = ["bar-2-1-aarch64.pkg.tar.zst", "foo-1-1-aarch64.pkg.tar.zst",
            "pocketarch-keyring-1-1-any.pkg.tar.zst"]
    for p in pkgs:
        assert (repo.beta / p).read_bytes() == (repo.local / p).read_bytes()
        assert (repo.beta / (p + ".sig")).read_text() == sig(repo.beta / p)
    assert not (repo.beta / "old-0-1-aarch64.pkg.tar.zst").exists()
    assert not (repo.beta / "old-0-1-aarch64.pkg.tar.zst.sig").exists()
    for f in ("pocketarch.db.tar.gz", "pocketarch.files.tar.gz"):
        assert (repo.beta / (f + ".sig")).read_text() == sig(repo.beta / f)
    assert os.readlink(repo.beta / "pocketarch.db") == "pocketarch.db.tar.gz"
    assert os.readlink(repo.beta / "pocketarch.files.sig") == "pocketarch.files.tar.gz.sig"
    assert (repo.beta / "pocketarch.stamp").read_text().startswith("channel=beta\n")
    assert not [p for p in repo.beta.iterdir() if p.name.startswith(".db.") or p.name.endswith(".part")]
    assert sorted(os.path.basename(s) for s in repo.signed()) == sorted(
        [p + ".sig" for p in pkgs] + ["pocketarch.stamp.sig.part"])
    assert not repo.stable.exists()
    assert "Published to beta: 3 packages" in r.stderr
    # A second run signs no package again
    repo.fake_bin.path.joinpath("gpg.log").unlink()
    ok(repo.run("publish.sh"))
    assert [os.path.basename(s) for s in repo.signed()] == ["pocketarch.stamp.sig.part"]


def test_publish_resigns_a_changed_package(repo):
    repo.local_repo({"foo": "1-1"})
    ok(repo.run("publish.sh"))
    (repo.local / "foo-1-1-aarch64.pkg.tar.zst").write_bytes(b"rebuilt with the same version")
    repo.fake_bin.path.joinpath("gpg.log").unlink()
    ok(repo.run("publish.sh"))
    assert (repo.beta / "foo-1-1-aarch64.pkg.tar.zst").read_bytes() == b"rebuilt with the same version"
    assert (repo.beta / "foo-1-1-aarch64.pkg.tar.zst.sig").read_text() == \
        sig(repo.beta / "foo-1-1-aarch64.pkg.tar.zst")
    assert "foo-1-1-aarch64.pkg.tar.zst.sig" in [os.path.basename(s) for s in repo.signed()]


def test_publish_links_a_package_stable_already_has(repo):
    repo.local_repo({"foo": "1-1"})
    ok(repo.run("publish.sh", "--stable"))
    # beta and stable share the file; a fresh beta takes it from stable without signing
    shutil.rmtree(repo.beta)
    repo.fake_bin.path.joinpath("gpg.log").unlink()
    ok(repo.run("publish.sh"))
    p = "foo-1-1-aarch64.pkg.tar.zst"
    assert (repo.beta / p).samefile(repo.stable / p)
    assert (repo.beta / (p + ".sig")).samefile(repo.stable / (p + ".sig"))
    assert [os.path.basename(s) for s in repo.signed()] == ["pocketarch.stamp.sig.part"]


def test_publish_stable_releases_right_away(repo):
    repo.local_repo({"foo": "1-1"})
    r = ok(repo.run("publish.sh", "--stable"))
    assert "Released to stable: 2 packages" in r.stderr
    assert (repo.stable / "pocketarch.stamp").read_text().startswith("channel=stable\n")


# --- release.sh ---------------------------------------------------------------------------------

def published(repo, packages):
    repo.local_repo(packages)
    ok(repo.run("publish.sh"))


def test_release_usage(repo):
    fails(repo.run("release.sh", "--now"), "usage: tools/release.sh")


def test_release_needs_beta(repo):
    fails(repo.run("release.sh"), "nothing published to beta")


def test_release_takes_beta_over_to_stable(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("release.sh"))
    published(repo, {"foo": "2-1"})
    r = ok(repo.run("release.sh", "--dry-run"))
    assert "    foo: 1-1 → 2-1" in r.stderr
    assert (repo.stable / "foo-1-1-aarch64.pkg.tar.zst").exists()  # dry run changed nothing
    assert not (repo.stable / "foo-2-1-aarch64.pkg.tar.zst").exists()
    (repo.stable / "pocketarch.stamp").read_text()  # the stamp exists before the release
    r = ok(repo.run("release.sh"))
    p = "foo-2-1-aarch64.pkg.tar.zst"
    assert (repo.stable / p).samefile(repo.beta / p)
    assert (repo.stable / (p + ".sig")).samefile(repo.beta / (p + ".sig"))
    assert not (repo.stable / "foo-1-1-aarch64.pkg.tar.zst").exists()
    # The database is a copy, not a link: publish.sh rebuilds beta's next time
    db = repo.stable / "pocketarch.db.tar.gz"
    assert db.read_bytes() == (repo.beta / "pocketarch.db.tar.gz").read_bytes()
    assert not db.samefile(repo.beta / "pocketarch.db.tar.gz")
    assert os.readlink(repo.stable / "pocketarch.db") == "pocketarch.db.tar.gz"
    new_stamp = (repo.stable / "pocketarch.stamp").read_text()
    assert new_stamp.startswith("channel=stable\n")
    assert (repo.stable / "pocketarch.stamp.sig").read_text() == sig(repo.stable / "pocketarch.stamp")
    assert not [x for x in repo.stable.iterdir() if x.name.startswith(".")]
    r = ok(repo.run("release.sh", "--dry-run"))
    assert "(no changes)" in r.stderr


def test_release_first_time(repo):
    published(repo, {"foo": "1-1"})
    r = ok(repo.run("release.sh", "--dry-run"))
    assert "stable is new: 2 packages" in r.stderr
    assert not repo.stable.exists()


def test_release_refuses_unsigned_beta(repo):
    published(repo, {"foo": "1-1"})
    (repo.beta / "foo-1-1-aarch64.pkg.tar.zst.sig").write_text("broken")
    fails(repo.run("release.sh"), "foo-1-1-aarch64.pkg.tar.zst in beta without a valid signature")
    (repo.beta / "pocketarch.db.tar.gz.sig").unlink()
    fails(repo.run("release.sh"), "beta database without a valid signature")
    assert not repo.stable.exists()


def test_release_compares_with_the_server(repo, tmp_path):
    published(repo, {"foo": "1-1"})
    other = tmp_path / "other.db"
    other.write_bytes(b"what the server has")
    fails(repo.run("release.sh", REPO_URL="https://h/repo/", FAKE_REMOTE=other),
          "differs from")
    assert not repo.stable.exists()
    ok(repo.run("release.sh", REPO_URL="https://h/repo/", FAKE_REMOTE=repo.beta / "pocketarch.db.tar.gz"))
    curl = repo.fake_bin.calls("curl")[-1]
    assert curl[-1] == "https://h/repo/beta/aarch64/pocketarch.db.tar.gz"
    assert curl[curl.index("-A") + 1] == "Plinius Arch Linux"
    assert (repo.stable / "pocketarch.db").exists()


def test_release_needs_the_key_for_the_stamp(repo):
    published(repo, {"foo": "1-1"})
    (repo.gnupg / "secret").unlink()
    fails(repo.run("release.sh"), "no signing key")


# --- the repo's names: [pocketarch], before [plinius] ------------------------------------------

# A channel as tools/lib.sh repo_names leaves it: the files under the new name, the names pacman
# fetches as links to them, and the old names for the phones not renamed yet
NEW_LAYOUT = {
    "pocketarch.db.tar.gz": "file", "pocketarch.db.tar.gz.sig": "file", "pocketarch.files.tar.gz": "file",
    "pocketarch.files.tar.gz.sig": "file", "pocketarch.stamp": "file", "pocketarch.stamp.sig": "file",
    "pocketarch.db": "pocketarch.db.tar.gz", "pocketarch.db.sig": "pocketarch.db.tar.gz.sig",
    "pocketarch.files": "pocketarch.files.tar.gz", "pocketarch.files.sig": "pocketarch.files.tar.gz.sig",
    "plinius.db": "pocketarch.db.tar.gz", "plinius.db.sig": "pocketarch.db.tar.gz.sig",
    "plinius.files": "pocketarch.files.tar.gz", "plinius.files.sig": "pocketarch.files.tar.gz.sig",
    "plinius.stamp": "pocketarch.stamp", "plinius.stamp.sig": "pocketarch.stamp.sig"}


def names(out):
    """The repo's files and links in the channel out: {name: link target or "file"}."""
    return {p.name: os.readlink(p) if p.is_symlink() else "file" for p in out.iterdir()
            if p.name.startswith(("plinius.", "pocketarch."))}


def to_old_layout(out):
    """The channel out as publish.sh left it while the repo was [plinius]."""
    for p in out.iterdir():
        if p.is_symlink() and p.name.startswith(("plinius.", "pocketarch.")):
            p.unlink()
    for f in ("db.tar.gz", "db.tar.gz.sig", "files.tar.gz", "files.tar.gz.sig", "stamp", "stamp.sig"):
        (out / f"pocketarch.{f}").rename(out / f"plinius.{f}")
    for link in ("db", "db.sig", "files", "files.sig"):
        os.symlink(f"plinius.{link.replace('db', 'db.tar.gz').replace('files', 'files.tar.gz')}",
                   out / f"plinius.{link}")


def contents(out):
    return {n: (out / n).read_bytes() for n, kind in names(out).items() if kind == "file"}


def test_publish_to_beta_under_both_names(repo):
    published(repo, {"foo": "1-1"})
    assert names(repo.beta) == NEW_LAYOUT


def test_repo_names_converts_a_channel_of_the_old_layout(repo):
    published(repo, {"foo": "1-1"})
    before = contents(repo.beta)
    to_old_layout(repo.beta)
    assert names(repo.beta)["plinius.db"] == "plinius.db.tar.gz"
    for _ in range(2):  # a second run changes nothing
        ok(repo.lib(f'repo_names "{repo.beta}"'))
        assert names(repo.beta) == NEW_LAYOUT
        assert contents(repo.beta) == before


def test_repo_names_keeps_the_new_file_over_an_old_one(repo, tmp_path):
    out = channel_with_database(tmp_path)
    (out / "plinius.db.tar.gz").write_bytes(b"an old database")
    ok(repo.lib(f'repo_names "{out}"'))
    assert (out / "pocketarch.db.tar.gz").read_bytes() == b"the database"
    assert not (out / "plinius.db.tar.gz").exists()
    # Only what is there gets a link: no files database, no stamp yet
    assert names(out) == {"pocketarch.db.tar.gz": "file", "pocketarch.db.tar.gz.sig": "file",
                          "pocketarch.db": "pocketarch.db.tar.gz", "pocketarch.db.sig": "pocketarch.db.tar.gz.sig",
                          "plinius.db": "pocketarch.db.tar.gz", "plinius.db.sig": "pocketarch.db.tar.gz.sig"}


def test_repo_names_without_a_channel(repo, tmp_path):
    ok(repo.lib(f'repo_names "{tmp_path / "none"}"'))
    assert not (tmp_path / "none").exists()


def test_published_db(repo, tmp_path):
    assert ok(repo.lib(f'published_db "{tmp_path}"')).stdout == ""
    (tmp_path / "plinius.db.tar.gz").write_text("old")
    assert ok(repo.lib(f'published_db "{tmp_path}"')).stdout.strip() == f"{tmp_path}/plinius.db.tar.gz"
    (tmp_path / "pocketarch.db.tar.gz").write_text("new")
    assert ok(repo.lib(f'published_db "{tmp_path}"')).stdout.strip() == f"{tmp_path}/pocketarch.db.tar.gz"


def test_publish_converts_stable_of_the_old_layout(repo):
    # A phone renamed to [pocketarch] can switch to stable before the next release
    published(repo, {"foo": "1-1"})
    ok(repo.run("release.sh"))
    to_old_layout(repo.stable)
    stamp = (repo.stable / "plinius.stamp").read_bytes()
    published(repo, {"foo": "2-1"})
    assert names(repo.stable) == NEW_LAYOUT
    assert (repo.stable / "pocketarch.stamp").read_bytes() == stamp  # not signed anew
    assert (repo.stable / "foo-1-1-aarch64.pkg.tar.zst").exists()


def test_release_from_channels_of_the_old_layout(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("release.sh"))
    published(repo, {"foo": "2-1"})
    to_old_layout(repo.beta)
    to_old_layout(repo.stable)
    r = ok(repo.run("release.sh", "--dry-run"))
    assert "    foo: 1-1 → 2-1" in r.stderr
    # The dry run renamed nothing
    assert (repo.beta / "plinius.db.tar.gz").exists() and (repo.stable / "plinius.db.tar.gz").exists()
    ok(repo.run("release.sh"))
    assert names(repo.beta) == NEW_LAYOUT and names(repo.stable) == NEW_LAYOUT
    assert (repo.stable / "pocketarch.db.tar.gz").read_bytes() == (repo.beta / "pocketarch.db.tar.gz").read_bytes()
    assert (repo.stable / "pocketarch.stamp").read_text().startswith("channel=stable\n")


def test_release_compares_the_old_name_with_the_server(repo):
    # Until beta is published again, the server has its database under the old name only
    published(repo, {"foo": "1-1"})
    to_old_layout(repo.beta)
    ok(repo.run("release.sh", REPO_URL="https://h/repo", FAKE_REMOTE=repo.beta / "plinius.db.tar.gz"))
    assert repo.fake_bin.calls("curl")[-1][-1] == "https://h/repo/beta/aarch64/plinius.db.tar.gz"
    assert names(repo.stable) == NEW_LAYOUT


def test_upload_and_stamp_convert_a_channel_of_the_old_layout(repo):
    published(repo, {"foo": "1-1"})
    to_old_layout(repo.beta)
    ok(repo.run("upload-repo.sh", REPO_TARGET="u@h:/r"))
    assert names(repo.beta) == NEW_LAYOUT
    to_old_layout(repo.beta)
    ok(repo.run("stamp.sh"))
    assert names(repo.beta) == NEW_LAYOUT
    assert (repo.beta / "pocketarch.stamp").read_text().startswith("channel=beta\n")


def test_drop_aur(repo, tmp_path):
    conf = tmp_path / "pacman.conf"
    conf.write_text("[options]\nArchitecture = auto\n\n[core]\nInclude = /etc/pacman.d/mirrorlist\n\n"
                    "[aur]\nInclude = /etc/pacman.d/mirrorlist\n\n[extra]\nInclude = /etc/pacman.d/mirrorlist\n")
    ok(repo.lib(f'drop_aur "{conf}"'))
    assert conf.read_text() == ("[options]\nArchitecture = auto\n\n[core]\nInclude = /etc/pacman.d/mirrorlist\n\n"
                                "[extra]\nInclude = /etc/pacman.d/mirrorlist\n")
    # As the last section too, as ALARM's pacman.conf has it
    conf.write_text("[alarm]\nInclude = m\n\n[aur]\nInclude = m\n")
    ok(repo.lib(f'drop_aur "{conf}"'))
    assert conf.read_text() == "[alarm]\nInclude = m\n\n"


@pytest.mark.parametrize("status, name", [(0, "pocketarch"), (22, "plinius")])
def test_repo_db_name(repo, status, name):
    repo.fake_bin.stub("curl", f"exit {status}")
    assert ok(repo.lib('repo_db_name https://h/repo/beta/aarch64')).stdout.strip() == name
    call = repo.fake_bin.calls("curl")[-1]
    assert "-fsSI" in call  # only asks, downloads nothing
    assert call[-1] == "https://h/repo/beta/aarch64/pocketarch.db"
    assert call[call.index("-A") + 1] == "Plinius Arch Linux"


# --- upload-repo.sh -----------------------------------------------------------------------------

def test_upload_needs_a_target(repo):
    r = fails(repo.run("upload-repo.sh"))
    assert "REPO_TARGET" in r.stderr
    assert repo.fake_bin.calls("rsync") == []


def test_upload_both_channels_packages_first_database_last(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("release.sh"))
    ok(repo.run("upload-repo.sh", REPO_TARGET="u@h:/srv/repo", REPO_SSH_PORT="2222"))
    calls = repo.fake_bin.calls("rsync")
    assert len(calls) == 6
    for c in calls:
        assert c[:7] == ["-rltz", "--mkpath", "--no-owner", "--no-group", "--chmod=D755,F644",
                         "--partial-dir=.upload", "-e"]
        assert c[7] == "ssh -p 2222 -o BatchMode=yes"
    beta, stable = calls[:3], calls[3:]
    assert beta[0][8:] == ["--link-dest=../../aarch64", "--exclude=pocketarch.db*",
                           "--exclude=pocketarch.files*", "--exclude=pocketarch.stamp*",
                           "--exclude=plinius.db*", "--exclude=plinius.files*", "--exclude=plinius.stamp*",
                           "--exclude=android.json", f"{repo.beta}/", "u@h:/srv/repo/beta/aarch64/"]
    # Database, its signature and the stamp naming it switch over together (--delay-updates)
    assert beta[1][8:] == ["--delay-updates", f"{repo.beta}/", "u@h:/srv/repo/beta/aarch64/"]
    assert beta[2][8:] == ["--delete-after", f"{repo.beta}/", "u@h:/srv/repo/beta/aarch64/"]
    assert stable[0][8] == "--link-dest=../beta/aarch64"
    assert stable[0][-2:] == [f"{repo.stable}/", "u@h:/srv/repo/aarch64/"]
    assert stable[1][8:] == ["--delay-updates", f"{repo.stable}/", "u@h:/srv/repo/aarch64/"]
    assert stable[2][8] == "--delete-after"


def test_upload_skips_an_unpublished_channel(repo):
    published(repo, {"foo": "1-1"})
    r = ok(repo.run("upload-repo.sh", REPO_TARGET="u@h:/r"))
    assert "stable: nothing published" in r.stderr
    assert all(c[-1] == "u@h:/r/beta/aarch64/" for c in repo.fake_bin.calls("rsync"))
    assert repo.fake_bin.calls("rsync")[0][7] == "ssh -p 22 -o BatchMode=yes"


def test_upload_with_nothing_published_stops(repo):
    fails(repo.run("upload-repo.sh", REPO_TARGET="u@h:/r"), "nothing published")
    assert repo.fake_bin.calls("rsync") == []


# --- stamp.sh -----------------------------------------------------------------------------------

def test_stamp_renews_every_published_channel(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("release.sh"))
    for d in (repo.beta, repo.stable):
        (d / "pocketarch.stamp").write_text("channel=x\ntime=1\n")
    r = ok(repo.run("stamp.sh"))
    assert (repo.beta / "pocketarch.stamp").read_text().startswith("channel=beta\ntime=")
    assert (repo.stable / "pocketarch.stamp").read_text().startswith("channel=stable\ntime=")
    assert (repo.stable / "pocketarch.stamp.sig").read_text() == sig(repo.stable / "pocketarch.stamp")
    # Each stamp names the database of its own channel
    for d in (repo.beta, repo.stable):
        assert f"db_sha256={sha256(d / 'pocketarch.db.tar.gz')}\n" in (d / "pocketarch.stamp").read_text()
    assert "Next: tools/upload-repo.sh" in r.stderr


def test_stamp_only_where_something_is_published(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("stamp.sh"))
    assert not repo.stable.exists()


def test_stamp_needs_the_key_and_a_published_channel(repo):
    fails(repo.run("stamp.sh"), "nothing published")
    (repo.gnupg / "secret").unlink()
    fails(repo.run("stamp.sh"), "no signing key")


# --- candidate.sh: arguments and the result ------------------------------------------------------

def candidate_world(repo):
    (repo.build / "chroot/root/usr").mkdir(parents=True)
    repo.local_repo({"foo": "1.2-3"})
    (repo.local / "plinius-local.db").symlink_to("plinius-local.db.tar.gz")
    device_files(repo.volla, packages="# chip\ndevice-foo  # its own\n")
    (repo.volla / "image").mkdir()
    (repo.volla / "image/mkimage.sh").write_text("packages=(\n\tbase phosh\n\tmodemmanager\n)\n")
    (repo.volla / "pkgbuilds/pocketarch-apps").mkdir(parents=True)
    # snapshot and phosh-tour come as our -plinius packages, not from ALARM
    (repo.volla / "pkgbuilds/pocketarch-apps/recommended.list").write_text(
        "# apps\nsnapshot\nphosh-tour\nfirefox\n")
    # freigabe as a module (the file conflicts step imports it) and a fixed conflict report
    (repo.tools / "freigabe.py").write_text(f'''
import os
ROOT = {str(repo.volla)!r}
CACHE = os.path.join(ROOT, "build/cache")
REPOS = ("core",)
def fetch(repo, kind, max_age):
    pass
def our_packages():
    return {{"foo": (os.path.join(ROOT, "build/repo/local/foo-1.2-3-aarch64.pkg.tar.zst"), "aarch64", "foo")}}
''')
    (repo.tools / "check-conflicts.py").write_text(
        'print("foo-1.2-3-aarch64.pkg.tar.zst: usr/bin/x  <->  extra/x-1-1")\nprint("1 conflict(s)")\n')


def test_candidate_needs_the_chroot_and_the_local_repo(repo):
    fails(repo.run("candidate.sh"), "build chroot missing")
    (repo.build / "chroot/root/usr").mkdir(parents=True)
    fails(repo.run("candidate.sh"), "no local repo")


def test_candidate_result_new_findings_then_accepted(repo):
    candidate_world(repo)
    r = repo.run("candidate.sh")
    assert r.returncode == 1, r.stderr
    assert "NEW (fix, or accept" in r.stderr
    assert "conflict foo: usr/bin/x" in r.stderr  # without the version
    # The chroot steps ran in a namespace (stubbed here) with our packages and the image selection
    ns = [c for c in repo.fake_bin.calls("unshare") if "--fork" in c]
    assert len(ns) == 1
    args = ns[0][ns[0].index("ns_run") + 1:]
    assert args[0] == str(repo.build / "chroot/root") and args[2] == str(repo.local)
    # The repository key for fetched packages (trust_local_key)
    assert args[6] == str(repo.volla / "pkgbuilds/pocketarch-keyring")
    assert args[7:] == ["foo", "pocketarch-keyring", "--", "base", "phosh", "modemmanager", "device-foo",
                        "firefox"]
    report = sorted((repo.build / "candidate").glob("*-aarch64.txt"))[-1].read_text()
    assert "== 2. File conflicts" in report and "== Result" in report
    # Accepting makes the same findings known: the next run is green
    r = ok(repo.run("candidate.sh", "--accept"))
    assert (repo.tools / "candidate-known-aarch64.txt").read_text() == "conflict foo: usr/bin/x\n"
    r = ok(repo.run("candidate.sh"))
    assert "green: nothing new" in r.stderr


def test_candidate_leaves_out_the_packages_of_other_phones(repo):
    """A package only another phone gets (its devices/*/packages) conflicts with this phone's own
    device package: the check installs this phone's packages and those every phone gets."""
    candidate_world(repo)
    repo.local_repo({"foo": "1.2-3", "other-device": "1-1", "shared": "1-1"})
    (repo.volla / "devices/ansuz/packages").write_text("device-foo\nshared  # both phones\n")
    (repo.volla / "devices/other").mkdir()
    (repo.volla / "devices/other/packages").write_text("# the other phone\nother-device\nshared\n")
    repo.run("candidate.sh")
    ns = [c for c in repo.fake_bin.calls("unshare") if "--fork" in c]
    args = ns[0][ns[0].index("ns_run") + 1:]
    ours = args[6:args.index("--")]
    assert "other-device" not in ours
    assert {"foo", "shared"} <= set(ours)


def test_candidate_accept_without_a_run(repo):
    (repo.build / "chroot/root/usr").mkdir(parents=True)
    repo.local_repo({"foo": "1-1"})
    (repo.local / "plinius-local.db").symlink_to("plinius-local.db.tar.gz")
    fails(repo.run("candidate.sh", "--accept"), "no run to accept yet")


def test_in_chroot_gives_pacman_our_user_agent(repo):
    """pacman in the build chroots (build.sh, chroot-init.sh, mkimage.sh) says who asks: in_chroot
    clears the environment but passes HTTP_USER_AGENT, which libalpm sends as User-Agent."""
    # unshare and chroot without namespaces: the script runs here, chroot drops its root path
    repo.fake_bin.stub("unshare", 'while [[ $1 != -- ]]; do shift; done; shift; exec "$@"')
    repo.fake_bin.stub("mount")
    repo.fake_bin.stub("chroot", 'shift; exec "$@"')
    r = ok(repo.lib("ns_run 'in_chroot /r printenv HTTP_USER_AGENT HOME; in_chroot /r printenv SECRET || echo gone'",
                    SECRET="from the host"))
    assert r.stdout.splitlines() == ["Plinius Arch Linux", "/root", "gone"]


def trust_local_key(repo, tmp_path, files):
    """trust_local_key in ns_run on a chroot whose /repo holds files; chroot only logs, so nothing
    reaches the host's pacman-key. Returns the chroot and the commands run in it."""
    repo.fake_bin.stub("unshare", 'while [[ $1 != -- ]]; do shift; done; shift; exec "$@"')
    repo.fake_bin.stub("chroot")
    repo.fake_bin.stub("mount")
    root, keydir = tmp_path / "root", tmp_path / "keys"
    for d in (root / "repo", root / "tmp", keydir):
        d.mkdir(parents=True)
    for name in files:
        (root / "repo" / name).write_text(name)
    (keydir / "plinius.gpg").write_text("the repository key")
    (keydir / "plinius-trusted").write_text(f"# repository key\n{FPR}:4:\nnot-a-fingerprint:4:\n")
    ok(repo.lib(f"PKGCACHE={tmp_path}/cache\nns_run 'trust_local_key \"$1\" \"$2\"' {root} {keydir}"))
    calls = repo.fake_bin.calls("chroot")
    assert all(c[0] == str(root) for c in calls)
    return root, [c[c.index("PATH=/usr/local/sbin:/usr/local/bin:/usr/bin") + 1:] for c in calls]


def test_trust_local_key_takes_the_repository_key_for_fetched_packages(repo, tmp_path):
    """Packages of tools/repo-fetch.sh come into the local repo with their signatures, which
    pacman checks: the chroot's keyring takes the key of pocketarch-keyring, as a phone does."""
    root, calls = trust_local_key(repo, tmp_path, ["foo-1-1-aarch64.pkg.tar.zst",
                                                   "foo-1-1-aarch64.pkg.tar.zst.sig"])
    assert (root / "tmp/plinius.gpg").read_text() == "the repository key"
    assert calls == [["pacman-key", "--add", "/tmp/plinius.gpg"], ["pacman-key", "--lsign-key", FPR]]


def test_trust_local_key_gives_gpg_agent_a_socket_on_a_tmpfs(repo, tmp_path):
    """The keyring's home keeps the sockets of pacman-key --init: through fuse-overlayfs (an
    aarch64 host's kernel 4.19) gpg-agent could not replace them, "Address already in use", and
    --lsign-key found no secret key. gpg takes /run/user/0, on a tmpfs of its own, when it exists."""
    root, _ = trust_local_key(repo, tmp_path, ["foo-1-1-aarch64.pkg.tar.zst.sig"])
    assert repo.fake_bin.calls("mount") == [["-t", "tmpfs", "-o", "mode=0755", "tmpfs", str(root / "run/user")]]
    # owned by root and only for it, or gpg does not use it
    assert (root / "run/user/0").is_dir() and (root / "run/user/0").stat().st_mode & 0o777 == 0o700


def test_trust_local_key_leaves_a_repo_without_signatures_alone(repo, tmp_path):
    """Packages built here carry no signature: nothing to check, and no gpg run under qemu."""
    root, calls = trust_local_key(repo, tmp_path, ["foo-1-1-aarch64.pkg.tar.zst"])
    assert calls == []
    assert not (root / "tmp/plinius.gpg").exists()
    assert repo.fake_bin.calls("mount") == [] and not (root / "run").exists()


def test_every_chroot_with_the_local_repo_trusts_the_repository_key():
    """build.sh, devtree.sh, candidate.sh and the image builders install from [plinius-local],
    which may hold fetched, signed packages: each takes the repository key for them."""
    scripts = [*TOOLS.glob("*.sh"), *(TOOLS.parent / "image").glob("*.sh")]
    local = {s.name: s.read_text() for s in scripts if "Server = file:\\/\\/\\/repo" in s.read_text()}
    assert set(local) == {"build.sh", "devtree.sh", "candidate.sh", "mkimage.sh", "mkpreview.sh"}
    assert [name for name, text in local.items() if "trust_local_key " not in text] == []



# --- The Android image: publish-android.sh, the stamp, release.sh ----------------------------------

# dump.erofs as a stand-in: the build.prop files of a system image of FAKE_PROPS_* (unset: none)
DUMP_EROFS = r"""
for a in "$@"; do
	case $a in
	--path=/system/build.prop) printf '%b' "${FAKE_PROPS_SYSTEM-}" ;;
	--path=/system/product/etc/build.prop) printf '%b' "${FAKE_PROPS_PRODUCT-}" ;;
	--path=*) exit 1 ;;
	esac
done
"""
PROPS = {"FAKE_PROPS_SYSTEM": r"ro.build.version.release=16\nro.build.version.security_patch=2026-11-01\n"
                              r"ro.build.date.utc=1795881501\n"
                              r"ro.system.product.cpu.abilist=arm64-v8a,armeabi-v7a,armeabi\n"
                              r"ro.system.product.cpu.abilist32=armeabi-v7a,armeabi\n",
         "FAKE_PROPS_PRODUCT": r"ro.lineage.version=23.2-20261128-UNOFFICIAL-waydroid_arm64\n"}


# The build with 64-bit programs alone, ten minutes later
PROPS_ONLY = dict(PROPS, FAKE_PROPS_SYSTEM=r"ro.build.version.release=16\nro.build.version.security_patch=2026-11-01\n"
                                           r"ro.build.date.utc=1795882101\n"
                                           r"ro.system.product.cpu.abilist=arm64-v8a\n"
                                           r"ro.system.product.cpu.abilist32=\n")


def android_images(repo, system=b"the system image", vendor=b"the vendor image"):
    images = repo.tmp / "images"
    images.mkdir(exist_ok=True)
    (images / "system.img").write_bytes(system)
    (images / "vendor.img").write_bytes(vendor)
    repo.fake_bin.stub("dump.erofs", DUMP_EROFS)
    return images


def stamp_fields(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def test_publish_android_to_beta(repo):
    published(repo, {"foo": "1-1"})
    images = android_images(repo)
    r = ok(repo.run("publish-android.sh", str(images), **PROPS))
    assert "Android 16 (LineageOS 23.2, security update 2026-11-01) published to beta as 23.2-20261128.1558" in r.stderr
    manifest = json.loads((repo.beta / "android.json").read_text())
    assert {k: manifest[k] for k in ("format", "version", "lineage", "android", "security_patch", "built")} == {
        "format": 1, "version": "23.2-20261128.1558", "lineage": "23.2", "android": "16",
        "security_patch": "2026-11-01", "built": 1795881501}
    for name in ("system", "vendor"):
        image = manifest["images"][name]
        f = repo.beta / image["file"]
        assert image["file"] == f"android/{name}-23.2-20261128.1558.img.zst"
        assert image["size"] == f.stat().st_size and image["sha256"] == sha256(f)
        raw = (images / f"{name}.img").read_bytes()
        assert subprocess.run(["zstd", "-dc", "--long=27", str(f)], capture_output=True).stdout == raw
        assert image["image_size"] == len(raw) and image["image_sha256"] == hashlib.sha256(raw).hexdigest()
    # The stamp of beta names the description, signed anew; nothing left behind
    fields = stamp_fields(repo.beta / "pocketarch.stamp")
    assert fields["android"] == "android.json" and fields["android_sha256"] == sha256(repo.beta / "android.json")
    assert (repo.beta / "pocketarch.stamp.sig").read_text() == sig(repo.beta / "pocketarch.stamp")
    assert not list(repo.build.glob("android-publish.*"))
    assert not [x for x in repo.beta.iterdir() if x.name.startswith(".")]


def test_publish_android_from_the_build_archive_replaces_the_old_image(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("publish-android.sh", str(android_images(repo)), **PROPS))
    images = android_images(repo, system=b"a newer system")
    archive = repo.tmp / "a16-images.tar.zst"
    subprocess.run(["tar", "-I", "zstd", "-cf", str(archive), "-C", str(images), "system.img", "vendor.img"], check=True)
    newer = dict(PROPS, FAKE_PROPS_SYSTEM=PROPS["FAKE_PROPS_SYSTEM"].replace("1795881501", "1796486301"))
    ok(repo.run("publish-android.sh", str(archive), **newer))
    assert sorted(f.name for f in (repo.beta / "android").iterdir()) == [
        "system-23.2-20261205.1558.img.zst", "vendor-23.2-20261205.1558.img.zst"]
    # publish.sh keeps the description named in the stamp
    published(repo, {"foo": "2-1"})
    assert stamp_fields(repo.beta / "pocketarch.stamp")["android_sha256"] == sha256(repo.beta / "android.json")


@pytest.mark.parametrize("change, error", [
    ({"FAKE_PROPS_PRODUCT": ""}, "no LineageOS version in the system image"),
    ({"FAKE_PROPS_SYSTEM": r"ro.build.version.security_patch=2026-11-01\nro.build.date.utc=1795881501\n"},
     "no Android version in the system image"),
    ({"FAKE_PROPS_SYSTEM": r"ro.build.version.release=16\nro.build.date.utc=1795881501\n"},
     "no security update in the system image"),
    ({"FAKE_PROPS_SYSTEM": r"ro.build.version.release=16\nro.build.version.security_patch=2026-11-01\n"},
     "no build time in the system image"),
    ({"FAKE_PROPS_SYSTEM": PROPS["FAKE_PROPS_SYSTEM"].replace("arm64-v8a,", "")},
     "no arm64 image: its programs are for 'armeabi-v7a,armeabi'"),
])
def test_publish_android_needs_the_versions_of_the_image(repo, change, error):
    published(repo, {"foo": "1-1"})
    fails(repo.run("publish-android.sh", str(android_images(repo)), **dict(PROPS, **change)), error)
    assert not (repo.beta / "android.json").exists()


def test_publish_android_needs_beta_the_key_and_both_images(repo):
    fails(repo.run("publish-android.sh"), "usage: tools/publish-android.sh IMAGES")
    images = android_images(repo)
    fails(repo.run("publish-android.sh", str(images), **PROPS), "nothing published to beta")
    published(repo, {"foo": "1-1"})
    (images / "vendor.img").unlink()
    fails(repo.run("publish-android.sh", str(images), **PROPS), "no vendor.img in")
    (repo.gnupg / "secret").unlink()
    fails(repo.run("publish-android.sh", str(images), **PROPS), "no signing key")


def android_files(channel):
    return sorted(f.name for f in (channel / "android").iterdir())


def test_publish_android_keeps_the_64_bit_build_beside_the_other(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("publish-android.sh", str(android_images(repo)), **PROPS))
    first = json.loads((repo.beta / "android.json").read_text())
    r = ok(repo.run("publish-android.sh", str(android_images(repo, b"system 64", b"vendor 64")), **PROPS_ONLY))
    assert "64-bit programs alone" in r.stderr
    both = json.loads((repo.beta / "android.json").read_text())
    # What every phone read before is as it was; the new build is an entry of its own
    only = both.pop("arm64_only")
    assert both == first
    assert only["version"] == "23.2-20261128.1608" and only["android"] == "16"
    assert only["images"]["system"]["file"] == "android/system-arm64_only-23.2-20261128.1608.img.zst"
    assert only["images"]["vendor"]["image_sha256"] == hashlib.sha256(b"vendor 64").hexdigest()
    old = ["system-23.2-20261128.1558.img.zst", "vendor-23.2-20261128.1558.img.zst"]
    new = ["system-arm64_only-23.2-20261128.1608.img.zst", "vendor-arm64_only-23.2-20261128.1608.img.zst"]
    assert android_files(repo.beta) == sorted(old + new)
    assert stamp_fields(repo.beta / "pocketarch.stamp")["android_sha256"] == sha256(repo.beta / "android.json")
    # A newer build of the first kind leaves the 64-bit one alone, and only its own old files go
    newer = dict(PROPS, FAKE_PROPS_SYSTEM=PROPS["FAKE_PROPS_SYSTEM"].replace("1795881501", "1795967901"))
    ok(repo.run("publish-android.sh", str(android_images(repo, system=b"newer")), **newer))
    assert json.loads((repo.beta / "android.json").read_text())["arm64_only"] == only
    newest = [f.replace("20261128", "20261129") for f in old]
    assert android_files(repo.beta) == sorted(newest + new)
    # Both reach stable
    ok(repo.run("release.sh"))
    assert android_files(repo.stable) == sorted(newest + new)


def test_publish_android_64_bit_build_needs_the_other_first(repo):
    published(repo, {"foo": "1-1"})
    fails(repo.run("publish-android.sh", str(android_images(repo)), **PROPS_ONLY),
          "publish the one with 32-bit programs first")
    assert not (repo.beta / "android.json").exists()


def test_release_takes_the_android_image_over_to_stable(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("publish-android.sh", str(android_images(repo)), **PROPS))
    ok(repo.run("release.sh"))
    manifest = json.loads((repo.stable / "android.json").read_text())
    for image in manifest["images"].values():
        assert (repo.stable / image["file"]).samefile(repo.beta / image["file"])
    assert (repo.stable / "android.json").read_bytes() == (repo.beta / "android.json").read_bytes()
    assert stamp_fields(repo.stable / "pocketarch.stamp")["android_sha256"] == sha256(repo.stable / "android.json")
    # A newer image in beta replaces the old one in stable at the next release
    newer = dict(PROPS, FAKE_PROPS_SYSTEM=PROPS["FAKE_PROPS_SYSTEM"].replace("1795881501", "1796486301"))
    ok(repo.run("publish-android.sh", str(android_images(repo, system=b"newer")), **newer))
    ok(repo.run("release.sh"))
    assert sorted(f.name for f in (repo.stable / "android").iterdir()) == [
        "system-23.2-20261205.1558.img.zst", "vendor-23.2-20261205.1558.img.zst"]
    assert not [x for x in repo.stable.iterdir() if x.name.startswith(".")]
    # Without one in beta, stable has none either
    (repo.beta / "android.json").unlink()
    ok(repo.run("release.sh"))
    assert not (repo.stable / "android.json").exists()
    assert "android" not in stamp_fields(repo.stable / "pocketarch.stamp")
    assert list((repo.stable / "android").iterdir()) == []


def test_android_image_missing(repo, tmp_path):
    out = tmp_path / "channel"
    out.mkdir()
    db = tmp_path / "pocketarch.db.tar.gz"
    entries = {"waydroid-plinius-1.6.3-26": {"FILENAME": "waydroid-plinius-1.6.3-26-any.pkg.tar.zst",
                                             "NAME": "pocketarch-waydroid", "VERSION": "1.6.3-26"}}
    write_db(db, entries)
    ok(repo.lib(f'android_image_missing "{db}" "{out}"'))
    # Also where the database is larger than a pipe and the match comes first
    write_db(db, entries | {f"filler-{i}-1-1": {"FILENAME": f"filler-{i}-1-1-any.pkg.tar.zst", "NAME": f"z-filler-{i}",
                                                "VERSION": "1-1" + "0" * 60} for i in range(3000)})
    ok(repo.lib(f'set -o pipefail; android_image_missing "{db}" "{out}"'))
    (out / "android.json").write_text("{}\n")
    assert repo.lib(f'android_image_missing "{db}" "{out}"').returncode == 1
    (out / "android.json").unlink()
    # Only pocketarch-waydroid itself asks for the image, not a package named alike
    write_db(db, {"waydroid-plinius-extra-1-1": {"FILENAME": "waydroid-plinius-extra-1-1-any.pkg.tar.zst",
                                                 "NAME": "waydroid-plinius-extra", "VERSION": "1-1"}})
    assert repo.lib(f'android_image_missing "{db}" "{out}"').returncode == 1


def test_publish_stops_waydroid_without_an_android_image(repo):
    repo.local_repo({"foo": "1-1", "pocketarch-waydroid": "1.6.3-26"})
    fails(repo.run("publish.sh"), "pocketarch-waydroid goes to beta, but beta has no Android image")
    assert not repo.beta.exists()  # stopped before anything changed
    fails(repo.run("publish.sh", "--stable"), "run tools/publish-android.sh IMAGES first")
    # The very first state of a channel: publish-android.sh needs beta's database
    r = ok(repo.run("publish.sh", "--no-android"))
    assert "without an Android image in beta (--no-android)" in r.stderr
    ok(repo.run("publish-android.sh", str(android_images(repo)), **PROPS))
    r = ok(repo.run("publish.sh"))
    assert "--no-android" not in r.stderr


def test_release_stops_waydroid_without_an_android_image(repo):
    repo.local_repo({"foo": "1-1", "pocketarch-waydroid": "1.6.3-26"})
    ok(repo.run("publish.sh", "--no-android"))
    fails(repo.run("release.sh"), "pocketarch-waydroid goes to stable, but beta has no Android image")
    fails(repo.run("release.sh", "--dry-run"), "run tools/publish-android.sh IMAGES first")
    assert not repo.stable.exists()
    fails(repo.run("release.sh", "--later"), "usage: tools/release.sh [--dry-run] [--no-android]")
    r = ok(repo.run("release.sh", "--no-android"))
    assert "releasing pocketarch-waydroid without an Android image (--no-android)" in r.stderr
    assert not (repo.stable / "android.json").exists()
    # publish.sh --stable hands --no-android on to release.sh
    r = ok(repo.run("publish.sh", "--stable", "--no-android"))
    assert "releasing pocketarch-waydroid without an Android image (--no-android)" in r.stderr
    ok(repo.run("publish-android.sh", str(android_images(repo)), **PROPS))
    r = ok(repo.run("release.sh"))
    assert (repo.stable / "android.json").exists()

def test_release_refuses_an_android_file_outside_its_directory(repo):
    published(repo, {"foo": "1-1"})
    ok(repo.run("publish-android.sh", str(android_images(repo)), **PROPS))
    manifest = json.loads((repo.beta / "android.json").read_text())
    manifest["images"]["system"]["file"] = "../../etc/passwd"
    (repo.beta / "android.json").write_text(json.dumps(manifest))
    fails(repo.run("release.sh"), "android.json in beta names ../../etc/passwd")


def test_stamp_with_android_passes_the_device_check(repo, tmp_path, monkeypatch):
    # What write_stamp writes for android.json is what plinius-repo-stamp android reads
    out = channel_with_database(tmp_path)
    (out / "android.json").write_bytes(b'{"version": "23.2"}\n')
    ok(repo.lib(f'write_stamp stable "{out}" {FPR}'))
    stamp = load_script(PKG / "pocketarch-software" / "plinius-repo-stamp", "repo_stamp_android_for_tools")
    files = {n: (out / n).read_bytes() for n in ("pocketarch.stamp", "pocketarch.stamp.sig", "android.json")}
    monkeypatch.setattr(stamp, "own_server", lambda: ("https://plinius.example/repo/aarch64", "pocketarch"))
    monkeypatch.setattr(stamp, "signed", lambda data, signature: True)
    monkeypatch.setattr(stamp, "download", lambda server, name, size=4096: files[name][:size])
    monkeypatch.setattr(stamp, "SYSTEM_STATE", str(tmp_path / "state"))
    result = stamp.android(str(tmp_path / "got.json"))
    assert result["result"] == "ok"
    assert (tmp_path / "got.json").read_bytes() == files["android.json"]
