# The measuring tools that run on the phone, with what of them runs on the host:
#   tools/motion-probe.py  - records sensor-proxy-bridge's Motion/Gravity signals (D-Bus faked
#                            here) and splits a recording into movements (--analyze, real);
#   tools/face-flash.py    - the light patterns of liveness check A, a GTK 4 window (faked here,
#                            with a small main loop that runs its timers and frames);
#   tools/face-flash-analyze.py - recording + pattern log -> delay and brightness per pattern,
#                            on a synthetic recording whose face follows the patterns;
#   tools/atci-probe.py    - AT commands through the RIL's ATCI channel: the parcels it reads and
#                            writes, against a libgbinder compiled for this test. What no host can
#                            say is whether the transaction codes, the vendor stability and the
#                            shape of the answer are the ones the modem's RIL really uses - those
#                            were read off the phone, and a fake only plays back this file's own
#                            idea of them.
#   tools/mdm-trap.py      - the modem monitor's traps through md_monitor's callback, against the
#                            same libgbinder; the same holds for its codes and parcels.

import json
import math
import random
import runpy
import struct
import subprocess
import sys
import types

import pytest

from conftest import TOOLS, compile_c, load_script

MOTION = TOOLS / "motion-probe.py"
FLASH = TOOLS / "face-flash.py"
ANALYZE = TOOLS / "face-flash-analyze.py"
ATCI = TOOLS / "atci-probe.py"
MDM_TRAP = TOOLS / "mdm-trap.py"


@pytest.fixture
def fake_gi(monkeypatch):
    """Installs namespaces in place of gi.repository.<name> for what a test imports."""
    gi = pytest.importorskip("gi")
    repository = pytest.importorskip("gi.repository")

    def install(**names):
        real = gi.require_version
        monkeypatch.setattr(gi, "require_version",
                            lambda ns, version: None if ns in names else real(ns, version))
        for n, obj in names.items():
            monkeypatch.setattr(repository, n, obj, raising=False)
            monkeypatch.setitem(sys.modules, "gi.repository." + n, obj)
    return install


# --- motion-probe: recording ----------------------------------------------------------------------

class Params:
    def __init__(self, *values):
        self.values = values

    def unpack(self):
        return self.values


def motion_fakes(events):
    """Gio/GLib for record(): the main loop delivers events [(µs, signal, (x, y, z))], then the
    timer that ends the recording."""
    state = {"now": 0, "subscribed": [], "calls": [], "timeout": None}

    class Bus:
        def signal_subscribe(self, *args):
            state["subscribed"].append(args)

        def call_sync(self, *args):
            state["calls"].append(args)

    class MainLoop:
        def run(self):
            on_signal = state["subscribed"][0][6]
            for t, signal, xyz in events:
                state["now"] = 5_000_000 + t
                on_signal(None, ":1.5", "/net/hadess/SensorProxy/Gravity",
                          "org.plinius.SensorProxyBridge.Gravity", signal, Params(*xyz))
            state["timeout"][1]()

        def quit(self):
            state["quit"] = True

    gio = types.SimpleNamespace(
        bus_get_sync=lambda bus_type, cancellable: state.setdefault("bus", Bus()),
        BusType=types.SimpleNamespace(SYSTEM="system"),
        DBusSignalFlags=types.SimpleNamespace(NONE=0), DBusCallFlags=types.SimpleNamespace(NONE=0))

    def timeout_add_seconds(seconds, fn):
        state["timeout"] = (seconds, fn)
    glib = types.SimpleNamespace(get_monotonic_time=lambda: state["now"], MainLoop=MainLoop,
                                 timeout_add_seconds=timeout_add_seconds)
    state["now"] = 5_000_000  # start of the recording
    return gio, glib, state


def test_record_claims_both_signals_and_writes_the_csv(fake_gi, monkeypatch, tmp_path):
    gio, glib, state = motion_fakes([(20_000, "Motion", (0.5, -0.25, 0.125)),
                                     (40_000, "Gravity", (0.0, 9.81, 0.1234))])
    fake_gi(Gio=gio, GLib=glib)
    out = tmp_path / "run.csv"
    monkeypatch.setattr(sys, "argv", [str(MOTION), str(out), "7"])
    runpy.run_path(str(MOTION), run_name="__main__")
    assert out.read_text() == "t,source,x,y,z\n0.020,m,0.500,-0.250,0.125\n0.040,g,0.000,9.810,0.123\n"
    assert state["subscribed"][0][:6] == (
        "net.hadess.SensorProxy", "org.plinius.SensorProxyBridge.Gravity", None,
        "/net/hadess/SensorProxy/Gravity", None, 0)
    assert [c[:4] for c in state["calls"]] == [
        ("net.hadess.SensorProxy", "/net/hadess/SensorProxy/Gravity",
         "org.plinius.SensorProxyBridge.Gravity", "ClaimMotion"),
        ("net.hadess.SensorProxy", "/net/hadess/SensorProxy/Gravity",
         "org.plinius.SensorProxyBridge.Gravity", "ClaimGravity")]
    assert state["timeout"][0] == 7 and state["quit"]


# --- motion-probe: analysis -----------------------------------------------------------------------

