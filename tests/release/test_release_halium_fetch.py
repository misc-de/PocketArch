# tools/halium-fetch.sh: the Android system of the container for a phone without an Ubuntu Touch
# build of its own, from the archive halium/N.conf pins. Runs in a copied tree; curl is a stub
# that hands over a prepared archive.

import hashlib
import io
import shutil
import subprocess
import tarfile

import pytest

from conftest import REPO, TOOLS

ROOTFS = b"android 16 system image\n" * 100
INITRD = b"halium start ramdisk\n" * 50


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive(rootfs=ROOTFS):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        info = tarfile.TarInfo("system/var/lib/lxc/android/android-rootfs.img")
        info.size = len(rootfs)
        tar.addfile(info, io.BytesIO(rootfs))
    return buf.getvalue()


@pytest.fixture
def tree(tmp_path, fake_bin):
    root = tmp_path / "tree"
    (root / "tools").mkdir(parents=True)
    for name in ("lib.sh", "halium-fetch.sh"):
        shutil.copy2(TOOLS / name, root / "tools" / name)
    shutil.copytree(REPO / "halium", root / "halium")
    phone = root / "devices" / "soon"
    phone.mkdir(parents=True)
    (phone / "device.conf").write_text('DEVICE_NAME="Phone Soon"\nDEVICE_SOC="Chip X"\n'
                                       "DEVICE_HALIUM=16\nDEVICE_STATUS=planned\n")
    shutil.copytree(REPO / "devices" / "ansuz", root / "devices" / "ansuz",
                    ignore=lambda d, names: [n for n in names if n != "device.conf"])
    served = tmp_path / "served.tar.xz"
    data = archive()
    served.write_bytes(data)
    (tmp_path / "initrd").write_bytes(INITRD)
    pin(root, data, ROOTFS)
    # curl -fL --retry 3 [-C -] -o DEST URL: the archive or the ramdisk, by the URL
    fake_bin.stub("curl", 'while [ $# -gt 1 ]; do [ "$1" = -o ] && dest=$2; shift; done; '
                  f'case $1 in *initrd*) cp "{tmp_path / "initrd"}" "$dest" ;; '
                  f'*) cp "{served}" "$dest" ;; esac')
    return root, served


def pin(root, data, rootfs, initrd=INITRD):
    conf = root / "halium" / "16.conf"
    text = conf.read_text()
    keys = ("HALIUM_IMAGE_SHA256=", "HALIUM_ROOTFS_SHA256=", "HALIUM_INITRD_SHA256=")
    lines = [l for l in text.splitlines() if not l.startswith(keys)]
    lines += [f"HALIUM_IMAGE_SHA256={sha(data)}", f"HALIUM_ROOTFS_SHA256={sha(rootfs)}",
              f"HALIUM_INITRD_SHA256={sha(initrd)}"]
    conf.write_text("\n".join(lines) + "\n")


def run(root, fake_bin, *args, device="soon", **env):
    return subprocess.run([str(root / "tools" / "halium-fetch.sh"), *args], capture_output=True,
                          text=True, env=fake_bin.env(DEVICE=device, **env))


def test_downloads_checks_and_takes_the_system_out(tree, fake_bin):
    root, _ = tree
    r = run(root, fake_bin)
    assert r.returncode == 0, r.stderr
    rootfs = root / "build" / "halium" / "16" / "android-rootfs.img"
    assert rootfs.read_bytes() == ROOTFS
    assert (root / "build" / "halium" / "16" / "initrd.img").read_bytes() == INITRD
    system, ramdisk = fake_bin.calls("curl")
    assert system[-1].startswith("https://ci.ubports.com/") and "-C" in system
    assert ramdisk[-1].startswith("https://github.com/halium/initramfs-tools-halium/releases/")
    downloads = list((root / "build" / "downloads").iterdir())
    assert [p.name for p in downloads] == [f"halium-16-{sha(archive())[:12]}.tar.xz"]
    # A second run finds it as pinned and downloads nothing
    r = run(root, fake_bin)
    assert r.returncode == 0 and r.stderr.count("Already there and as pinned") == 2
    assert len(fake_bin.calls("curl")) == 2


def test_an_archive_already_there_is_not_downloaded_again(tree, fake_bin):
    root, served = tree
    downloads = root / "build" / "downloads"
    downloads.mkdir(parents=True)
    shutil.copy(served, downloads / f"halium-16-{sha(served.read_bytes())[:12]}.tar.xz")
    r = run(root, fake_bin, str(root / "out"), KEEP_ARCHIVE="0")
    assert r.returncode == 0, r.stderr
    # Only the ramdisk is downloaded
    assert [c[-1].rsplit("/", 1)[-1] for c in fake_bin.calls("curl")] == ["initrd.img-touch-arm64"]
    assert (root / "out" / "android-rootfs.img").read_bytes() == ROOTFS
    # KEEP_ARCHIVE=0: the archive leaves
    assert list(downloads.iterdir()) == []


