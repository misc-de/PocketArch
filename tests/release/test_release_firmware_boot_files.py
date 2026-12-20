# tools/firmware-boot-files.sh: the boot images of a phone that starts from its own firmware and
# Halium's start ramdisk (devices/DEVICE/firmware.sha256). Runs in a copied tree on small images
# of the real layout: a vendor_boot of header version 4 with an lz4 legacy ramdisk holding
# modules.load and modules.load.recovery, an init_boot of version 4, Halium's ramdisk as gzip.
#
# The result is read as the phone reads it: the bootloader puts the init_boot ramdisk right
# behind the vendor ramdisk, the kernel's lz4 legacy reader goes through both to their end, and
# the archives unpack one over the other. Halium's init then stands next to a modules.load that is
# the vendor's recovery list.

import gzip
import hashlib
import io
import re
import shutil
import struct
import subprocess

import pytest

from conftest import REPO, TOOLS

LZ4_MAGIC = 0x184C2102
FIRST = b"a.ko\nb.ko\n"
RECOVERY = b"a.ko\nb.ko\ndwc3-msm.ko\nphy-usb.ko\n"
INIT = b"#!/bin/sh\n# halium init\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def cpio(files):
    """A newc archive of FILES {name: bytes}, as boot-image writes one."""
    out = bytearray()

    def add(name, mode, data, ino):
        name_b = name.encode() + b"\0"
        fields = (ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name_b), 0)
        out.extend(b"070701" + b"".join(b"%08X" % f for f in fields) + name_b)
        out.extend(b"\0" * (-len(out) % 4))
        out.extend(data)
        out.extend(b"\0" * (-len(out) % 4))

    for ino, (name, data) in enumerate(sorted(files.items()), start=1):
        add(name, 0o100644, data, ino)
    add("TRAILER!!!", 0, b"", 0)
    return bytes(out)


def entries(data):
    """{name: (archive number, body)} of a run of newc archives, later ones over earlier ones,
    with the kernel's rule that an archive starts on a 4 byte boundary."""
    pos, files, archive = 0, {}, 0
    while pos < len(data):
        if data[pos] == 0:
            pos += 1
            continue
        assert pos % 4 == 0 and data[pos:pos + 6] == b"070701", f"no archive at {pos}"
        h = data[pos:pos + 110]
        size, namesize = int(h[54:62], 16), int(h[94:102], 16)
        name = data[pos + 110:pos + 110 + namesize - 1].decode().removeprefix("./")
        pos = (pos + 110 + namesize + 3) & ~3
        body = data[pos:pos + size]
        pos = (pos + size + 3) & ~3
        if name == "TRAILER!!!":
            archive += 1
        else:
            files[name] = (archive, body)
    return files


def lz4(data):
    return subprocess.run(["lz4", "-l", "-9", "-q"], input=data, capture_output=True,
                          check=True).stdout


def unlz4(data):
    return subprocess.run(["lz4", "-dc"], input=data, capture_output=True, check=True).stdout


def kernel_reads_lz4(data):
    """The chunk loop of the kernel's lz4 legacy reader on a whole ramdisk: every byte is a
    magic or a chunk, up to the end."""
    assert struct.unpack_from("<I", data)[0] == LZ4_MAGIC
    pos = 0
    while len(data) - pos >= 4:
        size = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if size != LZ4_MAGIC:
            assert size <= len(data) - pos, f"lz4 chunk past the end at {pos}"
            pos += size
    assert pos == len(data)


def vendor_boot(files, recovery=None):
    """vendor_boot of header version 4 with one platform ramdisk, lz4 legacy, odd in length as
    the Ultra's. With RECOVERY {name: bytes} a recovery ramdisk follows as a second entry, as in
    the Edge 50 Neo's."""
    for n in range(64):
        ramdisk = lz4(cpio({**files, "filler": b"z" * n}))
        if len(ramdisk) % 4:
            break
    second = lz4(cpio(recovery)) if recovery is not None else b""
    page = 4096
    head = bytearray(page)
    struct.pack_into("<8sIIIII", head, 0, b"VNDRBOOT", 4, page, 0, 0, len(ramdisk) + len(second))
    head[28:28 + 22] = b"console=ttyMSM0 quiet\0"
    at = 28 + 2048 + 4 + 16
    count = 2 if second else 1
    struct.pack_into("<IIQ", head, at, 2128, 0, 0)
    struct.pack_into("<IIII", head, at + 16, 108 * count, count, 108, 0)
    pad = lambda d: d + b"\0" * (-len(d) % page)
    table = struct.pack("<III", len(ramdisk), 0, 1).ljust(108, b"\0")
    if second:
        table += struct.pack("<III", len(second), len(ramdisk), 2).ljust(108, b"\0")
    return bytes(head) + pad(ramdisk + second) + pad(table)


