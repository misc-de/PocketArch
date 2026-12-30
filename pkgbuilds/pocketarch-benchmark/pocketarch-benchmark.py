#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Benchmark: how fast the phone's processor, memory, storage, graphics and neural unit are, and how
fast it runs the assistant's language models.

The measuring is done by pocketarch-benchmark-run, one process per part, and for the neural unit by a
service behind a socket (pocketarch-benchmark-npu.socket), as its device belongs to root. Both print
one line per value (bench-util.h); the language models are measured by pocketarch-benchmark-llm
(llama-bench) where GNOME Settings has loaded them. Every value is compared with that of a Volla Phone Plinius, which
gives 1000 points; a part has the geometric mean of its values, the phone that of its parts but the
language model's, which has points of its own: the total stays comparable without a model. The
runs are kept on the phone (~/.local/share/pocketarch-benchmark/runs.json). While it measures, the app
holds the Performance power profile where the phone has one (PerformanceHold), and notes whether the
phone held its processor below the top clock meanwhile, as its thermal rules do when it is warm: such a
run is marked, its points are those of a warm phone.
"""

import collections
import datetime
import gettext
import json
import locale
import math
import os
import shutil
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

APP_ID = "org.pocketarch.Benchmark"
RUNNER = "/usr/lib/pocketarch-benchmark/pocketarch-benchmark-run"
LLM_RUNNER = "/usr/lib/pocketarch-benchmark/pocketarch-benchmark-llm"
NPU_SOCKET = "/run/pocketarch-benchmark-npu.sock"
CPU_DIR = "/sys/devices/system/cpu"
CPUFREQ_DIR = CPU_DIR + "/cpufreq"
# How often the app looks whether the processor is held down while it measures
HELD_DOWN_S = 2
BLOCK_DIR = "/sys/dev/block"
REFERENCE_POINTS = 1000
KEEP_RUNS = 50
SHOW_RUNS = 10
# No line for this long: the part hangs (a driver), the next one gets its turn. The longest silence
# is the writing of the test file to a slow memory card.
SILENCE_S = 120
_ = gettext.translation("pocketarch-benchmark", fallback=True).gettext

# title and note are shown; reference is the value of a Volla Phone Plinius, None: shown without points
Test = collections.namedtuple("Test", "key title note unit reference lower_is_better", defaults=(False,))
# counted: part of the total; absent: shown for a test the phone does not have ("Not supported")
Area = collections.namedtuple("Area", "key title icon tests counted absent", defaults=(True, None))


def make_areas():
    one, every = _("One core"), _("All cores")
    megabytes, gigabytes = _("MB/s"), _("GB/s")
    frames, pictures, per_second = _("frames/s"), _("pictures/s"), _("per second")
    tokens = _("tokens/s")
    programs = (("compress", _("Compression"), megabytes, 248, 1270),
                ("sort", _("Sorting"), _("million numbers/s"), 14.3, 89),
                ("hash", _("Checksums"), megabytes, 80, 511),
                ("matrix", _("Matrices"), "GFLOPS", 21.8, 97),
                ("nbody", _("Physics"), _("million pairs/s"), 121.5, 562))
    cpu = [Test(f"cpu-single-{key}", title, one, unit, single, False) for key, title, unit, single, _m in programs]
    cpu += [Test(f"cpu-multi-{key}", title, every, unit, multi, False) for key, title, unit, _s, multi in programs]
    return [
        Area("cpu", _("Processor"), "pocketarch-benchmark-cpu-symbolic", cpu),
        Area("memory", _("Memory"), "pocketarch-benchmark-memory-symbolic", [
            Test("memory-read", _("Reading"), "", gigabytes, 15.9),
            Test("memory-write", _("Writing"), "", gigabytes, 15.4),
            Test("memory-copy", _("Copying"), "", gigabytes, 6.48),
            Test("memory-latency", _("Access Time"), _("Lower is better"), "ns", 130, True)]),
        Area("storage", _("Storage"), "drive-harddisk-solidstate-symbolic", [
            Test("storage-write", _("Writing"), _("One large file"), megabytes, 398),
            Test("storage-read", _("Reading"), _("One large file"), megabytes, 713),
            Test("storage-random-read", _("Random Reading"), _("Small blocks"), per_second, 53400),
            Test("storage-random-write", _("Random Writing"), _("Small blocks, each one saved"), per_second, 604)]),
        Area("gpu", _("Graphics"), "video-display-symbolic", [
            Test("gpu-geometry", _("Geometry"), _("921,600 triangles"), frames, 103.5),
            Test("gpu-shading", _("Lighting and Color"), _("Computed for every pixel"), frames, 41.3),
            Test("gpu-texture", _("Textures"), "", _("gigapixels/s"), 7.35),
            Test("gpu-compute", _("Computing"), "", "GFLOPS", 236)]),
        Area("npu", _("Neural Unit"), "pocketarch-benchmark-npu-symbolic", [
            Test("npu-int8", _("Image Recognition"), _("8-bit integers"), pictures, 830),
            Test("npu-float16", _("Image Recognition"), _("16-bit floating point"), pictures, 280),
            Test("npu-cpu", _("Image Recognition"), _("8-bit integers, on the processor for comparison"), pictures, None)]),
        # The median of four runs on the Plinius, with the assistant switched off and Android stopped
        Area("llm", _("Language Model"), "pocketarch-benchmark-llm-symbolic", [
            Test("llm-e2b-prompt", _("Reading the Question"), "Gemma 4 E2B", tokens, 182),
            Test("llm-e2b-answer", _("Writing the Answer"), "Gemma 4 E2B", tokens, 10.0),
            Test("llm-e4b-prompt", _("Reading the Question"), "Gemma 4 E4B", tokens, 57.8),
            Test("llm-e4b-answer", _("Writing the Answer"), "Gemma 4 E4B", tokens, 5.0)],
             counted=False, absent=_("Not installed")),
    ]


def unsupported_text(area):
    return area.absent or _("Not supported")


def messages():
    """What the measuring programs report, in the user's language."""
    return {
        "Not enough memory": _("Not enough free memory"),
        "Not enough free storage": _("Not enough free storage"),
        "The storage cannot be read past the cache": _("The storage could not be measured"),
        "The NPU cannot be used": _("The neural unit cannot be used"),
        "The GPU driver failed": _("The graphics driver failed"),
        "The language model failed": _("The language model failed"),
    }


