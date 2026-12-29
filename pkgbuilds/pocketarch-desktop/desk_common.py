"""Shared by the session and the bar's menus of the desktop over VNC: settings (resolution, sound,
keyboard; the bar's edge in GSettings), the virtual screen, sound through a tunnel to the viewer's PC, the menus' windows."""
import configparser
import copy
import gettext
import json
import math
import os
import shutil
import subprocess
import time

_ = gettext.translation("plinius-desktop", fallback=True).gettext

DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "plinius-desktop")
SETTINGS = os.path.join(DIR, "settings.ini")
# Of plinius-desktop.service, gone when the session ends
RUNTIME_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "plinius-desktop")
CTL_SOCKET = os.path.join(RUNTIME_DIR, "wayvnc.sock")
# The virtual screen's name and the bar's file: outside RUNTIME_DIR, which systemd removes with
# the VNC session, while the desktop on a TV may still own the screen (plinius-desktop-cast)
SCREEN_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "plinius-desktop-screen")
OUTPUT_FILE = os.path.join(SCREEN_DIR, "output")
# The monitor at the phone's port the desktop is on (plinius-desktop-monitor.service)
MONITOR_FILE = os.path.join(SCREEN_DIR, "monitor")
# wlroots' names of the connectors a monitor is plugged into (DisplayPort over USB-C, HDMI); not
# the phone's panel (DSI-, eDP-), the virtual screen (HEADLESS-) or writeback connectors (Virtual-)
EXTERNAL_PREFIXES = ("DP-", "HDMI-", "DVI-")
# The phone's own panel
PANEL_PREFIXES = ("DSI-", "eDP-", "LVDS-")
# X sessions a monitor may show instead of the bar's desktop (GNOME Settings › Displays lists
# them), each in a rootful Xwayland of its own on the monitor, drawn with glamor on the GPU
# (pocketarch-xorg-xwayland)
XSESSIONS = "/usr/share/xsessions"
# GNOME has no X session any more: its shell runs nested, in a window of phoc's (mutter-devkit,
# installed from GNOME Settings › Displays) that is made fullscreen on the monitor
GNOME_SHELL = "gnome-shell"
MUTTER_DEVKIT = "/usr/lib/mutter-devkit"
GNOME_SESSION = {"name": "gnome", "exec": "gnome-shell --devkit --no-x11",
                 "desktop_names": "GNOME", "wayland": True, "window": "org.gnome.Mutter.Mdk"}
# labwc and Sway run nested too, each in a window of phoc's (wlroots' Wayland backend: labwc names
# it "labwc", Sway leaves wlroots' name). They draw on the GPU with wlroots' GLES2 renderer
# (pocketarch-wlroots0.20): their frames go to phoc as gralloc handles over android_wlegl, as
# their apps' frames come to them, since Adreno imports no RGB dma-bufs (doc/graphics.md).
# WLR_EGL_BIND_WAYLAND_DISPLAY lets their apps hand over gralloc buffers.
# wlroots' Wayland backend by name: the phone's session sets WLR_BACKENDS=drm,libinput for phoc,
# and with that inherited Sway took the DRM device phoc holds ("Unable to create backend").
GPU_ENV = {"WLR_BACKENDS": "wayland", "WLR_RENDERER": "gles2", "WLR_EGL_BIND_WAYLAND_DISPLAY": "1"}
# labwc with the app menu and its windows in a bar of its own, always at the bottom (labwc-bar.sh
# starts it; labwc's own menu is a right click on the background).
# It would hand its display to systemd and D-Bus on a DRM backend only; never from here, the
# phone's apps would start on the monitor then
LABWC_BAR = "/usr/share/plinius-desktop/labwc/waybar.jsonc"
LABWC_START = "/usr/lib/plinius-desktop/labwc-bar.sh"
# Our defaults for labwc (its theme labAdwaita-dark, the key and the menu for the apps), first in
# XDG_CONFIG_DIRS: labwc takes the first rc.xml and menu.xml it finds, those of the user's own in
# ~/.config/labwc before these
LABWC_CONFIG = "/usr/share/plinius-desktop/labwc/xdg"
LABWC_SESSION = {"name": "labwc", "exec": f"labwc -s '{LABWC_START} {LABWC_BAR}'",
                 "desktop_names": "labwc:wlroots", "wayland": True, "window": "labwc",
                 "env": dict(GPU_ENV, LABWC_UPDATE_ACTIVATION_ENV="0",
                             PLINIUS_DESKTOP_BAR="bottom"),
                 "config_dirs": LABWC_CONFIG}