def init_boot(size=1 << 20, ramdisk=b"\x02\x21\x4c\x18android first stage"):
    head = bytearray(4096)
    head[:8] = b"ANDROID!"
    struct.pack_into("<II", head, 8, 0, len(ramdisk))
    struct.pack_into("<I", head, 40, 4)
    struct.pack_into("<I", head, 1580, 0x200)
    return (bytes(head) + ramdisk).ljust(size, b"\0")


@pytest.fixture
def tree(tmp_path):
    for tool in ("lz4", "bsdtar", "gzip"):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} missing on the host")
    root = tmp_path / "tree"
    (root / "tools").mkdir(parents=True)
    for name in ("lib.sh", "firmware-boot-files.sh"):
        shutil.copy2(TOOLS / name, root / "tools" / name)
    (root / "pkgbuilds" / "pocketarch-crypt").mkdir(parents=True)
    shutil.copy2(REPO / "pkgbuilds/pocketarch-crypt/boot-image", root / "pkgbuilds/pocketarch-crypt")
    shutil.copytree(REPO / "halium", root / "halium")
    phone = root / "devices" / "soon"
    phone.mkdir(parents=True)
    (phone / "device.conf").write_text('DEVICE_NAME="Phone Soon"\nDEVICE_SOC="Chip X"\n'
                                       "DEVICE_HALIUM=16\nDEVICE_STATUS=planned\n")
    shutil.copytree(REPO / "devices" / "ansuz", root / "devices" / "ansuz",
                    ignore=lambda d, names: [n for n in names if n != "device.conf"])
    fw = tmp_path / "fw"
    fw.mkdir()
    (fw / "boot.img").write_bytes(b"ANDROID!" + b"gki kernel" * 100)
    (fw / "vendor_boot.img").write_bytes(vendor_boot({
        "lib/modules/modules.load": FIRST, "lib/modules/modules.load.recovery": RECOVERY,
        "lib/modules/dwc3-msm.ko": b"\x7fELF"}))
    (fw / "init_boot.img").write_bytes(init_boot())
    initrd = tmp_path / "initrd.img"
    initrd.write_bytes(gzip.compress(cpio({"init": INIT, "lib/modules/.keep": b""}), mtime=0))
    pin(root, fw, initrd)
    return root, fw, initrd


def pin(root, fw, initrd):
    lines = ["# firmware of the test"]
    lines += [f"{sha((fw / n).read_bytes())}  {n}" for n in ("boot.img", "vendor_boot.img", "init_boot.img")]
    (root / "devices" / "soon" / "firmware.sha256").write_text("\n".join(lines) + "\n")
    conf = root / "halium" / "16.conf"
    text = [l for l in conf.read_text().splitlines() if not l.startswith("HALIUM_INITRD_SHA256=")]
    conf.write_text("\n".join(text + [f"HALIUM_INITRD_SHA256={sha(initrd.read_bytes())}"]) + "\n")


def run(root, fw, out, *extra, device="soon"):
    return subprocess.run([str(root / "tools" / "firmware-boot-files.sh"), str(fw), str(out), *extra],
                          capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(root), "DEVICE": device})


def ramdisk_of(image, header_at=4096):
    size = struct.unpack_from("<I", image, 12)[0]
    return image[header_at:header_at + size]


def vendor_ramdisk(image):
    size = struct.unpack_from("<I", image, 24)[0]
    return image[4096:4096 + size]


