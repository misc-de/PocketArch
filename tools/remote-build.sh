#!/bin/bash
# Builds packages on a second build host with the same tools and its own build chroot, e.g.
# while this machine is busy with other builds. Sends the working tree (uncommitted PKGBUILDs
# included) and the local repo there, runs tools/build.sh at the lowest CPU and I/O priority
# (other work on that host comes first) and takes the new packages back into the local repo: only
# the packages of this run, by the names, version and architecture their PKGBUILDs have here.
#
# What is in them is the word of the host: whoever controls that account (on a phone used as build
# host: every program its owner runs) can change the build, and tools/publish.sh signs the result
# for every phone. So each package is checked for what this PC can know (package_ok in lib.sh), and
# tools/package-changes.sh shows what differs from the last published one in the files that are in
# it, its dependencies and its install script; read that before publishing.
#
# The host needs uidmap, bsdtar (libarchive-tools) and a range in /etc/subuid and /etc/subgid;
# an x86_64 host for aarch64 also a qemu binfmt handler with the F flag (Debian:
# qemu-user-binfmt). An aarch64 host builds natively, without qemu; with a kernel older than 5.11
# (a phone's vendor kernel) it needs fuse-overlayfs. --init then creates its build chroot.
#
# Usage: REMOTE=user@host [REMOTE_SSH_PORT=22] [REMOTE_DIR=.build] [ARCH=...]
#        tools/remote-build.sh [--init] [<package>...]
set -euo pipefail
. "$(dirname "$0")/lib.sh"

remote=${REMOTE:?set REMOTE=user@host}
dir=${REMOTE_DIR:-.build}
# Further ssh options, e.g. REMOTE_SSH_OPTS="-o UserKnownHostsFile=..." (split at spaces)
read -ra extra <<< "${REMOTE_SSH_OPTS:-}"
ssh=(ssh -p "${REMOTE_SSH_PORT:-22}" -o BatchMode=yes -o ServerAliveInterval=30 "${extra[@]}")
rsync_ssh=${ssh[*]}
# Lowest priority: services on the host take the CPU and the disk first
nice=(nice -n 19 ionice -c 3)

