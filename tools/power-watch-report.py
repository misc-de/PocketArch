#!/usr/bin/env python3
# Sums up the power watch's records (tools/power-watch-logger.py, fetched by tools/power-watch.sh):
# what the phone draws with the screen on and off, how much of the off time it really sleeps,
# and who keeps it awake. Only time on battery counts; charging is left out.
#
# Usage: tools/power-watch-report.py [--hours N] FILE.jsonl...
#
# Power with the screen on is the mean of the current samples (the phone is awake then). With
# the screen off the samples only see the awake moments, so the mean over the whole time comes
# from the charge counter, which moves in coarse steps: it needs an hour or more to be right.
import argparse
import json
import sys
import time

# "Not charging": on the charger at its limit, the battery neither gives nor takes
CHARGING = ("Charging", "Full", "Not charging")


def load(paths):
    recs = []
    for path in paths:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        recs.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    recs.sort(key=lambda r: r["t"])
    return recs


def on_battery(r):
    return r.get("st") not in CHARGING and r.get("mw", 0) >= 0


def screen_on(r):
    return r.get("scr", 0) >= 0.5


class Bucket:
    """Sums of one kind of time: screen on, or screen off."""

    def __init__(self):
        self.dur = self.slept = self.awake_mwh = self.awake_s = 0.0
        self.cc_uah = self.cc_mwh = self.cc_s = 0.0
        self.proc, self.ws, self.irq, self.net = {}, {}, {}, {}
        self.soc_sleep = self.soc_s = 0.0
        self.susp = [0, 0]

    def add(self, r, prev):
        dur = r.get("dur", 0)
        awake = dur - r.get("slept", 0)
        self.dur += dur
        self.slept += r.get("slept", 0)
        if "mw" in r:
            self.awake_mwh += r["mw"] * awake / 3600
            self.awake_s += awake
        # Charge counter across this record, when the one before it is of the same boot
        if prev is not None and prev.get("cc") is not None and r.get("cc") is not None:
            used = prev["cc"] - r["cc"]
            if used >= 0:
                self.cc_uah += used
                self.cc_mwh += used * r.get("mv", 3850) / 1e6
                self.cc_s += dur
        for k, v in r.get("proc", {}).items():
            self.proc[k] = self.proc.get(k, 0) + v
        for k, (a, t) in r.get("ws", {}).items():
            old = self.ws.get(k, (0, 0))
            self.ws[k] = (old[0] + a, old[1] + t)
        for k, v in r.get("irq", {}).items():
            self.irq[k] = self.irq.get(k, 0) + v
        for k, (i, o) in r.get("net", {}).items():
            old = self.net.get(k, (0, 0))
            self.net[k] = (old[0] + i, old[1] + o)
        if "aosd" in r.get("sleep", {}):
            self.soc_sleep += r["sleep"]["aosd"] * dur
            self.soc_s += dur
        for i, v in enumerate(r.get("susp", [])[:2]):
            self.susp[i] += v

    def mean_mw(self):
        """Over the whole time: the charge counter when it covers an hour, else the samples."""
        if self.cc_s >= 3600 and self.cc_uah > 0:
            return self.cc_mwh * 3600 / self.cc_s, "charge counter"
        if self.awake_s and self.slept == 0:
            return self.awake_mwh * 3600 / self.awake_s, "samples"
        return None, None


def fmt_h(seconds):
    return f"{seconds / 3600:.1f} h"


def per_hour(value, seconds):
    return value * 3600 / seconds if seconds else 0


def ranked(d, n, key=lambda v: v):
    return sorted(d.items(), key=lambda kv: -key(kv[1]))[:n]


