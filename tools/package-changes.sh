#!/bin/bash
# Shows how a package differs from an earlier one in what is cheap to read and tells most: what its
# .PKGINFO asks for (dependencies, conflicts, replaces …), its install script, and the list of its
# files with type, mode and owner (a new setuid program, hook, unit or sudo rule stands out). It
# does not compare what is in the files: a changed program looks the same here.
#
# tools/remote-build.sh runs it on what another host built.
#
# Usage: tools/package-changes.sh OLD.pkg.tar.zst NEW.pkg.tar.xz
set -euo pipefail
. "$(dirname "$0")/lib.sh"

(($# == 2)) || die "usage: tools/package-changes.sh OLD NEW"
old=$1 new=$2
tmp=$(mktemp -d)
trap 'command rm -rf -- "$tmp"' EXIT

# read_package FILE DIR: info, install and files of the package, as text that is safe to print
read_package() {
	mkdir "$2"
	bsdtar -xOqf "$1" .PKGINFO | grep -vE '^(#|(pkgver|builddate|packager|size|xdata) =)' | cat -v | LC_ALL=C sort > "$2/info"
	{ bsdtar -xOqf "$1" .INSTALL 2>/dev/null || true; } | cat -v > "$2/install"
	# mtree escapes everything but plain characters in the names
	bsdtar -cf - --format=mtree --options='!all,mode,type,uid,gid,link' "@$1" |
		grep -vE '^(#|/set|\./\.(PKGINFO|BUILDINFO|MTREE|INSTALL) )' | LC_ALL=C sort > "$2/files"
}

# changes WHAT FILE: the lines that differ, the first 40
changes() {
	local lines n
	lines=$(diff -U0 "$tmp/old/$2" "$tmp/new/$2" | sed -E '1,2d; /^@@/d' || true)
	[[ -n $lines ]] || return 0
	same=0
	n=$(wc -l <<< "$lines")
	echo "  $1:"
	head -n 40 <<< "$lines" | sed 's/^/    /'
	((n <= 40)) || echo "    … and $((n - 40)) more lines"
}

read_package "$old" "$tmp/old"
read_package "$new" "$tmp/new"
echo "${new##*/} against ${old##*/}:"
same=1
changes "dependencies and description" info
changes "install script (runs as root on every phone)" install
changes "files" files
((!same)) || echo "  same dependencies, install script and list of files"
