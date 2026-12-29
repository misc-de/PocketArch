#!/bin/bash
# labwc's startup command (labwc-bar.sh CONFIG): its display for the programs its bus starts,
# then its bar. The bus is the session's own (dbus-run-session) and older than labwc: it still
# had phoc's display, and an app started through D-Bus opened next to labwc instead of in it.
# Only this bus learns it, never systemd (no --systemd): the phone's apps stay on the phone.
set -euo pipefail

dbus-update-activation-environment WAYLAND_DISPLAY DISPLAY ||
	echo "labwc-bar: the session's bus keeps its display" >&2
exec waybar -c "$1"
