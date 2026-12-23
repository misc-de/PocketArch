# tools/power-watch.sh with its logger (runs on the phone) and its report: the power watch that
# writes down where the battery's power goes. The logger reads a sysfs and a /proc tree in
# tmp_path; power-watch.sh talks to a fake ssh.

import json
import subprocess
import time

import pytest

from conftest import TOOLS, load_script

CONTROL = TOOLS / "power-watch.sh"
logger = load_script(TOOLS / "power-watch-logger.py", "power_watch_logger")
report = load_script(TOOLS / "power-watch-report.py", "power_watch_report")

WAKEUP_SOURCES = """\
name\t\tactive_count\tevent_count\twakeup_count\texpire_count\tactive_since\ttotal_time\tmax_time
peer_set_key\t{a}\t\t1\t\t0\t\t0\t\t0\t\t{t}\t\t39
peer_set_key\t1\t\t1\t\t0\t\t0\t\t0\t\t5\t\t5
idle_source\t0\t\t0\t\t0\t\t0\t\t0\t\t0\t\t0
broken line
"""

INTERRUPTS = """\
           CPU0       CPU1
 11:     {timer}      100     GICv3  27 Level     arch_timer
IPI0:    {ipi}        10       Rescheduling interrupts
 99:          0          0     GICv3  99 Level     quiet
not an irq line
"""

NET_DEV = """\
Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: {lo} 1 0 0 0 0 0 0 {lo} 1 0 0 0 0 0 0
 wlan0: {rx} 10 0 0 0 0 0 0 {tx} 5 0 0 0 0 0 0
 rmnet0: 7 1 0 0 0 0 0 0 7 1 0 0 0 0 0 0
"""


def write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def proc_stat(pid, name, ticks, start="500"):
    # pid (comm) state ppid … utime(14) stime(15) … starttime(22)
    fields = ["S", "1"] + ["0"] * 9 + [str(ticks), "0"] + ["0"] * 6 + [start] + ["0"] * 5
    return f"{pid} ({name}) " + " ".join(fields) + "\n"


@pytest.fixture
def phone(tmp_path, monkeypatch):
    sys_root, proc = tmp_path / "sys", tmp_path / "proc"
    bat = "class/power_supply/battery"
    for rel, value in {f"{bat}/type": "Battery", f"{bat}/current_now": "-400000",
                       f"{bat}/voltage_now": "4000000", f"{bat}/capacity": "80",
                       f"{bat}/charge_counter": "3000000", f"{bat}/status": "Discharging",
                       f"{bat}/temp": "315",
                       # a USB supply, and a second battery without a current: both passed over
                       "class/power_supply/usb/type": "USB",
                       "class/power_supply/usb/current_now": "0",
                       "class/power_supply/aux/type": "Battery",
                       "class/backlight/panel0-backlight/brightness": "600",
                       "class/drm/card0-DSI-1/dpms": "On",
                       "class/drm/card0-DP-1/dpms": "Off",
                       "class/kgsl/kgsl-3d0/gpu_busy_percentage": "15 %",
                       "devices/system/cpu/cpufreq/policy0/related_cpus": "0 1",
                       "devices/system/cpu/cpufreq/policy0/stats/time_in_state":
                           "1000000 100\n2000000 100\n",
                       "devices/system/cpu/cpufreq/policy2/related_cpus": "2",
                       "kernel/debug/qcom_stats/aosd":
                           "Count: 1\nAccumulated Duration: 0\n",
                       "kernel/debug/qcom_stats/ddr_stats": "LPM 1: no duration line\n",
                       "kernel/debug/wakeup_sources": WAKEUP_SOURCES.format(a=1, t=39),
                       "power/suspend_stats/success": "3",
                       "power/suspend_stats/fail": "1",
                       "class/rfkill/rfkill0/type": "bluetooth",
                       "class/rfkill/rfkill0/soft": "1",
                       "class/rfkill/rfkill1/type": "bluetooth",
                       "class/rfkill/rfkill1/soft": "0",
                       "class/rfkill/rfkill2/type": "wlan",
                       "class/rfkill/rfkill2/soft": "1"}.items():
        write(sys_root, rel, value + "\n")
    write(proc, "stat", "cpu  1 2 3 4\ncpu0 10 0 10 80 0 0 0 0\ncpu1 0 0 0 100 0 0 0 0\n"
          "cpu2 5 0 0 95 0 0 0 0\n")
    write(proc, "interrupts", INTERRUPTS.format(timer=1000, ipi=50))
    write(proc, "net/dev", NET_DEV.format(lo=99, rx=1000, tx=500))
    write(proc, "1/stat", proc_stat(1, "systemd", 100))
    write(proc, "20/stat", proc_stat(20, "kworker/u16:7+loop0", 300))
    write(proc, "21/stat", proc_stat(21, "kworker/u16:2-memlat_wq", 10))
    write(proc, "33/stat", "33 broken\n")
    write(proc, "34/stat", "34 (short) S 1\n")
    write(proc, "sys/kernel/random/boot_id", "boot-1\n")
    out = tmp_path / "out"
    monkeypatch.setattr(logger, "SYS", str(sys_root))
    monkeypatch.setattr(logger, "PROC", str(proc))
    monkeypatch.setattr(logger, "DIR", str(out))
    return {"sys": sys_root, "proc": proc, "out": out}


