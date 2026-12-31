#!/bin/bash
# Builds the ext4 image of the system, which PocketArch Installer writes as rootfs.img (doc/image.md).
# With -a it carries everything a start needs, kernel and ramdisk included: no other system has to
# be on the card (doc/image.md).
# DEVICE=<a directory in devices/> selects the phone (default: ansuz, the Plinius).
#
# Usage: image/mkimage.sh [-a android-rootfs.img] [-f firmware-dir] [-V] [-k ssh-pubkey] [-P] [-r repo-url] [-s size] [-o output.img]
#   -a  Android image from the UT installation (/var/lib/lxc/android/android-rootfs.img), as
#       tools/ut-fetch.sh lays it out. Each UT file used must be the one pinned in
#       devices/DEVICE/ut-build.sha256, checked before anything is unpacked or installed.
#       vendor.img, vendor_dlkm.img and system_dlkm.img next to it are taken along: UT keeps
#       them there, and without them mount-android-partitions would use the partitions of the
#       internal storage (Volla OS). Without -a the system still boots up to SSH, just without
#       the Android container. boot.img, vendor_boot.img and init_boot.img one directory above
#       go to /usr/share/plinius-boot (tools/boot-files.sh), from where PocketArch Installer takes them:
#       zImage and initrd.cpio.gz for a boot entry, the images for the phone's own storage. The
#       kernel in zImage and boot.img is plinius-kernel's, not UT's 6.1.145 (it lacks Landlock
#       and what the AppArmor profiles need): its boot.img inside UT's partition content with the
#       AVB data moved behind it (plinius-kernel-avb). The fallback is the older plinius-kernel
#       pinned in devices/DEVICE/fallback-kernel.sha256, taken from the local repo and kept in
#       /var/lib/plinius-kernel; the first start gives it its boot image and boot menu entry.
#       Without that file the image has no fallback kernel. The
#       ramdisks there carry the password prompt of the optional encryption
#       (tools/crypt-ramdisk.sh; plain data partitions start as before). Its vibration needs the
#       motor's firmware from vendor.img: dump.erofs (erofs-utils), or HAPTIC_FW=haptic_ram.bin.
#       /usr/share/plinius-boot/vendor.sha256 names vendor.img and vendor_dlkm.img as pinned ("sha256
#       size name").
#   -f  for a phone without a UT build (devices/DEVICE/firmware.sha256 instead of ut-build.sha256):
#       the directory with the firmware's boot.img, vendor_boot.img and init_boot.img. -a then
#       names the Android system of Halium's generic build, android-rootfs.img as
#       tools/halium-fetch.sh lays it out (pinned in halium/N.conf), with Halium's start ramdisk
#       initrd.img next to it. tools/firmware-boot-files.sh makes the boot images, the kernel of
#       the phone's own kernel package goes into boot.img as above. vendor, vendor_dlkm and the
#       rest stay on the phone's partitions; there is no boot entry (no zImage, no
#       initrd.cpio.gz). The ramdisks carry the password prompt as above (tools/crypt-ramdisk.sh),
#       with the files the phone's device package names for it (its touch driver, say) from the
#       firmware's vendor_a.img and vendor_dlkm_a.img of slot a (from its super image: simg2img,
#       lpunpack), pinned in firmware.sha256: in the -f directory, or VENDOR_IMG and
#       VENDOR_DLKM_IMG. The firmware's own vendor_boot and init_boot stay in
#       /usr/share/pocketarch-crypt/base, the base the phone puts the prompt's ramdisk together on.
#       A phone whose port is still planned (DEVICE_STATUS) gets an image only with PLANNED=1:
#       a test image for its first start.
#   -V  vendor.img and vendor_dlkm.img stay out of the image (an image for download: they are Volla's
#       and MediaTek's to pass on). PocketArch Installer copies them from Volla OS on the phone, from super,
#       and says so if they differ from vendor.sha256; without a copy mount-android-partitions takes
#       them from super as the phone starts. The image keeps room for them.
#   -k  public Ed25519 SSH key for root, e.g. ~/.ssh/id_ed25519.pub for a phone of your own (sshd
#       takes neither RSA nor ECDSA). Without -k root has no key in the image: an image for others
#       must not carry the builder's root access (attack review 2026-11-12, supply chain L10). sshd
#       takes keys only, so without -k nobody logs in over SSH until a key is added on the phone
#       (~/.ssh/authorized_keys of the user).
#   -u  name of the user (default: user): lower-case letters and digits, a letter first, at most 32,
#       as the greeter allows it. Without -P the phone asks for a name at its first start anyway
#       and renames the account then.
#   -P  ask for the PIN of the user (Phosh unlocks with it): 4 to 12 digits, as the
#       greeter takes it. It is hashed with yescrypt like every password on the phone and reaches
#       the image through a file only the builder can read, never on a command line. Without -P
#       the password stays locked and the greeter asks for it, and for the username, at the first
#       start.
#   -r  server of our own repo [pocketarch] for updates of our packages (doc/packaging.md,
#       "Channels"; tools/publish.sh), e.g. http://10.15.19.100:45461/aarch64 for the build host on
#       the USB network. The image trusts only packages signed with the key from pocketarch-keyring
#       (tools/keygen.sh). Without -r our packages on the device get no updates, not even a new
#       approval (pocketarch-freigabe).
#   -s  image size (default: 8G; grown to the partition after writing)
#   -o  output file (default: build/ and DEVICE_IMAGE of the device); only the builder can read it (0600), it
#       holds /etc/shadow
set -euo pipefail
# What the build writes itself (/etc/hostname, /.writable_image, directories pacman finds already
# there such as /var/lib/pacman) takes its mode from the umask: a builder's 002 would leave them
# group-writable on the phone, and pacman then warns at every update that /etc differs
umask 022
. "$(dirname "$0")/../tools/lib.sh"
load_device
if [[ $DEVICE_STATUS != supported ]]; then
	[[ ${PLANNED:-0} == 1 ]] ||
		die "$DEVICE_NAME ($DEVICE) is $DEVICE_STATUS, there is no image for it yet (PLANNED=1: a test image for its first start)"
	msg "Note: $DEVICE_NAME is $DEVICE_STATUS, this is a test image for its first start"
fi
[[ -f $DEVICE_DIR/packages ]] || die "devices/$DEVICE/packages missing"
# A phone without a UT build starts from its own firmware's boot images (-f)
firmware=0
[[ -f $DEVICE_DIR/firmware.sha256 ]] && firmware=1

