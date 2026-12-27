# The downloads of the web server: tools/image-check.sh (an image for strangers carries nothing of
# its builder and everything a phone needs) and tools/downloads.sh (packs it, writes latest.json
# as PocketArch Installer reads it, puts the app beside it, uploads in an order a download never trips on).
#
# The image is an ext4 made with mkfs.ext4 -d from a tree in tmp_path (sparse, room for the vendor
# files of the pins included), read by the real
# debugfs as the check reads a real one. The scripts run as copies in tmp_path/volla/tools, so
# build/ lies in tmp_path; pins are written for the fake Android and boot files. rsync is a stub, and so
# is ssh, which answers with the server's latest.json.

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import time

import pytest

from conftest import REPO, TOOLS, device_files
from release_sim import Keys, avb_partition, boot_img, kernel_blob

pytestmark = pytest.mark.skipif(
    not all(map(shutil.which, ("mkfs.ext4", "debugfs", "gpg", "gpgv", "gpgconf"))), reason="e2fsprogs or gnupg missing")

UT_FILES = {
    "android/android-rootfs.img": "var/lib/lxc/android/android-rootfs.img",
    "android/vendor.img": "var/lib/lxc/android/vendor.img",
    "android/vendor_dlkm.img": "var/lib/lxc/android/vendor_dlkm.img",
    "android/system_dlkm.img": "var/lib/lxc/android/system_dlkm.img",
    "boot.img": "usr/share/plinius-boot/boot.img",
    "init_boot.img": "usr/share/plinius-boot/ut/init_boot.img",
}
# Not in an image for download: PocketArch Installer copies them from Volla OS on the phone
FROM_PHONE = {"android/vendor.img", "android/vendor_dlkm.img"}
SHADOW = "root:*:20000::::::\nbin:!*:20000::::::\nuser:!:20000:0:99999:7:::\n"
# The image's user is found by its UID (image/mkimage.sh -u names it)
PASSWD = "root:x:0:0::/root:/bin/bash\nbin:x:1:1::/:/usr/bin/nologin\n" \
         "user:x:32011:32011:John Doe:/home/user:/bin/bash\n"
PACMAN_CONF = ("[options]\nDisableSandboxFilesystem\n\n[pocketarch]\nSigLevel = Required\n"
               "Server = https://repo.example.org/repo/aarch64\n\n[core]\nInclude = /etc/pacman.d/mirrorlist\n")


def good_tree(root):
    """The file tree of an image that may be offered."""
    files = {
        "etc/machine-id": "",
        "etc/shadow": SHADOW,
        "etc/passwd": PASSWD,
        "etc/pacman.conf": PACMAN_CONF,
        "etc/pacman.d/mirrorlist": "Server = https://mirror.example.org/$arch/$repo\n",
        "etc/ssh/sshd_config": "PasswordAuthentication no\n",
        "var/lib/pacman/local/pocketarch-keyring-1-1/desc": "%NAME%\npocketarch-keyring\n",
        "usr/lib/systemd/system/plinius-greeter-password.path": "[Path]\n",
        # Sandbox paths a newly installed phone has: in the image, made by systemd for the unit
        # or by tmpfiles.d, allowed to be missing, or a condition skips the unit without it
        "usr/lib/systemd/system/ofono.service": "[Service]\nReadWritePaths=/var/lib/ofono\n",
        "var/lib/ofono/.keep": "",
        "usr/lib/systemd/system/biomd.service": "[Service]\nExecStart=/usr/bin/biomd\n",
        "usr/lib/systemd/system/biomd.service.d/sandbox.conf":
            "[Service]\nStateDirectory=biomd\nReadWritePaths=/var/lib/biomd\n",
        "usr/lib/tmpfiles.d/nfcd.conf": "d /var/lib/nfcd 0700 nfc nfc -\n",
        "usr/lib/systemd/system/nfcd.service": "[Service]\nReadWritePaths=/var/lib/nfcd -/var/lib/x\n",
        "usr/lib/systemd/system/wkd-sync.service": "[Unit]\nConditionPathIsDirectory=/etc/pacman.d/gnupg/\n"
            "[Service]\nReadWritePaths=/etc/pacman.d/gnupg\n",
        "usr/share/plinius-boot/ut/vendor_boot.img": "ut vendor_boot without systempart",
        "usr/share/plinius-boot/vendor_boot.img": "vendor_boot with prompt",
        "usr/share/plinius-boot/init_boot.img": "init_boot with prompt",
        "usr/share/plinius-boot/initrd.cpio.gz": "initrd with prompt",
        "usr/share/plinius-boot/zImage": "kernel",
        "home/user/.bashrc": "",
        "root/.cache/x": "",
    }
    for name, path in UT_FILES.items():
        if name not in FROM_PHONE:
            files[path] = f"content of {name}"
    files["usr/share/plinius-boot/vendor.sha256"] = "".join(
        f"{sha('content of ' + name)} {1 << 20} {name[8:-4]}\n" for name in sorted(FROM_PHONE))
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    (root / "var/cache/pacman/pkg").mkdir(parents=True)
    (root / "root/.ssh").mkdir(mode=0o700)
    kernel(root, KREL)
    share = root / "usr/share/plinius-boot"
    (share / "zImage").write_bytes(kernel_blob(KREL))
    (share / "boot.img").write_bytes(avb_partition(boot_img(KREL), 256 * 1024, 160 * 1024))
    # The fallback as image/mkimage.sh keeps it
    kept = root / "var/lib/plinius-kernel/kept" / OLDREL
    (kept / "modules").mkdir(parents=True)
    for name in ("boot.img", "Image.gz", "system_dlkm.img", "modules/plinius-backlight.ko"):
        (kept / name).write_bytes(b"x")
    (root / "var/lib/plinius-kernel/previous").write_text(OLDREL + "\n")
    return root


KREL, OLDREL = "6.1.193-plinius103", "6.1.192-plinius23"


def kernel(root, rel):
    """The files of plinius-kernel's release rel in the image."""
    d = root / "usr/lib/plinius/kernel" / rel
    d.mkdir(parents=True)
    (d / "boot.img").write_bytes(boot_img(KREL))
    (d / "Image.gz").write_bytes(kernel_blob(KREL))
    (d / "system_dlkm.img").write_bytes(b"erofs")


def make_image(tree, out, size="96M"):
    subprocess.run(["mkfs.ext4", "-q", "-L", "plinius-arch", "-d", str(tree), str(out), size], check=True)
    return out


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture(scope="module")
def signing(tmp_path_factory):
    """The repository key, and one that is not it."""
    base = tmp_path_factory.mktemp("k")
    with Keys(base, "repo") as repo, Keys(base, "other") as other:
        yield repo, other


@pytest.fixture
def volla(tmp_path, fake_bin, signing):
    root = tmp_path / "volla"
    shutil.copytree(signing[0].dir, root / "pkgbuilds/pocketarch-keyring")
    use_key(root, signing[0])
    for tool in ("gpg", "gpgv"):
        (fake_bin.path / tool).symlink_to(shutil.which(tool))
    (root / "tools").mkdir(parents=True)
    for script in ("lib.sh", "image-check.sh", "downloads.sh", "unit-paths.py"):
        shutil.copy2(TOOLS / script, root / "tools" / script)
    device_files(root)
    (root / "devices/ansuz/ut-build.sha256").write_text("# build 04112026\n" + "".join(
        f"{sha('content of ' + name)}  {name}\n" for name in UT_FILES) +
        f"{sha('ut vendor_boot as published')}  vendor_boot.img\n")
    (root / "devices/ansuz/boot-files.sha256").write_text(f"{sha('kernel')}  zImage\n{sha('ut ramdisk')}  initrd.cpio.gz\n")
    # The Plinius keeps an older kernel as the fallback (image-check.sh asks for it only then)
    (root / "devices/ansuz/fallback-kernel.sha256").write_text(
        f"{sha('fallback')}  plinius-kernel-6.1.192-23-aarch64.pkg.tar.zst\n")
    (fake_bin.path / "debugfs").symlink_to(shutil.which("debugfs"))
    fake_bin.stub("rsync")
    # The server's latest.json: the file server-latest.json in tmp_path, none if it is missing;
    # ssh-code makes ssh fail
    fake_bin.stub("ssh", f'''
code=$(cat "{tmp_path}/ssh-code" 2>/dev/null || echo 0)
[ "$code" = 0 ] || exit $code
cat "{tmp_path}/server-latest.json" 2>/dev/null
exit 0''')
    boot_test(root, 0)
    return root