def test_a_download_that_differs_is_removed(tree, fake_bin):
    root, served = tree
    served.write_bytes(archive(b"something else\n"))
    r = run(root, fake_bin)
    assert r.returncode != 0 and "not the pinned archive" in r.stderr
    assert list((root / "build" / "downloads").iterdir()) == []
    assert not (root / "build" / "halium" / "16" / "android-rootfs.img").exists()


def test_a_system_in_the_archive_that_differs_is_refused(tree, fake_bin):
    root, served = tree
    data = archive(b"something else\n")
    served.write_bytes(data)
    pin(root, data, ROOTFS)
    r = run(root, fake_bin)
    assert r.returncode != 0 and "android-rootfs.img in the archive is not the pinned one" in r.stderr
    assert list((root / "build" / "halium" / "16").iterdir()) == []


def test_a_ramdisk_that_differs_is_refused(tree, fake_bin):
    root, served = tree
    pin(root, served.read_bytes(), ROOTFS, initrd=b"another ramdisk\n")
    r = run(root, fake_bin)
    assert r.returncode != 0 and "the start ramdisk is not the pinned one" in r.stderr
    assert not (root / "build" / "halium" / "16" / "initrd.img").exists()
    # The system already there: only the ramdisk is fetched again, and one already there checked
    pin(root, served.read_bytes(), ROOTFS)
    r = run(root, fake_bin)
    assert r.returncode == 0, r.stderr
    (root / "build" / "halium" / "16" / "initrd.img").write_bytes(b"changed\n")
    r = run(root, fake_bin)
    assert r.returncode != 0 and "is not the pinned start ramdisk" in r.stderr


def test_a_failed_ramdisk_download_says_so(tree, fake_bin):
    root, served = tree
    fake_bin.stub("curl", 'while [ $# -gt 1 ]; do [ "$1" = -o ] && dest=$2; shift; done; '
                  f'case $1 in *initrd*) exit 22 ;; *) cp "{served}" "$dest" ;; esac')
    r = run(root, fake_bin)
    assert r.returncode != 0 and "download failed: https://github.com/halium/" in r.stderr


def test_a_system_already_there_that_differs_stops(tree, fake_bin):
    root, _ = tree
    out = root / "build" / "halium" / "16"
    out.mkdir(parents=True)
    (out / "android-rootfs.img").write_bytes(b"old\n")
    r = run(root, fake_bin)
    assert r.returncode != 0 and "remove it to fetch it again" in r.stderr
    assert fake_bin.calls("curl") == []


def test_an_archive_without_the_system_is_refused(tree, fake_bin):
    root, served = tree
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        info = tarfile.TarInfo("partitions/x")
        tar.addfile(info, io.BytesIO(b""))
    served.write_bytes(buf.getvalue())
    pin(root, buf.getvalue(), ROOTFS)
    r = run(root, fake_bin)
    assert r.returncode != 0 and "no system/var/lib/lxc/android/android-rootfs.img" in r.stderr


def test_a_failed_download_says_so(tree, fake_bin):
    root, _ = tree
    fake_bin.stub("curl", "exit 22")
    r = run(root, fake_bin)
    assert r.returncode != 0 and "download failed" in r.stderr


def test_bad_pins_and_a_generation_without_an_image(tree, fake_bin):
    root, _ = tree
    r = run(root, fake_bin, device="ansuz")
    assert r.returncode != 0 and "names no Android image" in r.stderr and "ut-fetch.sh" in r.stderr
    conf = root / "halium" / "16.conf"
    conf.write_text(conf.read_text().replace("HALIUM_ROOTFS_SHA256=", "HALIUM_ROOTFS_SHA256=x"))
    r = run(root, fake_bin)
    assert r.returncode != 0 and "must be SHA-256 sums" in r.stderr


def test_the_pin_is_the_tested_build():
    conf = (REPO / "halium" / "16.conf").read_text()
    assert "/halium-16.0/164/artifact/halium_halium_arm64.tar.xz" in conf
    assert "HALIUM_IMAGE_SHA256=ff05dae59bb4571779375c4aad5500417204a9e2e36d605c654f2ce3d199c033" in conf
    assert "/releases/download/dynparts-lvm/initrd.img-touch-arm64" in conf
    assert "HALIUM_INITRD_SHA256=a3879f0c87acd4626c2a3673d20dd0e8c38005eb7bae7b370e3750bc3dde420a" in conf
