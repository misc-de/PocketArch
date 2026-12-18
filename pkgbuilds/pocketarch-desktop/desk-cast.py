#!/usr/bin/python3
"""Streaming at the bar's screen icon: the TVs Schwupp finds, and the desktop on one of them
with its sound. Over VNC the TV shows the same desktop as the viewer's PC (phoc has one virtual
screen), and the sound goes to the TV while it is there. A second click on the TV's button stops
it; a TV that asks for a PIN (AirPlay) gets it here. The settings per TV (resolution, bitrate)
are in GNOME Settings › Streaming, the button at the foot. Schwupp searches only while the card
is open. A click on the icon again or next to the card closes it."""
import sys

import desk_common as common  # noqa: E402

_ = common._

PIDFILE = "plinius-desk-cast.pid"
SCHWUPP = "de.cais.Schwupp"
OBJECT = "/de/cais/Schwupp/Cast"
INTERFACE = "de.cais.Schwupp.Cast1"
PROPERTIES = "org.freedesktop.DBus.Properties"
# Schwupp starts through D-Bus activation the first time; its answer may take a moment then
CALL_TIMEOUT_MS = 10000


def desktop_tvs(props):
    """The TVs that can show the desktop: [(id, name, description, icon)], by name."""
    actions = props.get("Actions") or {}
    tvs = [tuple(d) for d in props.get("Devices") or [] if "desktop" in actions.get(d[0], [])]
    return sorted(tvs, key=lambda d: d[1].lower())


def tv_status(props, tv_id, description):
    """What the TV's row says: what happens with the desktop there, or what it is."""
    if props.get("ActiveDevice") != tv_id:
        return description
    if props.get("Source") != "desktop":
        return _("In use")
    return {"connecting": _("Connecting…"),
            "pin": _("Enter the PIN shown on the TV"),
            "starting": _("Starting…"),
            "streaming": _("Showing the desktop")}.get(props.get("State"), description)


def streaming_here(props, tv_id):
    """Whether this TV gets the desktop now or is on its way to it."""
    return (props.get("ActiveDevice") == tv_id and props.get("Source") == "desktop"
            and props.get("State", "idle") != "idle")


