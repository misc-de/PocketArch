# Shared paths and helper functions for the build scripts (sourced, not executed).
# Everything runs without root: user namespace (unshare --map-auto) + qemu-binfmt.
# ARCH selects the target (aarch64 default, x86_64 for the KVM preview); MIRRORS, PHONE_MIRRORS and
# SIGN_GNUPG can be overridden from the environment.

VOLLA_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PKGBUILDS=$VOLLA_DIR/pkgbuilds
BUILD=$VOLLA_DIR/build
DOWNLOADS=$BUILD/downloads
# Sources (git clones, tarballs) of all PKGBUILDs, architecture independent (makepkg SRCDEST)
SRCCACHE=$BUILD/cache/sources
# Signing key of the [pocketarch] repo (tools/keygen.sh), deliberately outside build/:
# build/ can be deleted, the key cannot be replaced (devices trust only this key)
SIGN_GNUPG=${SIGN_GNUPG:-$HOME/.local/share/plinius/gnupg}
# Published repo [pocketarch], one subdirectory per architecture (tools/publish.sh)
PUBREPO=$BUILD/repo/plinius
# What every download from these scripts says it is (curl -A; pacman in the chroots through
# HTTP_USER_AGENT, see in_chroot)
USER_AGENT="Plinius Arch Linux"

# Channels of [pocketarch] (doc/packaging.md, "Channels"): beta gets every published state,
# stable only what tools/release.sh takes over from beta after testing. Both carry the repo
# name [pocketarch], so a device switches by its Server line alone. Stable stays at the top level,
# where the devices installed before the channels point.
# Prints the directory of channel $1 below the repo root $2 (local $PUBREPO or the server path)
channel_dir() {
	case $1 in
		stable) echo "$2/$ARCH" ;;
		beta) echo "$2/beta/$ARCH" ;;
		*) die "unknown channel: $1" ;;
	esac
}

# Prints "name version" for every package in the database $1, sorted by name
db_versions() {
	bsdtar -xOf "$1" '*/desc' | awk '
		/^%NAME%$/ { getline; name = $0 }
		/^%VERSION%$/ { getline; print name, $0 }' | LC_ALL=C sort -k1,1
}

# repo_send_filter DIR: rsync filter rules for sending the local repo DIR to a build host: its
# databases and what plinius-local.db.tar.gz names (the newest build of each package, with its
# signature). The older builds repo-add left next to them no build needs; they stay here.
repo_send_filter() {
	local db=$1/plinius-local.db.tar.gz
	echo "+ /plinius-local.*"
	if [[ -f $db ]]; then
		bsdtar -xOf "$db" '*/desc' | awk '/^%FILENAME%$/ { getline; print "+ /" $0; print "+ /" $0 ".sig" }'
	fi
	echo "- *"
}

# android_image_missing DB DIR: true when the database DB holds pocketarch-waydroid, which sets
# Android up from the channel's image only, but the channel DIR has no Android image
# (android.json, tools/publish-android.sh): phones of that channel could not set Android up
android_image_missing() {
	# (not grep -q: it closes the pipe at the first match, and db_versions would fail on it)
	[[ ! -f $2/android.json ]] && db_versions "$1" | grep '^pocketarch-waydroid ' > /dev/null
}

