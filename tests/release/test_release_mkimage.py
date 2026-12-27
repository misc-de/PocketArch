# image/mkimage.sh before it builds anything: the UT files it is given must be the ones pinned in
# devices/ansuz/ut-build.sha256 (for a phone without a UT build, the Ultra: Halium's Android system
# pinned in halium/16.conf with the firmware's boot images, and only as a test image while its port
# is planned), and the PIN of -P follows the greeter's rule and reaches the image only as
# a yescrypt hash, through stdin and a file, never on a command line.
#
# The build itself (namespaces, the aarch64 chroot, an hour of package installs) does not run
# here. mkimage.sh runs as a copy in a tree without a build chroot: it stops at "build chroot
# missing", after the checks of its arguments. Its PIN functions run on their own (bash_functions);
# their hash goes through chpasswd -e as the build does it, into a small root in a user namespace.

import ctypes
import ctypes.util
import hashlib
import os
import re
import shutil
import subprocess
import types

import pytest

from conftest import REPO, TOOLS, bash_functions, device_files

MKIMAGE = REPO / "image" / "mkimage.sh"
ANDROID = ["android-rootfs.img", "vendor.img", "vendor_dlkm.img", "system_dlkm.img"]
BOOT = ["boot.img", "vendor_boot.img", "init_boot.img"]
FILES = {**{b: b.encode() * 40 for b in BOOT}, **{f"android/{a}": a.encode() * 30 for a in ANDROID}}


