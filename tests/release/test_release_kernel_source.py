# The kernel source shared by plinius-kernel and ctwo-kernel: both PKGBUILDs take the same commit
# of github.com/misc-de/plinius-kernel (the same version on both phones), and tools/kernel-source.sh
# packs that commit next to every PKGBUILD built from the repository, the same bytes for the same
# commit.

import gzip
import re
import shutil
import subprocess

import pytest

from conftest import PKG, TOOLS

URL = "https://github.com/misc-de/plinius-kernel"
KERNELS = ("plinius-kernel", "ctwo-kernel")


def var(pkg, name):
    m = re.search(rf"^{name}=(\S+)$", (PKG / pkg / "PKGBUILD").read_text(), re.M)
    assert m, f"{pkg}: {name}"
    return m.group(1)


def sources(pkg):
    r = subprocess.run(["bash", "-c", '. ./PKGBUILD; printf "%s\\n" "${source[@]}"; echo --; '
                        'printf "%s\\n" "${sha256sums[@]}"'],
                       cwd=PKG / pkg, check=True, capture_output=True, text=True)
    src, sums = r.stdout.split("--\n")
    return src.split(), sums.split()


def test_both_kernels_build_from_one_source_commit():
    assert {var(p, "url").strip('"') for p in KERNELS} == {URL}
    assert len({var(p, "_kcommit") for p in KERNELS}) == 1
    assert len({var(p, "pkgver") for p in KERNELS}) == 1
    rev = var("plinius-kernel", "_kcommit")
    firsts = {sources(p)[0][0] for p in KERNELS}
    assert firsts == {f"plinius-kernel-{rev}.tar.gz::{URL}/archive/{rev}.tar.gz"}
    # The tarball is checked, with the same checksum for both
    sums = {sources(p)[1][0] for p in KERNELS}
    assert len(sums) == 1 and "SKIP" not in sums


def test_ctwo_kernel_carries_plinius_kernel_s_patches_first():
    # SysV IPC in task_struct's KMI padding and sign-file without ENGINE are in the source commit;
    # what comes on top of it is first the same for both phones, plinius-kernel's numbered patches
    # (test_release_kernel_patches.py checks them against the source and the KMI), then the
    # Ultra's own, numbered after them (test_release_ctwo_kernel_patches.py)
    def patches(pkg):
        src, sums = sources(pkg)
        return [(s, c) for s, c in zip(src, sums) if s.endswith(".patch")]
    ours, theirs = patches("ctwo-kernel"), patches("plinius-kernel")
    assert ours[:len(theirs)] == theirs
    own = [s for s, _ in ours[len(theirs):]]
    assert [int(s[:4]) for s in own] == list(range(len(theirs) + 1, len(ours) + 1))
    assert not any((PKG / "plinius-kernel" / s).exists() for s in own)
    assert sorted(p.name for p in (PKG / "ctwo-kernel").glob("*.patch")) == sorted(s for s, _ in ours)
    for name, _ in theirs:
        assert (PKG / "ctwo-kernel" / name).read_bytes() == (PKG / "plinius-kernel" / name).read_bytes()
    text = (PKG / "ctwo-kernel" / "PKGBUILD").read_text()
    assert 'patch -d "plinius-kernel-$_kcommit"' in text
    assert "googlesource" not in text and "_ktree" not in text


# --- tools/kernel-source.sh ---------------------------------------------------------------------

def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def volla(tmp_path):
    """A tree with the script, two kernel packages, one other package and a kernel repository."""
    top = tmp_path / "volla"
    (top / "tools").mkdir(parents=True)
    for f in ("kernel-source.sh", "lib.sh"):
        shutil.copy(TOOLS / f, top / "tools" / f)
    kernel = tmp_path / "kernel"
    kernel.mkdir()
    git(kernel, "init", "-q", "-b", "main")
    git(kernel, "config", "user.email", "test@example.org")
    git(kernel, "config", "user.name", "test")
    (kernel / "Makefile").write_text("VERSION = 6\n")
    git(kernel, "add", "-A")
    git(kernel, "commit", "-q", "-m", "kernel")
    rev = git(kernel, "rev-parse", "HEAD")
    for name, url in (("one-kernel", URL), ("two-kernel", URL), ("other", "https://example.org")):
        d = top / "pkgbuilds" / name
        d.mkdir(parents=True)
        (d / "PKGBUILD").write_text(f'pkgname={name}\n_kcommit={rev}\nurl="{url}"\n')
    return top, kernel, rev


def run(top, kernel, *args):
    return subprocess.run(["bash", str(top / "tools" / "kernel-source.sh"), *args],
                          capture_output=True, text=True,
                          env={**__import__("os").environ, "KERNEL_REPO": str(kernel)})


def test_packs_the_commit_for_every_package_of_the_repository(volla):
    top, kernel, rev = volla
    r = run(top, kernel)
    assert r.returncode == 0, r.stderr
    name = f"plinius-kernel-{rev}.tar.gz"
    one, two = (top / "pkgbuilds" / p / name for p in ("one-kernel", "two-kernel"))
    assert one.read_bytes() == two.read_bytes()
    assert not list((top / "pkgbuilds" / "other").glob("*.tar.gz"))
    # GitHub's layout, the same bytes as git archive | gzip -n
    archive = subprocess.run(["git", "-C", str(kernel), "archive", "--format=tar",
                              f"--prefix=plinius-kernel-{rev}/", rev], check=True,
                             capture_output=True).stdout
    assert gzip.decompress(one.read_bytes()) == archive
    assert not list(top.rglob("*.part"))
    # A second run leaves them
    before = one.stat().st_mtime_ns
    r = run(top, kernel)
    assert r.returncode == 0 and r.stderr.count("exists") == 2
    assert one.stat().st_mtime_ns == before


def test_packs_only_the_named_package(volla):
    top, kernel, rev = volla
    r = run(top, kernel, "two-kernel")
    assert r.returncode == 0, r.stderr
    assert (top / "pkgbuilds" / "two-kernel" / f"plinius-kernel-{rev}.tar.gz").is_file()
    assert not (top / "pkgbuilds" / "one-kernel" / f"plinius-kernel-{rev}.tar.gz").exists()


@pytest.mark.parametrize("args,setup,error", [
    (["other"], None, "other is not built from"),
    (["missing"], None, "no package missing"),
    ([], "commit", "not in"),
    ([], "nokcommit", "no _kcommit in pkgbuilds/one-kernel/PKGBUILD"),
    ([], "nourl", "no PKGBUILD with url="),
])
def test_refuses(volla, args, setup, error):
    top, kernel, rev = volla
    pkgs = top / "pkgbuilds"
    if setup == "commit":
        for p in ("one-kernel", "two-kernel"):
            (pkgs / p / "PKGBUILD").write_text(f'pkgname={p}\n_kcommit={"0" * 40}\nurl="{URL}"\n')
    elif setup == "nokcommit":
        (pkgs / "one-kernel" / "PKGBUILD").write_text(f'pkgname=one-kernel\nurl="{URL}"\n')
    elif setup == "nourl":
        for p in ("one-kernel", "two-kernel"):
            (pkgs / p / "PKGBUILD").write_text(f"pkgname={p}\n_kcommit={rev}\n")
    r = run(top, kernel, *args)
    assert r.returncode != 0 and error in r.stderr
