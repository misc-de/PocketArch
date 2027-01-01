# The files of vienna-device (Motorola Edge 50 Neo) and what they share with the Plinius, which has
# the same chip: panel data, scale, boot chain list, the vendor nodes' rules and the users they name,
# the steps of the password prompt. The values come from Motorola's firmware (Android's display
# overlays, vendor_dlkm, the partition table); these tests keep them consistent with each other.

import configparser
import json
import math
import re
import subprocess
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, REPO
from system_helpers import rewritten_copy, run

VIENNA = PKG / "vienna-device"
SOC = PKG / "mt6878-device"
PLINIUS = PKG / "plinius-device"


def ini(path):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(path.read_text())
    return parser


def pkgbuild(directory):
    return (directory / "PKGBUILD").read_text()


def array(text, name):
    """The words of a bash array in a PKGBUILD, comments left out"""
    body = re.search(rf"^{name}=\((.*?)\)", text, re.M | re.S).group(1)
    body = re.sub(r"#.*", "", body)
    return [w.strip("'\"") for w in body.split()]


def test_panel_matches_the_display():
    panel = json.loads((VIENNA / "display-panel.json").read_text())
    assert (panel["x-res"], panel["y-res"]) == (1200, 2670)
    # Square pixels: both edges give the same density
    assert abs(panel["x-res"] / panel["width"] - panel["y-res"] / panel["height"]) < 0.2
    (cutout,) = panel["cutouts"]
    x0, y0, x1, y1, x2 = map(int, re.fullmatch(r"M (\d+) (\d+) H (\d+) V (\d+) H (\d+) Z",
                                                cutout["path"]).groups())
    # The camera in the middle near the top edge, inside the panel
    assert 0 < y0 < y1 and x0 == x2 and 0 < x0 < x1 <= panel["x-res"] and 0 < y1 < panel["y-res"] / 10
    assert x0 + x1 == panel["x-res"]
    assert 0 < panel["border-radius"] < panel["x-res"] / 4


def test_light_around_the_camera_sits_on_the_hole():
    """The ring is drawn around the cutout as pocketarch-phosh rounds it to logical pixels
    (get_top_bar_notch): its middle has to be the hole's, or the ring is thicker on one side"""
    (cutout,) = json.loads((VIENNA / "display-panel.json").read_text())["cutouts"]
    x0, y0, x1, y1, _ = map(int, re.fullmatch(r"M (\d+) (\d+) H (\d+) V (\d+) H (\d+) Z",
                                              cutout["path"]).groups())
    scale = float(ini(VIENNA / "phoc.ini")["output:DSI-1"]["scale"])
    x, y = math.floor(x0 / scale), math.floor(y0 / scale)
    w, h = math.ceil((x1 - x0) / scale), math.ceil((y1 - y0) / scale)
    # The circle Motorola's SystemUI keeps clear around the camera
    cx, cy, radius = 600, 72, 40
    assert abs((x + w / 2) * scale - cx) <= 1
    assert abs((y + h / 2) * scale - cy) <= 1
    assert radius <= min(w, h) / 2 * scale <= radius + scale / 2


def test_scale_is_the_settings_150_percent_in_whole_pixels():
    scale = float(ini(VIENNA / "phoc.ini")["output:DSI-1"]["scale"])
    base = float(ini(VIENNA / "device.conf")["Display"]["ScaleBase"])
    assert abs(scale - base * 1.5) < 1e-3
    # wp-fractional-scale-v1 counts in 120ths
    assert (scale * 120).is_integer()
    panel = json.loads((VIENNA / "display-panel.json").read_text())
    assert (panel["x-res"] / scale).is_integer() and (panel["y-res"] / scale).is_integer()


def test_chip_facts_as_on_the_plinius():
    vienna, plinius = ini(VIENNA / "device.conf"), ini(PLINIUS / "device.conf")
    assert "Dimensity" in vienna["Device"]["Processor"]
    # Same cores, same energy model
    assert dict(vienna["Energy"]) == dict(plinius["Energy"])