@pytest.fixture
def tree(tmp_path):
    """A copy of mkimage.sh with lib.sh, pins for FILES, and a UT directory holding FILES."""
    root = tmp_path / "volla"
    (root / "tools").mkdir(parents=True)
    (root / "image").mkdir()
    shutil.copy2(MKIMAGE, root / "image" / "mkimage.sh")
    shutil.copy2(TOOLS / "lib.sh", root / "tools" / "lib.sh")
    device_files(root)
    (root / "devices/ansuz/ut-build.sha256").write_text("# build 04112026\n" + "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in FILES.items()))
    ut = tmp_path / "ut"
    (ut / "android").mkdir(parents=True)
    for name, data in FILES.items():
        (ut / name).write_bytes(data)
    return root, ut


def mkimage(tree, fake_bin, *args):
    root, _ = tree
    return subprocess.run(["bash", str(root / "image" / "mkimage.sh"), *args], capture_output=True,
                          text=True, env=fake_bin.env(isolated=True), stdin=subprocess.DEVNULL)


def test_mkimage_writes_with_umask_022_whatever_the_builder_has(tree, fake_bin):
    # A builder with umask 002 made /etc, /etc/hostname and /var/lib/pacman group-writable on the
    # phone; what mkimage.sh runs sees 022 (sha256sum checks the UT files, the first thing it runs)
    root, ut = tree
    seen = root / "umask"
    fake_bin.stub("sha256sum", f'umask > "{seen}"; exec "{shutil.which("sha256sum")}" "$@"')
    r = subprocess.run(["bash", "-c", 'umask 002; exec bash "$0" "$@"', str(root / "image" / "mkimage.sh"),
                        "-a", str(ut / "android" / "android-rootfs.img")], capture_output=True,
                       text=True, env=fake_bin.env(isolated=True), stdin=subprocess.DEVNULL)
    assert "build chroot missing" in r.stderr
    assert seen.read_text().strip() == "0022"


def test_mkimage_takes_the_pinned_ut_files(tree, fake_bin):
    _, ut = tree
    r = mkimage(tree, fake_bin, "-a", str(ut / "android" / "android-rootfs.img"))
    assert "UT files as pinned in devices/ansuz/ut-build.sha256" in r.stderr
    # ... and goes on to the next check (no chroot in this tree)
    assert r.returncode != 0 and "build chroot missing" in r.stderr


@pytest.mark.parametrize("name", list(FILES))
def test_mkimage_refuses_a_ut_file_that_differs(tree, fake_bin, name):
    _, ut = tree
    (ut / name).write_bytes(b"from a server in other hands")
    r = mkimage(tree, fake_bin, "-a", str(ut / "android" / "android-rootfs.img"))
    assert r.returncode != 0
    assert f"{ut / name} is not {name} of the UT build pinned in devices/ansuz/ut-build.sha256" in r.stderr
    assert "build chroot missing" not in r.stderr, "the check comes before everything else"


def test_mkimage_checks_the_android_image_under_any_name(tree, fake_bin):
    # -a names the container image; whatever its name, it must be the pinned one
    _, ut = tree
    other = ut / "android" / "rootfs-copy.img"
    other.write_bytes(b"something else")
    r = mkimage(tree, fake_bin, "-a", str(other))
    assert r.returncode != 0 and "is not android/android-rootfs.img" in r.stderr


def test_mkimage_goes_without_the_optional_android_images(tree, fake_bin):
    _, ut = tree
    (ut / "android" / "vendor_dlkm.img").unlink()
    r = mkimage(tree, fake_bin, "-a", str(ut / "android" / "android-rootfs.img"))
    assert "Note: no vendor_dlkm.img next to" in r.stderr
    assert "UT files as pinned" in r.stderr and "build chroot missing" in r.stderr


def test_mkimage_needs_the_boot_images(tree, fake_bin):
    _, ut = tree
    (ut / "init_boot.img").unlink()
    r = mkimage(tree, fake_bin, "-a", str(ut / "android" / "android-rootfs.img"))
    assert r.returncode != 0
    assert f"{ut / 'init_boot.img'} missing (-a takes the boot images from there)" in r.stderr


def test_mkimage_refuses_a_file_that_is_not_pinned(tree, fake_bin):
    root, ut = tree
    sums = root / "devices/ansuz/ut-build.sha256"
    sums.write_text("".join(line + "\n" for line in sums.read_text().splitlines()
                            if not line.endswith("boot.img") or "vendor" in line or "init" in line))
    r = mkimage(tree, fake_bin, "-a", str(ut / "android" / "android-rootfs.img"))
    assert r.returncode != 0 and "is not boot.img of the UT build pinned" in r.stderr


# --- a phone without a UT build (devices/DEVICE/firmware.sha256) ---------------------------------

HALIUM_ROOTFS = b"android 16 system\n" * 40


@pytest.fixture
def fw_tree(tmp_path):
    """mkimage.sh with the Ultra's device files: firmware.sha256 instead of ut-build.sha256, the
    Android system of Halium as halium-fetch.sh lays it out, pinned in halium/16.conf."""
    root = tmp_path / "volla"
    (root / "tools").mkdir(parents=True)
    (root / "image").mkdir()
    shutil.copy2(MKIMAGE, root / "image" / "mkimage.sh")
    shutil.copy2(TOOLS / "lib.sh", root / "tools" / "lib.sh")
    device_files(root, "ctwo")
    (root / "devices/ctwo/firmware.sha256").write_text(f"{'0' * 64}  boot.img\n")
    conf = root / "halium/16.conf"
    conf.write_text("".join(l + "\n" for l in conf.read_text().splitlines()
                            if not l.startswith("HALIUM_ROOTFS_SHA256="))
                    + f"HALIUM_ROOTFS_SHA256={hashlib.sha256(HALIUM_ROOTFS).hexdigest()}\n")
    halium = tmp_path / "halium"
    halium.mkdir()
    (halium / "android-rootfs.img").write_bytes(HALIUM_ROOTFS)
    (halium / "initrd.img").write_bytes(b"ramdisk")
    fw = tmp_path / "fw"
    fw.mkdir()
    return root, halium / "android-rootfs.img", fw


def fw_mkimage(fw_tree, fake_bin, *args, planned="1"):
    root, _, _ = fw_tree
    return subprocess.run(["bash", str(root / "image" / "mkimage.sh"), *args], capture_output=True,
                          text=True, stdin=subprocess.DEVNULL,
                          env=fake_bin.env(isolated=True, DEVICE="ctwo", PLANNED=planned))


def test_mkimage_for_a_planned_phone_only_as_a_test_image(fw_tree, fake_bin):
    # The Ultra as it was before its first image started on it
    conf = fw_tree[0] / "devices/ctwo/device.conf"
    supported = conf.read_text()
    assert "DEVICE_STATUS=supported\n" in supported
    conf.write_text(supported.replace("DEVICE_STATUS=supported", "DEVICE_STATUS=planned"))
    r = fw_mkimage(fw_tree, fake_bin, planned="0")
    assert r.returncode != 0
    assert "Motorola Edge 50 Ultra (ctwo) is planned, there is no image for it yet (PLANNED=1" in r.stderr
    r = fw_mkimage(fw_tree, fake_bin)
    assert "Note: Motorola Edge 50 Ultra is planned, this is a test image for its first start" in r.stderr
    assert r.returncode != 0 and "build chroot missing" in r.stderr
    # Supported now: an image without PLANNED and without the note
    conf.write_text(supported)
    r = fw_mkimage(fw_tree, fake_bin, planned="0")
    assert "planned" not in r.stderr and r.returncode != 0 and "build chroot missing" in r.stderr


def test_mkimage_takes_halium_s_system_and_the_firmware(fw_tree, fake_bin):
    _, android, fw = fw_tree
    r = fw_mkimage(fw_tree, fake_bin, "-a", str(android), "-f", str(fw))
    assert "Android system as pinned in halium/16.conf" in r.stderr
    assert "UT files" not in r.stderr and "Note: no vendor" not in r.stderr
    assert r.returncode != 0 and "build chroot missing" in r.stderr


def test_mkimage_refuses_a_halium_system_that_differs(fw_tree, fake_bin):
    _, android, fw = fw_tree
    android.write_bytes(b"from a server in other hands")
    r = fw_mkimage(fw_tree, fake_bin, "-a", str(android), "-f", str(fw))
    assert r.returncode != 0
    assert f"{android} is not the Android system pinned in halium/16.conf" in r.stderr
    assert "build chroot missing" not in r.stderr


def test_mkimage_needs_halium_s_start_ramdisk_next_to_the_system(fw_tree, fake_bin):
    _, android, fw = fw_tree
    (android.parent / "initrd.img").unlink()
    r = fw_mkimage(fw_tree, fake_bin, "-a", str(android), "-f", str(fw))
    assert r.returncode != 0 and "initrd.img missing (-a takes Halium's start ramdisk from there)" in r.stderr


@pytest.mark.parametrize("args, message", [
    (["-a", "A"], "-a needs -f on Motorola Edge 50 Ultra"),
    (["-f", "F"], "-f needs -a"),
    (["-a", "A", "-f", "F", "-V"], "-V is for a phone with a UT build"),
    (["-a", "A", "-f", "/nonexistent/fw"], "/nonexistent/fw missing (-f)"),
])
def test_mkimage_firmware_options_go_together(fw_tree, fake_bin, args, message):
    _, android, fw = fw_tree
    args = [str(android) if a == "A" else str(fw) if a == "F" else a for a in args]
    r = fw_mkimage(fw_tree, fake_bin, *args)
    assert r.returncode != 0 and message in r.stderr


def test_mkimage_firmware_dir_only_for_a_phone_without_a_ut_build(tree, fake_bin, tmp_path):
    _, ut = tree
    r = mkimage(tree, fake_bin, "-a", str(ut / "android" / "android-rootfs.img"), "-f", str(tmp_path))
    assert r.returncode != 0 and "-f is for a phone without a UT build" in r.stderr


def test_the_build_puts_the_boot_images_of_a_firmware_phone_into_the_image():
    # What cannot run here: the namespace part, for a phone that starts from its firmware
    text = MKIMAGE.read_text()
    part = text[text.index('if [[ -n $android && $firmware == 1 ]]; then'):]
    part = part[:part.index("\telif [[ -n $android ]]; then")]
    assert 'cp "$android" "$t/var/lib/lxc/android/android-rootfs.img"' in part
    assert 'install -Dm644 -t "$t/usr/share/plinius-boot" "$work"/boot-files/*.img' in part
    # The firmware's own images: the base the phone puts the prompt's ramdisk together on; the
    # prompt's parts in the image's ramdisks as the confirmed ones
    assert 'install -Dm644 -t "$t/usr/share/pocketarch-crypt/base" "$work"/boot-files/base/*' in part
    assert ('install -Dm644 -t "$t/var/lib/plinius-crypt/halium/confirmed" "$work"/crypt-files/parts/*'
            in part)
    # No boot entry, and vendor and vendor_dlkm stay on the phone
    assert "zImage" not in part and "initrd.cpio.gz" not in part and "vendor.sha256" not in part
    assert "lxc/android/vendor" not in part
    assert "'" not in part, "inside the single-quoted script of ns_run"
    # The password prompt: crypt-ramdisk.sh on the boot files, with the firmware's vendor images,
    # before the kernel goes into boot.img
    fw = text[text.index("if [[ -n $android_img ]] && (( firmware )); then"):]
    fw = fw[:fw.index("elif [[ -n $android_img ]]; then")]
    assert "VENDOR_IMG=${VENDOR_IMG:-$firmware_dir/vendor_a.img}" in fw
    assert "VENDOR_DLKM_IMG=${VENDOR_DLKM_IMG:-$firmware_dir/vendor_dlkm_a.img}" in fw
    assert '"$VOLLA_DIR/tools/crypt-ramdisk.sh" "$work/boot-files" "$work/crypt-files"' in fw
    assert fw.index("crypt-ramdisk.sh") < fw.index('mv "$work"/boot-files/{vendor_boot.img,init_boot.img} '
                                                   '"$work/boot-files/base/"') < fw.index("image_kernel")
    # PocketArch Installer writes the boot images only to the phone the image names
    assert ('[[ -z $android ]] || install -Dm644 /dev/stdin "$t/usr/share/plinius-boot/device" <<< "$device"'
            in text)
    # The boot files come from firmware-boot-files.sh, with the start ramdisk next to the system
    assert ('"$VOLLA_DIR/tools/firmware-boot-files.sh" "$firmware_dir" "$work/boot-files" '
            '"$(dirname "$android_img")/initrd.img"') in text


def test_the_image_gets_the_phones_mirrorlist_not_the_chroot_s():
    # What cannot run here: the namespace part. The list itself: test_release_repo_tools.py
    text = MKIMAGE.read_text()
    assert text.index('phone_mirrorlist > "$work/mirrorlist"\nns_run') < text.index(
        'install -m 644 "$work/mirrorlist" "$t/etc/pacman.d/mirrorlist"')
    assert text.count("pacman.d/mirrorlist") == 1


# --- the PIN -----------------------------------------------------------------------------------

def libcrypt():
    name = ctypes.util.find_library("crypt")
    if not name:
        pytest.skip("libxcrypt missing on the host")
    lib = ctypes.CDLL(name)
    lib.crypt.restype = ctypes.c_char_p
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    return lib


def read_pin(fake_bin, answers, **env):
    """read_pin of mkimage.sh with answers on stdin; returns the CompletedProcess."""
    script = (f'set -euo pipefail\n. "{TOOLS / "lib.sh"}"\n'
              + bash_functions(MKIMAGE, "hash_pin", "read_pin") + "read_pin user\n")
    return subprocess.run(["bash", "-c", script], input=answers, capture_output=True, text=True,
                          env=fake_bin.env(isolated=True, **env))


@pytest.mark.parametrize("pin", ["1234", "123456", "123456789012"])
def test_read_pin_hashes_with_yescrypt(fake_bin, pin):
    lib = libcrypt()
    r = read_pin(fake_bin, f"{pin}\n{pin}\n")
    assert r.returncode == 0, r.stderr
    hashed = r.stdout.strip()
    # yescrypt with libxcrypt's default cost, as on the phone (not sha512crypt, $6$)
    assert re.fullmatch(r"\$y\$j9T\$[./0-9A-Za-z]+\$[./0-9A-Za-z]{43}", hashed), hashed
    assert lib.crypt(pin.encode(), hashed.encode()).decode() == hashed
    assert lib.crypt(b"0000", hashed.encode()).decode() != hashed
    assert pin not in r.stdout + r.stderr


def test_read_pin_gives_a_fresh_salt_each_time(fake_bin):
    libcrypt()
    first = read_pin(fake_bin, "2468\n2468\n").stdout
    assert first != read_pin(fake_bin, "2468\n2468\n").stdout


@pytest.mark.parametrize("pin", ["", "1", "123", "1234567890123", "12a4", "12 34", "١٢٣٤", "-123"])
def test_read_pin_takes_only_4_to_12_digits(fake_bin, pin):
    # The greeter's rule (plinius-greeter PIN_DIGITS); Arabic-Indic digits are no ASCII digits
    r = read_pin(fake_bin, f"{pin}\n{pin}\n")
    assert r.returncode != 0
    assert "a PIN has 4 to 12 digits" in r.stderr
    assert not r.stdout.strip()


def test_read_pin_has_the_greeters_bounds(fake_bin):
    # The same rule as the greeter, read from it: a change there shows here
    text = (REPO / "pkgbuilds/pocketarch-greeter/plinius-greeter").read_text()
    low, high = map(int, re.search(r"^PIN_DIGITS = \((\d+), (\d+)\)$", text, re.M).groups())
    libcrypt()
    for length, ok in ((low - 1, False), (low, True), (high, True), (high + 1, False)):
        pin = "7" * length
        assert (read_pin(fake_bin, f"{pin}\n{pin}\n").returncode == 0) == ok, length


def test_read_pin_refuses_two_different_pins(fake_bin):
    r = read_pin(fake_bin, "1234\n1235\n")
    assert r.returncode != 0 and "the PINs differ" in r.stderr
    assert not r.stdout.strip()


def test_read_pin_puts_the_pin_on_no_command_line(fake_bin):
    # python3 logs its arguments and then runs the real one: the PIN reaches it on stdin only
    real = shutil.which("python3")
    fake_bin.stub("python3", f'exec "{real}" "$@"')
    libcrypt()
    r = read_pin(fake_bin, "97531\n97531\n")
    assert r.returncode == 0, r.stderr
    [call] = fake_bin.calls("python3")
    assert not any("97531" in arg for arg in call)


def test_read_pin_refuses_a_hash_that_is_not_yescrypt(fake_bin):
    # A libcrypt without yescrypt would leave the weak hash of old: no image with it
    fake_bin.stub("python3", "cat > /dev/null; echo '$6$salt$hash'")
    r = read_pin(fake_bin, "1234\n1234\n")
    assert r.returncode != 0 and "could not be hashed with yescrypt" in r.stderr


def test_read_pin_stops_when_hashing_fails(fake_bin):
    fake_bin.stub("python3", "cat > /dev/null; echo 'libcrypt (libxcrypt) missing' >&2; exit 1")
    r = read_pin(fake_bin, "1234\n1234\n")
    assert r.returncode != 0
    assert "libcrypt (libxcrypt) missing" in r.stderr and "the PIN could not be hashed" in r.stderr


def test_the_hash_goes_into_shadow_as_the_build_puts_it(tmp_path, fake_bin):
    # The build writes "user:HASH" (the name of -u) to a 0600 file and gives it to chpasswd -e on stdin
    lib = libcrypt()
    chpasswd = shutil.which("chpasswd") or "/usr/sbin/chpasswd"
    if not os.access(chpasswd, os.X_OK) or not shutil.which("unshare"):
        pytest.skip("chpasswd or unshare missing on the host")
    if subprocess.run(["unshare", "--map-root-user", "true"], capture_output=True).returncode:
        pytest.skip("no user namespaces on this host")
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc/passwd").write_text("root:x:0:0::/root:/bin/bash\n"
                                     "user:x:32011:32011::/home/user:/bin/bash\n")
    (root / "etc/group").write_text("root:x:0:\nuser:x:32011:\n")
    (root / "etc/shadow").write_text("root:!*:20000::::::\nuser:!:20000:0:99999:7:::\n")
    (root / "etc/gshadow").write_text("root:!*::\nuser:!::\n")
    hashed = read_pin(fake_bin, "864209\n864209\n").stdout.strip()
    pin_file = tmp_path / "pin-hash"
    pin_file.write_text(f"user:{hashed}\n")
    with open(pin_file) as f:
        r = subprocess.run(["unshare", "--map-root-user", chpasswd, "-e", "-R", str(root)],
                           stdin=f, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    line = next(x for x in (root / "etc/shadow").read_text().splitlines() if x.startswith("user:"))
    stored = line.split(":")[1]
    assert stored == hashed
    assert lib.crypt(b"864209", stored.encode()).decode() == stored


def test_the_build_hands_the_pin_over_off_the_command_line():
    # What cannot run here: the namespace part of the build. The hash is no argument of it, it
    # comes from the 0600 file, and the image is made under umask 077.
    text = MKIMAGE.read_text()
    assert "usermod -p" not in text and "openssl passwd" not in text
    assert '(umask 077; printf \'%s:%s\\n\' "$account" "$pin_hash" > "$work/pin-hash")' in text
    assert 'chpasswd -e < "$work/pin-hash"' in text
    run_args = text[text.index("' \"$CHROOT\" \"$work\""):].splitlines()[0]
    assert "pin" not in run_args
    assert re.search(r"\n\tumask 077\n\tmkfs\.ext4 ", text)


def test_mkimage_vendor_from_the_phone_needs_the_ut_build(tree, fake_bin):
    # -V leaves vendor.img and vendor_dlkm.img out and names them by the pins of the UT build of -a
    r = mkimage(tree, fake_bin, "-V")
    assert r.returncode != 0 and "-V needs -a" in r.stderr
    assert "build chroot missing" not in r.stderr


def test_mkimage_vendor_from_the_phone_goes_on_with_the_ut_build(tree, fake_bin):
    _, ut = tree
    r = mkimage(tree, fake_bin, "-V", "-a", str(ut / "android" / "android-rootfs.img"))
    assert "UT files as pinned in devices/ansuz/ut-build.sha256" in r.stderr
    assert r.returncode != 0 and "build chroot missing" in r.stderr


@pytest.mark.parametrize("line", [
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 pc",
    "sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5 stick",
    "ssh-mldsa44-ed25519 AAAA pc",
    "# a comment\n\nssh-ed25519 AAAAC3NzaC1lZDI1NTE5 pc",
])
def test_mkimage_takes_an_ed25519_key(tree, fake_bin, tmp_path, line):
    key = tmp_path / "key.pub"
    key.write_text(line + "\n")
    r = mkimage(tree, fake_bin, "-k", str(key))
    assert r.returncode != 0 and "build chroot missing" in r.stderr, r.stderr


@pytest.mark.parametrize("kind", ["ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp521",
                                  "sk-ecdsa-sha2-nistp256@openssh.com"])
def test_mkimage_refuses_rsa_and_ecdsa_keys(tree, fake_bin, tmp_path, kind):
    key = tmp_path / "key.pub"
    # One such line is enough, also after a good one
    key.write_text(f"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 pc\n{kind} AAAA old\n")
    r = mkimage(tree, fake_bin, "-k", str(key))
    assert r.returncode != 0 and f"is {kind} (-k)" in r.stderr
    assert "build chroot missing" not in r.stderr


@pytest.mark.parametrize("name, good", [("alex", True), ("a1", True), ("a" * 32, True), ("Alex", False),
                                        ("9lives", False), ("al-ex", False), ("al_ex", False), ("", False),
                                        ("a" * 33, False)])
def test_mkimage_user_name_as_the_greeter_takes_it(tree, fake_bin, name, good):
    r = mkimage(tree, fake_bin, "-u", name)
    if good:
        assert r.returncode != 0 and "build chroot missing" in r.stderr, r.stderr
    else:
        assert r.returncode != 0 and f"invalid user name {name} (-u)" in r.stderr
        assert "build chroot missing" not in r.stderr


def test_mkimage_user_by_default_and_into_the_image():
    text = MKIMAGE.read_text()
    assert "\naccount=user\n" in text
    # useradd, the PIN check and greetd's automatic login all take the name of -u
    assert 'rfkill,privileged "$account"\n' in text
    assert 'grep -q "^$account:[\\$]y[\\$]"' in text and 'user = "$account"' in text
    assert '"$DEVICE_HOSTNAME" "$account" "$firmware" "$DEVICE" "${packages[@]}"' in text
    assert "account=${11} firmware=${12} device=${13}; shift 13" in text


# --- the kernel of the image and its fallback ---------------------------------------------------

from release_sim import avb_partition, boot_img, kernel_blob, read_avb  # noqa: E402

KREL, OLDREL = "6.1.193-plinius103", "6.1.192-plinius23"
UT_PART = 256 * 1024


def kernel_package(path, rel, image_gz=True):
    """A plinius-kernel package with the files image_kernel takes from it. image_gz=False: as
    ctwo-kernel, without Image.gz (no boot entry on a phone without a memory card)."""
    src = path.parent / f"src-{rel}"
    d = src / "usr/lib/plinius/kernel" / rel
    d.mkdir(parents=True)
    (d / "boot.img").write_bytes(boot_img(rel))
    if image_gz:
        (d / "Image.gz").write_bytes(kernel_blob(rel))
    (src / "usr/lib/plinius/kernel/plinius-kernel-install").write_text("#!/bin/bash\n")
    (src / "usr/lib/plinius/modules" / rel).mkdir(parents=True)
    subprocess.run(["bsdtar", "--zstd", "-cf", str(path), "-C", str(src), "usr"], check=True)
    return path


def local_repo(repo, entries):
    """plinius-local.db.tar.gz naming (name, file) pairs, as repo-add writes desc."""
    import io
    import tarfile
    repo.mkdir(parents=True, exist_ok=True)
    with tarfile.open(repo / "plinius-local.db.tar.gz", "w:gz") as t:
        for name, file in entries:
            data = f"%FILENAME%\n{file}\n\n%NAME%\n{name}\n\n%VERSION%\n1-1\n\n".encode()
            info = tarfile.TarInfo(f"{name}-1-1/desc")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))


