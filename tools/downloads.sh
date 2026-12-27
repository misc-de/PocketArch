#!/bin/bash
# Prepares and uploads the downloads of the web server (doc/image.md, download): the images
# under images/, which PocketArch Installer finds through a latest.json per phone, and PocketArch Installer
# itself under downloads/. Everything is put together in build/downloads first, as the server will have it.
# The Plinius's image is indexed by images/latest.json, where every PocketArch Installer looks for it;
# another phone's by images/CODENAME/latest.json, its images beside it (PocketArch Installer 0.56 on).
#
#   tools/downloads.sh image IMAGE.img [VERSION]
#       Checks the image (tools/image-check.sh) and boots it in QEMU (image/test-image.sh;
#       IMAGE_BOOT_TEST=off leaves that out and says so), packs it with zstd and writes the
#       latest.json of the phone it is made for (image_device):
#       {"version", "url", "size", "sha256", "device", "signed"} as PocketArch Installer reads it
#       (latest_image), signed in latest.json.sig, and IMAGE.img.zst.sha256 for a look by hand
#       (doc/image.md says how to check the signature by hand). VERSION defaults to the date. The image that
#       latest.json named before stays as the previous one, older ones leave.
#   tools/downloads.sh app FILE...
#       Puts PocketArch Installer under downloads/, from its release (tools/flatpak.sh --release of
#       pocketarch-installer): the Flatpak as eu.pocketarch.Installer-x86_64.flatpak (one whose name ends in
#       aarch64.flatpak as eu.pocketarch.Installer-aarch64.flatpak) and the archive as
#       pocketarch-installer.tar.gz, the names the homepage links, each also under its own name and with
#       a .sha256. The homepage offers the archive and names the Flatpaks below it. For the
#       archive app.json says {"version", "url", "size", "sha256", "signed"} as latest.json does for the
#       image, signed in app.json.sig; the version is the newest release in the archive's metainfo. Its url is the
#       archive under the name with that version, pocketarch-installer-VERSION.tar.gz, which no later
#       release overwrites: whoever read app.json before an upload still gets the archive its
#       size and SHA-256 belong to, while pocketarch-installer.tar.gz already is the next one.
#   tools/downloads.sh sign
#       Signs every latest.json and the app.json in build/downloads anew, each with the time of now:
#       after a signature that failed, and at least every 150 days while no new image comes
#       (PocketArch Installer takes no latest.json signed more than 180 days ago).
#   DOWNLOAD_TARGET=user@host:/var/www/plinius [DOWNLOAD_SSH_PORT=22] tools/downloads.sh upload [images|app]
#       Images first, latest.json after them (a phone's PC never finds a latest.json whose image
#       is not there yet), then the images latest.json no longer names leave, one phone after the
#       other; the screenshots in images/ and the phones not prepared here are not touched. Then
#       downloads/. "images" or "app" uploads only that part; without one, whatever build/downloads
#       holds. Before the images it reads the server's latest.json of each phone: when one names a
#       newer image than build/downloads (an image uploaded from elsewhere, or after this folder was
#       prepared), it stops before anything is sent, since the upload would put the older image back
#       and remove the newer one. Nothing goes up without a good signature either.
#
# Signatures: detached, by the repository key (tools/keygen.sh), as tools/publish.sh signs; gpg asks
# for its passphrase. The web server has no key: whoever takes it over can offer no image of his own,
# and the "device" and "signed" in the signed file keep him from offering another phone's or an old one.
#
# DOWNLOAD_URL (default https://dl.pocketarch.eu) is where the server is reached: PocketArch Installer
# takes only an image on the server of latest.json itself. ZSTD_LEVEL (default 15) is the
# compression level; no --long, so the window stays within what Python's zstd unpacks by
# default (PocketArch Installer unpacks with compression.zstd).
set -euo pipefail
. "$(dirname "$0")/lib.sh"

out=$BUILD/downloads
base=${DOWNLOAD_URL:-https://dl.pocketarch.eu}
[[ $base =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || die "DOWNLOAD_URL must be https://host: $base"

# The name rule of PocketArch Installer (IMAGE_NAME_RE), for the packed file
name_ok() { [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,99}\.img\.zst$ ]]; }

# index_of CODENAME: the folder below images/ that holds the phone's latest.json and images, with
# a slash at its end; nothing for the Plinius, whose index is images/latest.json
index_of() {
	[[ $1 == ansuz ]] || echo "$1/"
}

# The folders below $out/images that hold a latest.json, as index_of names them (one empty line for
# the Plinius's), the Plinius first
indexes() {
	local f
	[[ ! -f $out/images/latest.json ]] || echo ""
	for f in "$out"/images/*/latest.json; do
		[[ -f $f ]] || continue
		f=${f%/latest.json}
		echo "${f##*/}/"
	done
}

