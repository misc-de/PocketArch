# tools/crypt-ramdisk.sh for a phone without a UT build (devices/DEVICE/firmware.sha256): the
# password prompt in front of the firmware's platform ramdisk, the files its device package names
# taken from the firmware's partition images, the vbmeta block of vendor_boot's AVB footer moved
# behind the larger image. Runs in a copied tree with small images of the real layout: the
# packages are tar archives, vendor and vendor_dlkm real EROFS images (mkfs.erofs).

import hashlib
import random
import shutil
import struct
import subprocess

import pytest

from boot_helpers import (PAGE, boot_image_namespace, init_boot, lz4_legacy, need, newc,
                          parse_newc, unlz4, ut_init_ramdisk, vendor_boot, write, zstd_pipe)
from conftest import PKG, TOOLS, REPO

MiB = 1 << 20
PLATFORM = lz4_legacy(newc([("lib/modules/modules.load", 0o100644, b"a.ko\n")]))
# Larger than a page packed: the prompt's vendor_boot is longer than the firmware's
PROGRAMS = zstd_pipe(random.Random(3).randbytes(6000))
INIT = lz4_legacy(newc([("plinius", 0o40755, b""), ("plinius/unlock", 0o100755, b"#!/bin/sh\n")]))
MODULE, CONFIG = b"\x7fELF touch module", b"touch configuration " * 20
FILES = (b"# the touch driver and its configuration\n"
         b"/android/vendor_dlkm/lib/modules/ts.ko pocketarch/modules/ts.ko\n\n"
         b"/vendor/firmware/ts-cfg.bin lib/firmware/ts-cfg.bin\n")
PREPARE = b"device_prepare() { :; }\n"
SALT = b"\x5a" * 32
BI = boot_image_namespace()


def page_up(n):
    return (n + PAGE - 1) // PAGE * PAGE


def vbmeta(image):
    """A vbmeta block with one hash descriptor of IMAGE (avb_vbmeta_image.h, big endian)."""
    digest = hashlib.sha256(SALT + image).digest()
    body = bytearray(116)
    struct.pack_into(">Q", body, 0, len(image))
    body[8:14] = b"sha256"
    struct.pack_into(">III", body, 40, len(b"vendor_boot"), len(SALT), len(digest))
    body += b"vendor_boot" + SALT + digest
    body += b"\0" * (-len(body) % 8)
    desc = struct.pack(">QQ", 2, len(body)) + bytes(body)
    aux = desc + b"\0" * (-len(desc) % 64)
    head = bytearray(256)
    head[:4] = b"AVB0"
    struct.pack_into(">QQ", head, 12, 64, len(aux))
    struct.pack_into(">QQ", head, 96, 0, len(desc))
    return bytes(head) + b"\0" * 64 + aux


def avb_partition(image, size):
    """IMAGE in a partition of SIZE bytes, its vbmeta block right behind it, the footer at the end."""
    block = vbmeta(image)
    voff = page_up(len(image))
    part = bytearray(size)
    part[:len(image)] = image
    part[voff:voff + len(block)] = block
    footer = b"AVBf" + struct.pack(">IIQQQ", 1, 0, len(image), voff, len(block))
    part[-64:] = footer.ljust(64, b"\0")
    return bytes(part)


def read_avb(part):
    """(image size of the footer, vbmeta offset, image size and digest of the hash descriptor)."""
    _, _, size, voff, vsize = struct.unpack_from(">IIQQQ", part, len(part) - 60)
    vb = part[voff:voff + vsize]
    assert vb[:4] == b"AVB0"
    p = 256 + 64
    assert struct.unpack_from(">Q", vb, p)[0] == 2
    name_len, salt_len, digest_len = struct.unpack_from(">III", vb, p + 56)
    q = p + 132 + name_len
    return size, voff, struct.unpack_from(">Q", vb, p + 16)[0], vb[q + salt_len:q + salt_len + digest_len]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def erofs(path, files):
    """An EROFS image at PATH holding FILES {path: bytes}."""
    root = path.with_suffix(".root")
    for name, data in files.items():
        write(root / name, data)
    subprocess.run(["mkfs.erofs", str(path), str(root)], check=True, capture_output=True)
    return path


