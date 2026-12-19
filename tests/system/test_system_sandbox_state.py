"""Sandbox drop-ins of pocketarch-base and the directories they need writable.

ReadWritePaths= of a path that does not exist stops the service at the NAMESPACE step (status
226), every time it starts. A state directory the service's own package does not ship has to
come from StateDirectory=, which systemd creates on the first start of a new system.
"""
import pathlib
import re

import pytest

DEVICE = pathlib.Path(__file__).resolve().parents[2] / "pkgbuilds" / "plinius-device"
BASE = pathlib.Path(__file__).resolve().parents[2] / "pkgbuilds" / "pocketarch-base"

# Directories under /var/lib that are there before the service starts (checked with pacman -Qo on a
# newly installed phone, 26.11.2026): ofono-sailfish ships /var/lib/ofono, nfcd's tmpfiles.d makes
# /var/lib/nfcd. Everything else under /var/lib needs StateDirectory=; /var/lib/bluetooth is not
# shipped, bluetooth.service makes it only after bluebinder. tools/image-check.sh checks the
# same on the image itself (tools/unit-paths.py).
SHIPPED = {"/var/lib/nfcd", "/var/lib/ofono"}


def settings(path):
    """{key: [values]} of the [Service] section of a drop-in."""
    out = {}
    for line in path.read_text().splitlines():
        m = re.match(r"^(\w+)=(.*)$", line)
        if m:
            out.setdefault(m.group(1), []).append(m.group(2))
    return out


DROPINS = sorted(BASE.glob("*-sandbox.conf"))


def test_dropins_found():
    assert any(p.name == "biomd-sandbox.conf" for p in DROPINS)


@pytest.mark.parametrize("path", DROPINS, ids=lambda p: p.name)
def test_var_lib_paths_exist_on_a_new_system(path):
    conf = settings(path)
    writable = [p for v in conf.get("ReadWritePaths", []) for p in v.split()]
    missing = [p for p in writable if p.startswith("/var/lib/") and p not in SHIPPED]
    assert not missing, f"{path.name}: {missing} may not exist yet, use StateDirectory="


def test_biomd_gets_its_database_directory_from_systemd():
    conf = settings(BASE / "biomd-sandbox.conf")
    assert conf["StateDirectory"] == ["biomd"]
    assert conf["StateDirectoryMode"] == ["0700"]
    assert conf["ProtectSystem"] == ["strict"]


def test_bluebinder_gets_the_bluetooth_directory_from_systemd():
    # bluebinder runs before bluetooth.service, which makes /var/lib/bluetooth with the same mode
    conf = settings(BASE / "bluebinder-sandbox.conf")
    assert conf["StateDirectory"] == ["bluetooth"]
    assert conf["StateDirectoryMode"] == ["0700"]
    assert "ReadWritePaths" not in conf
    assert conf["ProtectSystem"] == ["strict"]


def test_preload_reads_only():
    # plinius-preload.service (own unit, sandbox in the file): reads world-readable files into the
    # page cache before the session, so it needs no capability and nothing writable
    conf = settings(DEVICE / "plinius-preload.service")
    assert conf["CapabilityBoundingSet"] == [""]
    assert conf["ProtectSystem"] == ["strict"] and conf["ProtectHome"] == ["yes"]
    assert conf["RestrictAddressFamilies"] == ["none"]
    assert conf["PrivateDevices"] == ["yes"] and conf["PrivateNetwork"] == ["yes"]
    assert not any(k.endswith("Paths") or k.endswith("Directory") for k in conf)


def test_preload_sandbox_does_not_delay_it():
    # It has to run right after local-fs.target. PrivateTmp=yes would order it after the /tmp
    # mount and systemd-tmpfiles-setup.service; "disconnected" needs neither.
    conf = settings(DEVICE / "plinius-preload.service")
    text = (DEVICE / "plinius-preload.service").read_text()
    assert "DefaultDependencies=no" in text and "After=local-fs.target" in text
    assert conf["PrivateTmp"] == ["disconnected"]
    assert conf["Type"] == ["exec"]


def test_ofono_sailfish_ships_its_directory_as_ofono_leaves_it():
    # aid_radio (plinius-android.sysusers) and 700, as on the phone once oFono has run; with
    # root and 755 pacman warns about the difference at every update
    sysusers = (DEVICE / "plinius-android.sysusers").read_text().split()
    assert sysusers[sysusers.index("aid_radio") + 1] == "1001"
    pkgbuild = (DEVICE.parent / "ofono-sailfish" / "PKGBUILD").read_text()
    assert 'install -dm700 -o 1001 -g 1001 "$pkgdir/var/lib/ofono"' in pkgbuild
    assert pkgbuild.index("make DESTDIR") < pkgbuild.index('"$pkgdir/var/lib/ofono"')