# Prints the file name latest.json in $1 points at, if there is one
named_image() {
	[[ -f $1/latest.json ]] || return 0
	python3 -I -c 'import json, os, sys, urllib.parse
print(os.path.basename(urllib.parse.urlsplit(json.load(open(sys.argv[1]))["url"]).path))' "$1/latest.json"
}

# index_json VERSION URL SIZE SHA256 [CODENAME]: the text of a latest.json or app.json
index_json() {
	python3 -I -c 'import json, sys
version, url, size, sha, *device = sys.argv[1:]
data = {"version": version, "url": url, "size": int(size), "sha256": sha}
if device:
    data["device"] = device[0]
json.dump(data, sys.stdout, indent=2)
print()' "$@"
}

# The signing key, before any work that would be for nothing without it
need_key() {
	fpr=$(sign_key)
	[[ -n $fpr ]] || die "no signing key in $SIGN_GNUPG, run tools/keygen.sh first"
	grep -q "^$fpr:" "$PKGBUILDS/pocketarch-keyring/plinius-trusted" || die "pocketarch-keyring does not contain the key $fpr"
}

# verified FILE: FILE.sig is a good signature by the repository key, as PocketArch Installer checks it
verified() {
	local tmp key ok=1
	[[ -f $1 && -f $1.sig ]] || return 1
	tmp=$(mktemp -d)
	if key=$(GNUPGHOME=$tmp repo_key "$PKGBUILDS/pocketarch-keyring" "$tmp/key.kbx") &&
		GNUPGHOME=$tmp repo_verify "$1" "$tmp/key.kbx" "$key"; then ok=0; fi
	command rm -rf -- "$tmp"
	return "$ok"
}

# sign_index FILE [CODENAME]: gives FILE the time of now as "signed" (and CODENAME as "device") and
# signs it. The two are replaced together at the end; a passphrase not given leaves both as they were.
sign_index() {
	local f=$1
	python3 -I -c 'import json, sys, time
with open(sys.argv[1], encoding="utf-8") as f:
    data = json.load(f)
if sys.argv[2:]:
    data["device"] = sys.argv[2]
data["signed"] = int(time.time())
json.dump(data, sys.stdout, indent=2)
print()' "$@" > "$f.part"
	command rm -f -- "$f.sig.part"
	GNUPGHOME=$SIGN_GNUPG gpg --batch --yes --quiet --local-user "$fpr" --detach-sign --no-armor \
		-o "$f.sig.part" "$f.part" || {
		command rm -f -- "$f.part" "$f.sig.part"
		die "$f is not signed; tools/downloads.sh sign does it later, and nothing goes up before"
	}
	chmod 644 "$f.part" "$f.sig.part"
	mv -f "$f.sig.part" "$f.sig"
	mv -f "$f.part" "$f"
	verified "$f" || die "the signature of $f does not verify against pocketarch-keyring"
}

do_sign() {
	local sub n=0
	need_key
	while IFS= read -r sub; do
		sub=${sub%/}
		sign_index "$out/images${sub:+/$sub}/latest.json" "${sub:-ansuz}"
		msg "images/${sub:+$sub/}latest.json signed"
		n=$((n + 1))
	done < <(indexes)
	if [[ -f $out/downloads/app.json ]]; then
		sign_index "$out/downloads/app.json"
		msg "app.json signed"
		n=$((n + 1))
	fi
	((n)) || die "nothing in $out to sign"
}