def advance(phone):
    """Counters a minute later: CPU, frequencies, sleep, wakeups, irqs, processes, network."""
    s, p = phone["sys"], phone["proc"]
    write(p, "stat", "cpu  1 2 3 4\ncpu0 30 0 30 140 0 0 0 0\ncpu1 0 0 0 200 0 0 0 0\n"
          "cpu2 5 0 0 195 0 0 0 0\n")
    write(s, "devices/system/cpu/cpufreq/policy0/stats/time_in_state", "1000000 200\n2000000 400\n")
    write(s, "kernel/debug/qcom_stats/aosd", f"Count: 2\nAccumulated Duration: {19_200_000 * 6}\n")
    write(s, "kernel/debug/wakeup_sources", WAKEUP_SOURCES.format(a=4, t=1039))
    write(s, "power/suspend_stats/success", "5\n")
    write(p, "interrupts", INTERRUPTS.format(timer=4000, ipi=150))
    write(p, "net/dev", NET_DEV.format(lo=999, rx=3000, tx=600))
    # kworker 20 now works for another queue: the same thread, only its name changed
    write(p, "20/stat", proc_stat(20, "kworker/u16:7-events", 320))
    # pid 21 ended, a new process got its number
    write(p, "21/stat", proc_stat(21, "gnome-shell", 7, start="9000"))
    write(p, "1/stat", proc_stat(1, "systemd", 150))


def test_logger_record_from_counters(phone, monkeypatch):
    clock = iter([100.0, 160.0])
    mono = iter([10.0, 64.0])
    monkeypatch.setattr(logger.time, "clock_gettime", lambda _c: next(clock))
    monkeypatch.setattr(logger.time, "monotonic", lambda: next(mono))
    monkeypatch.setattr(logger.os, "sysconf", lambda _n: 100)
    watch = logger.Watch()
    watch.sample()
    write(phone["sys"], "class/power_supply/battery/current_now", "-600000\n")
    watch.sample()
    advance(phone)
    rec = watch.take()
    assert rec["dur"] == 60 and rec["slept"] == 6
    assert (rec["cap"], rec["cc"], rec["st"], rec["temp"]) == (80, 3000000, "Discharging", 31.5)
    # current is negative while discharging: drawn power positive, 1.6 and 2.4 W
    assert (rec["mw"], rec["mw_max"], rec["n"], rec["mv"]) == (2000, 2400, 2, 4000)
    assert (rec["scr"], rec["bl"], rec["gpu"]) == (1.0, 600, 15.0)
    # policy0: cpu0 busy 40 of 100 jiffies, cpu1 idle 100 → 40/200; 100 at 1 GHz, 300 at 2 GHz
    assert rec["cpu"]["policy0"] == [20.0, 1750]
    assert rec["cpu"]["policy2"] == [0.0, None]
    assert rec["susp"] == [2, 0]
    assert rec["sleep"] == {"aosd": 0.1}
    # both peer_set_key lines summed, the idle source left out
    assert rec["ws"] == {"peer_set_key": [3, 1000]}
    assert rec["irq"] == {"11 arch_timer": 3000, "IPI0 interrupts": 100}
    # kworker by queue; the renamed thread keeps its count, the new process on pid 21 counts whole
    assert rec["proc"] == {"systemd": 500, "kworker-events": 200, "gnome-shell": 70}
    assert rec["net"] == {"wlan0": [2000, 100]}
    assert rec["radio"] == {"bluetooth": 0, "wlan": 1}
    assert isinstance(rec["self"], int)