# --- points ------------------------------------------------------------------------------------------------
def test_points(test, value):
    """The points of one value, None without a reference or a usable value."""
    if test.reference is None or not value or value <= 0:
        return None
    ratio = test.reference / value if test.lower_is_better else value / test.reference
    return REFERENCE_POINTS * ratio


def mean(points):
    """The geometric mean: twice as fast in one test counts the same in every test."""
    return math.exp(sum(math.log(p) for p in points) / len(points))


def area_points(area, values, unsupported=()):
    """The points of a part, None as long as one of its values is missing. A test the phone does not
    support (an NPU without float16, a language model not loaded) counts neither way: the part has
    the mean of the others."""
    points = [test_points(t, values.get(t.key)) for t in area.tests
              if t.reference is not None and t.key not in unsupported]
    return None if not points or None in points else mean(points)


def total_points(areas, values, unsupported=()):
    """The phone's points: the mean of the parts that are counted (not the language model)."""
    points = [area_points(a, values, unsupported) for a in areas if a.counted]
    return None if None in points else mean(points)


# --- texts -------------------------------------------------------------------------------------------------
def number(value):
    """Three digits or all before the comma, in the user's notation."""
    digits = 0 if value >= 100 else 1 if value >= 10 else 2
    return locale.format_string(f"%.{digits}f", value, grouping=True)


