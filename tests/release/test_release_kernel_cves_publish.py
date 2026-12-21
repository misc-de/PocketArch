# tools/publish-kernel-cves.sh: the commit ids it uploads for a kernel release, which leave the
# CVEs fixed ahead of the kernel's version out of its list. They come from the kernel's merge
# history (KERNEL_GIT) and from the messages of the patches plinius-kernel applies on top of it
# in prepare(): "package" takes those from the PKGBUILD's sources, "manifest" from
# KERNEL_PATCHES.
#
# The script runs as a copy in tmp_path/volla/tools, so its pkgbuilds/ and build/ lie in tmp_path.
# ssh is a stub that keeps what each remote command reads; nothing reaches a server.

import shutil
import subprocess
import tarfile

import pytest

from conftest import TOOLS

HISTORY_UP = "a" * 40   # named by a backport in the kernel's history
PATCH_UP = "79a2d4678ba90bdba577dc3af88cc900d6dcd5ee"   # named by patch 0001
BODY_UP = "b" * 40      # only in 0001's diff, not in its message
STRAY_UP = "c" * 40     # a patch next to the PKGBUILD that its sources do not name
RELEASE = "6.1.193-plinius107"

SSH = r'''
n=$(ls "$SSH_OUT" | wc -l)
printf '%s\n' "$*" > "$SSH_OUT/$n.cmd"
cat > "$SSH_OUT/$n.in"
case $* in *journalctl*) echo " $KREL: 3 affected" ;; esac
'''

PATCH_0001 = f"""From 3763508eab262bdc548f9694d2844e373bfbf1d7 Mon Sep 17 00:00:00 2001
Subject: [PATCH] Bluetooth: hci_core: lookup hci_conn on RX path on protocol

[ Upstream commit {PATCH_UP} ]

Signed-off-by: someone
---
 net/bluetooth/hci_core.c | 2 +-
+/* Upstream commit {BODY_UP} */
"""

PATCH_0002 = """From 621cc41937ecbf4e9852e48d8b24ec9123c02030 Mon Sep 17 00:00:00 2001
Subject: [PATCH] Bluetooth: L2CAP: put the conn reference on every exit

Upstream did it in ab4eedb790ca as part of a rework; only its exits here.
---
 net/bluetooth/l2cap_core.c | 2 +-
"""


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def kernel(tmp_path, fake_bin):
    volla = tmp_path / "volla"
    (volla / "tools").mkdir(parents=True)
    for s in ("publish-kernel-cves.sh", "lib.sh", "kernel-files.py"):
        shutil.copy(TOOLS / s, volla / "tools" / s)

    kgit = tmp_path / "kernel-trial"
    kgit.mkdir()
    git(kgit, "init", "-q", "-b", "plinius-6.1")
    (kgit / "Makefile").write_text("VERSION = 6\nPATCHLEVEL = 1\nSUBLEVEL = 193\n")
    git(kgit, "add", "Makefile")
    git(kgit, "commit", "-q", "-m", f"fix\n\n[ Upstream commit {HISTORY_UP} ]")
    head = git(kgit, "rev-parse", "HEAD")

    kdir = volla / "pkgbuilds/plinius-kernel"
    kdir.mkdir(parents=True)
    (kdir / "PKGBUILD").write_text(f"""pkgname=plinius-kernel
# 0001: names the CVE fix; 0003-stray.patch is mentioned here only
_kcommit={head}
pkgver=6.1.193
pkgrel=107
source=("plinius-kernel-$_kcommit.tar.gz::$url/archive/$_kcommit.tar.gz"
        config
        0001-Bluetooth-hci_core-lookup.patch
        0002-Bluetooth-L2CAP-put.patch)
sha256sums=(SKIP)
""")
    (kdir / "0001-Bluetooth-hci_core-lookup.patch").write_text(PATCH_0001)
    (kdir / "0002-Bluetooth-L2CAP-put.patch").write_text(PATCH_0002)
    (kdir / "0003-stray.patch").write_text(f"Subject: x\n\n[ Upstream commit {STRAY_UP} ]\n---\n")
    (kdir / "not-taken.txt").write_text("d" * 40 + "\n")

    pkg = tmp_path / "plinius-kernel-6.1.193-107-aarch64.pkg.tar.xz"
    info = tmp_path / ".PKGINFO"
    info.write_text("pkgname = plinius-kernel\npkgver = 6.1.193-107\n")
    config = tmp_path / "config"
    config.write_text("CONFIG_BT=y\n")
    with tarfile.open(pkg, "w:xz") as t:
        t.add(info, ".PKGINFO")
        t.add(config, f"usr/lib/plinius/kernel/{RELEASE}/config")

    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "Makefile").write_text("VERSION = 6\nPATCHLEVEL = 1\nSUBLEVEL = 193\n")
    out = tmp_path / "ssh"
    out.mkdir()
    fake_bin.stub("ssh", SSH)
    env = fake_bin.env(KCVE_TARGET="root@server.example", KERNEL_GIT=kgit, KERNEL_TREE=tree,
                       SSH_OUT=out, KREL=RELEASE)
    env.pop("KERNEL_PATCHES", None)

    class K:
        pass
    k = K()
    k.volla, k.kdir, k.pkg, k.head, k.out, k.env, k.tree, k.config = (
        volla, kdir, pkg, head, out, env, tree, config)

    def run(*args, **extra):
        return subprocess.run([str(volla / "tools/publish-kernel-cves.sh"), *args],
                              env={**env, **{a: str(b) for a, b in extra.items()}},
                              capture_output=True, text=True)

    def uploaded(suffix):
        for cmd in sorted(out.glob("*.cmd"), key=lambda p: int(p.stem)):
            if f"manifests/{RELEASE}.{suffix}" in cmd.read_text():
                return cmd.with_suffix(".in").read_text().split()
        return None
    k.run, k.uploaded = run, uploaded
    return k


