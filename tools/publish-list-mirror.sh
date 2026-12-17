#!/bin/bash
# Installs the list mirror on the project server (tools/list-mirror): a timer copies the lists
# the phones would otherwise fetch from third parties every hour, HaGeZi's DNS blocklists from
# GitHub and the issue list of the Arch Linux security tracker. The web server serves them:
#   https://repo.pocketarch.eu/dnsfilter/hagezi/NAME.txt   /var/www/plinius/dnsfilter/hagezi/
#   https://repo.pocketarch.eu/security/arch/issues.json   /var/www/plinius/security/arch/
# (/dnsfilter/ is an alias of its own in nginx, outside the package channels that
# tools/upload-repo.sh replaces). Runs the mirror once at the end, so the copies are there
# before a package that fetches them is published.
#
# Usage: LM_TARGET=root@host [LM_SSH_PORT=22] [LM_SSH_OPTS="-o ..."] tools/publish-list-mirror.sh
set -euo pipefail
. "$(dirname "$0")/lib.sh"

target=${LM_TARGET:?set LM_TARGET=root@host}
src=$VOLLA_DIR/tools/list-mirror
ssh_cmd=(ssh -p "${LM_SSH_PORT:-22}" -o BatchMode=yes ${LM_SSH_OPTS:-})
tmp=$(mktemp -d)
trap 'command rm -rf "$tmp"' EXIT

msg "Installing the list mirror on $target"
# One tar stream: the files land with the right modes, nothing else on the server changes
tar -C "$src" -cf "$tmp/files.tar" pocketarch-list-mirror pocketarch-list-mirror.service \
	pocketarch-list-mirror.timer pocketarch-list-mirror.sysusers pocketarch-list-mirror.tmpfiles
"${ssh_cmd[@]}" "$target" 'set -e
	d=$(mktemp -d); trap "rm -rf $d" EXIT
	tar -C "$d" -xf -
	install -Dm755 "$d/pocketarch-list-mirror" /usr/local/lib/pocketarch-list-mirror/pocketarch-list-mirror
	install -Dm644 "$d/pocketarch-list-mirror.service" /etc/systemd/system/pocketarch-list-mirror.service
	install -Dm644 "$d/pocketarch-list-mirror.timer" /etc/systemd/system/pocketarch-list-mirror.timer
	install -Dm644 "$d/pocketarch-list-mirror.sysusers" /etc/sysusers.d/pocketarch-list-mirror.conf
	install -Dm644 "$d/pocketarch-list-mirror.tmpfiles" /etc/tmpfiles.d/pocketarch-list-mirror.conf
	systemd-sysusers /etc/sysusers.d/pocketarch-list-mirror.conf
	systemd-tmpfiles --create /etc/tmpfiles.d/pocketarch-list-mirror.conf
	systemctl daemon-reload
	systemctl enable --now pocketarch-list-mirror.timer
	systemctl start pocketarch-list-mirror.service
	journalctl -u pocketarch-list-mirror.service -n 7 -o cat' < "$tmp/files.tar"
msg "Done"
