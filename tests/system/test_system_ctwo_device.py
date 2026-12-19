# The files of ctwo-device (Motorola Edge 50 Ultra): panel data, scale, boot chain list, the vendor
# nodes' rules and the users they name. The values themselves come from the phone (Android's
# display service, /dev/block/by-name); these tests keep them consistent with each other.

import configparser
import json
import re

from conftest import PKG

CTWO = PKG / "ctwo-device"


def ini(path):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(path.read_text())
    return parser


def test_panel_matches_the_display():
    panel = json.loads((CTWO / "display-panel.json").read_text())
    assert (panel["x-res"], panel["y-res"]) == (1220, 2712)
    # 449 dpi as Android reports it: 1220 px are 69 mm, 2712 px 154 mm
    assert round(panel["x-res"] / 449.101 * 25.4) == panel["width"]
    assert round(panel["y-res"] / 447.303 * 25.4) == panel["height"]
    (cutout,) = panel["cutouts"]
    x0, y0, x1, y1, x2 = map(int, re.fullmatch(r"M (\d+) (\d+) H (\d+) V (\d+) H (\d+) Z",
                                                cutout["path"]).groups())
    # The camera in the middle of the top edge, inside the panel
    assert y0 == 0 and x0 == x2 and 0 < x0 < x1 <= panel["x-res"] and 0 < y1 < panel["y-res"] / 10
    assert abs((x0 + x1) / 2 - panel["x-res"] / 2) <= 1
    assert 0 < panel["border-radius"] < panel["x-res"] / 4


def test_scale_is_the_settings_150_percent_in_protocol_steps():
    scale = float(ini(CTWO / "phoc.ini")["output:DSI-1"]["scale"])
    base = float(ini(CTWO / "device.conf")["Display"]["ScaleBase"])
    assert abs(scale - base * 1.5) < 1e-9
    # wp-fractional-scale-v1 counts in 120ths
    assert (scale * 120).is_integer()


def test_processor_named():
    assert "Snapdragon" in ini(CTWO / "device.conf")["Device"]["Processor"]


def test_bootcheck_list_judges_the_active_slot_only():
    lines = [l for l in (CTWO / "bootcheck.list").read_text().splitlines() if l and not l.startswith("#")]
    assert lines and all(re.fullmatch(r"/dev/disk/by-partlabel/[a-z_]+@slot", l) for l in lines)
    names = [l.split("/")[-1][:-len("@slot")] for l in lines]
    assert len(names) == len(set(names))
    # The first loader stage and the Android boot partitions
    assert {"xbl", "abl", "boot", "init_boot", "vendor_boot", "vbmeta"} <= set(names)


def test_every_user_of_the_rules_exists():
    rules = (CTWO / "70-ctwo-android.rules").read_text()
    used = set(re.findall(r'(?:OWNER|GROUP)="(aid_\w+)"', rules))
    defined = set(re.findall(r"^u (aid_\w+) \d+ ", (CTWO / "ctwo-android.sysusers").read_text(), re.M))
    assert used and used <= defined
    # The OEM IDs Motorola's ueventd.rc uses
    assert {"aid_oem_2901", "aid_oem_2902", "aid_oem_2905"} <= defined


def test_no_hypervisor_node_for_everyone():
    rules = (CTWO / "70-ctwo-android.rules").read_text()
    for node in ("gunyah", "hab"):
        (line,) = [l for l in rules.splitlines() if f'KERNEL=="{node}"' in l]
        assert 'MODE="0660"' in line
    # The GPU stays open: every app draws on it through libhybris
    assert re.search(r'KERNEL=="kgsl-3d0".*MODE="0666"', rules)


def test_binder_protocol_of_halium_16():
    assert re.search(r"^ApiLevel=36$", (CTWO / "50-ctwo.gbinder.conf").read_text(), re.M)


def test_installed_where_the_shared_packages_look():
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    for line in ('install -Dm644 device.conf -t "$pkgdir/usr/share/plinius"',
                 'install -Dm644 display-panel.json -t "$pkgdir/usr/share/plinius"',
                 'install -Dm644 bootcheck.list "$pkgdir/usr/lib/plinius-bootcheck.d/ctwo.list"',
                 'install -Dm644 phoc.ini -t "$pkgdir/etc/phosh"',
                 'ln -s hybris_gbm.so "$pkgdir/usr/lib/gbm/msm_gbm.so"'):
        assert line in pkgbuild
    plinius = (PKG / "plinius-device" / "PKGBUILD").read_text()
    assert '"$pkgdir/usr/lib/plinius-bootcheck.d/ansuz.list"' in plinius
    assert 'install -Dm644 display-panel.json -t "$pkgdir/usr/share/plinius"' in plinius
