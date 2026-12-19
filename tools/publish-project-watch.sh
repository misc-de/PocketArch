#!/bin/bash
# Installs the daily project watch on the project server (tools/project-watch): a timer runs
# tools/project-watch.py once a day from a clone of the public repository, on the beta channel
# and the vulnerability lists the server keeps, and publishes the result at
# https://repo.pocketarch.eu/security/project/watch.json, which tools/project-check.py reads.
# Runs the watch once at the end.
#
# Usage: PW_TARGET=root@host [PW_SSH_PORT=22] [PW_SSH_OPTS="-o ..."] tools/publish-project-watch.sh
set -euo pipefail
. "$(dirname "$0")/lib.sh"

target=${PW_TARGET:?set PW_TARGET=root@host}
src=$VOLLA_DIR/tools/project-watch
ssh_cmd=(ssh -p "${PW_SSH_PORT:-22}" -o BatchMode=yes ${PW_SSH_OPTS:-})
tmp=$(mktemp -d)
trap 'command rm -rf "$tmp"' EXIT

msg "Installing the project watch on $target"
# One tar stream: the files land with the right modes, nothing else on the server changes
tar -C "$src" -cf "$tmp/files.tar" pocketarch-project-watch pocketarch-project-watch.service \
	pocketarch-project-watch.timer pocketarch-project-watch.sysusers pocketarch-project-watch.tmpfiles
"${ssh_cmd[@]}" "$target" 'set -e
	d=$(mktemp -d); trap "rm -rf $d" EXIT
	tar -C "$d" -xf -
	install -Dm755 "$d/pocketarch-project-watch" /usr/local/lib/pocketarch-project-watch/pocketarch-project-watch
	install -Dm644 "$d/pocketarch-project-watch.service" /etc/systemd/system/pocketarch-project-watch.service
	install -Dm644 "$d/pocketarch-project-watch.timer" /etc/systemd/system/pocketarch-project-watch.timer
	install -Dm644 "$d/pocketarch-project-watch.sysusers" /etc/sysusers.d/pocketarch-project-watch.conf
	install -Dm644 "$d/pocketarch-project-watch.tmpfiles" /etc/tmpfiles.d/pocketarch-project-watch.conf
	systemd-sysusers /etc/sysusers.d/pocketarch-project-watch.conf
	systemd-tmpfiles --create /etc/tmpfiles.d/pocketarch-project-watch.conf
	systemctl daemon-reload
	systemctl enable --now pocketarch-project-watch.timer
	systemctl start pocketarch-project-watch.service
	journalctl -u pocketarch-project-watch.service -n 3 -o cat' < "$tmp/files.tar"
msg "Done; tools/project-check.py reports what the watch found"