def points_text(points):
    return "–" if points is None else locale.format_string("%d", round(points), grouping=True)


def date_text(iso):
    """A run's date and time in the user's language and time zone."""
    try:
        when = datetime.datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return iso
    return GLib.DateTime.new_from_unix_local(int(when)).format("%x %R")


def cores_text(root=CPU_DIR):
    """The cores by their highest clock, "4 × 2.5 GHz + 4 × 2.0 GHz"; empty when unknown."""
    clocks = collections.Counter()
    try:
        names = os.listdir(root)
    except OSError:
        return ""
    for name in names:
        if name.startswith("cpu") and name[3:].isdigit():
            try:
                with open(f"{root}/{name}/cpufreq/cpuinfo_max_freq", encoding="ascii") as f:
                    clocks[int(f.read())] += 1
            except (OSError, ValueError):
                pass
    return " + ".join(f"{n} × {locale.format_string('%.1f', khz / 1e6)} GHz"
                      for khz, n in sorted(clocks.items(), reverse=True))


def held_down(root=None):
    """Whether a cpufreq policy is held below its top clock (scaling_max_freq < cpuinfo_max_freq).
    Where Android's init leaves scaling_max_freq to its system user only (the Plinius) it is not known,
    and nothing is said."""
    root = root or CPUFREQ_DIR
    try:
        names = os.listdir(root)
    except OSError:
        return False
    for name in names:
        if not name.startswith("policy"):
            continue
        try:
            with open(f"{root}/{name}/cpuinfo_max_freq", encoding="ascii") as f:
                top = int(f.read())
            with open(f"{root}/{name}/scaling_max_freq", encoding="ascii") as f:
                allowed = int(f.read())
        except (OSError, ValueError):
            continue
        if allowed < top:
            return True
    return False


def held_down_text():
    return _("The processor was held down: the phone was warm")


def llm_text(area, unsupported):
    """Below the language model: where to load one, or that its points stand apart."""
    if all(t.key in unsupported for t in area.tests):
        return _("No language model: Settings › Assistant › Voice Assistant")
    return _("Not part of the total")


def block_device(device, root=BLOCK_DIR):
    """The disk below a device number through encryption and partitions ("sdc", "mmcblk0"), or None."""
    path = f"{root}/{os.major(device)}:{os.minor(device)}"
    for _step in range(8):
        path = os.path.realpath(path)
        try:
            below = sorted(os.listdir(f"{path}/slaves"))
        except OSError:
            below = []
        if below:
            path = f"{path}/slaves/{below[0]}"
        elif os.path.exists(f"{path}/partition"):
            path = os.path.dirname(path)
        else:
            return os.path.basename(path) if os.path.exists(path) else None
    return None


def storage_text(directory, find=block_device):
    """Which storage holds directory: the system can also live on a memory card."""
    try:
        name = find(os.stat(directory).st_dev) or ""
    except OSError:
        return ""
    if name.startswith("mmcblk"):
        return _("Memory card")
    return _("Internal storage") if name else ""


def results_text(areas, run):
    """A run as text for the clipboard."""
    values, unsupported = run["values"], run.get("unsupported", [])
    lines = [f"{_('Benchmark')} · {date_text(run['date'])}",
             f"{_('Total')}: {points_text(total_points(areas, values, unsupported))}"]
    if run.get("held_down"):
        lines.append(held_down_text())
    for area in areas:
        detail = run.get("details", {}).get(area.key)
        lines += ["", f"{area.title}: {points_text(area_points(area, values, unsupported))}"
                  + (f" ({detail})" if detail else "")]
        for test in area.tests:
            title = f"{test.title}, {test.note}" if test.note else test.title
            if test.key in values:
                lines.append(f"  {title}: {number(values[test.key])} {test.unit}")
            elif test.key in unsupported:
                lines.append(f"  {title}: {unsupported_text(area)}")
    return "\n".join(lines) + "\n"