def test_logger_screen_from_backlight_without_dsi(phone):
    for f in (phone["sys"] / "class/drm").glob("*DSI*/dpms"):
        f.unlink()
    write(phone["sys"], "class/backlight/panel0-backlight/brightness", "0\n")
    watch = logger.Watch()
    watch.sample()
    assert watch.samples[0][1] is False
    write(phone["sys"], "class/backlight/panel0-backlight/brightness", "5\n")
    watch.sample()
    assert watch.samples[1][1] is True


def test_logger_without_battery_gpu_or_counters(tmp_path, monkeypatch):
    monkeypatch.setattr(logger, "SYS", str(tmp_path / "nosys"))
    monkeypatch.setattr(logger, "PROC", str(tmp_path / "noproc"))
    watch = logger.Watch()
    assert watch.bat is None and watch.bl is None and watch.dpms is None
    watch.sample()
    rec = watch.take()
    assert "mw" not in rec and "cap" not in rec and "scr" not in rec and "gpu" not in rec
    assert "susp" not in rec and "sleep" not in rec
    assert rec["proc"] == {} and rec["irq"] == {} and rec["net"] == {} and rec["cpu"] == {}


def test_logger_finds_a_battery_and_screen_that_come_late(phone, tmp_path, monkeypatch):
    # At the start (early in boot) neither the charger's battery nor the panel is registered yet
    real_sys = str(phone["sys"])
    monkeypatch.setattr(logger, "SYS", str(tmp_path / "early"))
    watch = logger.Watch()
    assert watch.bat is None and watch.bl is None and watch.dpms is None
    monkeypatch.setattr(logger, "SYS", real_sys)
    watch.sample()
    assert watch.bat == f"{real_sys}/class/power_supply/battery"
    assert watch.dpms == f"{real_sys}/class/drm/card0-DSI-1/dpms"
    assert watch.samples[0][0] == 1600 and watch.samples[0][1] is True
    rec = watch.take()
    assert (rec["cap"], rec["st"], rec["mw"], rec["scr"]) == (80, "Discharging", 1600, 1.0)


def test_logger_finds_a_late_battery_for_the_record_alone(phone, tmp_path, monkeypatch):
    # A record without a sample in between still looks again
    real_sys = str(phone["sys"])
    monkeypatch.setattr(logger, "SYS", str(tmp_path / "early"))
    watch = logger.Watch()
    monkeypatch.setattr(logger, "SYS", real_sys)
    rec = watch.take()
    assert rec["cap"] == 80 and "mw" not in rec


def test_logger_odd_values(phone):
    write(phone["sys"], "class/kgsl/kgsl-3d0/gpu_busy_percentage", "n/a\n")
    write(phone["sys"], "class/power_supply/battery/voltage_now", "zero\n")
    write(phone["sys"], "class/power_supply/battery/temp", "\n")
    write(phone["proc"], "interrupts", "")
    watch = logger.Watch()
    watch.sample()
    assert watch.samples[0][0] is None and watch.samples[0][3] is None
    rec = watch.take()
    assert rec["temp"] is None and rec["irq"] == {}