def test_bootcheck_list_judges_the_active_slot_only():
    lines = [l for l in (VIENNA / "bootcheck.list").read_text().splitlines()
             if l and not l.startswith("#")]
    assert lines and all(re.fullmatch(r"/dev/disk/by-partlabel/[a-z_]+@slot", l) for l in lines)
    names = [l.split("/")[-1][:-len("@slot")] for l in lines]
    assert len(names) == len(set(names))
    assert {"lk", "tee", "gz", "boot", "init_boot", "vendor_boot", "dtbo", "vbmeta"} <= set(names)
    # Motorola's table has no such partition; a missing one would raise the alarm on every start
    assert "vbmeta_vendor" not in names


def test_every_user_of_the_rules_exists():
    rules = (VIENNA / "70-vienna-android.rules").read_text()
    used = set(re.findall(r'(?:OWNER|GROUP)="(aid_\w+)"', rules))
    defined = set(re.findall(r"^u (aid_\w+) \d+ ", (VIENNA / "vienna-android.sysusers").read_text(), re.M))
    assert used and used <= defined
    # The GPU stays open: every app draws on it through libhybris
    assert re.search(r'KERNEL=="mali0".*MODE="0666"', rules)


def test_binder_protocol_of_halium_16():
    assert re.search(r"^ApiLevel=36$", (VIENNA / "50-vienna.gbinder.conf").read_text(), re.M)


def test_netbpfload_version_as_on_the_other_halium_16_phone():
    first = [(PKG / d / "halium-netbpfload.rc").read_text().splitlines()[0]
             for d in ("vienna-device", "ctwo-device")]
    assert first[0] == first[1]
    rc = (VIENNA / "halium-netbpfload.rc").read_text().splitlines()
    assert all(l.startswith("#") for l in rc if l.strip())
    assert 'touch "$o/system/etc/init/.halium-overlay-dir"' in pkgbuild(VIENNA)


def test_the_secure_elements_services_stay_off():
    """The Weaver's file has init wait for StrongBox, which cannot start: nothing after it ran."""
    rc = (VIENNA / "halium-strongbox-off.rc").read_text().splitlines()
    assert all(l.startswith("#") for l in rc if l.strip())
    text = pkgbuild(VIENNA)
    for name in ("android.hardware.security.keymint-service.strongbox-thales",
                 "android.hardware.weaver@1.0-service-thales"):
        assert name in text
    assert 'install -Dm644 halium-strongbox-off.rc "$o/vendor/etc/init/$f.rc"' in text


def test_motorolas_haptic_service_stays_off():
    """It crashed every five seconds; the motor is driven through MediaTek's vibrator service."""
    rc = (VIENNA / "halium-haptic-off.rc").read_text().splitlines()
    assert all(l.startswith("#") for l in rc if l.strip())
    assert ('install -Dm644 halium-haptic-off.rc "$o/vendor/etc/init/motorola.hardware.haptic-service.rc"'
            in pkgbuild(VIENNA))


def stopped(directory):
    """The services a package's init files stop as soon as they run"""
    names = set()
    for rc in directory.glob("*.rc"):
        for started, stop in re.findall(r"^on property:init\.svc\.(\S+)=running\n\s+stop (\S+)$",
                                        rc.read_text(), re.M):
            assert started == stop
            names.add(stop)
    return names