# --- the runs kept ------------------------------------------------------------------------------------------
def valid_run(run):
    return (isinstance(run, dict) and isinstance(run.get("date"), str) and isinstance(run.get("values"), dict)
            and all(isinstance(v, (int, float)) and v > 0 for v in run["values"].values())
            and isinstance(run.get("details", {}), dict) and isinstance(run.get("held_down", False), bool)
            and isinstance(run.get("unsupported", []), list)
            and all(isinstance(k, str) for k in run.get("unsupported", [])))


def take_over_old_runs(data, cache):
    """Named plinius-benchmark before: its runs come along, its leftovers of the storage test go."""
    old, new = os.path.join(data, "plinius-benchmark"), os.path.join(data, "pocketarch-benchmark")
    if os.path.isdir(old) and not os.path.exists(new):
        try:
            os.rename(old, new)
        except OSError as e:
            print(f"pocketarch-benchmark: {e}", file=sys.stderr)
    shutil.rmtree(os.path.join(cache, "plinius-benchmark"), ignore_errors=True)


class Runs:
    """The last runs, oldest first."""

    def __init__(self, path):
        self.path, self.runs = path, []
        try:
            with open(path, encoding="utf-8") as f:
                stored = json.load(f)
            self.runs = [r for r in stored if valid_run(r)] if isinstance(stored, list) else []
        except (OSError, ValueError):
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".new", "w", encoding="utf-8") as f:
                json.dump(self.runs, f, indent=1)
            os.replace(self.path + ".new", self.path)
        except OSError as e:
            print(f"pocketarch-benchmark: {e}", file=sys.stderr)

    def add(self, run):
        self.runs = [*self.runs, run][-KEEP_RUNS:]
        self.save()

    def clear(self):
        self.runs = []
        self.save()


# --- measuring ----------------------------------------------------------------------------------------------
POWER_PROFILES = ("org.freedesktop.UPower.PowerProfiles", "/org/freedesktop/UPower/PowerProfiles",
                  "org.freedesktop.UPower.PowerProfiles")


class PerformanceHold:
    """Holds the Performance power profile while the app measures (pocketarch-power-profiles, as
    power-profiles-daemon does for games): on the Edge 50 Ultra its thermal rules throttle only from
    45 °C instead of 38 °C on the back. Without the service or without the profile (the Plinius)
    nothing happens; the hold ends with release() or when the app leaves the bus."""

    def __init__(self, get_bus=lambda: Gio.bus_get_sync(Gio.BusType.SYSTEM, None)):
        self.get_bus = get_bus
        self.bus = self.cookie = None
        self.wanted = False

    def call(self, method, parameters, reply, callback, interface=POWER_PROFILES[2]):
        name, path, _iface = POWER_PROFILES
        self.bus.call(name, path, interface, method, parameters, reply and GLib.VariantType(reply),
                      Gio.DBusCallFlags.NONE, -1, None, callback)

    def hold(self):
        self.wanted = True
        try:
            self.bus = self.bus or self.get_bus()
        except GLib.Error as e:
            print(f"pocketarch-benchmark: no system bus: {e.message}", file=sys.stderr)
            return
        self.call("Get", GLib.Variant("(ss)", (POWER_PROFILES[2], "Profiles")), "(v)", self.on_profiles,
                  "org.freedesktop.DBus.Properties")

    def on_profiles(self, bus, result):
        try:
            profiles = bus.call_finish(result).unpack()[0]
        except GLib.Error:
            return  # no power profiles on this phone
        if self.wanted and any(p.get("Profile") == "performance" for p in profiles):
            self.call("HoldProfile", GLib.Variant("(sss)", ("performance", "Measuring", APP_ID)), "(u)", self.on_held)

    def on_held(self, bus, result):
        try:
            cookie = bus.call_finish(result).unpack()[0]
        except GLib.Error as e:
            print(f"pocketarch-benchmark: no Performance profile: {e.message}", file=sys.stderr)
            return
        self.cookie = cookie
        if not self.wanted:  # the run ended before the answer came
            self.release()

    def release(self):
        self.wanted = False
        if self.cookie is not None:
            self.call("ReleaseProfile", GLib.Variant("(u)", (self.cookie,)), None, None)
            self.cookie = None


