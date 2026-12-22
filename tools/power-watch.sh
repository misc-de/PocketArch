#!/bin/bash
# The power watch: a passive logger on the phone that writes down, minute by minute, what the
# battery gives and who takes it (screen, CPU per process, GPU, wakeup sources, interrupts,
# network, deep sleep), to find and cut the big consumers. It starts again with every boot and
# runs until it is removed; the phone keeps the last 14 days.
#
# Usage: tools/power-watch.sh install          logger on (again, with the version in this tree)
#        tools/power-watch.sh status           whether it runs, power now, its files
#        tools/power-watch.sh fetch [HOURS]    records → build/power-watch/HOST/, then the report
#                                              (of the last HOURS only, when given)
#        tools/power-watch.sh stop             logger off and gone (the records stay until
#                                              fetched; remove them with stop --purge)
# PHONE (default root@10.15.19.82, USB), PHONE_SSH_OPTS for the connection.
#
# The logger (tools/power-watch-logger.py) only reads sysfs, debugfs and /proc; it never keeps
# addresses, network names or contents, only counts, process names and kernel names.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=tools/lib.sh
. "$here/lib.sh"

phone=${PHONE:-root@10.15.19.82}
# Below /var/lib, where only root writes: the unit runs the script there as root at every start,
# so nobody else may have made or changed the directory
remote_dir=/var/lib/pocketarch-powerwatch
unit=pocketarch-powerwatch.service
host=${phone#*@}
local_dir=${POWERWATCH_LOCAL_DIR:-$here/../build/power-watch/${host//[^A-Za-z0-9._-]/_}}

on_phone() {
	# shellcheck disable=SC2086
	ssh ${PHONE_SSH_OPTS:--o HostKeyAlias=10.15.19.82} "$phone" "$@"
}

case ${1:-} in
install)
	on_phone "[ ! -L $remote_dir ] && install -d -m 0700 -o root -g root $remote_dir &&
[ \"\$(stat -c %u:%g:%a:%F $remote_dir)\" = '0:0:700:directory' ] &&
cat > $remote_dir/powerwatch.py.new && chmod 0600 $remote_dir/powerwatch.py.new &&
mv -f $remote_dir/powerwatch.py.new $remote_dir/powerwatch.py" < "$here/power-watch-logger.py" ||
		die "$remote_dir on the phone is not a directory of root's alone; nothing installed"
	# No PrivateNetwork: its own network namespace would hide the phone's interfaces, and
	# systemd gives such a unit its own mount namespace as well
	on_phone "cat > /etc/systemd/system/$unit <<'EOF'
[Unit]
Description=Power watch: where the battery's power goes (tools/power-watch.sh)

[Service]
ExecStart=/usr/bin/python3 -I $remote_dir/powerwatch.py
Restart=always
RestartSec=30
Nice=10
IOSchedulingClass=idle
ProtectSystem=strict
ReadWritePaths=$remote_dir
ProtectHome=yes
PrivateTmp=yes
NoNewPrivileges=yes

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload && systemctl enable -q $unit && systemctl restart $unit && systemctl is-active $unit"
	msg "power watch runs on the phone, also after every restart"
	;;
status)
	on_phone "systemctl is-active $unit || true
b=/sys/class/power_supply/battery
echo \"now \$(( -\$(cat \$b/current_now) * \$(cat \$b/voltage_now) / 1000000000 )) mW, \$(cat \$b/capacity) %, \$(cat \$b/status)\"
ls -l $remote_dir/*.jsonl 2>/dev/null || echo 'no records yet'"
	;;
fetch)
	hours=${2:-}
	[ -z "$hours" ] || [[ $hours =~ ^[0-9]+$ ]] || die "HOURS must be a number, not $hours"
	mkdir -p "$local_dir"
	files=$(on_phone "cd $remote_dir 2>/dev/null && ls *.jsonl 2>/dev/null || true")
	[ -n "$files" ] || die "no records on the phone"
	for f in $files; do
		[[ $f =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}\.jsonl$ ]] || die "odd file name on the phone: $f"
		on_phone "cat $remote_dir/$f" > "$local_dir/$f.new"
		# Today's file grows while it is copied: compare as much of it as came
		size=$(stat -c %s "$local_dir/$f.new")
		remote_sum=$(on_phone "head -c $size $remote_dir/$f | sha256sum" | cut -d' ' -f1)
		local_sum=$(sha256sum < "$local_dir/$f.new" | cut -d' ' -f1)
		[ "$remote_sum" = "$local_sum" ] || { rm -f "$local_dir/$f.new"; die "$f: copy differs"; }
		mv -f "$local_dir/$f.new" "$local_dir/$f"
	done
	msg "records in $local_dir (they stay on the phone, which keeps 14 days)"
	# shellcheck disable=SC2046
	python3 "$here/power-watch-report.py" ${hours:+--hours "$hours"} $(printf "$local_dir/%s " $files)
	;;
stop)
	purge=
	[ "${2:-}" != --purge ] || purge="rm -f $remote_dir/*.jsonl; rmdir $remote_dir 2>/dev/null || true;"
	on_phone "systemctl disable --now $unit 2>/dev/null || true; rm -f /etc/systemd/system/$unit $remote_dir/powerwatch.py; systemctl daemon-reload; $purge ls $remote_dir 2>/dev/null || true"
	msg "power watch stopped and removed${purge:+, its records too}"
	;;
*)
	sed -n '7,13p' "$0" >&2
	exit 2
	;;
esac
