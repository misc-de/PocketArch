# The files of ctwo-device (Motorola Edge 50 Ultra): panel data, scale, boot chain list, the vendor
# nodes' rules and the users they name. The values themselves come from the phone (Android's
# display service, /dev/block/by-name); these tests keep them consistent with each other.

import configparser
import json
import math
import os
import re
import shutil
import subprocess

import pytest

from conftest import PKG, REPO
from system_helpers import left_alone, nm_unmanaged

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
    # The camera in the middle near the top edge, inside the panel
    assert 0 < y0 < y1 and x0 == x2 and 0 < x0 < x1 <= panel["x-res"] and 0 < y1 < panel["y-res"] / 10
    assert abs((x0 + x1) / 2 - panel["x-res"] / 2) <= 1
    assert 0 < panel["border-radius"] < panel["x-res"] / 4


def test_light_around_the_camera_sits_on_the_hole():
    """The ring is drawn around the cutout as pocketarch-phosh rounds it to logical pixels
    (get_top_bar_notch): its middle has to be the hole's, or the ring is thicker on one side"""
    (cutout,) = json.loads((CTWO / "display-panel.json").read_text())["cutouts"]
    x0, y0, x1, y1, _ = map(int, re.fullmatch(r"M (\d+) (\d+) H (\d+) V (\d+) H (\d+) Z",
                                              cutout["path"]).groups())
    scale = float(ini(CTWO / "phoc.ini")["output:DSI-1"]["scale"])
    x, y = math.floor(x0 / scale), math.floor(y0 / scale)
    w, h = math.ceil((x1 - x0) / scale), math.ceil((y1 - y0) / scale)
    # The circle Motorola's SystemUI keeps clear around the camera
    cx, cy, radius = 610, 59, 38
    assert abs((x + w / 2) * scale - cx) <= 1
    assert abs((y + h / 2) * scale - cy) <= 1
    assert radius <= min(w, h) / 2 * scale <= radius + scale / 2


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


def udev_rules_valid(*names):
    """udevadm verify on rule files of the package, where the host has it (systemd 254 on)."""
    import shutil
    import subprocess
    if not shutil.which("udevadm"):
        pytest.skip("no udevadm")
    r = subprocess.run(["udevadm", "verify", "--no-style", *(str(CTWO / n) for n in names)],
                       capture_output=True, text=True)
    if "Unknown command verb" in r.stderr or "Unknown operation" in r.stderr:
        pytest.skip("udevadm without verify")
    assert r.returncode == 0, r.stdout + r.stderr


def test_camera_nodes_without_the_sessions_acl():
    """The session's uaccess ACL never reaches the camera stack's nodes (ctwo-kernel has ACLs on
    /dev), as plinius-device's rule keeps it off the Plinius's; the webcam gadget keeps it, and
    so do the decoder and encoder, which apps open themselves (sm8635-vidc)."""
    assert "CONFIG_TMPFS_POSIX_ACL=y" in (PKG / "ctwo-kernel" / "ctwo.config").read_text()
    rules = [l for l in (CTWO / "72-ctwo-camera-no-uaccess.rules").read_text().splitlines()
             if l and not l.startswith("#")]
    assert rules == [
        'ACTION=="remove", GOTO="ctwo_camera_no_uaccess_end"',
        'SUBSYSTEM=="video4linux", KERNEL=="video32|video33", GOTO="ctwo_camera_no_uaccess_end"',
        'SUBSYSTEM=="video4linux|media", DEVPATH!="*/gadget*", TAG-="uaccess"',
        'LABEL="ctwo_camera_no_uaccess_end"']
    codec = (PKG / "sm8635-vidc" / "vidc.h").read_text()
    assert set(re.findall(r'NODE "/dev/(\w+)"', codec)) == {"video32", "video33"}
    # After systemd's 70-uaccess.rules tags them, before 73-seat-late.rules applies the tag
    assert "70-uaccess.rules" < "72-ctwo-camera-no-uaccess.rules" < "73-seat-late.rules"
    # Every camera node of the vendor's list is one of those subsystems' nodes
    vendor = (CTWO / "70-ctwo-android.rules").read_text()
    for node in ("video*", "media*", "v4l-subdev*"):
        assert re.search(rf'KERNEL=="{re.escape(node)}", OWNER="aid_system", GROUP="aid_camera"', vendor)
    udev_rules_valid("72-ctwo-camera-no-uaccess.rules")


def test_raw_buses_for_root_alone():
    """The vendor's list gives raw I2C and SPI buses to aid_audio and aid_media, which every
    account is in; the rule after it takes them back for root, and nothing later can undo it."""
    vendor = (CTWO / "70-ctwo-android.rules").read_text()
    buses = re.findall(r'KERNEL=="((?:i2c-|spidev)[^"]*)", OWNER="\w+", GROUP="(\w+)"', vendor)
    assert sorted(buses) == [("i2c-5", "aid_media"), ("i2c-7", "aid_audio"),
                             ("spidev0.0", "aid_audio"), ("spidev2.0", "aid_audio")]
    rules = [l for l in (CTWO / "71-ctwo-raw-bus.rules").read_text().splitlines()
             if l and not l.startswith("#")]
    assert rules == [
        'ACTION=="remove", GOTO="ctwo_raw_bus_end"',
        'SUBSYSTEM=="i2c-dev|spidev", OWNER:="root", GROUP:="root", MODE:="0600"',
        'LABEL="ctwo_raw_bus_end"']
    assert "70-ctwo-android.rules" < "71-ctwo-raw-bus.rules"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert ('install -Dm644 71-ctwo-raw-bus.rules 72-ctwo-camera-no-uaccess.rules '
            '-t "$pkgdir/usr/lib/udev/rules.d"') in pkgbuild
    assert re.search(r"^install=ctwo-device\.install$", pkgbuild, re.M)
    udev_rules_valid("71-ctwo-raw-bus.rules")


