# halium-rebuild of plinius-crypt: decides what goes into vendor_boot and init_boot of which slot,
# and when nothing may be written. It runs as a copy in tmp_path with every fixed system path
# pointed into tmp_path, against partitions that are plain files (PLINIUS_CRYPT_PARTITIONS). dd is
# a guard that refuses any path outside tmp_path; mount, debugfs, systemctl and the like are stubs
# that fail, and the tests check they were never called.

import contextlib
import io
import os
import random
import re
import shutil
import struct
import subprocess

import pytest

from boot_helpers import (PAGE, BootImageServer, boot_image_namespace, init_boot, lvgl_xrgb,
                          lz4_legacy, need, newc, parse_newc, unlz4, ut_init_ramdisk, vendor_boot,
                          write, zstd_pipe)
from conftest import PKG

SCRIPT = PKG / "pocketarch-crypt" / "halium-rebuild"
MiB = 1 << 20
# Small partitions: vendor_boot keeps 1 MiB at its end free, the images here are some 60 kB
VENDOR_PART = MiB + 512 * 1024
INIT_PART = 256 * 1024
# UT's platform ramdisk: an lz4 legacy archive, as card-initrd unpacks it
PLATFORM = lz4_legacy(newc([("platform", 0o100644, random.Random(1).randbytes(20000))]))
RECOVERY = b"RECOVERY" * 200
HOOK = b"#!/usr/bin/ash\n# a comment the ramdisk has no room for\nrun_hook() { :; }\n"
UNLOCK = b"#!/bin/sh\ncat <<-EOF\n# kept: here-document\nEOF\n"
BI = boot_image_namespace()
FORBIDDEN = ("mount", "umount", "debugfs", "blockdev", "systemctl", "plinius-bootcheck")


def rewritten_script(t):
    """halium-rebuild with its fixed system paths pointed into t."""
    text = SCRIPT.read_text()
    for old, new in (("/var/lib/plinius-crypt/halium", t / "default-conf"),
                     ("/usr/share/plinius-boot", t / "default-boot"),
                     ("/usr/lib/plinius-crypt/ramdisk", t / "default-parts"),
                     ("/usr/lib/pocketarch-crypt/device", t / "default-device"),
                     ("/usr/share/pocketarch-crypt/base", t / "default-base"),
                     ("/var/lib/plinius-kernel/installed", t / "kernel/installed"),
                     ("/dev/disk/by-partlabel", t / "default-partitions"),
                     ("/dev/disk/by-partuuid/", f"{t}/by-partuuid/"),
                     ("/proc/cmdline", t / "default-cmdline"),
                     ("/proc/bootconfig", t / "bootconfig"),
                     ("/vendor/firmware/haptic_ram.bin", t / "vendor-fw/haptic_ram.bin"),
                     ("/run/", f"{t}/run/")):
        text = text.replace(old, str(new))
    # Whatever absolute path is left in the code may only be read, and only these
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    left = set(re.findall(r'(?<![\w.$}/-])/(?:dev|proc|sys|run|var|usr|etc|vendor|boot|mnt|lib)'
                          r'\b[^\s"\')|;]*', code))
    assert left <= {"/dev/zero", "/dev/null", "/dev/mmcblk*"}, left
    return text


class Rig:
    """The phone's state in tmp_path: UT's images, the offered parts, both slots' partitions."""

    def __init__(self, t, fake_bin, server):
        self.t, self.fake_bin = t, fake_bin
        self.lib = t / "lib"
        self.lib.mkdir()
        (self.lib / "halium-rebuild").write_text(rewritten_script(t))
        # boot-image through the fork server (boot_helpers.BootImageServer): the same script,
        # without a new Python for each of its some 20 runs per build
        server.client_into(self.lib / "boot-image")
        write(self.lib / "look-files",
              b'#!/bin/bash\nset -e\nmkdir -p "$1/etc/unl0kr.conf.d"\n'
              b'printf "[theme]\\naccent=#123456\\n" > "$1/etc/unl0kr.conf.d/60-plinius-look.conf"\n'
              b'[[ -z ${FAKE_WALLPAPER:-} ]] || install -D -m644 "$FAKE_WALLPAPER" '
              b'"$1/usr/share/plinius-crypt/glass-background.bin"\n')
        # card-initrd: tools/card-initrd.py, as the package installs it
        shutil.copy(PKG / "pocketarch-crypt" / "card-initrd", self.lib / "card-initrd")
        for f in ("halium-rebuild", "boot-image", "look-files"):
            (self.lib / f).chmod(0o755)
        self.conf, self.boot, self.offered = t / "conf", t / "boot", t / "offered"
        self.parts, self.cmdline = t / "partitions", t / "cmdline"
        (t / "tmp").mkdir()
        self.conf.mkdir()
        write(self.conf / "target", b"vendor_boot\n")
        write(self.cmdline, b"console=ttyS0 androidboot.slot_suffix=_b quiet\n")
        self.ut_vendor = write(self.boot / "vendor_boot.img",
                               vendor_boot([(PLATFORM, 1), (RECOVERY, 2)]))
        self.ut_init_rd = ut_init_ramdisk()
        self.ut_init = write(self.boot / "init_boot.img",
                             init_boot(self.ut_init_rd, total=INIT_PART - 64 * 1024))
        # Larger than the old ones: the new image is longer than the one on the partition
        self.programs = write(self.offered / "programs.zst",
                              zstd_pipe(random.Random(2).randbytes(30000)))
        write(self.offered / "init.lz4",
              lz4_legacy(newc([("plinius", 0o40755, b""), ("plinius/hook", 0o100755, HOOK),
                               ("plinius/unlock", 0o100755, UNLOCK)])))
        write(self.offered / "versions", b"plinius-crypt 0.13-12\n")
        # What the partitions hold now: an image made from older programs
        old = write(t / "old-programs.zst", zstd_pipe(b"old programs " * 400))
        self.old_vendor = self.build_vendor(old)
        for s in ("_a", "_b"):
            self.set_part("vendor_boot" + s, self.old_vendor, VENDOR_PART)
            self.set_part("init_boot" + s, self.ut_init.read_bytes(), INIT_PART)
        self.before = {p.name: p.read_bytes() for p in self.parts.iterdir()}
        self.stub_programs()

    def build_vendor(self, programs, ut=None):
        out = self.t / "built-vendor"
        with contextlib.redirect_stdout(io.StringIO()):
            BI["build_vendor"](str(ut or self.ut_vendor), str(out), str(programs))
        return out.read_bytes()

    def set_part(self, name, image, size, tail=b""):
        data = image.ljust(size - len(tail), b"\0") + tail
        assert len(data) == size
        write(self.parts / name, data)

    def part(self, name):
        return (self.parts / name).read_bytes()

    def stub_programs(self):
        fb, t = self.fake_bin, self.t
        real_dd = shutil.which("dd")
        # dd only on files below the test directory; "corrupt-next-write" spoils one write, as a
        # partition that does not read back as written
        fb.stub("dd", f'''
for a in "$@"; do
  case $a in if=*|of=*)
    p=$(realpath -m -- "${{a#*=}}")
    case $p in "{t}"/*) ;; *) echo "dd: refused, outside the test: $p" >&2; exit 99 ;; esac ;;
  esac
done
if [[ -e "{t}/corrupt-next-write" && " $* " == *conv=notrunc* ]]; then
  command rm -f "{t}/corrupt-next-write"
  "{real_dd}" "$@" || exit
  for a in "$@"; do [[ $a == of=* ]] && of=${{a#of=}}; done
  printf '\\xab' | "{real_dd}" of="$of" bs=1 seek=100 conv=notrunc status=none
  exit 0
fi
exec "{real_dd}" "$@"''')
        fb.stub("findmnt", '[[ -n ${FAKE_USERDATA:-} ]] || exit 1\n'
                           '[[ " $* " == *" SOURCE "* ]] && echo "$FAKE_USERDATA"; exit 0')
        fb.stub("sync")
        for name in FORBIDDEN:
            fb.stub(name, "exit 1")
        fb.stub("lsblk", '[[ -n ${FAKE_LSBLK:-} ]] || exit 1\nprintf "%b" "$FAKE_LSBLK"')

    def run(self, *args, check=None, **env):
        # The firmware's base next to the boot files, as base/
        settings = dict(PLINIUS_CRYPT_HALIUM=self.conf, PLINIUS_CRYPT_BOOT_FILES=self.boot,
                        POCKETARCH_CRYPT_BASE=self.boot / "base",
                        PLINIUS_CRYPT_PARTS=self.offered, PLINIUS_CRYPT_PARTITIONS=self.parts,
                        PLINIUS_CRYPT_CMDLINE=self.cmdline,
                        PLINIUS_CRYPT_KERNEL_INSTALLED=self.t / "kernel/installed",
                        PLINIUS_CRYPT_UP="yes", TMPDIR=self.t / "tmp",
                        # Filling the ramdisk up to some 20 MB only where a test asks for it
                        PLINIUS_CRYPT_RAMDISK_FILL=0)
        settings.update(env)
        e = self.fake_bin.env(isolated=True, **settings)
        r = subprocess.run(["bash", str(self.lib / "halium-rebuild"), *map(str, args)], env=e,
                           capture_output=True, text=True, timeout=60)
        self.last = r
        if check is not None:
            assert (r.returncode == 0) == check, r.stderr
        for name in FORBIDDEN:
            assert self.fake_bin.calls(name) == [], f"{name} was called"
        assert not any("refused, outside the test" in line for line in r.stderr.splitlines())
        return r

    def writes(self):
        """The dd calls that wrote into a partition."""
        return [c for c in self.fake_bin.calls("dd")
                if any(a.startswith(f"of={self.parts}") for a in c)]

    def unchanged(self):
        return {p.name: p.read_bytes() for p in self.parts.iterdir()} == self.before


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    need("lz4")
    s = BootImageServer(tmp_path_factory.mktemp("boot-image-server"))
    yield s
    s.stop()


