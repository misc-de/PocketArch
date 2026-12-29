# pocketarch-dynparts (lxc-android-halium): the logical partitions of the slot the phone started
# from. A small super partition is made here in liblp's format, one table per slot, and a stand-in
# for dmsetup writes down what it is called with.

import hashlib
import os
import struct

import pytest

from conftest import PKG, load_script

SCRIPT = PKG / "lxc-android-halium/pocketarch-dynparts"
SIZE, COUNT = 4096, 3


@pytest.fixture
def dynparts():
    return load_script(SCRIPT)


def table(partitions):
    """One table: partitions as {name: [(sectors, type, first, source)]}."""
    entries, extents = b"", b""
    first = 0
    for name, parts in partitions.items():
        entries += struct.pack("<36sIIII", name.encode(), 1, first, len(parts), 0)
        for part in parts:
            extents += struct.pack("<QIQI", *part)
        first += len(parts)
    tables = entries + extents
    rest = (struct.pack("<I", len(tables)) + hashlib.sha256(tables).digest()
            + struct.pack("<12I", 0, len(partitions), 52, len(entries), first, 24, *[0] * 6))
    start = struct.pack("<IHHI", 0x414C5030, 10, 0, 128)
    checksum = hashlib.sha256(start + bytes(32) + rest).digest()
    return start + checksum + rest + tables


def geometry():
    start, rest = struct.pack("<II", 0x616C4467, 52), struct.pack("<III", SIZE, COUNT, 4096)
    return start + hashlib.sha256(start + bytes(32) + rest).digest() + rest


SLOT_A = {"system_a": [(8, 0, 2048, 0)], "vendor_a": [(16, 0, 4096, 0)]}
SLOT_B = {"system_b": [(8, 0, 8192, 0)], "vendor_b": [(16, 0, 9000, 0), (4, 1, 0, 0), (8, 0, 7000, 0)],
          "vendor_b-cow": [(8, 0, 1, 0)], "odm_b": []}


@pytest.fixture
def phone(dynparts, tmp_path, monkeypatch):
    class Phone:
        super = tmp_path / "super"
        log = tmp_path / "dmsetup.log"
        mapper = tmp_path / "mapper"

        def write(self, offset, data):
            with open(self.super, "r+b") as f:
                f.seek(offset)
                f.write(data)

        def slot(self, bootconfig="", cmdline=""):
            (tmp_path / "bootconfig").write_text(bootconfig)
            (tmp_path / "cmdline").write_text(cmdline)

        def run(self, *args):
            return dynparts.main([*args, str(self.super)])

        def dmsetup(self, script):
            tool = tmp_path / "bin/dmsetup"
            tool.parent.mkdir(exist_ok=True)
            tool.write_text("#!/bin/sh\n" + script)
            tool.chmod(0o755)

    p = Phone()
    p.mapper.mkdir()
    p.super.write_bytes(bytes(4096 * 3 + 2 * COUNT * SIZE))
    p.write(4096, geometry())
    p.write(8192, geometry())
    for copy in range(2):
        for i, partitions in enumerate((SLOT_A, SLOT_B)):
            p.write(12288 + (copy * COUNT + i) * SIZE, table(partitions))
    p.dmsetup(f'echo "$DM_DISABLE_UDEV $*" >> {p.log}; cat >> {p.log}\n'
              f'for n; do :; done; : > "{p.mapper}/$n"\n')
    monkeypatch.setenv("PATH", f"{tmp_path}/bin:{os.environ['PATH']}")
    monkeypatch.setattr(dynparts, "MAPPER", str(p.mapper))
    find = dynparts.active_slot
    monkeypatch.setattr(dynparts, "active_slot",
                        lambda: find(str(tmp_path / "bootconfig"), str(tmp_path / "cmdline")))
    p.slot('androidboot.mode = "normal"\nandroidboot.slot_suffix = "_b"\n')
    return p


def test_the_partitions_of_slot_b_are_mapped_read_only_without_udev(phone):
    assert phone.run() == 0
    dev = phone.super
    # DM_DISABLE_UDEV: udevd starts later, and dmsetup would wait for it for ever. No -cow, and
    # nothing for a partition without content
    assert phone.log.read_text() == (
        f"1 create --readonly system_b\n0 8 linear {dev} 8192\n"
        f"1 create --readonly vendor_b\n0 16 linear {dev} 9000\n16 4 zero\n20 8 linear {dev} 7000\n")