def run_install(tmp_path, hook, running=True):
    """Runs @hook of ctwo-device.install on a /sys and /dev in @tmp_path, with setfacl, chown and
    chmod as stubs that log their arguments; returns the log lines."""
    import os
    import subprocess
    sys_, dev, bin_ = tmp_path / "sys", tmp_path / "dev", tmp_path / "bin"
    for d in ("class/video4linux", "bus/media/devices", "class/i2c-dev", "class/spidev"):
        (sys_ / d).mkdir(parents=True)
    dev.mkdir()
    bin_.mkdir()
    gadget = sys_ / "devices" / "gadget.0" / "video4linux" / "video2"
    gadget.mkdir(parents=True)
    (sys_ / "class/video4linux/video2").symlink_to(gadget)
    for name, d in (("video0", "class/video4linux"), ("media0", "bus/media/devices"),
                    ("video32", "class/video4linux"), ("video33", "class/video4linux"),
                    ("v4l-subdev3", "class/video4linux"), ("i2c-7", "class/i2c-dev"),
                    ("spidev0.0", "class/spidev")):
        (sys_ / d / name).mkdir()
        (dev / name).write_text("")
    (dev / "video2").write_text("")
    # A class entry without a node in /dev is left alone
    (sys_ / "class/i2c-dev/i2c-9").mkdir()
    log = tmp_path / "log"
    for tool in ("setfacl", "chown", "chmod"):
        (bin_ / tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> "{log}"\n')
        (bin_ / tool).chmod(0o755)
    script = ((CTWO / "ctwo-device.install").read_text()
              .replace("/sys/", f"{sys_}/").replace("/dev/", f"{dev}/")
              .replace("/run/systemd/system", str(tmp_path if running else tmp_path / "none"))
              .replace("[[ -c ", "[[ -f "))
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["bash", "-c", f"{script}\n{hook} 0.1-18 0.1-17"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return sorted(log.read_text().splitlines()) if log.exists() else [], dev


@pytest.mark.parametrize("hook", ["post_install", "post_upgrade"])
def test_install_takes_back_what_the_old_rules_gave(tmp_path, hook):
    """A running /dev keeps the ACLs and modes of the old rules until the next boot: the install
    clears the camera nodes' ACLs (not the webcam gadget's nor the video codec's) and hands the
    buses to root now."""
    lines, dev = run_install(tmp_path, hook)
    assert lines == sorted([
        f"setfacl -b {dev}/video0", f"setfacl -b {dev}/media0", f"setfacl -b {dev}/v4l-subdev3",
        f"chown root:root {dev}/i2c-7", f"chmod 0600 {dev}/i2c-7",
        f"chown root:root {dev}/spidev0.0", f"chmod 0600 {dev}/spidev0.0"])


def test_install_leaves_the_build_hosts_nodes_alone(tmp_path):
    assert run_install(tmp_path, "post_install", running=False)[0] == []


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


def test_vndservicemanager_with_the_selinux_stubs():
    """Without them it aborts in the container (SELinux off) and its onrestart restarts every HAL,
    the graphics allocator too"""
    rc = (CTWO / "halium-vndservicemanager.rc").read_text()
    (service,) = re.findall(r"^service (\S+) (.*)$", rc, re.M)
    assert service == ("vndservicemanager", "/vendor/bin/vndservicemanager /dev/vndbinder")
    assert re.search(r"^    setenv LD_PRELOAD libselinux_stubs\.so$", rc, re.M)
    assert "onrestart class_restart hal" in rc
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert '"$o/vendor/etc/init/vndservicemanager.rc"' in pkgbuild


def test_android_composer_stays_off():
    rc = (CTWO / "halium-composer.rc").read_text()
    assert all(l.startswith("#") for l in rc.splitlines() if l.strip())
    assert ('install -Dm644 halium-composer.rc '
            '"$o/vendor/etc/init/vendor.qti.hardware.display.composer-service.rc"'
            in (CTWO / "PKGBUILD").read_text())


def test_gtk_draws_with_gl_not_vulkan():
    # GL goes to phoc over android_wlegl (android-wlegl in phoc.ini); GTK's Vulkan stays off as on
    # the Plinius, whose file says the same
    conf = (CTWO / "60-ctwo-render.conf").read_text()
    assert "GDK_DISABLE=vulkan" in re.findall(r"^[A-Z_]+=.*$", conf, re.M)
    plinius = (PKG / "mt6878-device" / "60-plinius-render.conf").read_text()
    assert "GDK_DISABLE=vulkan" in re.findall(r"^[A-Z_]+=.*$", plinius, re.M)
    assert ('install -Dm644 60-ctwo-render.conf -t "$pkgdir/usr/lib/environment.d"'
            in (CTWO / "PKGBUILD").read_text())
    assert ini(CTWO / "phoc.ini")["core"]["android-wlegl"] == "true"


def test_qt_quick_draws_with_vulkan_on_both_phones():
    # Arch's Qt asks EGL for desktop OpenGL, which libhybris lacks; Qt Quick draws with Vulkan
    # instead, on both phones the same two lines
    plinius = (PKG / "mt6878-device" / "60-plinius-render.conf").read_text()
    ctwo = (CTWO / "60-ctwo-render.conf").read_text()
    for conf in (plinius, ctwo):
        assert re.findall(r"^[A-Z_]+=.*$", conf, re.M) == ["GDK_DISABLE=vulkan", "QSG_RHI_BACKEND=vulkan"]
    assert ('install -Dm644 60-plinius-render.conf -t "$pkgdir/usr/lib/environment.d"'
            in (PKG / "mt6878-device" / "PKGBUILD").read_text())


def test_qt_quick_on_vulkan_needs_the_gralloc_swapchain():
    # Adreno has no dma-buf import: VK_KHR_swapchain comes from hybris-vulkan's gralloc path, from
    # 0.3 on; before it Qt aborted at its device. An update must not bring the line without it.
    depends = re.search(r"^depends=\((.*?)\)", (CTWO / "PKGBUILD").read_text(), re.S | re.M).group(1)
    assert "'hybris-vulkan>=0.3'" in depends.split()
    hv = (PKG / "hybris-vulkan" / "PKGBUILD").read_text()
    assert tuple(map(int, re.search(r"^pkgver=([\d.]+)$", hv, re.M).group(1).split("."))) >= (0, 3)


def test_backlight_wake_gets_the_panel_backlight():
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    lines = (CTWO / "ctwo-backlight-wake.conf").read_text().splitlines()
    # The package's ExecStart reset first, then the Ultra's connector and backlight device
    assert lines.index("ExecStart=") < lines.index(
        "ExecStart=/usr/bin/plinius-backlight-wake card0-DSI-1 panel0-backlight")
    assert lines.index("[Service]") < lines.index("ExecStart=")
    assert "plinius-backlight-wake.service.d/ctwo.conf" in pkgbuild
    # Only from this version on does it take a backlight device
    assert "'pocketarch-backlight-wake>=0.5-7'" in pkgbuild
    src = (PKG / "pocketarch-backlight-wake" / "plinius-backlight-wake.c").read_text()
    assert '"/sys/class/backlight/%s/brightness"' in src
    version = re.search(r"^pkgver=(\d+)\.(\d+)\npkgrel=(\d+)$",
                        (PKG / "pocketarch-backlight-wake" / "PKGBUILD").read_text(), re.M)
    assert tuple(map(int, version.groups())) >= (0, 5, 7)


def test_ofono_on_the_aidl_radio_hal_as_aid_radio():
    conf = ini(CTWO / "ofono-binder.conf")
    assert conf["Settings"]["Device"] == "/dev/binder"
    assert conf["Settings"]["InterfaceType"] == "aidl"
    user, group = conf["Settings"]["Identity"].split(":")
    users = (CTWO / "ctwo-android.sysusers").read_text()
    assert re.search(rf"^u {user} \d+ ", users, re.M) and user == group
    slots = conf["Settings"]["ExpectSlots"].split(",")
    assert slots == ["slot1", "slot2"]
    assert [conf[s]["path"] for s in slots] == ["/ril_0", "/ril_1"]
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm644 ofono-binder.conf "$pkgdir/etc/ofono/binder.conf"' in pkgbuild
    assert "etc/ofono/binder.conf" in pkgbuild.split("backup=(")[1].split(")")[0]


def test_ims_through_qualcomms_extension():
    # qcril serves IImsRadio as imsradio0/imsradio1; without the extension ofono never registers
    # IMS and calls stay on GSM
    conf = ini(CTWO / "ofono-binder.conf")
    assert conf["Settings"]["extPlugin"] == "qti"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    depends = pkgbuild.split("\ndepends=(")[1].split(")")[0].split()
    assert "ofono-binder-plugin-ext-qti" in depends
    assert (PKG / "ofono-binder-plugin-ext-qti" / "PKGBUILD").is_file()
    packages = (REPO / "devices" / "ctwo" / "packages").read_text().split("\n")
    assert "ofono-binder-plugin-ext-qti" in packages


def test_calls_over_the_wifi_reach_updated_phones():
    """The bridge's Qualcomm side came with 0.1-5; a phone set up before gets it as a dependency,
    a new image from the device's list as well."""
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    depends = pkgbuild.split("\ndepends=(")[1].split(")")[0].split()
    assert "'wifi-calling-bridge>=0.1-5'" in depends
    # the version in the tree is the one with cnd's factory in it
    assert "vendor.qti.data.factoryservice.IFactory" in (
        PKG / "wifi-calling-bridge" / "wifi-calling-bridge.c").read_text()
    assert "wifi-calling-bridge" in (REPO / "devices" / "ctwo" / "packages").read_text().split("\n")



# --- Mobile data: Qualcomm's nicmd, the tethering library it links against, netd's interface ------

VENDOR = PKG.parent / "build" / "ctwo" / "a17" / "vendor"
STAND_IN = "libcom.android.tethering.connectivity_native.so"


def nicmd_vendor_files():
    """The vendor's files that link against the Tethering APEX's library"""
    if not (VENDOR / "bin" / "nicmd").is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    return [VENDOR / "bin" / "qms", VENDOR / "lib64" / "libnicm_modemproxy.so"]


def readelf(*args):
    if shutil.which("readelf") is None:
        pytest.skip("no readelf")
    return subprocess.run(["readelf", "-W", *map(str, args)], capture_output=True, text=True, check=True).stdout


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory):
    """The stand-in, built with the PKGBUILD's own command (for the host's architecture)"""
    if shutil.which("cc") is None:
        pytest.skip("no C compiler")
    d = tmp_path_factory.mktemp("connectivity-native")
    for name in ("connectivity-native.c", "connectivity-native.map"):
        shutil.copy2(CTWO / name, d)
    build = (CTWO / "PKGBUILD").read_text().split("\nbuild() {\n")[1].split("\n}\n")[0]
    command = re.search(r"\t\$\{CC:-cc\} -O2 -fPIC.*?connectivity-native\.c$", build, re.S | re.M).group(0)
    subprocess.run(["bash", "-c", command], cwd=d, check=True, env={**os.environ, "CC": "cc"})
    return d / STAND_IN


# --- The antennas' capacitive sensors for the radio service (SAR) --------------------------------

MODEM_SENSORS = "libpocketarch_modem_sensors.so"


@pytest.fixture(scope="module")
def modem_sensors(tmp_path_factory):
    """The library preloaded into qcrild, built with the PKGBUILD's own commands"""
    if shutil.which("cc") is None:
        pytest.skip("no C compiler")
    d = tmp_path_factory.mktemp("modem-sensors")
    for name in ("modem-sensors.c", "modem-sensors-libdl.c"):
        shutil.copy2(CTWO / name, d)
    build = (CTWO / "PKGBUILD").read_text().split("\nbuild() {\n")[1].split("\n}\n")[0]
    commands = re.findall(r"\t\$\{CC:-cc\} -O2 -fPIC(?:.*\\\n)*.*modem-sensors.*$", build, re.M)
    assert len(commands) == 2
    subprocess.run(["bash", "-c", "set -e\n" + "\n".join(commands)], cwd=d, check=True,
                   env={**os.environ, "CC": "cc"})
    return d / MODEM_SENSORS


def test_modem_sensors_for_androids_linker(modem_sensors):
    dynamic = readelf("-d", modem_sensors)
    # Only the image's libdl.so: no glibc
    assert re.findall(r"\(NEEDED\).*\[(.*)\]", dynamic) == ["libdl.so"]
    assert f"Library soname: [{MODEM_SENSORS}]" in dynamic
    symbols = readelf("--dyn-syms", modem_sensors)
    assert re.findall(r" GLOBAL DEFAULT +\d+ (\S+)", symbols) == ["AServiceManager_waitForService"]
    assert set(re.findall(r" UND (\S+)", symbols)) == {"dlopen", "dlsym"}
    page = [line for line in readelf("-l", modem_sensors).splitlines() if line.strip().startswith("LOAD")]
    assert page and all(line.split()[-1] == "0x4000" for line in page)
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert f'install -Dm644 {MODEM_SENSORS} -t "$o/vendor/lib64"' in pkgbuild


def test_modem_sensors_asks_for_the_bridges_instance_only(tmp_path):
    if shutil.which("cc") is None:
        pytest.skip("no C compiler")
    (tmp_path / "t.c").write_text(r"""
#include <stdio.h>
#include <string.h>
static int have_library = 1, have_symbol = 1;
static void *wait(const char *name) { printf("wait %s\n", name ? name : "-"); return "service"; }
void *test_dlopen(const char *name, int flags) { printf("dlopen %s %d\n", name, flags); return have_library ? "lib" : NULL; }
void *test_dlsym(void *lib, const char *name) { printf("dlsym %s\n", name); return have_symbol ? (void *)wait : NULL; }
#define dlopen test_dlopen
#define dlsym test_dlsym
#include "modem-sensors.c"
int main(void)
{
	const char *names[] = {PLACEHOLDER, "android.frameworks.sensorservice.ISensorManager/defaul",
			       "android.frameworks.sensorservice.ISensorManager/default2", "android.hardware.power.IPower/default",
			       "", NULL};
	for (int i = 0; i < 6; i++)
		printf("got %s\n", (char *)AServiceManager_waitForService(names[i]));
	have_symbol = 0;
	printf("got %d\n", AServiceManager_waitForService(PLACEHOLDER) != NULL);
	have_library = 0;
	printf("got %d\n", AServiceManager_waitForService(PLACEHOLDER) != NULL);
	return 0;
}
""")
    subprocess.run(["cc", "-Wall", "-I", str(CTWO), "-o", str(tmp_path / "t"), str(tmp_path / "t.c")], check=True)
    out = subprocess.run([str(tmp_path / "t")], capture_output=True, text=True, check=True).stdout.splitlines()
    manager = "android.frameworks.sensorservice.ISensorManager"
    assert [line[5:] for line in out if line.startswith("wait ")] == [
        f"{manager}/modem", f"{manager}/defaul", f"{manager}/default2", "android.hardware.power.IPower/default", "", "-"]
    assert out[:2] == ["dlopen libbinder_ndk.so 2", "dlsym AServiceManager_waitForService"]
    assert [line for line in out if line.startswith("got ")] == ["got service"] * 6 + ["got 0"] * 2


def test_modem_sensors_and_the_bridge_name_the_same_service():
    source = (CTWO / "modem-sensors.c").read_text()
    bridge = (PKG / "sensor-proxy-bridge" / "sensor-proxy-bridge.c").read_text()
    name = re.search(r'#define SENSORS "([^"]+)"', source).group(1)
    iface = re.search(r'#define MODEM_IFACE "([^"]+)"', bridge).group(1)
    variable = re.search(r'#define MODEM_ENV "([^"]+)"', bridge).group(1)
    dropin = {(s, k): v for s, k, v in unit_lines(CTWO / "ctwo-sensor-proxy-bridge.conf")}
    instance = dropin["Service", "Environment"].removeprefix(f"{variable}=")
    assert name == f"{iface}/{instance}"
    library = VENDOR / "lib64" / "libsensorndkbridge.so"
    if not library.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    data = library.read_bytes()
    assert b"AServiceManager_waitForService" in data
    # Version 1 of the interface, as the vendor's client library has it
    digest = re.search(r'#define MODEM_HASH "([0-9a-f]{40})"', bridge).group(1)
    assert digest.encode() in (VENDOR / "lib64" / "android.frameworks.sensorservice-V1-ndk.so").read_bytes()


def test_tethering_stand_in_for_androids_linker(stand_in):
    dynamic = readelf("-d", stand_in)
    # no libc: Android's linker has bionic, not glibc
    assert "(NEEDED)" not in dynamic
    assert f"Library soname: [{STAND_IN}]" in dynamic
    assert "(GNU_HASH)" in dynamic and "(HASH)" in dynamic
    symbols = {line.split()[-1] for line in readelf("--dyn-syms", stand_in).splitlines()
               if " FUNC " in line and " GLOBAL " in line and " UND " not in line}
    assert symbols == {f"AConnectivityNative_{name}@@LIBCONNECTIVITY_NATIVE" for name in (
        "blockPortForBind", "unblockPortForBind", "unblockAllPortsForBind", "getPortsBlockedForBind")}
    # no makepkg flags: their stack protector and fortified functions need a libc
    assert "__stack_chk" not in readelf("--dyn-syms", stand_in)
    page = [line for line in readelf("-l", stand_in).splitlines() if line.strip().startswith("LOAD")]
    assert page and all(line.split()[-1] == "0x4000" for line in page)


def test_tethering_stand_in_has_what_the_vendors_files_ask_for(stand_in):
    ours = {line.split()[-1].replace("@@", "@") for line in readelf("--dyn-syms", stand_in).splitlines()
            if " FUNC " in line and " UND " not in line}
    for path in nicmd_vendor_files():
        assert STAND_IN in readelf("-d", path), path.name
        # name@version, as readelf shows an undefined symbol ("... UND name@version (n)")
        wanted = set(re.findall(r"\bUND (AConnectivityNative_\w+@\w+)", readelf("--dyn-syms", path)))
        assert wanted and wanted <= ours, path.name


def test_tethering_stand_in_merged_into_the_vendors_libraries():
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert f'install -Dm644 {STAND_IN} -t "$o/vendor/lib64"' in pkgbuild
    # a file the image lacks can only be merged in: mount-halium-overlay binds only files that exist
    assert 'touch "$o/vendor/lib64/.halium-overlay-dir"' in pkgbuild
    for name in ("connectivity-native.c", "connectivity-native.map"):
        assert f"\t{name}\n" in pkgbuild.split("\nsource=(")[1].split(")")[0] + "\n"


def test_nicmd_starts_from_the_vendors_own_file():
    # no overlay file in place of nicmd.rc: the vendor's makes its socket directory and starts it
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert "/vendor/etc/init/nicmd.rc" not in pkgbuild
    assert not re.search(r"for rc in [^;]*\bnicmd\b", pkgbuild)
    real = FIRMWARE_INIT / "nicmd.rc"
    if not real.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    text = real.read_text()
    assert "service vendor.nicmd /system/vendor/bin/nicmd" in text
    assert "mkdir /dev/socket/nicmd 0750 radio radio" in text


def test_netd_interface_is_the_one_nicmd_asks_for():
    src = (CTWO / "ctwo-netd.c").read_text()
    name = re.search(r'#define NETD_IFACE "([^"]+)"', src).group(1)
    digest = re.search(r'#define NETD_HASH "([0-9a-f]{40})"', src).group(1)
    assert name == "android.system.net.netd.INetd"
    assert '#define NETD_NAME NETD_IFACE "/default"' in src
    # the vendor's client library of version 1: its name and hash
    client = VENDOR / "lib64" / "android.system.net.netd-V1-ndk.so"
    if not client.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    data = client.read_bytes()
    assert name.encode() in data and digest.encode() in data
    assert (f"{name}/default".encode() in (VENDOR / "lib64" / "libnicm_modemproxy.so").read_bytes())


def test_netd_after_the_container_without_capabilities():
    settings = unit_lines(CTWO / "ctwo-netd.service")
    unit = {(s, k): v for s, k, v in settings}
    assert unit["Unit", "After"] == unit["Unit", "Requires"] == "lxc-android-config.service"
    assert unit["Service", "ExecStart"] == "/usr/lib/ctwo/ctwo-netd"
    assert unit["Service", "Restart"] == "on-failure"
    # root for the service manager (app IDs may not register), with no capabilities at all
    assert "User" not in {k for s, k, v in settings} and "DynamicUser" not in {k for s, k, v in settings}
    assert unit["Service", "CapabilityBoundingSet"] == ""
    assert [v for s, k, v in settings if k == "DeviceAllow"] == ["/dev/binderfs/binder rw"]
    assert unit["Service", "DevicePolicy"] == "closed"
    assert unit["Service", "PrivateNetwork"] == "yes"
    assert unit["Service", "RestrictAddressFamilies"] == "AF_UNIX"
    assert unit["Install", "WantedBy"] == "multi-user.target"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-netd -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert 'install -Dm644 ctwo-netd.service -t "$pkgdir/usr/lib/systemd/system"' in pkgbuild
    assert 'ln -s ../ctwo-netd.service "$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"' in pkgbuild
    assert "-o ctwo-netd ctwo-netd.c" in pkgbuild
    assert '#define BINDER_DEVICE "/dev/binder"' in (CTWO / "ctwo-netd.c").read_text()


def nicmd_renew(tmp_path, first=False, state="running", setprop_fails=False):
    """Runs ctwo-nicmd-renew with timeout, sleep and lxc-attach as stubs that log their arguments;
    @first: no start of oFono came before. Returns (code, stderr, calls, flag)."""
    flag = tmp_path / "ofono-started"
    if not first:
        flag.write_text("")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "calls.log"
    (bin_ / "timeout").write_text(f'#!/bin/sh\necho "timeout $1" >> "{log}"\nshift\nexec "$@"\n')
    (bin_ / "sleep").write_text(f'#!/bin/sh\necho "sleep $*" >> "{log}"\n')
    answer = f"echo {state}" if state is not None else "exit 1"
    (bin_ / "lxc-attach").write_text(
        f'#!/bin/sh\necho "lxc-attach $*" >> "{log}"\n'
        f'case "$*" in *getprop*) {answer};; *setprop*) exit {1 if setprop_fails else 0};; esac\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    script = tmp_path / "ctwo-nicmd-renew"
    script.write_text((CTWO / "ctwo-nicmd-renew").read_text().replace("/run/ctwo-nicmd-renew", str(flag)))
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env)
    return r.returncode, r.stderr, log.read_text().splitlines() if log.exists() else [], flag


GETPROP = "lxc-attach -n android -- /system/bin/getprop init.svc.vendor.nicmd"
SETPROP = "lxc-attach -n android -- /system/bin/setprop ctl.restart vendor.nicmd"


def test_nicmd_left_alone_at_oFonos_first_start(tmp_path):
    """The first start of oFono comes before nicmd's own."""
    code, err, calls, flag = nicmd_renew(tmp_path, first=True)
    assert code == 0 and calls == [] and err == ""
    assert flag.exists(), "the next start is a second one"


def test_nicmd_restarted_with_every_later_start_of_oFono(tmp_path):
    """After oFono's second connection to the radio the nicmd from boot brings up no data call
    over the Wi-Fi, and IMS stays away until nicmd starts anew (measured 2026-12-24)."""
    code, err, calls, flag = nicmd_renew(tmp_path)
    assert code == 0
    assert calls == ["timeout 20", GETPROP, "sleep 2", "timeout 20", SETPROP]
    assert "ctwo-nicmd-renew: nicmd restarted after oFono's new start" in err
    assert flag.exists()


@pytest.mark.parametrize("state,said", [("stopped", "(stopped)"), ("", "(no answer)"),
                                        (None, "(no answer)")])
def test_nicmd_that_does_not_run_is_left_to_the_container(tmp_path, state, said):
    """ctl.restart would start a nicmd that init has not started yet, or one that stopped."""
    code, err, calls, _ = nicmd_renew(tmp_path, state=state)
    assert code == 0 and SETPROP not in calls and "sleep 2" not in calls
    assert f"nicmd is not running {said}, left to the container" in err


def test_nicmd_restart_that_fails_is_an_error_oFono_ignores(tmp_path):
    code, err, calls, _ = nicmd_renew(tmp_path, setprop_fails=True)
    assert code != 0 and calls[-1] == SETPROP and "restarted" not in err
    dropin = ini(CTWO / "ctwo-ofono-nicmd.conf")
    assert dropin["Service"]["ExecStartPost"].startswith("-")


IMS = '{"type":"a{sv}","data":[{"Registered":{"type":"b","data":%s},"VoiceCapable":{"type":"b","data":%s}}]}'
NO_CALLS = '{"type":"a(oa{sv})","data":[[]]}'
A_CALL = '{"type":"a(oa{sv})","data":[[["/ril_1/voicecall01",{"State":{"type":"s","data":"active"}}]]]}'


def nicmd_hung(tmp_path, ims=("false", None), calls=NO_CALLS, times=1, setprop_fails=False):
    """Runs `ctwo-nicmd-renew hung` with busctl answering for oFono: IMS of the two slots registered or
    not (None: no such interface), the calls of the second one. Returns the restarts and stderr."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    log.write_text("")
    cases = ""
    for slot, state in enumerate(ims):
        if state is not None:
            cases += f"*'/ril_{slot} org.ofono.IpMultimediaSystem GetProperties') echo '{IMS % (state, state)}' ;;\n"
    cases += f"*'/ril_1 org.ofono.VoiceCallManager GetCalls') echo '{calls}' ;;\n"
    (bin_ / "busctl").write_text(f'#!/bin/sh\ncase "$*" in\n{cases}*) echo "no such interface" >&2; exit 1 ;;\nesac\n')
    (bin_ / "timeout").write_text('#!/bin/sh\nshift\nexec "$@"\n')
    (bin_ / "sleep").write_text("#!/bin/sh\n")
    (bin_ / "lxc-attach").write_text(
        f'#!/bin/sh\necho "lxc-attach $*" >> "{log}"\n'
        f'case "$*" in *getprop*) echo running;; *setprop*) exit {1 if setprop_fails else 0};; esac\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    script = tmp_path / "ctwo-nicmd-renew"
    script.write_text((CTWO / "ctwo-nicmd-renew").read_text()
                      .replace("/run/ctwo-nicmd-renew", str(tmp_path / "ofono-started"))
                      .replace("/run/ctwo-nicmd-hung", str(tmp_path / "hung")))
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}")
    err = ""
    for _ in range(times):
        r = subprocess.run(["sh", str(script), "hung"], capture_output=True, text=True, env=env)
        err += r.stderr
        assert r.returncode == (1 if setprop_fails else 0)
    assert not (tmp_path / "ofono-started").exists(), "oFono's first start is still to come"
    return log.read_text().splitlines().count(SETPROP), err


def test_a_hung_nicmd_is_restarted_three_times_at_most(tmp_path):
    """The hang without a second start of oFono (measured 2026-12-28)."""
    restarts, err = nicmd_hung(tmp_path)
    assert restarts == 1 and "ctwo-nicmd-renew: nicmd restarted after a hang" in err
    assert nicmd_hung(tmp_path, times=4)[0] == 2


@pytest.mark.parametrize("ims", [("true", None), ("false", "true"), (None, "true")])
def test_a_registered_ims_keeps_its_nicmd(tmp_path, ims):
    assert nicmd_hung(tmp_path, ims=ims) == (0, "")
    assert not (tmp_path / "hung").exists(), "not a try"


def test_no_restart_during_a_call(tmp_path):
    restarts, err = nicmd_hung(tmp_path, ims=(None, "false"), calls=A_CALL)
    assert restarts == 0 and "left alone during a call" in err and not (tmp_path / "hung").exists()


def test_a_restart_after_a_hang_that_fails_is_seen(tmp_path):
    restarts, err = nicmd_hung(tmp_path, setprop_fails=True)
    assert restarts == 1 and "restarted" not in err


def test_the_hang_ctwo_netd_notes_starts_the_script():
    path = {(s, k): v for s, k, v in unit_lines(CTWO / "ctwo-nicmd-renew.path")}
    netd = {(s, k): v for s, k, v in unit_lines(CTWO / "ctwo-netd.service")}
    note = path["Path", "PathChanged"]
    assert f'#define HANG_FILE "{note}"' in (CTWO / "ctwo-netd.c").read_text()
    assert note.startswith(f'/run/{netd["Service", "RuntimeDirectory"]}/')
    service = {(s, k): v for s, k, v in unit_lines(CTWO / "ctwo-nicmd-renew.service")}
    assert service["Service", "ExecStart"] == "/usr/lib/ctwo/ctwo-nicmd-renew hung"
    assert service["Service", "Type"] == "oneshot" and service["Service", "SyslogLevel"] == "notice"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert ('install -Dm644 ctwo-nicmd-renew.path ctwo-nicmd-renew.service '
            '-t "$pkgdir/usr/lib/systemd/system"') in pkgbuild
    assert 'ln -s ../ctwo-nicmd-renew.path "$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"' in pkgbuild


def test_nicmd_renewed_after_oFonos_start_outside_its_sandbox():
    dropin = ini(CTWO / "ctwo-ofono-nicmd.conf")
    # "+": lxc-attach needs what oFono's sandbox takes away
    assert dropin["Service"]["ExecStartPost"] == "-+/usr/lib/ctwo/ctwo-nicmd-renew"
    assert set(dropin.sections()) == {"Service"}
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-nicmd-renew -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert ('install -Dm644 ctwo-ofono-nicmd.conf '
            '"$pkgdir/usr/lib/systemd/system/ofono.service.d/ctwo-nicmd.conf"') in pkgbuild
    # What the script writes reaches the journal: oFono's stderr is stored at notice
    base = {(s, k): v for s, k, v in unit_lines(PKG / "pocketarch-base" / "ofono-plinius.conf")}
    assert base["Service", "StandardError"] == "journal"
    assert base["Service", "SyslogLevel"] == "notice"
    assert (CTWO / "ctwo-nicmd-renew").read_text().startswith("#!/bin/sh\n")


def modem_start(tmp_path, procs):
    """Runs ctwo-modem-start on a remoteproc tree of {name: state}; returns (code, states)."""
    import subprocess
    base = tmp_path / "remoteproc"
    for i, (name, state) in enumerate(procs.items()):
        d = base / f"remoteproc{i}"
        d.mkdir(parents=True)
        (d / "name").write_text(name + "\n")
        (d / "state").write_text(state + "\n")
    script = tmp_path / "ctwo-modem-start"
    script.write_text((CTWO / "ctwo-modem-start").read_text()
                      .replace("/sys/class/remoteproc", str(base)))
    r = subprocess.run(["sh", str(script)], capture_output=True, text=True)
    states = {(base / f"remoteproc{i}" / "name").read_text().strip():
              (base / f"remoteproc{i}" / "state").read_text().strip() for i in range(len(procs))}
    return r.returncode, states, r.stderr


def test_modem_started_when_offline(tmp_path):
    code, states, _ = modem_start(tmp_path, {"3000000.remoteproc-adsp": "running",
                                             "4080000.remoteproc-mss": "offline"})
    assert code == 0
    assert states == {"3000000.remoteproc-adsp": "running", "4080000.remoteproc-mss": "start"}


def test_running_modem_left_alone(tmp_path):
    code, states, _ = modem_start(tmp_path, {"4080000.remoteproc-mss": "running"})
    assert code == 0 and states == {"4080000.remoteproc-mss": "running"}


def test_no_modem_processor_fails(tmp_path):
    code, states, err = modem_start(tmp_path, {"3000000.remoteproc-adsp": "running"})
    assert code == 1 and "no modem processor" in err
    assert states == {"3000000.remoteproc-adsp": "running"}


def test_modem_service_after_the_firmware_before_ofono():
    unit = ini(CTWO / "ctwo-modem.service")
    # The service that mounts the firmware, never its mount unit: that one only comes into being
    # with the mount, and systemd dropped the job at boot
    assert unit["Unit"]["Requires"] == unit["Unit"]["After"] == "mount-android-partitions.service"
    assert ".mount" not in (CTWO / "ctwo-modem.service").read_text().split("[Service]")[0]
    assert unit["Unit"]["Before"] == "ofono.service"
    assert unit["Service"]["ExecStart"] == "/usr/lib/ctwo/ctwo-modem-start"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-modem-start -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert ('ln -s ../ctwo-modem.service "$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"'
            in pkgbuild)


def test_android_services_without_a_client_stay_off():
    rc = (CTWO / "halium-android-off.rc").read_text()
    assert all(l.startswith("#") for l in rc.splitlines() if l.strip())
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert "for rc in vendor.dpmd init.time_daemon qesdk-secmanager; do" in pkgbuild
    assert 'install -Dm644 halium-android-off.rc "$o/vendor/etc/init/$rc.rc"' in pkgbuild
    # Each service the comment names, with the file it is defined in replaced
    for service in ("vendor.dpmd", "vendor.qms", "time_daemon", "vendor.qesdk-securitymgr"):
        assert f"#   {service}" in rc or f", {service}" in rc
    # nicmd runs: mobile data and IMS need it
    assert "#   vendor.nicmd" not in rc and ", vendor.nicmd" not in rc


def test_vendor_services_overridden_and_disabled():
    text = (CTWO / "halium-services-off.rc").read_text()
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
    blocks = "\n".join(lines).split("service ")[1:]
    services = {b.splitlines()[0]: set(b.splitlines()[1:]) for b in blocks}
    assert set(services) == {"time_daemon /vendor/bin/time_daemon",
                             "vendor.cnss_diag /system/vendor/bin/cnss_diag -q -f -t HELIUM",
                             "vendor.qcrild /vendor/bin/hw/qcrilNrd"}
    # override replaces the vendor's definition, disabled keeps class_start from it
    assert all({"override", "disabled"} <= options for options in services.values())
    # the vendor's user and groups stay: only override and disabled are added
    assert services["vendor.cnss_diag /system/vendor/bin/cnss_diag -q -f -t HELIUM"] == {
        "override", "class main", "user system",
        "group system wifi inet sdcard_rw media_rw diag", "oneshot", "disabled"}
    # each service the comment names
    assert "#   time_daemon" in text and "#   vendor.cnss_diag" in text
    assert ('install -Dm644 halium-services-off.rc "$o/vendor/etc/init/qms.rc"'
            in (CTWO / "PKGBUILD").read_text())


def rc_service(text, name):
    """The options of a service in an init file"""
    block = re.search(rf"^service {re.escape(name)}\n((?:[ \t]+.*\n?|\n)*)", text, re.M).group(1)
    return [line.strip() for line in block.splitlines() if line.strip()]


def test_radio_service_as_the_vendors_but_for_its_transmit_power():
    ours = rc_service((CTWO / "halium-services-off.rc").read_text(), "vendor.qcrild /vendor/bin/hw/qcrilNrd")
    assert f"setenv LD_PRELOAD {MODEM_SENSORS}" in ours
    # audio-hal-bridge runs as the phone's user, whom pocketarch-base puts into Android's group audio
    assert "socket cutback stream 660 audioserver audio" in ours
    real = FIRMWARE_INIT / "qcrilNrd.rc"
    if not real.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    vendor = rc_service(real.read_text(), "vendor.qcrild /vendor/bin/hw/qcrilNrd")
    assert set(vendor) - set(ours) == {"socket cutback stream 660 audioserver radio"}
    assert set(ours) - set(vendor) == {"override", "socket cutback stream 660 audioserver audio",
                                       f"setenv LD_PRELOAD {MODEM_SENSORS}"}
    # init reads the files by name: the vendor's definition before the one that overrides it
    assert "qcrilNrd.rc" < "qms.rc"


def test_peripheral_manager_runs_for_the_radio():
    # qcrild waits for vendor.qcom.PeripheralManager before it registers the IRadio services, so
    # no overlay file may take vendor.per_mgr off
    for rc in CTWO.glob("*.rc"):
        defs = [l.split()[1] for l in rc.read_text().splitlines() if l.startswith("service ")]
        assert "vendor.per_mgr" not in defs, rc.name


def test_dust_as_on_every_phone():
    # pocketarch-ambient draws through wl_egl_window, so its frames reach phoc over android_wlegl
    # too: no override of pocketarch-base's dust any more
    base = PKG / "pocketarch-base" / "90-plinius.gschema.override"
    assert "effect='dust'" in base.read_text()
    assert not list(CTWO.glob("*.gschema.override"))
    assert "gschema.override" not in (CTWO / "PKGBUILD").read_text()
    assert "wl_egl_window_create" in (PKG / "pocketarch-ambient" / "plinius-ambient.c").read_text()


def test_androids_zram_under_its_android_path():
    (zram,) = [r for r in rules() if "zram" in r]
    assert 'SUBSYSTEM=="block"' in zram and 'KERNEL=="zram[0-9]*"' in zram
    assert 'SYMLINK+="block/%k"' in zram


def rules():
    # udev joins lines ending in a backslash
    text = (CTWO / "60-ctwo.rules").read_text().replace("\\\n", " ")
    return [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]


def test_partitions_under_androids_names_for_utags():
    (names,) = [r for r in rules() if "by-name" in r]
    # only partitions of the UFS controller the utags driver names, by their GPT names
    assert 'KERNELS=="1d84000.ufshc"' in names and 'ENV{PARTNAME}=="?*"' in names
    assert 'SYMLINK+="block/platform/soc/1d84000.ufshc/by-name/$env{PARTNAME}"' in names
    assert 'SYMLINK+="block/bootdevice/by-name/$env{PARTNAME}"' in names
    assert 'ACTION' not in names, "the names must also survive change events"


def test_utags_reloaded_once_its_partitions_are_named():
    reloads = {re.search(r'ENV\{PARTNAME\}=="(\w+)"', r).group(1): r for r in rules() if "reload" in r}
    assert set(reloads) == {"utags", "hw"}
    for part, rule in reloads.items():
        proc = {"utags": "config", "hw": "hw"}[part]
        assert 'ACTION=="add"' in rule and 'KERNELS=="1d84000.ufshc"' in rule
        # a kernel without the driver has no such file: the rule then does nothing
        assert f'TEST=="/proc/{proc}/reload"' in rule
        assert f"RUN+=\"/usr/bin/sh -c 'echo 1 > /proc/{proc}/reload'\"" in rule


def test_the_levels_the_panel_is_normally_used_at():
    """Phosh reads both names (pocketarch-phosh 0196); above 14056 is the panel's sunlight mode"""
    (rule,) = [r for r in rules() if "backlight" in r]
    assert 'SUBSYSTEM=="backlight"' in rule and 'KERNEL=="panel0-backlight"' in rule
    # change events (each new level sends one) write the device's properties anew
    assert 'ACTION!="remove"' in rule
    given = dict(re.findall(r'ENV\{(\w+)\}="(\d+)"', rule))
    assert given == {"POCKETARCH_BACKLIGHT_MIN": "647", "POCKETARCH_BACKLIGHT_MAX": "14056"}
    (patch,) = (CTWO.parent / "pocketarch-phosh").glob("0196-*.patch")
    assert all(f'"{name}"' in patch.read_text() for name in given)


def test_networkmanager_leaves_the_factory_test_link():
    (net,) = [r for r in rules() if 'SUBSYSTEM=="net"' in r]
    assert 'KERNEL=="tcmd0"' in net and 'ENV{NM_UNMANAGED}="1"' in net
    assert ('install -Dm644 60-ctwo.rules -t "$pkgdir/usr/lib/udev/rules.d"'
            in (CTWO / "PKGBUILD").read_text())


def test_no_login_on_the_hypervisor_console():
    assert ('ln -s /dev/null "$pkgdir/usr/lib/systemd/system/serial-getty@hvc0.service"'
            in (CTWO / "PKGBUILD").read_text())


def test_audio_and_camera_bridges_run_unconditioned():
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    # audio-hal-bridge loads Qualcomm's HAL once the system heap is open (next test); the camera
    # bridge once netbpfload.rc is there (test below)
    assert "audio-hal-bridge.service.d" not in pkgbuild
    assert "camera-hal-bridge.service.d" not in pkgbuild
    assert not (CTWO / "ctwo-hal-bridge.conf").exists()
    assert list(PKG.glob("*/audio-hal-bridge.service"))


def test_system_heap_open_as_on_android():
    (heap,) = [r for r in rules() if 'SUBSYSTEM=="dma_heap"' in r]
    kernels = re.search(r'KERNEL=="([^"]+)"', heap).group(1).split("|")
    # Android's names of the system heap; the qcom,* heaps come from the vendor's rules
    assert "system" in kernels and not any(k.startswith("qcom") for k in kernels)
    assert re.search(r"^ACTION==\"add\|change\", SUBSYSTEM==\"dma_heap\", KERNEL==\"qcom,\*\"",
                     (CTWO / "70-ctwo-android.rules").read_text(), re.M)
    # readable for everyone, as in Android's ueventd.rc: allocating needs no write access, and
    # nobody but root may write
    assert 'MODE="0444"' in heap
    assert 'OWNER="aid_system"' in heap and 'GROUP="aid_system"' in heap
    assert re.search(r"^u aid_system 1000 ", (CTWO / "ctwo-android.sysusers").read_text(), re.M)


def test_raw_sound_card_hidden():
    conf = (CTWO / "50-ctwo-audio.conf").read_text()
    body = "\n".join(l for l in conf.splitlines() if not l.lstrip().startswith("#"))
    # WirePlumber's name for the card of the AudioReach platform device (soc:spf_core_platform:sound)
    alsa = body[body.index("monitor.alsa.rules"):body.index("wireplumber.components")]
    assert re.findall(r'device\.name = "([^"]+)"', alsa) == ["alsa_card.platform-soc_spf_core_platform_sound"]
    assert re.search(r"device\.disabled = true", alsa)
    assert body.count("{") == body.count("}") and body.count("[") == body.count("]")
    assert ('install -Dm644 50-ctwo-audio.conf -t "$pkgdir/usr/share/wireplumber/wireplumber.conf.d"'
            in (CTWO / "PKGBUILD").read_text())


def test_bluetooth_only_in_the_roles_of_a_phone():
    conf = (CTWO / "50-ctwo-audio.conf").read_text()
    body = "\n".join(l for l in conf.splitlines() if not l.lstrip().startswith("#"))
    roles = re.search(r"monitor\.bluez\.properties = \{\s*bluez5\.roles = \[([^\]]*)\]", body)
    # No headset role: oFono holds the hands-free unit (hfp_hf), WirePlumber's own failed
    assert roles and roles.group(1).split() == ["a2dp_source", "hfp_ag", "hsp_ag"]
    # The same roles as the Plinius's
    plinius = (PKG / "mt6878-device" / "50-plinius-audio.conf").read_text()
    assert "bluez5.roles = [ a2dp_source hfp_ag hsp_ag ]" in plinius


def audio_conf():
    conf = (CTWO / "50-ctwo-audio.conf").read_text()
    return "\n".join(l for l in conf.splitlines() if not l.lstrip().startswith("#"))


def test_bluetooth_headset_rules_as_on_the_plinius():
    body = audio_conf()
    plinius = (PKG / "mt6878-device" / "50-plinius-audio.conf").read_text()
    # The hooks of pocketarch-base: a new headset becomes the default, hands-free only while the
    # bridge needs it; the settings that go with them, word for word as on the Plinius
    for line in ("name = plinius/new-device-default.lua, type = script/lua",
                 "name = plinius/bt-hands-free-profile.lua, type = script/lua",
                 "policy.plinius-new-device = required", "policy.plinius-bt-hands-free = required",
                 "bluetooth.autoswitch-to-headset-profile = false",
                 'bluez5.hfphsp-backend-native-modem = "any"',
                 "bluez5.auto-connect = [ a2dp_sink hfp_hf hsp_hs ]"):
        assert line in body and line in plinius, line
    base = (PKG / "pocketarch-base" / "PKGBUILD").read_text()
    for script in ("new-device-default", "bt-hands-free-profile"):
        assert f'"$pkgdir/usr/share/wireplumber/scripts/plinius/{script}.lua"' in base
    assert body.count("{") == body.count("}") and body.count("[") == body.count("]")


def test_headset_voice_through_the_audio_dsp():
    body = audio_conf()
    # PipeWire moves no SCO data (Qualcomm's HAL never answers it over HCI), the vendor data path
    assert "bluez5.hw-offload-sco = true" in body and "bluez5.hw-offload-datapath = 1" in body
    # The hook that lets PipeWire open the link, behind a virtual component
    assert re.search(r"name = ctwo/sco-offload\.lua, type = script/lua\s*provides = hooks\.device\.ctwo-sco-offload",
                     body)
    assert re.search(r"provides = policy\.ctwo-sco-offload\s*wants = \[ hooks\.device\.ctwo-sco-offload \]", body)
    assert "policy.ctwo-sco-offload = required" in body
    # The gateway leaves out the dummy call itself while the modem has a call (pipewire-audio
    # 0006): no device rule that drops it for every SCO link
    assert "disable-dummy-call" not in body
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert re.search(r"^\tctwo-sco-offload\.lua$", pkgbuild, re.M)
    assert ('install -Dm644 ctwo-sco-offload.lua "$pkgdir/usr/share/wireplumber/scripts/ctwo/sco-offload.lua"'
            in pkgbuild)
    assert "'audio-hal-bridge>=0.6-33'" in pkgbuild and "'pocketarch-pipewire-audio>=1:1.6.12-12'" in pkgbuild


def test_audio_conf_as_wireplumber_reads_it():
    dump = shutil.which("spa-json-dump")
    if dump is None:
        pytest.skip("no spa-json-dump (pipewire) on the host")
    r = subprocess.run([dump, str(CTWO / "50-ctwo-audio.conf")], capture_output=True, text=True,
                       timeout=10)
    assert r.returncode == 0, r.stderr
    conf = json.loads(r.stdout)
    components = conf["wireplumber.components"]
    hooks = {c["provides"]: c["name"] for c in components if c["type"] == "script/lua"}
    assert sorted(hooks.values()) == ["ctwo/sco-offload.lua", "plinius/bt-hands-free-profile.lua",
                                      "plinius/new-device-default.lua"]
    # Each hook through a required virtual component that only wants it: a broken hook does not
    # stop WirePlumber
    policies = {c["provides"]: c["wants"] for c in components if c["type"] == "virtual"}
    assert conf["wireplumber.profiles"]["main"] == {p: "required" for p in policies}
    assert sorted(w for wants in policies.values() for w in wants) == sorted(hooks)
    bluez = conf["monitor.bluez.properties"]
    assert bluez["bluez5.hw-offload-sco"] is True and bluez["bluez5.hw-offload-datapath"] == 1
    assert conf["wireplumber.settings"] == {"bluetooth.autoswitch-to-headset-profile": False}


# The kernel's codec offload (net/bluetooth/mgmt.c offload_codecs_uuid; the one
# `btmgmt exp-offload` switches)
CODEC_OFFLOAD = "a6695ace-ee7f-4fb9-881a-5fac66c629af"


def test_bluetoothd_with_codec_offload_and_no_other_experiment():
    ours = [l for l in (CTWO / "ctwo-bluetooth-offload.conf").read_text().splitlines()
            if l and not l.startswith("#")]
    # The offload alone: -E (BlueZ's LE Audio plugins) and the ISO socket come in the variables of
    # pocketarch-auracast, empty unless audio is shared (test_system_bluetooth_le_audio.py)
    assert ours == ["[Service]", "ExecStart=",
                    f"ExecStart=/usr/lib/bluetooth/bluetoothd --kernel={CODEC_OFFLOAD}"
                    "${LE_AUDIO_KERNEL_TOO} $LE_AUDIO"]
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert re.search(r"^\tctwo-bluetooth-offload\.conf$", pkgbuild, re.M)
    assert re.search(r'install -Dm644 ctwo-bluetooth-offload\.conf \\\n\t\t'
                     r'"\$pkgdir/usr/lib/systemd/system/bluetooth\.service\.d/60-[^"]+\.conf"', pkgbuild)


def test_netbpfload_version_for_android_16s_libmeminfo():
    """libmeminfo reads the BPF loader's version from the first line as it loads (in the camera
    bridge too) and aborts without it; the Halium image lacks the file"""
    rc = (CTWO / "halium-netbpfload.rc").read_text().splitlines()
    year, month, sdk, minor, qpr = map(int, re.fullmatch(r"# (\d{4}) (\d+) (\d+) (\d+) (\d+) #",
                                                        rc[0]).groups())
    assert (year, sdk) == (2025, 36) and 1 <= month <= 12 and minor >= 0 and qpr >= 0
    # no service: init in the container reads comments only
    assert all(l.startswith("#") for l in rc if l.strip())
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    # a file the image lacks can only be merged in: mount-halium-overlay binds only files that exist
    assert 'install -Dm644 halium-netbpfload.rc "$o/system/etc/init/netbpfload.rc"' in pkgbuild
    assert 'touch "$o/system/etc/init/.halium-overlay-dir"' in pkgbuild


def test_writeback_connectors_stay_off():
    phoc = ini(CTWO / "phoc.ini")
    assert [s for s in phoc.sections() if s.startswith("output:Virtual")] == ["output:Virtual-1",
                                                                             "output:Virtual-2"]
    assert all(phoc[s]["enable"] == "false" for s in ("output:Virtual-1", "output:Virtual-2"))
    # the panel and the USB-C display port stay as phoc finds them
    assert "enable" not in phoc["output:DSI-1"] and "output:DP-1" not in phoc


def test_started_slot_marked_successful():
    # Without the mark the bootloader counts the slot down to unbootable and starts the other one
    unit = ini(CTWO / "ctwo-boot-successful.service")
    # Only once the login screen is up, as Android's update_verifier waits for the started phone
    assert unit["Unit"]["Requisite"] == "display-manager.service"
    assert unit["Unit"]["After"].split() == ["display-manager.service",
                                             "android-set-boot-completion-property.service"]
    assert unit["Service"]["Type"] == "oneshot"
    assert unit["Service"]["ExecStart"] == "lxc-attach -n android -- /system/bin/bootctl mark-boot-successful"
    # The boot control HAL may answer later than the container: retried, within a limit
    assert unit["Service"]["Restart"] == "on-failure"
    assert int(unit["Unit"]["StartLimitBurst"]) * int(unit["Service"]["RestartSec"]) <= 10 * 60
    assert unit["Install"]["WantedBy"] == "multi-user.target"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm644 ctwo-boot-successful.service -t "$pkgdir/usr/lib/systemd/system"' in pkgbuild
    assert ('ln -s ../ctwo-boot-successful.service '
            '"$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"' in pkgbuild)


def test_camera_provider_sees_qualcomms_framework():
    """Without the property the camera provider takes Motorola's test list (main and front camera);
    with it the phone's own list with ultra-wide and telephoto"""
    rc = [l.strip() for l in (CTWO / "halium-qti-framework.rc").read_text().splitlines()
          if l.strip() and not l.lstrip().startswith("#")]
    # set by init before the vendor's services start (they read it once, as they start)
    assert rc == ["on early-init", "setprop ro.vendor.qti.va_aosp.support 1"]
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    # a new file in the image's init directory: merged in like netbpfload.rc
    assert 'install -Dm644 halium-qti-framework.rc "$o/system/etc/init/qti-framework.rc"' in pkgbuild
    assert 'touch "$o/system/etc/init/.halium-overlay-dir"' in pkgbuild


def test_media_profiles_of_the_hardware_variant():
    rc = [l.strip() for l in (CTWO / "halium-media-profiles.rc").read_text().splitlines()
          if l.strip() and not l.lstrip().startswith("#")]
    # the file of the variant Qualcomm's media script found (_cliffs_v0 and the like), set as it
    # appears; the vendor's build.prop names one the image does not have
    assert rc == ["on property:vendor.media.target_variant=*",
                  "setprop media.settings.xml /vendor/etc/media_profiles${vendor.media.target_variant}.xml"]
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm644 halium-media-profiles.rc "$o/system/etc/init/media-profiles.rc"' in pkgbuild


# What the vendor's init.qccvendor.rc makes itself
QCC_VENDOR_MADE = {"/data/vendor/qcc", "/data/vendor/qcc/shared", "/data/vendor/qcc/shared/3",
                   "/data/vendor/qcc/shared/1501", "/data/vendor/qcc/shared/1503",
                   "/data/vendor/qcc/shared/qmct"}


def qcc_dirs():
    """The directories halium-qcc-dirs.rc makes, in its order; each line checked on the way"""
    rc = [l.strip() for l in (CTWO / "halium-qcc-dirs.rc").read_text().splitlines()
          if l.strip() and not l.lstrip().startswith("#")]
    # once data is mounted, before the late services (qcc-vendor among them) start
    assert rc[0] == "on post-fs-data"
    made = []
    for line in rc[1:]:
        verb, path, mode, user, group = line.split()
        # as the vendor makes the others: qcc-vendor runs as system
        assert (verb, mode, user, group) == ("mkdir", "0770", "system", "system")
        # Android's init makes no parents: each one exists before, the first one is /data/vendor.
        # The system's files are read before the vendor's, so qcc itself comes here first
        assert path.rsplit("/", 1)[0] in ["/data/vendor", *made]
        made.append(path)
    return made


def test_qcc_vendor_finds_the_directories_it_waits_for():
    """qcc-vendor offers vendor_qccsdkservice only once these exist; xtra-daemon gave up without it
    and was started again every minute (qccsyshal of Motorola's system makes them on Android)"""
    made = qcc_dirs()
    assert set(made) >= {"/data/vendor/qcc/up", "/data/vendor/qcc/up/1501", "/data/vendor/qcc/down",
                         "/data/vendor/qcc/down/101", "/data/vendor/qcc/down/1501",
                         "/data/vendor/qcc/local", "/data/vendor/qcc/decoded_sessions"}
    assert len(made) == len(set(made))
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    # a new file in the image's init directory: merged in like netbpfload.rc
    assert 'install -Dm644 halium-qcc-dirs.rc "$o/system/etc/init/qcc-dirs.rc"' in pkgbuild
    assert 'touch "$o/system/etc/init/.halium-overlay-dir"' in pkgbuild


def test_qcc_dirs_cover_every_directory_of_the_vendors_qcc_vendor():
    """Every directory below /data/vendor/qcc that Motorola's qcc-vendor names (files have a dot
    in their name) is made by the vendor's rc or by ours (build/ctwo holds the unpacked firmware)"""
    real = PKG.parent / "build" / "ctwo" / "a17" / "vendor" / "bin" / "qcc-vendor"
    if not real.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    named = {m.decode() for m in re.findall(rb"/data/vendor/qcc[A-Za-z0-9_/.-]*", real.read_bytes())}
    dirs = {p for p in named if "." not in p.rsplit("/", 1)[1]}
    assert "/data/vendor/qcc/decoded_sessions" in dirs
    assert dirs <= set(qcc_dirs()) | QCC_VENDOR_MADE


QCOM_CHARGER = "/sys/devices/platform/soc/soc:qcom,pmic_glink/soc:qcom,pmic_glink:qcom,battery_charger"
TOUCH_GESTURE = "/sys/class/touchscreen/primary/gesture"
FIRMWARE_INIT = PKG.parent / "build" / "ctwo" / "a17" / "vendor" / "etc" / "init"


def powershare_rc():
    return [l.strip() for l in (CTWO / "halium-powershare.rc").read_text().splitlines()
            if l.strip() and not l.lstrip().startswith("#")]


def test_powershare_hal_off_and_its_files_for_our_services():
    """Motorola's powershare HAL stays off (plinius-charge switches reverse charging), and the two
    files our services write as root without capabilities belong to root again"""
    lines = powershare_rc()
    # No service: the file it replaces defines only the HAL's
    assert not any(l.startswith("service ") for l in lines)
    # After the vendor's chown lines of "on boot"
    assert lines[0] == "on property:sys.boot_completed=1"
    chown = {l.split()[3]: tuple(l.split()[1:3]) for l in lines if l.startswith("chown ")}
    chmod = {l.split()[2]: l.split()[1] for l in lines if l.startswith("chmod ")}
    tx = QCOM_CHARGER + "/tx_mode"
    assert chown == {tx: ("root", "root"), TOUCH_GESTURE: ("root", "system")}
    assert chmod == {tx: "0644", TOUCH_GESTURE: "0664"}
    assert len(lines) == 1 + len(chown) + len(chmod)
    # The files the services write
    charge = (PKG / "pocketarch-charge" / "plinius-charge.c").read_text()
    assert f'#define QCOM_CHARGER "{QCOM_CHARGER}"' in charge
    assert 'QCOM_CHARGER "/tx_mode"' in charge
    wake = (PKG / "pocketarch-wake" / "plinius-wake.c").read_text()
    touch, name = TOUCH_GESTURE.rsplit("/", 1)
    assert f'#define MMI_TOUCH "{touch}"' in wake and f'#define MMI_GESTURE_NAME "{name}"' in wake
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert ('install -Dm644 halium-powershare.rc '
            '"$o/vendor/etc/init/motorola.hardware.wireless.powershare-service.rc"' in pkgbuild)
    # Updated phones get both services with the device package
    assert "'pocketarch-charge>=0.3'" in pkgbuild and "'pocketarch-wake>=0.7'" in pkgbuild


def test_charge_limit_and_reverse_charging_writable_in_the_sandbox():
    unit = (PKG / "pocketarch-charge" / "plinius-charge.service").read_text()
    # The charger's parent, not the charger: that appears after the service has started, and a path
    # missing then stays read-only (Battery Share could not be switched on)
    assert f"ReadWritePaths=-{QCOM_CHARGER.rsplit('/', 1)[0]}\n" in unit
    assert "battery_charger" not in unit
    # Each phone has one of the chargers only: none of them may stop the service from starting
    paths = [l for l in unit.splitlines() if l.startswith("ReadWritePaths=")]
    assert len(paths) == 3 and all(l.startswith("ReadWritePaths=-") for l in paths)


def test_powershare_rc_replaces_only_the_hal():
    """The vendor's file holds the HAL's service and nothing else that would be lost"""
    real = FIRMWARE_INIT / "motorola.hardware.wireless.powershare-service.rc"
    if not real.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    heads = [l for l in real.read_text().splitlines() if l.strip() and not l[0].isspace()]
    assert heads == ["service vendor.mot.powershare-hal "
                     "/vendor/bin/hw/motorola.hardware.wireless.powershare-service"]


def test_vendor_gives_the_gesture_switch_away_before_boot_completed():
    real = FIRMWARE_INIT / "hw" / "init.mmi.overlay.rc"
    if not real.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    section, found = None, []
    for line in real.read_text().splitlines():
        if line.startswith("on "):
            section = line
        elif TOUCH_GESTURE in line:
            found.append((section, line.split()[0]))
    assert found == [("on boot", "chown"), ("on boot", "chmod")]


def test_torch_through_the_flash_drivers_channels_and_switch():
    conf = (CTWO / "ctwo-torch.conf").read_text()
    lines = [l for l in conf.splitlines() if l and not l.startswith("#")]
    leds = "--switch led:switch_2 --channel led:torch_0 --channel led:torch_1"
    # the camera driver's channels (0, 1) and their switch; on and off alike, ExecStart= reset first
    assert lines[:5] == ["[Service]", "ExecStart=", f"ExecStart=/usr/bin/plinius-torch {leds}",
                         "ExecStopPost=", f"ExecStopPost=/usr/bin/plinius-torch --off {leds}"]
    # writable: the LEDs below the flash driver, nothing else of /sys
    rw = [l.split("=", 1)[1] for l in lines if l.startswith("ReadWritePaths=")]
    assert rw == ["/sys/devices/platform/soc/c42d000.qcom,spmi/spmi-0/0-01/"
                  "c42d000.qcom,spmi:qcom,pmxr2230@1:qcom,flash_led@ee00/leds"]
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert ('install -Dm644 ctwo-torch.conf "$pkgdir/usr/lib/systemd/system/plinius-torch.service.d/ctwo.conf"'
            in pkgbuild)
    # the daemon that knows --switch, and Phosh that takes its LED first
    assert "'pocketarch-torch>=0.5-9'" in pkgbuild and "'pocketarch-phosh>=0.59.0-92'" in pkgbuild


def udev_apply(rule, event):
    """Run one udev rule on an event's properties as udev does: == and != compare with shell
    globs (| for alternatives), = assigns; the rule's assignments apply only if all keys match."""
    import fnmatch
    out = dict(event)
    assigns = []
    for key, op, value in re.findall(r'([A-Z]+(?:\{\w+\})?)\s*(==|!=|=)\s*"([^"]*)"', rule):
        env = re.fullmatch(r"ENV\{(\w+)\}", key)
        name = env.group(1) if env else key
        if op == "=":
            assigns.append((name, value))
            continue
        hit = any(fnmatch.fnmatchcase(event.get(name, ""), alt) for alt in value.split("|"))
        if hit != (op == "=="):
            return out
    out.update(assigns)
    return out


def test_displayport_monitor_announced_as_drm_hotplug():
    (dp,) = [r for r in rules() if 'ENV{name}=="DP-*"' in r]
    card = {"ACTION": "change", "SUBSYSTEM": "drm", "KERNEL": "card0", "DEVTYPE": "drm_minor"}
    # msm-dp's own event at plugging and pulling (dp_display_send_hpd_event): phoc scans for it
    for status in ("connected", "disconnected"):
        qcom = {**card, "name": "DP-1", "status": status, "bpp": "0", "pattern": "0"}
        assert udev_apply(dp, qcom) == {**qcom, "HOTPLUG": "1"}
    # DRM's own hotplug keeps its CONNECTOR, and nothing else of the card becomes one: a lease
    # event, the panel's (DSI) or a connector's own device
    kernel = {**card, "HOTPLUG": "1", "CONNECTOR": "36"}
    assert udev_apply(dp, kernel) == kernel
    for other in ({**card, "LEASE": "1"},
                  {**card, "name": "DSI-1", "status": "connected"},
                  {**card, "KERNEL": "card0-DP-1", "DEVTYPE": "drm_connector", "name": "DP-1",
                   "status": "connected"},
                  {**card, "KERNEL": "renderD128", "name": "DP-1", "status": "connected"},
                  {**card, "ACTION": "add", "name": "DP-1", "status": "connected"}):
        assert "HOTPLUG" not in udev_apply(dp, other)
    # read by wlroots' session (read_udev_change_event) only as exactly "1"
    assert 'ENV{HOTPLUG}="1"' in dp


GPS_CONF = """# vendor gps.conf
DEBUG_LEVEL = 3
  GPS_LOCK = 3
NMEA_PROVIDER=0
"""


def gps_unlock(tmp_path, conf=GPS_CONF, bound=False):
    """Runs ctwo-gps-unlock on a vendor gps.conf in @tmp_path, with mount and mountpoint as stubs
    that log their arguments; returns (code, stderr, mount log)."""
    import subprocess
    vendor = tmp_path / "vendor" / "gps.conf"
    vendor.parent.mkdir()
    if conf is not None:
        vendor.write_text(conf)
    run = tmp_path / "run"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "mount.log"
    (bin_ / "mount").write_text(f'#!/bin/sh\necho "mount $*" >> "{log}"\n')
    (bin_ / "mountpoint").write_text(f'#!/bin/sh\necho "mountpoint $*" >> "{log}"\n'
                                     f'exit {0 if bound else 1}\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    script = tmp_path / "ctwo-gps-unlock"
    script.write_text((CTWO / "ctwo-gps-unlock").read_text()
                      .replace("/android/vendor/etc/gps.conf", str(vendor))
                      .replace("/run/ctwo-gps", str(run)))
    import os
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env)
    return r.returncode, r.stderr, log.read_text() if log.exists() else "", vendor, run


def test_gps_engine_unlocked_through_the_vendors_own_file(tmp_path):
    code, _, log, vendor, run = gps_unlock(tmp_path)
    assert code == 0
    built = (run / "gps.conf").read_text()
    # The vendor's settings kept, its own GPS_LOCK replaced by one line: bit 0 (the phone's own
    # fixes) clear, bits 1 to 11 (the kinds of client outside the phone, SUPL and the network's
    # signalling as 10 and 11) all set
    assert "DEBUG_LEVEL = 3\n" in built and "NMEA_PROVIDER=0\n" in built
    assert re.findall(r"^\s*GPS_LOCK\s*=.*$", built, re.M) == ["GPS_LOCK = 4094"]
    assert 4094 == sum(1 << bit for bit in range(1, 12))
    assert oct((run / "gps.conf").stat().st_mode & 0o777) == "0o644"
    # The vendor's file untouched, ours bound over it
    assert vendor.read_text() == GPS_CONF
    assert log.splitlines() == [f"mountpoint -q {vendor}", f"mount --bind {run}/gps.conf {vendor}"]


def test_gps_unlock_twice_binds_once(tmp_path):
    """A restart of the service never builds from the file it bound before."""
    code, _, log, _, run = gps_unlock(tmp_path, bound=True)
    assert code == 0 and not (run / "gps.conf").exists()
    assert "mount --bind" not in log


def test_gps_unlock_without_the_vendors_file_fails(tmp_path):
    code, err, log, _, _ = gps_unlock(tmp_path, conf=None)
    assert code == 1 and "no " in err and log == ""


def test_gps_unlock_before_the_container():
    unit = ini(CTWO / "ctwo-gps-unlock.service")
    assert unit["Unit"]["Before"] == "lxc-android-config.service"
    assert set(unit["Unit"]["After"].split()) == {
        "mount-android-system.service", "mount-android-partitions.service",
        "mount-halium-overlay.service"}
    assert unit["Install"]["WantedBy"] == "lxc-android-config.service"
    assert unit["Service"]["ExecStart"] == "/usr/lib/ctwo/ctwo-gps-unlock"
    # The bind mount has to reach the host's mount table: no mount namespace of its own
    for key in ("PrivateTmp", "ProtectSystem", "ProtectHome", "PrivateMounts", "ReadWritePaths"):
        assert key not in unit["Service"]
    assert unit["Service"]["CapabilityBoundingSet"] == "CAP_SYS_ADMIN"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-gps-unlock -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert ('ln -s ../ctwo-gps-unlock.service '
            '"$pkgdir/usr/lib/systemd/system/lxc-android-config.service.wants/"' in pkgbuild)


# --- Wi-Fi hardware filter in suspend (ctwo-wlan-filter) -------------------------------------------

WLAN_INI = """# The wifi ini file for rtwo

gDot11Mode=0
  gHwFilterMode = 1
gEnableMCAddrList=1
################# Moto Configuration End #################
END

# Note: Configuration parser would not read anything past the END marker
gHwFilterMode=0
"""


def wlan_filter(tmp_path, text=WLAN_INI, bound=False):
    """Runs ctwo-wlan-filter on a vendor WCNSS_qcom_cfg.ini in @tmp_path, with mount and
    mountpoint as stubs that log their arguments."""
    import os
    import subprocess
    vendor = tmp_path / "vendor" / "WCNSS_qcom_cfg.ini"
    vendor.parent.mkdir()
    if text is not None:
        vendor.write_text(text)
    run = tmp_path / "run"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "mount.log"
    (bin_ / "mount").write_text(f'#!/bin/sh\necho "mount $*" >> "{log}"\n')
    (bin_ / "mountpoint").write_text(f'#!/bin/sh\necho "mountpoint $*" >> "{log}"\n'
                                     f'exit {0 if bound else 1}\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    script = tmp_path / "ctwo-wlan-filter"
    script.write_text((CTWO / "ctwo-wlan-filter").read_text()
                      .replace("/android/vendor/etc/wifi/kiwi_v2/WCNSS_qcom_cfg.ini", str(vendor))
                      .replace("/run/ctwo-wlan", str(run)))
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env)
    return r.returncode, r.stderr, log.read_text() if log.exists() else "", vendor, run


def test_wlan_filter_drops_multicast_through_the_vendors_own_file(tmp_path):
    code, _, log, vendor, run = wlan_filter(tmp_path)
    assert code == 0
    built = (run / "WCNSS_qcom_cfg.ini").read_text()
    # What the driver reads (up to END): the vendor's settings, its own filter mode replaced by 3
    head, _, tail = built.partition("\nEND\n")
    assert "gDot11Mode=0\n" in head and "gEnableMCAddrList=1\n" in head
    assert re.findall(r"^\s*gHwFilterMode\s*=.*$", head, re.M) == ["gHwFilterMode=3"]
    assert head.rstrip().endswith("gHwFilterMode=3")
    # Past END: only the vendor's note; its other setting there was never read and is gone
    assert tail == "\n# Note: Configuration parser would not read anything past the END marker\n"
    assert oct((run / "WCNSS_qcom_cfg.ini").stat().st_mode & 0o777) == "0o644"
    # The vendor's file untouched, ours bound over it
    assert vendor.read_text() == WLAN_INI
    assert log.splitlines() == [f"mountpoint -q {vendor}",
                                f"mount --bind {run}/WCNSS_qcom_cfg.ini {vendor}"]


def test_wlan_filter_with_a_file_that_never_set_it(tmp_path):
    code, _, _, _, run = wlan_filter(tmp_path, text="gDot11Mode=0\nEND\n")
    assert code == 0
    assert (run / "WCNSS_qcom_cfg.ini").read_text() == (
        "gDot11Mode=0\n"
        "# ctwo-wlan-filter: broadcasts but ARP and multicasts but ICMPv6 dropped in suspend\n"
        "gHwFilterMode=3\nEND\n")


def test_wlan_filter_twice_binds_once(tmp_path):
    """A restart of the service never builds from the file it bound before."""
    code, _, log, _, run = wlan_filter(tmp_path, bound=True)
    assert code == 0 and not (run / "WCNSS_qcom_cfg.ini").exists()
    assert "mount --bind" not in log


@pytest.mark.parametrize("text, error", [(None, "no "), ("gDot11Mode=0\n", "no END line")])
def test_wlan_filter_refuses_a_missing_or_unknown_file(tmp_path, text, error):
    # Without END the driver would read a setting after the vendor's end: nothing is bound
    code, err, log, _, run = wlan_filter(tmp_path, text=text)
    assert code == 1 and error in err and log == ""
    assert not (run / "WCNSS_qcom_cfg.ini").exists()


def test_wlan_filter_before_the_container_loads_the_driver():
    unit = ini(CTWO / "ctwo-wlan-filter.service")
    assert unit["Unit"]["Before"] == "lxc-android-config.service"
    assert set(unit["Unit"]["After"].split()) == {
        "mount-android-system.service", "mount-android-partitions.service",
        "mount-halium-overlay.service"}
    assert unit["Install"]["WantedBy"] == "lxc-android-config.service"
    assert unit["Service"]["ExecStart"] == "/usr/lib/ctwo/ctwo-wlan-filter"
    # The bind mount has to reach the host's mount table: no mount namespace of its own
    for key in ("PrivateTmp", "ProtectSystem", "ProtectHome", "PrivateMounts", "ReadWritePaths",
                "PrivateNetwork"):
        assert key not in unit["Service"]
    assert unit["Service"]["CapabilityBoundingSet"] == "CAP_SYS_ADMIN"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-wlan-filter -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert ('ln -s ../ctwo-wlan-filter.service '
            '"$pkgdir/usr/lib/systemd/system/lxc-android-config.service.wants/"' in pkgbuild)


# --- thermal rules of Balanced (ctwo-thermal-rules) ------------------------------------------------

THERMAL_CONF = """[BACK_TEMP]
algo_type        virtual
sensors          msm-therm quiet-therm conn-therm spk1-therm

[MON-MSM-CPU0]
algo_type        monitor
sensor           BACK_TEMP
thresholds       42000 45000 47000 56000
thresholds_clr   40000 42000 45000 54000
actions          cpu-cluster0 cpu-cluster0 cpu-cluster0 cpu-cluster0
action_info      1708800 1478400 1228800 1017600

[MON-MSM-CPU3]
algo_type        monitor
sensor           BACK_TEMP
thresholds       39000 39500 40000 42000 44000 46000 48000 55000
thresholds_clr   38000 39000 39500 41000 42000 44000 46000 53000
actions          cpu-cluster1 cpu-cluster1 cpu-cluster1 cpu-cluster1 cpu-cluster1 cpu-cluster1 cpu-cluster1 cpu-cluster1
action_info      2572800 2361600 2073600 1593600 1401600 1286400 1190400 940800

[MON-MSM-CPU7]
algo_type        monitor
sensor           BACK_TEMP
thresholds       38000 39000 39500 40000 42000 43500 46000 48000 50000
thresholds_clr   37000 38000 39000 39500 41000 42000 44000 46000 48000
actions          cpu-cluster2 cpu-cluster2 cpu-cluster2 cpu-cluster2 cpu-cluster2 cpu-cluster2 cpu-cluster2 cpu-cluster2 hotplug_7
action_info      2457600 2304000 2150400 1900800 1651200 1459200 1324800 1209600 1

[MON-MSM-GPU]
algo_type        monitor
sensor           BACK_TEMP
thresholds       38000 40000 41000 42000 43000 45000
thresholds_clr   36000 38000 39000 40000 41000 42000
actions          gpu gpu gpu gpu gpu gpu
action_info      835000000 736000000 684000000 500000000 353000000 255000000

[MON-SAFETY]
algo_type       monitor
sensor          BACK_TEMP
thresholds      68000
thresholds_clr  67000
actions         shutdown
action_info     100
"""


def thermal_rules(tmp_path, conf=THERMAL_CONF, bound=False):
    """Runs ctwo-thermal-rules on a vendor thermal-engine-ctwo.conf in @tmp_path, with mount and
    mountpoint as stubs that log their arguments."""
    import os
    import subprocess
    vendor = tmp_path / "vendor" / "thermal-engine-ctwo.conf"
    vendor.parent.mkdir()
    if conf is not None:
        vendor.write_text(conf)
    run = tmp_path / "run"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "mount.log"
    (bin_ / "mount").write_text(f'#!/bin/sh\necho "mount $*" >> "{log}"\n')
    (bin_ / "mountpoint").write_text(f'#!/bin/sh\necho "mountpoint $*" >> "{log}"\n'
                                     f'exit {0 if bound else 1}\n')
    for f in bin_.iterdir():
        f.chmod(0o755)
    script = tmp_path / "ctwo-thermal-rules"
    script.write_text((CTWO / "ctwo-thermal-rules").read_text()
                      .replace("/android/vendor/etc/thermal-engine-ctwo.conf", str(vendor))
                      .replace("/run/ctwo-thermal", str(run)))
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}")
    r = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env)
    return r.returncode, r.stderr, log.read_text() if log.exists() else "", vendor, run / "thermal-engine-ctwo.conf"