# Sway with its own defaults, without the files of /etc/sway/config.d: Arch's
# 50-systemd-user.conf there hands its display to systemd, the phone's apps would start on the
# monitor. plinius-desktop-session writes that copy before Sway starts
SWAY_DEFAULTS = "/etc/sway/config"
SWAY_CONFIG = os.path.join(SCREEN_DIR, "sway-config")
SWAY_SESSION = {"name": "sway", "exec": f"sway -c {SWAY_CONFIG}", "desktop_names": "sway",
                "wayland": True, "window": "wlroots", "env": dict(GPU_ENV),
                "config": SWAY_CONFIG}
MONITOR_MODES = ("desktop", "mirror")
# Sizes that are a TV's shape, not millimeters (as phoc's phys_size_is_aspect_ratio())
ASPECT_RATIOS = ((1600, 900), (1600, 1000), (160, 90), (160, 100), (16, 9), (16, 10))
CLIENT_FILE = os.path.join(RUNTIME_DIR, "client")
# The port wayvnc takes over from plinius-desktop.socket
VNC_PORT = 5900
PHONE_SINK = "hal_output"
DESKTOP_SINK = "plinius_desktop"
# The desktop on a TV: an output of its own the phone does not play; Schwupp sends what reaches it
TV_SINK = "plinius_tv"
# A monitor at the phone's port: its own sink while it is plugged (audio-hal-bridge, DisplayPort)
DISPLAY_SINK = "hal_display"

RESOLUTIONS = [("1280x720", "1280 × 720"),
               ("1600x900", "1600 × 900"), ("1920x1080", "1920 × 1080"),
               ("1920x1200", "1920 × 1200"), ("2560x1440", "2560 × 1440"),
               ("2560x1600", "2560 × 1600"), ("3840x2160", "3840 × 2160"),
               ("3840x2400", "3840 × 2400")]
SCALES = [("1", "100 %"), ("1.25", "125 %"), ("1.5", "150 %"), ("1.75", "175 %"), ("2", "200 %")]
LAYOUTS = [("us", _("English (US)")), ("gb", _("English (UK)")), ("de", _("German")),
           ("ch", _("German (Switzerland)")), ("fr", _("French")), ("es", _("Spanish")),
           ("it", _("Italian")), ("nl", _("Dutch")), ("pl", _("Polish")), ("pt", _("Portuguese")),
           ("ru", _("Russian"))]
DEFAULTS = {"resolution": "1920x1080", "scale": "1.5", "sound": "phone"}


def system_keyboard():
    """The first layout of the phone's settings, as wayvnc writes it ("de-nodeadkeys"); else US."""
    from gi.repository import Gio
    schema = "org.gnome.desktop.input-sources"
    try:
        for kind, layout in Gio.Settings.new(schema).get_value("sources").unpack():
            if kind == "xkb" and layout:
                return layout.replace("+", "-")
    except Exception as error:  # A missing schema aborts in GLib before this; anything else is no reason to stop
        print("input sources:", error, flush=True)
    return "us"


def load():
    parser = configparser.ConfigParser()
    parser.read(SETTINGS)
    values = dict(DEFAULTS)
    if parser.has_section("desktop"):
        values.update(parser["desktop"])
    if "keyboard" not in values:
        values["keyboard"] = system_keyboard()
    return values


def save(values):
    parser = configparser.ConfigParser()
    parser["desktop"] = values
    os.makedirs(DIR, exist_ok=True)
    with open(SETTINGS, "w") as f:
        parser.write(f)


# The bar's edge: GNOME Settings › Remote Access sets it, the session moves the bar when it changes
SCHEMA = "org.plinius.desktop"
BAR_POSITIONS = ("top", "bottom")


def bar_position():
    """ "top" or "bottom"; top without the schema (as its default). A session with a bar of its
    own (labwc) names that one's edge in PLINIUS_DESKTOP_BAR."""
    if os.environ.get("PLINIUS_DESKTOP_BAR") in BAR_POSITIONS:
        return os.environ["PLINIUS_DESKTOP_BAR"]
    from gi.repository import Gio
    source = Gio.SettingsSchemaSource.get_default()
    if source is None or source.lookup(SCHEMA, True) is None:
        return "top"
    value = Gio.Settings.new(SCHEMA).get_string("bar-position")
    return value if value in BAR_POSITIONS else "top"


def monitor_setup():
    """(mode, session) for a monitor at the phone's port: ("desktop", "phosh") without the
    schema or its keys (as their defaults)."""
    from gi.repository import Gio
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(SCHEMA, True) if source is not None else None
    if schema is None or not schema.has_key("monitor-mode"):
        return "desktop", "phosh"
    settings = Gio.Settings.new(SCHEMA)
    mode = settings.get_string("monitor-mode")
    return (mode if mode in MONITOR_MODES else "desktop",
            settings.get_string("monitor-session") or "phosh")


