# pocketarch-benchmark, the app: points and texts, the runs it keeps, which disk holds the user's
# files, and the window with real GTK 4 widgets in a process of its own (the test run may have
# GTK 3 loaded) against gtk4-broadwayd: a stand-in prints the values of each part, a real Unix
# socket those of the NPU. Whole runs, parts that fail, crash, hang or cannot start, stopping,
# copying, clearing; the language model, which has points of its own outside the total.

import json
import locale
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

import desktop_fakes as fakes
from conftest import PKG

DIR = PKG / "pocketarch-benchmark"
APP = DIR / "pocketarch-benchmark.py"
LANGS = ("de", "es", "fr", "it", "nl", "pl", "pt", "ru")


@pytest.fixture(scope="module")
def mod():
    return fakes.load_gui(APP, "pocketarch_benchmark_under_test")


@pytest.fixture(autouse=True)
def c_numbers():
    """Numbers as in the C locale: a test before may have set the process's locale from LANG"""
    saved = locale.setlocale(locale.LC_NUMERIC)
    locale.setlocale(locale.LC_NUMERIC, "C")
    yield
    locale.setlocale(locale.LC_NUMERIC, saved)


@pytest.fixture
def areas(mod):
    return mod.make_areas()


def reference(areas, factor=1.0):
    """Values factor times as good as the reference."""
    return {t.key: t.reference / factor if t.lower_is_better else t.reference * factor
            for a in areas for t in a.tests if t.reference is not None}


# --- points ----------------------------------------------------------------------------------------

def test_the_reference_phone_has_1000_points(mod, areas):
    values = reference(areas)
    assert [round(mod.area_points(a, values)) for a in areas] == [1000] * 6
    assert round(mod.total_points(areas, values)) == 1000


def test_the_language_model_is_not_in_the_total(mod, areas):
    """Its points stand apart: a phone without a model has a total all the same."""
    llm = next(a for a in areas if a.key == "llm")
    assert not llm.counted and all(a.counted for a in areas if a is not llm)
    values = reference(areas)
    for test in llm.tests:
        values[test.key] *= 4
    assert round(mod.area_points(llm, values)) == 4000 and round(mod.total_points(areas, values)) == 1000
    keys = [t.key for t in llm.tests]
    without = {k: v for k, v in reference(areas).items() if k not in keys}
    assert mod.area_points(llm, without, keys) is None and round(mod.total_points(areas, without, keys)) == 1000
    # Only the small model: the part has its points
    values = {k: v for k, v in reference(areas).items() if "e4b" not in k}
    assert round(mod.area_points(llm, values, ["llm-e4b-prompt", "llm-e4b-answer"])) == 1000


def test_llm_text(mod, areas):
    llm = next(a for a in areas if a.key == "llm")
    keys = [t.key for t in llm.tests]
    assert mod.llm_text(llm, keys) == "No language model: Settings › Assistant › Voice Assistant"
    assert mod.llm_text(llm, keys[2:]) == "Not part of the total"
    assert mod.llm_text(llm, []) == "Not part of the total"
    assert mod.unsupported_text(llm) == "Not installed"
    assert mod.unsupported_text(areas[4]) == "Not supported"


def test_twice_as_fast_is_twice_the_points_also_for_times(mod, areas):
    values = reference(areas, 2)
    assert values["memory-latency"] == next(t for a in areas for t in a.tests if t.key == "memory-latency").reference / 2
    assert round(mod.total_points(areas, values)) == 2000


def test_missing_values_give_no_points(mod, areas):
    values = reference(areas)
    del values["gpu-compute"]
    assert mod.area_points(areas[3], values) is None
    assert mod.area_points(areas[0], values) is not None
    assert mod.total_points(areas, values) is None


def test_an_unsupported_test_counts_neither_way(mod, areas):
    """An NPU without float16 (the Edge 50 Ultra's): the part has the points of its 8-bit test."""
    values = reference(areas)
    del values["npu-float16"]
    assert mod.area_points(areas[4], values) is None
    assert round(mod.area_points(areas[4], values, ["npu-float16"])) == 1000
    assert round(mod.total_points(areas, values, ["npu-float16"])) == 1000
    values["npu-int8"] *= 2
    assert round(mod.area_points(areas[4], values, ["npu-float16"])) == 2000
    # A part with nothing left to count has no points
    assert mod.area_points(areas[4], values, ["npu-int8", "npu-float16"]) is None


def test_the_processor_next_to_the_npu_is_for_comparison_only(mod, areas):
    test = areas[4].tests[-1]
    assert test.key == "npu-cpu" and mod.test_points(test, 100) is None
    assert mod.area_points(areas[4], reference(areas)) is not None