def rule(text, section, key):
    block = text.split(f"[{section}]\n", 1)[1].split("\n\n", 1)[0]
    return re.search(rf"^{key}\s+(.*)$", block, re.M).group(1).split()


def test_thermal_rules_throttle_from_42_degrees(tmp_path):
    code, err, log, vendor, built = thermal_rules(tmp_path)
    assert code == 0 and err == ""
    text = built.read_text()
    for section in ("MON-MSM-CPU3", "MON-MSM-CPU7", "MON-MSM-GPU"):
        on, off = [int(t) for t in rule(text, section, "thresholds")], [int(t) for t in rule(text, section, "thresholds_clr")]
        # The first step at 42 °C, every step higher than the one before, each ending below where it begins
        assert on[0] == 42000 and on == sorted(set(on)) and off == sorted(set(off))
        assert all(o < t for o, t in zip(off, on))
        # The vendor's steps themselves as they were, one threshold each
        assert rule(text, section, "action_info") == rule(THERMAL_CONF, section, "action_info")
        assert len(on) == len(rule(text, section, "actions"))
        # The last step where the vendor has it, or by 52 °C where the vendor ends earlier: far below
        # the shutdown at 68 °C
        assert on[-1] <= max(int(rule(THERMAL_CONF, section, "thresholds")[-1]), 52000)
    # The fast core still goes offline last
    assert rule(text, "MON-MSM-CPU7", "actions")[-1] == "hotplug_7"
    # Every other rule as the vendor wrote it, the slow cluster too
    assert text.split("[MON-MSM-CPU3]")[0] == THERMAL_CONF.split("[MON-MSM-CPU3]")[0]
    assert text.split("[MON-SAFETY]")[1] == THERMAL_CONF.split("[MON-SAFETY]")[1]
    assert len(text.splitlines()) == len(THERMAL_CONF.splitlines())
    assert oct(built.stat().st_mode & 0o777) == "0o644"
    # The vendor's file untouched, ours bound over it
    assert vendor.read_text() == THERMAL_CONF
    assert log.splitlines() == [f"mountpoint -q {vendor}", f"mount --bind {built} {vendor}"]