def test_what_the_ramdisk_has_mapped_stays(phone):
    phone.slot(cmdline="quiet androidboot.slot_suffix=_a root=/dev/x")
    for name in SLOT_A:
        (phone.mapper / name).touch()
    assert phone.run() == 0
    assert not phone.log.exists()


def test_a_phone_without_slots_or_without_super(phone):
    phone.slot(cmdline="quiet")
    assert phone.run() == 0
    phone.slot(cmdline="androidboot.slot_suffix=_b")
    phone.super.unlink()
    assert phone.run() == 0
    assert not phone.log.exists()


def test_without_bootconfig(dynparts, tmp_path):
    (tmp_path / "cmdline").write_text("androidboot.slot_suffix=_b\n")
    assert dynparts.active_slot(str(tmp_path / "none"), str(tmp_path / "cmdline")) == "_b"


def test_print_maps_nothing(phone, capsys):
    assert phone.run("--print") == 0
    assert capsys.readouterr().out.startswith(f"system_b\n0 8 linear {phone.super} 8192\nvendor_b\n")
    assert not phone.log.exists()


def test_the_copies_where_the_first_ones_are_damaged(phone):
    phone.write(4096 + 40, b"\xff")
    phone.write(12288 + SIZE + 200, b"\xff")
    assert phone.run() == 0
    assert "create --readonly vendor_b" in phone.log.read_text()


@pytest.mark.parametrize("where,problem", [
    ([4096 + 40, 8192 + 40], "no super partition"),
    ([12288 + (c * COUNT + 1) * SIZE for c in range(2)], "no table"),
    ([12288 + (c * COUNT + 1) * SIZE + 100 for c in range(2)], "the header's checksum is wrong"),
    ([12288 + (c * COUNT + 1) * SIZE + 200 for c in range(2)], "the tables' checksum is wrong"),
])
def test_a_damaged_super_maps_nothing(phone, capsys, where, problem):
    for offset in where:
        phone.write(offset, b"\xff")
    assert phone.run() == 1
    assert problem in capsys.readouterr().err
    assert not phone.log.exists()


@pytest.mark.parametrize("partitions,problem", [
    ({"vendor_b": [(8, 7, 0, 0)]}, "a kind of extent"),
    ({"vendor_b": [(8, 0, 0, 1)]}, "a kind of extent"),
])
def test_an_extent_that_is_not_known(phone, capsys, partitions, problem):
    phone.write(12288 + SIZE, table(partitions))
    assert phone.run() == 1
    assert problem in capsys.readouterr().err


def test_a_partition_without_its_extents(dynparts):
    data = bytearray(table(SLOT_B))
    data[128 + 36 + 8:128 + 36 + 12] = struct.pack("<I", 99)
    data[48:80] = hashlib.sha256(data[128:]).digest()
    data[12:44] = hashlib.sha256(data[:12] + bytes(32) + data[44:128]).digest()
    with pytest.raises(dynparts.BadTable, match="without its extents"):
        dynparts.parse(bytes(data))


def test_a_super_that_ends_early_and_a_slot_without_a_table(dynparts, phone):
    with open(phone.super, "rb") as f, pytest.raises(dynparts.BadTable, match="no table for slot 3"):
        dynparts.read_table(f, 3)
    phone.super.write_bytes(bytes(100))
    assert phone.run() == 1


def test_dmsetup_that_fails_makes_no_node_or_hangs(dynparts, phone, monkeypatch, capsys):
    phone.dmsetup("exit 1\n")
    assert phone.run() == 1
    phone.dmsetup("exit 0\n")
    assert phone.run() == 1
    assert "vendor_b: not mapped" in capsys.readouterr().err
    real = dynparts.subprocess.run
    monkeypatch.setattr(dynparts.subprocess, "run", lambda *a, **k: real(*a, **{**k, "timeout": 0.2}))
    phone.dmsetup("exec sleep 5\n")
    assert phone.run() == 1


def test_it_runs_before_the_partitions_are_mounted():
    conf = (PKG / "lxc-android-halium/dynparts.conf").read_text()
    assert "\nExecStartPre=-/usr/lib/lxc-android-halium/pocketarch-dynparts\n" in conf
    pkgbuild = (PKG / "lxc-android-halium/PKGBUILD").read_text()
    assert "mount-android-partitions.service.d/10-dynparts.conf" in pkgbuild
