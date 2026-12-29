#!/bin/bash
# The menu on labwc's background (labwc-menu.xml runs this on each click): the app menu of the
# phone's desktop, then what labwc's own menu has, in labwc's own words. A menu.xml has no
# translations, so it is written here in the phone's language.
set -euo pipefail

cat <<END
<openbox_pipe_menu>
  <item label="$(gettext -d plinius-desktop "Apps")">
    <action name="Execute" command="/usr/lib/plinius-desktop/desk-apps.py" />
  </item>
  <item label="$(gettext -d labwc "Terminal")">
    <action name="Execute" command="lab-sensible-terminal" />
  </item>
  <separator />
  <item label="$(gettext -d labwc "Reconfigure")">
    <action name="Reconfigure" />
  </item>
  <item label="$(gettext -d labwc "Exit")">
    <action name="Exit" />
  </item>
</openbox_pipe_menu>
END