def test_thermal_rules_on_the_vendors_real_file():
    """Motorola's own file, where the firmware is unpacked (build/ctwo): the same three rules"""
    real = PKG.parent / "build" / "ctwo" / "a17" / "vendor" / "etc" / "thermal-engine-ctwo.conf"
    if not real.is_file():
        pytest.skip("no unpacked Edge 50 Ultra firmware")
    text = real.read_text()
    for section, steps in (("MON-MSM-CPU3", 8), ("MON-MSM-CPU7", 9), ("MON-MSM-GPU", 6)):
        assert len(rule(text, section, "actions")) == steps


@pytest.mark.parametrize("change", [
    # A firmware with another number of steps, without a rule, or without its thresholds
    lambda t: t.replace("gpu gpu gpu gpu gpu gpu", "gpu gpu gpu gpu gpu"),
    lambda t: t.replace("[MON-MSM-CPU7]", "[MON-MSM-CPU7-OTHER]"),
    lambda t: t.replace("thresholds_clr   36000 38000 39000 40000 41000 42000\n", ""),
])
def test_thermal_rules_not_as_expected_stay_the_vendors(tmp_path, change):
    code, err, log, _vendor, built = thermal_rules(tmp_path, conf=change(THERMAL_CONF))
    assert code == 0 and "not as expected, the vendor rules stay" in err
    assert not built.exists() and "mount --bind" not in log