@pytest.fixture
def rig(tmp_path, fake_bin, server):
    need("lz4", "zstd", "flock")
    rig = Rig(tmp_path, fake_bin, server)
    yield rig
    # /tmp is a tmpfs: the partitions and the kept images are the bulk of what a test leaves
    shutil.rmtree(rig.parts, ignore_errors=True)
    shutil.rmtree(rig.conf, ignore_errors=True)


def vendor_ramdisk(data):
    """The one ramdisk of a Plinius vendor_boot (in-process, the tests run boot-image often
    enough through halium-rebuild)."""
    p = BI["layout"](data[:PAGE])
    assert BI["vendor_kind"](data, p) == "plinius"
    return data[p["first"]:p["first"] + p["ramdisks"]]


def unpacked(data):
    """What the kernel unpacks from a vendor_boot image DATA with the packed ramdisk: one zstd
    frame, zeros to a multiple of 4 behind it."""
    from compression import zstd
    rd = vendor_ramdisk(data)
    assert len(rd) % 4 == 0
    d = zstd.ZstdDecompressor()
    raw = d.decompress(rd)
    assert d.eof and d.unused_data.strip(b"\0") == b"" and len(d.unused_data) < 4
    return raw


def ramdisk_files(rig, data, programs=None):
    """The newc entries behind the programs in vendor_boot image DATA (platform, firmware, look,
    then init_boot's archives: a later file of the same name wins, as in the kernel)."""
    from compression import zstd
    raw = unpacked(data)
    programs = zstd.decompress((programs or rig.programs).read_bytes())
    assert raw.startswith(programs)
    return {n: b for n, _, b in parse_newc(raw[len(programs):])}


def init_ramdisk(data):
    """The ramdisk of an init_boot image."""
    size = struct.unpack_from("<I", data, 12)[0]
    return data[PAGE:PAGE + size]


# An empty newc archive: init_boot's whole ramdisk next to the packed one
EMPTY = newc([])


# --- writing new parts ---------------------------------------------------------------------------

def footer(vbmeta_offset, vbmeta_size=64):
    """An AVB footer (64 bytes at the end of a partition) naming where its vbmeta block starts."""
    return (b"AVBf" + struct.pack(">II", 1, 0)
            + struct.pack(">QQQ", 1, vbmeta_offset, vbmeta_size)).ljust(64, b"\0")


# A vbmeta block as the footer names it: its magic, the rest stands for header and descriptors
VBMETA = b"AVB0" + random.Random(7).randbytes(636)


def footer_vbmeta(data):
    """Where the AVB footer at the end of partition DATA names its vbmeta block, and the block."""
    voff, vsize = struct.unpack_from(">QQ", data, len(data) - 64 + 20)
    return voff, data[voff:voff + vsize]


def test_update_writes_both_images_of_the_active_slot(rig):
    fw = write(rig.t / "fw/haptic_ram.bin", b"HAPTIC" * 100)
    # A vbmeta block far behind the image; the slot named on the command line wins over the
    # remembered one; a higher lk limit from the environment is ignored
    rig.set_part("vendor_boot_b", rig.old_vendor, VENDOR_PART, tail=footer(MiB + 256 * 1024))
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    write(rig.conf / "slot", b"_a\n")
    rig.run("--update", check=True, PLINIUS_CRYPT_HAPTIC_FW=fw, PLINIUS_CRYPT_MAX_RAMDISK=10 ** 12)
    # Slot _a stays as it was
    assert rig.part("vendor_boot_a") == rig.before["vendor_boot_a"]
    assert rig.part("init_boot_a") == rig.before["init_boot_a"]
    # vendor_boot_b: one zstd archive of the new programs, UT's platform ramdisk, firmware and
    # look, then UT's init ramdisk, the scripts with the unlock call and the slimmed parts
    vb = rig.part("vendor_boot_b")
    raw = unpacked(vb)
    files = ramdisk_files(rig, vb)
    assert unlz4(PLATFORM) in raw and RECOVERY not in raw
    assert files["./lib/firmware/haptic_ram.bin"] == b"HAPTIC" * 100
    assert files["./etc/unl0kr.conf.d/60-plinius-look.conf"] == b"[theme]\naccent=#123456\n"
    assert raw.index(unlz4(PLATFORM)) < raw.index(b"60-plinius-look.conf") \
        < raw.index(unlz4(rig.ut_init_rd)) < raw.index(b"plinius/unlock")
    assert "/plinius/unlock" in files["./scripts/halium"].decode()
    assert files["plinius/hook"] == b"#!/usr/bin/ash\nrun_hook() { :; }\n"
    assert files["plinius/unlock"] == UNLOCK
    # init_boot_b: only an empty archive, the image as long as UT's
    ib = rig.part("init_boot_b")
    assert init_ramdisk(ib) == EMPTY
    assert len(ib) == INIT_PART and ib[:len(rig.ut_init.read_bytes())] != rig.ut_init.read_bytes()
    # Only the image was written: the rest of both partitions is as before (the footer too)
    vlen = BI["layout"](vb[:PAGE])["end"]
    assert vlen > len(rig.old_vendor)
    assert vb[vlen:] == rig.before["vendor_boot_b"][vlen:]
    assert len(ib) == INIT_PART
    # The old images are kept, the parts confirmed with their own boot-image
    assert (rig.conf / "init_boot_b.prev").read_bytes() == rig.ut_init.read_bytes()
    assert (rig.conf / "vendor_boot_b.prev").read_bytes() == rig.old_vendor
    for f in ("programs.zst", "init.lz4", "versions"):
        assert (rig.conf / "confirmed" / f).read_bytes() == (rig.offered / f).read_bytes()
    assert (rig.conf / "confirmed/boot-image").read_bytes() == (rig.lib / "boot-image").read_bytes()
    assert (rig.conf / "slot").read_text() == "_b\n"
    assert not (rig.conf / "init-before.img").exists()
    # init_boot is written before vendor_boot
    order = [next(a for a in c if a.startswith("of=")) for c in rig.writes()]
    assert order == [f"of={rig.parts}/init_boot_b", f"of={rig.parts}/vendor_boot_b"]

    # The same once more: nothing to write
    first = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=True, PLINIUS_CRYPT_HAPTIC_FW=fw)
    assert "in use already" in rig.last.stderr and "up to date" in rig.last.stderr
    assert len(rig.writes()) == 2
    assert {p.name: p.read_bytes() for p in rig.parts.iterdir()} == first


def test_remembered_slot_without_one_on_the_cmdline(rig):
    # A start from a card entry has no bootconfig and no slot on its command line
    write(rig.cmdline, b"console=ttyS0\n")
    write(rig.conf / "slot", b"_a\n")
    rig.run("--update", check=True)
    assert rig.part("vendor_boot_b") == rig.before["vendor_boot_b"]
    assert rig.part("init_boot_b") == rig.before["init_boot_b"]
    assert rig.part("vendor_boot_a") != rig.before["vendor_boot_a"]
    assert rig.part("init_boot_a") != rig.before["init_boot_a"]


def test_unknown_slot_writes_nothing(rig):
    write(rig.cmdline, b"androidboot.slot_suffix=_c console=ttyS0\n")
    rig.run("--update", check=False)
    assert "active slot is unknown" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


# --- refusals: nothing is written ----------------------------------------------------------------

def test_vendor_boot_of_another_ut_build_is_left_alone(rig):
    other = write(rig.t / "other-ut", vendor_boot([(b"OTHER-PLATFORM" * 900, 1), (RECOVERY, 2)]))
    old = write(rig.t / "p.zst", zstd_pipe(b"x" * 99))
    rig.set_part("vendor_boot_b", rig.build_vendor(old, ut=other), VENDOR_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=False)
    assert "is not of the UT build" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []
    assert not (rig.conf / "confirmed").exists()


def test_vendor_boot_with_uts_two_entries_is_left_alone(rig):
    rig.set_part("vendor_boot_b", rig.ut_vendor.read_bytes(), VENDOR_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=False)
    assert "no vendor_boot with the one ramdisk of Plinius" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


def test_init_boot_of_another_ut_build_is_left_alone(rig):
    rig.set_part("init_boot_b", init_boot(ut_init_ramdisk(extra=b"other build"),
                                          total=INIT_PART - 64 * 1024), INIT_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=False)
    assert "init_boot_b is not of the UT build" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


