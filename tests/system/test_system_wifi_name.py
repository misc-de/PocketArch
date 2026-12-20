# 10-pocketarch-wifi-name.link (pocketarch-base): Wi-Fi interfaces keep the kernel's name (wlan0),
# which Android in the Halium container and the saved connections expect; a Wi-Fi chip on PCIe would
# otherwise be renamed after its path (wlp1s0). Checked against systemd's own 99-default.link: only
# the renaming differs, and only for Wi-Fi.

import configparser
import re
from pathlib import Path

import pytest

from conftest import PKG

LINK = PKG / "pocketarch-base" / "10-pocketarch-wifi-name.link"
PKGBUILD = PKG / "pocketarch-base" / "PKGBUILD"
SYSTEMD_DEFAULT = Path("/usr/lib/systemd/network/99-default.link")


def parse(path):
    c = configparser.ConfigParser(interpolation=None, strict=True)
    c.optionxform = str
    c.read_string(path.read_text())
    return {s: dict(c[s]) for s in c.sections()}


def test_matches_wifi_only():
    assert parse(LINK)["Match"] == {"Type": "wlan"}


def test_no_rename_and_no_name_of_its_own():
    link = parse(LINK)["Link"]
    # An empty policy and no Name=: udev leaves the kernel's name
    assert link["NamePolicy"] == ""
    assert "Name" not in link


def test_otherwise_as_systemds_default():
    if not SYSTEMD_DEFAULT.exists():
        pytest.skip("no systemd 99-default.link on this host")
    default = parse(SYSTEMD_DEFAULT)["Link"]
    ours = parse(LINK)["Link"]
    assert {k: v for k, v in ours.items() if k != "NamePolicy"} == \
        {k: v for k, v in default.items() if k != "NamePolicy"}


def test_read_before_the_default_and_installed_where_udev_looks():
    # udev takes the first matching .link file in lexical order
    assert LINK.name < SYSTEMD_DEFAULT.name
    pkgbuild = PKGBUILD.read_text()
    assert re.search(r"^\s*10-pocketarch-wifi-name\.link$", pkgbuild, re.M)
    assert 'install -Dm644 10-pocketarch-wifi-name.link -t "$pkgdir/usr/lib/systemd/network"' in pkgbuild