def package(repo, name, root_files):
    """A package NAME-1-1-aarch64.pkg.tar.zst in REPO holding ROOT_FILES {path: bytes}."""
    root = repo / f"{name}.root"
    for p, data in root_files.items():
        write(root / p, data)
    out = repo / f"{name}-1-1-aarch64.pkg.tar.zst"
    subprocess.run(["bsdtar", "--zstd", "-cf", str(out), "-C", str(root), "usr"], check=True)
    shutil.rmtree(root)
    return out


@pytest.fixture
def tree(tmp_path):
    need("lz4", "zstd", "bsdtar", "cpio", "readelf", "mkfs.erofs", "dump.erofs")
    pytest.importorskip("PIL")
    root = tmp_path / "volla"
    for f in ("lib.sh", "crypt-ramdisk.sh"):
        write(root / "tools" / f, (TOOLS / f).read_bytes()).chmod(0o755)
    for f in ("pocketarch-crypt/boot-image", "plinius-kernel/plinius-kernel-avb"):
        write(root / "pkgbuilds" / f, (PKG / f).read_bytes()).chmod(0o755)
    shutil.copytree(REPO / "halium", root / "halium")
    phone = root / "devices/soon"
    write(phone / "device.conf", b'DEVICE_NAME="Phone Soon"\nDEVICE_SOC="Chip X"\n'
                                 b"DEVICE_HALIUM=16\nDEVICE_STATUS=planned\n")
    write(phone / "packages", b"# its own packages\nsoon-kernel\nsoon-device\n")
    src = tmp_path / "boot-files"
    image = vendor_boot([(PLATFORM, 1)], bootconfig=b"androidboot.hardware=qcom\n")
    write(src / "vendor_boot.img", avb_partition(image, 2 * MiB))
    write(src / "init_boot.img", init_boot(ut_init_ramdisk(), total=MiB))
    write(src / "boot.img", b"ANDROID!" + b"kernel" * 100)
    vendor = erofs(tmp_path / "vendor_a.img", {"firmware/ts-cfg.bin": CONFIG})
    dlkm = erofs(tmp_path / "vendor_dlkm_a.img", {"lib/modules/ts.ko": MODULE})
    write(phone / "firmware.sha256", f"# the firmware of the test\n{sha(vendor)}  vendor_a.img\n"
                                     f"{sha(dlkm)}  vendor_dlkm_a.img\n".encode())
    repo = tmp_path / "repo"
    package(repo, "plinius-crypt-ramdisk", {"usr/lib/plinius-crypt/ramdisk/programs.zst": PROGRAMS,
                                            "usr/lib/plinius-crypt/ramdisk/init.lz4": INIT})
    package(repo, "soon-kernel", {"usr/lib/modules/x": b"x"})
    package(repo, "soon-device", {"usr/lib/pocketarch-crypt/device/files": FILES,
                                  "usr/lib/pocketarch-crypt/device/prepare": PREPARE})
    return root, src, repo, vendor, dlkm


def run(tree, out, **env):
    root, src, repo, vendor, dlkm = tree
    settings = {"PATH": "/usr/bin:/bin", "HOME": str(root), "DEVICE": "soon", "PKGS": str(repo),
                "VENDOR_IMG": str(vendor), "VENDOR_DLKM_IMG": str(dlkm)}
    settings.update({k: str(v) for k, v in env.items()})
    return subprocess.run(["bash", str(root / "tools/crypt-ramdisk.sh"), str(src), str(out)],
                          capture_output=True, text=True, env=settings, timeout=120)