@pytest.fixture
def kernel_tree(tmp_path):
    root = tmp_path / "volla"
    device_files(root)
    repo = tmp_path / "repo"
    kfile = "plinius-kernel-6.1.193-103-aarch64.pkg.tar.zst"
    ofile = "plinius-kernel-6.1.192-23-aarch64.pkg.tar.zst"
    local_repo(repo, [("plinius-kernel-tools", "other.pkg.tar.zst"), ("plinius-kernel", kfile)])
    kernel_package(repo / kfile, KREL)
    old = kernel_package(repo / ofile, OLDREL)
    (root / "devices/ansuz/fallback-kernel.sha256").write_text(
        f"# pin\n{hashlib.sha256(old.read_bytes()).hexdigest()}  {ofile}\n")
    files = tmp_path / "boot-files"
    files.mkdir()
    ut = avb_partition(boot_img("6.1.145-g8bd3c12ba5c3"), UT_PART, 160 * 1024)
    (files / "boot.img").write_bytes(ut)
    (files / "zImage").write_bytes(b"UT kernel")
    work = tmp_path / "work"
    work.mkdir()
    return root, repo, files, work, old


def image_kernel(kernel_tree, fake_bin):
    root, repo, files, work, _ = kernel_tree
    script = (f'set -euo pipefail\n. "{TOOLS / "lib.sh"}"\n'
              f'LOCALREPO="{repo}" VOLLA_DIR="{root}" PKGBUILDS="{REPO / "pkgbuilds"}"\nload_device\n'
              + bash_functions(MKIMAGE, "db_file", "fallback_kernel", "device_kernel", "image_kernel")
              + f'image_kernel "{files}" "{work}"\n')
    # bsdtar (libarchive) is no basic tool of the isolated PATH
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=fake_bin.env())