@pytest.mark.parametrize("value", [None, 0, -3])
def test_no_points_without_a_usable_value(mod, areas, value):
    assert mod.test_points(areas[0].tests[0], value) is None


def test_every_key_once(areas):
    keys = [t.key for a in areas for t in a.tests]
    assert len(keys) == len(set(keys)) and all(k.startswith(a.key + "-") for a in areas for k in [t.key for t in a.tests])


# --- texts -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value, text", [(2536.19, "2536"), (99.96, "100.0"), (21.76, "21.8"), (6.4801, "6.48")])
def test_number(mod, value, text):
    assert mod.number(value).replace(",", "") == text


def test_points_text(mod):
    assert mod.points_text(None) == "–"
    assert mod.points_text(999.6).replace(",", "") == "1000"


def test_date_text(mod):
    assert re.search(r"\d\d:\d\d$", mod.date_text("2026-12-15T16:59:03+00:00"))
    assert mod.date_text("nonsense") == "nonsense"


def test_cores_text(mod, tmp_path):
    for cpu, khz in [(0, "2000000"), (1, "2000000"), (2, "2500000"), (3, "broken")]:
        (tmp_path / f"cpu{cpu}" / "cpufreq").mkdir(parents=True)
        (tmp_path / f"cpu{cpu}" / "cpufreq" / "cpuinfo_max_freq").write_text(khz + "\n")
    (tmp_path / "cpu4").mkdir()
    (tmp_path / "cpuidle").mkdir()
    assert mod.cores_text(str(tmp_path)) == "1 × 2.5 GHz + 2 × 2.0 GHz"
    assert mod.cores_text(str(tmp_path / "none")) == ""


def policy(root, name, top, allowed):
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "cpuinfo_max_freq").write_text(f"{top}\n")
    (root / name / "scaling_max_freq").write_text(f"{allowed}\n")


def test_held_down(mod, tmp_path):
    # Every cluster at its top clock; what is no policy or cannot be read does not count
    policy(tmp_path, "policy0", 2016000, 2016000)
    policy(tmp_path, "policy7", 3014400, 3014400)
    (tmp_path / "boost").write_text("1\n")
    (tmp_path / "policy9").mkdir()
    policy(tmp_path, "policy5", "broken", 1)
    assert not mod.held_down(str(tmp_path))
    # The fast core held below its top clock, as the Edge 50 Ultra's thermal rules do when it is warm
    policy(tmp_path, "policy7", 3014400, 2457600)
    assert mod.held_down(str(tmp_path))
    assert not mod.held_down(str(tmp_path / "none"))


def test_parse_line(mod):
    assert mod.parse_line("result cpu-single-sort 14.3") == ("result", "cpu-single-sort", 14.3)
    assert mod.parse_line("info gpu-name Mali-G615 MC2") == ("info", "gpu-name", "Mali-G615 MC2")
    assert mod.parse_line("error Not enough memory") == ("error", "Not enough memory", None)
    # What libhybris and the drivers print in between
    for line in ("", "result x", "result x nan", "result x inf", "result x y", 'library "libz.so" not found'):
        assert mod.parse_line(line) is None


def block_tree(tmp_path):
    """/home as on the phone: encrypted on the third partition of the memory card, / in a loop."""
    devices, dev = tmp_path / "devices", tmp_path / "block"
    for path in ("mmcblk0/mmcblk0p3", "dm-0/slaves", "loop0"):
        (devices / path).mkdir(parents=True)
    (devices / "mmcblk0/mmcblk0p3/partition").write_text("3\n")
    (devices / "dm-0/slaves/mmcblk0p3").symlink_to(devices / "mmcblk0/mmcblk0p3")
    dev.mkdir()
    for number, path in (("253:0", "dm-0"), ("179:3", "mmcblk0/mmcblk0p3"), ("7:0", "loop0")):
        (dev / number).symlink_to(devices / path)
    return str(dev)


def test_block_device(mod, tmp_path):
    root = block_tree(tmp_path)
    assert mod.block_device(os.makedev(253, 0), root) == "mmcblk0"
    assert mod.block_device(os.makedev(179, 3), root) == "mmcblk0"
    assert mod.block_device(os.makedev(7, 0), root) == "loop0"
    assert mod.block_device(os.makedev(0, 42), root) is None


def test_block_device_that_never_ends(mod, tmp_path):
    (tmp_path / "1:1" / "slaves").mkdir(parents=True)
    (tmp_path / "1:1" / "slaves" / "again").symlink_to(tmp_path / "1:1")
    assert mod.block_device(os.makedev(1, 1), str(tmp_path)) is None