# Prints the number of parallel compile jobs. A machine with a battery is a notebook: from 20:00
# to 06:00 it builds with 80 % of its threads to keep the fans down. A build host always uses all.
build_jobs() {
	local threads hour bat
	threads=$(nproc)
	hour=$(date +%H)
	hour=$((10#$hour))
	for bat in /sys/class/power_supply/BAT*; do
		if [[ -e $bat ]] && (( hour >= 20 || hour < 6 )); then
			threads=$(( threads * 80 / 100 ))
			break
		fi
	done
	echo $(( threads > 0 ? threads : 1 ))
}

# Our repo is [pocketarch]: a published channel DIR holds its database as pocketarch.db.tar.gz and
# pocketarch.files.tar.gz with their signatures, and the links pacman fetches (pocketarch.db, …).
# Phones set up while the repo was [plinius] ask for plinius.db and plinius.stamp until their
# update renames the section (plinius-repo-rename in pocketarch-software): those names link to the
# same files, a channel still published under the old names is converted. Only files that are
# there get links. Run it once the database is in place (write_stamp runs it too).
# Usage: repo_names DIR
repo_names() {
	local d=$1 f
	[[ -d $d ]] || return 0
	for f in db.tar.gz db.tar.gz.sig files.tar.gz files.tar.gz.sig stamp stamp.sig; do
		[[ -f $d/plinius.$f && ! -L $d/plinius.$f ]] || continue
		if [[ -e $d/pocketarch.$f ]]; then
			rm -f -- "$d/plinius.$f"
		else
			mv -f -- "$d/plinius.$f" "$d/pocketarch.$f"
		fi
	done
	# The links of the old layout (plinius.db → plinius.db.tar.gz) point to the new files from here
	local link
	for link in db db.sig files files.sig; do
		f=${link/db/db.tar.gz}
		f=${f/files/files.tar.gz}
		[[ -e $d/pocketarch.$f ]] || continue
		ln -sfn "pocketarch.$f" "$d/pocketarch.$link"
		ln -sfn "pocketarch.$f" "$d/plinius.$link"
	done
	for f in stamp stamp.sig; do
		[[ ! -e $d/pocketarch.$f ]] || ln -sfn "pocketarch.$f" "$d/plinius.$f"
	done
}

# published_db DIR: the database file of the channel DIR, under its new name or, before repo_names
# converted DIR, under the old one; prints nothing when DIR has none
published_db() {
	local f
	for f in "$1/pocketarch.db.tar.gz" "$1/plinius.db.tar.gz"; do
		if [[ -f $f ]]; then
			echo "$f"
			return
		fi
	done
}

# Signs the freshness stamp of a published channel (doc/packaging.md, "The stamp"): DIR/pocketarch.stamp
# says which channel this is, since when, and which database it vouches for: the SHA-256 of the
# file pocketarch.db links to (pocketarch.db.tar.gz, what pacman downloads as pocketarch.db) and of
# its signature. pocketarch.stamp.sig is signed with the repo key; plinius.stamp links to it
# (repo_names). Devices (plinius-repo-stamp in pocketarch-software) compare it with the database
# pacman fetched: a server that hands out an old database (devices would never hear of updates
# again), beta's on the stable path, or a stamp without its database is noticed. A channel with an
# Android image (android.json, see tools/publish-android.sh) has it named too, by its SHA-256
# (plinius-repo-stamp android). Run it after the database is in place. Needs the passphrase.
# Usage: write_stamp CHANNEL DIR FINGERPRINT
write_stamp() {
	local stamp=$2/pocketarch.stamp db sig
	repo_names "$2"
	db=$(readlink -f -- "$2/pocketarch.db") && [[ -f $db ]] || die "write_stamp: no database $2/pocketarch.db"
	sig=$(readlink -f -- "$2/pocketarch.db.sig") && [[ -f $sig ]] || die "write_stamp: no signature $2/pocketarch.db.sig"
	printf 'channel=%s\ntime=%s\ndb=%s\ndb_sha256=%s\nsig_sha256=%s\n' "$1" "$(date +%s)" "${db##*/}" \
		"$(sha256sum < "$db" | cut -d' ' -f1)" "$(sha256sum < "$sig" | cut -d' ' -f1)" > "$stamp.part"
	if [[ -f $2/android.json ]]; then
		printf 'android=android.json\nandroid_sha256=%s\n' "$(sha256sum < "$2/android.json" | cut -d' ' -f1)" >> "$stamp.part"
	fi
	rm -f "$stamp.sig.part"
	GNUPGHOME=$SIGN_GNUPG gpg --batch --yes --quiet --local-user "$3" --detach-sign --no-armor \
		-o "$stamp.sig.part" "$stamp.part"
	mv -f "$stamp.sig.part" "$stamp.sig"
	mv -f "$stamp.part" "$stamp"
	repo_names "$2"
}

# Prints the fingerprint of the signing key; prints nothing if there is no key
sign_key() {
	[[ -d $SIGN_GNUPG ]] || return 0
	GNUPGHOME=$SIGN_GNUPG gpg --batch --list-secret-keys --with-colons 2>/dev/null |
		awk -F: '$1 == "fpr" { print $10; exit }'
}

# The phone an image is made for: a directory in devices/ (devices/README.md). Only the tools that
# depend on the phone read it, with load_device.
DEVICE=${DEVICE:-ansuz}

# load_device: the description of $DEVICE: DEVICE_DIR (its directory), what its device.conf sets and
# what halium/ says about its Halium generation
load_device() {
	[[ $DEVICE =~ ^[a-z0-9]+$ && -f $VOLLA_DIR/devices/$DEVICE/device.conf ]] ||
		die "unknown device: $DEVICE (tools/devices.sh lists them)"
	DEVICE_DIR=$VOLLA_DIR/devices/$DEVICE
	. "$DEVICE_DIR/device.conf"
	[[ -f $VOLLA_DIR/halium/$DEVICE_HALIUM.conf ]] ||
		die "devices/$DEVICE/device.conf: no halium/$DEVICE_HALIUM.conf"
	. "$VOLLA_DIR/halium/$DEVICE_HALIUM.conf"
}

# load_supported_device: load_device for what needs a finished port (files pinned, packages named)
load_supported_device() {
	load_device
	[[ $DEVICE_STATUS == supported ]] || die "$DEVICE_NAME ($DEVICE) is $DEVICE_STATUS, there is no image for it yet"
	[[ -f $DEVICE_DIR/packages ]] || die "devices/$DEVICE/packages missing"
}

# image_device IMAGE: the phone an image of image/mkimage.sh is made for, the name it carries in
# /usr/share/plinius-boot/device (read with debugfs, nothing mounted). An image without that file was
# made for the Plinius, before there was a second phone (PocketArch Installer reads it the same way).
image_device() {
	local d
	d=$(debugfs -R 'cat /usr/share/plinius-boot/device' "$1" 2>/dev/null) || d=
	echo "${d:-ansuz}"
}

# device_packages: the packages only $DEVICE gets (devices/$DEVICE/packages), one per line
device_packages() {
	sed 's/#.*//' "$DEVICE_DIR/packages" | awk 'NF { print $1 }'
}

# Target architecture: aarch64 (device, default) or x86_64 (fast KVM preview only).
# Each architecture has its own build chroot, local repo and pacman cache.
ARCH=${ARCH:-aarch64}
case $ARCH in
	aarch64)
		CHROOT=$BUILD/chroot/root
		LOCALREPO=$BUILD/repo/local
		PKGCACHE=$BUILD/cache/pacman
		KEYRING=archlinuxarm
		# Directly from ALARM's mirrors (doc/packaging.md).
		# Several, because individual mirrors hang now and then; pacman then tries the next one.
		# These are all of ALARM's with a valid certificate (Germany, Florida, California): its
		# databases are unsigned, and over http anyone on the way, e.g. on the same Wi-Fi, could
		# swap them for old ones (updates held back). Packages are signed either way.
		PHONE_MIRRORS=${PHONE_MIRRORS:-"https://de3.mirror.archlinuxarm.org https://fl.us.mirror.archlinuxarm.org https://ca.us.mirror.archlinuxarm.org"}
		MIRRORS=${MIRRORS:-$PHONE_MIRRORS}
		MIRROR_PATH='$arch/$repo'
		;;
	x86_64)
		CHROOT=$BUILD/chroot-x86_64/root
		LOCALREPO=$BUILD/repo/local-x86_64
		PKGCACHE=$BUILD/cache/pacman-x86_64
		KEYRING=archlinux
		MIRRORS=${MIRRORS:-"https://geo.mirror.pkgbuild.com https://mirror.rackspace.com/archlinux https://ftp.fau.de/archlinux"}
		MIRROR_PATH='$repo/os/$arch'
		;;
	*)
		echo "Error: ARCH=$ARCH not supported (aarch64, x86_64)" >&2
		exit 1
		;;