def test_image_kernel_puts_the_package_kernel_into_the_boot_files(kernel_tree, fake_bin):
    _, _, files, work, old = kernel_tree
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode == 0, r.stderr
    part = (files / "boot.img").read_bytes()
    img = boot_img(KREL)
    # boot.img: the package's kernel inside UT's partition content, its AVB data valid
    assert len(part) == UT_PART and part[:len(img)] == img
    avb = read_avb(part)
    assert avb["desc_size"] == len(img)
    assert avb["digest"] == hashlib.sha256(avb["salt"] + img).digest()
    assert (files / "zImage").read_bytes() == kernel_blob(KREL)
    assert not (work / "boot.img.new").exists()
    assert f"Kernel of the image: {KREL}" in r.stderr
    assert (work / "fallback-kernel.pkg").resolve() == old.resolve()
    assert f"Fallback kernel: {old.name}" in r.stderr


def test_db_file_survives_a_database_larger_than_a_pipe(tmp_path, fake_bin):
    # A match at the start must not end the script: bsdtar still writes the rest
    local_repo(tmp_path, [("wanted", "wanted.pkg.tar.zst")]
               + [(f"filler-{i}", f"filler-{i}-{'x' * 60}.pkg.tar.zst") for i in range(3000)])
    script = (f'set -euo pipefail\nLOCALREPO="{tmp_path}"\n' + bash_functions(MKIMAGE, "db_file")
              + 'f=$(db_file wanted)\necho "got $f"\n')
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=fake_bin.env())
    assert r.stdout == "got wanted.pkg.tar.zst\n" and r.returncode == 0