def test_package_takes_the_upstream_ids_of_the_pkgbuild_patches(kernel):
    r = kernel.run("package", kernel.pkg)
    assert r.returncode == 0, r.stderr
    commits = kernel.uploaded("commits")
    # The history: its commit and the id its backport names; the patch named by the sources
    assert {kernel.head, HISTORY_UP, PATCH_UP} == set(commits)
    # Sorted and once each
    assert commits == sorted(set(commits))
    # Neither what a diff contains nor a patch the PKGBUILD does not apply
    assert BODY_UP not in commits and STRAY_UP not in commits
    assert kernel.uploaded("missing") == ["d" * 40]
    assert f"{RELEASE}: 3 affected" in r.stdout + r.stderr


def test_package_without_patches_in_the_sources(kernel):
    pb = kernel.kdir / "PKGBUILD"
    pb.write_text(pb.read_text().replace("        0001-Bluetooth-hci_core-lookup.patch\n", "")
                  .replace("        0002-Bluetooth-L2CAP-put.patch)", "        )"))
    r = kernel.run("package", kernel.pkg)
    assert r.returncode == 0, r.stderr
    assert set(kernel.uploaded("commits")) == {kernel.head, HISTORY_UP}


def test_package_patches_can_be_left_out(kernel):
    # An empty KERNEL_PATCHES is kept: the history alone
    r = kernel.run("package", kernel.pkg, KERNEL_PATCHES="")
    assert r.returncode == 0, r.stderr
    assert set(kernel.uploaded("commits")) == {kernel.head, HISTORY_UP}


def test_manifest_takes_the_patches_it_is_given(kernel):
    r = kernel.run("manifest", RELEASE=RELEASE, CONFIG=kernel.config, KERNEL_REV="HEAD",
                   KERNEL_PATCHES=f"{kernel.kdir}/0003-stray.patch\n\n")
    assert r.returncode == 0, r.stderr
    assert set(kernel.uploaded("commits")) == {kernel.head, HISTORY_UP, STRAY_UP}
    # Without KERNEL_MISSING nothing about commits not taken
    assert kernel.uploaded("missing") is None


def test_a_missing_patch_stops_the_upload(kernel):
    r = kernel.run("package", kernel.pkg, KERNEL_PATCHES=f"{kernel.kdir}/0009-gone.patch")
    assert r.returncode != 0
    assert "no patch" in r.stderr
    assert kernel.uploaded("commits") is None


