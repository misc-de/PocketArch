#!/bin/bash
# Checks an image from image/mkimage.sh before it is offered for download (doc/image.md,
# "An image for download"): it must carry nothing of its builder and everything a stranger's phone needs.
# Reads the ext4 file system with debugfs, mounts nothing and changes nothing.
#
# Nothing of the builder: no SSH key for root or the user (UID 32011, whatever its name), no SSH
# host keys, an empty machine-id, no pacman keyring (each phone makes its own), no package cache,
# no shell history, and no password: root and the user stay locked, the phone asks for a PIN at its first start
# (pocketarch-greeter, the mark PocketArch Installer looks for).
# Nothing that is Volla's and MediaTek's alone: vendor.img and vendor_dlkm.img stay out (mkimage.sh
# -V); vendor.sha256 names them as pinned, PocketArch Installer copies them from Volla OS on the phone, and
# the file system keeps room for them.
# Everything a phone needs: [pocketarch] with signed packages only from an https server, no [aur],
# pocketarch-keyring to check them, android-rootfs.img and system_dlkm.img and UT's init_boot.img as
# pinned in devices/DEVICE/ut-build.sha256, plinius-kernel's kernel in zImage and boot.img (there inside
# valid AVB data) with an older plinius-kernel kept as the fallback, and the boot images and
# ramdisk with the password prompt that PocketArch Installer writes.
# A phone without a UT build (devices/DEVICE/firmware.sha256, mkimage.sh -f) differs: vendor.img and
# vendor_dlkm.img stay on its partitions (no vendor.sha256, no room for them), android-rootfs.img is
# Halium's generic one pinned in halium/N.conf, its boot.img holds the kernel of its own kernel package;
# the base halium-rebuild puts the prompt together on is the firmware's vendor_boot.img as pinned and
# init_boot.img with Halium's start ramdisk instead of the firmware's (/usr/share/pocketarch-crypt/base),
# the boot images PocketArch Installer writes carry the prompt on top; no zImage, no boot entry.
#
# Usage: tools/image-check.sh IMAGE.img
# The phone is the one the image names (image_device); DEVICE, when given, must be that one.
# Prints one line per check and exits 1 if any fails.
set -euo pipefail
given=${DEVICE:-}
. "$(dirname "$0")/lib.sh"
[[ -z $given ]] || load_supported_device

img=${1:?usage: tools/image-check.sh IMAGE.img}
[[ -f $img ]] || die "$img missing"
command -v debugfs > /dev/null || die "debugfs missing (package e2fsprogs)"
debugfs -R "stats" "$img" 2>/dev/null | grep -q "^Filesystem volume name:" ||
	die "$img is not an ext4 image (a .zst has to be unpacked first)"
made_for=$(image_device "$img")
if [[ -z $given ]]; then
	DEVICE=$made_for
	load_supported_device
fi
[[ $made_for == "$DEVICE" ]] || die "$img is made for $made_for, not for $DEVICE (DEVICE)"
# A phone that starts from its own firmware's boot images, as image/mkimage.sh tells them apart
firmware=0
[[ -f $DEVICE_DIR/firmware.sha256 ]] && firmware=1
kname=$(device_packages | grep -- '-kernel$' | head -n 1 || true)
[[ -n $kname ]] || die "devices/$DEVICE/packages names no kernel package (*-kernel)"

failed=0
pass() { echo "ok: $*"; }
fail() { echo "FAIL: $*"; failed=1; }
# check CONDITION-COMMAND... -- TEXT
check() {
	local text=${*: -1}
	if "${@:1:$#-2}"; then pass "$text"; else fail "$text"; fi
}

# Lines "mode name size" of a directory, without . and .. (nothing if it does not exist)
entries() {
	debugfs -R "ls -p \"$1\"" "$img" 2>/dev/null |
		awk -F/ 'NF >= 7 && $6 != "." && $6 != ".." { print $3, $6, $7 }'
}
# exists PATH: there is something of that name
exists() {
	local dir=${1%/*} name=${1##*/}
	entries "${dir:-/}" | awk -v n="$name" '$2 == n { found = 1 } END { exit !found }'
}
absent() { ! exists "$1"; }
content() { debugfs -R "cat \"$1\"" "$img" 2>/dev/null; }
size_of() { entries "${1%/*}" | awk -v n="${1##*/}" '$2 == n { print $3 }'; }
# empty_dir PATH: a directory without entries, or no directory at all
empty_dir() { [[ -z $(entries "$1") ]]; }
# matches PATH PIN-FILE NAME: the file has the SHA-256 that PIN-FILE gives for NAME
matches() {
	local want got
	want=$(awk -v n="$3" '$1 !~ /^#/ && $2 == n { print $1 }' "$2")
	[[ $want =~ ^[0-9a-f]{64}$ ]] || return 1
	exists "$1" || return 1
	got=$(content "$1" | sha256sum)
	[[ ${got%% *} == "$want" ]]
}