def test_the_build_enables_services_that_our_packages_have():
    """The services kept their names when the packages were renamed."""
    text = MKIMAGE.read_text().replace("\\\n", " ")
    enabled = {n for line in re.findall(r"systemctl --root=/target (?:--global )?enable (.+)", text) for n in line.split()}
    ours = {n for n in enabled if n.startswith(("plinius-", "pocketarch-", "mt6878-"))}
    assert "plinius-wake" in ours
    for name in ours:
        assert list((REPO / "pkgbuilds").glob(f"*/{name}.service")), name


def test_image_kernel_goes_without_the_fallback_package(kernel_tree, fake_bin):
    _, _, files, work, old = kernel_tree
    old.unlink()
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode == 0, r.stderr
    assert f"Note: no fallback kernel ({old.name} is not in" in r.stderr
    assert not (work / "fallback-kernel.pkg").exists()
    assert (files / "zImage").read_bytes() == kernel_blob(KREL)


def test_image_kernel_refuses_a_fallback_that_differs(kernel_tree, fake_bin):
    _, _, files, _, old = kernel_tree
    old.write_bytes(b"from a server in other hands")
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode != 0
    assert "is not the fallback kernel pinned in devices/ansuz/fallback-kernel.sha256" in r.stderr


def test_image_kernel_needs_the_kernel_package(kernel_tree, fake_bin):
    _, repo, files, _, _ = kernel_tree
    local_repo(repo, [("plinius-kernel-tools", "other.pkg.tar.zst")])
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode != 0 and "plinius-kernel missing in" in r.stderr
    assert (files / "zImage").read_bytes() == b"UT kernel"