def test_logger_once_writes_a_start_line_and_a_record(phone, monkeypatch):
    monkeypatch.setenv("POWERWATCH_ONCE", "1")
    old = phone["out"] / "2000-01-01.jsonl"
    phone["out"].mkdir()
    old.write_text("{}\n")
    keep = phone["out"] / "notes.txt"
    keep.write_text("x")
    assert logger.main() == 0
    [day] = phone["out"].glob("*.jsonl")
    start, rec = (json.loads(l) for l in day.read_text().splitlines())
    assert start["boot"] == "boot-1" and start["kernel"]
    assert rec["mw"] == 1600 and rec["scr"] == 1.0
    # older than 14 days: gone; other files stay
    assert not old.exists() and keep.exists()


def test_logger_loop_samples_and_records(phone, monkeypatch):
    monkeypatch.delenv("POWERWATCH_ONCE", raising=False)
    monkeypatch.setattr(logger, "RECORD", 0)
    sleeps = []

    def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(logger.time, "sleep", fake_sleep)
    with pytest.raises(KeyboardInterrupt):
        logger.main()
    [day] = phone["out"].glob("*.jsonl")
    assert len(day.read_text().splitlines()) == 3  # start line and one record per round


def test_logger_never_prunes_into_other_names(phone):
    phone["out"].mkdir()
    (phone["out"] / "1999-01-01.jsonl.bak").write_text("x")
    logger.prune(now=time.time())
    assert (phone["out"] / "1999-01-01.jsonl.bak").exists()


# --- the report ---

def rec(t, **kw):
    base = {"t": t, "dur": 60, "slept": 0, "cap": 80, "cc": 3000000, "st": "Discharging",
            "mw": 1000, "mv": 4000, "scr": 0.0, "cpu": {}, "susp": [0, 0], "ws": {}, "irq": {},
            "proc": {}, "net": {}, "self": 10}
    base.update(kw)
    return base


def night(start=1797900000):
    """Screen on for 10 min, then 2 h off with suspends, charging at the end."""
    recs = [{"t": start, "boot": "b1", "kernel": "6.1"}]
    t, cc, cap = start, 3000000, 80
    for _ in range(10):
        t += 60
        cc -= 6250  # 1.5 W at 4 V for a minute
        recs.append(rec(t, cc=cc, cap=cap, mw=1500, scr=1.0, proc={"phoc": 3000},
                        net={"wlan0": [1024, 512]}))
    for i in range(120):
        t += 60
        cc -= 1000
        cap = 80 - (i + 1) // 30
        recs.append(rec(t, cc=cc, cap=cap, mw=300, slept=45, scr=0.0, susp=[1, 0],
                        sleep={"aosd": 0.7}, ws={"wlan": [2, 500]}, irq={"11 timer": 60},
                        proc={"cnss_diag": 200}))
    recs.append({"t": t + 1, "boot": "b2", "kernel": "6.1"})
    recs.append(rec(t + 61, cc=cc + 50000, st="Charging", mw=-9000))
    recs.append(rec(t + 121, cc=cc + 60000, st="Not charging", mw=0))
    return recs


def test_report_splits_screen_on_and_off(capsys):
    assert report.report(night()) == 0
    out = capsys.readouterr().out
    assert "132 records, 2 start(s)" in out
    assert "charging (left out): 0.0 h" in out
    assert "on battery: 2.1 h, 4 % used, 1.9 %/h" in out
    on = out.split("== screen on")[1].split("==")[0]
    # 10 min: too short for the charge counter, the samples count
    assert "mean power 1500 mW (samples)" in on
    assert "phoc 180 s" in on and "wlan0 ↓60.0 kB ↑30.0 kB" in on
    off = out.split("== screen off")[1].split("==")[0]
    # 1000 µAh a minute at 4 V: 4 mWh a minute, 240 mW
    assert "mean power 240 mW (charge counter)" in off
    assert "75 % suspended" in off and "aosd) 70.0 %" in off
    assert "suspends 120 ok, 0 failed" in off
    assert "cnss_diag 12 s" in off and "wlan 30 s (120×)" in off and "11 timer 3600" in off
    assert "== per hour on battery" in out
    # 9 minutes screen on with a counter before them (the first follows a start), 9 off
    assert "12-22 01:00    0 %    870 mW    10 min     36 %" in out
    assert "12-22 02:00    2 %    240 mW" in out
    assert "the watch itself: 1.3 s CPU in 132 records" in out