def test_camera_service_finds_every_codec_service_it_waits_for():
    """Halium 16's camera service waits for ever for each codec service declared but not there."""
    # MediaTek's ("default") is kept off by the shared package, so the list goes without it
    assert "android.hardware.media.c2@1.2-mediatek-64b.rc" in pkgbuild(SOC)
    (hal,) = ET.parse(VIENNA / "halium-codecs.xml").getroot()
    assert [(e.tag, e.text) for e in hal] == [
        ("name", "android.hardware.media.c2"), ("transport", "hwbinder"),
        ("fqname", "@1.0::IComponentStore/default9")]
    assert ('install -Dm644 halium-codecs.xml '
            '"$o/vendor/etc/vintf/manifest/manifest_media_c2_V1_2_atom_only.xml"') in pkgbuild(VIENNA)
    # The software codecs run on the Neo; the Plinius (Halium 14) stops them as before
    assert "media.swcodec" not in stopped(SOC) | stopped(VIENNA)
    assert stopped(SOC) | stopped(PLINIUS) == {"media.swcodec", "statsd", "vendor.drm-widevine-hal"}


def test_motorolas_hardware_tags_are_read():
    """/proc/hw (NFC chip, dual SIM) comes from partitions the driver knows by Android's names."""
    text = (VIENNA / "60-vienna.rules").read_text().replace("\\\n", " ")
    names, *loads = [l for l in text.splitlines() if l and not l.startswith("#")]
    # Only the partitions of the driver's device tree nodes, only on the phone's own storage
    assert 'ENV{PARTNAME}=="hw|utags|utagsBackup"' in names
    assert 'SYMLINK+="block/by-name/$env{PARTNAME}"' in names
    # Loaded again once the name is there: the driver came before udev
    for line, (partition, entry) in zip(loads, [("utags", "config"), ("hw", "hw")], strict=True):
        assert f'ENV{{PARTNAME}}=="{partition}"' in line and 'ACTION=="add"' in line
        assert f'TEST=="/proc/{entry}/reload"' in line
        assert f"RUN+=\"/usr/bin/sh -c 'echo 1 > /proc/{entry}/reload'\"" in line
    assert all('SUBSYSTEM=="block"' in l and 'KERNELS=="112b0000.ufshci"' in l for l in [names, *loads])
    assert 'install -Dm644 60-vienna.rules -t "$pkgdir/usr/lib/udev/rules.d"' in pkgbuild(VIENNA)


def test_android_properties_name_this_phone_and_mali():
    props = dict(l.split("=", 1) for l in (VIENNA / "halium-prop.halium").read_text().splitlines()
                 if l and not l.startswith("#"))
    assert props == {
        "ro.product.vendor.device": "vienna", "persist.graphics.egl": "mali",
        # Else the TEE gets the cut off copies in tzapp, and there is no fingerprint reader
        "ro.build.tags": "release-keys",
        # And Motorola's script leaves that partition alone (it goes by exactly this word)
        "persist.vendor.tl.already_backup": "true"}


def test_started_slot_marked_as_on_the_other_motorola():
    def settings(path):
        unit = ini(path)
        return {s: {k: v for k, v in unit[s].items() if k != "description"} for s in unit.sections()}
    assert (settings(VIENNA / "vienna-boot-successful.service")
            == settings(PKG / "ctwo-device" / "ctwo-boot-successful.service"))
    assert ('ln -s ../vienna-boot-successful.service '
            '"$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"' in pkgbuild(VIENNA))


def test_always_on_display_gets_a_level_of_its_own():
    # Motorola's panel driver has no doze: plinius-backlight-wake sets the level while the clock shows
    unit = (VIENNA / "vienna-backlight-wake.conf").read_text()
    starts = re.findall(r"^ExecStart=(.*)$", unit, re.M)
    assert starts == ["", "/usr/bin/plinius-backlight-wake card0-DSI-1 lcd-backlight 416"]
    text = pkgbuild(VIENNA)
    assert "vienna-backlight-wake.conf" in array(text, "source")
    assert "/plinius-backlight-wake.service.d/vienna.conf" in text
    # The argument is there from this version on
    assert "pocketarch-backlight-wake>=0.6" in array(text, "depends")
    # The Plinius's panel dozes at a level of its own
    assert "backlight-wake" not in pkgbuild(PLINIUS)