def test_image_kernel_stops_when_the_kernel_does_not_fit(kernel_tree, fake_bin):
    _, _, files, _, _ = kernel_tree
    # A boot partition far too small for the kernel and the vbmeta block
    (files / "boot.img").write_bytes(avb_partition(b"x" * 100, 8 * 1024, 4 * 1024))
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode != 0 and "does not fit into the boot.img of the boot files" in r.stderr


def test_image_kernel_of_a_firmware_phone_takes_its_kernel_package(kernel_tree, fake_bin):
    # ctwo: its own kernel package, no Image.gz, no zImage in the boot files, no fallback pin
    root, repo, files, work, _ = kernel_tree
    (root / "devices/ansuz/packages").write_text("phone-device\nphone-kernel\n")
    (root / "devices/ansuz/fallback-kernel.sha256").unlink()
    kfile = "phone-kernel-6.1.157-1-aarch64.pkg.tar.zst"
    local_repo(repo, [("phone-kernel", kfile)])
    kernel_package(repo / kfile, "6.1.157-phone1", image_gz=False)
    (files / "zImage").unlink()
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode == 0, r.stderr
    img = boot_img("6.1.157-phone1")
    part = (files / "boot.img").read_bytes()
    assert len(part) == UT_PART and part[:len(img)] == img
    assert not (files / "zImage").exists() and not (work / "fallback-kernel.pkg").exists()
    assert "Kernel of the image: 6.1.157-phone1" in r.stderr and "fallback" not in r.stderr