def monitor_type(state):
    """The type of a monitor (its entry of outputs()) as GNOME Settings names it in
    monitor-resolutions: vendor and model, "unknown" for one that tells neither."""
    return f"{state['make']} {state['model']}".strip() or "unknown"


def _monitor_resolutions():
    """The settings when they have monitor-resolutions, else None."""
    from gi.repository import Gio
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(SCHEMA, True) if source is not None else None
    if schema is None or not schema.has_key("monitor-resolutions"):
        return None
    return Gio.Settings.new(SCHEMA)


def monitor_resolution(kind):
    """The mode kept for a type of monitor, "2560x1440@59.951"; None without one."""
    settings = _monitor_resolutions()
    return settings.get_value("monitor-resolutions").unpack().get(kind) if settings else None


def forget_resolution(kind):
    """The mode kept for a type of monitor goes: GNOME Settings shows the one it has."""
    from gi.repository import Gio, GLib
    settings = _monitor_resolutions()
    kept = settings.get_value("monitor-resolutions").unpack() if settings else {}
    if kept.pop(kind, None) is not None:
        settings.set_value("monitor-resolutions", GLib.Variant("a{ss}", kept))
        Gio.Settings.sync()


def monitor_scale(size, mode):
    """The scale phoc gives a monitor of this size in mm ("550x310", None: not known) in a mode
    ("2560x1440@59.951"), as its phoc_utils_compute_scale(): it only works it out when the
    monitor is plugged in, not when the mode changes."""
    width, height = (int(v) for v in mode.split("@")[0].split("x"))
    try:
        phys_width, phys_height = (int(v) for v in size.split("x"))
    except (AttributeError, ValueError):
        return 1.0
    # Some TVs tell their shape in place of their size
    if not phys_width or not phys_height or (phys_width, phys_height) in ASPECT_RATIOS:
        return 1.0
    most = min(height / 540, width / 360)
    step = 0.25 if most < 2 else 0.5 if most < 3 else 1
    most = max(1.0, math.floor(most / step) * step)
    return float(min(math.ceil(height / phys_height * 25.4 / 180), most))


def find_session(name):
    """The session of that name a monitor can show: GNOME's shell, labwc or Sway nested in a
    window of phoc's, or an X session (its file without ".desktop" in XSESSIONS):
    {"name", "exec", "desktop_names", "wayland"}; None when there is none or its program is
    gone. Other Wayland sessions are compositors of their own, a monitor of the phone's cannot
    show them."""
    if not name or "/" in name or name == "phosh":
        return None
    nested = {GNOME_SESSION["name"]: (GNOME_SESSION, lambda: shutil.which(GNOME_SHELL)
                                      and os.access(MUTTER_DEVKIT, os.X_OK)),
              LABWC_SESSION["name"]: (LABWC_SESSION, lambda: shutil.which("labwc")),
              SWAY_SESSION["name"]: (SWAY_SESSION, lambda: shutil.which("sway")
                                     and os.path.isfile(SWAY_DEFAULTS))}
    if name in nested:
        session, there = nested[name]
        return copy.deepcopy(session) if there() else None
    path = os.path.join(XSESSIONS, name + ".desktop")
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8")
        entry = parser["Desktop Entry"]
    except (configparser.Error, KeyError, UnicodeDecodeError):
        return None
    command = entry.get("Exec", "").strip()
    try_exec = entry.get("TryExec", "").strip()
    if not command or (try_exec and not shutil.which(try_exec)):
        return None
    names = [n for n in entry.get("DesktopNames", "").split(";") if n]
    return {"name": name, "exec": command, "desktop_names": ":".join(names), "wayland": False}


def panel_output(outs):
    """The phone's own panel among wlr-randr's outputs, None when it is not there."""
    return next((name for name in outs if name.startswith(PANEL_PREFIXES)), None)


def anchor_to_bar(window, side):
    """Puts a menu window at the bar's end on side (GtkLayerShell.Edge.LEFT or RIGHT), at the
    edge the bar is on, with the same gaps whichever edge that is."""
    from gi.repository import GtkLayerShell
    edge = GtkLayerShell.Edge.TOP if bar_position() == "top" else GtkLayerShell.Edge.BOTTOM
    GtkLayerShell.set_anchor(window, side, True)
    GtkLayerShell.set_anchor(window, edge, True)
    GtkLayerShell.set_margin(window, side, 8)
    GtkLayerShell.set_margin(window, edge, 6)