# same PATH OTHER: both files have the same content
same() {
	local a b
	exists "$1" && exists "$2" || return 1
	a=$(content "$1" | sha256sum)
	b=$(content "$2" | sha256sum)
	[[ $a == "$b" ]]
}
# boot_holds BOOT KERNEL: the partition content BOOT starts with the boot image KERNEL, and its AVB
# footer names a vbmeta block whose hash descriptor has that image's size and digest
boot_holds() {
	local tmp ok=0
	exists "$1" && exists "$2" || return 1
	tmp=$(mktemp -d)
	content "$1" > "$tmp/part"
	content "$2" > "$tmp/kernel"
	python3 -I - "$tmp/part" "$tmp/kernel" <<-'EOF' || ok=1
	import hashlib, struct, sys
	part, img = (open(p, 'rb').read() for p in sys.argv[1:3])
	assert img and part[:len(img)] == img
	footer = part[-64:]
	assert footer[:4] == b'AVBf'
	_, _, size, voff, vsize = struct.unpack_from('>IIQQQ', footer, 4)
	assert size == len(img) and voff >= len(img)
	vb = part[voff:voff + vsize]
	assert vb[:4] == b'AVB0'
	auth, _ = struct.unpack_from('>QQ', vb, 12)
	doff, dsize = struct.unpack_from('>QQ', vb, 96)
	p, end, found = 256 + auth + doff, 256 + auth + doff + dsize, 0
	while p < end:
	    tag, following = struct.unpack_from('>QQ', vb, p)
	    if tag == 2:
	        algorithm = vb[p + 24:p + 56].split(b'\0')[0].decode()
	        name_len, salt_len, digest_len = struct.unpack_from('>III', vb, p + 56)
	        q = p + 132 + name_len
	        assert struct.unpack_from('>Q', vb, p + 16)[0] == len(img)
	        want = hashlib.new(algorithm, vb[q:q + salt_len] + img).digest()
	        assert vb[q + salt_len:q + salt_len + digest_len] == want
	        found += 1
	    p += 16 + following
	assert found == 1
	EOF
	rm -rf "$tmp"
	return "$ok"
}
# kept_fallback REL KERNEL: the release REL (not KERNEL) is kept with its files and modules, as
# image/mkimage.sh puts the fallback of devices/DEVICE/fallback-kernel.sha256 there
kept_fallback() {
	local d=/var/lib/plinius-kernel/kept/$1 f
	[[ -n $1 && $1 != "$2" ]] || return 1
	for f in boot.img Image.gz system_dlkm.img modules; do exists "$d/$f" || return 1; done
}

# --- nothing of the builder ---
# The image's user: UID 32011 (image/mkimage.sh, -u names it)
user_entry=$(content /etc/passwd | awk -F: '$3 == 32011 { print; exit }')
user=${user_entry%%:*}
check eval '[[ -n $user ]]' -- "the image has its user (UID 32011)"
user_home=$(cut -d: -f6 <<< "$user_entry")
for home in /root ${user_home:+"$user_home"}; do
	check absent "$home/.ssh/authorized_keys" -- "no SSH key in $home"
	for history in .bash_history .python_history .lesshst .viminfo; do
		check absent "$home/$history" -- "no $history in $home"
	done
