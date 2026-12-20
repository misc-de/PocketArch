#!/bin/sh
# Battery state for the bar as waybar JSON; the CSS class picks the icon. An empty text hides
# the icon while there is nothing to tell: the battery is full, or plinius-charge holds it at the
# charge limit ("Preserve Battery Health", 80 %)
dev=$(upower -e | grep -m1 '/battery_')
info=$(upower -i "$dev")
pct=$(printf '%s\n' "$info" | sed -n 's/^ *percentage: *\([0-9]*\).*/\1/p' | head -1)
state=$(printf '%s\n' "$info" | sed -n 's/^ *state: *//p' | head -1)

hidden() { printf '{"text": ""}\n'; exit 0; }
if [ "$state" = fully-charged ] || [ "${pct:-0}" -ge 100 ]; then hidden; fi
# The limit holds charging back as pending-charge (the charger is plugged in but off) and stops
# it at LimitStop; charging up to that level after it started again at LimitStart still shows
case $state in
	charging|pending-charge)
		limit=$(busctl --system --timeout=2 get-property org.plinius.Charge /org/plinius/Charge \
			org.plinius.Charge Limit LimitStop 2>/dev/null) || limit=
		case $limit in
			"b true"*)
				stop=$(printf '%s\n' "$limit" | sed -n 's/^u //p')
				[ "$state" = charging ] && [ "${pct:-0}" -lt "${stop:-100}" ] || hidden ;;
		esac ;;
esac

level=$(( (${pct:-0} + 5) / 10 * 10 ))
case $state in
	# The theme has no icon for charging at 100 %
	charging) if [ "$level" -ge 100 ]; then suffix=-charged; else suffix=-charging; fi ;;
	fully-charged) suffix=-charged; level=100 ;;
	pending-charge|pending-discharge) suffix=-plugged-in ;;
	*) suffix= ;;
esac
printf '{"text": "▣", "class": "l%s%s"}\n' "$level" "$suffix"