def test_always_on_display_runs_the_panel_at_1_hz():
    """119.913 Hz is what the panel's driver calls its 1 Hz (vtotal 2762 instead of 2760)."""
    assert ini(VIENNA / "phoc.ini")["output:DSI-1"]["doze-refresh"] == "119.913"
    assert round(429235000 / 1296 / 2762, 3) == 119.913
    assert "pocketarch-phoc>=0.59.0-51" in array(pkgbuild(VIENNA), "depends")


def test_double_tap_switch_belongs_to_the_service():
    """The vendor gives the gesture switch to the user system; plinius-wake writes it as root
    without capabilities"""
    lines = [l.strip() for l in (VIENNA / "halium-touch-gesture.rc").read_text().splitlines()
             if l.strip() and not l.lstrip().startswith("#")]
    wake = (PKG / "pocketarch-wake" / "plinius-wake.c").read_text()
    directory = re.search(r'^#define MMI_TOUCH "(.*)"$', wake, re.M).group(1)
    name = re.search(r'^#define MMI_GESTURE_NAME "(.*)"$', wake, re.M).group(1)
    # After the vendor's chown lines of "on boot"
    assert lines[-3:] == ["on property:sys.boot_completed=1",
                          f"chown root system {directory}/{name}", f"chmod 0664 {directory}/{name}"]
    text = pkgbuild(VIENNA)
    assert "halium-touch-gesture.rc" in array(text, "source")
    # A name the Android image lacks: merged into its init directory
    assert 'install -Dm644 halium-touch-gesture.rc "$o/system/etc/init/touch-gesture.rc"' in text
    # Motorola's driver is known from this version on
    assert "pocketarch-wake>=0.7" in array(text, "depends")


def test_double_tap_events_are_out_of_the_sensors_hals_reach(tmp_path):
    """Motorola's sensors HAL (user system, group input) grabbed the input device for itself, in the
    container's own /dev, which no udev rule reaches"""
    lines = [l.strip() for l in (VIENNA / "halium-touch-gesture.rc").read_text().splitlines()
             if l.strip() and not l.lstrip().startswith("#")]
    # Before the trigger boot, on which init starts the class hal
    assert lines[0] == "on early-boot"
    script = re.fullmatch(r'exec - root root -- /system/bin/sh -c "([^"]*)"', lines[1]).group(1)
    # Android's init expands the arguments of exec twice: what is left of $$ is a broken property to
    # it the second time, and it does not start the command
    assert "$" not in script
    wake = (PKG / "pocketarch-wake" / "plinius-wake.c").read_text()
    name = re.search(r'^#define MMI_INPUT_NAME "(.*)"$', wake, re.M).group(1)
    names = {"event0": "goodix_ts", "event2": name, "event3": f"{name} 2", "event12": "mtk-kpd"}
    (tmp_path / "dev").mkdir()
    for event, device in names.items():
        (tmp_path / "class" / event / "device").mkdir(parents=True)
        (tmp_path / "class" / event / "device" / "name").write_text(device + "\n")
        (tmp_path / "dev" / event).touch()
        (tmp_path / "dev" / event).chmod(0o660)
    script = (script.replace("/sys/class/input", str(tmp_path / "class"))
              .replace("/dev/input", str(tmp_path / "dev")).replace("/system/bin/", ""))
    subprocess.run(["sh", "-c", script], check=True)
    modes = {event: (tmp_path / "dev" / event).stat().st_mode & 0o777 for event in names}
    assert modes == {"event0": 0o660, "event2": 0o600, "event3": 0o660, "event12": 0o660}


def test_double_tap_events_are_no_game_controller_of_the_session():
    (rule,) = [l for l in (VIENNA / "72-vienna-double-tap.rules").read_text().splitlines()
               if l and not l.startswith("#")]
    wake = (PKG / "pocketarch-wake" / "plinius-wake.c").read_text()
    name = re.search(r'^#define MMI_INPUT_NAME "(.*)"$', wake, re.M).group(1)
    assert f'ATTRS{{name}}=="{name}"' in rule and 'KERNEL=="event*"' in rule
    # Root's own: plinius-wake runs as root without capabilities and still opens it
    assert {'OWNER="root"', 'GROUP="root"', 'MODE="0600"', 'TAG-="uaccess"'} <= set(rule.split(", "))
    text = pkgbuild(VIENNA)
    assert "72-vienna-double-tap.rules" in array(text, "source")
    assert 'install -Dm644 72-vienna-double-tap.rules -t "$pkgdir/usr/lib/udev/rules.d"' in text