def parse_line(line):
    """("result", key, value), ("info", key, text), ("error", text, None), or None: drivers print too."""
    kind, _sep, rest = line.partition(" ")
    if kind == "error":
        return kind, rest, None
    key, _sep, value = rest.partition(" ")
    if kind == "info":
        return kind, key, value
    if kind == "result":
        try:
            value = float(value)
        except ValueError:
            return None
        return (kind, key, value) if math.isfinite(value) else None
    return None


class Measurement:
    """Runs the parts one after the other. Calls on_start(area), on_line(area, parsed line) and
    on_end(area, error or None) as they go, and on_done() after the last part unless stopped."""

    def __init__(self, areas, directory, on_start, on_line, on_end, on_done):
        self.left, self.directory = list(areas), directory
        self.on_start, self.on_line, self.on_end, self.on_done = on_start, on_line, on_end, on_done
        self.area = self.process = self.connection = self.stream = self.error = None
        self.silence = 0
        self.cancel = Gio.Cancellable()
        self.next()

    def next(self):
        if not self.left:
            self.area = None
            self.on_done()
            return
        self.area, self.error = self.left.pop(0), None
        self.on_start(self.area)
        try:
            source = self.connect() if self.area.key == "npu" else self.spawn(self.area.key)
        except GLib.Error as e:
            print(f"pocketarch-benchmark: {e.message}", file=sys.stderr)
            self.error = "The NPU cannot be used" if self.area.key == "npu" else e.message
            self.finish()
            return
        self.stream = Gio.DataInputStream.new(source)
        self.read()

    def spawn(self, part):
        argv = [LLM_RUNNER] if part == "llm" else [RUNNER, part]
        if part == "storage":
            os.makedirs(self.directory, exist_ok=True)
            argv.append(self.directory)
        self.process = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE)
        return self.process.get_stdout_pipe()

    def connect(self):
        address = Gio.UnixSocketAddress.new(NPU_SOCKET)
        self.connection = Gio.SocketClient().connect(address, None)
        return self.connection.get_input_stream()

    def read(self):
        self.silence = GLib.timeout_add_seconds(SILENCE_S, self.on_silence)
        self.stream.read_line_async(GLib.PRIORITY_DEFAULT, self.cancel, self.on_read)

    def on_read(self, stream, result):
        if self.silence:
            GLib.source_remove(self.silence)
            self.silence = 0
        try:
            line, _length = stream.read_line_finish_utf8(result)
        except GLib.Error as e:
            if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                return
            line = None
        if line is None:
            self.finish()
            return
        parsed = parse_line(line)
        if parsed and parsed[0] == "error":
            self.error = parsed[1]
        elif parsed:
            self.on_line(self.area, parsed)
        self.read()

    def on_silence(self):
        self.silence = 0
        self.error = "No answer"
        self.close()
        return GLib.SOURCE_REMOVE

    def close(self):
        """Ends the running part; reading then comes to its end."""
        if self.process:
            self.process.force_exit()
            self.process = None
        if self.connection:
            # The service notices with its next line
            self.connection.get_socket().shutdown(True, True)
            self.connection.close(None)
            self.connection = None

    def finish(self):
        area, error = self.area, self.error
        self.close()
        self.on_end(area, error)
        self.next()

    def stop(self):
        self.cancel.cancel()
        if self.silence:
            GLib.source_remove(self.silence)
            self.silence = 0
        self.left, self.area = [], None
        self.close()