@pytest.mark.parametrize("name, text", [("mmcblk0", "Memory card"), ("sdc", "Internal storage"), (None, "")])
def test_storage_text(mod, tmp_path, name, text):
    assert mod.storage_text(str(tmp_path), lambda device: name) == text
    assert mod.storage_text(str(tmp_path / "none"), lambda device: name) == ""


def test_results_text(mod, areas):
    values = reference(areas)
    del values["memory-copy"]
    text = mod.results_text(areas, {"date": "2026-12-15T16:59:03+00:00", "values": values,
                                    "details": {"gpu": "Mali-G615 MC2"}})
    assert "\nTotal: –\n" in text
    assert re.search(r"^Graphics: 1,?000 \(Mali-G615 MC2\)$", text, re.M)
    assert re.search(r"^  Compression, One core: 248 MB/s$", text, re.M)
    assert "\nMemory: –\n" in text and "Copying" not in text
    assert "held down" not in text
    held = mod.results_text(areas, {"date": "2026-12-15T16:59:03+00:00", "values": values, "held_down": True})
    assert "\nTotal: –\nThe processor was held down: the phone was warm\n" in held
    values = reference(areas)
    del values["npu-float16"]
    text = mod.results_text(areas, {"date": "2026-12-15T16:59:03+00:00", "values": values,
                                    "unsupported": ["npu-float16"]})
    assert re.search(r"^Total: 1,?000$", text, re.M)
    assert re.search(r"^  Image Recognition, 16-bit floating point: Not supported$", text, re.M)


# --- the runs kept --------------------------------------------------------------------------------------

def test_runs_are_kept(mod, tmp_path):
    path = str(tmp_path / "data" / "runs.json")
    runs = mod.Runs(path)
    for i in range(mod.KEEP_RUNS + 3):
        runs.add({"date": str(i), "values": {"cpu-single-sort": 1.5}})
    again = mod.Runs(path).runs
    assert [r["date"] for r in again] == [str(i) for i in range(3, mod.KEEP_RUNS + 3)]
    runs.clear()
    assert mod.Runs(path).runs == []


@pytest.mark.parametrize("stored", ["", "{", "{}", "[1, null]", '[{"date": 1, "values": {}}]', '[{"date": "a"}]',
                                    '[{"date": "a", "values": {"x": "fast"}}]', '[{"date": "a", "values": {"x": 0}}]',
                                    '[{"date": "a", "values": {}, "details": 3}]',
                                    '[{"date": "a", "values": {}, "held_down": 1}]',
                                    '[{"date": "a", "values": {}, "unsupported": "npu-float16"}]',
                                    '[{"date": "a", "values": {}, "unsupported": [1]}]'])
def test_broken_runs_are_left_out(mod, tmp_path, stored):
    (tmp_path / "runs.json").write_text(stored)
    assert mod.Runs(str(tmp_path / "runs.json")).runs == []


def test_runs_that_cannot_be_saved(mod, tmp_path, capsys):
    (tmp_path / "file").write_text("")
    runs = mod.Runs(str(tmp_path / "file" / "runs.json"))
    runs.add({"date": "a", "values": {}})
    assert len(runs.runs) == 1 and "pocketarch-benchmark: " in capsys.readouterr().err


def test_runs_of_the_old_name_come_along(mod, tmp_path, capsys, monkeypatch):
    data, cache = tmp_path / "data", tmp_path / "cache"
    (data / "plinius-benchmark").mkdir(parents=True)
    (data / "plinius-benchmark" / "runs.json").write_text("[1]")
    (cache / "plinius-benchmark" / "storage").mkdir(parents=True)
    mod.take_over_old_runs(str(data), str(cache))
    assert (data / "pocketarch-benchmark" / "runs.json").read_text() == "[1]"
    assert not (data / "plinius-benchmark").exists() and not (cache / "plinius-benchmark").exists()
    # Once taken over, the runs of the new name stay as they are
    (data / "plinius-benchmark").mkdir()
    mod.take_over_old_runs(str(data), str(cache))
    assert (data / "plinius-benchmark").is_dir() and (data / "pocketarch-benchmark" / "runs.json").read_text() == "[1]"
    # Nothing to take over; or the move fails, and the app starts anyway
    mod.take_over_old_runs(str(tmp_path / "nothing"), str(tmp_path / "nothing"))
    (data / "pocketarch-benchmark" / "runs.json").unlink()
    (data / "pocketarch-benchmark").rmdir()
    monkeypatch.setattr(mod.os, "rename", lambda a, b: (_ for _ in ()).throw(OSError("Read-only file system")))
    mod.take_over_old_runs(str(data), str(cache))
    assert "pocketarch-benchmark: Read-only file system" in capsys.readouterr().err