def test_pen_input_is_no_tablet():
    (rule,) = [l for l in (VIENNA / "61-vienna-pen.rules").read_text().splitlines()
               if l and not l.startswith("#")]
    assert 'ATTRS{name}=="goodix_ts,pen"' in rule
    assert 'ENV{ID_INPUT_TABLET}=""' in rule and 'ENV{LIBINPUT_IGNORE_DEVICE}="1"' in rule


def test_installed_where_the_shared_packages_look():
    text = pkgbuild(VIENNA)
    for line in ('install -Dm644 device.conf -t "$pkgdir/usr/share/plinius"',
                 'install -Dm644 display-panel.json -t "$pkgdir/usr/share/plinius"',
                 'install -Dm644 bootcheck.list "$pkgdir/usr/lib/plinius-bootcheck.d/vienna.list"',
                 'install -Dm644 phoc.ini -t "$pkgdir/etc/phosh"',
                 'install -Dm644 crypt-files "$pkgdir/usr/lib/pocketarch-crypt/device/files"',
                 'install -Dm644 crypt-prepare "$pkgdir/usr/lib/pocketarch-crypt/device/prepare"'):
        assert line in text


# ----- The kernel's zram instead of moto_swap (vienna-zram) -----

MMI_RC = """on early-init
    exec u:r:vendor_modprobe:s0 -- /vendor/bin/modprobe -a -d /vendor/lib/modules moto_sched moto_binder

# zram: moto_swap instead
on early-init
    exec u:r:vendor_modprobe:s0 -- /vendor/bin/modprobe -r -d /vendor/lib/modules zram

on late-init
    exec u:r:vendor_modprobe:s0 -- /vendor/bin/modprobe -a -d /vendor/lib/modules moto_swap

on init
    insmod /vendor/lib/modules/con_dfpar.ko
"""


def zram(tmp_path, fake_bin, text=MMI_RC, bound=False):
    """Runs vienna-zram on a vendor init.mmi.overlay.rc in @tmp_path, mount and mountpoint as stubs"""
    vendor = tmp_path / "vendor" / "init.mmi.overlay.rc"
    vendor.parent.mkdir()
    if text is not None:
        vendor.write_text(text)
    script = rewritten_copy(VIENNA / "vienna-zram", tmp_path / "vienna-zram", {
        "/android/vendor/etc/init/hw/init.mmi.overlay.rc": vendor,
        "/run/vienna-zram": tmp_path / "run",
    }, check_left=("/android/", "/run/"))
    fake_bin.stub("mount")
    fake_bin.stub("mountpoint", f"exit {0 if bound else 1}")
    r = run(["sh", script], fake_bin.env())
    return r, vendor, tmp_path / "run" / "init.mmi.overlay.rc"


def test_zram_stays_the_kernels(tmp_path, fake_bin):
    r, vendor, built = zram(tmp_path, fake_bin)
    assert r.returncode == 0, r.stderr
    # Only the two lines are gone, every other module and action stays
    gone = [l for l in MMI_RC.splitlines() if l not in built.read_text().splitlines()]
    assert [l.split()[-1] for l in gone] == ["zram", "moto_swap"]
    assert len(built.read_text().splitlines()) == len(MMI_RC.splitlines()) - 2
    assert built.stat().st_mode & 0o777 == 0o644
    # The vendor's file untouched, ours bound over it
    assert vendor.read_text() == MMI_RC
    assert fake_bin.calls("mount") == [["--bind", str(built), str(vendor)]]