def test_image_kernel_needs_an_image_gz_for_a_boot_entry(kernel_tree, fake_bin):
    _, repo, files, _, _ = kernel_tree
    kfile = "plinius-kernel-6.1.193-103-aarch64.pkg.tar.zst"
    (repo / kfile).unlink()
    shutil.rmtree(repo / f"src-{KREL}")
    kernel_package(repo / kfile, KREL, image_gz=False)
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode != 0 and "has no Image.gz for the boot entry" in r.stderr


@pytest.mark.parametrize("packages, count", [("phone-device\n", 0), ("a-kernel\nb-kernel\n", 2)])
def test_image_kernel_needs_one_kernel_package(kernel_tree, fake_bin, packages, count):
    root, _, _, _, _ = kernel_tree
    (root / "devices/ansuz/packages").write_text(packages)
    r = image_kernel(kernel_tree, fake_bin)
    assert r.returncode != 0
    assert f"devices/ansuz/packages names {count} kernel packages (*-kernel), not one" in r.stderr


def test_the_build_keeps_the_fallback_as_plinius_kernel_install_does():
    # What cannot run here: the namespace part that puts the fallback into the image
    text = MKIMAGE.read_text()
    part = text[text.index('if [[ -e $work/fallback-kernel.pkg ]]; then'):]
    part = part[:part.index("\n\tfi\n")]
    assert 'cp -r "$d" "$t/var/lib/plinius-kernel/kept/$rel"' in part
    assert '"$t/var/lib/plinius-kernel/kept/$rel/modules"' in part
    assert 'echo "$rel" > "$t/var/lib/plinius-kernel/previous"' in part
    assert "'" not in part, "inside the single-quoted script of ns_run"


# --- the database of [pocketarch] (-r) -----------------------------------------------------------

@pytest.fixture
def channel(tmp_path, fake_bin):
    """A server with a signed pocketarch.db, the keyring of the build tree (PKGBUILDS) and a work
    directory; run() calls channel_db as mkimage.sh does with -r."""
    from test_release_fetch_tools import CURL, Keys, link_tools
    if not shutil.which("gpg") or not shutil.which("gpgv"):
        pytest.skip("gpg missing on the host")
    keys = Keys(tmp_path, "repo")
    pkgbuilds = tmp_path / "pkgbuilds"
    pkgbuilds.mkdir()
    (pkgbuilds / "pocketarch-keyring").symlink_to(keys.dir)
    srv = tmp_path / "srv"
    srv.mkdir()
    (srv / "pocketarch.db").write_bytes(b"the channel's database" * 20)
    keys.sign(srv / "pocketarch.db")
    fake_bin.stub("curl", CURL)
    link_tools(fake_bin, "gpg", "gpgv", "gpg-agent", "gpgconf")
    work = tmp_path / "work"
    work.mkdir()

    def run():
        script = (f'set -euo pipefail\n. "{TOOLS / "lib.sh"}"\n'
                  f'PKGBUILDS="{pkgbuilds}" repo_url=https://repo.example.org/repo/aarch64\n'
                  + bash_functions(MKIMAGE, "channel_db") + f'channel_db "{work}"\n')
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env=fake_bin.env(isolated=True, SRV=str(srv), HOME=str(tmp_path)))
    return types.SimpleNamespace(keys=keys, srv=srv, work=work, run=run)


def test_channel_db_fetches_the_signed_database_the_device_uses(channel, fake_bin):
    r = channel.run()
    assert r.returncode == 0, r.stderr
    for f in ("pocketarch.db", "pocketarch.db.sig"):
        assert (channel.work / "sync" / f).read_bytes() == (channel.srv / f).read_bytes()
    urls = [c[-1] for c in fake_bin.calls("curl")]
    # First the name of the database (repo_db_name), then the database and its signature
    assert urls == ["https://repo.example.org/repo/aarch64/pocketarch.db",
                    "https://repo.example.org/repo/aarch64/pocketarch.db",
                    "https://repo.example.org/repo/aarch64/pocketarch.db.sig"]
    # The server's time, as pacman compares it at the first update
    assert all("-fsSLR" in c for c in fake_bin.calls("curl")[1:])
    assert "Database of [pocketarch] from https://repo.example.org/repo/aarch64" in r.stderr


def test_channel_db_refuses_a_database_signed_by_another_key(tmp_path, channel):
    from test_release_fetch_tools import Keys
    Keys(tmp_path, "other").sign(channel.srv / "pocketarch.db")
    r = channel.run()
    assert r.returncode != 0
    assert "is not signed by the key in pkgbuilds/pocketarch-keyring" in r.stderr


def test_channel_db_refuses_a_tampered_database(channel):
    (channel.srv / "pocketarch.db").write_bytes(b"something else")
    r = channel.run()
    assert r.returncode != 0 and "is not signed by the key" in r.stderr


def test_channel_db_from_a_server_with_the_old_name(channel, fake_bin):
    # Nothing published there since the repo was renamed: the same database as plinius.db only
    for f in ("pocketarch.db", "pocketarch.db.sig"):
        (channel.srv / f).rename(channel.srv / f.replace("pocketarch", "plinius"))
    r = channel.run()
    assert r.returncode == 0, r.stderr
    assert (channel.work / "sync" / "pocketarch.db").read_bytes() == (channel.srv / "plinius.db").read_bytes()
    assert [c[-1].rsplit("/", 1)[1] for c in fake_bin.calls("curl")] == ["pocketarch.db", "plinius.db",
                                                                         "plinius.db.sig"]