# --- the window -------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def screen():
    """gtk4-broadwayd on a socket of its own; yields the environment for GTK 4."""
    tool = shutil.which("gtk4-broadwayd")
    if tool is None:
        pytest.skip("no gtk4-broadwayd on the host")
    home = Path(tempfile.mkdtemp(prefix="bench-", dir="/tmp"))
    daemon = subprocess.Popen([tool, "-u", str(home / "http"), ":8"], env=dict(os.environ, XDG_RUNTIME_DIR=str(home)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (home / "http").exists():
            if daemon.poll() is not None or time.monotonic() > deadline:
                pytest.skip("gtk4-broadwayd did not start")
            time.sleep(0.01)
        yield dict(os.environ, HOME=str(home), XDG_RUNTIME_DIR=str(home), GDK_BACKEND="broadway", BROADWAY_DISPLAY=":8",
                   GSETTINGS_BACKEND="memory", GTK_A11Y="none", LC_ALL="C.UTF-8")
    finally:
        daemon.terminate()
        daemon.wait(5)
        shutil.rmtree(home, ignore_errors=True)


DRIVER = r'''
import importlib.util, json, os, socket, sys, threading
APP, HERE, SCENE = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("benchmark", APP)
bm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bm)
from gi.repository import Adw, Gio, GLib, Gtk
bm.RUNNER, bm.NPU_SOCKET, bm.CPUFREQ_DIR = HERE + "/runner", HERE + "/npu.sock", HERE + "/cpufreq"
bm.LLM_RUNNER = HERE + "/llm-runner"
said = {}
bm.storage_text = lambda directory: "Disk" if os.path.isdir(directory) else ""
# The power profile: what the window asks for, never the host's system bus
held = []
bm.PerformanceHold = type("Hold", (), {"hold": lambda s: held.append("hold"), "release": lambda s: held.append("release")})

# The measuring program: prints the references of its part; HERE/<part> holds another script
with open(bm.RUNNER, "w") as f:
    f.write(f'#!/bin/sh\necho "$@" >> {HERE}/calls\n[ -f {HERE}/$1.sh ] && . {HERE}/$1.sh\ncat {HERE}/$1.out\n')
os.chmod(bm.RUNNER, 0o755)
# The language model's program: the same stand-in, as part "llm"
with open(bm.LLM_RUNNER, "w") as f:
    f.write(f'#!/bin/sh\nexec {bm.RUNNER} llm "$@"\n')
os.chmod(bm.LLM_RUNNER, 0o755)
npu_lines = b""
for area in bm.make_areas():
    text = "library x not found\n" + "".join(f"result {t.key} {t.reference or 200}\n" for t in area.tests)
    if area.key == "gpu":
        text = "info gpu-name Mali <1>\ninfo gpu-version 3.2\nresult gpu-unknown 3\n" + text
    if area.key == "npu":
        npu_lines = text.encode()
    with open(f"{HERE}/{area.key}.out", "w") as f:
        f.write(text)
hung_up = threading.Event()

def serve(silent):
    s = socket.socket(socket.AF_UNIX)
    s.bind(bm.NPU_SOCKET)
    s.listen(1)
    def answer():
        c, _a = s.accept()
        if silent:
            c.recv(1)  # until the app hangs up
            hung_up.set()
        else:
            c.sendall(npu_lines)
        c.close()
    threading.Thread(target=answer, daemon=True).start()

def wait(condition, what, seconds=20):
    context, over = GLib.MainContext.default(), []
    GLib.timeout_add_seconds(seconds, lambda: over.append(1))
    while not condition():
        assert not over, what
        context.iteration(True)

def rows(w):
    return {k: (r.points.get_label(), r.get_subtitle()) for k, r in w.rows.items()}

def scenes(app):
    global npu_lines
    w = app.get_active_window()
    button = w.button
    said["start"] = [w.total.get_label(), button.get_label(), rows(w)["cpu"], w.caption.get_label()]
    said["actions"] = [app.lookup_action(a).get_enabled() for a in ("copy", "clear")]
    inhibited = []
    app.inhibit = lambda window, flags, reason: inhibited.append(int(flags)) or 7
    app.uninhibit = inhibited.append

    def whole():
        button.emit("clicked")
        assert button.get_label() == "_Stop" and not app.lookup_action("copy").get_enabled()
        wait(lambda: w.measurement is None, "run")

    if SCENE == "run":
        serve(False)
        whole()
        said["calls"] = open(HERE + "/calls").read().split("\n")
        said["done"] = [w.total.get_label(), button.get_label(), rows(w)]
        said["sort"] = w.rows["cpu"].labels["cpu-single-sort"].get_label()
        said["inhibited"] = list(inhibited)
        said["held"] = list(held)
        said["earlier"] = [w.earlier.get_visible(), len(w.earlier_rows)]
        said["caption"] = w.caption.get_label()
        os.unlink(bm.NPU_SOCKET)
        serve(False)
        # The second run on a warm phone: its fast core held down
        os.makedirs(HERE + "/cpufreq/policy7")
        open(HERE + "/cpufreq/policy7/cpuinfo_max_freq", "w").write("3014400\n")
        open(HERE + "/cpufreq/policy7/scaling_max_freq", "w").write("2457600\n")
        whole()
        said["earlier again"] = [w.earlier.get_visible(), len(w.earlier_rows)]
        said["held caption"] = w.caption.get_label()
        said["stored held"] = [r.get("held_down", False) for r in json.load(open(w.runs.path))]
        # Shown on the earlier runs as well
        os.unlink(bm.NPU_SOCKET)
        serve(False)
        os.unlink(HERE + "/cpufreq/policy7/scaling_max_freq")
        whole()
        said["earlier held"] = [r.get_subtitle() for r in w.earlier_rows]
        said["watch"] = w.watch
        texts = []
        w.get_clipboard = lambda: type("C", (), {"set": lambda s, t: texts.append(t)})()
        app.activate_action("copy", None)
        wait(lambda: texts, "copy")
        said["copied"] = texts[0]
        app.activate_action("about", None)
        dialogs = []
        real = Adw.AlertDialog.present
        Adw.AlertDialog.present = lambda d, parent: (dialogs.append(d), real(d, parent))
        app.activate_action("clear", None)
        wait(lambda: dialogs, "dialog")
        dialogs[0].emit("response", "cancel")
        said["kept"] = len(w.runs.runs)
        dialogs[0].emit("response", "clear")
        said["cleared"] = [len(w.runs.runs), w.total.get_label(), app.lookup_action("clear").get_enabled()]
        app.activate()
        said["windows"] = len(app.get_windows())
    elif SCENE == "failures":
        # An error line after one value; a crash without a word; no socket for the NPU
        open(HERE + "/memory.out", "w").write("result memory-read 15\nerror Not enough memory\n")
        open(HERE + "/storage.out", "w").write("error /somewhere: Input/output error\n")
        open(HERE + "/gpu.sh", "w").write("echo result gpu-geometry 99; kill -SEGV $$\n")
        whole()
        said["done"] = [w.total.get_label(), rows(w)]
        said["read"] = w.rows["memory"].labels["memory-read"].get_label()
        said["stored"] = json.load(open(w.runs.path))[0]["errors"]
    elif SCENE == "nofloat":
        # The NPU of the Edge 50 Ultra: no float16
        npu_lines = b"result npu-int8 830\ninfo unsupported npu-float16\nresult npu-cpu 200\n"
        serve(False)
        whole()
        said["done"] = [w.total.get_label(), rows(w)["npu"], w.rows["npu"].labels["npu-float16"].get_label()]
        said["stored"] = json.load(open(w.runs.path))[0].get("unsupported")
        texts = []
        w.get_clipboard = lambda: type("C", (), {"set": lambda s, t: texts.append(t)})()
        app.activate_action("copy", None)
        wait(lambda: texts, "copy")
        said["copied"] = texts[0]
    elif SCENE == "nollm":
        # No model loaded; then llama-bench fails after one value
        open(HERE + "/llm.out", "w").write("".join(f"info unsupported {t.key}\n" for t in w.areas[5].tests))
        serve(False)
        whole()
        said["none"] = [w.total.get_label(), rows(w)["llm"], w.rows["llm"].labels["llm-e2b-answer"].get_label()]
        texts = []
        w.get_clipboard = lambda: type("C", (), {"set": lambda s, t: texts.append(t)})()
        app.activate_action("copy", None)
        wait(lambda: texts, "copy")
        said["copied"] = texts[0]
        open(HERE + "/llm.out", "w").write("info unsupported llm-e4b-prompt\ninfo unsupported llm-e4b-answer\n"
                                           "result llm-e2b-prompt 30\nerror The language model failed\n")
        os.unlink(bm.NPU_SOCKET)
        serve(False)
        whole()
        said["failed"] = [w.total.get_label(), rows(w)["llm"], w.rows["llm"].labels["llm-e4b-answer"].get_label()]
        said["stored"] = json.load(open(w.runs.path))[-1]["errors"]
    elif SCENE == "nothing":
        os.unlink(bm.RUNNER)
        os.unlink(bm.LLM_RUNNER)
        # Over before the click returns
        button.emit("clicked")
        assert w.measurement is None and inhibited == [12, 7]
        said["done"] = [w.total.get_label(), rows(w)["cpu"], len(w.runs.runs)]
    elif SCENE == "hang":
        bm.SILENCE_S = 1
        open(HERE + "/cpu.sh", "w").write("exec sleep 60\n")
        serve(True)
        whole()
        said["done"] = rows(w)
        said["hung up"] = hung_up.wait(5)
    elif SCENE == "stop":
        open(HERE + "/memory.sh", "w").write("echo result memory-read 15; exec sleep 60\n")
        button.emit("clicked")
        row = w.rows["memory"]
        wait(lambda: row.progress.get_fraction() == 0.25, "progress")
        said["running"] = [row.get_subtitle(), row.progress.get_visible(), row.points.get_visible(),
                           rows(w)["gpu"], w.total.get_label()]
        process = w.measurement.process
        button.emit("clicked")
        process.wait(None)
        said["stopped"] = [process.get_if_signaled(), w.measurement is None, rows(w)["memory"], button.get_label(),
                           len(w.runs.runs), list(inhibited), list(held)]
        # And while the NPU measures, by closing the window
        os.unlink(HERE + "/memory.sh")
        serve(True)
        button.emit("clicked")
        wait(lambda: w.measurement and w.measurement.connection, "npu")
        w.close()
        said["closed"] = [hung_up.wait(5), w.measurement is None]
        for _i in range(20):
            GLib.MainContext.default().iteration(False)
        # An answer that comes too late to the question whether to clear
        app.on_clear_response(None, "clear")

Base = bm.App

class App(Base):
    def do_activate(self):
        Base.do_activate(self)
        if not said:
            said["started"] = True
            GLib.idle_add(self.go)
    def go(self):
        try:
            scenes(self)
        finally:
            self.quit()

bm.App = App
said["status"] = bm.main([])
print("SAID " + json.dumps(said))
'''


def play(screen, tmp_path, scene):
    # Short: a Unix socket's path has to fit into 108 characters
    here = Path(tempfile.mkdtemp(prefix="b-", dir=screen["HOME"]))
    driver = here / "driver.py"
    driver.write_text(DRIVER)
    env = dict(screen, XDG_DATA_HOME=str(here / "data"), XDG_CACHE_HOME=str(here / "cache"))
    r = subprocess.run([sys.executable, str(driver), str(APP), str(here), scene], env=env, capture_output=True,
                       text=True, timeout=120)
    if "Namespace Adw not available" in r.stderr or "Namespace Gtk not available" in r.stderr:
        pytest.skip("no GTK 4 or libadwaita on the host")
    said = [line for line in r.stdout.splitlines() if line.startswith("SAID ")]
    assert said and "Traceback" not in r.stderr and "CRITICAL" not in r.stderr, r.stderr
    return json.loads(said[0][5:]), r.stderr, here


def test_window_whole_run(screen, tmp_path):
    said, stderr, here = play(screen, tmp_path, "run")
    assert said["start"] == ["–", "_Start", ["–", ""], "Takes a few minutes. Close other apps first."]
    assert said["actions"] == [False, False]
    assert said["calls"] == ["cpu", "memory", f"storage {here}/cache/pocketarch-benchmark", "gpu", "llm", ""]
    total, button, rows = said["done"]
    assert total.replace(",", "") == "1000" and button == "_Start"
    assert {k: v[0].replace(",", "") for k, v in rows.items()} == dict.fromkeys(("cpu", "memory", "storage", "gpu", "npu", "llm"), "1000")
    assert rows["llm"][1] == "Not part of the total"
    # The driver's name as it is, also with characters of the markup
    assert rows["gpu"][1] == "Mali &lt;1&gt;"
    # Also in the first run of all, before which its directory did not exist
    assert rows["storage"][1] == "Disk"
    assert said["sort"] == "14.3 million numbers/s"
    # The screen stays on (idle 8, suspend 4), and may go off again afterwards
    assert said["inhibited"] == [12, 7]
    # Performance while it measures, released at the end
    assert said["held"] == ["hold", "release"]
    assert said["earlier"] == [False, 0] and said["earlier again"] == [True, 1]
    # A run on a warm phone says so; a cool one does not
    assert "held down" not in said["caption"]
    assert said["held caption"].endswith("points\nThe processor was held down: the phone was warm")
    assert said["stored held"] == [False, True]
    assert said["earlier held"] == ["The processor was held down: the phone was warm", ""]
    assert said["watch"] == 0
    assert said["copied"].startswith("Benchmark · ") and "Mali <1>" in said["copied"]
    assert "The processor was held down" not in said["copied"]
    assert said["kept"] == 3 and said["cleared"] == [0, "–", False]
    assert said["windows"] == 1 and said["status"] == 0


def test_window_parts_that_fail(screen, tmp_path):
    said, stderr, _here = play(screen, tmp_path, "failures")
    total, rows = said["done"]
    assert total == "–" and rows["cpu"][0].replace(",", "") == "1000"
    assert rows["memory"] == ["–", "Not enough free memory"] and said["read"] == "15.0 GB/s"
    assert rows["storage"] == ["–", "The test failed"] and "Input/output error" in stderr
    assert rows["gpu"] == ["–", "The test failed"]
    assert rows["npu"] == ["–", "The neural unit cannot be used"]
    assert set(said["stored"]) == {"memory", "storage", "gpu", "npu"}


def test_window_npu_without_float16(screen, tmp_path):
    said, _stderr, _here = play(screen, tmp_path, "nofloat")
    total, npu, label = said["done"]
    assert total.replace(",", "") == "1000" and npu[0].replace(",", "") == "1000" and npu[1] == ""
    assert label == "Not supported" and said["stored"] == ["npu-float16"]
    assert "16-bit floating point: Not supported" in said["copied"]


def test_window_without_a_language_model(screen, tmp_path):
    said, stderr, _here = play(screen, tmp_path, "nollm")
    total, llm, label = said["none"]
    # The phone's total all the same, and where a model is loaded
    assert total.replace(",", "") == "1000" and label == "Not installed"
    assert llm == ["–", "No language model: Settings › Assistant › Voice Assistant"]
    assert "Reading the Question, Gemma 4 E2B: Not installed" in said["copied"]
    assert "\nLanguage Model: – (No language model: Settings › Assistant › Voice Assistant)\n" in said["copied"]
    total, llm, label = said["failed"]
    assert total.replace(",", "") == "1000" and llm == ["–", "The language model failed"] and label == "Not installed"
    assert said["stored"] == {"llm": "The language model failed"} and "llm: The language model failed" in stderr


def test_window_without_the_measuring_program(screen, tmp_path):
    said, _stderr, _here = play(screen, tmp_path, "nothing")
    # Nothing measured: nothing to keep
    assert said["done"] == ["–", ["–", "The test failed"], 0]


def test_window_parts_that_hang(screen, tmp_path):
    said, stderr, _here = play(screen, tmp_path, "hang")
    assert said["done"]["cpu"] == ["–", "The test failed"] and "cpu: No answer" in stderr
    assert said["done"]["memory"][0] != "–"
    assert said["done"]["npu"] == ["–", "The test failed"] and said["hung up"]


def test_window_stop(screen, tmp_path):
    said, _stderr, _here = play(screen, tmp_path, "stop")
    assert said["running"] == ["Writing", True, False, ["–", "Waiting"], "…"]
    # The measuring program is gone, the window as before the run, nothing is kept
    assert said["stopped"] == [True, True, ["–", ""], "_Start", 0, [12, 7], ["hold", "release"]]
    assert said["closed"] == [True, True]


# --- the power profile ---------------------------------------------------------------------------------

HOLD_DRIVER = r"""
import importlib.util, json, os, sys
APP, SCENE = sys.argv[1:3]
spec = importlib.util.spec_from_file_location("benchmark", APP)
bm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bm)
from gi.repository import Gio, GLib

NAME, PATH, IFACE = bm.POWER_PROFILES
XML = f'''<node><interface name='{IFACE}'>
<method name='HoldProfile'><arg type='s' direction='in'/><arg type='s' direction='in'/><arg type='s' direction='in'/>
 <arg type='u' direction='out'/></method>
<method name='ReleaseProfile'><arg type='u' direction='in'/></method>
<property name='Profiles' type='aa{{sv}}' access='read'/></interface></node>'''
calls = []
address = os.environ["TEST_BUS"]
flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
service = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
profiles = ["power-saver", "balanced"] + (["performance"] if SCENE != "no performance" else [])

def on_call(conn, sender, path, iface, method, params, invocation):
    calls.append([method, *params.unpack()])
    if method == "HoldProfile" and SCENE == "refused":
        invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "Not allowed")
    else:
        invocation.return_value(GLib.Variant("(u)", (7,)) if method == "HoldProfile" else None)

def on_get(conn, sender, path, iface, prop):
    return GLib.Variant("aa{sv}", [{"Profile": GLib.Variant("s", p)} for p in profiles])

if SCENE != "no service":
    service.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(XML).interfaces[0], on_call, on_get, None)
    service.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                      GLib.Variant("(su)", (NAME, 0)), None, Gio.DBusCallFlags.NONE, 5000, None)

def bus():
    if SCENE == "no bus":
        raise GLib.Error("Could not connect")
    return Gio.DBusConnection.new_for_address_sync(address, flags, None, None)

def settle():
    context = GLib.MainContext.default()
    for _i in range(40):
        while context.iteration(False):
            pass
        GLib.usleep(10000)

h = bm.PerformanceHold(get_bus=bus)
if SCENE == "released early":
    # The run ends between the answer about the profiles and the one about the hold
    on_profiles = h.on_profiles
    h.on_profiles = lambda bus, result: (on_profiles(bus, result), h.release())
h.hold()
if SCENE == "stopped at once":
    h.release()  # before the profiles are known
settle()
said = {"held": list(calls), "cookie": h.cookie}
h.release()
settle()
said["calls"] = calls
print("SAID " + json.dumps(said))
"""


@pytest.fixture
def private_bus(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "daemons-hw"))
    from dhw_daemon_bus import PrivateBus
    bus = PrivateBus(tmp_path)
    yield bus.address
    bus.close()


def hold_scene(tmp_path, address, scene):
    driver = tmp_path / "hold.py"
    driver.write_text(HOLD_DRIVER)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "LC_ALL": "C.UTF-8", "TEST_BUS": address,
           "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent"}
    r = subprocess.run([sys.executable, str(driver), str(APP), scene], env=env, capture_output=True, text=True,
                       timeout=60)
    if "Namespace Adw not available" in r.stderr or "Namespace Gtk not available" in r.stderr:
        pytest.skip("no GTK 4 or libadwaita on the host")
    said = [line for line in r.stdout.splitlines() if line.startswith("SAID ")]
    assert said and "Traceback" not in r.stderr, r.stderr
    return json.loads(said[0][5:]), r.stderr