init=0
[[ ${1:-} == --init ]] && { init=1; shift; }
(( init || $# )) || die "usage: tools/remote-build.sh [--init] [<package>...]"

# What this run makes, as the tree says now: FILE (without its extension) to "NAME VERSION ARCH
# INSTALL-SCRIPT", and what the local repo has under these names before
declare -A expected=() before=()
stamp_of() { stat -c '%i %s %.9Y' -- "$1" 2>/dev/null || echo none; }
for pkg in "$@"; do
	[[ $pkg =~ ^[a-zA-Z0-9@_+][a-zA-Z0-9@._+-]*$ && -f $PKGBUILDS/$pkg/PKGBUILD ]] || die "no package pkgbuilds/$pkg"
	files=$(pkg_files "$pkg")
	script=$(pkg_info "$pkg" | awk '$1 == "install" { print $2 }')
	while read -r f id; do
		expected[$f]="$id ${script:+$PKGBUILDS/$pkg/$script}"
		for ext in xz zst; do before[$f.pkg.tar.$ext]=$(stamp_of "$LOCALREPO/$f.pkg.tar.$ext"); done
	done <<< "$files"
done

# Local repo relative to the repository, the same path on the host
repo_rel=${LOCALREPO#"$VOLLA_DIR"/}

msg "Sending the working tree to $remote:$dir"
# docs/ and site/ are kept local only (each has its own repository) and no build needs them;
# what makepkg left next to a PKGBUILD (old source archives, bare mirrors) neither: tools/build.sh
# leaves it out of its copy, and the host's makepkg fetches sources into its own SRCDEST. Without
# a trailing slash: in a git worktree build/ is a link to the main tree's and .git a file, which a
# directory pattern misses, and --delete would put them in place of the host's build directory
excludes=$(mktemp)
repo_filter=$(mktemp)
mkdir -p "$BUILD"
incoming=$(mktemp -d "$BUILD/remote-in.XXXXXX")
trap 'rm -f "$excludes" "$repo_filter"; command rm -rf -- "$incoming"' EXIT
tree_copy_excludes > "$excludes"
rsync -a --delete --exclude=/build --exclude=/.git --exclude=/docs --exclude=/site --exclude=__pycache__ \
	--exclude-from="$excludes" -e "$rsync_ssh" "$VOLLA_DIR/" "$remote:$dir/"
# Own packages other builds depend on; the host's database is replaced by ours. Only what the
# database names: older builds would cost the transfer (over Wi-Fi to a phone) and no build
# installs them, so they go from the host as well (--delete-excluded).
mkdir -p "$LOCALREPO"
repo_send_filter "$LOCALREPO" > "$repo_filter"
"${ssh[@]}" "$remote" "mkdir -p $(printf %q "$dir/$repo_rel")"
rsync -a --delete --delete-excluded --filter=". $repo_filter" -e "$rsync_ssh" "$LOCALREPO/" "$remote:$dir/$repo_rel/"

# Debian keeps chroot in /usr/sbin, which is not in a user's PATH there
cmd="cd $(printf %q "$dir") && export ARCH=$(printf %q "$ARCH") PATH=\$PATH:/usr/sbin:/sbin"
(( init )) && cmd+=" && ${nice[*]} tools/chroot-init.sh"
for pkg in "$@"; do
	cmd+=" && ${nice[*]} tools/build.sh $(printf %q "$pkg")"
done
msg "Building on $remote: ${*:-(chroot only)}"
status=0
"${ssh[@]}" "$remote" "$cmd" || status=$?

((${#expected[@]})) || exit "$status"

# The packages of this run back, also after a failure (earlier packages of the list may be done).
# Into a directory of their own first: no links, and nothing but the names expected.
includes=()
for f in "${!expected[@]}"; do
	includes+=("--include=/$f.pkg.tar.xz" "--include=/$f.pkg.tar.zst")
done
rsync -rt --no-links --chmod=F644 "${includes[@]}" --exclude='*' -e "$rsync_ssh" "$remote:$dir/$repo_rel/" "$incoming/"

refused=0
taken=()
declare -A came=()
exec 9> "$LOCALREPO/.lock"
flock 9
for path in "$incoming"/* "$incoming"/.[!.]*; do
	[[ -e $path || -L $path ]] || continue
	f=${path##*/}
	base=${f%.pkg.tar.*}
	if [[ -z ${expected[$base]:-} || -z ${before[$f]:-} ]]; then
		msg "Refused, not a package of this run: $(printf %q "$f")"
		refused=1
		continue
	fi
	came[$base]=1
	read -r name version arch script <<< "${expected[$base]}"
	if ! package_ok "$path" "$name" "$version" "$arch" "$script"; then
		refused=1
		continue
	fi
	# What the host got from here and did not build again comes back as it went
	[[ ! -L $LOCALREPO/$f ]] && cmp -s "$path" "$LOCALREPO/$f" && continue
	if [[ $(stamp_of "$LOCALREPO/$f") != "${before[$f]}" ]]; then
		msg "$f was built here in the meantime, keeping that one"
		continue
	fi
	# A signature there belongs to the file replaced
	rm -f -- "$LOCALREPO/$f.sig"
	mv -f -- "$path" "$LOCALREPO/$f"
	# the database stays ours, repo-add updates it
	repo-add -q "$LOCALREPO/plinius-local.db.tar.gz" "$LOCALREPO/$f"
	taken+=("$f")
	echo "  -> $f"
done
flock -u 9

# What the last published version has not, beta's first
for f in "${taken[@]}"; do
	read -r name _ <<< "${expected[${f%.pkg.tar.*}]}"
	old=
	for channel in beta stable; do
		out=$(channel_dir "$channel" "$PUBREPO")
		db=$(published_db "$out")
		[[ -n $db ]] || continue
		old=$(bsdtar -xOf "$db" '*/desc' | awk -v n="$name" '
			/^%FILENAME%$/ { getline; file = $0 }
			/^%NAME%$/ { getline; if ($0 == n) print file }')
		[[ -z $old || ! -f $out/$old ]] || break
		old=
	done
	if [[ -n $old ]]; then
		"$VOLLA_DIR/tools/package-changes.sh" "$out/$old" "$LOCALREPO/$f"
	else
		echo "$f: never published, nothing to compare it with"
	fi
done
((!${#taken[@]})) || msg "Built on $remote: what is in these packages is the word of that host, and tools/publish.sh signs them"
if ((status == 0)); then
	for f in "${!expected[@]}"; do
		read -r name _ <<< "${expected[$f]}"
		[[ $name == *-debug || -n ${came[$f]:-} ]] || die "the build on $remote ended well, but $f is not there"
	done
fi
if ((refused)); then
	die "$remote returned something that is not what this run builds (above); it was not taken"
fi
exit "$status"