# --- the window --------------------------------------------------------------------------------------------
class AreaRow(Adw.ExpanderRow):
    """One part of the phone: its points, while it is measured how far it is, below it its values."""

    def __init__(self, area):
        super().__init__(title=area.title)
        self.area = area
        self.add_prefix(Gtk.Image(icon_name=area.icon))
        self.progress = Gtk.ProgressBar(valign=Gtk.Align.CENTER, visible=False)
        self.progress.set_size_request(72, -1)
        self.add_suffix(self.progress)
        self.points = Gtk.Label(label="–")
        self.points.add_css_class("numeric")
        self.points.add_css_class("heading")
        self.add_suffix(self.points)
        self.labels = {}
        for test in area.tests:
            row = Adw.ActionRow(title=test.title, subtitle=test.note)
            self.labels[test.key] = Gtk.Label(label="–")
            self.labels[test.key].add_css_class("numeric")
            row.add_suffix(self.labels[test.key])
            self.add_row(row)

    def show_values(self, values, detail, unsupported=()):
        self.progress.set_visible(False)
        self.points.set_visible(True)
        self.points.set_label(points_text(area_points(self.area, values, unsupported)))
        self.set_subtitle(GLib.markup_escape_text(detail))
        for test in self.area.tests:
            self.show_value(test, values.get(test.key), test.key in unsupported)

    def show_value(self, test, value, unsupported=False):
        if unsupported:
            self.labels[test.key].set_label(unsupported_text(self.area))
        else:
            self.labels[test.key].set_label(f"{number(value)} {test.unit}" if value else "–")

    def show_progress(self, values, unsupported=()):
        """Which test runs now: the first one without a value."""
        done = sum(t.key in values or t.key in unsupported for t in self.area.tests)
        self.points.set_visible(False)
        self.progress.set_visible(True)
        self.progress.set_fraction(done / len(self.area.tests))
        if done < len(self.area.tests):
            test = self.area.tests[done]
            self.set_subtitle(GLib.markup_escape_text(f"{test.title} · {test.note}" if test.note else test.title))