# --- a phone that starts from its own firmware (devices/ctwo: firmware.sha256, mkimage.sh -f) ---

CTWO_KREL = "6.1.196-ctwo4"
# The firmware's own boot images, with the magic of their headers
FW_VENDOR_BOOT = "VNDRBOOT the firmware's vendor_boot"
FW_INIT_BOOT = "ANDROID! the firmware's init_boot"


def ultra_tree(root):
    """The file tree of an image for the Ultra that may be offered: no vendor files and no pins of them,
    Halium's Android system, as halium-rebuild's base the firmware's vendor_boot and init_boot with
    Halium's ramdisk, both with the password prompt on top for PocketArch Installer, ctwo-kernel's
    kernel in boot.img; no zImage, no boot entry, no UT images, no fallback."""
    good_tree(root)
    for path in ("usr/share/plinius-boot/ut", "usr/share/plinius-boot/zImage", "usr/share/plinius-boot/initrd.cpio.gz",
                 "usr/share/plinius-boot/vendor.sha256", "var/lib/lxc/android/system_dlkm.img",
                 "var/lib/plinius-kernel", "usr/lib/plinius/kernel"):
        target = root / path
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    share = root / "usr/share/plinius-boot"
    (share / "device").write_text("ctwo\n")
    base = root / "usr/share/pocketarch-crypt/base"
    base.mkdir(parents=True)
    (base / "vendor_boot.img").write_text(FW_VENDOR_BOOT)
    (base / "init_boot.img").write_bytes(b"ANDROID!" + b"halium ramdisk")
    (share / "vendor_boot.img").write_bytes(b"VNDRBOOT" + b"firmware's ramdisks with the prompt")
    (share / "init_boot.img").write_bytes(b"ANDROID!" + b"halium ramdisk with the prompt")
    (root / "var/lib/lxc/android/android-rootfs.img").write_text("halium android system")
    d = root / "usr/lib/plinius/kernel" / CTWO_KREL
    d.mkdir(parents=True)
    (d / "boot.img").write_bytes(boot_img(CTWO_KREL))
    (share / "boot.img").write_bytes(avb_partition(boot_img(CTWO_KREL), 256 * 1024, 160 * 1024))
    return root


def add_ultra(root):
    """devices/ctwo as in the repository, with pins of the test's own: the firmware's boot images and
    Halium's Android system"""
    there = root / "devices/ctwo"
    there.mkdir(parents=True)
    for name in ("device.conf", "packages"):
        shutil.copy2(REPO / "devices/ctwo" / name, there)
    (root / "devices/ctwo/firmware.sha256").write_text("# A17\n" + "".join(
        f"{sha(text)}  {name}\n" for name, text in (("vendor_boot.img", FW_VENDOR_BOOT),
                                                    ("init_boot.img", FW_INIT_BOOT))))
    conf = root / "halium/16.conf"
    conf.write_text(conf.read_text() + f"HALIUM_ROOTFS_SHA256={sha('halium android system')}\n")


def boot_test(root, status):
    """image/test-image.sh as a stand-in: logs the image it was given, answers with status."""
    f = root / "image" / "test-image.sh"
    f.parent.mkdir(exist_ok=True)
    f.write_text(f'#!/bin/bash\necho "$@" >> "{root}/boot-test.log"\nexit {status}\n')
    f.chmod(0o755)


def boot_tests(root):
    log = root / "boot-test.log"
    return log.read_text().splitlines() if log.exists() else []


def use_key(root, key):
    (root / "signing-key").write_text(str(key.home) if key else str(root / "no-key"))


def signed_index(f):
    """What a signed latest.json or app.json says, without its time, once the time is one of now."""
    data = json.loads(f.read_text())
    assert type(data["signed"]) is int and abs(data.pop("signed") - time.time()) < 300
    return data


def good_signature(volla, f):
    """As PocketArch Installer checks it: gpgv with the key of pocketarch-keyring alone."""
    keyring = volla.parent / "check.kbx"
    if not keyring.exists():
        subprocess.run(["gpg", "--batch", "--homedir", str(volla), "--dearmor", "-o", str(keyring),
                        str(volla / "pkgbuilds/pocketarch-keyring/plinius.gpg")], check=True, capture_output=True)
    return subprocess.run(["gpgv", "--keyring", str(keyring), f"{f}.sig", str(f)], capture_output=True).returncode == 0


def run(volla, fake_bin, script, *args, **env):
    env.setdefault("SIGN_GNUPG", (volla / "signing-key").read_text())
    return subprocess.run(["bash", str(volla / "tools" / script), *map(str, args)], capture_output=True,
                          text=True, env=fake_bin.env(isolated=True, **env), stdin=subprocess.DEVNULL)


def check(volla, fake_bin, image):
    return run(volla, fake_bin, "image-check.sh", image)


# --- image-check.sh -----------------------------------------------------------------------------