def test_package_prefers_the_history_to_a_snapshot_branch(kernel):
    # The source commit is a parentless snapshot of a history commit; a branch that points at
    # the snapshot itself must not stand in for the history, whose backports it would lose
    kgit = kernel.env["KERNEL_GIT"]
    git(kgit, "commit", "-q", "--allow-empty", "-m", "Merge 6.1.193\n\n[ Upstream commit " + "e" * 40 + " ]")
    merged = git(kgit, "rev-parse", "HEAD")
    # Newer than the history, so the branch log lists the snapshot first
    snapshot = subprocess.run(
        ["git", "-C", str(kgit), "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree",
         f"{merged}^{{tree}}", "-m", "snapshot"], check=True, capture_output=True, text=True,
        env={**kernel.env, "GIT_COMMITTER_DATE": "2099-01-01T00:00:00"}).stdout.strip()
    git(kgit, "branch", "plinius-snapshot", snapshot)
    pkgbuild = kernel.kdir / "PKGBUILD"
    pkgbuild.write_text(pkgbuild.read_text().replace(kernel.head, snapshot))
    r = kernel.run("package", kernel.pkg)
    assert r.returncode == 0, r.stderr
    ids = kernel.uploaded("commits")
    assert merged in ids and kernel.head in ids and "e" * 40 in ids and HISTORY_UP in ids
    assert snapshot not in ids


def ctwo_package(kernel, tmp_path, name="ctwo-kernel", release="6.1.193-ctwo1"):
    """A ctwo-kernel package of the same source: its own PKGBUILD, plinius-kernel's not-taken."""
    kdir = kernel.volla / "pkgbuilds/ctwo-kernel"
    kdir.mkdir(parents=True)
    (kdir / "PKGBUILD").write_text(f"""pkgname=ctwo-kernel
_kcommit={kernel.head}
pkgver=6.1.193
pkgrel=1
source=("plinius-kernel-$_kcommit.tar.gz::$url/archive/$_kcommit.tar.gz"
        ctwo.config)
sha256sums=(SKIP)
""")
    pkg = tmp_path / f"{name}-6.1.193-1-aarch64.pkg.tar.xz"
    info = tmp_path / "ctwo.PKGINFO"
    info.write_text(f"pkgname = {name}\npkgver = 6.1.193-1\n")
    with tarfile.open(pkg, "w:xz") as t:
        t.add(info, ".PKGINFO")
        t.add(kernel.config, f"usr/lib/plinius/kernel/{release}/config")
    return pkg


def test_package_of_a_kernel_with_the_same_source(kernel, tmp_path):
    pkg = ctwo_package(kernel, tmp_path)
    r = kernel.run("package", pkg, KREL="6.1.193-ctwo1")
    assert r.returncode == 0, r.stderr
    assert "6.1.193-ctwo1:" in r.stderr
    cmds = " ".join(c.read_text() for c in kernel.out.glob("*.cmd"))
    assert "manifests/6.1.193-ctwo1.commits" in cmds
    # Version and source commit from its own PKGBUILD (it has no patches: plinius-kernel's
    # 0001/0002 are not taken), not-taken.txt from the source's
    ups = [c for c in sorted(kernel.out.glob("*.cmd"), key=lambda p: int(p.stem))
           if "manifests/6.1.193-ctwo1.commits" in c.read_text()]
    assert set(ups[0].with_suffix(".in").read_text().split()) == {kernel.head, HISTORY_UP}
    missing = [c for c in kernel.out.glob("*.cmd") if "manifests/6.1.193-ctwo1.missing" in c.read_text()]
    assert missing[0].with_suffix(".in").read_text().split() == ["d" * 40]


@pytest.mark.parametrize("name,release,error", [
    ("other-kernel", "6.1.193-other1", "no pkgbuilds/other-kernel/PKGBUILD"),
    ("ctwo-kernel", "6.1.193", "no single kernel configuration (6.1.193)"),
])
def test_package_refuses(kernel, tmp_path, name, release, error):
    pkg = ctwo_package(kernel, tmp_path, name, release)
    r = kernel.run("package", pkg)
    assert r.returncode != 0 and error in r.stderr


def test_package_needs_a_file(kernel, tmp_path):
    r = kernel.run("package", tmp_path / "gone.pkg.tar.xz")
    assert r.returncode != 0 and "no kernel package at" in r.stderr