def run(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    print(" ".join(cmd), "->", result.returncode, result.stderr.strip(), flush=True)
    return result


def virtual_output():
    """The name of the virtual screen, None when there is none."""
    try:
        with open(OUTPUT_FILE) as f:
            return f.read().strip() or None
    except OSError:
        return None


def monitor_output():
    """The name of the monitor the desktop is on, None when it is on none."""
    try:
        with open(MONITOR_FILE) as f:
            return f.read().strip() or None
    except OSError:
        return None


def external_outputs(outs=None):
    """The monitors plugged into the phone, in wlr-randr's order, switched on or not."""
    outs = outputs() if outs is None else outs
    return [name for name in outs if name.startswith(EXTERNAL_PREFIXES)]


def set_resolution(resolution):
    """The size of the virtual screen."""
    output = virtual_output()
    if output:
        run(["wlr-randr", "--output", output, "--custom-mode", resolution])


def plain_address(address):
    """An IPv4 viewer on the dual-stack socket shows as ::ffff:10.15.19.111."""
    return address.removeprefix("::ffff:") if address else address


def _relay_sockets(port, proc):
    """This phone's ends of the connections to its own PORT: those of the relays."""
    sockets = set()
    for name in ("tcp", "tcp6"):
        try:
            with open(os.path.join(proc, "net", name)) as f:
                rows = f.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            # Established (01), the remote end on PORT
            if len(fields) > 9 and fields[3] == "01" and \
                    int(fields[2].rpartition(":")[2], 16) == port:
                sockets.add(f"socket:[{fields[9]}]")
    return sockets


def _ssh_client(pid, proc):
    """The address an SSH login of process PID came from (SSH_CONNECTION), or None."""
    try:
        with open(os.path.join(proc, pid, "environ"), "rb") as f:
            env = f.read().split(b"\0")
    except OSError:
        return None
    for var in env:
        if var.startswith(b"SSH_CONNECTION="):
            return plain_address(var[15:].decode(errors="replace").split(" ")[0]) or None
    return None


def _started(pid, proc):
    try:
        with open(os.path.join(proc, pid, "stat")) as f:
            return int(f.read().rpartition(")")[2].split()[19])
    except (OSError, ValueError, IndexError):
        return 0


def viewer_address(address, port=VNC_PORT, proc="/proc"):
    """The viewer's address as wayvnc gives it. A viewer that comes in through SSH (PhoneBridge
    relays each connection with an ssh to 127.0.0.1:5900) shows as 127.0.0.1: then it is the
    computer the newest relay's SSH login came from."""
    address = plain_address(address)
    if not address or not (address == "::1" or address.startswith("127.")):
        return address
    sockets = _relay_sockets(port, proc)
    relays = []
    for pid in os.listdir(proc) if sockets else ():
        if not pid.isdigit():
            continue
        try:
            fds = os.listdir(os.path.join(proc, pid, "fd"))
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(proc, pid, "fd", fd))
            except OSError:
                continue
            if link in sockets:
                client = _ssh_client(pid, proc)
                if client:
                    relays.append((_started(pid, proc), client))
                break
    return max(relays)[1] if relays else address


def client_address():
    out = run(["wayvncctl", "-S", CTL_SOCKET, "-j", "client-list"]).stdout
    try:
        clients = json.loads(out)
    except ValueError:
        return None
    return viewer_address(clients[0].get("address")) if clients else None


def sinks():
    return run(["pactl", "list", "sinks", "short"]).stdout


def set_sound(target):
    """Default sink and every playing stream to the phone, to the monitor the desktop is on,
    through a tunnel to the viewer's PC or, with the desktop on a TV, to the TV's sink (the
    phone stays silent)."""
    sink = PHONE_SINK
    if target == "desktop":
        current = sinks()
        sink = DESKTOP_SINK
        if monitor_output() and DISPLAY_SINK in current.split():
            sink = DISPLAY_SINK
        elif DESKTOP_SINK not in current:
            address = client_address()
            if address:
                run(["pactl", "load-module", "module-tunnel-sink",
                     f"server=tcp:{address}:4713", f"sink_name={DESKTOP_SINK}",
                     "sink_properties=device.description=Desktop"])
            elif TV_SINK in current:
                sink = TV_SINK
            else:
                return False
    route_sound(sink)
    return True


def route_sound(sink):
    """The default sink and every playing stream to sink."""
    run(["pactl", "set-default-sink", sink])
    for line in run(["pactl", "list", "sink-inputs", "short"]).stdout.splitlines():
        run(["pactl", "move-sink-input", line.split()[0], sink])


def drop_desktop_sound():
    """Back to the phone and the tunnel gone, once the session ended."""
    set_sound("phone")
    for line in run(["pactl", "list", "modules", "short"]).stdout.splitlines():
        if "module-tunnel-sink" in line and DESKTOP_SINK in line:
            run(["pactl", "unload-module", line.split()[0]])