def test_halium_with_the_recovery_list_as_the_phone_reads_it(tree, tmp_path):
    root, fw, initrd = tree
    out = tmp_path / "out"
    r = run(root, fw, out, str(initrd))
    assert r.returncode == 0, r.stderr
    assert "First stage with the recovery list: 2 → 4 modules" in r.stderr
    # boot and vendor_boot stay the firmware's
    for name in ("boot.img", "vendor_boot.img"):
        assert (out / name).read_bytes() == (fw / name).read_bytes()
    old, new = (fw / "init_boot.img").read_bytes(), (out / "init_boot.img").read_bytes()
    assert len(new) == len(old) and new[:8] == b"ANDROID!"
    assert struct.unpack_from("<I", new, 1580)[0] == 0
    ramdisk = ramdisk_of(new)
    # Behind an odd vendor ramdisk: only lz4 legacy keeps the kernel's reader going
    whole = vendor_ramdisk((out / "vendor_boot.img").read_bytes()) + ramdisk
    assert len(vendor_ramdisk((fw / "vendor_boot.img").read_bytes())) % 4
    kernel_reads_lz4(whole)
    files = entries(unlz4(whole))
    assert files["init"] == (1, INIT)
    assert files["lib/modules/modules.load"] == (2, RECOVERY)
    assert files["lib/modules/modules.load.recovery"][0] == 0
    assert files["lib/modules/dwc3-msm.ko"][0] == 0


def test_a_recovery_ramdisk_behind_the_platform_one_stays_out(tree, tmp_path):
    # The Edge 50 Neo: a second entry only a recovery start takes. The first stage is the
    # platform ramdisk's, Halium's init comes over it, nothing of the recovery ramdisk.
    root, fw, initrd = tree
    (fw / "vendor_boot.img").write_bytes(vendor_boot(
        {"lib/modules/modules.load": FIRST, "lib/modules/modules.load.recovery": RECOVERY},
        recovery={"init": b"recovery init", "sbin/recovery": b"x"}))
    pin(root, fw, initrd)
    out = tmp_path / "out"
    r = run(root, fw, out, str(initrd))
    assert r.returncode == 0, r.stderr
    assert (out / "vendor_boot.img").read_bytes() == (fw / "vendor_boot.img").read_bytes()
    image = (fw / "vendor_boot.img").read_bytes()
    platform = image[4096:4096 + struct.unpack_from("<I", image, 4096 + 4096)[0]]
    whole = platform + ramdisk_of((out / "init_boot.img").read_bytes())
    kernel_reads_lz4(whole)
    files = entries(unlz4(whole))
    assert files["init"] == (1, INIT) and "sbin/recovery" not in files
    assert files["lib/modules/modules.load"] == (2, RECOVERY)


def test_a_phone_whose_first_stage_has_usb_keeps_the_vendors_list(tree, tmp_path):
    # The Edge 50 Neo: USB is in its first stage list already, and its recovery list leaves first
    # stage modules out; DEVICE_FIRST_STAGE=vendor keeps the vendor's list instead of refusing
    root, fw, initrd = tree
    (fw / "vendor_boot.img").write_bytes(vendor_boot({
        "lib/modules/modules.load": FIRST, "lib/modules/modules.load.recovery": b"a.ko\nc.ko\n"}))
    pin(root, fw, initrd)
    conf = root / "devices" / "soon" / "device.conf"
    conf.write_text(conf.read_text() + "DEVICE_FIRST_STAGE=vendor\n")
    out = tmp_path / "out"
    r = run(root, fw, out, str(initrd))
    assert r.returncode == 0, r.stderr
    assert "loads the vendor's modules.load (DEVICE_FIRST_STAGE=vendor)" in r.stderr
    ramdisk = ramdisk_of((out / "init_boot.img").read_bytes())
    assert unlz4(ramdisk) == gzip.decompress(initrd.read_bytes())
    files = entries(unlz4(vendor_ramdisk((fw / "vendor_boot.img").read_bytes()) + ramdisk))
    assert files["lib/modules/modules.load"] == (0, FIRST) and files["init"] == (1, INIT)
    conf.write_text(conf.read_text().replace("=vendor", "=usb"))
    r = run(root, fw, tmp_path / "out2", str(initrd))
    assert r.returncode != 0 and "DEVICE_FIRST_STAGE is recovery or vendor, not usb" in r.stderr
    assert not (tmp_path / "out2").exists()