# check_ut_files ANDROID_IMG: dies unless every UT file -a takes is the one pinned in
# devices/DEVICE/ut-build.sha256: the Android images next to ANDROID_IMG that are there and the three boot
# images one directory above (tools/boot-files.sh checks those again)
check_ut_files() {
	local dir=${1%/*} name f want got
	for name in android/android-rootfs.img android/vendor.img android/vendor_dlkm.img \
		android/system_dlkm.img boot.img vendor_boot.img init_boot.img; do
		case $name in
			android/android-rootfs.img) f=$1 ;;
			android/*) f=$dir/${name#android/}; [[ -f $f ]] || continue ;;
			*) f=${dir%/*}/$name; [[ -f $f ]] || die "$f missing (-a takes the boot images from there)" ;;
		esac
		want=$(awk -v n="$name" '$1 !~ /^#/ && $2 == n { print $1 }' "$DEVICE_DIR/ut-build.sha256")
		got=$(sha256sum < "$f")
		[[ $want =~ ^[0-9a-f]{64}$ && ${got%% *} == "$want" ]] ||
			die "$f is not $name of the UT build pinned in devices/$DEVICE/ut-build.sha256 (SHA-256 differs)"
	done
	msg "UT files as pinned in devices/$DEVICE/ut-build.sha256"
}

# check_halium_files ANDROID_IMG: dies unless ANDROID_IMG is the Android system pinned in
# halium/N.conf (tools/firmware-boot-files.sh checks the start ramdisk next to it and the
# firmware's boot images)
check_halium_files() {
	local got
	[[ ${HALIUM_ROOTFS_SHA256:-} =~ ^[0-9a-f]{64}$ ]] || die "halium/$DEVICE_HALIUM.conf pins no Android system"
	got=$(sha256sum < "$1")
	[[ ${got%% *} == "$HALIUM_ROOTFS_SHA256" ]] ||
		die "$1 is not the Android system pinned in halium/$DEVICE_HALIUM.conf (SHA-256 differs; tools/halium-fetch.sh)"
	[[ -f ${1%/*}/initrd.img ]] || die "${1%/*}/initrd.img missing (-a takes Halium's start ramdisk from there)"
	msg "Android system as pinned in halium/$DEVICE_HALIUM.conf"
}

# device_kernel: the phone's kernel package, the one of devices/DEVICE/packages named *-kernel
device_kernel() {
	local -a k
	mapfile -t k < <(device_packages | grep -- '-kernel$')
	((${#k[@]} == 1)) || die "devices/$DEVICE/packages names ${#k[@]} kernel packages (*-kernel), not one"
	echo "${k[0]}"
}

# Prints the /etc/shadow hash of the PIN read from stdin: yescrypt with libxcrypt's default cost,
# as every password set on the phone (pam_unix with libxcrypt's default, login.defs ENCRYPT_METHOD
# YESCRYPT), instead of sha512crypt with its 5000 rounds
hash_pin() {
	python3 -I -c '
import ctypes, ctypes.util, sys
name = ctypes.util.find_library("crypt")
if not name:
    sys.exit("libcrypt (libxcrypt) missing")
lib = ctypes.CDLL(name)
lib.crypt_gensalt.restype = lib.crypt.restype = ctypes.c_char_p
lib.crypt_gensalt.argtypes = [ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p, ctypes.c_int]
lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
pin = sys.stdin.buffer.read()
setting = lib.crypt_gensalt(b"$y$", 0, None, 0)
hashed = setting and lib.crypt(pin, setting)
if not hashed or not hashed.startswith(b"$y$") or lib.crypt(pin, hashed) != hashed:
    sys.exit(f"{name} cannot hash with yescrypt")
print(hashed.decode())
'
}

# read_pin NAME: asks twice for the PIN of the user NAME and prints its hash. The rule is the greeter's: 4 to 12 digits.
read_pin() {
	local pin pin2 hashed
	read -rsp "PIN for $1 (4 to 12 digits): " pin; echo >&2
	read -rsp "PIN again: " pin2; echo >&2
	[[ ${#pin} -ge 4 && ${#pin} -le 12 && $pin != *[!0123456789]* ]] || die "a PIN has 4 to 12 digits"
	[[ $pin == "$pin2" ]] || die "the PINs differ"
	# Only the hash goes into the build; the PIN itself is not kept. printf is a shell builtin,
	# the PIN appears on no command line.
	hashed=$(printf '%s' "$pin" | hash_pin) || die "the PIN could not be hashed"
	[[ $hashed == '$y$'* ]] || die "the PIN could not be hashed with yescrypt"
	echo "$hashed"
}

# channel_db WORK: the database of [pocketarch] as the device fetches it from $repo_url (pocketarch.db
# with its signature) into WORK/sync, signed by the repository key of pkgbuilds/pocketarch-keyring.
# It becomes the device's sync database: the build installs from [plinius-local] instead, and
# without a database of [pocketarch] pacman would know none of our packages until the first update
# (plinius-pkg refreshes the databases only then). Settings > Apps would offer none of them, its
# "Recommended" (Waydroid, the retro games) would stay empty. A server not published since the
# repo was renamed has the same database as plinius.db only.
channel_db() {
	local work=$1 fpr f name
	mkdir -p "$work/sync" "$work/repo-key"
	mkdir -m700 "$work/repo-key/gnupg"
	fpr=$(GNUPGHOME=$work/repo-key/gnupg repo_key "$PKGBUILDS/pocketarch-keyring" "$work/repo-key/plinius.kbx")
	name=$(repo_db_name "$repo_url")
	for f in db db.sig; do
		# -R: the server's time, which pacman sends as If-Modified-Since at the first update
		curl -fsSLR -A "$USER_AGENT" --retry 5 --retry-all-errors --retry-delay 2 -o "$work/sync/pocketarch.$f" \
			"$repo_url/$name.$f" || die "cannot fetch $repo_url/$name.$f (-r): the device would fetch it from there"
	done
	repo_verify "$work/sync/pocketarch.db" "$work/repo-key/plinius.kbx" "$fpr" ||
		die "the database at $repo_url (-r) is not signed by the key in pkgbuilds/pocketarch-keyring"
	msg "Database of [pocketarch] from $repo_url"
}

# db_file NAME: the package file the database of the local repo names for package NAME
# (awk reads to the end: bsdtar would fail on a closed pipe, and the image with it)
db_file() {
	bsdtar -xOf "$LOCALREPO/plinius-local.db.tar.gz" 2>/dev/null | awk -v n="$1" '
		/^%FILENAME%$/ { getline f; next }
		/^%NAME%$/ { getline m; if (m == n) print f }'
}

# check_ours NAME...: dies unless every NAME that is one of ours (a directory in pkgbuilds/) is in
# the local repo. The tree on main is ahead of stable: a package new in the tree is in beta first,
# in stable only after tools/release.sh. Without this check pacman would stop with "target not
# found" only after the chroot is set up, and without a word about the channel.
check_ours() {
	local names name
	local -a missing=()
	names=$(bsdtar -xOf "$LOCALREPO/plinius-local.db.tar.gz" '*/desc' 2>/dev/null |
		awk '/^%NAME%$/ { getline; print }')
	for name in "$@"; do
		[[ -d $PKGBUILDS/$name ]] || continue
		grep -qxF -- "$name" <<< "$names" || missing+=("$name")
	done
	((${#missing[@]} == 0)) && return 0
	die "not in $LOCALREPO: ${missing[*]}
  This tree is newer than the packages there. The tree on main matches the beta channel:
    CHANNEL=beta tools/repo-fetch.sh, and -r https://repo.pocketarch.eu/beta/aarch64
  or build what is missing yourself: tools/build.sh NAME (one package per call),
  or everything: tools/build-all.sh (a project of your own, FORK.md)"
}

# fallback_kernel: the package file pinned in devices/DEVICE/fallback-kernel.sha256, checked; nothing if it
# is not in the local repo
fallback_kernel() {
	local want name f got
	[[ -f $DEVICE_DIR/fallback-kernel.sha256 ]] || return 0
	read -r want name < <(grep -v '^#' "$DEVICE_DIR/fallback-kernel.sha256")
	f=$LOCALREPO/$name
	[[ -f $f ]] || return 0
	got=$(sha256sum < "$f")
	[[ ${got%% *} == "$want" ]] || die "$f is not the fallback kernel pinned in devices/$DEVICE/fallback-kernel.sha256"
	echo "$f"
}

# image_kernel BOOT_FILES WORK: the kernel a new system starts with is that of the phone's kernel
# package (the one the image installs, device_kernel): its boot.img goes into the partition
# content BOOT_FILES/boot.img (UT's or the firmware's), the way plinius-kernel-install writes
# boot<slot>, and where the boot files have a zImage for a boot entry, its Image.gz replaces that.
# The fallback package, when there, is linked as WORK/fallback-kernel.pkg.
image_kernel() {
	local files=$1 work=$2 kname kpkg fallback rel
	local -a kimgs
	kname=$(device_kernel)
	kpkg=$(db_file "$kname")
	[[ -n $kpkg && -f $LOCALREPO/$kpkg ]] || die "$kname missing in $LOCALREPO"
	mkdir -p "$work/kernel"
	bsdtar -xf "$LOCALREPO/$kpkg" -C "$work/kernel" 'usr/lib/plinius/kernel/*/boot.img'
	kimgs=("$work"/kernel/usr/lib/plinius/kernel/*/boot.img)
	[[ ${#kimgs[@]} == 1 && -f ${kimgs[0]} ]] || die "$kpkg holds no single kernel"
	python3 -I "$PKGBUILDS/plinius-kernel/plinius-kernel-avb" "${kimgs[0]}" "$files/boot.img" \
		"$work/boot.img.new" || die "the kernel of $kpkg does not fit into the boot.img of the boot files"
	mv "$work/boot.img.new" "$files/boot.img"
	if [[ -f $files/zImage ]]; then
		bsdtar -xf "$LOCALREPO/$kpkg" -C "$work/kernel" 'usr/lib/plinius/kernel/*/Image.gz' ||
			die "$kpkg has no Image.gz for the boot entry"
		cp "${kimgs[0]%/*}/Image.gz" "$files/zImage"
	fi
	rel=${kimgs[0]%/*}
	msg "Kernel of the image: ${rel##*/}"
	fallback=$(fallback_kernel)
	if [[ -n $fallback ]]; then
		ln -sf "$fallback" "$work/fallback-kernel.pkg"
		msg "Fallback kernel: ${fallback##*/}"
	elif [[ -f $DEVICE_DIR/fallback-kernel.sha256 ]]; then
		msg "Note: no fallback kernel ($(grep -v '^#' "$DEVICE_DIR/fallback-kernel.sha256" |
			awk '{ print $2 }') is not in $LOCALREPO)"
	fi
}

android_img=
firmware_dir=
ssh_key=
size=8G
ask_pin=0
vendor_from_phone=0
pin_hash=
repo_url=
account=user
out=$BUILD/$DEVICE_IMAGE
while getopts a:f:Vk:u:Pr:s:o: opt; do
	case $opt in
		a) android_img=$(realpath "$OPTARG") ;;
		f) firmware_dir=$OPTARG ;;
		k) ssh_key=$OPTARG ;;
		u) account=$OPTARG ;;
		P) ask_pin=1 ;;
		V) vendor_from_phone=1 ;;
		r) repo_url=$OPTARG ;;
		s) size=$OPTARG ;;
		o) out=$OPTARG ;;
		*) exit 2 ;;
	esac
