#!/bin/bash
# Adds full-disk encryption to the boot files of the phone (doc/encryption.md).
#
# The bootloader loads vendor_boot's ramdisks and then init_boot's. vendor_boot has a second,
# "recovery" ramdisk with nothing but ramdisk-recovery.img, of no use here. So:
#  - vendor_boot: the programs (/plinius) with their libraries go in the same table entry as the
#    platform ramdisk, in front of it as zstd (boot-image says why); the recovery one is dropped.
#    As a ramdisk of its own in place of the recovery one they were missing on 08.11.
#    (cryptsetup: not found), although the bootloader
#    handed the kernel all of it (initrd size in the device tree), also after the entry's type
#    was set to platform: the card's single file with the same bytes in a row works.
#  - init_boot: the original ramdisk stays byte for byte; small archives behind it replace
#    scripts/halium by a copy with the call of the unlock script, and add that script.
#    On a plain data partition without a request the result starts like the original.
# The parts are those of the package pocketarch-crypt-ramdisk (programs.zst, init.lz4), put together
# by boot-image of pocketarch-crypt the same way the phone does it after an update (halium-rebuild).
# Without that package in PKGS they are made here from the packages (its make-parts).
# A phone without a UT build (devices/DEVICE/firmware.sha256, boot files from
# tools/firmware-boot-files.sh) has its maker's vendor_boot with the platform ramdisk as its one
# entry, and Halium's start ramdisk in init_boot; the programs go in front of that entry the same
# way. What else the prompt needs on such a phone (its touch driver, say) its device package names
# in usr/lib/pocketarch-crypt/device (files, prepare), as halium-rebuild takes it on the phone; here
# those files come from the firmware's partition images, pinned in firmware.sha256. The vbmeta block
# of vendor_boot's AVB footer moves behind the larger image, as for boot.img (plinius-kernel-avb).
#
# Usage: tools/crypt-ramdisk.sh <dir from tools/boot-files.sh or tools/firmware-boot-files.sh> <output dir>
#   PKGS   directory with our aarch64 packages (default: the local repo)
#   CACHE  pacman cache with the Arch packages (default: build/cache/pacman), without the package
#   UNLOCK_SCRIPT  a file to run instead of pocketarch-crypt's halium-unlock, for tests on the device
#                  (always makes the parts here)
#   VENDOR_IMG  vendor.img of the UT build, for the firmware of the vibration motor (default: the
#               newest build/ut/*/android/vendor.img; needs dump.erofs from erofs-utils); on a
#               phone without a UT build the firmware's vendor_a.img, for the device files
#   VENDOR_DLKM_IMG  on a phone without a UT build the firmware's vendor_dlkm_a.img, for the device
#               files (both pinned in firmware.sha256; default: next to the boot files)
#   HAPTIC_FW  that firmware file itself instead (haptic_ram.bin), e.g. copied from the phone
#
# Output: vendor_boot.img, init_boot.img for the phone's own storage, initrd.cpio.gz for a boot entry
# on the memory card (only with a UT build: a phone without one has no boot menu on a card),
# parts/ with the parts used (the image keeps them as the confirmed ones).
# Nothing is written to a device.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
load_device

src=${1:?usage: tools/crypt-ramdisk.sh <boot files dir> <output dir>}
out=${2:?usage: tools/crypt-ramdisk.sh <boot files dir> <output dir>}
PKGS=${PKGS:-$VOLLA_DIR/build/repo/plinius/aarch64}
CACHE=${CACHE:-$VOLLA_DIR/build/cache/pacman}
crypt_src=$VOLLA_DIR/pkgbuilds/pocketarch-crypt

for f in vendor_boot.img init_boot.img; do
	[[ -f $src/$f ]] || die "$src/$f missing"
done
for cmd in bsdtar cpio lz4 zstd readelf python3; do
	command -v "$cmd" >/dev/null || die "$cmd missing"