def test_zram_twice_binds_once(tmp_path, fake_bin):
    """A restart of the service never builds from the file it bound before."""
    r, _, built = zram(tmp_path, fake_bin, bound=True)
    assert r.returncode == 0 and not built.exists()
    assert fake_bin.calls("mount") == []


def test_zram_leaves_a_firmware_without_moto_swap_alone(tmp_path, fake_bin):
    text = "\n".join(l for l in MMI_RC.splitlines() if "moto_swap" not in l) + "\n"
    r, _, built = zram(tmp_path, fake_bin, text=text)
    # Its own line that unloads zram stays then too: it is not ours to judge
    assert r.returncode == 0 and r.stderr == "" and not built.exists()
    assert fake_bin.calls("mount") == []


@pytest.mark.parametrize("text, error", [
    (None, "no "),
    # Loaded together with others, by insmod, or without the kernel's zram unloaded before
    (MMI_RC.replace("modules moto_swap", "modules moto_wlc moto_swap"), "another way"),
    (MMI_RC + "    insmod /vendor/lib/modules/moto_swap.ko\n", "another way"),
    (MMI_RC.replace("modules zram", "modules zsmalloc"), "another way"),
])
def test_zram_says_what_it_does_not_know(tmp_path, fake_bin, text, error):
    r, _, built = zram(tmp_path, fake_bin, text=text)
    assert r.returncode == 1 and error in r.stderr
    assert not built.exists() and fake_bin.calls("mount") == []


def test_zram_before_the_containers_init_reads_the_file():
    unit = ini(VIENNA / "vienna-zram.service")
    assert unit["Unit"]["Before"] == "lxc-android-config.service"
    assert set(unit["Unit"]["After"].split()) == {
        "mount-android-system.service", "mount-android-partitions.service",
        "mount-halium-overlay.service"}
    assert unit["Service"]["ExecStart"] == "/usr/lib/vienna/vienna-zram"
    # The bind mount has to reach the host's mount table: no mount namespace of its own
    for key in ("PrivateTmp", "ProtectSystem", "ProtectHome", "PrivateMounts", "ReadWritePaths",
                "PrivateNetwork"):
        assert key not in unit["Service"]
    text = pkgbuild(VIENNA)
    assert {"vienna-zram", "vienna-zram.service"} <= set(array(text, "source"))
    assert 'install -Dm755 vienna-zram -t "$pkgdir/usr/lib/vienna"' in text
    assert ('ln -s ../vienna-zram.service '
            '"$pkgdir/usr/lib/systemd/system/lxc-android-config.service.wants/"' in text)


# ----- One configuration for the chip, one package per phone -----

def test_both_phones_of_the_chip_bring_its_configuration():
    assert "mt6878-device>=0.1" in array(pkgbuild(PLINIUS), "depends")
    # 0.1-3 leaves the software codecs running, which the camera service waits for
    assert "mt6878-device>=0.1-3" in array(pkgbuild(VIENNA), "depends")
    # A phone has one device package
    assert "plinius-device" in array(pkgbuild(VIENNA), "conflicts")


def test_update_moves_the_files_out_of_the_old_plinius_package():
    """Until 0.5-133 plinius-device held the files of mt6878-device itself: pacman may only install
    the new package together with the plinius-device that gave them away"""
    (conflict,) = array(pkgbuild(SOC), "conflicts")
    name, version = conflict.split("<")
    assert name == "plinius-device"
    text = pkgbuild(PLINIUS)
    ver, rel = (re.search(rf"^{k}=(\S+)$", text, re.M).group(1) for k in ("pkgver", "pkgrel"))
    given_away = int(version.removeprefix(f"{ver}-"))
    assert int(rel) >= given_away == 134


def test_no_file_in_two_packages_of_one_phone():
    shared = {p.name for p in SOC.iterdir()}
    for device in (PLINIUS, VIENNA):
        both = shared & {p.name for p in device.iterdir()}
        assert both <= {"PKGBUILD", "LICENSE"}, device.name


