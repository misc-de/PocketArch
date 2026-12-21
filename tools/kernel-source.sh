#!/bin/bash
# Packs the kernel source of every package built from github.com/misc-de/plinius-kernel
# (plinius-kernel, ctwo-kernel: the PKGBUILDs whose url names that repository) next to its
# PKGBUILD, under the name and with the top directory of GitHub's archive, so makepkg takes it
# instead of downloading (needed while that repository is private; the source cache belongs to the
# build user of the namespaces; .gitignore keeps *.tar.gz out). The commit is the _kcommit of each
# PKGBUILD, from build/kernel-trial (remote "github"). The same commit gives the same bytes.
#
# Usage: tools/kernel-source.sh [<package>...]   (default: all of them; KERNEL_REPO overrides
#        build/kernel-trial)
set -euo pipefail
. "$(dirname "$0")/lib.sh"

url='https://github.com/misc-de/plinius-kernel'
repo=${KERNEL_REPO:-$BUILD/kernel-trial}

pkgs=("$@")
if ((${#pkgs[@]} == 0)); then
	for f in "$PKGBUILDS"/*/PKGBUILD; do
		grep -qxF "url=\"$url\"" "$f" && pkgs+=("$(basename "$(dirname "$f")")")
	done
	((${#pkgs[@]})) || die "no PKGBUILD with url=\"$url\" in $PKGBUILDS"
fi

for pkg in "${pkgs[@]}"; do
	dir=$PKGBUILDS/$pkg
	[[ -f $dir/PKGBUILD ]] || die "no package $pkg"
	grep -qxF "url=\"$url\"" "$dir/PKGBUILD" || die "$pkg is not built from $url"
	commit=$(sed -n 's/^_kcommit=//p' "$dir/PKGBUILD")
	[[ -n $commit ]] || die "no _kcommit in pkgbuilds/$pkg/PKGBUILD"
	git -C "$repo" cat-file -e "$commit^{commit}" 2>/dev/null || die "commit $commit not in $repo"
	out=$dir/plinius-kernel-$commit.tar.gz
	if [[ -e $out ]]; then
		msg "$out exists"
		continue
	fi
	msg "Packing $commit of $repo for $pkg"
	# Fixed mtime from the commit, so the same commit gives the same tarball
	git -C "$repo" archive --format=tar --prefix="plinius-kernel-$commit/" "$commit" | gzip -n > "$out.part"
	mv "$out.part" "$out"
	msg "Done: $out ($(du -h "$out" | cut -f1))"
done