def test_packed_layout_needs_uts_init_ramdisk_in_vendor_boot(rig):
    # An empty init_boot is what the packed layout leaves; then vendor_boot's archive has to hold
    # UT's init ramdisk, which the earlier vendor_boot does not
    rig.set_part("init_boot_b", init_boot(EMPTY, total=INIT_PART - 64 * 1024), INIT_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=False)
    assert "init_boot_b is not of the UT build" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


def test_packed_layout_is_taken_for_a_new_look(rig):
    rig.run("--update", check=True)
    packed = rig.part("vendor_boot_b")
    # Another look on the packed partitions: both checked and rewritten, init_boot stays empty
    write(rig.lib / "look-files", b'#!/bin/bash\nset -e\nmkdir -p "$1/etc/unl0kr.conf.d"\n'
          b'printf "[theme]\\naccent=#654321\\n" > "$1/etc/unl0kr.conf.d/60-plinius-look.conf"\n')
    rig.run(check=True)
    assert rig.part("vendor_boot_b") != packed
    assert ramdisk_files(rig, rig.part("vendor_boot_b"))[
        "./etc/unl0kr.conf.d/60-plinius-look.conf"] == b"[theme]\naccent=#654321\n"
    assert init_ramdisk(rig.part("init_boot_b")) == EMPTY


def test_init_boot_that_is_no_image_is_left_alone(rig):
    rig.set_part("init_boot_b", b"\0" * PAGE, INIT_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=False)
    assert "not an init_boot image" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


def test_missing_ut_images(rig):
    (rig.boot / "vendor_boot.img").unlink()
    rig.run("--update", check=False)
    assert "no base for the ramdisk: neither UT's vendor_boot.img and init_boot.img nor the firmware's" in rig.last.stderr
    assert rig.unchanged()


def test_ut_images_in_the_ut_subdirectory(rig):
    # The image keeps the Plinius images in boot_files for PocketArch Installer, UT's in ut/
    (rig.boot / "ut").mkdir()
    shutil.move(rig.boot / "vendor_boot.img", rig.boot / "ut/vendor_boot.img")
    shutil.move(rig.boot / "init_boot.img", rig.boot / "ut/init_boot.img")
    write(rig.boot / "vendor_boot.img", rig.old_vendor)  # a Plinius image: not UT's
    write(rig.boot / "init_boot.img", b"junk")
    rig.run("--update", check=True)
    assert unlz4(PLATFORM) in unpacked(rig.part("vendor_boot_b"))


def test_ramdisk_too_large_for_lk(rig):
    rig.run("--update", check=False, PLINIUS_CRYPT_MAX_RAMDISK=10000)
    assert "is larger than" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []
    assert not (rig.conf / "confirmed").exists()


def ramdisk_size(stderr):
    return int(re.search(r"ramdisk (\d+) bytes \(look", stderr).group(1))


def test_wallpaper_is_left_out_when_the_ramdisk_would_not_fit(rig):
    wallpaper = write(rig.t / "wallpaper.bin",
                      lvgl_xrgb(108, 240, lambda x, y: tuple(random.Random(x * 999 + y)
                                                             .randbytes(3))))
    shutil.copytree(rig.offered, rig.conf / "confirmed")
    out = rig.t / "dry.img"
    rig.run("--output", out, check=True, FAKE_WALLPAPER=wallpaper)
    with_wallpaper = ramdisk_size(rig.last.stderr)
    assert "./usr/share/plinius-crypt/glass-background.bin" in ramdisk_files(rig, out.read_bytes())
    # One byte short of the room with the wallpaper and the bootconfig
    rig.run("--output", out, check=True, FAKE_WALLPAPER=wallpaper,
            PLINIUS_CRYPT_MAX_RAMDISK=with_wallpaper + 1024 - 1)
    assert "without it, the prompt shows the default one" in rig.last.stderr
    assert ramdisk_size(rig.last.stderr) < with_wallpaper - 1000
    look = ramdisk_files(rig, out.read_bytes())
    assert "./usr/share/plinius-crypt/glass-background.bin" not in look
    assert "./etc/unl0kr.conf.d/60-plinius-look.conf" in look
    assert rig.writes() == []


def test_image_would_overwrite_a_vbmeta_block_it_cannot_keep(rig):
    # The footer names a block right behind the old image, but there is none: nothing to move,
    # and the new image is longer
    rig.set_part("vendor_boot_b", rig.old_vendor, VENDOR_PART, tail=footer(len(rig.old_vendor)))
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=False)
    assert "no vbmeta block at" in rig.last.stderr
    assert "would overwrite the vbmeta block" in rig.last.stderr
    # init_boot was written first: it goes back, an empty one would not start with the old
    # vendor_boot
    assert "writing init_boot_b back as it was" in rig.last.stderr
    assert rig.unchanged()
    assert not (rig.conf / "confirmed").exists()


def test_a_longer_image_moves_the_vbmeta_block_behind_it_first(rig):
    # The block right behind the old image, as a phone's firmware has it
    old = rig.old_vendor + VBMETA
    rig.set_part("vendor_boot_b", old, VENDOR_PART, tail=footer(len(rig.old_vendor), len(VBMETA)))
    rig.run("--update", check=True)
    vb = rig.part("vendor_boot_b")
    vlen = BI["layout"](vb[:PAGE])["end"]
    voff, block = footer_vbmeta(vb)
    # Behind the new image with 1 MiB to spare, the same bytes; only the footer's offset changed
    assert block == VBMETA and voff == page_up(vlen + MiB) and voff % PAGE == 0
    assert vb[-64:-44] == footer(0)[:20] and vb[-36:] == footer(0, len(VBMETA))[-36:]
    assert f"moved from {len(rig.old_vendor)} to {voff}" in rig.last.stderr
    assert (rig.conf / "confirmed/programs.zst").exists()


def keep_vbmeta(tmp_path, data, need, old_len):
    """keep_vbmeta of halium-rebuild on a file holding partition DATA."""
    part = write(tmp_path / "part", data)
    script = "\n".join(["set -euo pipefail", "VBMETA_SPARE=1048576", function("keep_vbmeta"),
                        f"keep_vbmeta {part} {need} {old_len}"])
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    return r, part.read_bytes()


def test_vbmeta_block_moves_without_spare_when_there_is_no_room_for_it(tmp_path):
    size = 2 * MiB
    data = bytearray(size)
    data[8192:8192 + len(VBMETA)] = VBMETA
    data[-64:] = footer(8192, len(VBMETA))
    # Room for the block behind the image, but not with 1 MiB to spare as well
    need = size - MiB
    r, new = keep_vbmeta(tmp_path, bytes(data), need, 8192)
    assert r.returncode == 0, r.stderr
    voff, block = footer_vbmeta(new)
    assert voff == need and block == VBMETA
    # The old block stays where it was (the image will overwrite it)
    assert new[8192:8192 + len(VBMETA)] == VBMETA
    # Behind the image there now too, should that be the longer one
    r, new = keep_vbmeta(tmp_path, bytes(data), 4096, 3 * PAGE)
    assert footer_vbmeta(new)[0] == page_up(4096 + MiB)
    r, new = keep_vbmeta(tmp_path, bytes(data), 8192, MiB + 5 * PAGE)
    assert footer_vbmeta(new)[0] == MiB + 5 * PAGE


def test_vbmeta_block_without_room_behind_the_image_stays(tmp_path):
    size = 2 * MiB
    data = bytearray(size)
    data[8192:8192 + len(VBMETA)] = VBMETA
    data[-64:] = footer(8192, len(VBMETA))
    # The image reaches into the last page, where only the footer fits
    r, new = keep_vbmeta(tmp_path, bytes(data), size - 1000, 8192)
    assert r.returncode != 0 and "no room for its vbmeta block" in r.stderr
    assert new == bytes(data)


def test_image_must_leave_the_reserve_free(rig):
    # vendor_boot keeps 1 MiB at its end free: a partition only that much larger than the old
    # image has no room for the longer new one
    rig.set_part("vendor_boot_b", rig.old_vendor, len(rig.old_vendor) + MiB)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=False)
    assert "does not fit into" in rig.last.stderr
    assert rig.part("vendor_boot_b") == rig.before["vendor_boot_b"]
    assert not (rig.conf / "confirmed").exists()


def test_failed_write_puts_the_old_image_back(rig):
    write(rig.t / "corrupt-next-write", b"")
    rig.run("--update", check=False)
    assert "does not read back as written, writing the old image back" in rig.last.stderr
    assert "init_boot_b unchanged" in rig.last.stderr
    assert rig.unchanged()
    assert not (rig.conf / "confirmed").exists()


def test_partitions_missing(rig):
    (rig.parts / "init_boot_b").unlink()
    rig.run("--update", check=False)
    assert rig.part("vendor_boot_b") == rig.before["vendor_boot_b"]
    assert rig.writes() == []


# --- trials and their state ----------------------------------------------------------------------

