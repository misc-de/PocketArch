#!/bin/bash
# Lists the phones of this tree (devices/README.md): directory, name, chip, Halium generation and
# whether an image can be made. DEVICE=<directory> selects one for image/mkimage.sh and the others.
#
# Usage: tools/devices.sh
set -euo pipefail
. "$(dirname "$0")/lib.sh"

[[ $# == 0 ]] || die "usage: tools/devices.sh"
format='%-8s  %-24s  %-18s  %-6s  %-7s  %s\n'
# shellcheck disable=SC2059
printf "$format" DEVICE NAME CHIP HALIUM ANDROID STATUS
for conf in "$VOLLA_DIR"/devices/*/device.conf; do
	dir=${conf%/*}
	# A subshell for each: no variable of one phone reaches the next
	(
		DEVICE=${dir##*/}
		load_device
		# shellcheck disable=SC2059
		printf "$format" "$DEVICE" "$DEVICE_NAME" "$DEVICE_SOC" "$DEVICE_HALIUM" "$HALIUM_ANDROID" "$DEVICE_STATUS"
	)
done