def make_tv_sink():
    """The TV's sink, while the desktop is on a TV (a null sink: only its monitor is heard)."""
    if TV_SINK not in sinks():
        run(["pactl", "load-module", "module-null-sink", f"sink_name={TV_SINK}",
             "sink_properties=device.description=TV"])


def sound_to_tv():
    """The sound to the TV that joined the desktop over VNC: into the TV's sink, which Schwupp
    sends along with the picture."""
    make_tv_sink()
    route_sound(TV_SINK)


def drop_tv_sink(back="phone"):
    """The TV's sink gone once the desktop left the TV, the sound back to the phone, or with
    back "desktop" to the viewer's PC while the desktop over VNC still has its output there."""
    if back == "desktop" and DESKTOP_SINK in sinks():
        route_sound(DESKTOP_SINK)
    else:
        set_sound("phone")
    for line in run(["pactl", "list", "modules", "short"]).stdout.splitlines():
        fields = line.split("\t")
        if len(fields) > 2 and fields[1] == "module-null-sink" \
                and f"sink_name={TV_SINK}" in fields[2].split():
            run(["pactl", "unload-module", fields[0]])


LOGIN = "org.freedesktop.login1"


def screen_locked(bus):
    """Whether the lock screen is up, asked on the system bus: logind's LockedHint of the session
    in front on seat0, which Phosh sets with its lock screen (org.gnome.ScreenSaver only says
    whether the display is off). Only this user's session and a clear no count as unlocked."""
    from gi.repository import Gio, GLib

    def prop(path, kind, name):
        return bus.call_sync(LOGIN, path, "org.freedesktop.DBus.Properties", "Get",
                             GLib.Variant("(ss)", (f"{LOGIN}.{kind}", name)),
                             GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NONE,
                             1000, None).unpack()[0]
    try:
        path = prop("/org/freedesktop/login1/seat/seat0", "Seat", "ActiveSession")[1]
        return prop(path, "Session", "User")[0] != os.getuid() \
            or prop(path, "Session", "LockedHint") is not False
    except GLib.Error:
        return True


def close_when_locked(quit):
    """Menus never show above the lock screen: quit now if locked, and once it locks.

    Returns False when the screen is locked already.
    """
    from gi.repository import Gio
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

    def on_signal(_bus, _sender, _path, _iface, _signal, params):
        # Active: another session came to the front, e.g. on a text console
        if {"LockedHint", "Active"} & set(params.unpack()[1]) and screen_locked(bus):
            quit()

    # Before the question, so a lock right after it is not missed
    bus.signal_subscribe(LOGIN, "org.freedesktop.DBus.Properties", "PropertiesChanged", None,
                         f"{LOGIN}.Session", Gio.DBusSignalFlags.NONE, on_signal)
    close_when_locked.bus = bus  # keep the connection
    return not screen_locked(bus)


def scope_name(app_id, suffix):
    """Unit name of an app's own scope, escaped the way systemd-escape does it."""
    if app_id.endswith(".desktop"):
        app_id = app_id[:-len(".desktop")]
    safe = "".join(c if c.isascii() and (c.isalnum() or c in ":_.")
                   else "".join(f"\\x{b:02x}" for b in c.encode()) for c in app_id)
    return f"app-desktop-{safe or 'app'}-{suffix}.scope"


def start_in_scope(app_id, argv, env=None):
    """Starts a program from the desktop in a scope of its own, as Phosh does with the apps it
    starts: inside plinius-desktop.service, the session's end took the program with it, and so
    did the kernel's OOM killer ending any one of its processes; and a user service is no app to
    plinius-appaccess, which allows it everything. systemd-run moves itself into the scope and
    only then runs the program, so not one of its processes starts in the service. Moving the
    program after it was started (StartTransientUnit with its pid) left every child it made
    before behind. Returns the process, None if it could not be started."""
    # Digits only, as systemd's own scopes: the part after the last dash is no part of the app id
    unit = scope_name(app_id, f"{os.getpid()}{time.monotonic_ns()}")
    try:
        return subprocess.Popen(["systemd-run", "--user", "--scope", "--collect", "--quiet",
                                 f"--unit={unit}", "--", *argv], env=env)
    except OSError as e:
        print("launch failed:", e, flush=True)
        return None


MENU_PIDFILES = ["plinius-desk-apps.pid", "plinius-desk-settings.pid", "plinius-desk-network.pid",
                 "plinius-desk-battery.pid", "plinius-desk-sound.pid", "plinius-desk-bluetooth.pid",
                 "plinius-desk-notifications.pid", "plinius-desk-cast.pid"]
