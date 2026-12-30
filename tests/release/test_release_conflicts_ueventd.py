# tools/check-conflicts.py (file conflicts of our packages with ALARM) and tools/ueventd2udev.py
# (udev rules from a vendor ueventd.rc), on synthetic inputs.

import io
import subprocess
import sys
import tarfile

import pytest

from conftest import TOOLS, load_script
from release_sim import desc_text, write_db, write_tar

CONFLICTS = TOOLS / "check-conflicts.py"
UEVENTD = TOOLS / "ueventd2udev.py"


@pytest.fixture
def dbdir(tmp_path):
    d = tmp_path / "db"
    write_db(d / "core.files.tar.gz", {
        "systemd-259.1-1": {"FILES": ["usr/", "usr/lib/", "usr/lib/systemd/systemd"]},
        "gnome-control-center-51.1-1": {"FILES": ["usr/bin/gnome-control-center"]}}, member="files")
    write_db(d / "extra.files.tar.gz", {
        "phosh-0.57.0-1": {"FILES": ["usr/bin/phosh", "usr/share/phosh/"]}}, member="files")
    # no alarm repo (x86_64 preview): skipped
    return d


def files_db(path, entries):
    """A .files database as the mirrors have it: desc and files of each entry =
    {"name-ver-rel": (desc fields, files)}."""
    with tarfile.open(path, "w:gz") as t:
        for entry, (desc, files) in entries.items():
            # The mirrors' databases keep %CONFLICTS% in depends
            depends = {"CONFLICTS": desc.pop("CONFLICTS")} if "CONFLICTS" in desc else {}
            for member, text in (("desc", desc_text(desc)), ("depends", desc_text(depends)),
                                 ("files", desc_text({"FILES": files}))):
                data = text.encode()
                info = tarfile.TarInfo(f"{entry}/{member}")
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))


def pkg(tmp_path, name, files, conflicts=(), provides=()):
    info = (f"pkgname = {name}\npkgver = 1-1\n" + "".join(f"conflict = {c}\n" for c in conflicts)
            + "".join(f"provides = {p}\n" for p in provides))
    members = {".PKGINFO": info, ".MTREE": "x", "usr/": None}
    members.update({f: "content" for f in files})
    return write_tar(tmp_path / f"{name}-1-1-aarch64.pkg.tar.zst", members)


def run(*args):
    return subprocess.run([sys.executable, str(CONFLICTS), *map(str, args)], capture_output=True,
                          text=True, timeout=30)


def test_alarm_files_maps_paths_to_packages(dbdir):
    cc = load_script(CONFLICTS)
    owner, conflicts = cc.alarm_files(str(dbdir))
    assert owner == {"usr/lib/systemd/systemd": ["core/systemd-259.1-1"],
                     "usr/bin/gnome-control-center": ["core/gnome-control-center-51.1-1"],
                     "usr/bin/phosh": ["extra/phosh-0.57.0-1"]}
    assert conflicts == {}


def test_conflict_reported(dbdir, tmp_path):
    p = pkg(tmp_path, "phosh-extra", ["usr/bin/phosh", "usr/bin/own"])
    r = run(dbdir, p)
    assert r.returncode == 1
    assert r.stdout.splitlines() == [
        "phosh-extra-1-1-aarch64.pkg.tar.zst: usr/bin/phosh  <->  extra/phosh-0.57.0-1",
        "1 conflict(s)"]


def test_declared_conflicts_are_replaced_on_purpose(dbdir, tmp_path):
    p = pkg(tmp_path, "pocketarch-gnome-control-center", ["usr/bin/gnome-control-center"],
            conflicts=["gnome-control-center>=1", "phosh<1:9"])
    q = pkg(tmp_path, "pocketarch-phosh", ["usr/bin/phosh"], conflicts=["phosh"])
    r = run(dbdir, p, q)
    assert r.returncode == 0, r.stdout
    assert r.stdout.strip() == "0 conflict(s)"


def test_a_stand_in_replaces_the_package_of_its_own_name(dbdir, tmp_path):
    p = pkg(tmp_path, "phosh", ["usr/bin/phosh", "usr/bin/gnome-control-center"])
    r = run(dbdir, p)
    assert r.returncode == 1
    assert r.stdout.splitlines()[0].endswith("<->  core/gnome-control-center-51.1-1")
    assert r.stdout.splitlines()[-1] == "1 conflict(s)"