def test_performance_held_while_measuring(tmp_path, private_bus):
    said, _stderr = hold_scene(tmp_path, private_bus, "hold")
    assert said["held"] == [["HoldProfile", "performance", "Measuring", "org.pocketarch.Benchmark"]]
    assert said["cookie"] == 7
    assert said["calls"][1:] == [["ReleaseProfile", 7]]


def test_performance_released_when_the_run_ends_first(tmp_path, private_bus):
    said, _stderr = hold_scene(tmp_path, private_bus, "released early")
    # The answer came after the run: released right away
    assert said["held"] == [["HoldProfile", "performance", "Measuring", "org.pocketarch.Benchmark"], ["ReleaseProfile", 7]]
    assert said["cookie"] is None and len(said["calls"]) == 2


@pytest.mark.parametrize("scene", ["no performance", "no service", "stopped at once"])
def test_no_performance_profile_nothing_held(tmp_path, private_bus, scene):
    # The Plinius has no Performance; a phone without the service has no profiles at all; a run
    # that ends at once holds nothing
    said, stderr = hold_scene(tmp_path, private_bus, scene)
    assert said["calls"] == [] and said["cookie"] is None and stderr == ""


@pytest.mark.parametrize("scene, message", [("refused", "no Performance profile: "), ("no bus", "no system bus: ")])
def test_performance_refused(tmp_path, private_bus, scene, message):
    said, stderr = hold_scene(tmp_path, private_bus, scene)
    assert said["cookie"] is None and f"pocketarch-benchmark: {message}" in stderr
    assert [c[0] for c in said["calls"]] in (["HoldProfile"], [])