def test_failed_parts_are_not_tried_again_without_retry(rig):
    rig.run("--status", check=True)
    offered = re.search(r"offered: +(\S+)", rig.last.stdout).group(1)
    write(rig.conf / "failed", (offered + "\n").encode())
    rig.run("--update", check=True)
    assert "did not start in their trial" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []
    rig.run("--retry", check=True)
    assert rig.part("vendor_boot_b") != rig.before["vendor_boot_b"]
    assert not (rig.conf / "failed").exists()


def test_parts_that_waited_for_an_old_kernel_trial_are_set_up_at_the_next_start(rig):
    # Older plinius-kernel versions tried a new kernel first, and new parts waited for its end
    write(rig.conf / "waiting", b"")
    rig.run("--boot", check=True)
    assert not (rig.conf / "waiting").exists()
    assert rig.part("vendor_boot_b") != rig.before["vendor_boot_b"]


def test_update_does_not_wait_for_a_new_kernel(rig):
    # plinius-kernel writes a new kernel at once (its hook runs before this one): the parts follow
    # in the same update
    write(rig.t / "kernel/installed", b"6.1.193-plinius105\n")
    rig.run("--update", check=True)
    assert "written, it starts with the next restart" in rig.last.stderr
    assert not (rig.conf / "waiting").exists()
    assert rig.part("vendor_boot_b") != rig.before["vendor_boot_b"]


def make_trial(rig, slot="_a"):
    """A trial as --update sets it up on a phone with a card: parts, images, slot."""
    shutil.copytree(rig.offered, rig.conf / "confirmed")
    out = rig.t / "trial-vendor.img"
    rig.run("--output", out, check=True)
    shutil.rmtree(rig.conf / "confirmed")
    trial = rig.conf / "trial"
    shutil.copytree(rig.offered, trial)
    shutil.copy(rig.lib / "boot-image", trial / "boot-image")
    shutil.copy(out, trial / "vendor_boot.img")
    shutil.copy(f"{out}.init_boot", trial / "init_boot.img")
    write(trial / "slot", f"{slot}\n".encode())
    write(trial / "kernel", b"")
    return out


def test_boot_confirms_a_trial_that_came_up(rig):
    image = make_trial(rig, "_a").read_bytes()
    # A start from the card's entry has no slot on its command line; the remembered one is _a
    write(rig.cmdline, b"console=ttyS0 plinius.ramdisk=trial\n")
    write(rig.conf / "slot", b"_a\n")
    rig.run("--boot", check=True)
    assert "confirmed and written to vendor_boot_a and init_boot_a" in rig.last.stderr
    assert rig.part("vendor_boot_a")[:len(image)] == image
    assert rig.part("vendor_boot_b") == rig.before["vendor_boot_b"]
    assert rig.part("init_boot_b") == rig.before["init_boot_b"]
    assert not (rig.conf / "trial").exists()
    assert (rig.conf / "confirmed/programs.zst").read_bytes() == rig.programs.read_bytes()


def test_boot_keeps_a_trial_while_the_system_is_not_up(rig):
    make_trial(rig)
    write(rig.cmdline, b"plinius.ramdisk=trial\n")
    rig.run("--boot", check=True, PLINIUS_CRYPT_UP="no")
    assert "stays on trial" in rig.last.stderr
    assert (rig.conf / "trial").is_dir() and rig.unchanged()
    # Started without the trial entry: the trial failed
    write(rig.cmdline, b"androidboot.slot_suffix=_b\n")
    rig.run("--boot", check=True)
    assert "was not confirmed" in rig.last.stderr
    assert not (rig.conf / "trial").exists()
    assert (rig.conf / "failed").read_text().strip()
    assert rig.unchanged() and rig.writes() == []


def test_boot_sets_a_trial_up_again_after_a_new_kernel(rig):
    # The trial was made with the kernel then in boot<slot>; plinius-kernel wrote a new one since
    # and pointed the menu back to "Arch Linux", so the trial never ran: it is made again, not failed
    make_trial(rig)
    write(rig.t / "kernel/installed", b"6.1.193-plinius105\n")
    write(rig.cmdline, b"androidboot.slot_suffix=_b\n")
    rig.run("--boot", check=True)
    assert "setting it up again" in rig.last.stderr
    assert not (rig.conf / "failed").exists()
    assert rig.part("vendor_boot_b") != rig.before["vendor_boot_b"]


def test_output_is_a_dry_run(rig):
    shutil.copytree(rig.offered, rig.conf / "confirmed")
    out = rig.t / "dry.img"
    rig.run("--output", out, check=True)
    assert rig.unchanged() and rig.writes() == []
    assert "./etc/unl0kr.conf.d/60-plinius-look.conf" in ramdisk_files(rig, out.read_bytes())
    assert init_ramdisk((rig.t / "dry.img.init_boot").read_bytes()) == EMPTY
    assert not (rig.conf / "slot").exists()


def test_status_and_usage(rig):
    rig.run("--status", check=True)
    assert re.search(r"^offered: +[0-9a-f]{16}$", rig.last.stdout, re.M)
    assert "confirmed: \n" in rig.last.stdout and "base:      none" in rig.last.stdout
    rig.run("--frobnicate", check=False)
    assert "usage" in rig.last.stderr


def test_not_a_halium_system(rig):
    (rig.conf / "target").unlink()
    rig.run("--update", check=True)
    assert "not started through the Halium ramdisk" in rig.last.stderr
    assert rig.unchanged()


def test_target_from_the_disk_under_userdata(rig):
    (rig.conf / "target").unlink()
    # On the card it is a search for the card's entry, which --update cannot try
    rig.run("--update", check=False, FAKE_USERDATA="/dev/mmcblk0p3",
            FAKE_LSBLK="mmcblk0p3\\n`-mmcblk0\\n")
    assert "no trial of new parts for the target card-search" in rig.last.stderr
    assert rig.unchanged()
    # No target file: the data partition in the phone's own storage (UFS, sdc) means vendor_boot
    rig.run("--update", check=True, FAKE_USERDATA="/dev/mapper/plinius-data",
            FAKE_LSBLK="plinius-data\\n`-sdc32\\n  `-sdc\\n")
    assert rig.part("vendor_boot_b") != rig.before["vendor_boot_b"]


def test_bad_card_target_is_refused(rig):
    # The earlier way (a base) is the cheapest path to the card's checks
    write(rig.conf / "base", b"an initrd.cpio.gz")
    for target, text in ((b"card not-a-uuid rom3", "bad PARTUUID"),
                         (b"card 01234567-89ab-cdef-0123-456789abcdef ../x", "bad entry"),
                         (b"card 01234567-89ab-cdef-0123-456789abcdef rom3", "(no card?)")):
        write(rig.conf / "target", target + b"\n")
        rig.run(check=False)
        assert text in rig.last.stderr
    assert rig.unchanged()


# --- a boot entry on the card: one zstd archive, the card's room -------------------------------

CARD_TARGET = b"card 01234567-89ab-cdef-0123-456789abcdef rom3\n"


def internal_ramdisks(rig, vendor, init=0, slots=("_a", "_b")):
    """The phone's own partitions with ramdisks of VENDOR and INIT bytes: the room lk gives a start
    from the card."""
    for s in slots:
        rig.set_part("vendor_boot" + s, vendor_boot([(b"V" * vendor, 1)]), VENDOR_PART)
        rig.set_part("init_boot" + s, init_boot(b"I" * init, total=INIT_PART - 64 * 1024), INIT_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}


def card_rig(rig):
    write(rig.conf / "target", CARD_TARGET)
    shutil.copytree(rig.offered, rig.conf / "confirmed")
    # The phone's own storage holds a ramdisk larger than the card's
    internal_ramdisks(rig, 400 * 1024)


def test_card_entry_is_one_zstd_archive_of_the_same_content(rig):
    from compression import zstd
    card_rig(rig)
    out = rig.t / "card-initrd"
    rig.run("--output", out, check=True)
    packed = out.read_bytes()
    assert packed[:4] == b"\x28\xb5\x2f\xfd"
    d = zstd.ZstdDecompressor()
    raw = d.decompress(packed)
    assert d.eof and d.unused_data == b""
    # The programs first, then the platform ramdisk, firmware, look and init_boot's archives unpacked
    programs = zstd.decompress(rig.programs.read_bytes())
    assert raw.startswith(programs)
    assert unlz4(PLATFORM) in raw and unlz4(rig.ut_init_rd) in raw
    assert b"60-plinius-look.conf" in raw
    assert "one zstd archive" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


def test_card_entry_larger_than_the_cards_room_is_not_written(rig):
    card_rig(rig)
    out = rig.t / "card-initrd"
    rig.run("--output", out, check=False, PLINIUS_CRYPT_MAX_RAMDISK=2000)
    assert "is larger than" in rig.last.stderr and "it is not written" in rig.last.stderr
    assert not out.exists()
    # The update of new parts as well: nothing confirmed, nothing written
    shutil.rmtree(rig.conf / "confirmed")
    rig.run("--update", check=False, PLINIUS_CRYPT_MAX_RAMDISK=2000)
    assert "it is not written" in rig.last.stderr
    assert not (rig.conf / "confirmed").exists() and rig.unchanged()