def test_prompt_in_front_of_the_firmwares_platform_ramdisk(tree, tmp_path):
    root, src, _, _, _ = tree
    out = tmp_path / "out"
    r = run(tree, out)
    assert r.returncode == 0, r.stderr
    assert "Device files from soon-device-1-1-aarch64.pkg.tar.zst" in r.stderr
    vb = (out / "vendor_boot.img").read_bytes()
    # The whole partition's content, as large as the firmware's
    assert len(vb) == len((src / "vendor_boot.img").read_bytes())
    size = struct.unpack_from("<I", vb, 24)[0]
    rd = vb[PAGE:PAGE + size]
    at = len(PROGRAMS) + (-len(PROGRAMS) % 4)
    assert rd.startswith(PROGRAMS) and rd[at:at + len(PLATFORM)] == PLATFORM
    files = {n: b for n, _, b in parse_newc(unlz4(rd[at + len(PLATFORM):]))}
    assert files["./pocketarch/modules/ts.ko"] == MODULE
    assert files["./lib/firmware/ts-cfg.bin"] == CONFIG
    assert files["./pocketarch/device"] == PREPARE
    assert "./lib/firmware/haptic_ram.bin" not in files
    # The vbmeta block behind the longer image, the hash descriptor names it
    end = BI["layout"](vb[:PAGE])["end"]
    footer_size, voff, desc_size, digest = read_avb(vb)
    assert footer_size == desc_size == end and voff == page_up(end)
    assert digest == hashlib.sha256(SALT + vb[:end]).digest()
    # init_boot: the start ramdisk as it was, the scripts with the unlock call and the parts behind
    ib = (out / "init_boot.img").read_bytes()
    ird = ib[PAGE:PAGE + struct.unpack_from("<I", ib, 12)[0]]
    start = ut_init_ramdisk()
    assert ird.startswith(start) and ird.endswith(INIT)
    behind = {n: b for n, _, b in parse_newc(unlz4(ird[len(start):-len(INIT)]))}
    assert "/plinius/unlock" in behind["./scripts/halium"].decode()
    # No boot entry on a card for such a phone; the parts are those the image keeps as confirmed
    assert not (out / "initrd.cpio.gz").exists()
    assert (out / "parts/programs.zst").read_bytes() == PROGRAMS
    assert (out / "parts/init.lz4").read_bytes() == INIT


def test_vendor_images_must_be_the_pinned_ones(tree, tmp_path):
    root, _, _, vendor, _ = tree
    other = erofs(tmp_path / "other.img", {"firmware/ts-cfg.bin": b"other"})
    r = run(tree, tmp_path / "out", VENDOR_IMG=other)
    assert r.returncode != 0
    assert "is not the vendor_a.img pinned in devices/soon/firmware.sha256" in r.stderr
    r = run(tree, tmp_path / "out", VENDOR_DLKM_IMG=tmp_path / "none.img")
    assert r.returncode != 0 and "vendor_a.img and vendor_dlkm_a.img are needed" in r.stderr


def test_a_phone_without_a_ut_build_needs_its_device_files(tree, tmp_path):
    _, _, repo, _, _ = tree
    (repo / "soon-device-1-1-aarch64.pkg.tar.zst").unlink()
    package(repo, "soon-device", {"usr/lib/udev/rules.d/x.rules": b"# no files for the prompt\n"})
    r = run(tree, tmp_path / "out")
    assert r.returncode != 0
    assert "no package of devices/soon/packages" in r.stderr
    assert "names the files the password prompt needs" in r.stderr


@pytest.mark.parametrize("line, message", [
    (b"/vendor/firmware/none.bin lib/firmware/none.bin\n", "/vendor/firmware/none.bin is not in vendor_a.img"),
    (b"/odm/firmware/x.bin lib/firmware/x.bin\n", "is on no partition image known here"),
    (b"/vendor/../etc/shadow lib/x\n", "not a file of the system and a path in the ramdisk"),
    (b"/vendor/firmware/ts-cfg.bin /lib/x\n", "not a file of the system and a path in the ramdisk"),
])
def test_device_files_that_cannot_be_taken(tree, tmp_path, line, message):
    _, _, repo, _, _ = tree
    (repo / "soon-device-1-1-aarch64.pkg.tar.zst").unlink()
    package(repo, "soon-device", {"usr/lib/pocketarch-crypt/device/files": line})
    r = run(tree, tmp_path / "out")
    assert r.returncode != 0 and message in r.stderr


def test_a_prompt_that_does_not_fit_into_the_firmwares_vendor_boot(tree, tmp_path):
    _, src, _, _, _ = tree
    # A partition only as large as the firmware's image and its block
    image = vendor_boot([(PLATFORM, 1)])
    write(src / "vendor_boot.img", avb_partition(image, page_up(len(image)) + PAGE))
    r = run(tree, tmp_path / "out")
    assert r.returncode != 0
    assert "image and vbmeta do not fit" in r.stderr
    assert "the prompt's vendor_boot does not fit into the firmware's" in r.stderr
