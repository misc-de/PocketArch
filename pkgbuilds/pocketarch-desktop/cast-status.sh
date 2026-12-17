#!/bin/sh
# Streaming for the bar as waybar JSON: on while the desktop is on a TV (plinius-desktop-cast,
# started by Schwupp), off otherwise. Schwupp itself is not asked: that would start it
if systemctl --user is-active --quiet plinius-desktop-cast.service 2>/dev/null; then
	class=on
else
	class=off
fi
printf '{"text": "▣", "class": "%s"}\n' "$class"