def test_thermal_rules_twice_bind_once(tmp_path):
    """A restart of the service never builds from the file it bound before."""
    code, _, log, _, built = thermal_rules(tmp_path, bound=True)
    assert code == 0 and not built.exists() and "mount --bind" not in log


def test_thermal_rules_without_the_vendors_file_fail(tmp_path):
    code, err, log, _, _ = thermal_rules(tmp_path, conf=None)
    assert code == 1 and "no " in err and log == ""


def test_thermal_rules_before_the_container():
    unit = ini(CTWO / "ctwo-thermal-rules.service")
    assert unit["Unit"]["Before"] == "lxc-android-config.service"
    assert set(unit["Unit"]["After"].split()) == {
        "mount-android-system.service", "mount-android-partitions.service",
        "mount-halium-overlay.service"}
    assert unit["Install"]["WantedBy"] == "lxc-android-config.service"
    assert unit["Service"]["ExecStart"] == "/usr/lib/ctwo/ctwo-thermal-rules"
    for key in ("PrivateTmp", "ProtectSystem", "ProtectHome", "PrivateMounts", "ReadWritePaths"):
        assert key not in unit["Service"]
    assert unit["Service"]["CapabilityBoundingSet"] == "CAP_SYS_ADMIN"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-thermal-rules -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert ('ln -s ../ctwo-thermal-rules.service '
            '"$pkgdir/usr/lib/systemd/system/lxc-android-config.service.wants/"' in pkgbuild)