def test_without_a_recovery_list_halium_alone(tree, tmp_path):
    root, fw, initrd = tree
    (fw / "vendor_boot.img").write_bytes(vendor_boot({"lib/modules/modules.load": FIRST}))
    pin(root, fw, initrd)
    out = tmp_path / "out"
    r = run(root, fw, out)
    assert r.returncode != 0 and "initrd.img missing (tools/halium-fetch.sh)" in r.stderr
    default = root / "build" / "halium" / "16"
    default.mkdir(parents=True)
    shutil.copy(initrd, default / "initrd.img")
    r = run(root, fw, out)
    assert r.returncode == 0, r.stderr
    assert "no recovery list, the first stage loads the vendor's modules.load" in r.stderr
    ramdisk = ramdisk_of((out / "init_boot.img").read_bytes())
    assert unlz4(ramdisk) == gzip.decompress(initrd.read_bytes())
    files = entries(unlz4(vendor_ramdisk((fw / "vendor_boot.img").read_bytes()) + ramdisk))
    assert files["lib/modules/modules.load"] == (0, FIRST) and files["init"] == (1, INIT)


def test_a_recovery_list_without_a_first_stage_module_is_refused(tree, tmp_path):
    root, fw, initrd = tree
    (fw / "vendor_boot.img").write_bytes(vendor_boot({
        "lib/modules/modules.load": FIRST, "lib/modules/modules.load.recovery": b"a.ko\ndwc3-msm.ko\n"}))
    pin(root, fw, initrd)
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0 and "leaves out first stage modules: b.ko" in r.stderr
    assert not (tmp_path / "out").exists()


def test_a_vendor_boot_without_a_module_list_is_refused(tree, tmp_path):
    root, fw, initrd = tree
    (fw / "vendor_boot.img").write_bytes(vendor_boot({"lib/other": b"x"}))
    pin(root, fw, initrd)
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0 and "vendor_boot.img has no lib/modules/modules.load" in r.stderr


@pytest.mark.parametrize("name", ["boot.img", "vendor_boot.img", "init_boot.img"])
def test_an_image_not_as_pinned_stops_before_anything_is_made(tree, tmp_path, name):
    root, fw, initrd = tree
    (fw / name).write_bytes((fw / name).read_bytes() + b"\0")
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0
    assert f"{name} is not the one of the firmware pinned in devices/soon/firmware.sha256" in r.stderr
    assert not (tmp_path / "out").exists()
    (fw / name).unlink()
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0 and f"{name} missing" in r.stderr


def test_a_ramdisk_not_as_pinned_or_not_gzip_is_refused(tree, tmp_path):
    root, fw, initrd = tree
    initrd.write_bytes(initrd.read_bytes() + b"x")
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0 and "is not the start ramdisk pinned in halium/16.conf" in r.stderr
    initrd.write_bytes(cpio({"init": INIT}))
    pin(root, fw, initrd)
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0 and "does not unpack (gzip)" in r.stderr
    assert not (tmp_path / "out").exists()


def test_a_ramdisk_too_large_for_init_boot_is_refused(tree, tmp_path):
    root, fw, initrd = tree
    (fw / "init_boot.img").write_bytes(init_boot(size=4096 + 64))
    pin(root, fw, initrd)
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0 and "does not fit into init_boot.img" in r.stderr
    assert not (tmp_path / "out" / "init_boot.img").exists()


def test_only_for_a_phone_with_pinned_firmware(tree, tmp_path):
    root, fw, initrd = tree
    r = run(root, fw, tmp_path / "out", str(initrd), device="ansuz")
    assert r.returncode != 0 and "devices/ansuz has no firmware.sha256" in r.stderr
    assert "tools/boot-files.sh" in r.stderr
    conf = root / "halium" / "16.conf"
    conf.write_text(conf.read_text().replace("HALIUM_INITRD_SHA256=", "HALIUM_INITRD_SHA256=x"))
    r = run(root, fw, tmp_path / "out", str(initrd))
    assert r.returncode != 0 and "pins no start ramdisk" in r.stderr


@pytest.mark.parametrize("device", ["ctwo", "vienna"])
def test_the_motorola_phones_have_their_images_pinned(device):
    pins = (REPO / "devices" / device / "firmware.sha256").read_text()
    for name in ("boot.img", "vendor_boot.img", "init_boot.img"):
        assert re.search(rf"^[0-9a-f]{{64}}  {re.escape(name)}$", pins, re.M)
