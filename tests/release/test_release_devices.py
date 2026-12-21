# The phones of the tree (devices/, halium/): what their files must hold, and what load_device and
# load_supported_device of tools/lib.sh, tools/devices.sh and the tools that make an image do with
# them. The scripts run as copies in a tree of their own.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, REPO, TOOLS, device_files

DEVICES = sorted(p.parent.name for p in (REPO / "devices").glob("*/device.conf"))
PINS = ["ut-build.sha256", "boot-files.sha256", "fallback-kernel.sha256"]


def bash(code, fake_bin, **env):
    return subprocess.run(["bash", "-euo", "pipefail", "-c", code], capture_output=True, text=True,
                          env=fake_bin.env(isolated=True, **env))


def conf(device, name, fake_bin):
    """The variable NAME after load_device of the tree, empty if it is not set."""
    r = bash(f'. "{TOOLS}/lib.sh"; load_device; echo "${{{name}:-}}"', fake_bin, DEVICE=device)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def package_list(device):
    text = (REPO / "devices" / device / "packages").read_text()
    return re.sub(r"#.*", "", text).split()


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "tree"
    (root / "tools").mkdir(parents=True)
    (root / "image").mkdir()
    for name in ("lib.sh", "devices.sh", "ut-fetch.sh", "boot-files.sh", "image-check.sh"):
        shutil.copy2(TOOLS / name, root / "tools" / name)
    shutil.copy2(REPO / "image" / "mkimage.sh", root / "image" / "mkimage.sh")
    device_files(root)
    planned = root / "devices" / "soon"
    planned.mkdir()
    (planned / "device.conf").write_text('DEVICE_NAME="Phone Soon"\nDEVICE_SOC="Chip X"\n'
                                         "DEVICE_HALIUM=16\nDEVICE_STATUS=planned\n")
    return root


# --- the files of the tree -------------------------------------------------------------------

def test_the_plinius_is_the_default(fake_bin):
    assert "ansuz" in DEVICES
    r = bash(f'. "{TOOLS}/lib.sh"; echo "$DEVICE"', fake_bin)
    assert r.stdout == "ansuz\n"


@pytest.mark.parametrize("device", DEVICES)
def test_each_phone_says_what_it_is(device, fake_bin):
    assert conf(device, "DEVICE_NAME", fake_bin) and conf(device, "DEVICE_SOC", fake_bin)
    assert conf(device, "DEVICE_STATUS", fake_bin) in ("supported", "planned")
    assert conf(device, "DEVICE_HALIUM", fake_bin) == conf(device, "HALIUM_ANDROID", fake_bin)
    assert conf(device, "HALIUM_API", fake_bin).isdigit()


@pytest.mark.parametrize("device", DEVICES)
def test_a_supported_phone_has_all_its_files(device, fake_bin):
    if conf(device, "DEVICE_STATUS", fake_bin) != "supported":
        pytest.skip("planned")
    there = REPO / "devices" / device
    # A phone without a UT build starts from its firmware's boot images (tools/firmware-boot-files.sh)
    firmware = (there / "firmware.sha256").is_file()
    for name in ["firmware.sha256"] if firmware else PINS:
        assert re.search(r"^[0-9a-f]{64}  \S+$", (there / name).read_text(), re.M), name
    for name in ("DEVICE_HOSTNAME", "DEVICE_IMAGE") + (() if firmware else ("DEVICE_UT_URL",)):
        assert conf(device, name, fake_bin), name
    assert (there / "packages").is_file()


LISTED = [d for d in DEVICES if (REPO / "devices" / d / "packages").is_file()]


@pytest.mark.parametrize("device", LISTED)
def test_a_package_list_names_only_own_packages(device):
    # Also on a planned phone, once its device package exists
    packages = package_list(device)
    assert len(packages) == len(set(packages))
    # Only packages of ours, and none that every phone gets anyway
    assert all((PKG / p / "PKGBUILD").is_file() for p in packages)
    shared = re.search(r"^packages=\((.*?)\)", (REPO / "image/mkimage.sh").read_text(), re.S | re.M)
    assert not set(packages) & set(shared.group(1).split())


def our_depends(name):
    """The packages of ours (directories in pkgbuilds/) that NAME needs, by its PKGBUILD."""
    text = (PKG / name / "PKGBUILD").read_text()
    found = set()
    for body in re.findall(r"^depends(?:_aarch64)?\+?=\((.*?)\)", text, re.S | re.M):
        body = re.sub(r"#.*", "", body)
        for word in body.split():
            dep = re.split(r"[<>=]", word.strip("'\""))[0]
            if dep and (PKG / dep / "PKGBUILD").is_file():
                found.add(dep)
    return found


def test_the_packages_of_every_phone_pull_no_phones_kernel_or_device_package():
    # A kernel package on another phone: its hook and first start write it into that phone's boot
    # partition (plinius-kernel on the Ultra through pocketarch-auracast once). mkimage.sh installs
    # the shared list and the recommended apps on every phone.
    shared = re.search(r"^packages=\((.*?)\)", (REPO / "image/mkimage.sh").read_text(), re.S | re.M)
    apps = (PKG / "pocketarch-apps/recommended.list").read_text().split("# Not preinstalled")[0]
    todo = [n for n in shared.group(1).split() + ["pocketarch-apps"] + re.findall(r"^([\w.+-]+)", apps, re.M)
            if (PKG / n / "PKGBUILD").is_file()]
    seen, via = set(), {}
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for dep in our_depends(name):
            via.setdefault(dep, name)
            todo.append(dep)
    own = {p for d in LISTED for p in package_list(d)}
    bad = {n: via.get(n) for n in seen & own if n.endswith(("-kernel", "-device"))}
    assert not bad, f"pulled in for every phone (package: needed by): {bad}"
    # Nor a phone's own modules: plinius-kmod's are built for the Plinius's kernel (it came onto the
    # Ultra through Clocks' plinius-suspend once)
    assert not seen & own, f"one phone's packages pulled in for every phone: {seen & own}"