# --- every unit that mounts for the container ------------------------------------------------------

# Each of these gives a service a mount namespace of its own, and a mount made there never reaches
# the host nor the Android container: PrivateNetwork= among them (systemd 262; the binds of
# ctwo-gps-unlock and ctwo-thermal-rules stayed in theirs, measured 2026-12-22)
NAMESPACE_KEYS = ("ProtectSystem", "ProtectHome", "PrivateTmp", "PrivateDevices", "PrivateMounts",
                  "PrivateNetwork", "PrivateIPC", "PrivateUsers", "ProtectKernelTunables",
                  "ProtectKernelModules", "ProtectKernelLogs", "ProtectControlGroups",
                  "ProtectHostname", "ProtectClock", "ProtectProc", "ProcSubset", "ReadWritePaths",
                  "ReadOnlyPaths", "InaccessiblePaths", "TemporaryFileSystem", "BindPaths",
                  "BindReadOnlyPaths", "RootDirectory", "RootImage", "MountAPIVFS",
                  "NetworkNamespacePath")


@pytest.mark.parametrize("unit", ["ctwo-gps-unlock.service", "ctwo-thermal-rules.service",
                                  "ctwo-metadata.service"])
def test_mounts_reach_the_host_and_the_container(unit):
    service = ini(CTWO / unit)["Service"]
    assert not set(NAMESPACE_KEYS) & {key for key, _ in service.items()}, unit