@pytest.mark.parametrize("missing", ["pocketarch.db", "pocketarch.db.sig"])
def test_channel_db_needs_database_and_signature(channel, missing):
    (channel.srv / missing).unlink()
    r = channel.run()
    assert r.returncode != 0
    # Without pocketarch.db the server counts as one of the old names
    name = missing if missing.endswith(".sig") else "plinius.db"
    assert f"cannot fetch https://repo.example.org/repo/aarch64/{name} (-r)" in r.stderr


@pytest.mark.parametrize("trusted, revoked, message", [
    ("0" * 40 + ":4:\n", "", "is not the trusted one"),
    (None, "{fpr}:\n", "is revoked"),
])
def test_channel_db_takes_only_the_trusted_key(channel, trusted, revoked, message):
    keydir = channel.keys.dir
    if trusted is not None:
        (keydir / "plinius-trusted").write_text(trusted)
    (keydir / "plinius-revoked").write_text(revoked.format(fpr=channel.keys.fpr.lower()))
    r = channel.run()
    assert r.returncode != 0 and message in r.stderr
    assert not (channel.work / "sync" / "pocketarch.db").exists()


def test_channel_db_comes_before_the_installs_and_into_the_image():
    # What cannot run here: the namespace part that puts the database into the image
    text = MKIMAGE.read_text()
    fetch = text.index('[[ -z $repo_url ]] || channel_db "$work"')
    assert fetch < text.index('msg "Installing ${packages[*]}"')
    part = text[text.index("ns_run '\n"):]
    part = part[:part.index("\n' \"$CHROOT\"")]
    assert 'rm -f "$t/var/lib/pacman/sync/plinius-local.db" "$t/var/lib/pacman/sync/aur.db"' in part
    assert ('[[ -z $repo_url ]] || cp -p "$work/sync/pocketarch.db" "$work/sync/pocketarch.db.sig" '
            '"$t/var/lib/pacman/sync/"') in part
    # After the installs, which leave their own databases there
    assert part.index("install_root ") < part.index('cp -p "$work/sync/pocketarch.db"')
    block = part[part.index("# The sync database of [pocketarch]"):part.index('"$t/var/lib/pacman/sync/"\n')]
    assert "'" not in block, "inside the single-quoted script of ns_run"
    assert subprocess.run(["bash", "-n", str(MKIMAGE)]).returncode == 0


def test_image_has_our_repo_and_nothing_from_the_aur():
    # What cannot run here: the namespace part that writes the image's pacman.conf. drop_aur
    # itself is tested with tools/lib.sh (test_release_repo_tools.py).
    text = MKIMAGE.read_text()
    part = text[text.index("ns_run '\n"):]
    part = part[:part.index("\n' \"$CHROOT\"")]
    assert ('sed -i "0,/^\\[core\\]/s##[pocketarch]\\nSigLevel = Required\\nServer = $repo_url\\n\\n[core]#"'
            in part)
    assert "[plinius]" not in part
    # In the image, and in the build chroot that installs it
    assert part.count('drop_aur "$t/etc/pacman.conf"') == 1
    assert part.count('drop_aur "$r/etc/pacman.conf"') == 1
    assert "overlay_mount drop_aur" in (TOOLS / "lib.sh").read_text()  # known inside ns_run


# check_ours: a package of ours that the local repo lacks stops the run before the chroot is set
# up, and says which channel matches the tree (main is ahead of stable)
def check_ours(tmp_path, fake_bin, entries, *names):
    pkgbuilds = tmp_path / "pkgbuilds"
    for name in ("plinius-new", "plinius-old", "biomd"):
        (pkgbuilds / name).mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    local_repo(repo, entries)
    script = (f'set -euo pipefail\n. "{TOOLS / "lib.sh"}"\n'
              f'LOCALREPO="{repo}" PKGBUILDS="{pkgbuilds}"\n'
              + bash_functions(MKIMAGE, "check_ours")
              + "check_ours " + " ".join(names) + "\necho passed\n")
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=fake_bin.env())


def test_check_ours_passes_when_the_repo_has_all_of_ours(tmp_path, fake_bin):
    # base and biomd-fprintd have no directory of their own: ALARM's, or a part of a split package
    r = check_ours(tmp_path, fake_bin, [("plinius-new", "a.pkg"), ("plinius-old", "b.pkg")],
                   "base", "plinius-new", "plinius-old", "biomd-fprintd")
    assert r.returncode == 0 and "passed" in r.stdout


def test_check_ours_names_every_missing_package_and_the_channel(tmp_path, fake_bin):
    r = check_ours(tmp_path, fake_bin, [("plinius-old", "b.pkg")],
                   "base", "plinius-new", "plinius-old", "biomd")
    assert r.returncode != 0 and "passed" not in r.stdout
    first = r.stderr.splitlines()[0]
    assert first.endswith(": plinius-new biomd") and "plinius-old" not in first
    assert "CHANNEL=beta tools/repo-fetch.sh" in r.stderr
    assert "https://repo.pocketarch.eu/beta/aarch64" in r.stderr
    assert "tools/build.sh NAME" in r.stderr


def test_check_ours_takes_whole_names_only(tmp_path, fake_bin):
    # plinius-new-extra in the repo is not plinius-new
    r = check_ours(tmp_path, fake_bin, [("plinius-new-extra", "a.pkg")], "plinius-new")
    assert r.returncode != 0 and "plinius-new" in r.stderr


def test_check_ours_runs_on_the_whole_list_before_the_work_starts():
    text = MKIMAGE.read_text()
    call = text.index('check_ours "${packages[@]}"')
    assert text.index("packages+=(pocketarch-keyring)") < call
    assert call < text.index('work=$(mktemp -d "$BUILD/work-image.XXXXXX")')