def human_bytes(n):
    for unit in ("B", "kB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def show_bucket(name, b, out, top):
    if not b.dur:
        return
    mw, source = b.mean_mw()
    print(f"\n== {name}: {fmt_h(b.dur)}", file=out)
    if mw is not None:
        print(f"   mean power {mw:.0f} mW ({source})", file=out)
    if b.awake_s:
        print(f"   while awake {b.awake_mwh * 3600 / b.awake_s:.0f} mW "
              f"({fmt_h(b.awake_s)} awake, {100 * b.slept / b.dur:.0f} % suspended)", file=out)
    if b.soc_s:
        print(f"   whole SoC in deep sleep (aosd) {100 * b.soc_sleep / b.soc_s:.1f} % of the time",
              file=out)
    print(f"   suspends {b.susp[0]} ok, {b.susp[1]} failed", file=out)
    if b.proc:
        print("   CPU per hour:", ", ".join(f"{k} {per_hour(v, b.dur) / 1000:.0f} s"
                                         for k, v in ranked(b.proc, top)), file=out)
    if b.ws:
        print("   held awake per hour:", ", ".join(
            f"{k} {per_hour(v[1], b.dur) / 1000:.0f} s ({per_hour(v[0], b.dur):.0f}×)"
            for k, v in ranked(b.ws, top, key=lambda v: v[1])), file=out)
    if b.irq:
        print("   interrupts per hour:", ", ".join(f"{k} {per_hour(v, b.dur):.0f}"
                                               for k, v in ranked(b.irq, top)), file=out)
    if b.net:
        print("   network per hour:", ", ".join(
            f"{k} ↓{human_bytes(per_hour(v[0], b.dur))} ↑{human_bytes(per_hour(v[1], b.dur))}"
            for k, v in ranked(b.net, top, key=lambda v: v[0] + v[1])), file=out)


def hourly(recs, out):
    """One line per hour on battery: percent lost, mean power from the charge counter, screen."""
    hours = {}
    prev = None
    for r in recs:
        if "boot" in r:
            prev = None
            continue
        if on_battery(r):
            h = hours.setdefault(time.strftime("%m-%d %H:00", time.localtime(r["t"])),
                                 {"dur": 0, "on": 0, "slept": 0, "mwh": 0, "cc_s": 0,
                                  "cap": []})
            h["dur"] += r.get("dur", 0)
            h["on"] += r.get("dur", 0) * r.get("scr", 0)
            h["slept"] += r.get("slept", 0)
            if prev is not None and prev.get("cc") is not None and r.get("cc") is not None \
                    and prev["cc"] >= r["cc"]:
                h["mwh"] += (prev["cc"] - r["cc"]) * r.get("mv", 3850) / 1e6
                h["cc_s"] += r.get("dur", 0)
            if r.get("cap") is not None:
                h["cap"].append(r["cap"])
        prev = r
    if not hours:
        return
    print("\n== per hour on battery\n   hour         lost   mean    screen on  suspended",
          file=out)
    for key, h in hours.items():
        lost = h["cap"][0] - h["cap"][-1] if h["cap"] else 0
        mw = f"{h['mwh'] * 3600 / h['cc_s']:5.0f} mW" if h["cc_s"] else "    ? mW"
        print(f"   {key}  {lost:3d} %  {mw}  {h['on'] / 60:4.0f} min  "
              f"{100 * h['slept'] / h['dur'] if h['dur'] else 0:5.0f} %", file=out)


def report(recs, out=None, top=6):
    out = out or sys.stdout
    data = [r for r in recs if "boot" not in r]
    if not data:
        print("no records", file=sys.stderr)
        return 1
    boots = [r for r in recs if "boot" in r]
    first, last = data[0]["t"] - data[0].get("dur", 0), data[-1]["t"]
    print(f"power watch {time.strftime('%F %H:%M', time.localtime(first))} – "
          f"{time.strftime('%F %H:%M', time.localtime(last))}, {len(data)} records, "
          f"{len(boots)} start(s) of the watch", file=out)
    on, off = Bucket(), Bucket()
    charging = 0.0
    prev = None
    for r in recs:
        if "boot" in r:
            prev = None
            continue
        if not on_battery(r):
            charging += r.get("dur", 0)
            prev = None
            continue
        (on if screen_on(r) else off).add(r, prev)
        prev = r
    if charging:
        print(f"charging (left out): {fmt_h(charging)}", file=out)
    batt = [r for r in data if on_battery(r) and r.get("cap") is not None]
    if len(batt) > 1:
        spent = sum(r.get("dur", 0) for r in batt[1:])
        lost = sum(max(a["cap"] - b["cap"], 0) for a, b in zip(batt, batt[1:]))
        print(f"on battery: {fmt_h(spent)}, {lost} % used, "
              f"{per_hour(lost, spent):.1f} %/h", file=out)
    show_bucket("screen on", on, out, top)
    show_bucket("screen off", off, out, top)
    hourly(recs, out)
    selfs = [r.get("self", 0) for r in data]
    print(f"\nthe watch itself: {sum(selfs) / 1000:.1f} s CPU in {len(selfs)} records", file=out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Sum up the power watch's records")
    ap.add_argument("--hours", type=float, help="only the last N hours")
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("files", nargs="+")
    args = ap.parse_args(argv)
    recs = load(args.files)
    if args.hours and recs:
        since = recs[-1]["t"] - args.hours * 3600
        recs = [r for r in recs if r["t"] >= since]
    return report(recs, top=args.top)


if __name__ == "__main__":
    sys.exit(main())