# The app menu that waits hidden for the whole session (desk-apps.py --resident): SIGUSR1 shows
# or hides it, SIGUSR2 only hides it, SIGTERM ends it
RESIDENT_APPS_PIDFILE = "plinius-desk-apps.resident"


def close_all_menus():
    """The session ends: no menu stays behind."""
    close_other_menus(None)


def close_other_menus(own):
    """Only one menu at a time: opening one closes the others."""
    import signal
    runtime = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    for name in MENU_PIDFILES:
        if name != own:
            signal_menu(os.path.join(runtime, name), b"desk-", signal.SIGTERM)
    if own != "plinius-desk-apps.pid":
        # Hidden, not ended: it stays ready for the next click
        signal_menu(os.path.join(runtime, RESIDENT_APPS_PIDFILE), b"--resident", signal.SIGUSR2)


def signal_menu(pidfile, marker, signum):
    """Sends signum to the menu in pidfile if that process still is one (marker in its
    command line): a pid left behind may belong to another program by now."""
    try:
        with open(pidfile) as f:
            pid = int(f.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            if marker in f.read():
                os.kill(pid, signum)
    except (OSError, ValueError):
        pass


def click_catcher(monitor, on_click):
    """An invisible layer over the screen above the bar: a click next to the menu closes it.

    Map it before the menu so the menu stays above it. It keeps clear of the bar
    (exclusive zone 0 respects the bar's), so the bar's buttons still work.
    """
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, Gtk, GtkLayerShell

    window = Gtk.Window()
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "plinius-desk-catcher")
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    for edge in (GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT,
                 GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM):
        GtkLayerShell.set_anchor(window, edge, True)
    GtkLayerShell.set_exclusive_zone(window, 0)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    GtkLayerShell.set_monitor(window, monitor)
    visual = window.get_screen().get_rgba_visual()
    if visual:
        window.set_visual(visual)
    window.set_app_paintable(True)

    def draw(widget, cr):
        cr.set_source_rgba(0, 0, 0, 0)
        cr.set_operator(1)  # cairo.OPERATOR_SOURCE
        cr.paint()
        return True

    window.connect("draw", draw)
    window.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                      | Gdk.EventMask.TOUCH_MASK)
    # Closed when the button or finger comes up, not when it goes down: hidden on the press, the
    # catcher would keep GTK's implicit grab of that press (its release never comes), and every
    # later click of the process would go to it, a click on the menu closing it at once
    window.connect("button-press-event", lambda *a: True)
    window.connect("button-release-event", lambda *a: on_click() or True)
    window.connect("touch-event",
                   lambda w, event: (event.type == Gdk.EventType.TOUCH_END and on_click()) or True)
    window.show_all()
    return window