def test_report_cli_reads_files_and_filters_hours(tmp_path, capsys):
    recs = night()
    path = tmp_path / "2026-12-22.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in recs) + "not json\n\n")
    assert report.main([str(path), "--hours", "1"]) == 0
    out = capsys.readouterr().out
    assert "== screen on" not in out and "== screen off" in out
    # within one hour the charge counter is not enough and the phone slept: no mean
    assert "mean power" not in out.split("== screen off")[1].split("==")[0]


def test_report_without_records(tmp_path, capsys):
    path = tmp_path / "empty.jsonl"
    path.write_text(json.dumps({"t": 1, "boot": "b"}) + "\n")
    assert report.main([str(path)]) == 1
    assert "no records" in capsys.readouterr().err


def test_report_small_helpers():
    assert report.human_bytes(10) == "10 B"
    assert report.human_bytes(5 * 1024 ** 4) == "5120.0 GB"
    b = report.Bucket()
    assert b.mean_mw() == (None, None)
    # a counter that went up (charger for a moment) does not count as used
    b.add(rec(60, cc=2000), rec(0, cc=1000))
    assert b.cc_uah == 0


# --- power-watch.sh against a fake ssh ---

FAKE_SSH = r"""
cmd=${@: -1}
case $cmd in
	*"ls *.jsonl"*) printf '%s\n' ${FILES:-2026-12-22.jsonl} ;;
	"cat "*/2026-12-22.jsonl) cat "$DAY_FILE" ;;
	"head -c "*) head -c "$(echo "$cmd" | cut -d' ' -f3)" "$DAY_FILE" | sha256sum ;;
	*"systemctl restart"*) cat > /dev/null; echo active ;;
	*) cat > /dev/null 2>&1 || true ;;
esac
"""


def control(fake_bin, tmp_path, *args, **extra):
    env = fake_bin.env(POWERWATCH_LOCAL_DIR=tmp_path / "fetched", **extra)
    return subprocess.run(["bash", str(CONTROL), *args], env=env, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=30)


def ssh_commands(fake_bin):
    return [c[-1] for c in fake_bin.calls("ssh")]