@pytest.mark.parametrize("device", LISTED)
def test_each_phone_has_one_device_package_on_the_base(device):
    (name,) = [p for p in package_list(device) if p.endswith("-device")]
    pkgbuild = (PKG / name / "PKGBUILD").read_text()
    assert re.search(r"^depends=\(.*'pocketarch-base>=", pkgbuild, re.M)
    # health-hal-bridge and the like run as the users of the phone's ueventd.rc
    assert re.search(r"^provides=\(pocketarch-android-users\)$", pkgbuild, re.M)
    assert list((PKG / name).glob("*.sysusers"))
    # Never two device packages on one phone
    others = {p for d in LISTED if d != device for p in package_list(d) if p.endswith("-device")}
    declared = set(re.search(r"^conflicts=\((.*)\)$", pkgbuild, re.M).group(1).replace("'", "").split())
    assert all(any(c == o or c.startswith(o + "<") for c in declared) or
               re.search(rf"^conflicts=\(.*\b{name}\b", (PKG / o / "PKGBUILD").read_text(), re.M)
               for o in others)


@pytest.mark.parametrize("device", LISTED)
def test_the_device_package_speaks_the_binder_protocol_of_its_halium(device, fake_bin):
    confs = [c for p in package_list(device)
             for c in (PKG / p).glob("*.gbinder.conf")]
    levels = [level for c in confs for level in re.findall(r"^ApiLevel=(\d+)$", c.read_text(), re.M)]
    assert levels == [conf(device, "HALIUM_API", fake_bin)]


# --- the tools -------------------------------------------------------------------------------

def test_devices_lists_every_phone(tree, fake_bin):
    r = bash(f'"{tree}/tools/devices.sh"', fake_bin)
    assert r.returncode == 0, r.stderr
    rows = [re.split(r"\s{2,}", line) for line in r.stdout.splitlines()]
    assert rows == [["DEVICE", "NAME", "CHIP", "HALIUM", "ANDROID", "STATUS"],
                    ["ansuz", "Volla Phone Plinius", "MediaTek MT6878", "14", "14", "supported"],
                    ["soon", "Phone Soon", "Chip X", "16", "16", "planned"]]
    assert "usage" in bash(f'"{tree}/tools/devices.sh" x', fake_bin).stderr


@pytest.mark.parametrize("script", ["image/mkimage.sh", "tools/ut-fetch.sh", "tools/boot-files.sh",
                                    "tools/image-check.sh"])
def test_no_image_for_a_planned_or_unknown_phone(tree, fake_bin, script):
    r = bash(f'"{tree / script}" x y', fake_bin, DEVICE="soon")
    assert r.returncode != 0 and "Phone Soon (soon) is planned, there is no image for it yet" in r.stderr
    for name in ("nothere", "../tools", "ansuz/.."):
        r = bash(f'"{tree / script}" x y', fake_bin, DEVICE=name)
        assert r.returncode != 0 and f"unknown device: {name}" in r.stderr


def test_a_phone_needs_a_known_halium_and_its_package_list(tree, fake_bin):
    load = f'. "{tree}/tools/lib.sh"; load_supported_device; echo loaded'
    assert bash(load, fake_bin).stdout == "loaded\n"
    (tree / "devices/ansuz/packages").unlink()
    assert "devices/ansuz/packages missing" in bash(load, fake_bin).stderr
    (tree / "halium/14.conf").unlink()
    r = bash(load, fake_bin)
    assert r.returncode != 0 and "no halium/14.conf" in r.stderr


def test_device_packages_leaves_comments_out(tree, fake_bin):
    (tree / "devices/ansuz/packages").write_text("# a comment\nfoo\n\nbar  # why\n")
    r = bash(f'. "{tree}/tools/lib.sh"; load_device; device_packages', fake_bin)
    assert r.stdout == "foo\nbar\n"


def test_mkimage_installs_the_packages_of_the_phone(tree, fake_bin):
    # The selection of mkimage.sh, run as it is in the tree's copy
    text = (tree / "image/mkimage.sh").read_text()
    part = text[text.index("packages=(base "):text.index("# Without the key in the image")]
    (tree / "devices/ansuz/packages").write_text("device-foo\nkernel-foo\n")
    r = bash(f'. "{tree}/tools/lib.sh"; PKGBUILDS="{PKG}"; load_device\n{part}\nprintf "%s\\n" "${{packages[@]}}"',
             fake_bin)
    assert r.returncode == 0, r.stderr
    names = r.stdout.split()
    assert names[0] == "base" and names[-2:] == ["device-foo", "kernel-foo"]
    assert "plinius-kernel" not in names and len(names) == len(set(names))
    # The host name reaches the system as the tenth argument of the build, the account as the
    # eleventh, whether the phone starts from its firmware as the twelfth, the phone itself as
    # the thirteenth
    assert 'device_hostname=${10}\n\taccount=${11} firmware=${12} device=${13}; shift 13' in text
    assert '"$vendor_from_phone" "$DEVICE_HOSTNAME" "$account" "$firmware" "$DEVICE" "${packages[@]}"' in text