def outputs():
    """{name: {"enabled": bool, "position": "x,y", "mode": "WxH", "scale": float, "transform": str,
    "rate": "WxH@R", "modes": {"WxH@R": "WxH@RHz"}, "make": str, "model": str, "size": "WxH"}} from
    wlr-randr: an output's lines are indented below its name, the next unindented line starts the
    next output. "rate" is the mode with its refresh rate in Hz with three decimals, "modes" are all
    it offers, with the text wlr-randr takes for each; "size" is in mm."""
    result, current = {}, None
    out = subprocess.run(["wlr-randr"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line and not line[0].isspace():
            current = line.split()[0]
            result[current] = {"enabled": False, "position": None, "mode": None, "scale": None,
                               "transform": "normal", "rate": None, "modes": {}, "make": "",
                               "model": "", "size": None}
        elif current:
            text = line.strip()
            # "(current)", or with others: "(preferred, current)" (the phone's panel, a monitor)
            flags = text[text.rfind("(") + 1:-1].split(", ") if text.endswith(")") else ()
            if " px" in text:
                size, _px, rest = text.partition(" px")
                # "3840x2160 px, 60.000000 Hz (current)"; a virtual screen has no rate
                rate = rest.lstrip(", ").split(" Hz")[0] if " Hz" in rest else None
                mode = f"{size}@{float(rate):.3f}" if rate else None
                if mode:
                    result[current]["modes"].setdefault(mode, f"{size}@{rate}Hz")
                if "current" in flags:
                    result[current]["mode"], result[current]["rate"] = size, mode
            elif text.startswith(("Make:", "Model:")):
                key, value = text.split(":", 1)
                result[current][key.lower()] = value.strip()
            elif text.startswith("Physical size:"):
                result[current]["size"] = text.split(":", 1)[1].split()[0]
            elif text.startswith("Scale:"):
                result[current]["scale"] = float(text.split(":", 1)[1])
            elif text.startswith("Enabled:"):
                result[current]["enabled"] = text.split(":", 1)[1].strip() == "yes"
            elif text.startswith("Position:"):
                result[current]["position"] = text.split(":", 1)[1].strip()
            elif text.startswith("Transform:"):
                result[current]["transform"] = text.split(":", 1)[1].strip()
    return result


# Scoped to its window: the resident menus (desk-apps.py --resident) load every menu's style
INFO_CSS = b"""
window.desk-info { background: transparent; }
.desk-info .desk-card {
  background-color: rgba(20, 22, 28, 0.94);
  border: 1px solid rgba(255, 255, 255, 0.10);
  border-radius: 16px;
  padding: 18px 20px;
  color: #eeeeee;
}
.desk-info .desk-title { font-size: 16px; font-weight: bold; }
.desk-info .desk-key { opacity: 0.65; }
.desk-info .desk-section { font-weight: bold; margin-top: 8px; }
.desk-info .desk-dim { opacity: 0.65; font-size: 12px; }
.desk-info .desk-unread { font-weight: bold; }
.desk-info .desk-card button.toggle:checked { background: #1793d1; color: #ffffff; }
.desk-info .desk-card button.flat { padding: 2px 6px; min-height: 0; min-width: 0; }
.desk-info .desk-card scale { min-width: 200px; }
.desk-info .desk-item { padding: 4px 0; }
"""

# How an open menu closes: None ends the menu's own process (Gtk.main_quit); the resident
# menus set their own, which only takes the menu away
CLOSE = None


def close_menu():
    """Closes the open menu: a button that started something, a click next to it."""
    if CLOSE is not None:
        CLOSE()
        return
    from gi.repository import Gtk
    Gtk.main_quit()

# The bar's modules that a menu changes: waybar refreshes one on SIGRTMIN + its "signal"
BAR_SIGNALS = {"sound": 8, "notifications": 9, "bluetooth": 10, "cast": 11}


def refresh_bar(module):
    """The bar shows a change made in a menu at once, not at its next interval."""
    run(["pkill", f"-RTMIN+{BAR_SIGNALS[module]}", "-x", "waybar"])


def virtual_monitor(display):
    """The virtual screen is the one without a physical size."""
    for i in range(display.get_n_monitors()):
        monitor = display.get_monitor(i)
        if monitor.get_width_mm() == 0:
            return monitor
    return None


def desktop_monitor(display):
    """The screen of the bar and its menus: the virtual screen, else the monitor the desktop is
    on, found by its place in the layout (GTK 3 knows no connector names)."""
    monitor = virtual_monitor(display)
    name = monitor_output()
    if monitor is not None or name is None:
        return monitor
    position = (outputs().get(name) or {}).get("position")
    try:
        x, y = (int(v) for v in position.split(","))
    except (AttributeError, ValueError):
        return None
    for i in range(display.get_n_monitors()):
        candidate = display.get_monitor(i)
        geometry = candidate.get_geometry()
        if (geometry.x, geometry.y) == (x, y):
            return candidate
    return None


def close_running(pidfile):
    """A second click on a menu's icon: the menu of pidfile, if it is open, gets SIGTERM; True
    then. A pid that another program has meanwhile is left alone."""
    import signal
    try:
        with open(pidfile) as f:
            pid = int(f.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            if b"desk-" in f.read():
                os.kill(pid, signal.SIGTERM)
                return True
    except (OSError, ValueError):
        pass
    return False


def claim_menu(pidname):
    """The start of every bar menu: (virtual screen, pid file), or None when nothing opens. A
    second click on the icon closes the open menu instead; no menu above the lock screen (it
    closes when the screen locks) or without the desktop's screen (never on the phone, e.g. VNC
    just ended or the monitor was pulled). The other menus close, and the pid file names this process."""
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk

    pidfile = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), pidname)
    if close_running(pidfile) or not close_when_locked(Gtk.main_quit):
        return None
    monitor = desktop_monitor(Gdk.Display.get_default())
    if monitor is None:
        return None
    close_other_menus(pidname)
    with open(pidfile, "w") as f:
        f.write(str(os.getpid()))
    return monitor, pidfile


def style_cards():
    """The cards' style for the whole screen (dark like the bar), once per process."""
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk

    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
    provider = Gtk.CssProvider()
    provider.load_from_data(INFO_CSS)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def card_window(monitor, title):
    """The window of a card at the bar's right end on monitor, the title on top: (window,
    card, header); header is the title's row, for a switch next to it."""
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gtk, GtkLayerShell

    window = Gtk.Window()
    window.get_style_context().add_class("desk-info")
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "plinius-desk-info")
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    anchor_to_bar(window, GtkLayerShell.Edge.RIGHT)
    GtkLayerShell.set_monitor(window, monitor)
    visual = window.get_screen().get_rgba_visual()
    if visual:
        window.set_visual(visual)
    window.set_app_paintable(True)

    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    card.get_style_context().add_class("desk-card")
    card.set_size_request(320, -1)
    window.add(card)
    header = Gtk.Box(spacing=8)
    label = Gtk.Label(label=title, xalign=0)
    label.get_style_context().add_class("desk-title")
    header.pack_start(label, True, True, 0)
    card.pack_start(header, False, False, 0)
    return window, card, header