def test_control_install_sets_up_a_unit_for_every_boot(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    r = control(fake_bin, tmp_path, "install")
    assert r.returncode == 0, r.stderr
    install, unit = ssh_commands(fake_bin)
    assert "install -d -m 0700 -o root -g root /var/lib/pocketarch-powerwatch" in install
    assert "cat > /var/lib/pocketarch-powerwatch/powerwatch.py.new" in install
    assert "ExecStart=/usr/bin/python3 -I /var/lib/pocketarch-powerwatch/powerwatch.py" in unit
    assert "Restart=always" in unit and "WantedBy=multi-user.target" in unit
    assert "systemctl enable -q pocketarch-powerwatch.service" in unit
    assert "systemctl restart pocketarch-powerwatch.service" in unit
    # its own network namespace would hide the interfaces it counts
    assert "PrivateNetwork" not in unit.split("[Service]")[1]
    assert "also after every restart" in r.stderr


def test_control_install_stops_when_the_directory_is_not_roots(tmp_path, fake_bin):
    fake_bin.stub("ssh", 'case ${@: -1} in *"install -d"*) cat > /dev/null; exit 1;; esac')
    r = control(fake_bin, tmp_path, "install")
    assert r.returncode == 1 and "nothing installed" in r.stderr
    assert len(fake_bin.calls("ssh")) == 1


def test_phone_side_install_refuses_another_owner(tmp_path, fake_bin):
    fake_bin.stub("ssh", FAKE_SSH)
    assert control(fake_bin, tmp_path, "install").returncode == 0
    remote = tmp_path / "var-lib" / "pocketarch-powerwatch"
    remote.parent.mkdir()
    cmd = ssh_commands(fake_bin)[0].replace("/var/lib/pocketarch-powerwatch", str(remote))
    fake_bin.stub("install", 'mkdir -p "${@: -1}"')
    for owner, made in (("1000:1000:700:directory", False), ("0:0:700:directory", True)):
        fake_bin.stub("stat", f"echo '{owner}'")
        r = subprocess.run(["bash", "-c", cmd], env=fake_bin.env(), input="print()\n",
                           capture_output=True, text=True, timeout=10)
        assert (r.returncode == 0) == made
        assert (remote / "powerwatch.py").exists() == made


def test_control_fetch_copies_checks_and_reports(tmp_path, fake_bin):
    day = tmp_path / "day.jsonl"
    day.write_text("".join(json.dumps(r) + "\n" for r in night()))
    fake_bin.stub("ssh", FAKE_SSH)
    r = control(fake_bin, tmp_path, "fetch", DAY_FILE=day)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "fetched" / "2026-12-22.jsonl").read_text() == day.read_text()
    assert "they stay on the phone" in r.stderr
    assert "== screen off" in r.stdout
    assert not any(c.startswith("rm") for c in ssh_commands(fake_bin))
    r = control(fake_bin, tmp_path, "fetch", "1", DAY_FILE=day)
    assert r.returncode == 0 and "== screen on" not in r.stdout


def test_control_fetch_refuses_a_copy_that_differs(tmp_path, fake_bin):
    day = tmp_path / "day.jsonl"
    day.write_text("{}\n")
    fake_bin.stub("ssh", FAKE_SSH.replace('| sha256sum ;;', '| sha256sum | tr 0-9 a-j ;;'))
    r = control(fake_bin, tmp_path, "fetch", DAY_FILE=day)
    assert r.returncode == 1 and "copy differs" in r.stderr
    assert list((tmp_path / "fetched").iterdir()) == []


@pytest.mark.parametrize("args, files, error", [
    (["fetch"], "", "no records on the phone"),
    (["fetch"], "../etc.jsonl", "odd file name on the phone"),
    (["fetch", "x"], "2026-12-22.jsonl", "HOURS must be a number"),
])
def test_control_fetch_errors(tmp_path, fake_bin, args, files, error):
    fake_bin.stub("ssh", FAKE_SSH.replace("${FILES:-2026-12-22.jsonl}", "$FILES"))
    r = control(fake_bin, tmp_path, *args, FILES=files)
    assert r.returncode == 1 and error in r.stderr


def test_control_stop_status_and_usage(tmp_path, fake_bin):
    fake_bin.stub("ssh")
    assert control(fake_bin, tmp_path, "stop").returncode == 0
    [stop] = ssh_commands(fake_bin)
    assert "systemctl disable --now pocketarch-powerwatch.service" in stop
    assert "rm -f /etc/systemd/system/pocketarch-powerwatch.service" in stop
    assert "*.jsonl" not in stop
    r = control(fake_bin, tmp_path, "stop", "--purge")
    assert r.returncode == 0 and "its records too" in r.stderr
    assert "rm -f /var/lib/pocketarch-powerwatch/*.jsonl" in ssh_commands(fake_bin)[-1]
    assert control(fake_bin, tmp_path, "status").returncode == 0
    assert "current_now" in ssh_commands(fake_bin)[-1]
    r = control(fake_bin, tmp_path)
    assert r.returncode == 2 and "Usage" in r.stderr
