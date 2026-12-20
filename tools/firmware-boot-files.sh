#!/bin/bash
# Makes the boot images of a phone that starts from its own firmware's boot images and Halium's
# start ramdisk, without an Ubuntu Touch build (devices/DEVICE/firmware.sha256 instead of
# ut-build.sha256; tools/boot-files.sh does this for a UT build):
# - boot.img: the firmware's, as it is. image/mkimage.sh puts the kernel of the image into it,
#   keeping its AVB footer (plinius-kernel-avb).
# - vendor_boot.img: the firmware's, as it is: the vendor's first stage modules, the DTB, the
#   kernel command line and the bootconfig stay the vendor's. Its platform ramdisk (the first
#   entry) is what a normal start gets: the Ultra's vendor_boot has only that one, the Edge 50
#   Neo's has a recovery ramdisk as a second entry, which only a recovery start takes.
# - init_boot.img: the firmware's header with Halium's start ramdisk (tools/halium-fetch.sh)
#   instead of Android's first stage init, as long as the firmware's image, without signature.
#   Repacked from gzip to lz4 legacy, as UT does for the Plinius: the bootloader puts it right
#   behind the vendor ramdisk, and the kernel's lz4 legacy reader takes everything behind one as
#   more lz4 (it skips the magic of a next lz4 archive, but stops at gzip with an error, and the
#   start ramdisk would be lost).
#   Behind it a second lz4 archive whose lib/modules/modules.load takes the place of the one in
#   vendor_boot: its recovery list, which is the first stage list with the USB modules added.
#   Halium's ramdisk loads exactly that list, so the first start already has SSH over USB, also
#   when the Android container does not come up. A phone whose first stage list has its USB
#   modules already says DEVICE_FIRST_STAGE=vendor in device.conf: then the vendor's list stays
#   (the Edge 50 Neo, whose recovery list leaves first stage modules out).
#
# Usage: tools/firmware-boot-files.sh <dir with boot.img, vendor_boot.img, init_boot.img> <output dir> [INITRD]
#   INITRD  Halium's start ramdisk, default build/halium/<N>/initrd.img
#
# The three images must be those pinned in devices/DEVICE/firmware.sha256 and INITRD the one pinned
# in halium/N.conf, all checked before anything is unpacked.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
load_device

usage="usage: tools/firmware-boot-files.sh <dir with boot images> <output dir> [INITRD]"
src=${1:?$usage}
out=${2:?$usage}
initrd=${3:-$BUILD/halium/$DEVICE_HALIUM/initrd.img}
pins=$DEVICE_DIR/firmware.sha256
[[ -f $pins ]] ||
	die "devices/$DEVICE has no firmware.sha256 ($DEVICE_NAME starts from a UT build, tools/boot-files.sh)"
[[ ${HALIUM_INITRD_SHA256:-} =~ ^[0-9a-f]{64}$ ]] || die "halium/$DEVICE_HALIUM.conf pins no start ramdisk"
for tool in bsdtar gzip lz4; do
	command -v "$tool" >/dev/null || die "$tool missing"
done
boot_image=$PKGBUILDS/pocketarch-crypt/boot-image

# sha FILE: its SHA-256
sha() {
	local s
	s=$(sha256sum < "$1")
	echo "${s%% *}"
}

for img in boot vendor_boot init_boot; do
	[[ -f $src/$img.img ]] || die "$src/$img.img missing"
	want=$(awk -v n="$img.img" '$1 !~ /^#/ && $2 == n { print $1 }' "$pins")
	[[ $want =~ ^[0-9a-f]{64}$ && $(sha "$src/$img.img") == "$want" ]] ||
		die "$src/$img.img is not the one of the firmware pinned in devices/$DEVICE/firmware.sha256 (SHA-256 differs)"
done
[[ -f $initrd ]] || die "$initrd missing (tools/halium-fetch.sh)"
[[ $(sha "$initrd") == "$HALIUM_INITRD_SHA256" ]] ||
	die "$initrd is not the start ramdisk pinned in halium/$DEVICE_HALIUM.conf (SHA-256 differs)"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
python3 -I "$boot_image" platform "$src/vendor_boot.img" "$tmp/vendor-ramdisk"
mkdir -p "$tmp/modules/lib/modules"
bsdtar -xOf "$tmp/vendor-ramdisk" lib/modules/modules.load > "$tmp/first" ||
	die "vendor_boot.img has no lib/modules/modules.load"
# Unpacked first, so that a ramdisk that does not unpack stops here and not on the phone
gzip -dc "$initrd" > "$tmp/initrd.cpio" || die "$initrd does not unpack (gzip)"
lz4 -l -9 -q < "$tmp/initrd.cpio" > "$tmp/ramdisk"
first_stage=${DEVICE_FIRST_STAGE:-recovery}
[[ $first_stage == recovery || $first_stage == vendor ]] ||
	die "devices/$DEVICE/device.conf: DEVICE_FIRST_STAGE is recovery or vendor, not $first_stage"
if [[ $first_stage == vendor ]]; then
	msg "The first stage loads the vendor's modules.load (DEVICE_FIRST_STAGE=vendor)"
elif bsdtar -xOf "$tmp/vendor-ramdisk" lib/modules/modules.load.recovery > "$tmp/modules/lib/modules/modules.load" &&
	[[ -s $tmp/modules/lib/modules/modules.load ]]; then
	# Only more modules, none left out: the first stage must come up as the vendor made it
	missing=$(grep -vxF -f "$tmp/modules/lib/modules/modules.load" "$tmp/first" || true)
	[[ -z $missing ]] || die "the recovery list of vendor_boot.img leaves out first stage modules: $(echo $missing)"
	python3 -I "$boot_image" cpio "$tmp/modules" "$tmp/modules.cpio"
	lz4 -l -9 -q < "$tmp/modules.cpio" >> "$tmp/ramdisk"
	msg "First stage with the recovery list: $(grep -c . "$tmp/first") → $(grep -c . "$tmp/modules/lib/modules/modules.load") modules"
else
	msg "vendor_boot.img has no recovery list, the first stage loads the vendor's modules.load"
fi

mkdir -p "$out"
python3 -I "$boot_image" set-init-ramdisk "$src/init_boot.img" "$tmp/ramdisk" "$out/init_boot.img" >/dev/null ||
	die "Halium's start ramdisk does not fit into init_boot.img"
install -m644 "$src/boot.img" "$src/vendor_boot.img" "$out/"
chmod 644 "$out/init_boot.img"
msg "Boot files in $out"