# --- Android's metadata partition on ext4 (ctwo-metadata) ------------------------------------------

def metadata(tmp_path, fake_bin, fs="f2fs", kernel_f2fs=True, mounted=False, size=64 << 20,
             fsck=0, f2fs_fails=False, keep=None, device=True):
    """Runs ctwo-metadata on a stand-in partition: blkid answers @fs, mount -t f2fs fills its
    target from tmp_path/old (the partition's content), the rest of the disk tools are stubs.
    Returns (code, stderr, mount point, keep path)."""
    import os
    import subprocess
    dev = tmp_path / "metadata.img"
    if device:
        dev.write_bytes(b"")
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    keep = keep or tmp_path / "var" / "ctwo-device" / "metadata-f2fs.tar"
    (tmp_path / "filesystems").write_text("nodev\ttmpfs\n\text4\n" + ("\tf2fs\n" if kernel_f2fs else ""))
    old = tmp_path / "old"
    (old / "vold" / "metadata_encryption" / "key").mkdir(parents=True)
    (old / "vold" / "metadata_encryption" / "key" / "secdiscardable").write_bytes(b"\1" * 16)
    (old / "vold" / "metadata_encryption").chmod(0o700)
    (old / "password_slots").mkdir()
    (old / "password_slots" / "slot_map").write_text("0=1000\n")
    (old / "password_slots" / "slot_map").chmod(0o600)
    fake_bin.stub("blkid", f'[ -n "{fs}" ] && echo "{fs}" || exit 2')
    fake_bin.stub("blockdev", f"echo {size}")
    fake_bin.stub("mountpoint", f"exit {0 if mounted else 1}")
    fake_bin.stub("mount", ('if [ "$2" = f2fs ]; then ' + ("exit 32; " if f2fs_fails else "")
                            + f'cp -a "{old}/." "${{@: -1}}"; fi'))
    fake_bin.stub("umount")
    # Whether the copy of the old content was there before the partition was formatted
    fake_bin.stub("mkfs.ext4", f'[ -f "{keep}" ] && touch "{tmp_path}/kept-before-mkfs"; exit 0')
    fake_bin.stub("e2fsck", f"exit {fsck}")
    script = tmp_path / "ctwo-metadata"
    script.write_text((CTWO / "ctwo-metadata").read_text()
                      .replace('[ -b "$dev" ]', '[ -e "$dev" ]')
                      .replace("/proc/filesystems", str(tmp_path / "filesystems"))
                      .replace("/run/ctwo-metadata", str(tmp_path / "work")))
    env = fake_bin.env(CTWO_METADATA_DEV=str(dev), CTWO_METADATA_MNT=str(mnt),
                       CTWO_METADATA_KEEP=str(keep))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
    return r.returncode, r.stderr, mnt, keep


def calls(fake_bin, name):
    return [" ".join(call) for call in fake_bin.calls(name)]


def test_metadata_carried_over_from_f2fs_to_ext4(tmp_path, fake_bin):
    code, err, mnt, keep = metadata(tmp_path, fake_bin)
    assert code == 0, err
    dev = tmp_path / "metadata.img"
    # Read only from the old file system, formatted with 4 KiB blocks, mounted as Android does
    old, new = calls(fake_bin, "mount")
    assert old.startswith(f"-t f2fs -o ro {dev} {tmp_path}/work.")
    assert new == f"-t ext4 -o noatime,nosuid,nodev {dev} {mnt}"
    # Unmounted after reading, and once more (quietly) on the way out
    assert calls(fake_bin, "umount") == [old.split()[-1], "-q " + old.split()[-1]]
    assert calls(fake_bin, "mkfs.ext4") == [f"-q -F -b 4096 -L metadata -m 0 {dev}"]
    # The container's files with their content and modes
    assert (mnt / "password_slots" / "slot_map").read_text() == "0=1000\n"
    assert oct((mnt / "password_slots" / "slot_map").stat().st_mode & 0o777) == "0o600"
    assert oct((mnt / "vold" / "metadata_encryption").stat().st_mode & 0o777) == "0o700"
    assert (mnt / "vold/metadata_encryption/key/secdiscardable").read_bytes() == b"\1" * 16
    # The old content kept, for root only, and before the partition was formatted
    assert (tmp_path / "kept-before-mkfs").exists()
    assert oct(keep.stat().st_mode & 0o777) == "0o600"
    assert "./password_slots/slot_map" in subprocess_tar_list(keep)
    assert "now ext4 with its content" in err
    # Nothing left in /run
    assert not list(tmp_path.glob("work.*"))


def subprocess_tar_list(tar):
    import subprocess
    return subprocess.run(["tar", "-tf", str(tar)], capture_output=True, text=True,
                          check=True).stdout.splitlines()


def test_metadata_carries_extended_attributes_and_acls():
    """The SELinux labels of the container's files are extended attributes (security.selinux)."""
    text = (CTWO / "ctwo-metadata").read_text()
    assert 'tar_opts=(--xattrs "--xattrs-include=*" --acls --numeric-owner)' in text
    assert text.count('"${tar_opts[@]}"') == 2


def test_metadata_without_f2fs_in_the_kernel_becomes_an_empty_ext4(tmp_path, fake_bin):
    code, err, mnt, keep = metadata(tmp_path, fake_bin, kernel_f2fs=False)
    assert code == 0, err
    assert len(calls(fake_bin, "mkfs.ext4")) == 1
    assert [c for c in calls(fake_bin, "mount") if c.startswith("-t f2fs")] == []
    assert not keep.exists() and list(mnt.iterdir()) == []
    assert "was f2fs, now an empty ext4" in err


def test_metadata_without_a_file_system_becomes_an_empty_ext4(tmp_path, fake_bin):
    code, err, _, keep = metadata(tmp_path, fake_bin, fs="")
    assert code == 0 and "was empty, now an empty ext4" in err and not keep.exists()


@pytest.mark.parametrize("fsck, warned", [(0, False), (1, False), (4, True)])
def test_metadata_on_ext4_checked_and_mounted_only(tmp_path, fake_bin, fsck, warned):
    code, err, mnt, keep = metadata(tmp_path, fake_bin, fs="ext4", fsck=fsck)
    assert code == 0
    dev = tmp_path / "metadata.img"
    assert calls(fake_bin, "e2fsck") == [f"-p {dev}"]
    assert calls(fake_bin, "mount") == [f"-t ext4 -o noatime,nosuid,nodev {dev} {mnt}"]
    assert calls(fake_bin, "mkfs.ext4") == [] and not keep.exists()
    assert ("could not repair" in err) == warned


def test_metadata_mounted_already_left_alone(tmp_path, fake_bin):
    code, _, _, _ = metadata(tmp_path, fake_bin, mounted=True)
    assert code == 0 and calls(fake_bin, "blkid") == [] and calls(fake_bin, "mount") == []


def test_metadata_without_the_partition_does_nothing(tmp_path, fake_bin):
    code, _, _, _ = metadata(tmp_path, fake_bin, device=False)
    assert code == 0 and calls(fake_bin, "mountpoint") == [] and calls(fake_bin, "mount") == []


def test_metadata_never_formats_a_large_partition(tmp_path, fake_bin):
    code, err, _, _ = metadata(tmp_path, fake_bin, size=512 << 20)
    assert code == 1 and "left as it is" in err
    assert calls(fake_bin, "mkfs.ext4") == [] and calls(fake_bin, "mount") == []


def test_metadata_stays_f2fs_when_it_cannot_be_read(tmp_path, fake_bin):
    code, _, _, keep = metadata(tmp_path, fake_bin, f2fs_fails=True)
    assert code != 0 and calls(fake_bin, "mkfs.ext4") == [] and not keep.exists()
    assert not list(tmp_path.glob("work.*"))


def test_metadata_stays_f2fs_without_a_copy_of_its_content(tmp_path, fake_bin):
    (tmp_path / "var").write_text("")  # its directory cannot be made
    code, _, _, _ = metadata(tmp_path, fake_bin, keep=tmp_path / "var" / "x" / "metadata-f2fs.tar")
    assert code != 0 and calls(fake_bin, "mkfs.ext4") == []


def test_metadata_mounted_before_the_android_partitions():
    unit = ini(CTWO / "ctwo-metadata.service")
    assert unit["Unit"]["Before"] == "mount-android-partitions.service"
    assert set(unit["Unit"]["After"].split()) == {"mount-android-system.service",
                                                  "systemd-remount-fs.service"}
    assert unit["Unit"]["DefaultDependencies"] == "no"
    assert unit["Unit"]["RequiresMountsFor"] == "/var/lib"
    assert unit["Install"]["WantedBy"] == "mount-android-partitions.service"
    assert unit["Service"]["ExecStart"] == "/usr/lib/ctwo/ctwo-metadata"
    assert unit["Service"]["RemainAfterExit"] == "yes"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-metadata -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert ('ln -s ../ctwo-metadata.service '
            '"$pkgdir/usr/lib/systemd/system/mount-android-partitions.service.wants/"' in pkgbuild)


# --- Light sensor: the display composer's services (ctwo-display-config) ----------------------------

def unit_lines(path):
    """A unit's settings as (section, key, value), keys that come more than once included"""
    section, out = None, []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section = line.strip("[]")
            continue
        key, value = line.split("=", 1)
        out.append((section, key, value))
    return out


def test_display_config_after_the_container_before_the_bridge():
    settings = unit_lines(CTWO / "ctwo-display-config.service")
    unit = {(s, k): v for s, k, v in settings}
    assert unit["Unit", "After"] == unit["Unit", "Requires"] == "lxc-android-config.service"
    assert unit["Unit", "Before"] == "sensor-proxy-bridge.service"
    # Ready once the restarted services took its own: the bridge waits for that
    assert unit["Service", "Type"] == "notify"
    assert unit["Service", "Restart"] == "on-failure"
    assert unit["Install", "WantedBy"] == "multi-user.target"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-display-config -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert 'install -Dm644 ctwo-display-config.service -t "$pkgdir/usr/lib/systemd/system"' in pkgbuild
    assert ('ln -s ../ctwo-display-config.service '
            '"$pkgdir/usr/lib/systemd/system/multi-user.target.wants/"' in pkgbuild)