class Window(Adw.ApplicationWindow):
    def __init__(self, app, runs, directory):
        super().__init__(application=app, title=_("Benchmark"), default_width=380, default_height=760)
        self.app, self.runs, self.directory = app, runs, directory
        self.areas = make_areas()
        self.measurement, self.inhibited, self.run, self.watch = None, 0, None, 0
        self.performance = PerformanceHold()

        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        menu = Gio.Menu()
        menu.append(_("_Copy Results"), "app.copy")
        menu.append(_("C_lear Earlier Runs…"), "app.clear")
        menu.append(_("_About Benchmark"), "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text=_("Main Menu")))
        view.add_top_bar(header)
        self.banner = Adw.Banner(title=_("Power Saver is on: the results will be lower"))
        view.add_top_bar(self.banner)
        self.power = Gio.PowerProfileMonitor.dup_default()
        self.power.connect("notify::power-saver-enabled", lambda *_a: self.show_power())
        self.show_power()
        self.toasts = Adw.ToastOverlay(child=self.build())
        view.set_content(self.toasts)
        self.set_content(view)
        self.connect("close-request", self.on_close)
        self.show_last()

    def build(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=12, margin_bottom=24,
                      margin_start=12, margin_end=12)
        score = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.total = Gtk.Label(label="–")
        self.total.add_css_class("benchmark-total")
        self.total.add_css_class("numeric")
        self.caption = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
        self.caption.add_css_class("dim-label")
        score.append(self.total)
        score.append(self.caption)
        box.append(score)
        self.button = Gtk.Button(halign=Gtk.Align.CENTER, use_underline=True)
        self.button.add_css_class("pill")
        self.button.connect("clicked", self.on_button)
        box.append(self.button)
        group = Adw.PreferencesGroup()
        self.rows = {}
        for area in self.areas:
            self.rows[area.key] = AreaRow(area)
            group.add(self.rows[area.key])
        box.append(group)
        self.earlier = Adw.PreferencesGroup(title=_("Earlier Runs"))
        self.earlier_rows = []
        box.append(self.earlier)
        return Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=Adw.Clamp(maximum_size=480, child=box))

    # --- showing ---
    def show_power(self):
        self.banner.set_revealed(self.power.get_power_saver_enabled())

    def show_button(self):
        running = self.measurement is not None
        self.button.set_label(_("_Stop") if running else _("_Start"))
        if running:
            self.button.remove_css_class("suggested-action")
        else:
            self.button.add_css_class("suggested-action")
        self.app.lookup_action("copy").set_enabled(not running and self.run is not None)
        self.app.lookup_action("clear").set_enabled(not running and bool(self.runs.runs))

    def show_last(self):
        self.run = self.runs.runs[-1] if self.runs.runs else None
        self.show_run()

    def show_run(self):
        """The run shown (none: dashes) and the ones before it."""
        values = self.run["values"] if self.run else {}
        details, errors = (self.run or {}).get("details", {}), (self.run or {}).get("errors", {})
        unsupported = (self.run or {}).get("unsupported", [])
        for area in self.areas:
            self.rows[area.key].show_values(values, errors.get(area.key) or details.get(area.key, ""),
                                            unsupported)
        self.total.set_label(points_text(total_points(self.areas, values, unsupported)))
        if not self.run:
            self.caption.set_label(_("Takes a few minutes. Close other apps first."))
        else:
            caption = _("{date}\nA Volla Phone Plinius has {points} points").format(
                date=date_text(self.run["date"]), points=points_text(REFERENCE_POINTS))
            if self.run.get("held_down"):
                caption += "\n" + held_down_text()
            self.caption.set_label(caption)
        for row in self.earlier_rows:
            self.earlier.remove(row)
        self.earlier_rows = []
        for run in reversed(self.runs.runs[-SHOW_RUNS - 1:-1]):
            row = Adw.ActionRow(title=GLib.markup_escape_text(date_text(run["date"])))
            if run.get("held_down"):
                row.set_subtitle(GLib.markup_escape_text(held_down_text()))
            label = Gtk.Label(label=points_text(total_points(self.areas, run["values"],
                                                             run.get("unsupported", []))))
            label.add_css_class("numeric")
            row.add_suffix(label)
            self.earlier.add(row)
            self.earlier_rows.append(row)
        self.earlier.set_visible(bool(self.earlier_rows))
        self.show_button()

    # --- measuring ---
    def on_button(self, button):
        if self.measurement:
            self.stop()
        else:
            self.start()

    def start(self):
        self.run = {"date": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                    "values": {}, "details": {}, "errors": {}, "unsupported": []}
        for area in self.areas:
            self.rows[area.key].show_values({}, _("Waiting"))
        self.total.set_label("…")
        self.caption.set_label(_("Measuring. Leave the phone alone until it is done."))
        # With the screen off the phone would go to sleep
        self.inhibited = self.app.inhibit(self, Gtk.ApplicationInhibitFlags.IDLE
                                          | Gtk.ApplicationInhibitFlags.SUSPEND, _("Measuring"))
        self.performance.hold()
        self.watch = GLib.timeout_add_seconds(HELD_DOWN_S, self.on_watch)
        self.on_watch()
        # Before its first callback: a part that cannot start ends right away
        self.measurement = True
        self.show_button()
        measurement = Measurement(self.areas, self.directory, self.on_start, self.on_line, self.on_end, self.on_done)
        if self.measurement:
            self.measurement = measurement

    def on_watch(self):
        if held_down():
            self.run["held_down"] = True
        return GLib.SOURCE_CONTINUE

    def release(self):
        self.measurement = None
        if self.watch:
            GLib.source_remove(self.watch)
            self.watch = 0
        self.performance.release()
        if self.inhibited:
            self.app.uninhibit(self.inhibited)
            self.inhibited = 0

    def stop(self):
        """Back to the last whole run."""
        measurement = self.measurement
        self.release()
        measurement.stop()
        self.show_last()

    def on_start(self, area):
        if area.key == "cpu":
            self.run["details"]["cpu"] = cores_text()
        self.rows[area.key].show_progress(self.run["values"], self.run["unsupported"])

    def on_line(self, area, parsed):
        kind, key, value = parsed
        if kind == "info":
            if key == "gpu-name":
                self.run["details"]["gpu"] = value
            elif key == "unsupported" and value in [t.key for t in area.tests]:
                self.run["unsupported"].append(value)
                self.rows[area.key].show_value(next(t for t in area.tests if t.key == value), None, True)
                self.rows[area.key].show_progress(self.run["values"], self.run["unsupported"])
            return
        for test in area.tests:
            if test.key == key and value > 0:
                self.run["values"][key] = value
                self.rows[area.key].show_value(test, value)
        self.rows[area.key].show_progress(self.run["values"], self.run["unsupported"])

    def on_end(self, area, error):
        values = self.run["values"]
        if area.key == "storage":
            # Only now: the first run creates the directory
            self.run["details"]["storage"] = storage_text(self.directory)
        elif area.key == "llm":
            self.run["details"]["llm"] = llm_text(area, self.run["unsupported"])
        if error is None and any(t.key not in values and t.key not in self.run["unsupported"]
                                 for t in area.tests):
            # A driver that crashed ends without a word
            error = "No answer"
        if error is not None:
            print(f"pocketarch-benchmark: {area.key}: {error}", file=sys.stderr)
            self.run["errors"][area.key] = messages().get(error, _("The test failed"))
        self.rows[area.key].show_values(values, self.run["errors"].get(area.key)
                                        or self.run["details"].get(area.key, ""), self.run["unsupported"])

    def on_done(self):
        self.release()
        # A run without any value would only push a good one down the list
        if self.run["values"]:
            self.runs.add(self.run)
        self.show_run()

    def on_close(self, window):
        if self.measurement:
            self.stop()
        return False