do_image() {
	local img=${1:?usage: tools/downloads.sh image IMAGE.img [VERSION]} version=${2:-$(date +%Y.%m.%d)}
	local dir sub device name previous size sha f
	[[ -f $img ]] || die "$img missing"
	name=$(basename "$img").zst
	name_ok "$name" || die "$name is not a name PocketArch Installer takes (letters, digits, . _ -, ending in .img.zst)"
	[[ $version =~ ^[A-Za-z0-9._-]{1,40}$ ]] || die "invalid version: $version"
	need_key
	"$VOLLA_DIR/tools/image-check.sh" "$img" || die "$img failed the check, it is not offered"
	# The check has loaded the phone the image names; here it only chooses the folder
	device=$(image_device "$img")
	[[ $device =~ ^[a-z0-9]+$ ]] || die "$img names no phone of devices/: $device"
	sub=$(index_of "$device")
	dir=$out/images${sub:+/${sub%/}}
	if [[ ${IMAGE_BOOT_TEST:-on} == off ]]; then
		msg "boot test left out (IMAGE_BOOT_TEST=off)"
	else
		"$VOLLA_DIR/image/test-image.sh" "$img" || die "$img failed the boot test, it is not offered"
	fi
	mkdir -p "$dir"
	previous=$(named_image "$dir")
	msg "Packing $img (zstd -$ZSTD_LEVEL)"
	zstd -q -f -T0 "-$ZSTD_LEVEL" -o "$dir/$name.part" "$img"
	zstd -q -t "$dir/$name.part" || die "the packed image does not unpack"
	mv -f "$dir/$name.part" "$dir/$name"
	chmod 644 "$dir/$name"
	size=$(stat -c %s "$dir/$name")
	sha=$(sha256sum < "$dir/$name")
	sha=${sha%% *}
	echo "$sha  $name" > "$dir/$name.sha256"
	index_json "$version" "$base/images/$sub$name" "$size" "$sha" "$device" > "$dir/latest.json.part"
	command rm -f -- "$dir/latest.json.sig"
	mv -f "$dir/latest.json.part" "$dir/latest.json"
	chmod 644 "$dir/$name.sha256" "$dir/latest.json"
	# Only the new image and the one before stay
	for f in "$dir"/*.img.zst "$dir"/*.img.zst.sha256; do
		[[ -e $f ]] || continue
		case ${f##*/} in "$name" | "$name.sha256") continue ;; esac
		[[ -n $previous ]] && case ${f##*/} in "$previous" | "$previous.sha256") continue ;; esac
		rm -f "$f"
	done
	# Last, so that a passphrase not given after the hours of packing costs only this step
	sign_index "$dir/latest.json" "$device"
	msg "$name ($size bytes) in $dir, images/${sub}latest.json names version $version"
}

# The version of PocketArch Installer in archive $1: the newest release its metainfo names
archive_version() {
	python3 -I -c 'import re, sys, tarfile
import xml.etree.ElementTree as ET
with tarfile.open(sys.argv[1], "r:gz") as tar:
    member = next(m for m in tar.getmembers() if m.isfile() and m.name.endswith("/eu.pocketarch.Installer.metainfo.xml"))
    release = ET.parse(tar.extractfile(member)).getroot().find("releases/release")
version = release.get("version")
if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", version):
    raise SystemExit(1)
print(version)' "$1" 2>/dev/null
}

# The name the homepage links for a file of PocketArch Installer; fails for any other file
linked_name() {
	if [[ $1 =~ ^eu\.pocketarch\.Installer[A-Za-z0-9._-]*[-_.]aarch64\.flatpak$ ]]; then
		echo eu.pocketarch.Installer-aarch64.flatpak
	elif [[ $1 =~ ^eu\.pocketarch\.Installer[A-Za-z0-9._-]*\.flatpak$ ]]; then
		echo eu.pocketarch.Installer-x86_64.flatpak
	elif [[ $1 =~ ^pocketarch-installer[A-Za-z0-9._-]*\.tar\.gz$ ]]; then
		echo pocketarch-installer.tar.gz
	else
		return 1
	fi
}