def test_shared_package_names_no_phone_as_its_own():
    # What differs per phone stays out: these are what device packages bring
    names = {p.name for p in SOC.iterdir()}
    assert not names & {"device.conf", "display-panel.json", "phoc.ini", "bootcheck.list",
                        "halium-prop.halium", "crypt-files", "crypt-prepare"}


def test_package_list_of_the_image():
    names = [l.strip() for l in (REPO / "devices/vienna/packages").read_text().splitlines()
             if l.strip() and not l.startswith("#")]
    assert "vienna-device" in names and "plinius-kernel" in names
    assert len(names) == len(set(names))
    # Of the Plinius's own packages only the kernel and its modules, never its configuration
    assert {n for n in names if n.startswith("plinius-")} == {"plinius-kernel", "plinius-kmod"}
    known = {p.name for p in PKG.iterdir()}
    assert set(names) <= known


# ----- The password prompt of the encryption -----

MODULES = ["mmi_info", "mmi_relay", "sensors_class", "touchscreen_u_mmi", "goodix_brl_u_mmi", "fs3001"]


def crypt_files():
    return [line.split() for line in (VIENNA / "crypt-files").read_text().splitlines()
            if line.strip() and not line.startswith("#")]


def test_prompt_gets_the_drivers_and_what_they_load():
    files = crypt_files()
    assert all(len(f) == 2 for f in files)
    modules = [t.removeprefix("pocketarch/modules/").removesuffix(".ko") for _, t in files
               if t.startswith("pocketarch/modules/")]
    loaded = re.search(r"for m in ([\w ]+); do", (VIENNA / "crypt-prepare").read_text()).group(1).split()
    # Every module the steps load is in the ramdisk, each after what it depends on
    assert loaded == modules == MODULES
    for src, dst in files:
        name = dst.rsplit("/", 1)[1]
        if dst.startswith("pocketarch/modules/"):
            assert src == f"/android/vendor_dlkm/lib/modules/{name}"
        else:
            assert dst == f"lib/firmware/{name}" and src == f"/vendor/firmware/{name}"
    # Configuration and firmware for each maker of the panel
    firmware = {d.rsplit("/", 1)[1] for _, d in files if d.startswith("lib/firmware/")}
    for maker in ("csot", "tianma", "u9"):
        assert {f"{maker}_goodix_cfg_group.bin", f"{maker}_goodix_firmware.bin"} <= firmware
    assert "fs3001_haptic.bin" in firmware
    # The pocketarch-crypt that takes them into the ramdisk, on the phone too
    assert "pocketarch-crypt>=0.13-34" in array(pkgbuild(VIENNA), "depends")


