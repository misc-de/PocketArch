# Screens and desktops

Besides its own panel, the phone can show a desktop on three kinds of second screen: a monitor
on a cable at its port, another computer's screen over VNC, and a TV over the network. On every
one of them it stays the same session: Phosh keeps running on the phone, the apps are the phone's
apps, and a window moves between the phone and the second screen without restarting. Only a
monitor on a cable can also show a desktop environment of its own: GNOME, labwc, Sway, XFCE or
another X session.

| Second screen | How it is reached | What it shows | Settings |
|---|---|---|---|
| Monitor at the port | DisplayPort over USB-C (phones with such a port) | the phone's apps with a taskbar, GNOME, labwc, Sway, XFCE or another X session, or the phone's screen mirrored | Settings › Displays › External Display |
| Another computer | VNC over the USB network or, if allowed, Wi-Fi | the phone's apps with a taskbar | Settings › Remote Access › Desktop over VNC |
| TV | Cast, DLNA, AirPlay or a TV's own app (Schwupp) | the phone's apps with a taskbar, or the phone's screen mirrored | cast quick setting, Settings › Streaming |

How the frames get from a window to a screen: [graphics.md](graphics.md). How the desktop over
VNC is protected: [security.md](security.md#desktop-over-vnc).

## The phone's own display

The phone's panel always shows Phosh. Mode, refresh rate and scale are set in Settings ›
Displays (on a phone with a monitor port: Displays › Phone Display) and kept across sessions;
[graphics.md](graphics.md#phoc-and-the-display) explains how. The same page has the phone's own options
(`cc-plinius-display.c`): how quickly the screen turns, waking by double tap or by lifting,
the touch sensitivity for gloves and screen protectors where the touch driver has it, brightness
and screen-off delay.

## The phone stays a phone

A second screen changes nothing on the phone's own panel:

- Windows on the phone stay maximized; on the second screen they float with the size and place
  they had there last time (`pocketarch-phoc` 0020, 0026, 0046).
- A window comes to the screen it was last tapped or clicked on. An app started from the phone's
  app grid opens on the phone, one started from the desktop's app menu on the desktop.
- The virtual screen of VNC and TV does not dock Phosh (`pocketarch-phosh` 0128): GTK apps keep
  their phone layout on the phone, the splash screen and the overview work as without it. A
  monitor on a cable docks Phosh as upstream does; phoc still keeps the phone's windows
  maximized, the on-screen keyboard stays available on the phone (0106), and the splash and the
  overview stay on the phone (0122, 0123).
- When the phone locks, the virtual screen of VNC and TV shows the lock shield instead of the
  desktop's last picture (0125).

## A monitor at the port

On a phone whose port carries DisplayPort (the Motorola Edge 50 Ultra; the Plinius has no such
port), Settings › Displays has two rows: **Phone Display** and **External Display**. The second
shows the monitor that is plugged in and what can be set for it.

**Resolution** and **Refresh Rate** offer the modes the monitor itself names (its EDID), the common
ones with the name they are known by (1080p, 2K, 4K), and say which resolution the monitor
recommends; those narrower than 1024 pixels are left out unless they are the monitor's own. A choice
shows at once and is kept for this type of monitor, told by vendor and model: every monitor of
that type gets it again when it is plugged in, another type keeps its own. Without a choice phoc
takes the mode the monitor prefers. `plinius-desktop-session` sets the mode, before the desktop
starts, with the scale phoc would give the monitor in that mode. A mode that cannot be set is not
kept.

What the monitor shows is set for all monitors:

| Display Mode | What the monitor shows |
|---|---|
| Own Screen | a desktop of its own; the phone keeps its screen (the default) |
| Mirror | the phone's screen, turned and scaled to fit the monitor (`wl-mirror`) |

With **Own Screen** the group **Desktop** below picks what runs on the monitor. A change shows at
once, without plugging the monitor in again. `plinius-desktop-monitor.service` (in
`pocketarch-desktop`) runs with every phone session, waits for a monitor and starts what is set
when one appears; pulling the cable ends it. The monitor sits right of the phone as it is turned
just now, so a mouse moves over from one screen to the other. The sound goes to the monitor when
"Desktop" is picked as the sound's place in the desktop's bar (the monitor's sink `hal_display`
of `audio-hal-bridge`), otherwise it stays on the phone.

GNOME, labwc, Sway and XFCE are listed even when they are not installed ("Installed when
chosen"). Choosing one asks for the PIN, installs its packages from the package server and then
selects it. Other X sessions appear when they are installed.

### The desktops

| Desktop | Kind | What it is like | Installed with it |
|---|---|---|---|
| Phosh | the phone's session | the phone's apps on a desktop with a taskbar, app menu, sound, network, Bluetooth, notifications and streaming in the bar; the same desktop as over VNC and on a TV, without their settings card, which has nothing that applies to a monitor | nothing (part of `pocketarch-desktop`) |
| GNOME | nested Wayland compositor | GNOME's shell with the Activities overview and the dash, as on a computer | `gnome-shell`, `mutter-devkit` |
| labwc | nested Wayland compositor | light, with stacking windows as on a computer, in the dark theme labAdwaita; a bar of its own (Waybar) with the app menu of the Phosh desktop, which `Alt`+`F1` and a right click on the background (Apps) open too | `labwc`, `pocketarch-wlroots0.20`, `foot` |
| Sway | nested Wayland compositor | tiling: windows side by side, used mostly with the keyboard; Sway's own defaults, a background and a program menu | `sway`, `pocketarch-wlroots0.20`, `swaybg`, `wmenu`, `foot` |
| XFCE | X session in Xwayland | a classic desktop with panel, desktop icons, file manager (Thunar) and terminal; starts with the Agata theme in its Nord dark edition | `xfce4-session`, `xfwm4`, `xfce4-panel`, `xfdesktop`, `xfce4-settings`, `xfconf`, `thunar`, `tumbler`, `xfce4-terminal`, `xfce4-appfinder`, `agata-gtk-theme` |
| other X sessions | X session in Xwayland | whatever is installed with a file in `/usr/share/xsessions` | installed by hand |

**Phosh** is the default and the only one that shows the phone's running apps: a window can move
between phone and monitor, the bar's menus are the same as over VNC. All the others are desktops
of their own. Apps started there open on the monitor and stay there; the phone's apps stay on the
phone.

**GNOME** has no X session any more. Its shell runs nested in a window of `mutter-devkit`, which
`plinius-desktop-fullscreen` puts fullscreen on the monitor through phoc's foreign toplevels.
`gnome-shell` comes with Phosh already; only `mutter-devkit` is new. It draws on the GPU through
`pocketarch-mutter`.

**labwc** and **Sway** are wlroots compositors, run nested in a window of phoc's with wlroots'
Wayland backend, fullscreen on the monitor like GNOME. They draw with wlroots' GLES2 renderer of
`pocketarch-wlroots0.20`, which hands their frames to phoc as gralloc buffers; with ALARM's
wlroots they could draw only on the processor. labwc starts with the bar of
`/usr/share/plinius-desktop/labwc/waybar.jsonc` and its windows in labAdwaita-dark
(`labwc-themes`, which comes with `pocketarch-desktop`), with Adwaita's icons:
`/usr/share/plinius-desktop/labwc/xdg` comes first in its `XDG_CONFIG_DIRS`, and labwc takes the
first `rc.xml` and `menu.xml` it finds, so those of the user's own in `~/.config/labwc` replace
ours. The app menu is `desk-apps.py`, started anew each time: the bar's button, `Alt`+`F1`
(`rc.xml`) and the menu on the background (`menu.xml`, whose items `labwc-menu.sh` writes in the
phone's language) open it. `labwc-bar.sh` first gives labwc's display to the session's own D-Bus
and to nothing else, so that apps started through D-Bus open in labwc, then starts the bar. Sway starts
with its own defaults (`/etc/sway/config`), copied without the lines that include
`/etc/sway/config.d`: Arch's `50-systemd-user.conf` there would hand Sway's display to systemd,
and the phone's apps would then start on the monitor.

**XFCE** and every other **X session** run in a rootful Xwayland of their own, fullscreen on the
monitor only, drawn by glamor on OpenGL ES (`pocketarch-xorg-xwayland`). XFCE is installed
without `xfce4-power-manager` (it would act on the power key and suspend the phone) and without
`thunar-volman` (it would act on memory cards). Its desktop shows only the home folder and the
trash, not the phone's own partitions. Defaults for XFCE (theme, window manager, desktop icons)
are in `/usr/share/plinius-desktop/xsession`; what the person sets in XFCE wins.

Other Wayland sessions (KDE Plasma on Wayland, for example) are compositors that want the display
hardware for themselves; the monitor cannot show them while phoc holds it, and they are not
listed.

### Kept apart from the phone

A desktop of its own on the monitor shares the phone's user, files and network, but not its
session:

- It gets a D-Bus session bus of its own (`dbus-run-session`): its services do not take the names
  Phosh has on the phone's bus.
- Autostart entries not meant for that desktop are hidden from it: Calls, Chatty, the calendar's
  alarms, the search indexer and the location agent run once, in Phosh's session, and do not ring
  or notify twice. GNOME's folder renaming is always hidden, so the phone's folders keep their
  names.
- X sessions get no `WAYLAND_DISPLAY`; the toolkits are told to use X11, so their apps open on the
  monitor, not on the phone.
- Logging out of the desktop, or a crash, brings the monitor back to the Phosh desktop.

## The desktop over VNC

Settings › Remote Access › Desktop over VNC switches a VNC server on for this boot
(`plinius-desktop.socket`, `pocketarch-wayvnc`). A VNC viewer on another computer logs in with the
phone's PIN; only then phoc makes a virtual screen right of the phone, with the Phosh desktop on
it. When the last viewer has been gone for ten seconds, the screen goes away and its windows come
back to the phone.

- **Networks:** the USB network by default; Wi-Fi, the hotspot and Ethernet adapters only if
  allowed on the same page; never mobile data. `/etc/plinius-desktop.conf` holds the choice.
- **The bar:** apps button (Phosh's folders and favorites, search by typing), the open windows,
  notifications, streaming, Bluetooth, network, sound, battery, the clock, and three dots for the
  desktop's settings: resolution (1280 × 720 up to 3840 × 2400), scale (100 % to 200 %) and the
  keyboard layout of the viewer's keyboard. Remote Access sets whether the bar sits at the top or
  the bottom edge.
- **Sound:** on the phone, or on the viewer's PC through a PulseAudio tunnel to its port 4713 (the
  PC needs a PulseAudio-compatible sound server that accepts it).
- **Standby:** with external power the phone stays awake while a viewer is connected; on battery
  it may sleep as usual and wakes from the phone itself.

## The desktop on a TV

The cast quick setting and the streaming icon in the desktop's bar list the TVs Schwupp finds
(Cast, DLNA, AirPlay, LG webOS). A TV shows either the phone's screen mirrored or the Phosh
desktop on a virtual screen in Full HD (`plinius-desktop-cast.service`), encoded as H.264 by the
phone's hardware encoder. Sound goes to the TV alone. Resolution, bitrate and sound per TV are in
Settings › Streaming. `pocketarch-remote` turns the phone into a touchpad and keyboard for the
desktop on the TV.

phoc has one virtual screen: VNC and TV show the same desktop. Whichever was first owns it, and
when it ends, the desktop ends for both. A TV joined from the desktop over VNC takes the sound
while it is there.

## Packages and files

| Part | Package |
|---|---|
| sessions, bar, menus, the monitor service | `pocketarch-desktop` (`/usr/lib/plinius-desktop/`) |
| the Displays, Remote Access and Streaming pages | `pocketarch-gnome-control-center` (`cc-plinius-external-display.c`, `cc-desktop-vnc-panel.c`) |
| virtual screen, window placement per screen | `pocketarch-phoc` |
| docking rules, lock shield on a second screen | `pocketarch-phosh` |
| VNC server | `pocketarch-wayvnc` |
| TVs | `schwupp`, `pocketarch-xdg-desktop-portal-wlr` |
| GPU for nested desktops | `pocketarch-wlroots0.20`, `pocketarch-xorg-xwayland`, `pocketarch-mutter`, `hybris-gbm` |
| XFCE's theme | `agata-gtk-theme` |
| labwc's theme | `labwc-themes` |

The settings for the monitor and the bar are the GSettings schema `org.plinius.desktop`:
`monitor-mode` (`desktop` or `mirror`), `monitor-session` (`phosh`, `gnome`, `labwc`, `sway`, or
the name of an X session file without `.desktop`, for example `xfce`; one that is gone counts as
`phosh`), `monitor-resolutions` (the mode kept per type of monitor, for example
`{'Acme Q27': '2560x1440@59.951'}`; `unknown` for one without vendor and model) and `bar-position`
(`top` or `bottom`). The virtual screen's resolution, scale, keyboard and sound of the
desktop are in `~/.config/plinius-desktop/settings.ini`.

## Checking

The session writes what it does to the journal of its unit:

```
journalctl --user -u plinius-desktop-monitor   # the monitor at the port
journalctl --user -u plinius-desktop           # the desktop over VNC
journalctl --user -u plinius-desktop-cast      # the desktop on a TV
```

Host tests: `tests/gcc/test_gcc_external_display.py` (the Displays page),
`tests/desktop/test_desktop_session.py` and `test_desktop_common.py` (the sessions),
`test_desktop_nested_gpu.py` (nested desktops on the GPU), `test_desktop_fullscreen.py`,
`test_desktop_xfce_theme.py`, `test_desktop_tv_not_docked.py`, `test_desktop_phosh_docked_phone.py`,
`test_desktop_phosh_tv_lock.py`.