def test_display_config_describes_the_panel_of_the_backlight():
    exec_start = dict(((s, k), v) for s, k, v in unit_lines(CTWO / "ctwo-display-config.service"))[
        "Service", "ExecStart"]
    program, connector, dpi = exec_start.split()
    assert program == "/usr/lib/ctwo/ctwo-display-config"
    # The connector whose backlight plinius-backlight-wake sets, and the panel's density
    assert f"plinius-backlight-wake {connector} panel0-backlight" in (CTWO / "ctwo-backlight-wake.conf").read_text()
    panel = json.loads((CTWO / "display-panel.json").read_text())
    assert round(panel["x-res"] / (panel["width"] / 25.4)) == int(dpi)


def test_display_config_reaches_binder_and_phocs_colour_only():
    settings = unit_lines(CTWO / "ctwo-display-config.service")
    unit = {(s, k): v for s, k, v in settings}
    assert sorted(v for s, k, v in settings if k == "DeviceAllow") == [
        "/dev/binderfs/binder rw", "/dev/binderfs/vndbinder rw"]
    assert unit["Service", "DevicePolicy"] == "closed"
    # /run/user/<uid> is 0700: reading phoc's file takes CAP_DAC_READ_SEARCH and /run/user itself
    assert unit["Service", "CapabilityBoundingSet"] == "CAP_DAC_READ_SEARCH"
    assert unit["Service", "ProtectHome"] == "read-only"
    assert unit["Service", "RestrictAddressFamilies"] == "AF_UNIX"
    src = (CTWO / "ctwo-display-config.c").read_text()
    assert '#define ALS_FILE "/run/user/*/plinius-als-color"' in src
    phoc = (PKG / "pocketarch-phoc" / "0034-output-Tell-the-light-sensor-what-the-panel-shows-over-it.patch").read_text()
    assert '"plinius-als-color"' in phoc
    assert '#define VNDBINDER_DEVICE "/dev/vndbinder"' in src and '#define BINDER_DEVICE "/dev/binder"' in src


def test_bridge_comes_back_after_the_hals_restart():
    dropin = unit_lines(CTWO / "ctwo-sensor-proxy-bridge.conf")
    assert dropin == [("Unit", "After", "ctwo-display-config.service"), ("Service", "Restart", "always"),
                      ("Service", "Environment", "MODEM_SENSOR_MANAGER=modem")]
    assert ('install -Dm644 ctwo-sensor-proxy-bridge.conf \\\n'
            '\t\t"$pkgdir/usr/lib/systemd/system/sensor-proxy-bridge.service.d/ctwo.conf"'
            in (CTWO / "PKGBUILD").read_text())
    # Why: the bridge ends with 0 when the HAL ends, which its own Restart= lets be
    bridge = PKG / "sensor-proxy-bridge"
    assert "Restart=on-failure" in (bridge / "sensor-proxy-bridge.service").read_text()
    src = (bridge / "sensor-proxy-bridge.c").read_text()
    died = src[src.index("static void on_hal_died"):]
    assert "g_main_loop_quit(self.loop);" in died[:died.index("}")]
    assert src.rstrip().endswith("return 0;\n}")


def test_restarted_services_stay_on():
    src = (CTWO / "ctwo-display-config.c").read_text()
    names = re.findall(r'\{\.name = "([^"]+)", \.service = "([^"]+)"\}', src)
    assert names == [("vendor.moto_sensorext", "motorola.hardware.sensors.ISensorExt/default"),
                     ("vendor.sensors-hal-multihal", "android.hardware.sensors.ISensors/default")]
    # None of the overlays switches them off
    for rc in CTWO.glob("halium-*.rc"):
        for name, _ in names:
            assert name not in rc.read_text(), rc.name


def test_phoc_reads_the_window_of_motorolas_light_sensor_service():
    output = ini(CTWO / "phoc.ini")["output:DSI-1"]
    # windowRect of the vendor's als_comp_config.xml; the light sensor service asked for the
    # writeback of 669,73 to 773,177 (measured)
    assert output["light-sensor"] == "669,73,104,104"
    # Its pixels as shown: no weights, no gain
    assert "light-sensor-weights" not in output and "light-sensor-gain" not in output
    x, y, w, h = map(int, output["light-sensor"].split(","))
    panel = json.loads((CTWO / "display-panel.json").read_text())
    assert x + w <= panel["x-res"] and y + h <= panel["y-res"]


def test_display_config_built_for_the_phone():
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert re.search(r"^arch=\(aarch64\)$", pkgbuild, re.M)
    depends = re.search(r"^depends=\((.*?)\)$", pkgbuild, re.M | re.S).group(1).split()
    assert {"glib2", "libgbinder", "systemd-libs", "'sensor-proxy-bridge>=0.11'"} <= set(depends)
    assert "$(pkg-config --cflags --libs libgbinder glib-2.0 libsystemd)" in pkgbuild
    assert "-o ctwo-display-config ctwo-display-config.c" in pkgbuild


# --- the password prompt of the encryption in the Halium ramdisk --------------------------------

TOUCH_MODULES = ["mmi_annotate", "mmi_info", "mmi_relay", "sensors_class", "touchscreen_mmi", "goodix_brl_mmi"]


def crypt_files():
    return [line.split() for line in (CTWO / "crypt-files").read_text().splitlines()
            if line.strip() and not line.startswith("#")]


def test_prompt_gets_the_touch_driver_and_what_it_loads():
    files = crypt_files()
    assert all(len(f) == 2 for f in files)
    modules = [t.removeprefix("pocketarch/modules/").removesuffix(".ko") for _, t in files
               if t.startswith("pocketarch/modules/")]
    prepare = (CTWO / "crypt-prepare").read_text()
    loaded = re.search(r"for m in ([\w ]+); do", prepare).group(1).split()
    # Every module the steps load is in the ramdisk, the touch driver after what it depends on
    assert loaded == modules == TOUCH_MODULES
    for src, dst in files:
        name = dst.rsplit("/", 1)[1]
        if dst.startswith("pocketarch/modules/"):
            assert src == f"/android/vendor_dlkm/lib/modules/{name}"
        else:
            # What the driver asks for, in /lib/firmware: the kernel tries it after firmware_class.path
            assert dst == f"lib/firmware/{name}" and src == f"/vendor/firmware/{name}"
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm644 crypt-files "$pkgdir/usr/lib/pocketarch-crypt/device/files"' in pkgbuild
    assert 'install -Dm644 crypt-prepare "$pkgdir/usr/lib/pocketarch-crypt/device/prepare"' in pkgbuild
    # The pocketarch-crypt that takes them into the ramdisk
    assert "'pocketarch-crypt>=0.13-30'" in pkgbuild


def run_prepare(tmp_path, fake_bin, driver_comes=True):
    """device_prepare of crypt-prepare with the phone's paths in tmp_path, as halium-unlock sources it."""
    text = (CTWO / "crypt-prepare").read_text()
    bl = tmp_path / "backlight"
    bl.mkdir()
    (bl / "max_brightness").write_text("16248\n")
    (bl / "brightness").write_text("0\n")
    devices = tmp_path / "devices"
    devices.write_text('I: Bus=0000\nN: Name="qcom-hv-haptics"\n')
    for old, new in (("/sys/class/backlight/panel0-backlight", str(bl)),
                     ("/proc/bus/input/devices", str(devices)),
                     ("/sbin/insmod", str(fake_bin.path / "insmod")), ("/pocketarch/modules", "/MODULES"),
                     ("/dev/kmsg", str(tmp_path / "kmsg"))):
        text = text.replace(old, new)
    appear = f"echo 'N: Name=\"goodix_ts\"' >> {devices}" if driver_comes else ":"
    fake_bin.stub("insmod", f"[[ $1 == */goodix_brl_mmi.ko ]] && {appear}; exit 0")
    fake_bin.stub("udevadm")
    fake_bin.stub("sleep")
    r = subprocess.run(["sh", "-c", text + '\ndevice_prepare\necho "$POCKETARCH_CRYPT_BACKLIGHT"\n'],
                       env=fake_bin.env(), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r, bl


def test_prompt_steps_load_the_driver_wait_for_it_and_light_the_panel(tmp_path, fake_bin):
    r, bl = run_prepare(tmp_path, fake_bin)
    assert [c[0] for c in fake_bin.calls("insmod")] == [f"/MODULES/{m}.ko" for m in TOUCH_MODULES]
    # The driver came at once: no waiting
    assert fake_bin.calls("sleep") == []
    assert fake_bin.calls("udevadm") == [["settle"]]
    assert (bl / "brightness").read_text() == "8124\n"
    # The boot logo sets this panel's brightness again (halium-unlock, start_logo)
    assert r.stdout.strip() == f"{bl}/brightness"


def test_prompt_steps_go_on_after_ten_seconds_without_the_touch_driver(tmp_path, fake_bin):
    run_prepare(tmp_path, fake_bin, driver_comes=False)
    assert fake_bin.calls("sleep") == [["0.5"]] * 20
    assert fake_bin.calls("udevadm") == [["settle"]]


# ----- Wi-Fi Direct (Miracast) -----

def test_wifi_direct_is_managed_on_this_phone_only():
    base = PKG / "pocketarch-base" / "50-plinius-nm.conf"
    ultra = CTWO / "60-ctwo-wifi-direct.conf"
    # Every other phone: the P2P device of wlan0 and its groups stay with nobody
    others = nm_unmanaged(base)
    for interface in ("usb0", "p2p0", "p2p-dev-wlan0", "p2p-wlan0-0"):
        assert left_alone(others, interface), interface
    # The Ultra: NetworkManager searches and forms groups; p2p0 belongs to Qualcomm's driver
    ctwo = nm_unmanaged(base, ultra)
    assert left_alone(ctwo, "usb0") and left_alone(ctwo, "p2p0")
    for interface in ("wlan0", "p2p-dev-wlan0", "p2p-wlan0-0"):
        assert not left_alone(ctwo, interface), interface
    # Both land in the same directory, where NetworkManager reads them in name order
    assert sorted([ultra.name, base.name]) == [base.name, ultra.name]
    assert ('install -Dm644 60-ctwo-wifi-direct.conf -t "$pkgdir/usr/lib/NetworkManager/conf.d"'
            in (CTWO / "PKGBUILD").read_text())
    assert ('install -Dm644 50-plinius-nm.conf -t "$pkgdir/usr/lib/NetworkManager/conf.d"'
            in (PKG / "pocketarch-base" / "PKGBUILD").read_text())


MODEM_ROUTES = CTWO / "ctwo-modem-routes"
# systemd-networkd removes a rule of any other protocol
RULE = "pref 32767 uidrange 0-9999 lookup 1100 protocol kernel"


def modem_routes(tmp_path, *args, add_fails=False):
    """ctwo-modem-routes with an ip that keeps the rules in a file, and its setting below tmp_path."""
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    rules, conf = tmp_path / "rules", tmp_path / "run/sysctl.d/60-ctwo-modem-routes.conf"
    rules.touch()
    (fake / "ip").write_text(f"""#!/bin/sh
[ "$1 $2" = "-6 rule" ] || exit 9
op=$3; shift 3
case $op in
add) {"exit 2" if add_fails else ":"}; [ ! -e {conf} ] || echo "setting before the rule" >> {rules}
     echo "$*" >> {rules} ;;
del) grep -qxF "$*" {rules} || exit 2; grep -vxF "$*" {rules} > {rules}.new; mv {rules}.new {rules} ;;
esac
""")
    (fake / "ip").chmod(0o755)
    script = tmp_path / "ctwo-modem-routes"
    script.write_text(MODEM_ROUTES.read_text().replace("conf=/run/", f"conf={tmp_path}/run/"))
    r = subprocess.run(["sh", str(script), *args], capture_output=True, text=True,
                       env={"PATH": f"{fake}:/usr/bin:/bin"})
    return r, rules.read_text().splitlines(), conf


def test_modem_routes_in_a_table_for_androids_services(tmp_path):
    r, rules, conf = modem_routes(tmp_path, "start")
    assert r.returncode == 0, r.stderr
    assert rules == [RULE]
    settings = dict(line.split(" = ") for line in conf.read_text().splitlines())
    # IMS over the mobile network and over the Wi-Fi, each interface as it appears
    assert settings == {f"net.ipv6.conf.{i}*.accept_ra_rt_table": "1100" for i in ("rmnet_data", "r_rmnet_data")}


def test_modem_routes_rule_spares_the_phones_users(tmp_path):
    _, (rule,), _ = modem_routes(tmp_path, "start")
    first, last = map(int, re.search(r"uidrange (\d+)-(\d+)", rule).groups())
    android = [int(n) for n in re.findall(r"^u aid_(?:system|radio) (\d+) ",
                                          (CTWO / "ctwo-android.sysusers").read_text(), re.M)]
    assert first == 0 and android and all(n <= last for n in android)
    assert last < 32011  # the first user of the phone


def test_modem_routes_started_again_keep_one_rule(tmp_path):
    modem_routes(tmp_path, "start")
    r, rules, conf = modem_routes(tmp_path, "stop")
    # Interfaces that are up have their routes in the table: the rule stays
    assert r.returncode == 0 and rules == [RULE] and not conf.exists()
    r, rules, conf = modem_routes(tmp_path, "start")
    assert r.returncode == 0 and rules == [RULE] and conf.exists()


def test_modem_routes_without_the_rule_stay_in_the_main_table(tmp_path):
    # Routes in a table nobody looks into would leave the phone without VoLTE
    r, rules, conf = modem_routes(tmp_path, "start", add_fails=True)
    assert r.returncode != 0 and rules == [] and not conf.exists()


def test_modem_routes_wants_start_or_stop(tmp_path):
    r, rules, conf = modem_routes(tmp_path)
    assert r.returncode == 2 and "usage" in r.stderr and not rules and not conf.exists()


def test_modem_routes_before_the_container_brings_the_interfaces():
    unit = (CTWO / "ctwo-modem-routes.service").read_text()
    assert "\nBefore=lxc-android-config.service\n" in unit
    assert "\nCapabilityBoundingSet=CAP_NET_ADMIN\n" in unit
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert ('ln -s ../ctwo-modem-routes.service '
            '"$pkgdir/usr/lib/systemd/system/lxc-android-config.service.wants/"') in pkgbuild
    assert 'install -Dm755 ctwo-modem-routes -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