def open_card(pidname, title):
    """The window of a bar menu in a process of its own: a card with the title on top.

    Returns (window, card, header, pidfile), or None when nothing opens: a click on the
    icon again closes the open card, and no card opens above the lock screen or without the
    virtual screen. A click next to the card or another menu closes it (run_card shows it)."""
    claimed = claim_menu(pidname)
    if claimed is None:
        return None
    monitor, pidfile = claimed
    style_cards()
    click_catcher(monitor, close_menu)
    return (*card_window(monitor, title), pidfile)


def take_keyboard(widget):
    """The keyboard for an entry on a card: a layer surface gets none unless it asks, and on
    demand it gives it back with a click elsewhere."""
    from gi.repository import GtkLayerShell
    GtkLayerShell.set_keyboard_mode(widget.get_toplevel(), GtkLayerShell.KeyboardMode.ON_DEMAND)


def settings_buttons(card, buttons):
    """The buttons at a card's foot, each opening a page of GNOME Settings (or another
    program) in a scope of its own and closing the card: [(label, argv)]."""
    from gi.repository import Gtk

    row = Gtk.Box(spacing=8)
    for label, argv in buttons:
        def on_button(_button, argv=argv):
            start_in_scope(os.path.basename(argv[0]), argv)
            close_menu()

        button = Gtk.Button(label=label)
        button.connect("clicked", on_button)
        row.pack_start(button, True, True, 0)
    card.pack_start(row, False, False, 4)


def run_card(window, pidfile):
    """Shows a card from open_card until it closes, then forgets its pid."""
    import signal
    from gi.repository import GLib, Gtk

    window.connect("destroy", Gtk.main_quit)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    window.show_all()
    Gtk.main()
    try:
        os.unlink(pidfile)
    except OSError:
        pass


def info_popup(pidname, title, rows, button_label, button_cmd, more_buttons=()):
    """A card with details at the bar's right end, in a process of its own: rows() gives
    [(label, value)] or a text; a row with the value None heads a section. A click on the
    icon again, next to the card or another menu closes it."""
    opened = open_card(pidname, title)
    if opened is None:
        return
    window, card, _header, pidfile = opened
    info_rows(card, rows(), button_label, button_cmd, more_buttons)
    run_card(window, pidfile)


def info_rows(card, content, button_label, button_cmd, more_buttons=()):
    """Fills a card with details (content as rows() of info_popup gives it, None while they
    are still being gathered) and its buttons. Returns a function that puts other details in
    place of these."""
    from gi.repository import Gtk

    holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    card.pack_start(holder, False, False, 0)
    gone = []
    holder.connect("destroy", lambda _w: gone.append(True))

    def show(content):
        if gone:
            return  # Closed before the details came
        for child in holder.get_children():
            holder.remove(child)
        if content is None:
            # Being gathered: the card is there at once, the details follow
            spinner = Gtk.Spinner()
            spinner.start()
            holder.pack_start(spinner, False, False, 8)
        elif isinstance(content, str):
            holder.pack_start(Gtk.Label(label=content, xalign=0), False, False, 0)
        else:
            grid = Gtk.Grid(column_spacing=16, row_spacing=6)
            for i, (key, value) in enumerate(content):
                k = Gtk.Label(label=key, xalign=0)
                if value is None:
                    k.get_style_context().add_class("desk-section")
                    grid.attach(k, 0, i, 2, 1)
                    continue
                k.get_style_context().add_class("desk-key")
                v = Gtk.Label(label=value, xalign=0)
                v.set_line_wrap(True)
                grid.attach(k, 0, i, 1, 1)
                grid.attach(v, 1, i, 1, 1)
            holder.pack_start(grid, False, False, 0)
        holder.show_all()

    show(content)
    settings_buttons(card, [(button_label, button_cmd), *more_buttons])
    return show


def gather(rows, show):
    """rows() in a thread of its own (nmcli and upower take up to 0.3 s), then show(result)
    in the main loop: the card is there at once."""
    import threading
    from gi.repository import GLib

    def work():
        try:
            content = rows()
        except Exception as error:  # Whatever went wrong, the card says so instead of spinning
            print("details:", error, flush=True)
            content = _("Not available")

        def present():
            show(content)
            return False
        GLib.idle_add(present)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread
