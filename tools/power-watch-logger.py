#!/usr/bin/env python3
# Runs on the phone as root (pocketarch-powerwatch.service, installed by tools/power-watch.sh):
# writes down where the battery's power goes, so that the big consumers can be found and cut.
# Read-only: it switches nothing, and it never wakes the phone (its timer is CLOCK_MONOTONIC,
# which stands still in suspend).
#
# Every SAMPLE seconds while awake: battery current × voltage, screen state, GPU load.
# Every RECORD seconds one JSON line in <dir>/<YYYY-MM-DD>.jsonl:
#   t       epoch at the end of the record          dur     seconds covered (CLOCK_BOOTTIME)
#   slept   seconds of it in suspend                cap/cc  battery percent / charge counter µAh
#   st      charger status                          temp    battery °C
#   mw      mean power drawn from the battery (mW; negative: charging), mw_max its peak, n samples
#   mv      mean battery voltage (mV)
#   scr     share of samples with the screen on      bl      mean backlight
#   gpu     mean GPU load %                          cpu     per cpufreq policy: [busy %, mean MHz]
#   susp    suspends [ok, failed] in the record     sleep   per Qualcomm subsystem: share asleep
#   ws      wakeup sources: name → [activations, ms active], the busiest
#   irq     interrupts: name → count, the busiest    proc    processes: name → CPU ms, the busiest
#   net     interface → [bytes in, bytes out]       radio   rfkill soft blocks: type → 0/1
#   self    the logger's own CPU ms
# One "boot" line when it starts (boot id, kernel), so the report sees restarts.
# Files older than KEEP days are removed. POWERWATCH_* variables are for the tests.
import json
import os
import re
import sys
import time

DIR = os.environ.get("POWERWATCH_DIR", "/var/lib/pocketarch-powerwatch")
SYS = os.environ.get("POWERWATCH_SYS", "/sys")
PROC = os.environ.get("POWERWATCH_PROC", "/proc")
SAMPLE = float(os.environ.get("POWERWATCH_SAMPLE", "10"))
RECORD = float(os.environ.get("POWERWATCH_RECORD", "60"))
KEEP = int(os.environ.get("POWERWATCH_KEEP", "14"))
TOP = 8
# Qualcomm's sleep counters tick with the 19.2 MHz always-on timer
QCOM_HZ = 19_200_000


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def number(path):
    try:
        return int(read(path))
    except (TypeError, ValueError):
        return None


def battery_dir():
    """The power supply of type Battery with a current: "battery" first."""
    base = f"{SYS}/class/power_supply"
    names = sorted(os.listdir(base)) if os.path.isdir(base) else []
    names.sort(key=lambda n: n != "battery")
    for name in names:
        d = f"{base}/{name}"
        if read(f"{d}/type") == "Battery" and os.path.exists(f"{d}/current_now"):
            return d
    return None


def screen_paths():
    """Backlight brightness and the display's DPMS state (DSI panel), whichever exist."""
    bl = None
    base = f"{SYS}/class/backlight"
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            bl = f"{base}/{name}/brightness"
            break
    dpms = None
    base = f"{SYS}/class/drm"
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            if "-DSI-" in name and os.path.exists(f"{base}/{name}/dpms"):
                dpms = f"{base}/{name}/dpms"
                break
    return bl, dpms


def gpu_load():
    """GPU load in percent: Adreno (kgsl) or a devfreq GPU with a load file."""
    v = read(f"{SYS}/class/kgsl/kgsl-3d0/gpu_busy_percentage")
    if v is not None:
        m = re.match(r"\s*(\d+)", v)
        return int(m.group(1)) if m else None
    return None


def cpu_policies():
    base = f"{SYS}/devices/system/cpu/cpufreq"
    out = {}
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            if name.startswith("policy"):
                cpus = (read(f"{base}/{name}/related_cpus") or "").split()
                out[name] = [int(c) for c in cpus if c.isdigit()]
    return out