done
python3 -I -c 'import PIL' 2>/dev/null || die "Pillow (python-pillow) missing"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
boot_image=$crypt_src/boot-image
mkdir -p "$out/parts"

# newest_pkg DIR NAME: the newest package NAME in DIR (empty if none)
newest_pkg() {
	find "$1" -maxdepth 1 \( -name "$2-[0-9]*-aarch64.pkg.tar.*" -o -name "$2-[0-9]*-any.pkg.tar.*" \) \
		! -name '*.sig' | sort -V | tail -n 1
}

# A phone without a UT build starts from its own firmware's boot images
firmware=0
[[ -f $DEVICE_DIR/firmware.sha256 ]] && firmware=1
# The device package's files for the ramdisk (usr/lib/pocketarch-crypt/device) into $tmp/device: the
# package among devices/DEVICE/packages that has them; false if none has
device_files() {
	local name f
	while read -r name _; do
		[[ -n $name && $name != \#* ]] || continue
		f=$(newest_pkg "$PKGS" "$name")
		[[ -n $f ]] || continue
		bsdtar -tf "$f" | grep -qx 'usr/lib/pocketarch-crypt/device/files' || continue
		mkdir -p "$tmp/device-pkg"
		bsdtar -xf "$f" -C "$tmp/device-pkg" usr/lib/pocketarch-crypt/device
		mv "$tmp/device-pkg/usr/lib/pocketarch-crypt/device" "$tmp/device"
		msg "Device files from ${f##*/}"
		return 0
	done < "$DEVICE_DIR/packages"
	return 1
}
device=0
device_files && device=1
# pinned FILE NAME: FILE is the one firmware.sha256 pins as NAME
pinned() {
	local want have
	want=$(awk -v n="$2" '$1 !~ /^#/ && $2 == n { print $1 }' "$DEVICE_DIR/firmware.sha256")
	have=$(sha256sum < "$1")
	[[ $want =~ ^[0-9a-f]{64}$ && ${have%% *} == "$want" ]] ||
		die "$1 is not the $2 pinned in devices/$DEVICE/firmware.sha256 (SHA-256 differs)"
}
if ((device)); then
	command -v dump.erofs >/dev/null || die "dump.erofs missing (package erofs-utils)"
	VENDOR_IMG=${VENDOR_IMG:-$src/vendor_a.img}
	VENDOR_DLKM_IMG=${VENDOR_DLKM_IMG:-$src/vendor_dlkm_a.img}
	if ((firmware)); then
		[[ -f $VENDOR_IMG && -f $VENDOR_DLKM_IMG ]] ||
			die "the firmware's vendor_a.img and vendor_dlkm_a.img are needed (VENDOR_IMG, VENDOR_DLKM_IMG; from its super image: simg2img, lpunpack)"
		pinned "$VENDOR_IMG" vendor_a.img
		pinned "$VENDOR_DLKM_IMG" vendor_dlkm_a.img
	fi
elif ((firmware)); then
	die "$DEVICE_NAME starts from its own firmware, but no package of devices/$DEVICE/packages in $PKGS names the files the password prompt needs (usr/lib/pocketarch-crypt/device)"
elif [[ -z ${HAPTIC_FW:-} ]]; then
	VENDOR_IMG=${VENDOR_IMG:-$(ls -1 "$VOLLA_DIR"/build/ut/*/android/vendor.img 2>/dev/null | sort | tail -n 1)}
	[[ -f $VENDOR_IMG ]] || die "no vendor.img (VENDOR_IMG) for the firmware of the vibration motor"
	command -v dump.erofs >/dev/null || die "dump.erofs missing (package erofs-utils), or set HAPTIC_FW"
fi

ramdisk_pkg=$(newest_pkg "$PKGS" pocketarch-crypt-ramdisk)
if [[ -n $ramdisk_pkg && -z ${UNLOCK_SCRIPT:-} ]]; then
	msg "Parts from ${ramdisk_pkg##*/}"
	bsdtar -xf "$ramdisk_pkg" -C "$tmp" usr/lib/plinius-crypt/ramdisk
	cp "$tmp"/usr/lib/plinius-crypt/ramdisk/* "$out/parts/"
else
	msg "Making the parts from the packages"
	sysroot=$tmp/sysroot
	mkdir -p "$sysroot"
	# extract_pkg DIR NAME: unpacks the newest package NAME from DIR into the sysroot
	extract_pkg() {
		local f
		f=$(newest_pkg "$1" "$2")
		[[ -n $f ]] || die "no package $2 in $1"
		bsdtar -xf "$f" -C "$sysroot" --exclude '.*'
	}
	for p in buffybox pocketarch-progress pocketarch-crypt pocketarch-security pocketarch-base; do
		extract_pkg "$PKGS" "$p"
	done
	# Whatever make-parts reports as missing belongs in this list (and in the makedepends of
	# pocketarch-crypt-ramdisk)
	for p in cryptsetup e2fsprogs glibc libgcc openssl device-mapper json-c popt util-linux util-linux-libs zlib \
		brotli zstd libinih libinput systemd-libs libxkbcommon libdrm libevdev mtdev libcap xz lz4 \
		libgudev glib2 pcre2 libffi libwacom lua xkeyboard-config; do
		extract_pkg "$CACHE" "$p"
	done
	UNLOCK_SCRIPT=${UNLOCK_SCRIPT:-$crypt_src/halium-unlock} \
		"$PKGBUILDS/pocketarch-crypt-ramdisk/make-parts" "$sysroot" "$out/parts"
fi

# What comes from the phone where it puts the ramdisk together itself: the firmware of the vibration
# motor and the call of the unlock script in UT's scripts/halium
# pack DIR FILE: as halium-rebuild packs its archives
pack() {
	"$boot_image" cpio "$1" "$tmp/pack.cpio"
	lz4 -q -12 -l -c "$tmp/pack.cpio" > "$2"
}
if ((device)); then
	# What the device package names (SOURCE TARGET, SOURCE as the phone's system sees it:
	# /android/PARTITION/... or /vendor/...), from the partition images, and its steps before the
	# prompt as /pocketarch/device: what halium-rebuild puts together on the phone (device_archive)
	mkdir -p "$tmp/fw"
	[[ ! -f $tmp/device/prepare ]] || install -D -m644 "$tmp/device/prepare" "$tmp/fw/pocketarch/device"
	while read -r from to _; do
		[[ -n $from && $from != \#* ]] || continue
		[[ $from == /* && $from != *..* && -n $to && $to != /* && $to != *..* ]] ||
			die "device files: not a file of the system and a path in the ramdisk: $from $to"
		rel=${from#/android}
		case ${rel#/} in
			vendor/*) img=$VENDOR_IMG ;;
			vendor_dlkm/*) img=$VENDOR_DLKM_IMG ;;
			*) die "device files: $from is on no partition image known here (vendor, vendor_dlkm)" ;;
		esac
		rel=${rel#/}
		mkdir -p "$(dirname "$tmp/fw/$to")"
		# dump.erofs ends with 0 for a path it does not find, with nothing on stdout
		dump.erofs --cat --path="/${rel#*/}" "$img" > "$tmp/fw/$to" || die "$from could not be read from ${img##*/}"
		[[ -s $tmp/fw/$to ]] || die "$from is not in ${img##*/}, or empty"
		chmod 644 "$tmp/fw/$to"
	done < "$tmp/device/files"
else
	# The vibration motor (Awinic aw86927) plays nothing without its waveform RAM: "ram init failed,
	# not allow to play!" on every key press. The driver loads haptic_ram.bin from
	# firmware_class.path=/vendor/firmware, which the ramdisk does not have; /lib/firmware is among
	# the paths the kernel tries after it.
	mkdir -p "$tmp/fw/lib/firmware"
	if [[ -n ${HAPTIC_FW:-} ]]; then
		install -m644 "$HAPTIC_FW" "$tmp/fw/lib/firmware/haptic_ram.bin"
	else
		dump.erofs --cat --path=/firmware/haptic_ram.bin "$VENDOR_IMG" > "$tmp/fw/lib/firmware/haptic_ram.bin"
	fi
	[[ -s $tmp/fw/lib/firmware/haptic_ram.bin ]] || die "haptic_ram.bin is empty"
fi
pack "$tmp/fw" "$tmp/fw.lz4"
"$boot_image" halium-script "$src/init_boot.img" "$tmp/halium"
pack "$tmp/halium" "$tmp/halium.lz4"

msg "Putting the boot images together"
vsize=$("$boot_image" build-vendor "$src/vendor_boot.img" "$out/vendor_boot.img" "$out/parts/programs.zst" "$tmp/fw.lz4")
isize=$("$boot_image" build-init "$src/init_boot.img" "$out/init_boot.img" "$tmp/halium.lz4" "$out/parts/init.lz4")
if ((firmware)); then
	# The firmware's vendor_boot has an AVB footer whose vbmeta block lies right behind its image:
	# it moves behind the larger one, its hash descriptor gets the new size and digest, as
	# plinius-kernel-avb does for boot.img (the whole partition's content then)
	python3 -I "$PKGBUILDS/plinius-kernel/plinius-kernel-avb" "$out/vendor_boot.img" "$src/vendor_boot.img" \
		"$tmp/vendor_boot.img" || die "the prompt's vendor_boot does not fit into the firmware's"
	mv "$tmp/vendor_boot.img" "$out/vendor_boot.img"
	printf 'programs %d bytes, vendor_boot ramdisk %d bytes, init_boot ramdisk %d bytes\n' \
		"$(stat -c %s "$out/parts/programs.zst")" "$vsize" "$isize" >&2
	chmod 644 "$out"/*.img "$out"/parts/*
	msg "Files in $out"
	exit 0
fi
# For a boot entry on the card, in the order the bootloader uses
"$boot_image" ramdisk "$out/vendor_boot.img" "$out/initrd.cpio.gz"
"$boot_image" init-ramdisk "$out/init_boot.img" "$tmp/init-ramdisk"
cat "$tmp/init-ramdisk" >> "$out/initrd.cpio.gz"
total=$(stat -c %s "$out/initrd.cpio.gz")
printf 'programs %d bytes, init_boot ramdisk %d bytes, whole ramdisk %d bytes\n' \
	"$(stat -c %s "$out/parts/programs.zst")" "$isize" "$total" >&2
((total == vsize + isize)) || die "the card's ramdisk ($total) is not vendor_boot's and init_boot's ($vsize + $isize)"
# The card's ramdisk as one zstd archive, some 5 MB smaller (card-initrd.py says why)
python3 -I "$VOLLA_DIR/tools/card-initrd.py" "$out/initrd.cpio.gz" "$tmp/card-initrd"
mv "$tmp/card-initrd" "$out/initrd.cpio.gz"
total=$(stat -c %s "$out/initrd.cpio.gz")
# The largest ramdisk lk loads with plinius-kernel's 6.1.192 (09.11.2026: 22,090,524 bytes failed
# with "data fault ... FAR 0x68400000", 22,018,783 started); UT's 6.1.145 took more (25,397,680 on
# 07.11.). lk puts the bootconfig (some 640 bytes) behind it in the same room, so 1 kB stays free;
# halium-rebuild on the phone keeps to the same limit (MAX_RAMDISK, BOOTCONFIG_ROOM).
((total + 1024 <= 22020096)) || die "the whole ramdisk ($total bytes) leaves less than 1024 of 22,020,096 bytes for the bootconfig"
chmod 644 "$out"/*.img "$out"/initrd.cpio.gz "$out"/parts/*
msg "Files in $out"