esac
MIRROR=${MIRRORS%% *}

# Prints the pacman mirrorlist for $MIRRORS
mirrorlist() {
	local m
	for m in $MIRRORS; do echo "Server = $m/$MIRROR_PATH"; done
}

# Prints the mirrorlist an image gets: $PHONE_MIRRORS, not what the build chroot has. Only https: a
# phone updates in any network (pocketarch-https-mirrors in pocketarch-software brings the list to
# phones that have an older one)
phone_mirrorlist() {
	local m
	for m in $PHONE_MIRRORS; do
		[[ $m == https://* ]] || die "PHONE_MIRRORS: $m is not https"
	done
	MIRRORS=$PHONE_MIRRORS mirrorlist
}

# drop_aur CONF: the pacman.conf CONF without the [aur] section ALARM's pacman brings: nothing of a
# build or an image comes from the AUR; on the phone it stays off until the owner turns it on in
# Settings (plinius-pkg aur-enable)
drop_aur() {
	sed -i '/^\[aur\]/,/^\[/{/^\[aur\]/d;/^\[/!d}' "$1"
}

# trust_local_key ROOT KEYDIR: packages fetched from [pocketarch] (tools/repo-fetch.sh) come with
# their signatures into the local repo, and pacman checks every signature there is ([plinius-local]
# is SigLevel = Optional). When ROOT/repo holds any, the keyring of the chroot ROOT takes the
# repository key of KEYDIR (pkgbuilds/pocketarch-keyring), as a phone does. For an overlay: the
# key goes with it. Runs in ns_run (in_chroot).
# gpg-agent, which --lsign-key needs, gets its socket on a tmpfs: gpg takes /run/user/0 over its
# home when that exists. In its home, /etc/pacman.d/gnupg, the sockets of pacman-key --init are
# left; through fuse-overlayfs (a build host whose kernel allows no overlay of its own) the agent
# could neither remove nor reuse them ("Address already in use"), and every build stopped there.
trust_local_key() {
	local r=$1 keydir=$2 fpr
	compgen -G "$r/repo/*.sig" > /dev/null || return 0
	cp "$keydir/plinius.gpg" "$r/tmp/plinius.gpg"
	mkdir -p "$r/run/user"
	mount -t tmpfs -o mode=0755 tmpfs "$r/run/user"
	mkdir -m 0700 "$r/run/user/0"
	in_chroot "$r" pacman-key --add /tmp/plinius.gpg > /dev/null
	while IFS=: read -r fpr _; do
		if [[ $fpr =~ ^[0-9A-F]{40}$ ]]; then in_chroot "$r" pacman-key --lsign-key "$fpr" > /dev/null; fi
	done < "$keydir/plinius-trusted"
}

# repo_db_name URL: the name of our repo's database at the channel URL: pocketarch, or plinius on
# a server where nothing was published since the repo was renamed (only plinius.db there)
repo_db_name() {
	if curl -fsSI -A "$USER_AGENT" --retry 3 --retry-delay 2 -o /dev/null "$1/pocketarch.db" 2>/dev/null; then
		echo pocketarch
	else
		echo plinius
	fi
}

# die: print an error and exit; msg: progress message (both to stderr)
die() { echo "Error: $*" >&2; exit 1; }
msg() { echo "==> $*" >&2; }

# repo_key KEYDIR KBX: the repository key KEYDIR/plinius.gpg as the gpgv keyring KBX, once it is
# the trusted one (KEYDIR/plinius-trusted) and not revoked (KEYDIR/plinius-revoked); prints its
# fingerprint for repo_verify. gpg works in $GNUPGHOME, which the caller sets to an empty
# directory of its own: nothing of the user's GnuPG setup is read or changed.
repo_key() {
	local keyring=$1/plinius.gpg trusted=$1/plinius-trusted revoked=$1/plinius-revoked fpr
	gpg --batch --quiet --dearmor -o "$2" < "$keyring" || die "cannot read the key in $keyring"
	fpr=$(gpg --batch --with-colons --show-keys "$keyring" | awk -F: '$1 == "fpr" { print $10; exit }')
	grep -q "^$fpr:" "$trusted" || die "the key in $keyring is not the trusted one in $trusted"
	[[ ! -f $revoked ]] || ! grep -qi "^$fpr:" "$revoked" || die "the key in $keyring is revoked ($revoked)"
	echo "$fpr"
}

# repo_verify FILE KBX FPR: the detached signature FILE.sig must be made by the key FPR in KBX
repo_verify() {
	gpgv --status-fd 1 --keyring "$2" "$1.sig" "$1" 2>/dev/null |
		awk -v fpr="$3" '$1 == "[GNUPG:]" && $2 == "VALIDSIG" && ($3 == fpr || $NF == fpr) { ok = 1 }
			END { exit !ok }'
}

# Checks that the host can run the build: user namespaces with subordinate IDs and, for
# aarch64, a qemu binfmt handler usable inside a chroot.
check_host() {
	unshare --map-auto --map-root-user true 2>/dev/null ||
		die "user namespaces with --map-auto not possible (check /etc/subuid)"
	# On an aarch64 host (the device itself) the chroot runs natively, without qemu
	[[ $ARCH == aarch64 && $(uname -m) != aarch64 ]] || return 0
	local f=/proc/sys/fs/binfmt_misc/qemu-aarch64
	[[ -r $f ]] || die "qemu-aarch64 binfmt missing (package qemu-user-static-binfmt)"
	# F = interpreter is opened at registration time, otherwise qemu does not work in the chroot
	grep -q '^flags: .*F' "$f" || die "qemu-aarch64 binfmt without F flag"
}

# overlay_mount LOWER UPPER WORK MERGED: LOWER overlaid by UPPER at MERGED, as namespace root.
# The kernel's own overlay where it allows one in a user namespace (5.11 and later); an older
# kernel, such as the vendor kernel of an aarch64 phone used as build host, through fuse-overlayfs.
overlay_mount() {
	local err
	# userxattr: without it, rmdir on a directory of the lower layer fails with EIO in an
	# unprivileged overlay (kernel 7.2), and pacman leaves half-removed entries in its database
	err=$(mount -t overlay overlay -o "userxattr,lowerdir=$1,upperdir=$2,workdir=$3" "$4" 2>&1) && return
	command -v fuse-overlayfs >/dev/null ||
		die "the kernel allows no overlay here (${err:-mount failed}) and fuse-overlayfs is missing"
	# allow_other: makepkg runs as the chroot's builder, not as the namespace root that mounts
	fuse-overlayfs -o "allow_other,lowerdir=$1,upperdir=$2,workdir=$3" "$4"
}

# ns_run SCRIPT [ARGS...]
# Runs a bash script as namespace root (own mount and PID namespace; everything mounted
# disappears with it). ARGS become $1... of the script. The script can use the helpers
# chroot_mounts, install_root, image_first_boot and in_chroot defined below, and die, msg,
# overlay_mount, drop_aur and trust_local_key from this file.
ns_run() {
	local script=$1; shift
	mkdir -p "$PKGCACHE"
	PKGCACHE=$PKGCACHE KEYRING=$KEYRING unshare --map-auto --map-root-user --mount --pid --fork --kill-child -- \
		/bin/bash -euo pipefail -c "
			$(declare -f die msg overlay_mount drop_aur trust_local_key)
			# Prepares \$r as a chroot: dev/proc/sys/tmp, shared pacman cache, host resolv.conf
			chroot_mounts() {
				local r=\$1
				mount --bind \"\$r\" \"\$r\"   # pacman needs / to be a mount point (CheckSpace)
				mount --rbind /dev \"\$r/dev\"
				mount -t proc proc \"\$r/proc\"
				mount --rbind /sys \"\$r/sys\"
				mount -t tmpfs tmpfs \"\$r/tmp\"
				mkdir -p \"\$r/var/cache/pacman/pkg\"
				mount --bind \"\$PKGCACHE\" \"\$r/var/cache/pacman/pkg\"
				rm -f \"\$r/etc/resolv.conf\"
				cp -L /etc/resolv.conf \"\$r/etc/resolv.conf\"
			}
			# Replacement for pacstrap: pacstrap and arch-chroot mount a fresh sysfs,
			# which is not allowed in a user namespace without its own network namespace.
			# Installs into \$r\$t (seen from inside the build chroot \$r: \$t).
			install_root() {
				local r=\$1 t=\$2; shift 2
				mkdir -p \"\$r\$t\"/{dev,proc,sys,tmp,etc,var/lib/pacman,var/cache/pacman/pkg}
				mount --rbind /dev \"\$r\$t/dev\"
				mount -t proc proc \"\$r\$t/proc\"
				mount --rbind /sys \"\$r\$t/sys\"
				mount -t tmpfs tmpfs \"\$r\$t/tmp\"
				# base does not pull in the ALARM keyring (on Arch x86_64 it does, no harm)
				# Use the build chroot's cache (= PKGCACHE) so nothing ends up in the image
				in_chroot \"\$r\" pacman -r \"\$t\" --cachedir /var/cache/pacman/pkg \
					-Sy --noconfirm --needed \"\$KEYRING-keyring\" \"\$@\"
				in_chroot \"\$r\$t\" pacman-key --init
				in_chroot \"\$r\$t\" pacman-key --populate \"\$KEYRING\"
			}
			# Leaves out of the image at \$1/target what each device must create for itself on its
			# first start: the pacman keyring (plinius-pacman-init.service) and the machine ID.
			# systemd writes a new ID into an empty machine-id. Empty, not missing and not
			# \"uninitialized\": those make it a first boot (machine-id(5)), on which systemd enables
			# what the presets name (systemd-resolved, systemd-homed, networkd-wait-online …) and
			# systemd-firstboot asks for time zone and root password on the console.
			image_first_boot() {
				local r=\$1 t=\$1/target
				rm -rf \"\$t/etc/pacman.d/gnupg\"
				install -m644 \"$VOLLA_DIR/image/plinius-pacman-init.service\" \"\$t/etc/systemd/system/\"
				in_chroot \"\$r\" systemctl --root=/target enable plinius-pacman-init.service
				: > \"\$t/etc/machine-id\"
			}
			# Runs a command in chroot \$1 with a clean environment
			in_chroot() {
				local r=\$1; shift
				chroot \"\$r\" /usr/bin/env -i HOME=/root LANG=C.UTF-8 TERM=dumb HTTP_USER_AGENT=\"$USER_AGENT\" \
					PATH=/usr/local/sbin:/usr/local/bin:/usr/bin \"\$@\"
			}
			$script" ns_run "$@"
}

# Deletes directories containing files owned by mapped UIDs (not removable as the host user).
ns_rm() {
	unshare --map-auto --map-root-user rm -rf -- "$@"
}

# pkg_info DIR: what the PKGBUILD in pkgbuilds/DIR (or in DIR, a path with a slash) says, one item
# per line:
#   base NAME (what the package it makes from its debugging symbols is named after), name NAME
#   (each package it makes), version V, arch A (each), install FILE (its install script), dep NAME
#   (each dependency, without its version), cross (built for aarch64 in the x86_64 chroot), src FILE (each local
#   source file), dl FILE (the file name of each http, https or ftp download: NAME of "NAME::URL", else the
#   URL's last part). Read in a clean environment; a PKGBUILD that does not load stops the run.
pkg_info() {
	local dir=$1
	[[ $dir == */* ]] || dir=$PKGBUILDS/$dir
	(cd "$dir" && env -i PATH=/usr/bin:/bin CARCH="$ARCH" bash -c '
		set -e
		source ./PKGBUILD >/dev/null
		echo "base ${pkgbase:-${pkgname[0]}}"
		for n in "${pkgname[@]}"; do echo "name $n"; done
		[[ -z ${install:-} ]] || echo "install $install"
		echo "version ${epoch:+$epoch:}$pkgver-$pkgrel"
		for a in "${arch[@]}"; do echo "arch $a"; done
		for d in "${depends[@]}" "${makedepends[@]}" "${checkdepends[@]}"; do echo "dep $d"; done
		for n in "${pkgname[@]}"; do
			declare -F "package_$n" >/dev/null || continue
			declare -f "package_$n" | grep -oE "(^|[^a-z])depends=\([^)]*\)" |
				sed -E "s/.*depends=\(//; s/\)$//" | tr " " "\n" | tr -d "\"'\''" |
				grep -v "^$" | sed "s/^/dep /" || true
		done
		for s in "${source[@]}"; do
			if [[ $s == *://* ]]; then
				# Downloads only: a VCS source (git+https://...) is a mirror in SRCDEST
				u=${s#*::}
				if [[ $u == http://* || $u == https://* || $u == ftp://* ]]; then
					[[ $s == *::* ]] && echo "dl ${s%%::*}" || echo "dl ${u##*/}"
				fi
				continue
			fi
			echo "src ${s#*::}"
		done
		grep -qx "# plinius-build: cross" PKGBUILD && echo cross || true
	') || die "${dir#"$VOLLA_DIR/"}/PKGBUILD does not load"
}

# pkg_files DIR: the package files a build of pkgbuilds/DIR makes, one "FILE NAME VERSION ARCH" a
# line, FILE without its extension (.pkg.tar.xz or .pkg.tar.zst, as the chroot packs): every
# package of the PKGBUILD, and the one with the debugging symbols that options=(debug) adds, which
# need not be there. A PKGBUILD that is not made for $ARCH, or whose names could mean another file
# or a pattern, stops the run.
pkg_files() {
	local info version arch n
	info=$(pkg_info "$1") || return
	version=$(awk '$1 == "version" { print $2 }' <<< "$info")
	arch=$(awk -v a="$ARCH" '$1 == "arch" && ($2 == a || $2 == "any") { print $2; exit }' <<< "$info")
	[[ -n $arch ]] || die "pkgbuilds/$1 is not made for $ARCH"
	while read -r n; do
		[[ $n =~ ^[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]*$ && $version =~ ^[a-zA-Z0-9:._+~]+-[0-9.]+$ ]] ||
			die "pkgbuilds/$1: odd name or version: $n $version"
		echo "$n-$version-$arch $n $version $arch"
	done < <(awk '$1 == "name" { print $2 } $1 == "base" { print $2 "-debug" }' <<< "$info")
}

# package_ok FILE NAME VERSION ARCH INSTALL: true when FILE is the package its name says: a regular
# file (no link) whose one .PKGINFO names NAME, VERSION and ARCH, each once, and whose install
# script, which runs as root on every phone, is the file INSTALL (empty: it must have none). Says
# what is wrong. It says nothing about the files in the package.
package_ok() {
	local f=$1 list info key want
	[[ -f $f && ! -L $f ]] || { msg "${f##*/} is no regular file"; return 1; }
	list=$(bsdtar -tf "$f" 2>/dev/null) || { msg "${f##*/} is no readable package"; return 1; }
	[[ $(grep -cE '^(\./)*\.PKGINFO$' <<< "$list") == 1 ]] || { msg "${f##*/} has not exactly one .PKGINFO"; return 1; }
	info=$(bsdtar -xOqf "$f" .PKGINFO 2>/dev/null | tr -d '\0') || { msg "${f##*/}: .PKGINFO is not readable"; return 1; }
	for key in "pkgname $2" "pkgver $3" "arch $4"; do
		want=${key#* } key=${key%% *}
		[[ $(sed -nE "s/^[[:space:]]*$key[[:space:]]*=[[:space:]]*//p" <<< "$info") == "$want" ]] ||
			{ msg "${f##*/}: its .PKGINFO does not say $key = $want"; return 1; }
	done
	if grep -qE '^(\./)*\.INSTALL$' <<< "$list"; then
		[[ -n $5 ]] && bsdtar -xOf "$f" .INSTALL 2>/dev/null | cmp -s - "$5" ||
			{ msg "${f##*/}: its install script is not the one of the tree"; return 1; }
	elif [[ -n $5 && $2 != *-debug ]]; then
		# makepkg gives none to the package with the debugging symbols
		msg "${f##*/}: the install script of the tree is missing"
		return 1
	fi
}

# pkg_copy_excludes DIR: the files and directories git ignores in DIR (downloaded sources, bare
# source mirrors, caches), one "./PATH" a line for tar --exclude-from, without those the PKGBUILD
# names as local sources or as the file of a download: makepkg takes such a file next to the
# PKGBUILD before it downloads (tools/kernel-source.sh packs the kernel source there while its
# repository is private). makepkg fetches the others into SRCDEST again; copied along, they made
# every build of plinius-kernel copy gigabytes of old source archives. Nothing outside a checkout.
pkg_copy_excludes() {
	local dir=$1 f
	local -A keep=()
	git -C "$dir" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
	while read -r f; do keep[$f]=1; done < <(pkg_info "$dir" | awk '$1 == "src" || $1 == "dl" { print $2 }')
	while IFS= read -r -d '' f; do
		f=${f%/}
		[[ -n ${keep[$f]:-} ]] || printf './%s\n' "$f"
	done < <(git -C "$dir" ls-files -z --others --ignored --exclude-standard --directory -- .)
}

# tree_copy_excludes: pkg_copy_excludes of every package with such files, as "/pkgbuilds/PKG/PATH"
# a line for rsync --exclude-from (anchored at the tree); a directory below pkgbuilds/ that git
# ignores as a whole is left out whole. Nothing outside a checkout.
tree_copy_excludes() {
	local f pkg
	local -A seen=()
	git -C "$PKGBUILDS" rev-parse --is-inside-work-tree >/dev/null 2>&1 || return 0
	while IFS= read -r -d '' f; do
		pkg=${f%%/*}
		[[ -z ${seen[$pkg]:-} ]] || continue
		seen[$pkg]=1
		if [[ $f == "$pkg/" || ! -f $PKGBUILDS/$pkg/PKGBUILD ]]; then
			printf '/pkgbuilds/%s/\n' "$pkg"
		else
			pkg_copy_excludes "$PKGBUILDS/$pkg" | sed "s|^\./|/pkgbuilds/$pkg/|"
		fi
	done < <(git -C "$PKGBUILDS" ls-files -z --others --ignored --exclude-standard --directory -- .)
}
