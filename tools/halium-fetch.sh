#!/bin/bash
# Fetches the Android system of the container for a phone without an Ubuntu Touch build of its
# own (devices/DEVICE names its Halium generation, halium/N.conf the image): downloads the
# archive, checks its SHA-256, takes android-rootfs.img out of it and checks that one too. Then
# Halium's start ramdisk for init_boot, checked the same way.
#
#   build/halium/<N>/android-rootfs.img, initrd.img
#
# A file that differs from the pin stops the run; a fresh download that differs is removed, a
# partial one is resumed. The archive stays in build/downloads unless KEEP_ARCHIVE=0.
#
# Usage: [DEVICE=ctwo] tools/halium-fetch.sh [OUTPUT_DIR]
#   OUTPUT_DIR  default: build/halium/<N>
set -euo pipefail
. "$(dirname "$0")/lib.sh"
load_device

[[ -n ${HALIUM_IMAGE_URL:-} ]] ||
	die "halium/$DEVICE_HALIUM.conf names no Android image ($DEVICE_NAME takes its own from an Ubuntu Touch build, tools/ut-fetch.sh)"
[[ ${HALIUM_IMAGE_SHA256:-} =~ ^[0-9a-f]{64}$ && ${HALIUM_ROOTFS_SHA256:-} =~ ^[0-9a-f]{64}$ &&
	-n ${HALIUM_INITRD_URL:-} && ${HALIUM_INITRD_SHA256:-} =~ ^[0-9a-f]{64}$ ]] ||
	die "halium/$DEVICE_HALIUM.conf: HALIUM_IMAGE_SHA256, HALIUM_ROOTFS_SHA256 and HALIUM_INITRD_SHA256 must be SHA-256 sums, with HALIUM_INITRD_URL"
for tool in curl tar xz sha256sum; do
	command -v "$tool" >/dev/null || die "$tool missing"
done

out=${1:-$BUILD/halium/$DEVICE_HALIUM}
archive=$DOWNLOADS/halium-$DEVICE_HALIUM-${HALIUM_IMAGE_SHA256:0:12}.tar.xz
rootfs=$out/android-rootfs.img
initrd=$out/initrd.img

# sha FILE: its SHA-256
sha() {
	local s
	s=$(sha256sum < "$1")
	echo "${s%% *}"
}

# fetch_initrd: Halium's start ramdisk into $initrd, checked
fetch_initrd() {
	if [[ -s $initrd ]]; then
		[[ $(sha "$initrd") == "$HALIUM_INITRD_SHA256" ]] ||
			die "${initrd#"$VOLLA_DIR"/} is not the pinned start ramdisk (SHA-256 differs from halium/$DEVICE_HALIUM.conf); remove it to fetch it again"
		msg "Already there and as pinned: ${initrd#"$VOLLA_DIR"/}"
		return
	fi
	msg "Downloading Halium's start ramdisk"
	curl -fL --retry 3 -o "$initrd.part" "$HALIUM_INITRD_URL" || die "download failed: $HALIUM_INITRD_URL"
	if [[ $(sha "$initrd.part") != "$HALIUM_INITRD_SHA256" ]]; then
		rm -f "$initrd.part"
		die "the start ramdisk is not the pinned one (SHA-256 differs from halium/$DEVICE_HALIUM.conf)"
	fi
	mv "$initrd.part" "$initrd"
	msg "Start ramdisk: ${initrd#"$VOLLA_DIR"/}"
}

mkdir -p "$DOWNLOADS" "$out"
if [[ -s $rootfs ]]; then
	[[ $(sha "$rootfs") == "$HALIUM_ROOTFS_SHA256" ]] ||
		die "${rootfs#"$VOLLA_DIR"/} is not the pinned Android system (SHA-256 differs from halium/$DEVICE_HALIUM.conf); remove it to fetch it again"
	msg "Already there and as pinned: ${rootfs#"$VOLLA_DIR"/}"
	fetch_initrd
	exit 0
fi

if [[ -s $archive && $(sha "$archive") == "$HALIUM_IMAGE_SHA256" ]]; then
	msg "Archive already there and as pinned: ${archive#"$VOLLA_DIR"/}"
else
	msg "Downloading the Android $HALIUM_ANDROID system for Halium $DEVICE_HALIUM"
	curl -fL --retry 3 -C - -o "$archive.part" "$HALIUM_IMAGE_URL" || die "download failed: $HALIUM_IMAGE_URL"
	if [[ $(sha "$archive.part") != "$HALIUM_IMAGE_SHA256" ]]; then
		rm -f "$archive.part"
		die "the download is not the pinned archive (SHA-256 differs from halium/$DEVICE_HALIUM.conf)"
	fi
	mv "$archive.part" "$archive"
fi

tar -xJOf "$archive" system/var/lib/lxc/android/android-rootfs.img > "$rootfs.part" ||
	die "no system/var/lib/lxc/android/android-rootfs.img in ${archive#"$VOLLA_DIR"/}"
if [[ $(sha "$rootfs.part") != "$HALIUM_ROOTFS_SHA256" ]]; then
	rm -f "$rootfs.part"
	die "android-rootfs.img in the archive is not the pinned one (SHA-256 differs from halium/$DEVICE_HALIUM.conf)"
fi
mv "$rootfs.part" "$rootfs"
[[ ${KEEP_ARCHIVE:-1} == 1 ]] || rm -f "$archive"
msg "Android $HALIUM_ANDROID system: ${rootfs#"$VOLLA_DIR"/}"
fetch_initrd