def recording(path):
    """33 Hz (so no gap is exactly REST_GAP): rest, a shake along x, rest, a slow push along y
    while the phone tilts by 90°, rest."""
    rows = ["t,source,x,y,z"]
    for k in range(234):
        t = k * 0.03
        if k <= 32:
            m = (0.1, 0, 0)                                   # below REST: no movement
        elif k <= 66:
            m = (2.0 if (k - 33) // 5 % 2 == 0 else -2.0, 0, 0)  # 34 samples, 7 half-swings
        elif 167 <= k <= 200:
            m = (0, 0.6, 0)                                   # above REST, too weak to swing
        else:
            m = (0, 0, 0)
        g = (0, 0, 9.81) if k < 200 else (0, 9.81, 0)
        rows.append(f"{t:.3f},m,{m[0]},{m[1]},{m[2]}")
        rows.append(f"{t:.3f},g,{g[0]},{g[1]},{g[2]}")
    path.write_text("\n".join(rows) + "\n")
    return path


def test_analyze_splits_movements_and_measures_them(tmp_path):
    r = subprocess.run([sys.executable, str(MOTION), "--analyze", str(recording(tmp_path / "r.csv"))],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines[0] == "234 motion and 234 gravity samples over 7.0 s"
    # Shake: 0.99-2.97 s (one second of rest after it belongs to it), |a| 2 for 34 of 67 samples
    rms1 = math.sqrt(34 * 4 / 67)
    assert lines[1] == (f" 1:    1.0-   3.0 s ( 2.0 s)  peak   2.0  rms {rms1:4.1f}  energy    2.7"
                        "  swings  6 (x, 3.0/s)  tilt    0°")
    rms2 = math.sqrt(34 * 0.36 / 67)
    assert lines[2] == (f" 2:    5.0-   7.0 s ( 2.0 s)  peak   0.6  rms {rms2:4.1f}  energy    0.2"
                        "  swings  0 (y, 0.0/s)  tilt   90°")
    assert len(lines) == 3


def test_analyze_reads_what_record_wrote(fake_gi, monkeypatch, tmp_path, capsys):
    shake = [(i * 20_000, "Motion", (3.0 if i % 4 < 2 else -3.0, 0, 0)) for i in range(1, 21)]
    gravity = [(i * 20_000 + 10_000, "Gravity", (0, 0, 9.81)) for i in range(0, 21)]
    gio, glib, _ = motion_fakes(sorted(shake + gravity))
    fake_gi(Gio=gio, GLib=glib)
    probe = load_script(MOTION)
    out = tmp_path / "run.csv"
    probe.record(str(out), 1)
    probe.analyze(str(out))
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "20 motion and 21 gravity samples over 0.4 s"
    assert lines[1].startswith(" 1:    0.0-   0.4 s ( 0.4 s)  peak   3.0  rms  3.0")
    # Sign of x: + (sample 1), then pairs - + - ...: 10 changes in 0.38 s
    assert lines[1].endswith("energy    3.6  swings 10 (x, 26.3/s)  tilt    0°")


# --- face-flash ------------------------------------------------------------------------------------

PATTERN_NAMES = ["left", "right", "top", "bottom", "white", "black", "red", "green", "blue"]
W, H = 1080, 2400


class Cairo:
    def __init__(self):
        self.ops = []

    def set_source_rgb(self, *rgb):
        self.ops.append(("rgb", rgb))

    def paint(self):
        self.ops.append(("paint",))

    def rectangle(self, *rect):
        self.ops.append(("rect", rect))

    def fill(self):
        self.ops.append(("fill",))


def flash_fakes():
    """Gtk/GLib for face-flash.py: Application.run() is a main loop over the timers in ms; a
    queued draw paints one frame (tick callbacks with the frame time, then the draw function)."""
    loop = {"now": 0, "timers": [], "frames": [], "apps": []}

    class Clock:
        def __init__(self, us):
            self.us = us

        def get_frame_time(self):
            return self.us

    class DrawingArea:
        def __init__(self):
            self.ticks, self.dirty = [], False

        def set_draw_func(self, fn, data):
            self.draw = (fn, data)

        def add_tick_callback(self, fn):
            self.ticks.append(fn)

        def queue_draw(self):
            self.dirty = True

        def frame(self):
            for tick in self.ticks:
                tick(self, Clock(loop["now"] * 1000))
            cr = Cairo()
            self.draw[0](self, cr, W, H, self.draw[1])
            loop["frames"].append((loop["now"], cr.ops))
            self.dirty = False

    class ApplicationWindow:
        def __init__(self, application):
            self.application = application
            application.window = self

        def set_child(self, child):
            self.child = child

        def fullscreen(self):
            self.full = True

        def present(self):
            self.child.frame()  # the first frame, before any pattern

    class Application:
        def __init__(self, application_id):
            self.id, self.quitted, self.handlers = application_id, False, {}
            loop["apps"].append(self)

        def connect(self, signal, fn):
            self.handlers[signal] = fn

        def quit(self):
            self.quitted = True

        def run(self, argv):
            self.argv = argv
            self.handlers["activate"](self)
            while loop["timers"] and not self.quitted:
                loop["timers"].sort(key=lambda t: t[0])
                due, interval, fn, args = loop["timers"].pop(0)
                loop["now"] = due
                if fn(*args):
                    loop["timers"].append([due + interval, interval, fn, args])
                if self.window.child.dirty:
                    self.window.child.frame()
            return 0

    def timeout_add(ms, fn, *args):
        loop["timers"].append([loop["now"] + ms, ms, fn, args])

    gtk = types.SimpleNamespace(Application=Application, ApplicationWindow=ApplicationWindow,
                                DrawingArea=DrawingArea)
    glib = types.SimpleNamespace(SOURCE_CONTINUE=True, SOURCE_REMOVE=False, timeout_add=timeout_add)
    return gtk, glib, loop


def run_flash(fake_gi, monkeypatch, *args):
    gtk, glib, loop = flash_fakes()
    fake_gi(Gtk=gtk, GLib=glib)
    monkeypatch.setattr(sys, "argv", [str(FLASH), *args])
    with pytest.raises(SystemExit) as e:
        runpy.run_path(str(FLASH), run_name="__main__")
    assert e.value.code == 0
    return loop


def expected_sequence(seed, rounds):
    rng = random.Random(seed)
    seq = []
    for _ in range(rounds):
        names = list(PATTERN_NAMES)
        rng.shuffle(names)
        seq += names
    return seq


LIT = {"all": (0, 0, W, H), "left": (0, 0, W / 2, H), "right": (W / 2, 0, W / 2, H),
       "top": (0, 0, W, H / 2), "bottom": (0, H / 2, W, H / 2)}
LOOK = {"left": ("left", (1, 1, 1)), "right": ("right", (1, 1, 1)), "top": ("top", (1, 1, 1)),
        "bottom": ("bottom", (1, 1, 1)), "white": ("all", (1, 1, 1)), "black": (None, (0, 0, 0)),
        "red": ("all", (1, 0, 0)), "green": ("all", (0, 1, 0)), "blue": ("all", (0, 0, 1))}


def painted(name):
    """The cairo calls of one frame showing a pattern: black ground, then the lit part."""
    part, colour = LOOK[name]
    ops = [("rgb", (0, 0, 0)), ("paint",), ("rgb", colour)]
    return ops + ([("rect", LIT[part]), ("fill",)] if part else [])


def test_face_flash_shows_the_seeded_sequence_and_logs_paint_times(fake_gi, monkeypatch,
                                                                   tmp_path, capsys):
    log = tmp_path / "flash.json"
    loop = run_flash(fake_gi, monkeypatch, "--seed", "7", "--log", str(log))
    seq = expected_sequence(7, 2)
    app = loop["apps"][0]
    assert app.id == "org.plinius.FaceFlash" and app.quitted and app.window.full
    data = json.loads(log.read_text())
    assert data["seed"] == 7 and data["step_ms"] == 200
    # Black for 800 ms, then one pattern every 200 ms; the time is the frame's, in ns
    assert data["shown"] == [{"pattern": name, "time_ns": (800 + 200 * i) * 1_000_000}
                             for i, name in enumerate(seq)]
    frames = loop["frames"]
    assert frames[0] == (0, painted("black"))  # the window's first frame, before the sequence
    assert frames[1:] == [(800 + 200 * i, painted(name)) for i, name in enumerate(seq)]
    assert capsys.readouterr().out.strip() == f"seed 7, 18 patterns, log {log}"


def test_face_flash_rounds_step_and_a_random_seed(fake_gi, monkeypatch, tmp_path):
    log = tmp_path / "flash.json"
    loop = run_flash(fake_gi, monkeypatch, "--rounds", "1", "--step-ms", "50", "--log", str(log))
    data = json.loads(log.read_text())
    assert 0 <= data["seed"] < 1 << 31 and data["step_ms"] == 50
    # The logged seed reproduces the sequence
    seq = expected_sequence(data["seed"], 1)
    assert [s["pattern"] for s in data["shown"]] == seq
    assert [s["time_ns"] for s in data["shown"]] == [(800 + 50 * i) * 1_000_000 for i in range(9)]
    assert loop["apps"][0].quitted


def test_face_flash_closes_its_window_when_the_log_cannot_be_written(fake_gi, monkeypatch,
                                                                     tmp_path, capsys):
    log = tmp_path / "missing-dir" / "flash.json"
    loop = run_flash(fake_gi, monkeypatch, "--seed", "1", "--rounds", "1", "--log", str(log))
    assert loop["apps"][0].quitted and not log.exists()
    err = capsys.readouterr().err
    # errno, not its text: another test may have left the messages in the host's language
    assert err.startswith(f"cannot write {log}: ") and "[Errno 2]" in err


# --- face-flash-analyze ----------------------------------------------------------------------------

FW, FH = 96, 52
# Upright positions of the points the analysis reads (orientation 0: also the sensor positions)
SPOTS = {"cheek_r": (20, 24), "cheek_l": (50, 24), "forehead": (35, 10), "nose": (35, 24),
         "chin": (35, 40), "background": (78, 25)}
MESH = {"cheek_r": 50, "cheek_l": 280, "forehead": 151, "nose": 1, "chin": 152}
BASE = {"cheek_r": 50, "cheek_l": 50, "forehead": 50, "nose": 50, "chin": 50, "background": 40}
# Brightness over the black screen per pattern: a face in relief, lit from the screen
GAIN = {
    "white": dict(cheek_r=40, cheek_l=40, forehead=40, nose=40, chin=40, background=5),
    "left": dict(cheek_r=30, cheek_l=10, forehead=20, nose=20, chin=20, background=2),
    "right": dict(cheek_r=10, cheek_l=30, forehead=20, nose=20, chin=20, background=2),
    "top": dict(cheek_r=20, cheek_l=20, forehead=30, nose=20, chin=10, background=2),
    "bottom": dict(cheek_r=20, cheek_l=20, forehead=10, nose=20, chin=30, background=2),
    **{c: dict(cheek_r=15, cheek_l=15, forehead=15, nose=15, chin=15, background=1)
       for c in ("red", "green", "blue")},
}
T0 = 10_000_000_000
MS = 1_000_000


def truth(shown, t, step):
    if not shown or t < shown[0][1]:
        return "before"
    if t >= shown[-1][1] + step:
        return "after"
    return [name for name, start in shown if start <= t][-1]


def probe_dir(path, shown, delay_ms=100, step_ms=200, span=(-300, 2100), seed=42):
    """Frames every 10 ms (5 ms into each 10 ms slot), lit by what the screen showed delay_ms
    before; plus frames without a face, which must be skipped."""
    path.mkdir()
    shown_t = [(name, T0 + i * step_ms * MS) for i, name in enumerate(shown)]
    k = 0
    for ms in range(span[0] + 5, span[1], 10):
        t = T0 + ms * MS
        name = truth(shown_t, t - delay_ms * MS, step_ms * MS)
        luma = bytearray([0] * (FW * FH))
        for spot, (x, y) in SPOTS.items():
            value = BASE[spot] + GAIN.get(name, {}).get(spot, 0)
            for yy in range(y - 6, y + 7):
                luma[yy * FW + x - 6:yy * FW + x + 7] = bytes([value]) * 13
        (path / f"frame-{k:03d}.nv21").write_bytes(bytes(luma) + bytes(FW * FH // 2))
        mesh = "".join(f"mesh {i} {SPOTS[s][0]:.2f} {SPOTS[s][1]:.2f} 0.00\n"
                       for s, i in MESH.items())
        (path / f"frame-{k:03d}.txt").write_text(
            f"size {FW} {FH} orientation 0\ntime_ns {t}\nfound 1\nscore 0.9000\n"
            "box 10.0 4.0 60.0 46.0\npresence 0.9900\nkeypoint 0 1.0 2.0\n" + mesh +
            "embedding 0.1 0.2\n")
        k += 1
    for j in range(3):
        (path / f"frame-{k + j:03d}.txt").write_text(
            f"size {FW} {FH} orientation 0\ntime_ns {T0}\nfound 0\n")
    log = path.parent / (path.name + ".json")
    log.write_text(json.dumps({"seed": seed, "step_ms": step_ms, "shown": [
        {"pattern": name, "time_ns": start} for name, start in shown_t]}))
    return log


def analyze(directory, log):
    pytest.importorskip("numpy")
    r = subprocess.run([sys.executable, str(ANALYZE), str(directory), str(log)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


def table(out):
    """{pattern: [n, 6 differences, left-right, top-bottom]} of the per-pattern table."""
    rows = {}
    for line in out.splitlines():
        part = line.split()
        if len(part) == 10 and part[0] in GAIN.keys() | {"before", "black", "after"}:
            rows[part[0]] = [int(part[1])] + [float(v) for v in part[2:]]
    return rows


SEQUENCE = ["black", "white", "left", "right", "top", "bottom", "red", "green", "blue"]


def test_analysis_finds_the_delay_and_the_relief(tmp_path):
    log = probe_dir(tmp_path / "probe", SEQUENCE)
    out = analyze(tmp_path / "probe", log)
    lines = out.splitlines()
    assert lines[0] == "240 frames with a face, 9 patterns of 200 ms (seed 42)"
    # lit frames: white 40, the four sides 20, the colours 15 above black on the face
    assert lines[1] == "delay screen -> camera about 100 ms (white/coloured minus black: 20.6 luma)"
    rows = table(out)
    assert rows["before"] == [40] + [0.0] * 8
    assert rows["black"] == [20] + [0.0] * 8
    assert rows["after"] == [20] + [0.0] * 8
    assert rows["white"] == [20, 40, 40, 40, 40, 40, 5, 0, 0]
    assert rows["left"] == [20, 30, 10, 20, 20, 20, 2, 20, 0]
    assert rows["right"] == [20, 10, 30, 20, 20, 20, 2, -20, 0]
    assert rows["top"] == [20, 20, 20, 30, 20, 10, 2, 0, 20]
    assert rows["bottom"] == [20, 20, 20, 10, 20, 30, 2, 0, -20]
    assert rows["red"] == [20, 15, 15, 15, 15, 15, 1, 0, 0]
    assert "face under white: +40.0 luma, background +5.0" in lines
    assert "direction left/right: +40.0 luma" in lines
    assert "direction top/bottom: +40.0 luma" in lines


def test_analysis_of_a_recording_that_ended_before_the_patterns(tmp_path):
    # The patterns start only after the last frame: nothing lit, no delay to find
    log = probe_dir(tmp_path / "probe", SEQUENCE, span=(-3000, -2500))
    out = analyze(tmp_path / "probe", log)
    assert "delay screen -> camera about 0 ms (white/coloured minus black: 0.0 luma)" in out
    assert list(table(out)) == ["before"]
    assert "face under white" not in out


def test_analysis_without_side_patterns(tmp_path):
    log = probe_dir(tmp_path / "probe", ["black", "white"], span=(-300, 700))
    out = analyze(tmp_path / "probe", log)
    assert "delay screen -> camera about 100 ms" in out
    assert "face under white: +40.0 luma, background +5.0" in out
    assert "direction" not in out


@pytest.fixture
def fa():
    pytest.importorskip("numpy")
    return load_script(ANALYZE)


def test_to_sensor_is_the_inverse_rotation_of_face_pipeline(fa):
    # As upright_to_sensor() in pkgbuilds/pocketarch-face/face-pipeline.c, for a 4x3 sensor frame
    frame = {"w": 4, "h": 3}
    for orientation, xy in {0: (1, 2), 90: (2, 1), 180: (2, 0), 270: (1, 1)}.items():
        assert fa.to_sensor(dict(frame, orientation=orientation), 1, 2) == xy


def test_measure_on_a_rotated_frame_takes_the_background_beside_the_face(fa):
    import numpy as np
    # Sensor 40x30, shown upright rotated by 90°: upright width 30. The face box sits right, so
    # the background is read left of it, at upright (10, 10) = sensor (10, 19)
    luma = np.zeros((30, 40), np.float32)
    luma[19 - 6:19 + 7, 10 - 6:10 + 7] = 77
    frame = {"w": 40, "h": 30, "orientation": 90, "luma": luma, "box": [20, 5, 28, 15],
             "mesh": {i: (25.0, 2.0) for i in MESH.values()}}
    values = fa.measure(frame)
    assert values["background"] == 77
    assert values["nose"] == 0
    # A point outside the frame has no pixels
    assert math.isnan(fa.mean_at(dict(frame, orientation=0), 500, 500))


def test_pattern_at(fa):
    shown = [{"pattern": "black", "time_ns": 100}, {"pattern": "white", "time_ns": 300}]
    assert [fa.pattern_at(shown, t, 200) for t in (50, 100, 299, 300, 499, 500)] == \
        ["before", "black", "black", "white", "white", "after"]
    assert fa.pattern_at([], 5, 200) == "before"


def test_face_flash_import_opens_no_window(fake_gi):
    gtk, glib, loop = flash_fakes()
    fake_gi(Gtk=gtk, GLib=glib)
    flash = load_script(FLASH)
    assert loop["apps"] == [] and loop["timers"] == []
    # Every pattern lights a known part of the screen
    assert {part for part, _ in flash.PATTERNS.values()} == {"left", "right", "top", "bottom",
                                                             "all", "none"}

# ---------------------------------------------------------------------------
# tools/atci-probe.py
# ---------------------------------------------------------------------------

# A libgbinder for a host that has no binder: it logs what the probe sends and plays back the
# parcels the test wrote, as the callbacks the modem's answer arrives in. Both channels answer
# with the same transaction code, so the fake hands out one object per channel, in the order the
# probe registers them, and delivers on the one the test names.
FAKE_GBINDER = r"""
#include <glib.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef void *(*fake_handler)(void *, void *, unsigned, unsigned, int *, void *);

static fake_handler handler;
static void *handler_user;
static void *response_object;
static void *indication_object;
static guchar answer[8192];
static gsize answer_len;

static void say(const char *fmt, ...)
{
	const char *path = g_getenv("FAKE_LOG");
	FILE *f = path ? fopen(path, "a") : NULL;
	va_list ap;

	if (!f)
		return;
	va_start(ap, fmt);
	vfprintf(f, fmt, ap);
	va_end(ap);
	fputc('\n', f);
	fclose(f);
}

/* Every run of the probe starts here, so this is where the channels of the last one are forgotten */
void *gbinder_servicemanager_new(const char *dev)
{
	say("servicemanager %s", dev);
	handler = NULL;
	response_object = NULL;
	indication_object = NULL;
	return GINT_TO_POINTER(1);
}

void *gbinder_servicemanager_get_service_sync(void *sm, const char *name, int *status)
{
	say("get-service %s", name);
	if (status)
		*status = g_getenv("FAKE_NO_SERVICE") ? 7 : 0;
	return g_getenv("FAKE_NO_SERVICE") ? NULL : GINT_TO_POINTER(2);
}

/* The response channel is registered first, the indication channel second */
void *gbinder_servicemanager_new_local_object(void *sm, const char *iface, fake_handler fn, void *user)
{
	void *obj = GINT_TO_POINTER(response_object ? 4 : 3);

	say("local-object %s", iface);
	if (response_object)
		indication_object = obj;
	else
		response_object = obj;
	handler = fn;
	handler_user = user;
	return obj;
}

void *gbinder_client_new(void *remote, const char *iface)
{
	say("client %s", iface);
	return GINT_TO_POINTER(4);
}

void *gbinder_client_new_request2(void *client, uint32_t code)
{
	say("request %u", code);
	return GINT_TO_POINTER(5);
}

void gbinder_local_request_init_writer(void *req, void *writer)
{
}

void gbinder_writer_append_int32(void *writer, int32_t value)
{
	say("i32 %d", value);
}

/* The AT line, with its carriage return spelled out */
void gbinder_writer_append_byte_array(void *writer, const void *data, int32_t len)
{
	GString *text = g_string_new(NULL);

	for (int32_t i = 0; i < len; i++) {
		guchar c = ((const guchar *) data)[i];

		if (c == '\r')
			g_string_append(text, "\\r");
		else
			g_string_append_c(text, c);
	}
	say("bytes %d %s", len, text->str);
	g_string_free(text, TRUE);
}

void gbinder_writer_append_local_object(void *writer, void *obj)
{
	say("object");
}

void gbinder_writer_append_string16(void *writer, const char *text)
{
	say("string16 %s", text);
}

void *gbinder_local_object_new_reply(void *obj)
{
	say("reply");
	return GINT_TO_POINTER(8);
}

void gbinder_local_reply_init_writer(void *reply, void *writer)
{
}

static void deliver(const char *parcel_var, const char *from_var);

void gbinder_local_object_set_stability(void *obj, int stability)
{
	say("stability %d", stability);
}

void *gbinder_client_transact_sync_reply(void *client, uint32_t code, void *req, int *status)
{
	say("tx %u", code);
	if (status)
		*status = g_getenv("FAKE_REGISTER_FAILS") ? -1 : 0;
	/* A callback that comes as soon as it is registered (md_monitor's traps; on the phone they
	 * arrive later, in the main loop) */
	if (g_getenv("FAKE_DELIVER_ON_REPLY"))
		deliver("FAKE_PARCEL", "FAKE_FROM");
	return GINT_TO_POINTER(6);
}

/* One callback, from the channel the test named */
static void deliver(const char *parcel_var, const char *from_var)
{
	const char *path = g_getenv(parcel_var);
	const char *from = g_getenv(from_var);
	g_autofree char *data = NULL;
	gsize len = 0;
	int status = -1;

	if (!path || !handler)
		return;
	answer_len = 0;
	if (g_file_get_contents(path, &data, &len, NULL)) {
		answer_len = MIN(len, sizeof(answer));
		memcpy(answer, data, answer_len);
	}
	handler(g_strcmp0(from, "indication") == 0 ? indication_object : response_object,
		GINT_TO_POINTER(7),
		(unsigned) g_ascii_strtoull(g_getenv("FAKE_CODE") ?: "1", NULL, 10), 0, &status,
		handler_user);
	say("handled %d", status);
}

int gbinder_client_transact_sync_oneway(void *client, uint32_t code, void *req)
{
	say("tx-oneway %u", code);
	if (g_getenv("FAKE_NO_ANSWER"))
		return 1;
	deliver("FAKE_PARCEL", "FAKE_FROM");
	deliver("FAKE_PARCEL2", "FAKE_FROM2");
	return 1;
}

void gbinder_remote_request_init_reader(void *req, void *reader)
{
}

const void *gbinder_reader_get_data(void *reader, gsize *size)
{
	if (size)
		*size = answer_len;
	return answer;
}
"""

RESPONSE_IFACE = "vendor.mediatek.hardware.mtkradioex.atci.IAtciResponse"
INDICATION_IFACE = "vendor.mediatek.hardware.mtkradioex.atci.IAtciIndication"


def aidl_header(descriptor):
    """What every AIDL transaction starts with: strict mode, work source, the 'TSYS' marker and
    the interface descriptor as UTF-16, padded to four bytes."""
    data = descriptor.encode("utf-16-le") + b"\0\0"
    return (struct.pack("<ii", 0, -1) + b"TSYS" + struct.pack("<i", len(descriptor))
            + data + b"\0" * (-len(data) % 4))


def response_parcel(text, error=0, serial=940001, with_bytes=True):
    """sendAtciResponse(RadioResponseInfo, byte[]): the answer as the RIL writes it"""
    info = struct.pack("<iiiii", 1, 16, 0, serial, error)
    body = struct.pack("<i", len(text)) + text if with_bytes else b""
    return aidl_header(RESPONSE_IFACE) + info + body


def indication_parcel(text):
    """atciInd(RadioIndicationType, byte[]): the modem's text on the indication channel"""
    return aidl_header(INDICATION_IFACE) + struct.pack("<ii", 0, len(text)) + text


@pytest.fixture(scope="module")
def fake_gbinder(tmp_path_factory):
    d = tmp_path_factory.mktemp("fake-gbinder")
    (d / "fake-gbinder.c").write_text(FAKE_GBINDER)
    return compile_c(d / "libgbinder.so.1", [d / "fake-gbinder.c"],
                     flags=["-shared", "-fPIC"], pkgs=("glib-2.0",), counted=False)


@pytest.fixture
def atci(fake_gbinder, tmp_path, monkeypatch):
    """The probe with the compiled stand-in in place of libgbinder; glib stays the real one"""
    probe = load_script(ATCI)
    real = probe.C.CDLL
    monkeypatch.setattr(probe.C, "CDLL",
                        lambda name, *a, **kw: real(str(fake_gbinder) if "gbinder" in name
                                                    else name, *a, **kw))
    monkeypatch.setattr(probe, "WAIT", 0.2)
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))

    def delivers(*callbacks):
        """What comes back for each command: ("response"|"indication", parcel), in order"""
        for i, (channel, parcel) in enumerate(callbacks, 1):
            path = tmp_path / ("parcel%d.bin" % i)
            path.write_bytes(parcel)
            monkeypatch.setenv("FAKE_PARCEL" if i == 1 else "FAKE_PARCEL%d" % i, str(path))
            monkeypatch.setenv("FAKE_FROM" if i == 1 else "FAKE_FROM%d" % i, channel)

    def calls():
        return log.read_text().splitlines() if log.exists() else []

    return types.SimpleNamespace(probe=probe, run=probe.main, delivers=delivers, calls=calls)


def test_the_answer_is_read_out_of_the_parcel(atci):
    """Every offset here was read off the phone; the test pins them, it cannot confirm them."""
    text = b'+EIWLCFGGET: "ipol_ims_cs_pref_enable",1\r\n\r\nOK\r\n'
    args = atci.probe.payload(response_parcel(text))
    # The descriptor's UTF-16 does not end on a four-byte boundary, so the padding is exercised
    assert (2 * len(RESPONSE_IFACE) + 2) % 4 != 0
    assert args == struct.pack("<iiiii", 1, 16, 0, 940001, 0) + struct.pack("<i", len(text)) + text
    assert atci.probe.answer(args) == (0, text.decode())
    assert atci.probe.one_line(text.decode()) == '+EIWLCFGGET: "ipol_ims_cs_pref_enable",1 |  | OK'


def test_an_answer_the_modem_refused(atci):
    assert atci.probe.answer(atci.probe.payload(response_parcel(b"", error=4))) == (4, "")


def test_an_answer_that_is_cut_off_is_none(atci):
    assert atci.probe.answer(b"\0" * 23) is None
    assert atci.probe.payload(b"\0" * 15) == b""
    # A parcelable with no byte array behind it at all
    assert atci.probe.answer(atci.probe.payload(response_parcel(b"", with_bytes=False))) is None
    # A size that leads nowhere, even a negative one: the error alone, and no traceback
    assert atci.probe.answer(struct.pack("<iiiii", 1, 24, 0, 940001, 0) + b"\0" * 4) == (0, "")
    assert atci.probe.answer(struct.pack("<iiiii", 1, -40, 0, 940001, 5) + b"\0" * 4) == (5, "")


def test_a_text_on_the_indication_channel(atci):
    text = b"+EWOCFGGET: epdg_fqdn\r\nOK\r\n"
    assert atci.probe.indication(atci.probe.payload(indication_parcel(text))) == text.decode()
    assert atci.probe.indication(b"\0" * 7) is None
    assert atci.probe.indication(struct.pack("<ii", 0, 0)) == ""


def test_a_callback_with_nothing_readable_behind_it(atci):
    """The right code on the right channel, but a parcel that makes no sense: the bytes it is."""
    short = b"\0" * 8
    assert atci.probe.report("AT", True, 1, short) == ("AT -> callback 1: " + short.hex(), False)
    empty = struct.pack("<ii", 0, 0)
    assert atci.probe.report("AT", False, 1, empty) == ("AT -> callback 1: " + empty.hex(), False)


def test_it_sends_the_command_and_prints_the_answer(atci, capsys):
    atci.delivers(("response", response_parcel(b'+EIWLCFGGET: "ipol_ims_cs_pref_enable",1\r\n\r\nOK\r\n')))
    atci.run(['AT+EIWLCFGGET="ipol_ims_cs_pref_enable"'])
    out = capsys.readouterr().out
    assert ('AT+EIWLCFGGET="ipol_ims_cs_pref_enable" -> error 0: '
            '+EIWLCFGGET: "ipol_ims_cs_pref_enable",1 |  | OK') in out

    calls = atci.calls()
    assert "servicemanager /dev/binder" in calls
    assert ("get-service vendor.mediatek.hardware.mtkradioex.modem.IMtkRadioExModem/slot1"
            in calls)
    # Both callback objects are registered, with vendor stability, before anything is sent
    assert calls.count("stability 3") == 2
    assert calls.index("tx 29") < calls.index("request 8")
    # The command itself: serial, the AT line with its carriage return, and the clientId
    sent = calls[calls.index("request 8"):]
    assert sent[:5] == ["request 8", "i32 940001",
                        'bytes 40 AT+EIWLCFGGET="ipol_ims_cs_pref_enable"\\r', "i32 0",
                        "tx-oneway 8"]


def test_an_acknowledgement_without_text_is_not_the_answer(atci, capsys):
    """The usual split: an empty response, then the text as an indication. Taking the first
    callback for the answer would print an empty line and throw the text away."""
    atci.delivers(("response", response_parcel(b"")),
                  ("indication", indication_parcel(b'+EIWLCFGGET: "ipol_location_enable",0\r\nOK\r\n')))
    atci.run(["AT+EIWLCFGGET"])
    out = capsys.readouterr().out.splitlines()
    assert out == ["AT+EIWLCFGGET -> error 0: ",
                   'AT+EIWLCFGGET -> +EIWLCFGGET: "ipol_location_enable",0 | OK']


def test_an_indication_is_not_read_as_a_response(atci, capsys):
    """Both channels answer with code 1; only the object they come in on tells them apart."""
    text = b"+EIWLCFG: 1\r\nOK\r\n"
    atci.delivers(("indication", indication_parcel(text)))
    atci.run(["AT+EIWLCFG?"])
    assert capsys.readouterr().out.strip() == "AT+EIWLCFG? -> +EIWLCFG: 1 | OK"


def test_every_command_gets_a_serial_of_its_own(atci, capsys):
    atci.delivers(("response", response_parcel(b"OK\r\n")))
    atci.run(["AT", "AT+CGMM"])
    assert [line for line in atci.calls() if line.startswith("i32 94")] == ["i32 940001",
                                                                           "i32 940002"]
    assert capsys.readouterr().out.count("-> error 0: OK") == 2


def test_a_modem_that_says_nothing(atci, capsys, monkeypatch):
    atci.delivers(("response", response_parcel(b"OK\r\n")))
    monkeypatch.setenv("FAKE_NO_ANSWER", "1")
    atci.run(["AT"])
    assert "AT -> no answer" in capsys.readouterr().out


def test_a_callback_it_does_not_know_is_printed_as_bytes(atci, capsys, monkeypatch):
    atci.delivers(("response", response_parcel(b"OK\r\n")))
    monkeypatch.setenv("FAKE_CODE", "2")
    atci.run(["AT"])
    out = capsys.readouterr().out
    assert "AT -> callback 2: " in out
    assert "4f4b0d0a" in out, "the answer, as the bytes it could not read"


def test_the_slot_can_be_chosen(atci):
    atci.delivers(("response", response_parcel(b"OK\r\n")))
    atci.run(["--slot", "slot2", "AT"])
    assert ("get-service vendor.mediatek.hardware.mtkradioex.modem.IMtkRadioExModem/slot2"
            in atci.calls())


def test_the_slot_counts_only_as_the_first_argument(atci):
    """Anything else is a command, and goes to the modem as one."""
    atci.delivers(("response", response_parcel(b"ERROR\r\n")))
    atci.run(["AT", "--slot", "slot2"])
    assert ("get-service vendor.mediatek.hardware.mtkradioex.modem.IMtkRadioExModem/slot1"
            in atci.calls())
    assert [line for line in atci.calls() if line.startswith("bytes ")] == [
        "bytes 3 AT\\r", "bytes 7 --slot\\r", "bytes 6 slot2\\r"]


def test_a_radio_that_is_not_there(atci, monkeypatch):
    monkeypatch.setenv("FAKE_NO_SERVICE", "1")
    with pytest.raises(SystemExit) as e:
        atci.run(["AT"])
    assert "IMtkRadioExModem/slot1 not found (7)" in str(e.value)


def test_a_channel_that_refuses_the_registration(atci, monkeypatch):
    monkeypatch.setenv("FAKE_REGISTER_FAILS", "1")
    with pytest.raises(SystemExit) as e:
        atci.run(["AT"])
    assert "setResponseFunctionsForAtci failed (-1)" in str(e.value)


def test_it_runs_as_a_program(atci, capsys, monkeypatch):
    """The way it is used: python3 tools/atci-probe.py 'AT+...'"""
    atci.delivers(("response", response_parcel(b"OK\r\n")))
    monkeypatch.setattr(sys, "argv", ["atci-probe.py", "AT"])
    runpy.run_path(str(ATCI), run_name="__main__")
    assert "AT -> error 0: OK" in capsys.readouterr().out


def test_it_says_how_it_is_used(atci, capsys):
    atci.run(["--help"])
    assert "AT+EIWLCFGGET" in capsys.readouterr().out, "nothing is sent, the usage is printed"
    assert atci.calls() == []
    with pytest.raises(SystemExit) as e:
        atci.run([])
    assert "AT+EIWLCFGGET" in str(e.value), "the usage, as the exit value"
    # A slot without a name is no slot
    with pytest.raises(SystemExit):
        atci.run(["--slot"])


# ---------------------------------------------------------------------------
# tools/mdm-trap.py
# ---------------------------------------------------------------------------

MDM_SERVICE = "vendor.mediatek.hardware.mdmonitor.IMDMonitorService"
MDM_CALLBACK = "vendor.mediatek.hardware.mdmonitor.IMDMonitorClientCallback"


def trap_parcel(blob):
    """MCPReceiver(byte[]): a frame of the modem monitor, or null for None"""
    body = struct.pack("<i", -1) if blob is None else struct.pack("<i", len(blob)) + blob
    return aidl_header(MDM_CALLBACK) + body


@pytest.fixture
def mdm(fake_gbinder, tmp_path, monkeypatch):
    """The trap receiver with the compiled stand-in in place of libgbinder; glib stays the real
    one, its main loop runs for the seconds asked for"""
    tool = load_script(MDM_TRAP)
    real = tool.C.CDLL
    monkeypatch.setattr(tool.C, "CDLL",
                        lambda name, *a, **kw: real(str(fake_gbinder) if "gbinder" in name
                                                    else name, *a, **kw))
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_LOG", str(log))

    def delivers(parcel, code=1):
        path = tmp_path / "trap.bin"
        path.write_bytes(parcel)
        monkeypatch.setenv("FAKE_PARCEL", str(path))
        monkeypatch.setenv("FAKE_CODE", str(code))
        monkeypatch.setenv("FAKE_DELIVER_ON_REPLY", "1")

    def calls():
        return log.read_text().splitlines() if log.exists() else []

    return types.SimpleNamespace(tool=tool, run=lambda *a: tool.main(["mdm-trap.py", *a]),
                                 delivers=delivers, calls=calls)


def test_the_frame_is_read_out_of_the_parcel(mdm):
    """The header with a descriptor that needs padding, and one that does not"""
    for descriptor in (MDM_CALLBACK, MDM_CALLBACK + "X"):
        assert mdm.tool.strip_header(aidl_header(descriptor) + b"rest") == b"rest"
    assert (2 * len(MDM_CALLBACK + "X") + 2) % 4 != 0
    assert mdm.tool.byte_array(struct.pack("<i", 3) + b"abcdef") == b"abc"
    assert mdm.tool.byte_array(struct.pack("<i", -1)) == b""


def test_it_registers_its_callback_under_session_and_name(mdm, capsys):
    mdm.run("7", "pa_trap", "0.05")
    assert capsys.readouterr().out == "registerTrapCallback 7pa_trap status=0\n"
    calls = mdm.calls()
    assert calls[:3] == ["servicemanager /dev/binder", f"get-service {MDM_SERVICE}/default",
                         f"client {MDM_SERVICE}"]
    # The callback object, with vendor stability, is what the registration carries
    assert calls[3:] == [f"local-object {MDM_CALLBACK}", "stability 3", "request 2",
                         "string16 7pa_trap", "object", "tx 2"]


def test_every_frame_is_printed_as_hex_and_answered_true(mdm, capsys):
    mdm.delivers(trap_parcel(bytes.fromhex("0102feff")))
    mdm.run("7", "pa_trap", "0")
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "registerTrapCallback 7pa_trap status=0"
    stamp, size, data = out[0].split()
    assert float(stamp) > 0 and (size, data) == ("4", "0102feff")
    # No exception, and true: md_monitor keeps sending
    assert mdm.calls()[-4:] == ["reply", "i32 0", "i32 1", "handled 0"]


def test_a_null_frame_is_an_empty_one(mdm, capsys):
    mdm.delivers(trap_parcel(None))
    mdm.run("7", "pa_trap", "0")
    assert capsys.readouterr().out.splitlines()[0].split()[1:] == ["0"]


def test_another_call_is_answered_but_not_printed(mdm, capsys):
    mdm.delivers(trap_parcel(b"\x01"), code=2)
    mdm.run("7", "pa_trap", "0")
    assert capsys.readouterr().out == "registerTrapCallback 7pa_trap status=0\n"
    assert mdm.calls()[-1] == "handled 0"


def test_a_monitor_that_is_not_running(mdm, monkeypatch):
    monkeypatch.setenv("FAKE_NO_SERVICE", "1")
    with pytest.raises(SystemExit) as e:
        mdm.run("7", "pa_trap", "0")
    assert str(e.value) == "md_monitor not found (7); start it with setprop ctl.start md_monitor"


def test_it_runs_as_a_program_and_says_how_it_is_used(mdm, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["mdm-trap.py", "7", "pa_trap", "0"])
    runpy.run_path(str(MDM_TRAP), run_name="__main__")
    assert "registerTrapCallback 7pa_trap status=0" in capsys.readouterr().out
    for args in ([], ["7", "pa_trap"]):
        with pytest.raises(SystemExit) as e:
            mdm.run(*args)
        assert "Usage: mdm-trap.py SESSION_ID NAME SECONDS" in str(e.value)
    assert mdm.calls() == ["servicemanager /dev/binder", f"get-service {MDM_SERVICE}/default",
                           f"client {MDM_SERVICE}", f"local-object {MDM_CALLBACK}",
                           "stability 3", "request 2", "string16 7pa_trap", "object", "tx 2"]