done
# Listings go into a variable first: grep -q stops at the first match, and with pipefail the
# SIGPIPE of debugfs behind it would count as failure (a large directory such as pacman's)
ssh_dir=$(entries /etc/ssh)
check eval '! grep -q " ssh_host_" <<< "$ssh_dir"' -- "no SSH host keys (sshd makes them on the phone)"
check eval '[[ $(size_of /etc/machine-id) == 0 ]]' -- "machine-id is there and empty"
check absent /etc/pacman.d/gnupg -- "no pacman keyring (plinius-pacman-init makes one per phone)"
check empty_dir /var/cache/pacman/pkg -- "no package cache"
shadow=$(content /etc/shadow)
for account in root ${user:+"$user"}; do
	# Locked: the password field is empty of a hash, "!" or "*" at its start
	check eval "grep -Eq '^$account:[!*][^:\$]*:' <<< \"\$shadow\"" -- "$account has no password"
done
check exists /usr/lib/systemd/system/plinius-greeter-password.path \
	-- "the phone asks for a PIN at its first start (pocketarch-greeter)"

# --- nothing of Volla's and MediaTek's alone ---
if ((firmware)); then
	# Halium's container takes them from the phone's own partitions
	for name in vendor vendor_dlkm; do
		check absent "/var/lib/lxc/android/$name.img" -- "no $name.img (it stays on the phone's partitions)"
	done
else
	pins=$(content /usr/share/plinius-boot/vendor.sha256)
	need=0
	for name in vendor vendor_dlkm; do
		check absent "/var/lib/lxc/android/$name.img" -- "no $name.img (PocketArch Installer copies it from the phone)"
		want=$(awk -v n="android/$name.img" '$1 !~ /^#/ && $2 == n { print $1 }' "$DEVICE_DIR/ut-build.sha256")
		line=$(awk -v n="$name" '$3 == n' <<< "$pins")
		check eval '[[ $want =~ ^[0-9a-f]{64}$ && ${line%% *} == "$want" && $line =~ ^[0-9a-f]{64}\ [0-9]+\ [a-z_]+$ ]]' \
			-- "vendor.sha256 names $name.img as pinned in devices/$DEVICE/ut-build.sha256"
		size=$(awk '{ print $2 }' <<< "$line")
		need=$((need + ${size:-0}))
	done
	stats=$(debugfs -R stats "$img" 2>/dev/null)
	free=$(( $(awk -F: '/^Free blocks:/ { print $2 }' <<< "$stats") * $(awk -F: '/^Block size:/ { print $2 }' <<< "$stats") ))
	# Some room beyond the two files themselves: their blocks and the journal of the copy
	check eval '(( free >= need + need / 50 + (64 << 20) ))' -- "room for vendor.img and vendor_dlkm.img"
fi

# --- everything a phone needs ---
pacman_conf=$(content /etc/pacman.conf)
ours=$(awk '/^\[/ { on = ($0 == "[pocketarch]") } on' <<< "$pacman_conf")
check eval 'grep -qx "SigLevel = Required" <<< "$ours"' -- "[pocketarch] takes signed packages only"
check eval 'grep -Eqx "Server = https://[A-Za-z0-9._:/-]+" <<< "$ours"' -- "[pocketarch] comes from an https server"
check eval '! grep -qx "\[aur\]" <<< "$pacman_conf"' -- "nothing from the AUR"
mirrorlist=$(content /etc/pacman.d/mirrorlist)
check eval 'grep -q "^Server = https://" <<< "$mirrorlist" && ! grep -Eq "^[[:space:]]*Server[[:space:]]*=[[:space:]]*http://" <<< "$mirrorlist"' \
	-- "only https mirrors of Arch Linux ARM"
installed=$(entries /var/lib/pacman/local)
check eval 'grep -Eq " pocketarch-keyring-[^ ]+-[^ ]+ " <<< "$installed"' \
	-- "pocketarch-keyring is installed"
if ((firmware)); then
	check eval '[[ $(content /var/lib/lxc/android/android-rootfs.img | sha256sum) == "$HALIUM_ROOTFS_SHA256  -" ]]' \
		-- "android-rootfs.img as pinned in halium/$DEVICE_HALIUM.conf"
	# The base of halium-rebuild in the system (image/mkimage.sh): the firmware's vendor_boot.img, and
	# its header with Halium's start ramdisk (tools/firmware-boot-files.sh), an Android boot image
	# but not the firmware's own init_boot.img, which would start Android
	base=/usr/share/pocketarch-crypt/base
	check matches "$base/vendor_boot.img" "$DEVICE_DIR/firmware.sha256" vendor_boot.img \
		-- "the firmware's vendor_boot.img as pinned in devices/$DEVICE/firmware.sha256"
	check eval 'exists "$base/init_boot.img" && [[ $(content "$base/init_boot.img" | head -c 8) == ANDROID! ]] &&
		! matches "$base/init_boot.img" "$DEVICE_DIR/firmware.sha256" init_boot.img' \
		-- "init_boot.img with Halium's start ramdisk"
	# What PocketArch Installer writes: the same with the password prompt of pocketarch-crypt, boot
	# images still, and neither the firmware's own
	for name in vendor_boot:VNDRBOOT init_boot:ANDROID!; do
		f=/usr/share/plinius-boot/${name%:*}.img
		check eval 'exists "$f" && [[ $(content "$f" | head -c 8) == "${name#*:}" ]] &&
			! matches "$f" "$DEVICE_DIR/firmware.sha256" "${name%:*}.img"' \
			-- "${name%:*}.img with the password prompt"
	done