# --- the package -------------------------------------------------------------------------------------------

def test_translations_complete():
    pot = subprocess.run(["msgattrib", "--no-obsolete", str(DIR / "pocketarch-benchmark.pot")], capture_output=True, text=True)
    if pot.returncode:
        pytest.skip("no gettext")
    fresh = subprocess.run(["xgettext", "-L", "Python", "--from-code=UTF-8", "--keyword=_", "-o", "-", str(APP)],
                           capture_output=True, text=True, check=True).stdout
    def ids(text):
        return set(re.findall(r'^msgid ((?:".*"\n)+)', text, re.M))
    assert ids(fresh) == ids(pot.stdout)
    for lang in LANGS:
        r = subprocess.run(["msgcmp", str(DIR / f"{lang}.po"), str(DIR / "pocketarch-benchmark.pot")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        desktop = (DIR / "org.pocketarch.Benchmark.desktop").read_text()
        assert f"\nName[{lang}]=" in desktop and f"\nComment[{lang}]=" in desktop


def test_own_icons_are_packaged():
    names = set(re.findall(r'"((?:org\.pocketarch|pocketarch-benchmark)[\w.-]*-symbolic)"', APP.read_text()))
    assert len(names) == 4
    for name in names:
        assert (DIR / f"{name}.svg").is_file()