done
[[ -z $ssh_key || -f $ssh_key ]] || die "SSH key $ssh_key missing (-k)"
# The greeter's rule for a username (plinius-greeter, USERNAME); no name of a system user or group
[[ $account =~ ^[a-z][a-z0-9]{0,31}$ ]] ||
	die "invalid user name $account (-u): lower-case letters and digits, a letter first, at most 32"
# sshd on the phone takes neither RSA nor ECDSA keys (20-plinius-crypto.conf of pocketarch-ssh):
# with one of them nobody could log in to the image
if [[ -n $ssh_key ]]; then
	while read -r type _; do
		[[ -z $type || $type == \#* ]] && continue
		[[ $type =~ ^(ssh-ed25519|sk-ssh-ed25519@openssh\.com|ssh-mldsa44-ed25519)$ ]] ||
			die "SSH key $ssh_key is $type (-k): the phone takes Ed25519 keys only (ssh-keygen -t ed25519)"
	done < "$ssh_key"
fi
[[ -z $repo_url || $repo_url =~ ^https?://[A-Za-z0-9._:/-]+$ ]] || die "invalid repo URL: $repo_url"
[[ -z $android_img || -f $android_img ]] || die "$android_img missing"
if (( firmware )); then
	(( ! vendor_from_phone )) || die "-V is for a phone with a UT build: $DEVICE_NAME keeps its vendor partitions"
	[[ -z $android_img || -n $firmware_dir ]] || die "-a needs -f on $DEVICE_NAME: the firmware's boot images"
	[[ -z $firmware_dir || -n $android_img ]] || die "-f needs -a: Halium's start ramdisk comes from there"
	[[ -z $firmware_dir || -d $firmware_dir ]] || die "$firmware_dir missing (-f)"
	[[ -z $android_img ]] || check_halium_files "$android_img"
else
	[[ -z $firmware_dir ]] || die "-f is for a phone without a UT build (devices/$DEVICE has ut-build.sha256)"
	for img in vendor vendor_dlkm system_dlkm; do
		[[ -z $android_img || -f $(dirname "$android_img")/$img.img ]] ||
			msg "Note: no $img.img next to $android_img, the container would use the internal $img partition"
	done
	[[ -z $android_img ]] || check_ut_files "$android_img"
	(( ! vendor_from_phone )) || [[ -n $android_img ]] || die "-V needs -a: the pins of vendor.img come from the UT build"
fi
[[ -d $CHROOT/usr ]] || die "build chroot missing, run tools/chroot-init.sh first"
[[ -e $LOCALREPO/plinius-local.db ]] || die "local repo empty, run tools/build.sh plinius-device first"
check_host
(( ! ask_pin )) || pin_hash=$(read_pin "$account")

# Base system, SSH over USB (phase 2) and Phosh (phase 5): pocketarch-phosh (restart in the power
# menu), phoc with embedded, patched wlroots
# (pkgbuilds/pocketarch-phoc), Stevia as on-screen keyboard (pocketarch-stevia: glass look of the
# password prompt), greetd for the automatic login. which:
# phosh-session needs it for systemd-cat, otherwise the phoc output is lost. WLAN (phase 6):
# NetworkManager with wpa_supplicant; plinius-wlan.service (device package) powers it on.
# Bluetooth: BlueZ, bluebinder passes the Android HAL through vhci. Vibration: feedbackd with
# vibrator-ff-bridge on the vendor haptics FF device. Mobile network: ofono (Sailfish fork) with
# the binder plugin, oFono2MM provides the ModemManager API for Phosh, Calls and Chatty. NFC: nfcd
# with the binder plugin (also offers the neard API). GPS: gnss-nmea-bridge feeds geoclue.
# furios-gps-contribute: "Contribute to beaconDB" on the Location page, off until switched on.
# Audio: audio-hal-bridge puts the vendor audio HAL into PipeWire (user service). Sensors:
# sensor-proxy-bridge serves the sensors HAL as iio-sensor-proxy (rotation, proximity, light, compass).
# Cameras: camera-hal-bridge offers them as PipeWire camera nodes (user service), Snapshot as app
# (pocketarch-snapshot: pictures in the gallery can be zoomed). pocketarch-phosh-tour: the tour of the
# first login also explains what pocketarch-phosh adds. pocketarch-gnome-usage: Usage without
# system services in the app list (cupsd was "Manage Printing"). pocketarch-gnome-clocks: Clocks whose
# alarms ring from suspend (plinius-alarm-wake, plinius-suspend). pocketarch-gnome-calls: Calls that
# doesn't lose an emergency call (doc/emergency-calls.md), pocketarch-apps takes it for gnome-calls.
# pocketarch-gnome-contacts: Contacts that gives a nickname to one contact only, for the voice assistant.
# pocketarch-gnome-online-accounts: Refresh button; apps get an account's data after a start without
# network; brings the file backends. Named here, else pacman takes gnome-online-accounts.
# pocketarch-chatty: Chatty that sees address books arriving after its start, as those of an online
# account do. Named here, else pocketarch-apps pulls in chatty.
# pocketarch-libhandy: swipes follow the finger, a slow one on the lock screen made the page jump by
# whole screens. Named here, else pacman takes libhandy for Phosh and Stevia.
# pocketarch-gtk3: the same for scrolling, Phosh's app grid jumped back and forth by whole rows.
# Named here, else pacman takes gtk3. pocketarch-gtk4: a window on the desktop's screen (VNC, TV)
# has minimize, maximize and close, as with pocketarch-gtk3. Named here, else pacman takes gtk4.
# pocketarch-geoclue: GNOME Maps gets every location after the
# first. Named here, else pacman takes geoclue for gnss-nmea-bridge and the others.
# pocketarch-sound-theme-freedesktop: the phone's own ringtone, alarm and other sounds. Named here,
# else pacman takes sound-theme-freedesktop for libcanberra.
# pocketarch-xdg-desktop-portal: the portals know the apps Phosh starts by D-Bus activation (Fractal),
# which otherwise share one permission entry with every app without an id. Named here, else
# pacman takes xdg-desktop-portal.
# pocketarch-xdg-desktop-portal-phosh: the file chooser's backend answers the call that starts it;
# apps waited 25 seconds for the portal after a start of the phone. Named here, else pacman takes
# xdg-desktop-portal-phosh for Phosh's dependency.
# pocketarch-gnome-keyring: gnome-keyring, whose unlock prompts wait for the lock screen's PIN; Phosh's
# WLAN password prompt first looks into the Secret Service and gives up without it ("No agents were
# available"). Named here, else pacman takes gnome-keyring. rtkit: realtime priority for PipeWire.
# pocketarch-gnome-control-center: GNOME Settings with our own pages; Phosh's "Sound Settings"
# and the Bluetooth/WLAN long press open its panels. pocketarch-torch: the flash LEDs as torch.
# glibc-locales: all languages and formats precompiled, otherwise Settings offers none to choose.
# lpac: eSIM profiles (Settings > Mobile Network), through oFono's eUICC channels.
# pocketarch-wake: double tap and tilt to wake (off until switched on in Settings > Display).
# pocketarch-assist: actions for the assistant button (chosen in Settings > Power).
# pocketarch-datawatch: reconnects mobile data that is up but carries nothing (after a cell change).
# pocketarch-datausage: mobile data per SIM card and billing period, data warning and data limit.
# pocketarch-powerhint: tells the power HAL when an app starts (Android's LAUNCH mode, higher clocks
#   for the start).
# pocketarch-steps: counts the steps of each day with the sensor hub's step counter, stored in the
#   user's home only (Settings > Health > Steps).
# pocketarch-kmsg: the kernel log into the journal without the vendor drivers' status lines
#   (journald itself does not read it, ReadKMsg=no in pocketarch-base).
# cups: printing (Settings > Printers); avahi (its dependency) finds network printers, nss-mdns
#   (from pocketarch-base) resolves their .local names, cups-pk-helper comes with Settings.
#   Both services are enabled below.
# pocketarch-pdf-printer: "Print to PDF" (cups-pdf), never the default next to a real printer.
# pocketarch-remote: the phone as Bluetooth touchpad and keyboard for another computer
#   (Settings > Mouse/Keyboard), and for its own desktop on a TV or over VNC (a virtual mouse and
#   keyboard through python-evdev and uinput; phoc leaves the keyboard on the desktop's screen).
# Hotspot: NetworkManager shares through dnsmasq and iptables-legacy (the kernel has no nf_tables);
#   pocketarch-wpa_supplicant offers WPA2-PSK the WLAN driver accepts (doc/hardware.md, "Hotspot").
# Fingerprint: biomd talks to the fingerprint HAL (enabled below), biomd-fprintd gives Settings the
#   fprintd interface, biomd-session unlocks Phosh after a match, pocketarch-udfps shows the touch
#   target over the sensor under the display.
# pocketarch-energy: estimated battery use per app (Settings > Battery > Battery Usage), enables itself.
# pocketarch-dnsfilter: DNS filter for the phone, its hotspot and USB clients (Settings > Network >
#   DNS Filter); on from the start (its install script), /etc/resolv.conf links to
#   NetworkManager's file through it.
# pocketarch-pinguard: growing wait after wrong PINs for the lock screen, sudo and polkit, on from
#   the start (its install script; socket enables itself).
# pocketarch-software: installing apps and whole-system updates, shown in Settings (Apps, Updates);
#   brings pocketarch-freigabe.
# schwupp: casting to TVs, behind Phosh's cast quick setting; the screen comes from
# pocketarch-xdg-desktop-portal-wlr (named here, else pacman takes ALARM's portal for phosh's dependency).
# pocketarch-send-to-tv: Firefox hands YouTube links to the TV Schwupp casts to (long press on a link,
#   button in the address bar).
# pocketarch-multimedia: Firefox hands web videos to Muga, the video player (long press on a video or
#   a link to one, button in the address bar). Also a dependency of pocketarch-apps.
# pocketarch-usb: what a computer gets over USB (USB quick setting), umtp-responder its file sharing.
# pocketarch-ssh: the networks SSH answers on (USB only by default; Settings > System > Secure Shell).
# pocketarch-forward: no forwarding between the phone's networks unless switched on (Settings >
#   Security > Forward Between Networks); hotspot, USB network and Android have rules of their own.
# pocketarch-desktop: a desktop on another computer's screen over VNC (off by default; Settings > Desktop
#   over VNC), brings pocketarch-wayvnc.
# pocketarch-cardshare: the contact card over NFC, a QR code and Bluetooth (quick setting My Card;
#   Settings > NFC > Contact Card).
# pocketarch-swap: 8 GiB swap file behind zram, used only when memory runs short (Settings > System > Memory
#   and Swap); the file is made at the first boot on the phone, not in the image.
# pocketarch-login-keyring: the login keyring (Password Store) opens with the PIN on the lock screen,
#   or with a password of its own, as the user chose at the first start (Settings > Lock & Unlock).
# pocketarch-crypt: optional encryption of the data partition (Settings > Device Security), with the
#   password prompt in the ramdisk; keeps the prompt's look in line with the session.
# pocketarch-crypt-ramdisk: the programs of that prompt; an update reaches the ramdisk through a
#   trial start.
# pocketarch-satellite: tells when the phone is on a satellite network (Starlink Direct to Cell and
#   alike), meters the connection meanwhile and says what works; Phosh shows a satellite then.
# vim: the editor in the terminal ("vi" starts it, alias of pocketarch-base).
# pocketarch-greeter: with more than one account (Settings > Accounts > Local Accounts > Add) the phone
#   starts with an account picker in front of Phosh; with one it logs in at once as before.
# flatpak: apps from outside the Arch repositories; no remote is set up by default: Flathub is on once
#   the owner turns it on in Settings (pocketarch-software removes the one Arch's flatpak brings).
# pocketarch-home: /home on the data partition. The only package here that is enabled below instead of
#   by itself: on a phone that already runs, plinius-home-move has to copy the data first.
# VPN: WireGuard is part of NetworkManager; networkmanager-openvpn covers nearly every commercial
#   provider (.ovpn import in Settings). networkmanager-openconnect (company and university VPNs)
#   is not in the image but can be installed; its login window runs from Phosh (pocketarch-phosh
#   patch 0020).
# pocketarch-base: the configuration every phone gets (SSH, session defaults, service sandboxes,
#   hardening, the start of the Halium services); the device package depends on it as well.
# hybris-tls-relocate: moves Firefox's own TLS off bionic's TLS slots, else Mali's GL driver
#   crashes it (pacman hook, also after Firefox updates).
# pocketarch-health: self-test after each boot (timer); pocketarch-rollback: take back the last update.
# pocketarch-mce: tells the modem and Wi-Fi when the display is off (suspend modes).
# plinius-suspend: puts the phone to sleep whenever the display is off (doc/standby.md).
# pocketarch-security, pocketarch-netlog: the Device Security page (CVE list, which app connects where).
# pocketarch-ambient: the moving wallpaper.
# pocketarch-dictate: speech to text behind the keyboard's microphone key (started on demand), with
#   its model (pocketarch-dictate-models, ~0.5 GB) so that dictation works without a download.
# pocketarch-bluez-obex: obexd with the phone book from evolution-data-server, so that a car gets
#   the contacts over Bluetooth (PBAP); named here, else pacman takes ALARM's bluez-obex.
# pocketarch-pipewire-audio: Arch's pipewire-audio with a Bluetooth plugin whose hands-free gateway
#   asks ofono2mm for network and calls, so that a car can call; named here, else pacman takes
#   ALARM's pipewire-audio. It needs ALARM's PipeWire of the same release (see its PKGBUILD).
# pocketarch-pipewire-pulse: Arch's pipewire-pulse whose source list holds only microphones (no
#   monitors of the sinks, not the FM tuner), so that an app's microphone choice is short; named
#   here, else pacman takes ALARM's pipewire-pulse. Same PipeWire release as above.
# pocketarch-apparmor: AppArmor profiles of the network and radio services, loaded by its own
#   service (Arch's apparmor.service with its untried profiles stays off).
# furios-audio-bt-reconnect: calls Bluetooth headphones back after a restart or when they come
#   into range again.
# biomd-pam (PAM module only, no PAM file uses it), libgbinder-tools (binder-list/-ping/-call),
#   android-headers and mce-dev (headers, for building on the device): every package of ours is
#   in the image, except the game emulators (pocketarch-retro-games with pocketarch-games and
#   pocketarch-dos-installer), Waydroid (pocketarch-waydroid) and the voice assistant,
#   which Software only offers under "Recommended", and the tools pocketarch-nfc-lab (NFC tags and
#   cards) and pocketarch-benchmark (the speed of CPU, memory, storage, GPU and NPU), to install from
#   Software.
# pocketarch-speech: the speech output of the system and the caller announcement in a Bluetooth
#   headset (Settings > Sound > Speech Output), with the default voice of the image's language
#   (pocketarch-speech-voice-en-us-joe, ~63 MB); the other voices (about 63 MB each) are installed
#   in Settings, like the emulators they are not in the image.
# pocketarch-appaccess: which app may use the cameras, security keys and network (Settings > Privacy);
#   only an optional dependency of Settings, so it is named here.
# pocketarch-fido-nfc: FIDO keys held to the phone work in Firefox and ssh like ones on USB.
# python-evdev: touch gestures in phonebridge (installed by the user, needs the module).
# hybris-vulkan: Vulkan for the apps (the Android driver through libhybris; phoc and GTK stay on
#   GLES).
# noto-fonts-cjk: Chinese, Japanese and Korean characters (web pages, messages, contact names)
#   instead of empty boxes; about 310 MB installed.
# gvfs-mtp, gvfs-smb: cameras and phones on USB, Windows and NAS shares in Files (Nautilus).
# pocketarch-gnome-user-share: File Sharing in Settings > Remote Access (and its quick setting), the
#   Public folder over WebDAV for computers on the networks chosen there (gsd-sharing starts it
#   only on those), off until switched on, only with a password (pocketarch-base) and only from
#   local addresses; Apache with mod_dnssd, about 13 MB.
# pocketarch-headset, pocketarch-gnome-bluetooth, openscq30-cli: the settings of Bluetooth headphones on
#   their device page in Settings (codec, an equalizer per device on the phone, the headphones' own
#   settings such as noise canceling and LDAC for Soundcore); pocketarch-gnome-bluetooth is named
#   here, else pacman takes ALARM's gnome-bluetooth-3.0.
# exfatprogs, dosfstools: checking and formatting SD cards and USB sticks (the kernel reads both).
# less: the pager of journalctl, git and man; without it they print everything at once.
# wf-recorder: records the screen to a video file from the terminal (wlr-screencopy of phoc).
# pocketarch-tflite, pocketarch-face: face unlock, set up in Settings > Users; TensorFlow Lite on the
#   CPU, on a phone with an NPU through its driver (plinius-device's drop-in).
# All of them enable their services themselves. These are the packages of every phone; what only one
# model gets (device configuration, kernel, its chip's drivers) is in devices/DEVICE/packages.
# None of them may need a phone's kernel package: pacman would put it on every phone, and its hook
# would write that kernel into the boot partition of another (tests/release/test_release_devices.py).
packages=(base openssh sudo pocketarch-base hybris-tls-relocate
	pocketarch-phosh pocketarch-phoc pocketarch-stevia greetd which gnome-backgrounds gnome-console noto-fonts noto-fonts-emoji adwaita-fonts
	networkmanager pocketarch-wpa_supplicant dnsmasq iptables-legacy iw bluez bluez-utils bluebinder feedbackd vibrator-ff-bridge
	ofono-sailfish ofono-binder-plugin ofono2mm nfcd nfcd-binder-plugin gnss-nmea-bridge audio-hal-bridge
	sensor-proxy-bridge camera-hal-bridge pocketarch-snapshot pocketarch-gnome-clocks pocketarch-phosh-tour pocketarch-gnome-usage pocketarch-gnome-keyring rtkit pocketarch-gnome-control-center
	pocketarch-gnome-online-accounts pocketarch-chatty pocketarch-libhandy pocketarch-gtk3 pocketarch-gtk4 pocketarch-geoclue pocketarch-xdg-desktop-portal pocketarch-xdg-desktop-portal-phosh pocketarch-sound-theme-freedesktop
	pocketarch-torch glibc-locales lpac pocketarch-wake pocketarch-assist pocketarch-datawatch pocketarch-datausage pocketarch-kmsg pocketarch-powerhint pocketarch-steps cups
	pocketarch-pdf-printer pocketarch-remote biomd biomd-fprintd biomd-session pocketarch-udfps
	pocketarch-pinguard pocketarch-software schwupp pocketarch-send-to-tv pocketarch-multimedia pocketarch-xdg-desktop-portal-wlr
	networkmanager-openvpn pocketarch-usb umtp-responder furios-gps-contribute
	pocketarch-health pocketarch-rollback pocketarch-mce pocketarch-security pocketarch-netlog
	pocketarch-ambient plinius-suspend pocketarch-dictate pocketarch-bluez-obex pocketarch-callfocus pocketarch-screentime pocketarch-satellite
	pocketarch-pipewire-audio pocketarch-pipewire-pulse pocketarch-ssh pocketarch-forward pocketarch-desktop pocketarch-cardshare pocketarch-swap pocketarch-login-keyring vim pocketarch-gnome-calls pocketarch-gnome-contacts pocketarch-home flatpak
	pocketarch-crypt pocketarch-crypt-ramdisk pocketarch-energy pocketarch-dnsfilter pocketarch-apparmor
	hybris-vulkan
	pocketarch-dictate-models furios-audio-bt-reconnect biomd-pam libgbinder-tools
	android-headers mce-dev python-evdev pocketarch-greeter pocketarch-appaccess
	pocketarch-fido-nfc pocketarch-speech pocketarch-speech-voice-en-us-joe pocketarch-headset pocketarch-gnome-bluetooth openscq30-cli
	noto-fonts-cjk gvfs-mtp gvfs-smb pocketarch-gnome-user-share exfatprogs dosfstools less wf-recorder
	pocketarch-tflite pocketarch-face)
# App selection as in the preview (image/mkpreview.sh): pocketarch-apps (calls, SMS, contacts; fixed)
# and recommended.list (removable in Software). snapshot, gnome-clocks, phosh-tour and gnome-usage
# come as their -plinius builds above, which conflict with them;
# names already listed are skipped.
# Apps below "# Not preinstalled" are only offered in Software, the image leaves them out.
packages+=(pocketarch-apps)
while read -r app; do
	[[ $app == "# Not preinstalled"* ]] && break
	[[ -n $app && $app != \#* && $app != snapshot && $app != gnome-clocks && $app != phosh-tour && $app != gnome-usage && " ${packages[*]} " != *" $app "* ]] && packages+=("$app")
done < "$PKGBUILDS/pocketarch-apps/recommended.list"
mapfile -t -O "${#packages[@]}" packages < <(device_packages)
# Without the key in the image the device could not verify any update from [pocketarch]
if [[ -n $repo_url ]]; then
	descs=$(bsdtar -xOf "$LOCALREPO/plinius-local.db.tar.gz" '*/desc')
	grep -qx pocketarch-keyring <<< "$descs" ||
		die "pocketarch-keyring missing in the local repo (-r): run tools/keygen.sh, then tools/build.sh pocketarch-keyring"
	packages+=(pocketarch-keyring)
fi
check_ours "${packages[@]}"

work=$(mktemp -d "$BUILD/work-image.XXXXXX")
trap 'ns_rm "$work"' EXIT
mkdir -p "$work"/{upper,ovl,merged,target}
# The PIN's hash for chpasswd, readable only by the builder ($work is 0700 as well)
[[ -z $pin_hash ]] || (umask 077; printf '%s:%s\n' "$account" "$pin_hash" > "$work/pin-hash")
# Packages fetched from [pocketarch] (tools/repo-fetch.sh) come with signatures, which pacman checks
# against the keyring of the build chroot; it gets the key of pocketarch-keyring in the overlay only
cp "$PKGBUILDS/pocketarch-keyring/plinius.gpg" "$PKGBUILDS/pocketarch-keyring/plinius-trusted" "$work/"
# Fetched before the hour of installs: a server without a signed database stops the run early
[[ -z $repo_url ]] || channel_db "$work"
# Before anything is installed: a kernel that does not fit should not cost a whole run
if [[ -n $android_img ]] && (( firmware )); then
	"$VOLLA_DIR/tools/firmware-boot-files.sh" "$firmware_dir" "$work/boot-files" "$(dirname "$android_img")/initrd.img"
	# The password prompt of pocketarch-crypt in front of the firmware's platform ramdisk and behind
	# Halium's start ramdisk (doc/encryption.md); the firmware's images stay in base/, where
	# halium-rebuild in the system takes them from. PocketArch Installer reads only the top level.
	VENDOR_IMG=${VENDOR_IMG:-$firmware_dir/vendor_a.img} VENDOR_DLKM_IMG=${VENDOR_DLKM_IMG:-$firmware_dir/vendor_dlkm_a.img} \
		PKGS=$LOCALREPO "$VOLLA_DIR/tools/crypt-ramdisk.sh" "$work/boot-files" "$work/crypt-files"
	mkdir -p "$work/boot-files/base"
	mv "$work"/boot-files/{vendor_boot.img,init_boot.img} "$work/boot-files/base/"
	cp "$work"/crypt-files/{vendor_boot.img,init_boot.img} "$work/boot-files/"
	image_kernel "$work/boot-files" "$work"
elif [[ -n $android_img ]]; then
	# What PocketArch Installer compares the vendor partitions of Volla OS with (checked against the pins above)
	for img in vendor vendor_dlkm; do
		src=$(dirname "$android_img")/$img.img
		[[ -f $src ]] || continue
		printf '%s %s %s\n' "$(awk -v n="android/$img.img" '$1 !~ /^#/ && $2 == n { print $1 }' \
			"$DEVICE_DIR/ut-build.sha256")" "$(stat -c %s "$src")" "$img"
	done > "$work/vendor.sha256"
	"$VOLLA_DIR/tools/boot-files.sh" "$(dirname "$(dirname "$android_img")")" "$work/boot-files"
	# The same boot files with the password prompt of pocketarch-crypt (doc/encryption.md):
	# its ramdisks replace UT's, kernel and boot.img stay. halium-rebuild in the system takes them as
	# the base for the prompt's look.
	[[ -n ${HAPTIC_FW:-} ]] || export VENDOR_IMG=$(dirname "$android_img")/vendor.img
	PKGS=$LOCALREPO "$VOLLA_DIR/tools/crypt-ramdisk.sh" "$work/boot-files" "$work/crypt-files"
	# UT's own images stay in ut/: the phone puts the prompt's ramdisk together from them after an
	# update of pocketarch-crypt-ramdisk (halium-rebuild); PocketArch Installer reads only the top
	# level
	mkdir -p "$work/boot-files/ut"
	cp "$work"/boot-files/{vendor_boot.img,init_boot.img} "$work/boot-files/ut/"
	cp "$work"/crypt-files/{vendor_boot.img,init_boot.img,initrd.cpio.gz} "$work/boot-files/"
	image_kernel "$work/boot-files" "$work"
fi

msg "Installing ${packages[*]}"
phone_mirrorlist > "$work/mirrorlist"
ns_run '
	lower=$1 work=$2 repo=$3 key=$4 android=$5 size=$6 out=$7 repo_url=$8 vendor_phone=$9 device_hostname=${10}
	account=${11} firmware=${12} device=${13}; shift 13
	r=$work/merged t=$work/target
	overlay_mount "$lower" "$work/upper" "$work/ovl" "$r"
	chroot_mounts "$r"
	mkdir -p "$r/repo" "$r/target"
	mount --bind "$repo" "$r/repo"
	mount --bind "$t" "$r/target"
	sed -i "0,/^\[core\]/s//[plinius-local]\nSigLevel = Optional TrustAll\nServer = file:\/\/\/repo\n\n[core]/" \
		"$r/etc/pacman.conf"
	drop_aur "$r/etc/pacman.conf"
	trust_local_key "$r" "$work"
	install_root "$r" /target "$@"
	install -m 644 "$work/mirrorlist" "$t/etc/pacman.d/mirrorlist"
	# Our repo before the ALARM repos (rule 5), signed only (rule 6). The key comes from
	# pocketarch-keyring; the device takes it into its keyring on the first start (image_first_boot).
	if [[ -n $repo_url ]]; then
		sed -i "0,/^\[core\]/s##[pocketarch]\nSigLevel = Required\nServer = $repo_url\n\n[core]#" \
			"$t/etc/pacman.conf"
	fi
	# The AUR is off until the owner turns it on in Settings (plinius-pkg aur-enable): core, extra
	# and alarm of ALARM besides ours
	drop_aur "$t/etc/pacman.conf"
	# Up to 10 downloads at once instead of the default 5
	sed -i "s/^#\?ParallelDownloads.*/ParallelDownloads = 10/" "$t/etc/pacman.conf"
	# The Halium kernel has no Landlock, so every pacman download would fail. Drop only the
	# filesystem part of the sandbox: the switch to the alpm user and the syscall filter stay.
	sed -i "s/^\[options\]/[options]\nDisableSandboxFilesystem/" "$t/etc/pacman.conf"
	# The sync database of [pocketarch] the device starts with (channel_db), not [plinius-local] of
	# the build, and none of the AUR
	rm -f "$t/var/lib/pacman/sync/plinius-local.db" "$t/var/lib/pacman/sync/aur.db"
	[[ -z $repo_url ]] || cp -p "$work/sync/pocketarch.db" "$work/sync/pocketarch.db.sig" "$t/var/lib/pacman/sync/"

	# Device specific, not part of any package
	touch "$t/.writable_image"          # otherwise the Halium ramdisk mounts / read-only
	echo "$device_hostname" > "$t/etc/hostname"
	# English (US) until the user picks a language in Settings
	echo LANG=en_US.UTF-8 > "$t/etc/locale.conf"
	# hostnamed does not detect the chassis under Halium; Phosh adapts to it
	echo CHASSIS=handset > "$t/etc/machine-info"
	# Groups found in /etc/group without asking systemd-userdbd as well (no systemd-homed here).
	# polkit looks up every group of the user for each check: 77 -> 39 ms per check.
	# (double quotes: this whole script is in single quotes for ns_run)
	sed -i "s/^group: files \[SUCCESS=merge\] systemd\$/group: files systemd/" "$t/etc/nsswitch.conf"
	if [[ -n $key ]]; then
		install -d -m700 "$t/root/.ssh"
		install -m600 "$key" "$t/root/.ssh/authorized_keys"
	fi
	mkdir -p "$t/var/lib/lxc/android"
	# The phone the image is made for: PocketArch Installer writes its boot images to no other
	[[ -z $android ]] || install -Dm644 /dev/stdin "$t/usr/share/plinius-boot/device" <<< "$device"
	if [[ -n $android && $firmware == 1 ]]; then
		# The system of Halium; vendor and the other Android partitions stay on the phone. The boot
		# images for PocketArch Installer, without a boot entry; those of the firmware for
		# halium-rebuild in /usr/share/pocketarch-crypt/base, the parts of the prompt in the
		# ramdisks as the confirmed ones (as below)
		cp "$android" "$t/var/lib/lxc/android/android-rootfs.img"
		install -Dm644 -t "$t/usr/share/plinius-boot" "$work"/boot-files/*.img
		install -Dm644 -t "$t/usr/share/pocketarch-crypt/base" "$work"/boot-files/base/*
		install -Dm644 -t "$t/var/lib/plinius-crypt/halium/confirmed" "$work"/crypt-files/parts/*
	elif [[ -n $android ]]; then
		cp "$android" "$t/var/lib/lxc/android/android-rootfs.img"
		for img in vendor vendor_dlkm system_dlkm; do
			src=$(dirname "$android")/$img.img
			# -V: these two come from the phone (PocketArch Installer), system_dlkm belongs to the kernel
			[[ $vendor_phone == 1 && $img != system_dlkm ]] && continue
			[[ ! -f $src ]] || cp "$src" "$t/var/lib/lxc/android/"
		done
		install -Dm644 "$work/vendor.sha256" "$t/usr/share/plinius-boot/vendor.sha256"
		install -Dm644 -t "$t/usr/share/plinius-boot" "$work"/boot-files/*.img "$work"/boot-files/zImage \
			"$work"/boot-files/initrd.cpio.gz
		install -Dm644 -t "$t/usr/share/plinius-boot/ut" "$work"/boot-files/ut/*
		# The parts of the prompt in those ramdisks are the confirmed ones: they start, as the
		# installation shows, and an update of pocketarch-crypt-ramdisk compares against them
		install -Dm644 -t "$t/var/lib/plinius-crypt/halium/confirmed" "$work"/crypt-files/parts/*
	fi
	# The fallback kernel, kept as plinius-kernel-install keeps a release whose package is gone:
	# its files with its modules, named as previous (its first start makes the rest)
	if [[ -e $work/fallback-kernel.pkg ]]; then
		mkdir -p "$work/fallback"
		bsdtar -xf "$work/fallback-kernel.pkg" -C "$work/fallback" usr/lib/plinius
		for d in "$work"/fallback/usr/lib/plinius/kernel/*/; do
			rel=$(basename "$d")
			install -d -m 700 "$t/var/lib/plinius-kernel" "$t/var/lib/plinius-kernel/kept"
			cp -r "$d" "$t/var/lib/plinius-kernel/kept/$rel"
			if [[ -d $work/fallback/usr/lib/plinius/modules/$rel ]]; then
				cp -r "$work/fallback/usr/lib/plinius/modules/$rel" "$t/var/lib/plinius-kernel/kept/$rel/modules"
			fi
			echo "$rel" > "$t/var/lib/plinius-kernel/previous"
		done
		[[ -s $t/var/lib/plinius-kernel/previous ]] || { echo "Error: no kernel in the fallback package" >&2; exit 1; }
	fi
	in_chroot "$r" systemctl --root=/target enable sshd systemd-networkd NetworkManager \
		bluebinder bluetooth vibrator-ff-bridge ofono ModemManager nfcd \
		gnss-nmea-bridge sensor-proxy-bridge plinius-wake biomd systemd-timesyncd
	in_chroot "$r" systemctl --root=/target --global enable audio-hal-bridge camera-hal-bridge
	# Printing: CUPS starts on demand through its socket. avahi finds network printers and is
	# enabled as a service (not only its socket): CUPS reaches it over D-Bus, which activates the
	# alias dbus-org.freedesktop.Avahi.service that only "enable" of the service creates.
	in_chroot "$r" systemctl --root=/target enable cups.socket avahi-daemon.service
	# Nothing at boot waits for the network (docs/ROADMAP.md, start time)
	in_chroot "$r" systemctl --root=/target disable NetworkManager-wait-online systemd-networkd-wait-online

	# User for Phosh, shown as "John Doe" (Settings > Users > Name; the login name is that of -u,
	# or the one chosen in the greeter at the first start). UID 32011 as on Ubuntu Touch: 1000 and the following are Android AIDs
	# (1000 = system) shared with the container, a user with them would act as Android system.
	# aid_audio/aid_media: the vendor audio HAL in audio-hal-bridge opens the DSP and IPI nodes.
	# rfkill: the GKI kernel has no CONFIG_TMPFS_POSIX_ACL, so the uaccess ACL never reaches
	# /dev/rfkill. Without write access gsd-rfkill sees no Bluetooth and Phosh hides it.
	# privileged: nfcd lets only this group switch NFC (Settings, Phosh quick setting).
	in_chroot "$r/target" useradd -m -u 32011 -U -c "John Doe" -G wheel,video,audio,radio,aid_audio,aid_media,rfkill,privileged "$account"
	# The PIN hash from a file on stdin: as an argument it would be visible in /proc/*/cmdline.
	# chpasswd -e writes it as it is, without PAM.
	if [[ -f $work/pin-hash ]]; then
		in_chroot "$r/target" chpasswd -e < "$work/pin-hash"
		rm -f "$work/pin-hash"
		grep -q "^$account:[\$]y[\$]" "$t/etc/shadow" || { echo "Error: the PIN did not reach /etc/shadow" >&2; exit 1; }
	fi
	echo "%wheel ALL=(ALL:ALL) ALL" > "$t/etc/sudoers.d/wheel"
	chmod 0440 "$t/etc/sudoers.d/wheel"  # as sudo installs its own files (Lynis AUTH-9252)
	# greetd logs the user straight into Phosh, which locks itself with the PIN. The variables a
	# display manager would take from phosh.desktop (without XDG_CURRENT_DESKTOP, apps with
	# OnlyShowIn=GNOME are missing). phoc renders on the GPU; its EGL setup comes from
	# pocketarch-base (system.conf.d, ld.so.preload).
	cat > "$t/etc/greetd/config.toml" <<-EOF
		[terminal]
		vt = 1

		[default_session]
		command = "agreety --cmd phosh-session"
		user = "greeter"

		[initial_session]
		command = "env XDG_SESSION_TYPE=wayland XDG_SESSION_DESKTOP=phosh XDG_CURRENT_DESKTOP=Phosh:GNOME phosh-session"
		user = "$account"
	EOF
	in_chroot "$r" systemctl --root=/target enable greetd

	# /home comes from the data partition of this system. Without the generator being off, systemd
	# would mount the first partition of type "Linux /home" on the card, even that of another system.
	mkdir -p "$t/etc/systemd/system-generators"
	ln -s /dev/null "$t/etc/systemd/system-generators/systemd-gpt-auto-generator"
	in_chroot "$r" systemctl --root=/target enable home.mount

	# Own pacman keyring and machine ID per device, created on the first start
	image_first_boot "$r"

	# $t is a separate mount without the submounts (dev/proc/sys) of $r/target. The image holds
	# /etc/shadow: only the builder may read it (mkfs.ext4 -d keeps the modes of the files in it)
	rm -f "$out"
	umask 077
	mkfs.ext4 -q -L plinius-arch -d "$t" "$out" "$size"
' "$CHROOT" "$work" "$LOCALREPO" "$ssh_key" "$android_img" "$size" "$out" "$repo_url" "$vendor_from_phone" "$DEVICE_HOSTNAME" "$account" "$firmware" "$DEVICE" "${packages[@]}"

msg "Image done: $out"
[[ -n $repo_url ]] || msg "Note: without a repo (-r) our packages on the device get no updates"
[[ -n $android_img ]] || msg "Note: without an Android image (-a) there is no Android container"
[[ -n $pin_hash ]] || msg "Note: without -P the user $account has no PIN; the phone asks for it, and for a username, at its first start"
[[ -n $ssh_key ]] || msg "Note: without -k root has no SSH key in the image"
(( ! vendor_from_phone )) || msg "Note: -V, vendor.img and vendor_dlkm.img come from the phone (PocketArch Installer)"