# --- the app ----------------------------------------------------------------------------------------------
CSS = ".benchmark-total { font-size: 56px; font-weight: 800; }"


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Adw.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        for name, handler in (("copy", self.on_copy), ("clear", self.on_clear), ("about", self.on_about)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", handler)
            self.add_action(action)
        self.set_accels_for_action("window.close", ["<Control>w"])

    def do_activate(self):
        window = self.get_active_window()
        if not window:
            data, cache = GLib.get_user_data_dir(), GLib.get_user_cache_dir()
            take_over_old_runs(data, cache)
            window = Window(self, Runs(os.path.join(data, "pocketarch-benchmark", "runs.json")),
                            os.path.join(cache, "pocketarch-benchmark"))
        window.present()

    def on_copy(self, action, param):
        window = self.get_active_window()
        window.get_clipboard().set(results_text(window.areas, window.run))
        window.toasts.add_toast(Adw.Toast(title=_("Results copied")))

    def on_clear(self, action, param):
        dialog = Adw.AlertDialog(heading=_("Clear Earlier Runs?"), body=_("The results of all runs are deleted."))
        dialog.add_response("cancel", _("_Cancel"))
        dialog.add_response("clear", _("C_lear"))
        dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self.on_clear_response)
        dialog.present(self.get_active_window())

    def on_clear_response(self, dialog, response):
        window = self.get_active_window()
        if response == "clear" and window and not window.measurement:
            window.runs.clear()
            window.show_last()

    def on_about(self, action, param):
        Adw.AboutDialog(application_name=_("Benchmark"), application_icon=APP_ID, version="0.1",
                        license_type=Gtk.License.MIT_X11,
                        comments=_("Measures the speed of the processor, memory, storage, graphics and neural unit."),
                        ).present(self.get_active_window())


def main(argv=None):
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    return App().run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    sys.exit(main())