def cpu_times():
    """Per cpu: (busy jiffies, all jiffies) from /proc/stat."""
    out = {}
    for line in (read(f"{PROC}/stat") or "").splitlines():
        parts = line.split()
        if parts and parts[0].startswith("cpu") and parts[0] != "cpu":
            vals = [int(x) for x in parts[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            out[int(parts[0][3:])] = (sum(vals[:8]) - idle, sum(vals[:8]))
    return out


def freq_times(policy):
    """time_in_state of a policy: kHz → 10 ms units."""
    out = {}
    text = read(f"{SYS}/devices/system/cpu/cpufreq/{policy}/stats/time_in_state") or ""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            out[int(parts[0])] = int(parts[1])
    return out


def qcom_sleep():
    """Accumulated sleep of each Qualcomm subsystem, in ticks."""
    base = f"{SYS}/kernel/debug/qcom_stats"
    out = {}
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            m = re.search(r"Accumulated Duration:\s*(\d+)", read(f"{base}/{name}", "") or "")
            if m:
                out[name] = int(m.group(1))
    return out


def wakeup_sources():
    """name → (activations, total ms); the same name more than once is summed."""
    out = {}
    text = read(f"{SYS}/kernel/debug/wakeup_sources") or ""
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 7 and parts[1].isdigit() and parts[6].isdigit():
            a, t = out.get(parts[0], (0, 0))
            out[parts[0]] = (a + int(parts[1]), t + int(parts[6]))
    return out


def interrupts():
    """name → count over all cpus; the name is the irq's last word with its number."""
    out = {}
    lines = (read(f"{PROC}/interrupts") or "").splitlines()
    if not lines:
        return out
    ncpu = len(lines[0].split())
    for line in lines[1:]:
        parts = line.split()
        if not parts or not parts[0].endswith(":"):
            continue
        counts = [int(x) for x in parts[1:1 + ncpu] if x.isdigit()]
        rest = parts[1 + len(counts):]
        irq = parts[0][:-1]
        name = f"{irq} {rest[-1]}" if rest else irq
        out[name] = out.get(name, 0) + sum(counts)
    return out


def process_name(name):
    """kworker threads carry their current work queue in the name ("kworker/u16:7+loop0"):
    one name per queue, not per thread."""
    return re.sub(r"^kworker/[^+-]*", "kworker", name)


def processes():
    """(pid, start time) → (name, CPU ticks); kernel threads included."""
    out = {}
    try:
        pids = [p for p in os.listdir(PROC) if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        stat = read(f"{PROC}/{pid}/stat")
        if not stat or ")" not in stat:
            continue
        name = process_name(stat[stat.index("(") + 1:stat.rindex(")")])
        fields = stat[stat.rindex(")") + 2:].split()
        try:
            out[(pid, fields[19])] = (name, int(fields[11]) + int(fields[12]))
        except (IndexError, ValueError):
            continue
    return out


def net_bytes():
    out = {}
    for line in (read(f"{PROC}/net/dev") or "").splitlines()[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        parts = rest.split()
        if len(parts) >= 9 and name.strip() != "lo":
            out[name.strip()] = (int(parts[0]), int(parts[8]))
    return out


def radios():
    out = {}
    base = f"{SYS}/class/rfkill"
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            t, s = read(f"{base}/{name}/type"), read(f"{base}/{name}/soft")
            if t and s in ("0", "1"):
                # Several of one type (two Bluetooth adapters): blocked only if all are
                out[t] = min(out.get(t, 1), int(s))
    return out


def top(d, n=TOP):
    return dict(sorted(((k, v) for k, v in d.items() if (v[-1] if isinstance(v, list) else v)),
                       key=lambda kv: -(kv[1][-1] if isinstance(kv[1], list) else kv[1]))[:n])


class Watch:
    """Keeps the counters of the last record; take() returns the next record."""

    def __init__(self):
        self.bat = battery_dir()
        self.bl, self.dpms = screen_paths()
        self.policies = cpu_policies()
        self.hz = os.sysconf("SC_CLK_TCK")
        self.samples = []
        self.state = self.counters()

    def counters(self):
        return {
            "boot": time.clock_gettime(time.CLOCK_BOOTTIME),
            "mono": time.monotonic(),
            "cpu": cpu_times(),
            "freq": {p: freq_times(p) for p in self.policies},
            "qcom": qcom_sleep(),
            "ws": wakeup_sources(),
            "irq": interrupts(),
            "proc": processes(),
            "net": net_bytes(),
            "susp": (number(f"{SYS}/power/suspend_stats/success"),
                     number(f"{SYS}/power/suspend_stats/fail")),
            "self": sum(os.times()[:2]),
        }

    def find_late(self):
        """A battery or a screen that was not there at the start: the logger starts early in
        boot, before the charger driver has registered its battery (the Edge 50 Ultra)."""
        if self.bat is None:
            self.bat = battery_dir()
        if self.bl is None and self.dpms is None:
            self.bl, self.dpms = screen_paths()

    def sample(self):
        self.find_late()
        cur = volt = None
        if self.bat:
            cur, volt = number(f"{self.bat}/current_now"), number(f"{self.bat}/voltage_now")
        on = None
        if self.dpms:
            on = read(self.dpms) == "On"
        bl = number(self.bl) if self.bl else None
        if on is None and bl is not None:
            on = bl > 0
        # current_now is negative while the battery discharges: power drawn is positive
        mw = -cur * volt / 1e9 if cur is not None and volt else None
        self.samples.append((mw, on, bl, gpu_load(), volt / 1000 if volt else None))

    def take(self):
        self.find_late()
        new = self.counters()
        old, self.state = self.state, new
        samples, self.samples = self.samples, []
        dur = new["boot"] - old["boot"]
        awake = new["mono"] - old["mono"]
        rec = {"t": int(time.time()), "dur": round(dur, 1), "slept": round(max(dur - awake, 0), 1)}
        if self.bat:
            rec.update(cap=number(f"{self.bat}/capacity"), cc=number(f"{self.bat}/charge_counter"),
                       st=read(f"{self.bat}/status"))
            temp = number(f"{self.bat}/temp")
            rec["temp"] = temp / 10 if temp is not None else None
        mws = [s[0] for s in samples if s[0] is not None]
        if mws:
            rec.update(mw=round(sum(mws) / len(mws)), mw_max=round(max(mws)), n=len(mws))
        mvs = [s[4] for s in samples if s[4] is not None]
        if mvs:
            rec["mv"] = round(sum(mvs) / len(mvs))
        ons = [s[1] for s in samples if s[1] is not None]
        if ons:
            rec["scr"] = round(sum(ons) / len(ons), 2)
        bls = [s[2] for s in samples if s[2] is not None]
        if bls:
            rec["bl"] = round(sum(bls) / len(bls))
        gpus = [s[3] for s in samples if s[3] is not None]
        if gpus:
            rec["gpu"] = round(sum(gpus) / len(gpus), 1)
        cpu = {}
        for policy, cpus in self.policies.items():
            busy = sum(new["cpu"].get(c, (0, 0))[0] - old["cpu"].get(c, (0, 0))[0] for c in cpus)
            total = sum(new["cpu"].get(c, (0, 0))[1] - old["cpu"].get(c, (0, 0))[1] for c in cpus)
            fd = {f: t - old["freq"].get(policy, {}).get(f, 0)
                  for f, t in new["freq"].get(policy, {}).items()}
            ft = sum(fd.values())
            mhz = round(sum(f * t for f, t in fd.items()) / ft / 1000) if ft > 0 else None
            cpu[policy] = [round(100 * busy / total, 1) if total > 0 else 0, mhz]
        rec["cpu"] = cpu
        s_new, s_old = new["susp"], old["susp"]
        if None not in s_new and None not in s_old:
            rec["susp"] = [s_new[0] - s_old[0], s_new[1] - s_old[1]]
        if new["qcom"] and dur > 0:
            rec["sleep"] = {k: round(min((v - old["qcom"].get(k, v)) / QCOM_HZ / dur, 1), 3)
                            for k, v in new["qcom"].items()}
        ws = {k: [a - old["ws"].get(k, (0, 0))[0], t - old["ws"].get(k, (0, 0))[1]]
              for k, (a, t) in new["ws"].items()}
        rec["ws"] = top({k: v for k, v in ws.items() if v[0] > 0 or v[1] > 0})
        rec["irq"] = top({k: v - old["irq"].get(k, v) for k, v in new["irq"].items()})
        procs = {}
        for key, (name, ticks) in new["proc"].items():
            # A process seen for the first time: all of its time falls in this record
            used = ticks - old["proc"].get(key, (name, 0))[1]
            if used > 0:
                procs[name] = procs.get(name, 0) + used * 1000 // self.hz
        rec["proc"] = top(procs)
        rec["net"] = {k: [i - old["net"].get(k, (i, o))[0], o - old["net"].get(k, (i, o))[1]]
                      for k, (i, o) in new["net"].items()
                      if (i, o) != old["net"].get(k, (i, o))}
        rec["radio"] = radios()
        rec["self"] = round((new["self"] - old["self"]) * 1000)
        return rec


def write(rec):
    day = time.strftime("%Y-%m-%d", time.localtime(rec["t"]))
    with open(f"{DIR}/{day}.jsonl", "a") as f:
        f.write(json.dumps(rec, separators=(",", ":")) + "\n")


def prune(now=None):
    cutoff = time.strftime("%Y-%m-%d", time.localtime((now or time.time()) - KEEP * 86400))
    for name in os.listdir(DIR):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.jsonl", name) and name[:10] < cutoff:
            os.remove(f"{DIR}/{name}")


def main():
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    watch = Watch()
    write({"t": int(time.time()), "boot": read(f"{PROC}/sys/kernel/random/boot_id"),
           "kernel": os.uname().release})
    prune()
    once = bool(os.environ.get("POWERWATCH_ONCE"))
    next_record = time.monotonic() + RECORD
    while True:
        watch.sample()
        if once or time.monotonic() >= next_record:
            write(watch.take())
            next_record = time.monotonic() + RECORD
            prune()
            if once:
                return 0
        time.sleep(SAMPLE)


if __name__ == "__main__":
    sys.exit(main())
