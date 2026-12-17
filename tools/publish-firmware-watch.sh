#!/bin/bash
# Installs the firmware watch on the project server (tools/firmware-watch): a timer lists the
# phone's builds on Volla's servers twice a day at
# https://repo.pocketarch.eu/security/firmware/ansuz.json, which tools/firmware-check.py compares
# with the builds examined. Runs the watch once at the end.
#
# Usage: FWW_TARGET=root@host [FWW_SSH_PORT=22] [FWW_SSH_OPTS="-o ..."] tools/publish-firmware-watch.sh
set -euo pipefail
. "$(dirname "$0")/lib.sh"

target=${FWW_TARGET:?set FWW_TARGET=root@host}
src=$VOLLA_DIR/tools/firmware-watch
ssh_cmd=(ssh -p "${FWW_SSH_PORT:-22}" -o BatchMode=yes ${FWW_SSH_OPTS:-})
tmp=$(mktemp -d)
trap 'command rm -rf "$tmp"' EXIT

msg "Installing the firmware watch on $target"
# One tar stream: the files land with the right modes, nothing else on the server changes
tar -C "$src" -cf "$tmp/files.tar" plinius-firmware-watch plinius-firmware-watch.service \
	plinius-firmware-watch.timer plinius-firmware-watch.sysusers plinius-firmware-watch.tmpfiles
"${ssh_cmd[@]}" "$target" 'set -e
	d=$(mktemp -d); trap "rm -rf $d" EXIT
	tar -C "$d" -xf -
	install -Dm755 "$d/plinius-firmware-watch" /usr/local/lib/plinius-firmware-watch/plinius-firmware-watch
	install -Dm644 "$d/plinius-firmware-watch.service" /etc/systemd/system/plinius-firmware-watch.service
	install -Dm644 "$d/plinius-firmware-watch.timer" /etc/systemd/system/plinius-firmware-watch.timer
	install -Dm644 "$d/plinius-firmware-watch.sysusers" /etc/sysusers.d/plinius-firmware-watch.conf
	install -Dm644 "$d/plinius-firmware-watch.tmpfiles" /etc/tmpfiles.d/plinius-firmware-watch.conf
	systemd-sysusers /etc/sysusers.d/plinius-firmware-watch.conf
	systemd-tmpfiles --create /etc/tmpfiles.d/plinius-firmware-watch.conf
	systemctl daemon-reload
	systemctl enable --now plinius-firmware-watch.timer
	systemctl start plinius-firmware-watch.service
	journalctl -u plinius-firmware-watch.service -n 1 -o cat' < "$tmp/files.tar"
msg "Done; tools/firmware-check.py reports the builds not examined yet"