def run_prepare(tmp_path, fake_bin, driver_comes=True, debug_log="1", vibrator=True, backlight=True):
    """device_prepare of crypt-prepare with the phone's paths in tmp_path, as halium-unlock sources it."""
    text = (VIENNA / "crypt-prepare").read_text()
    leds = tmp_path / "leds"
    if backlight:
        (leds / "lcd-backlight").mkdir(parents=True)
        (leds / "lcd-backlight/max_brightness").write_text("4095\n")
        (leds / "lcd-backlight/brightness").write_text("0\n")
    if vibrator:
        (leds / "vibrator").mkdir(parents=True)
        (leds / "vibrator/ram_update").write_text("0\n")
    touch = tmp_path / "goodix_ts/goodix_ts.0"
    touch.mkdir(parents=True)
    if debug_log is not None:
        (touch / "debug_log").write_text(debug_log + "\n")
    devices = tmp_path / "devices"
    devices.write_text('I: Bus=0000\nN: Name="mtk-kpd"\n')
    for old, new in (("/sys/class/leds", str(leds)),
                     ("/sys/bus/platform/drivers/goodix_ts", str(tmp_path / "goodix_ts")),
                     ("/proc/bus/input/devices", str(devices)),
                     ("/sbin/insmod", str(fake_bin.path / "insmod")), ("/pocketarch/modules", "/MODULES"),
                     ("/dev/kmsg", str(tmp_path / "kmsg"))):
        assert old in text
        text = text.replace(old, new)
    appear = f"echo 'N: Name=\"goodix_ts\"' >> {devices}" if driver_comes else ":"
    fake_bin.stub("insmod", f"[[ $1 == */goodix_brl_u_mmi.ko ]] && {appear}; exit 0")
    fake_bin.stub("udevadm")
    fake_bin.stub("sleep")
    r = subprocess.run(["sh", "-c", text + "\ndevice_prepare\n"],
                       env=fake_bin.env(), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stderr == ""
    return leds, touch


def test_prompt_steps_load_the_drivers_and_light_the_panel(tmp_path, fake_bin):
    leds, touch = run_prepare(tmp_path, fake_bin)
    assert [c[0] for c in fake_bin.calls("insmod")] == [f"/MODULES/{m}.ko" for m in MODULES]
    # The driver came at once: no waiting
    assert fake_bin.calls("sleep") == []
    assert fake_bin.calls("udevadm") == [["settle"]]
    assert (leds / "lcd-backlight/brightness").read_text() == "2047\n"
    assert (leds / "vibrator/ram_update").read_text() == "1\n"


def test_prompt_never_logs_where_the_password_was_typed(tmp_path, fake_bin):
    _, touch = run_prepare(tmp_path, fake_bin, debug_log="1")
    assert (touch / "debug_log").read_text() == "0\n"


def test_prompt_steps_go_on_after_ten_seconds_without_the_touch_driver(tmp_path, fake_bin):
    run_prepare(tmp_path, fake_bin, driver_comes=False)
    assert fake_bin.calls("sleep") == [["0.5"]] * 20
    assert fake_bin.calls("udevadm") == [["settle"]]


@pytest.mark.parametrize("missing", ["debug_log", "vibrator", "backlight"])
def test_prompt_comes_without_a_part_that_failed(tmp_path, fake_bin, missing):
    leds, touch = run_prepare(tmp_path, fake_bin, **{missing: None})
    # Nothing is created in its place
    assert (touch / "debug_log").exists() == (missing != "debug_log")
    assert (leds / "vibrator").exists() == (missing != "vibrator")
    assert (leds / "lcd-backlight").exists() == (missing != "backlight")


def test_charge_limit_comes_with_the_device_package():
    """Phones already installed get the limit's service with the update, new images from the list"""
    assert "pocketarch-charge>=0.4" in array(pkgbuild(VIENNA), "depends")
    listed = (PKG.parent / "devices" / "vienna" / "packages").read_text().splitlines()
    assert "pocketarch-charge" in listed
    unit = (PKG / "pocketarch-charge" / "plinius-charge.service").read_text()
    # The command file is below /proc: writable with these, not with a /proc of processes only
    assert "ProcSubset" not in unit and "ReadOnlyPaths" not in unit


def test_torch_through_mediateks_flashlight_core():
    lines = [l for l in (VIENNA / "vienna-torch.conf").read_text().splitlines() if l and not l.startswith("#")]
    # On and off alike, ExecStart= reset first; Motorola's own current for its torch, one level per step.
    # The flash driver may load after the service starts: no rule that names it
    assert lines == ["[Service]", "ExecStart=",
                     "ExecStart=/usr/bin/plinius-torch --flashlight --max-current 164000 --levels 7",
                     "ExecStopPost=", "ExecStopPost=/usr/bin/plinius-torch --off --flashlight",
                     "DeviceAllow=char-* rw"]
    text = pkgbuild(VIENNA)
    assert '"$pkgdir/usr/lib/systemd/system/plinius-torch.service.d/vienna.conf"' in text
    # The daemon that knows --flashlight
    assert "pocketarch-torch>=0.5-11" in array(text, "depends")