def test_every_owner_of_a_path_counts_and_their_own_conflicts(tmp_path):
    """Two ALARM packages with the same file (power-profiles-daemon, tuned-ppd): each is checked.
    One that conflicts with what our package provides is never installed next to it."""
    d = tmp_path / "db"
    d.mkdir()
    service = "usr/share/dbus-1/system-services/org.freedesktop.UPower.PowerProfiles.service"
    files_db(d / "extra.files.tar.gz", {
        "power-profiles-daemon-0.30-1": ({"NAME": "power-profiles-daemon"}, [service]),
        "tuned-ppd-2.29.0-1": ({"NAME": "tuned-ppd", "CONFLICTS": ["power-profiles-daemon>=0.1"],
                                "PROVIDES": "power-profiles-daemon"}, [service]),
        "tlp-pd-1.11.0-1": ({"NAME": "tlp-pd", "CONFLICTS": "power-profiles-daemon"}, [service]),
        "other-ppd-1-1": ({"NAME": "other-ppd"}, [service])})
    p = pkg(tmp_path, "pocketarch-powerhint", [service], conflicts=["power-profiles-daemon"],
            provides=["power-profiles-daemon=0.30"])
    r = run(d, p)
    assert r.returncode == 1
    assert r.stdout.splitlines() == [
        f"pocketarch-powerhint-1-1-aarch64.pkg.tar.zst: {service}  <->  extra/other-ppd-1-1",
        "1 conflict(s)"]
    # Without what it provides, tuned-ppd's conflict does not name it
    q = pkg(tmp_path, "pocketarch-powerhint", [service], conflicts=["power-profiles-daemon"])
    assert "extra/tuned-ppd-2.29.0-1" in run(d, q).stdout


def test_directories_and_metadata_never_conflict(dbdir, tmp_path):
    p = pkg(tmp_path, "x", ["usr/share/phosh/x"])
    assert run(dbdir, p).returncode == 0


def test_usage(dbdir):
    r = run(dbdir)
    assert r.returncode == 1 and "Usage" in r.stderr


# --- ueventd2udev ---------------------------------------------------------------------------------

UEVENTD_RC = """\
# vendor ueventd.rc
/dev/wmtWifi              0660   wifi       wifi
/dev/stpbt                0660   bluetooth  radio
/dev/block/by-name/nvram  0660   root       system
/dev/dri/card0            0666   system     graphics
/dev/hidraw*              0660   system     system
/dev/ttyMT*               0660   radio      radio
/dev/rtc0                 0660   system     system
/dev/ccci_fs              0660   radio      radio
/dev/ccci_fs              0660   radio      radio
/dev/video/m4u            0666   media      camera
/sys/devices/platform/x  enable  0660  system system
"""