else
	for name in android-rootfs system_dlkm; do
		check matches "/var/lib/lxc/android/$name.img" "$DEVICE_DIR/ut-build.sha256" "android/$name.img" \
			-- "$name.img as pinned in devices/$DEVICE/ut-build.sha256"
	done
	check matches /usr/share/plinius-boot/ut/init_boot.img "$DEVICE_DIR/ut-build.sha256" init_boot.img \
		-- "UT's init_boot.img as pinned in devices/$DEVICE/ut-build.sha256"
	# UT's vendor_boot.img without systempart= on its command line (tools/boot-files.sh), so no pin
	check exists /usr/share/plinius-boot/ut/vendor_boot.img -- "UT's vendor_boot.img for halium-rebuild"
	for name in vendor_boot init_boot; do
		# The ones with the password prompt of pocketarch-crypt, which PocketArch Installer writes
		check exists "/usr/share/plinius-boot/$name.img" -- "$name.img with the password prompt"
	done
fi
# The kernel: that of the phone's kernel package, the one release installed (image/mkimage.sh,
# image_kernel)
releases=$(entries /usr/lib/plinius/kernel | awk '$1 ~ /^04/ { print $2 }')
nrel=$(grep -c . <<< "$releases" || true)
check eval '[[ $nrel == 1 ]]' -- "one release of $kname installed"
kdir=/usr/lib/plinius/kernel/$(head -1 <<< "$releases")
((firmware)) || check same /usr/share/plinius-boot/zImage "$kdir/Image.gz" -- "zImage is the kernel of $kname"
check boot_holds /usr/share/plinius-boot/boot.img "$kdir/boot.img" \
	-- "boot.img holds the kernel of $kname, its AVB data valid"
if [[ -f $DEVICE_DIR/fallback-kernel.sha256 ]]; then
	previous=$(content /var/lib/plinius-kernel/previous)
	check kept_fallback "$previous" "${kdir##*/}" -- "an older $kname kept as the fallback"
fi
((firmware)) || check exists /usr/share/plinius-boot/initrd.cpio.gz -- "initrd.cpio.gz for a boot entry"
# The paths the services' sandboxes need (tools/unit-paths.py): a missing one stops the service
# at every start of a newly installed phone (status 226/NAMESPACE)
units=$(mktemp -d)
trap 'rm -rf "$units"' EXIT
mkdir -p "$units/usr/lib/systemd" "$units/etc/systemd" "$units/usr/lib" "$units/etc"
# debugfs cannot hand the files to their owners as an ordinary user and says so: only noise
for dir in /usr/lib/systemd/system /usr/lib/systemd/user /etc/systemd/system /etc/systemd/user \
	/usr/lib/tmpfiles.d /etc/tmpfiles.d; do
	debugfs -R "rdump \"$dir\" \"$units${dir%/*}\"" "$img" > /dev/null 2>&1 || true
done
unit_paths=$(python3 -I "$VOLLA_DIR/tools/unit-paths.py" "$units") || die "tools/unit-paths.py failed"
missing=
while read -r unit path; do
	[[ -n $path ]] || continue
	exists "$path" || missing+=${missing:+, }"$path ($unit)"
done <<< "$unit_paths"
if [[ -z $missing ]]; then
	pass "every path the services' sandboxes need is there"
else
	fail "every path the services' sandboxes need is there: missing $missing"
fi

if ((failed)); then
	echo "$img must not be offered for download" >&2
	exit 1
fi
msg "$img can be offered for download"