class CastCard:
    """The card's content; bus calls go through self.bus (Gio.DBusConnection)."""

    def __init__(self, gtk, gio, glib, bus):
        self.Gtk, self.Gio, self.GLib, self.bus = gtk, gio, glib, bus
        self.props = {}
        self.available = False
        # Whether Schwupp has answered; until then a spinner (it may have to start first, which
        # took over 5 s on the phone: the card must not wait for it)
        self.loaded = False
        self.gone = False
        # What was typed of the PIN: the rows are built anew on each change Schwupp reports
        self.pin = ""

    def load(self):
        """Asks Schwupp for its state without waiting; the rows follow its answer."""
        def done(bus, result):
            try:
                self.props = bus.call_finish(result).unpack()[0]
                self.available = bool(self.props.get("DesktopAvailable"))
            except self.GLib.Error as error:
                print("cast:", error.message, flush=True)
                self.props, self.available = {}, False
            first = not self.loaded
            self.loaded = True
            if self.gone:
                return
            self.show()
            # Schwupp searches while the card is open, from its first answer on
            if first and self.available:
                self.call("StartDiscovery")

        self.bus.call(SCHWUPP, OBJECT, PROPERTIES, "GetAll",
                      self.GLib.Variant("(s)", (INTERFACE,)), None,
                      self.Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None, done)

    def call(self, method, args=None, start=True):
        """Calls Schwupp without waiting; what changes comes back through its signal."""
        flags = self.Gio.DBusCallFlags.NONE if start else self.Gio.DBusCallFlags.NO_AUTO_START

        def done(bus, result):
            try:
                bus.call_finish(result)
            except self.GLib.Error as error:
                print("cast", method + ":", error.message, flush=True)
            if not self.gone:
                self.refresh()
            common.refresh_bar("cast")

        self.bus.call(SCHWUPP, OBJECT, INTERFACE, method, args, None, flags, CALL_TIMEOUT_MS,
                      None, done)

    def build(self, card, header):
        self.card = card
        self.list = self.Gtk.Box(orientation=self.Gtk.Orientation.VERTICAL, spacing=4)
        card.pack_start(self.list, False, False, 0)
        # The TVs, their state and Schwupp's errors as they change, while the card is there
        # (the resident menus stay when it goes); Schwupp searches as long as the card asks
        subscription = self.bus.signal_subscribe(SCHWUPP, PROPERTIES, "PropertiesChanged",
                                                 OBJECT, None, self.Gio.DBusSignalFlags.NONE,
                                                 self.on_changed)
        card.connect("destroy", self.on_destroy, subscription)
        # The card is there at once, with a spinner; Schwupp's answer fills it
        self.show()
        self.load()

    def on_destroy(self, _card, subscription):
        self.gone = True
        self.bus.signal_unsubscribe(subscription)
        if self.available:
            self.bus.call(SCHWUPP, OBJECT, INTERFACE, "StopDiscovery", None, None,
                          self.Gio.DBusCallFlags.NO_AUTO_START, CALL_TIMEOUT_MS, None, None)

    def on_changed(self, _bus, _sender, _path, _interface, _signal, params):
        interface, changed, invalidated = params.unpack()
        if interface != INTERFACE:
            return
        common.refresh_bar("cast")
        if not self.loaded:
            return  # The answer that is on its way brings it
        # The new values come with the signal: no round trip to Schwupp for them
        self.props.update(changed)
        self.available = bool(self.props.get("DesktopAvailable"))
        if invalidated or not changed:
            self.refresh()
        else:
            self.show()

    def refresh(self):
        """Schwupp's state anew, shown when it comes."""
        self.load()

    def show(self):
        for child in self.list.get_children():
            self.list.remove(child)
        if not self.loaded:
            self.list.pack_start(self.searching(), False, False, 0)
        elif not self.available:
            self.list.pack_start(self.dim(_("Streaming is not available")), False, False, 0)
        else:
            tvs = desktop_tvs(self.props)
            if not tvs:
                self.list.pack_start(self.searching() if self.props.get("Discovering")
                                     else self.dim(_("No TVs found")), False, False, 0)
            for tv in tvs:
                self.list.pack_start(self.row(*tv), False, False, 0)
                if streaming_here(self.props, tv[0]) and self.props.get("State") == "pin":
                    self.list.pack_start(self.pin_row(), False, False, 0)
            if self.props.get("Error"):
                self.list.pack_start(self.dim(self.props["Error"]), False, False, 0)
        self.list.show_all()

    def searching(self):
        """A spinner and "Looking for TVs…": Schwupp starting, or searching with none found yet."""
        row = self.Gtk.Box(spacing=8)
        spinner = self.Gtk.Spinner()
        spinner.start()
        row.pack_start(spinner, False, False, 0)
        row.pack_start(self.dim(_("Looking for TVs…")), False, False, 0)
        return row

    def dim(self, text):
        label = self.Gtk.Label(label=text, xalign=0)
        label.set_line_wrap(True)
        label.get_style_context().add_class("desk-dim")
        return label

    def row(self, tv_id, name, description, icon):
        Gtk = self.Gtk
        here = streaming_here(self.props, tv_id)
        row = Gtk.Box(spacing=10)
        row.get_style_context().add_class("desk-item")
        row.pack_start(Gtk.Image.new_from_icon_name(icon or "video-display-symbolic",
                                                    Gtk.IconSize.DND), False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title = Gtk.Label(label=name, xalign=0)
        title.set_ellipsize(3)  # Pango.EllipsizeMode.END
        if here:
            title.get_style_context().add_class("desk-unread")
        text.pack_start(title, False, False, 0)
        text.pack_start(self.dim(tv_status(self.props, tv_id, description)), False, False, 0)
        row.pack_start(text, True, True, 0)
        button = Gtk.Button(label=_("Stop") if here else _("Stream"))
        button.set_valign(Gtk.Align.CENTER)
        button.connect("clicked", self.on_button, tv_id, here)
        row.pack_start(button, False, False, 0)
        return row

    def on_button(self, _button, tv_id, here):
        if here:
            # Only what Schwupp sends now ends; plinius-desktop-cast goes with it
            self.call("Disconnect", start=False)
        else:
            self.call("ConnectDesktop", self.GLib.Variant("(s)", (tv_id,)))

    def pin_row(self):
        """The PIN the TV shows, typed here: the card takes the keyboard for it."""
        Gtk = self.Gtk
        row = Gtk.Box(spacing=8)
        entry = Gtk.Entry()
        entry.set_placeholder_text(_("PIN"))
        entry.set_input_purpose(Gtk.InputPurpose.DIGITS)
        entry.set_text(self.pin)
        entry.connect("changed", lambda e: setattr(self, "pin", e.get_text()))
        button = Gtk.Button(label=_("OK"))

        def submit(*_args):
            pin = entry.get_text().strip()
            if pin:
                self.pin = ""
                self.call("SubmitPin", self.GLib.Variant("(s)", (pin,)), start=False)

        entry.connect("activate", submit)
        button.connect("clicked", submit)
        row.pack_start(entry, True, True, 0)
        row.pack_start(button, False, False, 0)
        common.take_keyboard(self.card)
        entry.grab_focus()
        return row


TITLE = _("Stream to a TV")


def build(card, header):
    """The card's content, in a process of its own or in the resident menus."""
    from gi.repository import Gio, GLib, Gtk
    CastCard(Gtk, Gio, GLib, Gio.bus_get_sync(Gio.BusType.SESSION, None)).build(card, header)
    common.settings_buttons(card, [(_("Streaming Settings"),
                                    ["gnome-control-center", "streaming"])])


def main():
    opened = common.open_card(PIDFILE, TITLE)
    if opened is None:
        return
    window, card, header, pidfile = opened
    build(card, header)
    common.run_card(window, pidfile)


if __name__ == "__main__":
    sys.exit(main())