def test_a_clean_image_passes_every_check(tmp_path, volla, fake_bin):
    r = check(volla, fake_bin, make_image(good_tree(tmp_path / "t"), tmp_path / "a.img"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FAIL" not in r.stdout
    assert r.stdout.count("ok: ") == 40
    assert "can be offered for download" in r.stderr


def spoil_key(t):
    (t / "root/.ssh/authorized_keys").write_text("ssh-ed25519 AAAA builder@pc\n")


def spoil_user_key(t):
    (t / "home/user/.ssh").mkdir()
    (t / "home/user/.ssh/authorized_keys").write_text("ssh-ed25519 AAAA\n")


def spoil_history(t):
    (t / "root/.bash_history").write_text("passwd user\n")


def spoil_host_key(t):
    (t / "etc/ssh/ssh_host_ed25519_key").write_text("PRIVATE")


def spoil_machine_id(t):
    (t / "etc/machine-id").write_text("0123456789abcdef0123456789abcdef\n")


def spoil_no_machine_id(t):
    (t / "etc/machine-id").unlink()


def spoil_gnupg(t):
    (t / "etc/pacman.d/gnupg").mkdir(parents=True)


def spoil_cache(t):
    (t / "var/cache/pacman/pkg/vim-9.1-1-aarch64.pkg.tar.zst").write_text("x")


def spoil_pin(t):
    (t / "etc/shadow").write_text(SHADOW.replace("user:!:", "user:$y$j9T$salt$hash:"))


def spoil_no_user(t):
    (t / "etc/passwd").write_text(PASSWD.replace(":32011:", ":32012:"))


def spoil_root_password(t):
    (t / "etc/shadow").write_text(SHADOW.replace("root:*:", "root::"))


def spoil_no_greeter(t):
    (t / "usr/lib/systemd/system/plinius-greeter-password.path").unlink()


def spoil_no_repo(t):
    (t / "etc/pacman.conf").write_text("[options]\n\n[core]\nInclude = /etc/pacman.d/mirrorlist\n")


def spoil_optional_sig(t):
    (t / "etc/pacman.conf").write_text(PACMAN_CONF.replace("SigLevel = Required", "SigLevel = Optional"))


def spoil_http(t):
    (t / "etc/pacman.conf").write_text(PACMAN_CONF.replace("https://", "http://"))


def spoil_aur(t):
    (t / "etc/pacman.conf").write_text(PACMAN_CONF + "\n[aur]\nInclude = /etc/pacman.d/mirrorlist\n")


def spoil_http_mirror(t):
    with open(t / "etc/pacman.d/mirrorlist", "a") as f:
        f.write("Server = http://mirror.example.org/$arch/$repo\n")


def spoil_no_mirror(t):
    (t / "etc/pacman.d/mirrorlist").write_text("# none\n")


def spoil_no_keyring(t):
    shutil.rmtree(t / "var/lib/pacman/local/pocketarch-keyring-1-1")


def spoil_vendor(t):
    (t / "var/lib/lxc/android/vendor.img").write_text("content of android/vendor.img")


def spoil_vendor_dlkm(t):
    (t / "var/lib/lxc/android/vendor_dlkm.img").write_text("content of android/vendor_dlkm.img")


def spoil_pins(t):
    pins = t / "usr/share/plinius-boot/vendor.sha256"
    pins.write_text(pins.read_text().replace(sha("content of android/vendor.img"), "0" * 64))


def spoil_no_pins(t):
    pins = t / "usr/share/plinius-boot/vendor.sha256"
    pins.write_text("".join(l + "\n" for l in pins.read_text().splitlines() if not l.endswith(" vendor")))


def spoil_android(t):
    (t / "var/lib/lxc/android/system_dlkm.img").write_text("modules of another kernel")


def spoil_kernel(t):
    (t / "usr/share/plinius-boot/zImage").write_text("another kernel")


def spoil_boot_kernel(t):
    (t / "usr/share/plinius-boot/boot.img").write_bytes(
        avb_partition(boot_img("6.1.145-g8bd3c12ba5c3"), 256 * 1024, 160 * 1024))


def spoil_boot_avb(t):
    # The kernel is there, but the hash descriptor still describes another image
    part = bytearray(avb_partition(boot_img("6.1.145-g8bd3c12ba5c3"), 256 * 1024, 160 * 1024))
    img = boot_img(KREL)
    part[:len(img)] = img
    (t / "usr/share/plinius-boot/boot.img").write_bytes(bytes(part))


def spoil_boot_no_footer(t):
    (t / "usr/share/plinius-boot/boot.img").write_bytes(boot_img(KREL))


def spoil_two_kernels(t):
    kernel(t, "6.1.194-plinius1")


def spoil_no_fallback(t):
    (t / "var/lib/plinius-kernel/previous").unlink()


def spoil_fallback_files(t):
    shutil.rmtree(t / "var/lib/plinius-kernel/kept" / OLDREL / "modules")


def spoil_fallback_is_the_kernel(t):
    (t / "var/lib/plinius-kernel/previous").write_text(KREL + "\n")


def spoil_no_prompt(t):
    (t / "usr/share/plinius-boot/init_boot.img").unlink()


def spoil_sandbox_path(t):
    # bluebinder before bluetooth.service, which makes the directory: 226/NAMESPACE on a new phone
    d = t / "usr/lib/systemd/system/bluebinder.service.d"
    d.mkdir(parents=True)
    (t / "usr/lib/systemd/system/bluebinder.service").write_text("[Service]\nExecStart=/x\n")
    (d / "sandbox.conf").write_text("[Service]\nProtectSystem=strict\nReadWritePaths=/var/lib/bluetooth\n")


@pytest.mark.parametrize("spoil, line", [
    (spoil_key, "no SSH key in /root"),
    (spoil_user_key, "no SSH key in /home/user"),
    (spoil_history, "no .bash_history in /root"),
    (spoil_host_key, "no SSH host keys"),
    (spoil_machine_id, "machine-id is there and empty"),
    (spoil_no_machine_id, "machine-id is there and empty"),
    (spoil_gnupg, "no pacman keyring"),
    (spoil_cache, "no package cache"),
    (spoil_pin, "user has no password"),
    (spoil_no_user, "the image has its user (UID 32011)"),
    (spoil_root_password, "root has no password"),
    (spoil_no_greeter, "the phone asks for a PIN at its first start"),
    (spoil_optional_sig, "[pocketarch] takes signed packages only"),
    (spoil_http, "[pocketarch] comes from an https server"),
    (spoil_aur, "nothing from the AUR"),
    (spoil_http_mirror, "only https mirrors of Arch Linux ARM"),
    (spoil_no_mirror, "only https mirrors of Arch Linux ARM"),
    (spoil_no_keyring, "pocketarch-keyring is installed"),
    (spoil_vendor, "no vendor.img"),
    (spoil_vendor_dlkm, "no vendor_dlkm.img"),
    (spoil_pins, "vendor.sha256 names vendor.img"),
    (spoil_no_pins, "vendor.sha256 names vendor.img"),
    (spoil_android, "system_dlkm.img as pinned"),
    (spoil_kernel, "zImage is the kernel of plinius-kernel"),
    (spoil_boot_kernel, "boot.img holds the kernel of plinius-kernel"),
    (spoil_boot_avb, "boot.img holds the kernel of plinius-kernel"),
    (spoil_boot_no_footer, "boot.img holds the kernel of plinius-kernel"),
    (spoil_two_kernels, "one release of plinius-kernel installed"),
    (spoil_no_fallback, "an older plinius-kernel kept as the fallback"),
    (spoil_fallback_files, "an older plinius-kernel kept as the fallback"),
    (spoil_fallback_is_the_kernel, "an older plinius-kernel kept as the fallback"),
    (spoil_no_prompt, "init_boot.img with the password prompt"),
    (spoil_sandbox_path, "every path the services' sandboxes need is there: missing "
                         "/var/lib/bluetooth (bluebinder.service)"),
], ids=lambda v: v.__name__ if callable(v) else None)
def test_an_image_with_a_flaw_is_refused(tmp_path, volla, fake_bin, spoil, line):
    tree = good_tree(tmp_path / "t")
    spoil(tree)
    r = check(volla, fake_bin, make_image(tree, tmp_path / "a.img"))
    assert r.returncode == 1
    failed = [l for l in r.stdout.splitlines() if l.startswith("FAIL: ")]
    assert len(failed) == 1 and failed[0].startswith("FAIL: " + line), r.stdout
    assert "must not be offered for download" in r.stderr


def test_a_large_package_database_is_read_whole(tmp_path, volla, fake_bin):
    # A real image lists about 900 packages, pocketarch-keyring somewhere in between. grep -q stops at
    # the first match; if the listing goes on writing after that, its SIGPIPE must not turn the check
    # into a failure (pipefail). debugfs here prints that line first and the rest a moment later,
    # which makes the race of a real image certain.
    real = shutil.which("debugfs")
    (fake_bin.path / "debugfs").unlink()
    fake_bin.stub("debugfs", f"""
if [[ $2 == 'ls -p "/var/lib/pacman/local"' ]]; then
	"{real}" "$@" 2>/dev/null | grep pocketarch-keyring
	sleep 0.3
	for i in $(seq 3000); do echo "/1/040755/0/0/package-$i-1.0-1//"; done
	exit 0
fi
exec "{real}" "$@"
""")
    r = check(volla, fake_bin, make_image(good_tree(tmp_path / "t"), tmp_path / "a.img"))
    assert r.returncode == 0, r.stdout


def test_an_image_without_our_repo_gets_no_updates_and_is_refused(tmp_path, volla, fake_bin):
    tree = good_tree(tmp_path / "t")
    spoil_no_repo(tree)
    r = check(volla, fake_bin, make_image(tree, tmp_path / "a.img"))
    assert r.returncode == 1
    assert [l for l in r.stdout.splitlines() if l.startswith("FAIL: ")] == [
        "FAIL: [pocketarch] takes signed packages only", "FAIL: [pocketarch] comes from an https server"]


def test_an_image_without_room_for_the_vendor_files_is_refused(tmp_path, volla, fake_bin):
    # 1 MiB each in the pins, 64 MiB beyond: a file system of 48 MiB is too small
    r = check(volla, fake_bin, make_image(good_tree(tmp_path / "t"), tmp_path / "a.img", "48M"))
    assert r.returncode == 1
    assert [l for l in r.stdout.splitlines() if l.startswith("FAIL: ")] == [
        "FAIL: room for vendor.img and vendor_dlkm.img"]


def test_the_check_reads_only_ext4(tmp_path, volla, fake_bin):
    packed = tmp_path / "a.img.zst"
    packed.write_bytes(b"\x28\xb5\x2f\xfd not ext4")
    r = check(volla, fake_bin, packed)
    assert r.returncode == 1 and "is not an ext4 image" in r.stderr
    r = check(volla, fake_bin, tmp_path / "missing.img")
    assert r.returncode == 1 and "missing" in r.stderr


def test_the_check_leaves_the_image_as_it_was(tmp_path, volla, fake_bin):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "a.img")
    before = hashlib.sha256(image.read_bytes()).hexdigest()
    assert check(volla, fake_bin, image).returncode == 0
    assert hashlib.sha256(image.read_bytes()).hexdigest() == before


def test_a_clean_image_for_the_ultra_passes_its_checks(tmp_path, volla, fake_bin):
    add_ultra(volla)
    r = check(volla, fake_bin, make_image(ultra_tree(tmp_path / "t"), tmp_path / "a.img"))
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    assert all(l.startswith("ok: ") for l in lines) and len(lines) == 33
    for line in ("ok: no vendor.img (it stays on the phone's partitions)",
                 "ok: android-rootfs.img as pinned in halium/16.conf",
                 "ok: the firmware's vendor_boot.img as pinned in devices/ctwo/firmware.sha256",
                 "ok: init_boot.img with Halium's start ramdisk",
                 "ok: vendor_boot.img with the password prompt",
                 "ok: init_boot.img with the password prompt",
                 "ok: one release of ctwo-kernel installed",
                 "ok: boot.img holds the kernel of ctwo-kernel, its AVB data valid"):
        assert line in lines
    # Nothing of the Plinius's own: vendor pins, UT's images, zImage, boot entry, fallback
    assert not any(w in r.stdout for w in ("vendor.sha256", "UT's", "zImage", "initrd", "fallback", "room for"))


def ultra_spoil_vendor_boot(t):
    (t / "usr/share/pocketarch-crypt/base/vendor_boot.img").write_text("another vendor_boot")

def ultra_spoil_firmware_init_boot(t):
    (t / "usr/share/pocketarch-crypt/base/init_boot.img").write_text(FW_INIT_BOOT)

def ultra_spoil_no_boot_image(t):
    (t / "usr/share/pocketarch-crypt/base/init_boot.img").write_text("halium ramdisk without a header")

def ultra_spoil_prompt_vendor_boot_is_the_firmwares(t):
    # Without the prompt in front, an encrypted phone could not be unlocked at its next start
    (t / "usr/share/plinius-boot/vendor_boot.img").write_text(FW_VENDOR_BOOT)

def ultra_spoil_prompt_init_boot_is_the_firmwares(t):
    (t / "usr/share/plinius-boot/init_boot.img").write_text(FW_INIT_BOOT)

def ultra_spoil_prompt_vendor_boot_no_image(t):
    (t / "usr/share/plinius-boot/vendor_boot.img").write_text("ramdisks without a header")

def ultra_spoil_prompt_init_boot_missing(t):
    (t / "usr/share/plinius-boot/init_boot.img").unlink()

def ultra_spoil_android(t):
    (t / "var/lib/lxc/android/android-rootfs.img").write_text("another android system")

def ultra_spoil_vendor(t):
    (t / "var/lib/lxc/android/vendor.img").write_text("vendor")

def ultra_spoil_kernel(t):
    (t / "usr/share/plinius-boot/boot.img").write_bytes(avb_partition(boot_img(KREL), 256 * 1024, 160 * 1024))


@pytest.mark.parametrize("spoil, line", [
    (ultra_spoil_vendor_boot, "the firmware's vendor_boot.img as pinned"),
    (ultra_spoil_firmware_init_boot, "init_boot.img with Halium's start ramdisk"),
    (ultra_spoil_no_boot_image, "init_boot.img with Halium's start ramdisk"),
    (ultra_spoil_prompt_vendor_boot_is_the_firmwares, "vendor_boot.img with the password prompt"),
    (ultra_spoil_prompt_init_boot_is_the_firmwares, "init_boot.img with the password prompt"),
    (ultra_spoil_prompt_vendor_boot_no_image, "vendor_boot.img with the password prompt"),
    (ultra_spoil_prompt_init_boot_missing, "init_boot.img with the password prompt"),
    (ultra_spoil_android, "android-rootfs.img as pinned in halium/16.conf"),
    (ultra_spoil_vendor, "no vendor.img (it stays on the phone's partitions)"),
    (ultra_spoil_kernel, "boot.img holds the kernel of ctwo-kernel"),
], ids=lambda v: v.__name__ if callable(v) else None)
def test_an_image_for_the_ultra_with_a_flaw_is_refused(tmp_path, volla, fake_bin, spoil, line):
    add_ultra(volla)
    tree = ultra_tree(tmp_path / "t")
    spoil(tree)
    r = check(volla, fake_bin, make_image(tree, tmp_path / "a.img"))
    assert r.returncode == 1
    failed = [l for l in r.stdout.splitlines() if l.startswith("FAIL: ")]
    assert len(failed) == 1 and failed[0].startswith("FAIL: " + line), r.stdout


def test_the_phone_comes_from_the_image_and_device_must_agree(tmp_path, volla, fake_bin):
    add_ultra(volla)
    ultra = make_image(ultra_tree(tmp_path / "u"), tmp_path / "u.img")
    plinius = make_image(good_tree(tmp_path / "p"), tmp_path / "p.img")
    assert run(volla, fake_bin, "image-check.sh", ultra, DEVICE="ctwo").returncode == 0
    r = run(volla, fake_bin, "image-check.sh", ultra, DEVICE="ansuz")
    assert r.returncode == 1 and "is made for ctwo, not for ansuz (DEVICE)" in r.stderr and "ok: " not in r.stdout
    # An image that names no phone was made for the Plinius
    r = run(volla, fake_bin, "image-check.sh", plinius, DEVICE="ctwo")
    assert r.returncode == 1 and "is made for ansuz, not for ctwo (DEVICE)" in r.stderr


def test_a_phone_without_a_kernel_package_gets_no_check(tmp_path, volla, fake_bin):
    add_ultra(volla)
    (volla / "devices/ctwo/packages").write_text("ctwo-device\n")
    r = check(volla, fake_bin, make_image(ultra_tree(tmp_path / "t"), tmp_path / "a.img"))
    assert r.returncode == 1 and "devices/ctwo/packages names no kernel package (*-kernel)" in r.stderr


# --- downloads.sh image -------------------------------------------------------------------------

def downloads(volla):
    return volla / "build" / "downloads"


def test_image_is_packed_with_a_latest_json_plinius_boot_takes(tmp_path, volla, fake_bin):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    r = run(volla, fake_bin, "downloads.sh", "image", image, "2026.11.22")
    assert r.returncode == 0, r.stderr
    d = downloads(volla) / "images"
    packed = d / "plinius-arch-22112026.img.zst"
    assert subprocess.run(["zstd", "-dc", str(packed)], capture_output=True, check=True).stdout == image.read_bytes()
    digest = hashlib.sha256(packed.read_bytes()).hexdigest()
    assert signed_index(d / "latest.json") == {
        "version": "2026.11.22", "url": "https://dl.pocketarch.eu/images/plinius-arch-22112026.img.zst",
        "size": packed.stat().st_size, "sha256": digest, "device": "ansuz"}
    assert good_signature(volla, d / "latest.json")
    assert (d / "plinius-arch-22112026.img.zst.sha256").read_text() == f"{digest}  plinius-arch-22112026.img.zst\n"
    for f in d.iterdir():
        assert f.stat().st_mode & 0o777 == 0o644, f
    assert not list(d.glob("*.part"))


def test_latest_json_is_what_plinius_boot_accepts(tmp_path, volla, fake_bin):
    # latest_image() in PocketArch Installer: https on the server of latest.json, a name of its rule, an
    # int size, 64 hex digits (the same rules, restated here as pocketarch-installer is another project)
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    assert run(volla, fake_bin, "downloads.sh", "image", image, DOWNLOAD_URL="https://dl.example.org").returncode == 0
    data = json.loads((downloads(volla) / "images" / "latest.json").read_text())
    assert data["url"] == "https://dl.example.org/images/plinius-arch-22112026.img.zst"
    assert type(data["size"]) is int and 0 < data["size"] < 1 << 40
    assert len(data["sha256"]) == 64 and set(data["sha256"]) <= set("0123456789abcdef")
    assert len(data["version"]) == 10  # the date, YYYY.MM.DD


def test_the_image_is_booted_before_it_is_packed(tmp_path, volla, fake_bin):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    assert run(volla, fake_bin, "downloads.sh", "image", image).returncode == 0
    assert boot_tests(volla) == [str(image)]


def test_an_image_that_fails_the_boot_test_is_not_offered(tmp_path, volla, fake_bin):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    boot_test(volla, 1)
    r = run(volla, fake_bin, "downloads.sh", "image", image)
    assert r.returncode == 1 and "failed the boot test, it is not offered" in r.stderr
    assert not (downloads(volla) / "images").exists()


def test_the_boot_test_left_out_on_purpose(tmp_path, volla, fake_bin):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    boot_test(volla, 1)
    r = run(volla, fake_bin, "downloads.sh", "image", image, IMAGE_BOOT_TEST="off")
    assert r.returncode == 0, r.stderr
    assert "boot test left out (IMAGE_BOOT_TEST=off)" in r.stderr
    assert boot_tests(volla) == []


def test_an_image_that_fails_the_check_is_not_offered(tmp_path, volla, fake_bin):
    tree = good_tree(tmp_path / "t")
    spoil_key(tree)
    image = make_image(tree, tmp_path / "plinius-arch-22112026.img")
    r = run(volla, fake_bin, "downloads.sh", "image", image)
    assert r.returncode == 1 and "failed the check, it is not offered" in r.stderr
    assert not (downloads(volla) / "images").exists()


@pytest.mark.parametrize("args, env, error", [
    (["image", "missing.img"], {}, "missing.img missing"),
    (["image", "with space.img"], {}, "is not a name PocketArch Installer takes"),
    (["image", "plinius.img", "1 0"], {}, "invalid version"),
    (["image", "plinius.img"], {"DOWNLOAD_URL": "http://plinius.example.org"}, "DOWNLOAD_URL must be https"),
    (["image", "plinius.img"], {"ZSTD_LEVEL": "22"}, "ZSTD_LEVEL must be 1 to 19"),
    (["app", "pocketarch-installer.zip"], {}, "is neither the Flatpak nor the archive of PocketArch Installer"),
    (["app"], {}, "usage: tools/downloads.sh app FILE..."),
    (["app", "eu.pocketarch.Installer.flatpak", "x"], {}, None),
    (["upload"], {}, "DOWNLOAD_TARGET"),
    (["upload"], {"DOWNLOAD_TARGET": "u@h:/srv/www"}, "nothing in"),
    (["publish"], {}, "usage:"),
])
def test_wrong_arguments_stop_before_anything_happens(tmp_path, volla, fake_bin, args, env, error):
    for name in ("with space.img", "plinius.img", "pocketarch-installer.zip"):
        (tmp_path / name).write_text("x")
    r = subprocess.run(["bash", str(volla / "tools" / "downloads.sh"), *args], capture_output=True, text=True,
                       cwd=tmp_path, env=fake_bin.env(isolated=True, **env), stdin=subprocess.DEVNULL)
    if error is None:  # app with a missing file
        assert r.returncode == 1 and "eu.pocketarch.Installer.flatpak missing" in r.stderr
    else:
        assert r.returncode == 1 and error in r.stderr, r.stderr
    assert fake_bin.calls("rsync") == []
    assert not (downloads(volla) / "images").exists()


def test_the_image_before_stays_older_ones_leave(tmp_path, volla, fake_bin):
    tree = good_tree(tmp_path / "t")
    for day in ("20", "21", "22"):
        image = make_image(tree, tmp_path / f"plinius-arch-{day}112026.img")
        assert run(volla, fake_bin, "downloads.sh", "image", image, f"2026.11.{day}").returncode == 0
    d = downloads(volla) / "images"
    assert sorted(f.name for f in d.iterdir()) == [
        "latest.json", "latest.json.sig", "plinius-arch-21112026.img.zst", "plinius-arch-21112026.img.zst.sha256",
        "plinius-arch-22112026.img.zst", "plinius-arch-22112026.img.zst.sha256"]
    assert json.loads((d / "latest.json").read_text())["version"] == "2026.11.22"


def test_another_phone_gets_an_index_of_its_own(tmp_path, volla, fake_bin):
    add_ultra(volla)
    plinius = make_image(good_tree(tmp_path / "p"), tmp_path / "plinius-arch-24122026.img")
    assert run(volla, fake_bin, "downloads.sh", "image", plinius, "2026.12.24").returncode == 0
    ultra = make_image(ultra_tree(tmp_path / "u"), tmp_path / "pocketarch-ctwo-24122026.img")
    r = run(volla, fake_bin, "downloads.sh", "image", ultra, "2026.12.24")
    assert r.returncode == 0, r.stderr
    assert "images/ctwo/latest.json names version 2026.12.24" in r.stderr
    d = downloads(volla) / "images"
    packed = d / "ctwo" / "pocketarch-ctwo-24122026.img.zst"
    digest = hashlib.sha256(packed.read_bytes()).hexdigest()
    assert signed_index(d / "ctwo" / "latest.json") == {
        "version": "2026.12.24", "url": "https://dl.pocketarch.eu/images/ctwo/pocketarch-ctwo-24122026.img.zst",
        "size": packed.stat().st_size, "sha256": digest, "device": "ctwo"}
    assert good_signature(volla, d / "ctwo" / "latest.json")
    assert sorted(f.name for f in (d / "ctwo").iterdir()) == [
        "latest.json", "latest.json.sig", "pocketarch-ctwo-24122026.img.zst", "pocketarch-ctwo-24122026.img.zst.sha256"]
    # The Plinius's index, where every PocketArch Installer looks, is untouched
    assert json.loads((d / "latest.json").read_text())["url"] == \
        "https://dl.pocketarch.eu/images/plinius-arch-24122026.img.zst"
    assert (d / "plinius-arch-24122026.img.zst").exists()
    assert boot_tests(volla) == [str(plinius), str(ultra)]


def test_each_phone_keeps_its_own_image_before(tmp_path, volla, fake_bin):
    add_ultra(volla)
    tree = ultra_tree(tmp_path / "u")
    for day in ("22", "23", "24"):
        image = make_image(tree, tmp_path / f"pocketarch-ctwo-{day}122026.img")
        assert run(volla, fake_bin, "downloads.sh", "image", image, f"2026.12.{day}").returncode == 0
    plinius = make_image(good_tree(tmp_path / "p"), tmp_path / "plinius-arch-24122026.img")
    assert run(volla, fake_bin, "downloads.sh", "image", plinius, "2026.12.24").returncode == 0
    d = downloads(volla) / "images"
    assert sorted(f.name for f in (d / "ctwo").glob("*.img.zst")) == [
        "pocketarch-ctwo-23122026.img.zst", "pocketarch-ctwo-24122026.img.zst"]
    assert sorted(f.name for f in d.glob("*.img.zst")) == ["plinius-arch-24122026.img.zst"]


# --- downloads.sh app ---------------------------------------------------------------------------

def test_the_app_goes_under_its_name_and_the_one_the_homepage_links(tmp_path, volla, fake_bin):
    app = tmp_path / "eu.pocketarch.Installer-0.16-x86_64.flatpak"
    app.write_bytes(b"flatpak bundle")
    assert run(volla, fake_bin, "downloads.sh", "app", app).returncode == 0
    d = downloads(volla) / "downloads"
    assert (d / app.name).read_bytes() == b"flatpak bundle"
    assert (d / "eu.pocketarch.Installer-x86_64.flatpak").read_bytes() == b"flatpak bundle"
    digest = hashlib.sha256(b"flatpak bundle").hexdigest()
    assert (d / "eu.pocketarch.Installer-x86_64.flatpak.sha256").read_text() == f"{digest}  eu.pocketarch.Installer-x86_64.flatpak\n"


def test_the_flatpak_for_arm_goes_under_its_own_linked_name(tmp_path, volla, fake_bin):
    # Beside the one for x86_64, which it must not replace
    x86 = tmp_path / "eu.pocketarch.Installer-0.42-x86_64.flatpak"
    x86.write_bytes(b"x86 bundle")
    arm = tmp_path / "eu.pocketarch.Installer-0.42-aarch64.flatpak"
    arm.write_bytes(b"arm bundle")
    assert run(volla, fake_bin, "downloads.sh", "app", x86, arm).returncode == 0
    d = downloads(volla) / "downloads"
    assert (d / "eu.pocketarch.Installer-x86_64.flatpak").read_bytes() == b"x86 bundle"
    assert (d / "eu.pocketarch.Installer-aarch64.flatpak").read_bytes() == b"arm bundle"
    digest = hashlib.sha256(b"arm bundle").hexdigest()
    assert (d / "eu.pocketarch.Installer-aarch64.flatpak.sha256").read_text() == f"{digest}  eu.pocketarch.Installer-aarch64.flatpak\n"
    # under the linked name already: not doubled
    only = tmp_path / "only"
    only.mkdir()
    (only / "eu.pocketarch.Installer-aarch64.flatpak").write_bytes(b"arm")
    shutil.rmtree(d)
    assert run(volla, fake_bin, "downloads.sh", "app", only / "eu.pocketarch.Installer-aarch64.flatpak").returncode == 0
    assert sorted(f.name for f in d.iterdir()) == [
        "eu.pocketarch.Installer-aarch64.flatpak", "eu.pocketarch.Installer-aarch64.flatpak.sha256"]


def test_the_app_under_the_linked_name_is_not_doubled(tmp_path, volla, fake_bin):
    app = tmp_path / "eu.pocketarch.Installer-x86_64.flatpak"
    app.write_bytes(b"bundle")
    assert run(volla, fake_bin, "downloads.sh", "app", app).returncode == 0
    assert sorted(f.name for f in (downloads(volla) / "downloads").iterdir()) == [
        "eu.pocketarch.Installer-x86_64.flatpak", "eu.pocketarch.Installer-x86_64.flatpak.sha256"]


METAINFO = """<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>eu.pocketarch.Installer</id>
  <releases>
    <release version="{version}" date="2026-11-24"/>
    <release version="0.16" date="2026-11-20"/>
  </releases>
</component>
"""


def make_archive(path, version="0.17", metainfo=True):
    """A release archive of PocketArch Installer as tools/archive.sh of pocketarch-installer packs it"""
    files = {f"pocketarch-installer-{version}/pocketarch-installer": b"#!/usr/bin/env python3\n"}
    if metainfo:
        files[f"pocketarch-installer-{version}/eu.pocketarch.Installer.metainfo.xml"] = METAINFO.format(version=version).encode()
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def test_the_archive_goes_beside_the_flatpak_under_the_name_the_homepage_links(tmp_path, volla, fake_bin):
    flatpak = tmp_path / "eu.pocketarch.Installer-x86_64.flatpak"
    flatpak.write_bytes(b"bundle")
    archive = make_archive(tmp_path / "pocketarch-installer-0.17.tar.gz")
    assert run(volla, fake_bin, "downloads.sh", "app", flatpak, archive).returncode == 0
    d = downloads(volla) / "downloads"
    assert sorted(f.name for f in d.iterdir()) == [
        "app.json", "app.json.sig", "eu.pocketarch.Installer-x86_64.flatpak", "eu.pocketarch.Installer-x86_64.flatpak.sha256",
        "pocketarch-installer-0.17.tar.gz", "pocketarch-installer-0.17.tar.gz.sha256", "pocketarch-installer.tar.gz",
        "pocketarch-installer.tar.gz.sha256"]
    assert (d / "pocketarch-installer.tar.gz").read_bytes() == archive.read_bytes()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert (d / "pocketarch-installer.tar.gz.sha256").read_text() == f"{digest}  pocketarch-installer.tar.gz\n"


def test_app_json_names_the_archive_as_latest_json_names_the_image(tmp_path, volla, fake_bin):
    archive = make_archive(tmp_path / "pocketarch-installer-0.18.tar.gz", version="0.18")
    r = run(volla, fake_bin, "downloads.sh", "app", archive)
    assert r.returncode == 0 and "app.json names PocketArch Installer 0.18" in r.stderr + r.stdout
    d = downloads(volla) / "downloads"
    data = archive.read_bytes()
    assert good_signature(volla, d / "app.json")
    assert signed_index(d / "app.json") == {
        "version": "0.18", "url": "https://dl.pocketarch.eu/downloads/pocketarch-installer-0.18.tar.gz",
        "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    assert (d / "app.json").stat().st_mode & 0o777 == 0o644
    digest = hashlib.sha256(data).hexdigest()
    assert (d / "pocketarch-installer-0.18.tar.gz.sha256").read_text() == f"{digest}  pocketarch-installer-0.18.tar.gz\n"


def test_app_json_of_a_release_stays_true_after_the_next_one(tmp_path, volla, fake_bin):
    # Someone reads app.json, the next release is uploaded, then the archive is fetched: the url
    # of the app.json read before must still give the archive its size and SHA-256 belong to
    d = downloads(volla) / "downloads"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    old = make_archive(tmp_path / "a" / "pocketarch-installer.tar.gz", version="0.17")
    assert run(volla, fake_bin, "downloads.sh", "app", old).returncode == 0
    read_before = json.loads((d / "app.json").read_text())
    new = make_archive(tmp_path / "b" / "pocketarch-installer.tar.gz", version="0.18")
    assert run(volla, fake_bin, "downloads.sh", "app", new).returncode == 0
    fetched_after = (d / read_before["url"].rsplit("/", 1)[1]).read_bytes()
    assert hashlib.sha256(fetched_after).hexdigest() == read_before["sha256"]
    assert len(fetched_after) == read_before["size"]
    # while the name the homepage links is the new release, and app.json names that one
    assert (d / "pocketarch-installer.tar.gz").read_bytes() == new.read_bytes() != old.read_bytes()
    assert json.loads((d / "app.json").read_text())["url"].endswith("/pocketarch-installer-0.18.tar.gz")


def test_the_flatpak_alone_writes_no_app_json(tmp_path, volla, fake_bin):
    flatpak = tmp_path / "eu.pocketarch.Installer-x86_64.flatpak"
    flatpak.write_bytes(b"bundle")
    assert run(volla, fake_bin, "downloads.sh", "app", flatpak).returncode == 0
    assert not (downloads(volla) / "downloads" / "app.json").exists()


@pytest.mark.parametrize("make", [
    lambda p: p.write_bytes(b"not an archive"),
    lambda p: make_archive(p, metainfo=False),
    lambda p: make_archive(p, version="0.17 <script>"),
])
def test_an_archive_without_a_clean_version_is_refused(tmp_path, volla, fake_bin, make):
    archive = tmp_path / "pocketarch-installer.tar.gz"
    make(archive)
    r = run(volla, fake_bin, "downloads.sh", "app", archive)
    assert r.returncode == 1 and "pocketarch-installer.tar.gz names no version of PocketArch Installer" in r.stderr
    assert not (downloads(volla) / "downloads").exists()


def test_one_wrong_file_puts_none_of_them_there(tmp_path, volla, fake_bin):
    archive = make_archive(tmp_path / "pocketarch-installer.tar.gz")
    other = tmp_path / "pocketarch-installer.zip"
    other.write_bytes(b"zip")
    r = run(volla, fake_bin, "downloads.sh", "app", archive, other)
    assert r.returncode == 1 and "pocketarch-installer.zip is neither" in r.stderr
    assert not (downloads(volla) / "downloads").exists()


# --- downloads.sh: the signatures ---------------------------------------------------------------

def test_without_the_repository_key_nothing_is_packed(tmp_path, volla, fake_bin, signing):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    archive = make_archive(tmp_path / "pocketarch-installer.tar.gz")
    for key, error in ((None, "no signing key"), (signing[1], "pocketarch-keyring does not contain the key")):
        use_key(volla, key)
        for args in (("image", image), ("app", archive), ("sign",)):
            r = run(volla, fake_bin, "downloads.sh", *args)
            assert r.returncode == 1 and error in r.stderr
    assert boot_tests(volla) == [] and not downloads(volla).exists()


def test_a_signature_that_fails_is_made_up_for_later_and_nothing_goes_up_before(tmp_path, volla, fake_bin):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    gpg = fake_bin.path / "gpg"
    gpg.unlink()
    fake_bin.stub("gpg", f'[[ " $* " != *" --detach-sign "* ]] || exit 2\nexec {shutil.which("gpg")} "$@"')
    r = run(volla, fake_bin, "downloads.sh", "image", image, "2026.11.22")
    assert r.returncode == 1 and "tools/downloads.sh sign does it later" in r.stderr
    d = downloads(volla) / "images"
    assert sorted(f.name for f in d.iterdir()) == ["latest.json", "plinius-arch-22112026.img.zst",
                                                   "plinius-arch-22112026.img.zst.sha256"]
    up = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www")
    assert up.returncode == 1 and "images/latest.json has no good signature" in up.stderr
    assert fake_bin.calls("rsync") == fake_bin.calls("ssh") == []
    gpg.unlink()
    gpg.symlink_to(shutil.which("gpg"))
    assert run(volla, fake_bin, "downloads.sh", "sign").returncode == 0
    assert good_signature(volla, d / "latest.json")
    assert run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www").returncode == 0


def test_sign_signs_what_was_prepared_before_there_were_signatures(tmp_path, volla, fake_bin):
    old = {"version": "2026.12.24", "url": "https://dl.pocketarch.eu/images/x.img.zst", "size": 1, "sha256": "0" * 64}
    files = {name: downloads(volla) / name for name in
             ("images/latest.json", "images/ctwo/latest.json", "downloads/app.json")}
    assert "nothing in" in run(volla, fake_bin, "downloads.sh", "sign").stderr
    for f in files.values():
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps(old))
    r = run(volla, fake_bin, "downloads.sh", "sign")
    assert r.returncode == 0, r.stderr
    assert [signed_index(f) for f in files.values()] == [{**old, "device": "ansuz"}, {**old, "device": "ctwo"}, old]
    assert all(good_signature(volla, f) for f in files.values())


@pytest.mark.parametrize("name, part", [("images/latest.json", "images"), ("downloads/app.json", "app")])
def test_an_index_changed_after_it_was_signed_is_not_uploaded(tmp_path, volla, fake_bin, signing, name, part):
    f = downloads(volla) / name
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"version": "1", "url": "https://dl.pocketarch.eu/x", "size": 1, "sha256": "0" * 64}))
    assert run(volla, fake_bin, "downloads.sh", "sign").returncode == 0
    good = f.read_bytes()
    f.write_bytes(good.replace(b'"size": 1', b'"size": 2'))
    r = run(volla, fake_bin, "downloads.sh", "upload", part, DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 1 and "has no good signature" in r.stderr
    # By a key that is not the repository's
    f.write_bytes(good)
    f.with_name(f.name + ".sig").unlink()
    signing[1].sign(f)
    r = run(volla, fake_bin, "downloads.sh", "upload", part, DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 1 and "has no good signature" in r.stderr
    assert fake_bin.calls("rsync") == []


# --- downloads.sh upload ------------------------------------------------------------------------

OPTIONS = ["-rltz", "--mkpath", "--no-owner", "--no-group", "--chmod=D755,F644", "--partial-dir=.upload",
           "-e", "ssh -p 2222 -o BatchMode=yes"]
ONLY_OURS = ["--include=*.img.zst", "--include=*.img.zst.sha256", "--include=latest.json",
             "--include=latest.json.sig", "--exclude=*"]
NO_INDEX = ["--exclude=latest.json", "--exclude=latest.json.sig"]


def test_upload_images_first_latest_json_after_then_the_app(tmp_path, volla, fake_bin):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    app = tmp_path / "eu.pocketarch.Installer-x86_64.flatpak"
    app.write_bytes(b"bundle")
    assert run(volla, fake_bin, "downloads.sh", "image", image).returncode == 0
    assert run(volla, fake_bin, "downloads.sh", "app", app).returncode == 0
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www", DOWNLOAD_SSH_PORT="2222")
    assert r.returncode == 0, r.stderr
    d = downloads(volla)
    images = [f"{d}/images/", "u@h:/srv/www/images/"]
    assert fake_bin.calls("rsync") == [
        OPTIONS + NO_INDEX + ONLY_OURS + images,
        OPTIONS + ["--delay-updates"] + ONLY_OURS + images,
        OPTIONS + ["--delete-after"] + ONLY_OURS + images,
        OPTIONS + ["--delay-updates", f"{d}/downloads/", "u@h:/srv/www/downloads/"],
    ]


def server_image(tmp_path, version):
    (tmp_path / "server-latest.json").write_text(json.dumps(
        {"version": version, "url": f"https://dl.pocketarch.eu/images/plinius-arch-{version}.img.zst",
         "size": 1, "sha256": "0" * 64}))


def prepared(tmp_path, volla, fake_bin, version="2026.11.22"):
    image = make_image(good_tree(tmp_path / "t"), tmp_path / "plinius-arch-22112026.img")
    app = tmp_path / "eu.pocketarch.Installer-x86_64.flatpak"
    app.write_bytes(b"bundle")
    assert run(volla, fake_bin, "downloads.sh", "image", image, version).returncode == 0
    assert run(volla, fake_bin, "downloads.sh", "app", app).returncode == 0


def test_upload_reads_the_servers_latest_json_first(tmp_path, volla, fake_bin):
    prepared(tmp_path, volla, fake_bin)
    server_image(tmp_path, "2026.11.21")
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/my www", DOWNLOAD_SSH_PORT="2222")
    assert r.returncode == 0, r.stderr
    ssh = fake_bin.calls("ssh")
    assert len(ssh) == 1 and ssh[0][:5] == ["-p", "2222", "-o", "BatchMode=yes", "u@h"]
    # The path quoted for the remote shell, which reads the file only if it is there
    assert ssh[0][5] == 'f=/srv/my\\ www/images/latest.json; [ ! -e "$f" ] || cat "$f"'
    assert len(fake_bin.calls("rsync")) == 4


@pytest.mark.parametrize("there", ["2026.11.26", "2026.11.22-2", "2026.12.01"])
def test_a_newer_image_on_the_server_stops_the_upload(tmp_path, volla, fake_bin, there):
    prepared(tmp_path, volla, fake_bin)
    server_image(tmp_path, there)
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 1
    assert f"the server offers image {there}, newer than 2026.11.22" in r.stderr
    assert "tools/downloads.sh upload app" in r.stderr
    # Nothing at all was sent, the app neither
    assert fake_bin.calls("rsync") == []


@pytest.mark.parametrize("there", ["2026.11.22", "2026.11.21", "", "not json"])
def test_the_same_an_older_or_no_readable_image_on_the_server_is_replaced(tmp_path, volla, fake_bin, there):
    prepared(tmp_path, volla, fake_bin)
    if there == "not json":
        (tmp_path / "server-latest.json").write_text("<html>")
    elif there:
        server_image(tmp_path, there)
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 0, r.stderr
    assert len(fake_bin.calls("rsync")) == 4


def test_an_unreachable_server_stops_the_upload(tmp_path, volla, fake_bin):
    prepared(tmp_path, volla, fake_bin)
    (tmp_path / "ssh-code").write_text("255")
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 1
    assert "cannot read u@h:/srv/www/images/latest.json (ssh exit 255), nothing was uploaded" in r.stderr
    assert fake_bin.calls("rsync") == []


def test_upload_app_sends_only_the_app_and_asks_the_server_nothing(tmp_path, volla, fake_bin):
    prepared(tmp_path, volla, fake_bin)
    server_image(tmp_path, "2026.11.26")
    r = run(volla, fake_bin, "downloads.sh", "upload", "app", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 0, r.stderr
    calls = fake_bin.calls("rsync")
    assert len(calls) == 1 and calls[0][-1] == "u@h:/srv/www/downloads/"
    assert fake_bin.calls("ssh") == []


def test_upload_images_sends_only_the_images(tmp_path, volla, fake_bin):
    prepared(tmp_path, volla, fake_bin)
    r = run(volla, fake_bin, "downloads.sh", "upload", "images", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 0, r.stderr
    assert [c[-1] for c in fake_bin.calls("rsync")] == ["u@h:/srv/www/images/"] * 3


@pytest.mark.parametrize("part, prepare, msg", [
    ("images", False, "no image in"),
    ("app", False, "no app in"),
    ("both", True, "usage: tools/downloads.sh upload [images|app]"),
])
def test_upload_part_errors(tmp_path, volla, fake_bin, part, prepare, msg):
    if prepare:
        prepared(tmp_path, volla, fake_bin)
    r = run(volla, fake_bin, "downloads.sh", "upload", part, DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 1 and msg in r.stderr
    assert fake_bin.calls("rsync") == []


def test_upload_of_the_app_alone_leaves_images_alone(tmp_path, volla, fake_bin):
    app = tmp_path / "eu.pocketarch.Installer-x86_64.flatpak"
    app.write_bytes(b"bundle")
    assert run(volla, fake_bin, "downloads.sh", "app", app).returncode == 0
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 0
    calls = fake_bin.calls("rsync")
    assert len(calls) == 1 and calls[0][-1] == "u@h:/srv/www/downloads/"
    assert calls[0][7] == "ssh -p 22 -o BatchMode=yes"


def both_prepared(tmp_path, volla, fake_bin):
    add_ultra(volla)
    plinius = make_image(good_tree(tmp_path / "p"), tmp_path / "plinius-arch-24122026.img")
    ultra = make_image(ultra_tree(tmp_path / "u"), tmp_path / "pocketarch-ctwo-24122026.img")
    for image in (plinius, ultra):
        assert run(volla, fake_bin, "downloads.sh", "image", image, "2026.12.24").returncode == 0


def test_upload_goes_through_each_phones_folder_after_checking_all_of_them(tmp_path, volla, fake_bin):
    both_prepared(tmp_path, volla, fake_bin)
    r = run(volla, fake_bin, "downloads.sh", "upload", "images", DOWNLOAD_TARGET="u@h:/srv/www",
            DOWNLOAD_SSH_PORT="2222")
    assert r.returncode == 0, r.stderr
    assert [c[5] for c in fake_bin.calls("ssh")] == [
        'f=/srv/www/images/latest.json; [ ! -e "$f" ] || cat "$f"',
        'f=/srv/www/images/ctwo/latest.json; [ ! -e "$f" ] || cat "$f"']
    d = downloads(volla)
    plinius = [f"{d}/images/", "u@h:/srv/www/images/"]
    ultra = [f"{d}/images/ctwo/", "u@h:/srv/www/images/ctwo/"]
    # The excludes keep each run out of the other phone's folder, its --delete as well
    assert fake_bin.calls("rsync") == [
        OPTIONS + NO_INDEX + ONLY_OURS + plinius,
        OPTIONS + ["--delay-updates"] + ONLY_OURS + plinius,
        OPTIONS + ["--delete-after"] + ONLY_OURS + plinius,
        OPTIONS + NO_INDEX + ONLY_OURS + ultra,
        OPTIONS + ["--delay-updates"] + ONLY_OURS + ultra,
        OPTIONS + ["--delete-after"] + ONLY_OURS + ultra,
    ]


def test_an_image_of_one_phone_alone_is_uploaded_alone(tmp_path, volla, fake_bin):
    add_ultra(volla)
    ultra = make_image(ultra_tree(tmp_path / "u"), tmp_path / "pocketarch-ctwo-24122026.img")
    assert run(volla, fake_bin, "downloads.sh", "image", ultra, "2026.12.24").returncode == 0
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 0, r.stderr
    assert {c[-1] for c in fake_bin.calls("rsync")} == {"u@h:/srv/www/images/ctwo/"}
    assert len(fake_bin.calls("ssh")) == 1


def test_a_newer_image_of_one_phone_on_the_server_stops_every_upload(tmp_path, volla, fake_bin):
    both_prepared(tmp_path, volla, fake_bin)
    # The stub answers every latest.json alike: newer than both
    server_image(tmp_path, "2026.12.25")
    r = run(volla, fake_bin, "downloads.sh", "upload", DOWNLOAD_TARGET="u@h:/srv/www")
    assert r.returncode == 1 and "the server offers image 2026.12.25, newer than 2026.12.24" in r.stderr
    assert fake_bin.calls("rsync") == []