def test_rules_for_vendor_nodes(tmp_path):
    rc = tmp_path / "ueventd.rc"
    rc.write_text(UEVENTD_RC)
    r = subprocess.run([sys.executable, str(UEVENTD), str(rc)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    rules = [l for l in r.stdout.splitlines() if not l.startswith("#")]
    assert rules == [
        'ACTION=="add|change", KERNEL=="wmtWifi", OWNER="aid_wifi", GROUP="aid_wifi", MODE="0660"',
        'ACTION=="add|change", KERNEL=="stpbt", OWNER="aid_bluetooth", GROUP="aid_radio", MODE="0660"',
        'ACTION=="add|change", KERNEL=="ttyMT*", OWNER="aid_radio", GROUP="aid_radio", MODE="0660"',
        'ACTION=="add|change", KERNEL=="ccci_fs", OWNER="aid_radio", GROUP="aid_radio", MODE="0660"',
        'ACTION=="add|change", SUBSYSTEM=="video", KERNEL=="m4u", OWNER="aid_media", '
        'GROUP="aid_camera", MODE="0666"']


def test_root_stays_root(tmp_path):
    u = load_script(UEVENTD)
    assert list(u.rules(["/dev/x 0600 root system\n"])) == [
        'ACTION=="add|change", KERNEL=="x", OWNER="root", GROUP="aid_system", MODE="0600"']


def test_hypervisor_nodes_for_owner_and_group_only():
    # Every user could start virtual machines through them; the GPU stays open, apps draw on it
    u = load_script(UEVENTD)
    assert list(u.rules(["/dev/gunyah 0666 root root\n", "/dev/hab 0666 system system\n",
                         "/dev/kgsl-3d0 0666 system system\n"])) == [
        'ACTION=="add|change", KERNEL=="gunyah", OWNER="root", GROUP="root", MODE="0660"',
        'ACTION=="add|change", KERNEL=="hab", OWNER="aid_system", GROUP="aid_system", MODE="0660"',
        'ACTION=="add|change", KERNEL=="kgsl-3d0", OWNER="aid_system", GROUP="aid_system", MODE="0666"']


def test_unknown_android_id_stops(tmp_path):
    rc = tmp_path / "ueventd.rc"
    rc.write_text("/dev/x 0660 nosuchuser system\n")
    r = subprocess.run([sys.executable, str(UEVENTD), str(rc)], capture_output=True, text=True)
    assert r.returncode == 1 and "unknown Android ID" in r.stderr


def test_sysusers_has_every_aid_but_root():
    r = subprocess.run([sys.executable, str(UEVENTD), "--sysusers"], capture_output=True, text=True)
    users = [l for l in r.stdout.splitlines() if l.startswith("u ")]
    assert 'u aid_wifi 1010 "Android wifi" - -' in users
    assert not any(" root " in l or "aid_root" in l for l in users)
    u = load_script(UEVENTD)
    assert len(users) == len(u.AIDS) - 1


# Qualcomm vendors give nodes to OEM IDs and to drmrpc and uwb
def test_oem_and_qualcomm_ids(tmp_path):
    u = load_script(UEVENTD)
    assert list(u.rules(["/dev/diag 0660 system oem_2901\n", "/dev/uwb0 0660 uwb uwb\n",
                         "/dev/qseecom 0660 system drmrpc\n", "/dev/x 0660 oem_5000 system\n"])) == [
        'ACTION=="add|change", KERNEL=="diag", OWNER="aid_system", GROUP="aid_oem_2901", MODE="0660"',
        'ACTION=="add|change", KERNEL=="uwb0", OWNER="aid_uwb", GROUP="aid_uwb", MODE="0660"',
        'ACTION=="add|change", KERNEL=="qseecom", OWNER="aid_system", GROUP="aid_drmrpc", MODE="0660"',
        'ACTION=="add|change", KERNEL=="x", OWNER="aid_oem_5000", GROUP="aid_system", MODE="0660"']
    assert u.aid("uwb") == 1083 and u.aid("drmrpc") == 1026 and u.aid("oem_2999") == 2999


@pytest.mark.parametrize("name", ["oem_3000", "oem_2899", "oem_", "oem_29a1", "oem_6000"])
def test_oem_ids_outside_the_ranges_stop(name):
    u = load_script(UEVENTD)
    assert u.aid(name) is None
    with pytest.raises(SystemExit):
        list(u.rules([f"/dev/x 0660 system {name}\n"]))


def test_sysusers_with_the_oem_ids_of_a_ueventd(tmp_path):
    rc = tmp_path / "ueventd.rc"
    rc.write_text("/dev/b 0660 system oem_2905\n/dev/a 0660 oem_2901 oem_2905\n/dev/c 0660 radio radio\n"
                  "# /dev/d 0660 oem_2950 system\n")
    r = subprocess.run([sys.executable, str(UEVENTD), "--sysusers", str(rc)], capture_output=True, text=True)
    users = [l for l in r.stdout.splitlines() if l.startswith("u ")]
    assert users[-2:] == ['u aid_oem_2901 2901 "Android oem_2901" - -', 'u aid_oem_2905 2905 "Android oem_2905" - -']
    assert len(users) == len(load_script(UEVENTD).AIDS) + 1


# Motorola names some IDs of the OEM ranges in vendor/etc/group (Edge 50 Neo: vendor_bridge_rw 5001)
def test_named_vendor_ids_from_the_vendors_group(tmp_path):
    rc = tmp_path / "ueventd.rc"
    rc.write_text("/dev/ccci_ciq 0660 system vendor_bridge_rw\n/dev/c 0660 radio radio\n")
    group = tmp_path / "group"
    group.write_text("# vendor groups\nvendor_bridge_rw::5001:\n\nvendor_tcmd::5104:\n")
    r = subprocess.run([sys.executable, str(UEVENTD), str(rc)], capture_output=True, text=True)
    assert r.returncode == 1 and "unknown Android ID in: /dev/ccci_ciq" in r.stderr
    r = subprocess.run([sys.executable, str(UEVENTD), "--group", str(group), str(rc)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert ('ACTION=="add|change", KERNEL=="ccci_ciq", OWNER="aid_system", GROUP="aid_vendor_bridge_rw", '
            'MODE="0660"') in r.stdout.splitlines()
    r = subprocess.run([sys.executable, str(UEVENTD), "--sysusers", "--group", str(group), str(rc)],
                       capture_output=True, text=True)
    users = [l for l in r.stdout.splitlines() if l.startswith("u ")]
    # Only the vendor IDs its nodes use
    assert users[-1] == 'u aid_vendor_bridge_rw 5001 "Android vendor_bridge_rw" - -'
    assert len(users) == len(load_script(UEVENTD).AIDS)


@pytest.mark.parametrize("line", ["vendor_x::1000:", "system::5001:", "vendor_x::50a1:", "vendor_x:5001"])
def test_a_vendor_group_outside_the_oem_ranges_stops(tmp_path, line):
    group = tmp_path / "group"
    group.write_text(line + "\n")
    rc = tmp_path / "ueventd.rc"
    rc.write_text("/dev/c 0660 radio radio\n")
    r = subprocess.run([sys.executable, str(UEVENTD), "--group", str(group), str(rc)],
                       capture_output=True, text=True)
    assert r.returncode == 1 and r.stdout == ""
    assert "vendor group outside the OEM ranges" in r.stderr or "not a group line" in r.stderr


@pytest.mark.parametrize("args", [[], ["a.rc", "b.rc"], ["--sysusers", "a.rc", "b.rc"], ["--other"],
                                  ["--group"], ["--sysusers", "--group"]])
def test_ueventd2udev_usage(args):
    r = subprocess.run([sys.executable, str(UEVENTD), *args], capture_output=True, text=True)
    assert r.returncode == 1 and r.stdout == ""
    assert "ueventd.rc" in r.stderr  # the usage text