do_app() {
	(($#)) || die "usage: tools/downloads.sh app FILE..."
	local dir=$out/downloads app name linked version= archive= versioned size sha
	# All of them checked first, so that a wrong one changes nothing
	for app in "$@"; do
		[[ -f $app ]] || die "$app missing"
		linked=$(linked_name "$(basename "$app")") ||
			die "$(basename "$app") is neither the Flatpak nor the archive of PocketArch Installer"
		if [[ $linked == pocketarch-installer.tar.gz ]]; then
			version=$(archive_version "$app") || die "$(basename "$app") names no version of PocketArch Installer"
			archive=$app
		fi
	done
	[[ -z $version ]] || need_key
	mkdir -p "$dir"
	for app in "$@"; do
		name=$(basename "$app")
		linked=$(linked_name "$name")
		install -m644 "$app" "$dir/$name"
		[[ $name == "$linked" ]] || install -m644 "$app" "$dir/$linked"
		(cd "$dir" && sha256sum "$linked" > "$linked.sha256")
		chmod 644 "$dir/$linked.sha256"
		msg "$name in $dir"
	done
	[[ -n $version ]] || return 0
	# The archive under its version, for app.json: never overwritten by a later release
	versioned=pocketarch-installer-$version.tar.gz
	install -m644 "$archive" "$dir/$versioned"
	(cd "$dir" && sha256sum "$versioned" > "$versioned.sha256")
	chmod 644 "$dir/$versioned.sha256"
	size=$(stat -c %s "$dir/$versioned")
	sha=$(sha256sum < "$dir/$versioned")
	sha=${sha%% *}
	command rm -f -- "$dir/app.json.sig"
	index_json "$version" "$base/downloads/$versioned" "$size" "$sha" > "$dir/app.json"
	chmod 644 "$dir/app.json"
	sign_index "$dir/app.json"
	msg "app.json names PocketArch Installer $version"
}

# The version a latest.json on stdin names (empty for none or an unreadable one)
json_version() {
	python3 -I -c 'import json, sys
try:
    version = json.load(sys.stdin)["version"]
except Exception:
    version = ""
print(version if isinstance(version, str) else "")'
}

# check_server_image SUB: stops when the server's images/SUBlatest.json names a newer image than
# the one in $out/images/SUB
check_server_image() {
	local sub=$1 host=${target%%:*} dir=${target#*:} remote status here there
	set +e
	remote=$($ssh_cmd "$host" "f=$(printf %q "$dir/images/${sub}latest.json"); [ ! -e \"\$f\" ] || cat \"\$f\"")
	status=$?
	set -e
	((status == 0)) || die "cannot read $target/images/${sub}latest.json (ssh exit $status), nothing was uploaded"
	[[ -n $remote ]] || return 0
	here=$(json_version < "$out/images/${sub}latest.json")
	there=$(json_version <<<"$remote")
	[[ -n $there && $there != "$here" ]] || return 0
	if [[ $(printf '%s\n%s\n' "$here" "$there" | sort -V | tail -n 1) == "$there" ]]; then
		die "the server offers image $there, newer than $here in $out/images/$sub: uploading would put the older" \
			"one back and remove the newer one. Nothing was uploaded. Prepare the newer image with" \
			"tools/downloads.sh image, or upload only the app: tools/downloads.sh upload app"
	fi
}

do_upload() {
	local part=${1:-} target=${DOWNLOAD_TARGET:?set DOWNLOAD_TARGET=user@host:/path/to/web/root} ssh_cmd options images
	local up_images=0 up_app=0 sub
	local -a subs
	mapfile -t subs < <(indexes)
	case $part in
		"") ((${#subs[@]})) && up_images=1; [[ -d $out/downloads ]] && up_app=1 ;;
		images) ((${#subs[@]})) || die "no image in $out, run tools/downloads.sh image first"; up_images=1 ;;
		app) [[ -d $out/downloads ]] || die "no app in $out, run tools/downloads.sh app first"; up_app=1 ;;
		*) die "usage: tools/downloads.sh upload [images|app]" ;;
	esac
	ssh_cmd="ssh -p ${DOWNLOAD_SSH_PORT:-22} -o BatchMode=yes"
	options=(-rltz --mkpath --no-owner --no-group --chmod=D755,F644 --partial-dir=.upload -e "$ssh_cmd")
	# Only what this script makes; anything else in images/ (the screenshots) stays as it is
	images=(--include='*.img.zst' --include='*.img.zst.sha256' --include=latest.json --include=latest.json.sig --exclude='*')
	((up_images || up_app)) || die "nothing in $out, run tools/downloads.sh image or app first"
	# Checked before anything is sent: a refused image leaves the other phones' and the app unsent as well
	if ((up_app)) && [[ -f $out/downloads/app.json ]]; then
		verified "$out/downloads/app.json" || die "app.json has no good signature, run tools/downloads.sh sign first"
	fi
	if ((up_images)); then
		for sub in "${subs[@]}"; do
			verified "$out/images/${sub}latest.json" ||
				die "images/${sub}latest.json has no good signature, run tools/downloads.sh sign first"
		done
		for sub in "${subs[@]}"; do
			check_server_image "$sub"
		done
	fi
	# The excludes keep the folders of the other phones out of each run, and so out of its --delete
	if ((up_images)); then
		for sub in "${subs[@]}"; do
			msg "Images to $target/images/$sub"
			rsync "${options[@]}" --exclude=latest.json --exclude=latest.json.sig "${images[@]}" "$out/images/$sub" "$target/images/$sub"
			msg "images/${sub}latest.json"
			rsync "${options[@]}" --delay-updates "${images[@]}" "$out/images/$sub" "$target/images/$sub"
			msg "Removing images images/${sub}latest.json no longer names"
			rsync "${options[@]}" --delete-after "${images[@]}" "$out/images/$sub" "$target/images/$sub"
		done
	fi
	if ((up_app)); then
		msg "PocketArch Installer to $target/downloads"
		# All files appear together, app.json never names an archive not there yet. No --delete:
		# the archives of earlier versions stay for those who read an earlier app.json
		rsync "${options[@]}" --delay-updates "$out/downloads/" "$target/downloads/"
	fi
	msg "Done"
}

ZSTD_LEVEL=${ZSTD_LEVEL:-15}
[[ $ZSTD_LEVEL =~ ^([1-9]|1[0-9])$ ]] || die "ZSTD_LEVEL must be 1 to 19"
case ${1:-} in
	image) shift; do_image "$@" ;;
	app) shift; do_app "$@" ;;
	sign) do_sign ;;
	upload) shift; do_upload "$@" ;;
	*) die "usage: tools/downloads.sh image IMAGE.img [VERSION] | app FILE... | sign | upload [images|app]" ;;
esac