def test_card_entry_leaves_the_wallpaper_out_to_fit(rig):
    card_rig(rig)
    wallpaper = write(rig.t / "wallpaper.bin",
                      lvgl_xrgb(108, 240, lambda x, y: tuple(random.Random(x * 7 + y).randbytes(3))))
    out = rig.t / "card-initrd"
    rig.run("--output", out, check=True, FAKE_WALLPAPER=wallpaper)
    full = out.stat().st_size
    rig.run("--output", out, check=True, FAKE_WALLPAPER=wallpaper, PLINIUS_CRYPT_MAX_RAMDISK=full + 1024 - 1)
    assert "without it, the prompt shows the default one" in rig.last.stderr
    assert out.stat().st_size < full


def test_card_base_with_the_look_beyond_the_cards_room_is_not_written(rig):
    # The earlier lz4 base of an image before 25.11.2026: base and look no longer fit on the card
    write(rig.conf / "target", CARD_TARGET)
    base = write(rig.conf / "base", lz4_legacy(newc([("old", 0o100644, random.Random(5).randbytes(4000))])))
    out = rig.t / "card-initrd"
    rig.run("--output", out, check=False, PLINIUS_CRYPT_MAX_RAMDISK=base.stat().st_size + 1024 + 10)
    assert "it is not written" in rig.last.stderr and not out.exists()
    # With room the look goes behind the base, which the entry has to start with
    rig.run("--output", out, check=True)
    assert out.read_bytes().startswith(base.read_bytes())


# --- the earlier way: the look behind a base -----------------------------------------------------

def base_rig(rig):
    base_rd = b"CRYPT-RAMDISK-OF-OLD" * 900
    base = write(rig.conf / "base", vendor_boot([(base_rd, 1)]))
    rig.set_part("vendor_boot_b", base.read_bytes(), VENDOR_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    return base_rd


def test_look_behind_the_base(rig):
    base_rd = base_rig(rig)
    rig.run(check=True, PLINIUS_CRYPT_INIT_BOOT=rig.ut_init)
    rd = vendor_ramdisk(rig.part("vendor_boot_b"))
    assert rd.startswith(base_rd)
    files = {n for n, _, _ in parse_newc(unlz4(rd[len(base_rd):]))}
    assert "./etc/unl0kr.conf.d/60-plinius-look.conf" in files
    assert rig.part("init_boot_b") == rig.before["init_boot_b"]
    assert rig.part("vendor_boot_a") == rig.before["vendor_boot_a"]


def test_look_needs_a_vendor_boot_made_from_the_base(rig):
    base_rig(rig)
    rig.set_part("vendor_boot_b", vendor_boot([(b"SOMETHING ELSE" * 99, 1)]), VENDOR_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run(check=False, PLINIUS_CRYPT_INIT_BOOT=rig.ut_init)
    assert "was not made from" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


def test_look_counts_init_boots_ramdisk_too(rig):
    base_rd = base_rig(rig)
    limit = len(base_rd) + len(rig.ut_init_rd) + 1024 + 50  # no room for the look archive
    rig.run(check=False, PLINIUS_CRYPT_INIT_BOOT=rig.ut_init, PLINIUS_CRYPT_MAX_RAMDISK=limit)
    assert "is larger than" in rig.last.stderr
    assert rig.unchanged()


def test_look_refuses_a_base_cut_short(rig):
    base = vendor_boot([(b"CRYPT-RAMDISK-OF-OLD" * 900, 1)], bootconfig=b"androidboot.x=y\n" * 9)
    rig.set_part("vendor_boot_b", base, VENDOR_PART)
    write(rig.conf / "base", base[:len(base) - PAGE + 10])
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run(check=False, PLINIUS_CRYPT_INIT_BOOT=rig.ut_init)
    assert rig.unchanged()


def test_look_with_confirmed_parts_uses_them(rig):
    shutil.copytree(rig.offered, rig.conf / "confirmed")
    confirmed = rig.programs.read_bytes()
    # Offered parts changed meanwhile: a change of the look keeps the confirmed ones
    write(rig.offered / "programs.zst", zstd_pipe(b"even newer " * 100))
    rig.run(check=True)
    # ramdisk_files checks the ramdisk starts with these programs
    kept = write(rig.t / "confirmed-programs.zst", confirmed)
    assert "./etc/unl0kr.conf.d/60-plinius-look.conf" in ramdisk_files(
        rig, rig.part("vendor_boot_b"), programs=kept)
    assert rig.part("vendor_boot_a") == rig.before["vendor_boot_a"]


# --- the trial entry removed: plinius-bootcheck forgets it at once ---

def function(name):
    """The shell function NAME of halium-rebuild, as written there."""
    m = re.search(rf"^{name}\(\) {{\n.*?^}}\n", SCRIPT.read_text(), re.M | re.S)
    assert m, name
    return m.group(0)


def one_line(name):
    """The same for one written in a single line, or a variable (NAME=)."""
    m = re.search(rf"^{re.escape(name)}(?:\(\) {{ .* }}|.*)$", SCRIPT.read_text(), re.M)
    assert m, name
    return m.group(0)


def drop_trial(tmp_path, fake_bin, bootcheck="", **env):
    card = tmp_path / "card"
    (card / "db/entries").mkdir(parents=True)
    (card / "db/entries/plinius-crypt-trial.conf").write_text("title trial\n")
    (card / "plinius-crypt-trial").mkdir()
    (card / "plinius-crypt-trial/zImage").write_bytes(b"kernel")
    log = tmp_path / "order"
    # Each step notes whether the trial entry was still there when it ran
    note = f'echo "$0 $* $([[ -e {card}/db/entries/plinius-crypt-trial.conf ]] && echo there || echo gone)" >> {log}'
    fake_bin.stub("sync", note)
    fake_bin.stub("plinius-bootcheck", note + ("\n" + bootcheck if bootcheck else ""))
    script = "\n".join([
        "set -euo pipefail", "TRIAL=plinius-crypt-trial REAL=real",
        "log() { echo \"log: $*\" >&2; }", "have_card() { :; }", f"card_mount() {{ echo {card}; }}",
        "card_order() { :; }", "card_autostart() { :; }", "card_umount() { :; }",
        one_line("card_plain"), function("card_check"),
        function("bootcheck_forget"), function("card_drop_trial"), "card_drop_trial"])
    r = subprocess.run(["bash", "-c", script], env=fake_bin.env(isolated=True, **env),
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    steps = [line.split(" ", 1)[1] for line in log.read_text().splitlines()] if log.exists() else []
    return card, steps, r


def test_dropping_the_trial_entry_lets_bootcheck_forget_it(tmp_path, fake_bin):
    card, steps, _ = drop_trial(tmp_path, fake_bin)
    assert not (card / "db/entries/plinius-crypt-trial.conf").exists()
    assert not (card / "plinius-crypt-trial").exists()
    # The card written out first (bootcheck reads it past the mount), then forgotten
    assert steps == [f"-f {card} gone", "forget gone"]


def test_bootcheck_left_out_with_test_partitions_or_when_it_fails(tmp_path, fake_bin):
    _, steps, _ = drop_trial(tmp_path / "a", fake_bin, PLINIUS_CRYPT_PARTITIONS=tmp_path)
    assert all(not s.startswith("forget") for s in steps)
    _, _, r = drop_trial(tmp_path / "b", fake_bin, bootcheck="exit 1")
    assert "did not forget the removed entries" in r.stderr


# --- a card someone had in hand: symlinks on it lead nowhere -------------------------------------

OPTS = "nosymfollow,nodev,nosuid,noexec"
CARD_FUNCTIONS = ("have_card", "card_mount", "card_check", "card_umount", "card_order", "card_autostart",
                  "card_index", "card_drop_trial", "write_card_entry", "bootcheck_accept",
                  "bootcheck_forget")


class MenuCard:
    """The boot menu's file system as a directory, and a "phone" beside it whose files a planted
    link names. mount, findmnt and debugfs are stubs; block devices are plain files here."""

    def __init__(self, tmp_path, fake_bin):
        self.t, self.fake_bin = tmp_path, fake_bin
        self.root = tmp_path / "card"
        self.entries = self.root / "db/entries"
        self.entries.mkdir(parents=True)
        for name in ("real", "b-other", "plinius-crypt-trial"):
            (self.entries / f"{name}.conf").write_text(f"title {name}\n")
        (self.root / "db/last_index").write_bytes(b"2" + bytes(127))
        (self.root / "plinius-crypt-trial").mkdir()
        self.phone = tmp_path / "phone"
        self.phone.mkdir()
        self.secret = self.phone / "shadow"
        self.secret.write_text("user:secret\n")
        self.dev = tmp_path / "mmcblk0p1"
        self.dev.touch()
        fake_bin.stub("sync")
        fake_bin.stub("plinius-bootcheck")
        for tool in ("rmdir", "chown"):
            fake_bin.stub(tool, f'exec {shutil.which(tool)} "$@"')
        # debugfs lists the directory as it lies there
        fake_bin.stub("debugfs", f"""case "$*" in
*ls*) for f in "{self.entries}"/*; do echo "/1/100600/0/0/${{f##*/}}/1/"; done ;;
*stat*) [ -e "{self.entries}/real.conf" ] && echo "Inode: 12   Type: regular" ;; esac; exit 0""")

    def tree(self, top=None):
        top = top or self.root
        return {str(p.relative_to(top)): os.readlink(p) if p.is_symlink() else p.is_dir() or p.read_bytes()
                for p in sorted(top.rglob("*"))}

    def run(self, call, **env):
        script = "\n".join([
            "set -euo pipefail", "TRIAL=plinius-crypt-trial REAL=real", f'lib={self.t} lock={self.t}/lock mnt=""',
            'log() { echo "log: $*" >&2; }', 'die() { log "$*"; exit 1; }',
            f"card_dev() {{ echo {self.dev}; }}", f"card_root={self.t}/run/card",
            one_line("card_opts="), one_line("card_plain"), one_line("starts_with"), *map(function, CARD_FUNCTIONS)])
        for real, here in (("[[ -b $dev && $dev == /dev/mmcblk* ]]", "[[ -f $dev ]]"), ("[[ -b $dev ]]", "[[ -f $dev ]]"),
                           ("dev=/dev/disk/by-partuuid/$1", f"dev={self.dev}"),
                           ("/run/plinius-crypt-halium.", f"{self.t}/mnt.")):
            assert real in script, real
            script = script.replace(real, here)
        return subprocess.run(["bash", "-c", script + f"\ncard_root={self.t}/run/card\n" + call],
                              env=self.fake_bin.env(isolated=True, **env), capture_output=True, text=True, timeout=30)

    def mounted(self, options="rw,nosuid,nodev,noexec,relatime,nosymfollow"):
        self.fake_bin.stub("findmnt", f'[ "$3" = TARGET,OPTIONS ] || exit 1; echo "{self.root} {options}"')


@pytest.fixture
def menu(tmp_path, fake_bin):
    m = MenuCard(tmp_path, fake_bin)
    m.mounted()
    return m


def test_the_card_is_mounted_without_symlinks_and_device_files(menu):
    # Mounted elsewhere with the options (its own mount): used as it is
    r = menu.run("card_mount")
    assert r.returncode == 0 and r.stdout.strip() == str(menu.root), r.stderr
    # Not at all, or by Files (without nosymfollow and noexec): mounted once more
    menu.fake_bin.stub("mount")
    for stub in ("exit 1", f'[ "$3" = TARGET,OPTIONS ] && echo "{menu.root} rw,nosuid,nodev,relatime"; exit 1'):
        menu.fake_bin.stub("findmnt", stub)
        r = menu.run("card_mount")
        assert r.returncode == 0 and r.stdout.strip() == f"{menu.t}/run/card", r.stderr
        assert menu.fake_bin.calls("mount")[-1] == ["-t", "ext4", "-o", OPTS, str(menu.dev), f"{menu.t}/run/card"]
    assert not re.search(r"^\s*mount (?!.*\$card_opts)", SCRIPT.read_text(), re.M)


def test_a_card_without_the_boot_menu_is_none(menu):
    assert menu.run("have_card").returncode == 0
    # debugfs ends with 0 for a missing file as well
    (menu.entries / "real.conf").unlink()
    assert menu.run("have_card").returncode == 1


@pytest.mark.parametrize("name", ["real.conf", "plinius-previous.conf", "plinius-trial.conf", "z-other.conf"])
def test_sorting_the_menu_copies_no_file_of_the_phone(menu, name):
    # Even without the mount's nosymfollow and card_check: a link stays a link
    (menu.entries / name).unlink(missing_ok=True)
    (menu.entries / name).symlink_to(menu.secret)
    r = menu.run(f'card_order "{menu.root}"')
    assert r.returncode == 0, r.stderr
    assert os.readlink(menu.entries / name) == str(menu.secret)
    assert "secret" not in "".join(p.read_text() for p in menu.entries.iterdir() if not p.is_symlink())
    assert {p.name for p in menu.entries.iterdir()} == {"real.conf", "b-other.conf", "plinius-crypt-trial.conf", name}


def plant(menu, what):
    """A symlink into the phone's files (a pipe for "pipe") in the place of WHAT on the card"""
    path = menu.root / ("db/last_index" if what == "pipe" else what)
    if path.is_dir():
        shutil.rmtree(path)
        path.symlink_to(menu.phone)
        (menu.phone / "entries").mkdir()
        for place in (menu.phone, menu.phone / "entries"):
            (place / "real.conf").write_text("title real\n")
        return
    path.unlink(missing_ok=True)
    if what == "pipe":
        os.mkfifo(path)
    else:
        path.symlink_to(menu.secret)


PLANTED = ["db", "db/entries", "db/last_index", "db/entries/real.conf", "db/entries/plinius-previous.conf",
           "db/entries/plinius-trial.conf", "db/entries/plinius-crypt-trial.conf", "pipe"]


@pytest.mark.parametrize("what", PLANTED)
def test_a_refused_card_is_left_alone_and_the_trial_ends(menu, what):
    plant(menu, what)
    before = [p for p in sorted(menu.root.rglob("*"))], menu.tree(menu.phone)
    # The trial has ended: its caller goes on to forget it, as without a card
    r = menu.run("card_drop_trial; echo went on")
    assert r.returncode == 0 and r.stdout == "went on\n", r.stderr
    assert "the boot menu on the memory card is refused" in r.stderr
    assert ([p for p in sorted(menu.root.rglob("*"))], menu.tree(menu.phone)) == before
    assert menu.fake_bin.calls("plinius-bootcheck") == []


def test_the_trial_leaves_a_card_that_is_in_order(menu):
    # Files beside the ones it writes: links there go, nothing is written through them
    (menu.root / "db/last_index.new").symlink_to(menu.secret)
    r = menu.run("card_drop_trial")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in menu.entries.iterdir()) == ["b-other.conf", "real.conf"]
    assert (menu.root / "db/last_index").read_bytes() == b"1" + bytes(127)
    assert not (menu.root / "db/last_index.new").is_symlink() and menu.secret.read_text() == "user:secret\n"
    assert menu.fake_bin.calls("plinius-bootcheck") == [["forget"]]


def card_entry_rewritten(menu):
    (menu.t / "new").write_bytes(b"base and new look")
    (menu.t / "base").write_bytes(b"base")
    menu.fake_bin.stub("mount", f'[ "$2" = {OPTS} ] || exit 9; rmdir "$4"; ln -s "{menu.root}" "$4"')
    menu.fake_bin.stub("umount", 'rm "$1"; mkdir "$1"')
    return menu.run(f"write_card_entry 01234567-89ab-cdef-0123-456789abcdef rom3 {menu.t}/new {menu.t}/base start")


def test_the_ramdisk_of_an_entry_is_written_beside_no_link(menu):
    entry = menu.root / "rom3"
    entry.mkdir()
    (entry / "initrd.cpio.gz").write_bytes(b"base and old look")
    (entry / "initrd.cpio.gz.new").symlink_to(menu.secret)
    (entry / "initrd.cpio.gz.prev").symlink_to(menu.phone)
    r = card_entry_rewritten(menu)
    assert r.returncode == 0, r.stderr
    assert (entry / "initrd.cpio.gz").read_bytes() == b"base and new look"
    assert (entry / "initrd.cpio.gz.prev").read_bytes() == b"base and old look"
    assert not (entry / "initrd.cpio.gz.prev").is_symlink()
    assert [p.name for p in menu.phone.iterdir()] == ["shadow"] and menu.secret.read_text() == "user:secret\n"


@pytest.mark.parametrize("what", ["entry", "file"])
def test_an_entry_that_is_a_link_is_none(menu, what):
    elsewhere = menu.phone / "rom3"
    elsewhere.mkdir()
    (elsewhere / "initrd.cpio.gz").write_bytes(b"base and old look")
    if what == "entry":
        (menu.root / "rom3").symlink_to(elsewhere)
    else:
        (menu.root / "rom3").mkdir()
        (menu.root / "rom3/initrd.cpio.gz").symlink_to(elsewhere / "initrd.cpio.gz")
    r = card_entry_rewritten(menu)
    assert r.returncode == 1 and "no boot entry rom3" in r.stderr
    assert (elsewhere / "initrd.cpio.gz").read_bytes() == b"base and old look" and len(list(elsewhere.iterdir())) == 1


def refusing_card(rig):
    text = (rig.lib / "halium-rebuild").read_text()
    card = rig.t / "bad-card"
    (card / "db").mkdir(parents=True)
    (card / "db/entries").symlink_to(rig.t)
    stubs = f'have_card() {{ :; }}\ncard_mount() {{ echo "{card}"; }}\ncard_umount() {{ :; }}\n'
    (rig.lib / "halium-rebuild").write_text(text.replace("\ncase $mode in\n", "\n" + stubs + "case $mode in\n"))


def test_no_trial_with_a_refused_card(rig):
    refusing_card(rig)
    before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update")
    assert rig.last.returncode == 1 and "db/entries is no directory" in rig.last.stderr
    # Refused before anything: no trial, and nothing in the phone's storage to make room for one
    assert not (rig.conf / "trial").exists()
    assert {p.name: p.read_bytes() for p in rig.parts.iterdir()} == before


def test_a_refused_card_leaves_the_new_prompt_to_the_next_start(rig):
    script = (rig.lib / "halium-rebuild").read_text()
    # Tried again by hand after a failed trial: the retry is not forgotten with the refusal
    rig.run("--status", check=True)
    offered = re.search(r"offered: +(\S+)", rig.last.stdout).group(1)
    write(rig.conf / "failed", (offered + "\n").encode())
    refusing_card(rig)
    rig.run("--retry", check=False)
    assert "the next start tries again" in rig.last.stderr
    # Still the same card: the unit does not fail for it, and waits on
    for _ in range(2):
        rig.run("--boot", check=True)
        assert "waits for the next start without this card" in rig.last.stderr
        assert (rig.conf / "waiting").exists() and rig.unchanged() and rig.writes() == []
    # The card is out
    (rig.lib / "halium-rebuild").write_text(script)
    rig.run("--boot", check=True)
    assert rig.part("vendor_boot_b") != rig.before["vendor_boot_b"]
    assert not (rig.conf / "waiting").exists() and not (rig.conf / "failed").exists()


def test_a_trial_a_new_kernel_overtook_waits_for_a_card_in_order(rig):
    make_trial(rig)
    refusing_card(rig)
    write(rig.t / "kernel/installed", b"6.1.193-plinius105\n")
    write(rig.cmdline, b"androidboot.slot_suffix=_b\n")
    rig.run("--boot", check=True)
    assert "setting it up again" in rig.last.stderr and "waits for the next start" in rig.last.stderr
    assert (rig.conf / "waiting").exists() and not (rig.conf / "trial").exists() and rig.unchanged()


def test_a_good_trial_is_confirmed_with_a_card_refused_meanwhile(rig):
    make_trial(rig)
    refusing_card(rig)
    write(rig.cmdline, b"plinius.ramdisk=trial\n")
    write(rig.conf / "slot", b"_a\n")
    rig.run("--boot", check=True)
    assert "is refused" in rig.last.stderr and "confirmed and written to" in rig.last.stderr
    assert not (rig.conf / "trial").exists() and (rig.conf / "confirmed/programs.zst").exists()
    assert not (rig.conf / "failed").exists()


# --- the room lk gives a start: what vendor_boot and init_boot hold ------------------------------

def page_up(n):
    return (n + 4095) // 4096 * 4096


def test_card_entry_gets_the_room_of_the_phones_own_ramdisks(rig):
    card_rig(rig)
    out = rig.t / "card-initrd"
    rig.run("--output", out, check=True)
    need_room = out.stat().st_size + 1024
    # One slot holds less than the card's ramdisk needs with the bootconfig: the smaller one counts
    internal_ramdisks(rig, need_room - 4096 - 200, init=100, slots=("_b",))
    assert page_up(need_room - 4096 - 100) < need_room
    out.unlink()
    rig.run("--output", out, check=False)
    assert "is larger than" in rig.last.stderr and not out.exists()
    # One byte short of a page more: it fits
    internal_ramdisks(rig, need_room - 200, init=100, slots=("_b",))
    rig.run("--output", out, check=True)
    # Without the phone's partitions (not images there): CARD_MAX_RAMDISK
    for p in rig.parts.iterdir():
        p.write_bytes(b"\0" * 4096)
    rig.run("--output", out, check=True)
    rig.run("--output", out, check=False, PLINIUS_CRYPT_MAX_RAMDISK=2000)
    assert "is larger than 976 bytes" in rig.last.stderr


def test_card_base_gets_the_room_of_the_phones_own_ramdisks(rig):
    write(rig.conf / "target", CARD_TARGET)
    base = write(rig.conf / "base", lz4_legacy(newc([("old", 0o100644, random.Random(5).randbytes(4000))])))
    internal_ramdisks(rig, 100)
    out = rig.t / "card-initrd"
    rig.run("--output", out, check=False)
    assert "it is not written" in rig.last.stderr and not out.exists()
    internal_ramdisks(rig, base.stat().st_size + 8192)
    rig.run("--output", out, check=True)


# A fill size as the built-in one: 2 KiB below a page, room for the bootconfig behind it
FILL = 49 * 4096 - 2048


def filled(data):
    """What the kernel finds in a vendor_boot image DATA filled up with zeros: one zstd frame, then
    only zeros."""
    from compression import zstd
    rd = vendor_ramdisk(data)
    d = zstd.ZstdDecompressor()
    raw = d.decompress(rd)
    assert d.eof and d.unused_data.strip(b"\0") == b"" and len(d.unused_data) > 1000
    return raw


def test_ramdisk_in_the_phones_storage_is_filled_up(rig):
    rig.run("--update", check=True)
    plain = rig.part("vendor_boot_b")
    raw = unpacked(plain)
    rig.set_part("vendor_boot_b", rig.old_vendor, VENDOR_PART)
    rig.set_part("init_boot_b", rig.ut_init.read_bytes(), INIT_PART)
    shutil.rmtree(rig.conf / "confirmed")
    rig.run("--update", check=True, PLINIUS_CRYPT_RAMDISK_FILL=FILL + 3)
    vb, ib = rig.part("vendor_boot_b"), rig.part("init_boot_b")
    # Both ramdisks together as large as asked, to a multiple of 4; the same content
    total = len(vendor_ramdisk(vb)) + len(init_ramdisk(ib))
    assert total == FILL and init_ramdisk(ib) == EMPTY
    assert filled(vb) == raw
    m = re.search(r"ramdisk (\d+) bytes \(look \d+, parts \w+, one zstd archive of (\d+) bytes\)",
                  rig.last.stderr)
    assert int(m.group(1)) == FILL and int(m.group(2)) < 100000
    # A ramdisk larger than that is not cut: it stays as it is
    rig.run("--output", rig.t / "dry.img", check=True, PLINIUS_CRYPT_RAMDISK_FILL=1000)
    assert unpacked((rig.t / "dry.img").read_bytes()) == raw
    # The fill size from the environment only lowers the built-in one
    rig.run("--output", rig.t / "dry.img", check=False, PLINIUS_CRYPT_RAMDISK_FILL=10 ** 12,
            PLINIUS_CRYPT_MAX_RAMDISK=1000)
    assert f"ramdisk {20000768 - 2048} bytes" in rig.last.stderr and "is larger than" in rig.last.stderr


# A phone with a card: trials. The real have_card and card_trial_entry go to the card (debugfs,
# mount); here a card is there and the trial entry is the file trial-initrd.

def card_phone(rig):
    text = (rig.lib / "halium-rebuild").read_text()
    stubs = (f'have_card() {{ :; }}\ncard_check() {{ :; }}\ncard_umount() {{ :; }}\n'
             f'card_trial_entry() {{ cp "$2" "{rig.t}/trial-initrd"; echo "$1" > "{rig.t}/trial-slot"; }}\n')
    assert text.count("\ncase $mode in\n") == 1
    (rig.lib / "halium-rebuild").write_text(text.replace("\ncase $mode in\n", "\n" + stubs + "case $mode in\n"))


def old_confirmed(rig):
    """Confirmed parts with older, smaller programs than the offered ones."""
    shutil.copytree(rig.offered, rig.conf / "confirmed")
    shutil.copy(rig.lib / "boot-image", rig.conf / "confirmed/boot-image")
    small = zstd_pipe(b"confirmed programs " * 300)
    write(rig.conf / "confirmed/programs.zst", small)
    return small


def test_trial_larger_than_the_room_makes_room_with_the_confirmed_parts(rig):
    card_phone(rig)
    small = old_confirmed(rig)
    # The partitions hold the small old ramdisk: no room for the new one from the card
    rig.run("--update", check=True, PLINIUS_CRYPT_RAMDISK_FILL=FILL)
    assert "the confirmed" in rig.last.stderr and f"filled up to {FILL} bytes" in rig.last.stderr
    # vendor_boot_b: the confirmed parts, filled up; the trial set up with the offered ones
    vb = rig.part("vendor_boot_b")
    raw = filled(vb)
    from compression import zstd
    assert raw.startswith(zstd.decompress(small))
    assert len(vendor_ramdisk(vb)) + len(init_ramdisk(rig.part("init_boot_b"))) == FILL
    trial = rig.conf / "trial"
    assert (trial / "programs.zst").read_bytes() == rig.programs.read_bytes()
    assert filled((trial / "vendor_boot.img").read_bytes()).startswith(
        zstd.decompress(rig.programs.read_bytes()))
    initrd = (rig.t / "trial-initrd").read_bytes()
    assert len(initrd) == FILL and (rig.t / "trial-slot").read_text() == "_b\n"
    # The confirmed parts stay the confirmed ones
    assert (rig.conf / "confirmed/programs.zst").read_bytes() == small

    # The next trial fits into that room: the partitions stay as they are
    (rig.t / "trial-initrd").unlink()
    shutil.rmtree(trial)
    write(rig.offered / "programs.zst", zstd_pipe(random.Random(3).randbytes(30000)))
    before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run("--update", check=True, PLINIUS_CRYPT_RAMDISK_FILL=FILL)
    assert "the confirmed" not in rig.last.stderr
    assert {p.name: p.read_bytes() for p in rig.parts.iterdir()} == before
    assert (rig.t / "trial-initrd").stat().st_size == FILL and trial.is_dir()


def test_trial_without_room_and_without_confirmed_parts_is_not_tried(rig):
    card_phone(rig)
    rig.run("--update", check=False, PLINIUS_CRYPT_RAMDISK_FILL=FILL)
    assert "no confirmed parts can make room; it is not tried" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []
    assert not (rig.conf / "trial").exists() and not (rig.t / "trial-initrd").exists()


def test_trial_larger_than_the_filled_room_is_not_tried(rig):
    card_phone(rig)
    old_confirmed(rig)
    # Nothing filled up: the room made is only the confirmed ramdisk's, smaller than the new one
    rig.run("--update", check=False)
    assert "the confirmed" in rig.last.stderr
    assert rig.last.stderr.rstrip().endswith("it is not tried")
    assert not (rig.conf / "trial").exists() and not (rig.t / "trial-initrd").exists()


def test_trial_needs_the_images_in_the_partitions(rig):
    card_phone(rig)
    old_confirmed(rig)
    # vendor_boot_b passes the check of the UT build, but its room cannot be read: not tried
    text = (rig.lib / "halium-rebuild").read_text()
    (rig.lib / "halium-rebuild").write_text(
        text.replace("\ncase $mode in\n", "\ninternal_room() { return 1; }\ncase $mode in\n"))
    rig.run("--update", check=False, PLINIUS_CRYPT_RAMDISK_FILL=FILL)
    assert "hold no images, nothing is tried" in rig.last.stderr
    assert rig.unchanged() and not (rig.conf / "trial").exists()


# --- the scripts hook: a new halium-rebuild puts the ramdisk together anew -------------------------

# --- a phone without a UT build: its firmware's images as the base ------------------------------

def firmware_rig(rig, device=True, recovery=False):
    """The base of a phone without a UT build in base/ (one platform entry; init_boot with the
    start ramdisk), its partitions holding those images (the vbmeta block right behind
    vendor_boot's, as the firmware has it), and a device package naming files of its own.
    With recovery, the firmware's vendor_boot has a recovery ramdisk as well, as UT's has."""
    init = rig.ut_init.read_bytes()
    for f in ("vendor_boot.img", "init_boot.img"):
        (rig.boot / f).unlink()
    base_vendor = write(rig.boot / "base/vendor_boot.img", vendor_boot(
        [(PLATFORM, 1), (RECOVERY, 2)] if recovery else [(PLATFORM, 1)]))
    base_init = write(rig.boot / "base/init_boot.img", init)
    # The image's own images at the top level, with the programs: no base
    write(rig.boot / "vendor_boot.img", rig.build_vendor(rig.programs, ut=base_vendor))
    write(rig.boot / "init_boot.img", base_init.read_bytes())
    write(rig.boot / "device", b"phone\n")
    # An image is installed with one ramdisk in vendor_boot, however many the firmware's has
    v = (rig.boot / "vendor_boot.img" if recovery else base_vendor).read_bytes()
    rig.old_vendor = v
    rig.set_part("vendor_boot_b", v + VBMETA, VENDOR_PART, tail=footer(len(v), len(VBMETA)))
    rig.set_part("init_boot_b", base_init.read_bytes(), INIT_PART)
    rig.before = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    if not device:
        return {}
    dev, root = rig.t / "device", rig.t / "root"
    write(dev / "files", b"# the touch driver and its configuration\n"
                         b"/android/vendor_dlkm/lib/modules/ts.ko pocketarch/modules/ts.ko\n\n"
                         b"/vendor/firmware/ts-cfg.bin lib/firmware/ts-cfg.bin\n")
    write(dev / "prepare", b"device_prepare() { :; }\n")
    write(root / "android/vendor_dlkm/lib/modules/ts.ko", b"\x7fELF module")
    write(root / "vendor/firmware/ts-cfg.bin", b"CFG" * 10)
    return dict(POCKETARCH_CRYPT_DEVICE=dev, POCKETARCH_CRYPT_DEVICE_ROOT=root)


@pytest.mark.parametrize("recovery", [False, True])
def test_phone_without_a_ut_build_keeps_the_layout_of_its_image(rig, recovery):
    """recovery: the Edge 50 Neo's firmware, once taken for UT's and held to the room of its lk"""
    env = firmware_rig(rig, recovery=recovery)
    # The limit of the Plinius's lk does not count
    rig.run("--update", check=True, PLINIUS_CRYPT_MAX_RAMDISK=10000, **env)
    vb = rig.part("vendor_boot_b")
    rd = vendor_ramdisk(vb)
    # The programs in front of the platform ramdisk as they are, not one zstd archive of it all
    programs = rig.programs.read_bytes()
    at = len(programs) + (-len(programs) % 4)
    assert rd.startswith(programs) and rd[at:at + len(PLATFORM)] == PLATFORM
    files = {n: b for n, _, b in parse_newc(unlz4(rd[at + len(PLATFORM):]))}
    # The device package's files and steps instead of the vibration motor's firmware, then the look
    assert files["./pocketarch/modules/ts.ko"] == b"\x7fELF module"
    assert files["./lib/firmware/ts-cfg.bin"] == b"CFG" * 10
    assert files["./pocketarch/device"] == b"device_prepare() { :; }\n"
    assert "./lib/firmware/haptic_ram.bin" not in files
    assert files["./etc/unl0kr.conf.d/60-plinius-look.conf"] == b"[theme]\naccent=#123456\n"
    # init_boot: the start ramdisk as it was, the scripts with the unlock call and the parts behind
    ib = rig.part("init_boot_b")
    ird = init_ramdisk(ib)
    assert ird.startswith(rig.ut_init_rd) and len(ib) == INIT_PART
    behind = {n: b for n, _, b in parse_newc(unlz4(ird[len(rig.ut_init_rd):]))}
    assert "/plinius/unlock" in behind["./scripts/halium"].decode()
    assert behind["plinius/unlock"] == UNLOCK
    # The vbmeta block moved behind the longer image, the old images are kept
    voff, block = footer_vbmeta(vb)
    assert block == VBMETA and voff >= BI["layout"](vb[:PAGE])["end"]
    assert (rig.conf / "vendor_boot_b.prev").read_bytes() == rig.old_vendor
    assert re.search(r"vendor_boot \d+ and init_boot \d+ bytes", rig.last.stderr)
    assert (rig.conf / "confirmed/programs.zst").read_bytes() == programs
    # A new look later: the confirmed parts in the same layout, nothing else to write
    first = {p.name: p.read_bytes() for p in rig.parts.iterdir()}
    rig.run(check=True, **env)
    assert "vendor_boot_b is up to date" in rig.last.stderr
    assert {p.name: p.read_bytes() for p in rig.parts.iterdir()} == first


def test_phone_without_a_ut_build_needs_every_file_its_device_package_names(rig):
    env = firmware_rig(rig)
    (env["POCKETARCH_CRYPT_DEVICE_ROOT"] / "vendor/firmware/ts-cfg.bin").unlink()
    rig.run("--update", check=False, **env)
    assert "/vendor/firmware/ts-cfg.bin is missing, which the password prompt needs" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []
    for line in (b"/vendor/../etc/shadow lib/x\n", b"relative lib/x\n", b"/vendor/a /lib/x\n",
                 b"/vendor/a\n"):
        write(env["POCKETARCH_CRYPT_DEVICE"] / "files", line)
        rig.run("--update", check=False, **env)
        assert "not a file of the system and a path in the ramdisk" in rig.last.stderr, line
    assert rig.unchanged() and not (rig.conf / "confirmed").exists()


def test_phone_without_a_ut_build_has_no_boot_entry_on_a_card(rig):
    env = firmware_rig(rig)
    write(rig.conf / "target", CARD_TARGET)
    rig.run("--update", check=False, **env)
    assert "has no boot menu on a card" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == []


@pytest.mark.parametrize("args", [("--update", "--output"), ("--retry", "--output"), ("--output", "x", "--update")])
def test_no_option_is_ignored(rig, args):
    """--update with --output is no dry run: refused, before anything is written"""
    env = firmware_rig(rig)
    rig.run(*args, *([rig.t / "out"] if args[-1] == "--output" else []), check=False, **env)
    assert "one option only" in rig.last.stderr
    assert rig.unchanged() and rig.writes() == [] and not (rig.t / "out").exists()


def test_scripts_hook_also_follows_halium_rebuild():
    hook = (PKG / "pocketarch-crypt" / "96-plinius-crypt-scripts.hook").read_text()
    targets = re.findall(r"^Target = (\S+)$", hook, re.M)
    # and the files and steps of a phone's device package for the ramdisk
    assert targets == ["usr/lib/plinius-crypt/boot-image", "usr/lib/plinius-crypt/halium-rebuild",
                       "usr/lib/pocketarch-crypt/device/*"]
