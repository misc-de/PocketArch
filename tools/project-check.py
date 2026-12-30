#!/usr/bin/python3 -I
"""Reports what the daily project watch found and nobody has been told yet.

The project server checks once a day what the project has to do for the phones of the beta
channel (tools/project-watch.py: upstream releases, forks behind ALARM, packages the approval
holds back, vulnerabilities to fix or to assess, what Android is behind) and publishes the list. This reads it and
prints the items not reported before, and once a day how many are open in all, so nothing
open is forgotten. The phones themselves say nothing about any of it.

Usage: tools/project-check.py [--quiet] [--all] [--url URL] [--state FILE]
  --quiet  print nothing when there is nothing new (for a session start hook)
  --all    print every open item, reported or not
Exit status: 0 nothing new, 1 new items, 2 the list could not be read.
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import outside  # noqa: E402  (what comes from a server: limited, cleaned, marked)

URL = "https://repo.pocketarch.eu/security/project/watch.json"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "build", "project-watch-seen.json")
TIMEOUT = 10
# The watch runs once a day; a list older than this means it stopped
STALE = 36 * 3600
# More than this at once is not read by anybody; the rest is counted
MOST = 60
KINDS = {
    "cve-approval": "Fix held back by the approval (renew pocketarch-freigabe)",
    "cve-ours": "Fix missing in our package",
    "cve-unassessed": "Vulnerability not assessed (pkgbuilds/pocketarch-security/assessments.json)",
    "kernel-unassessed": "Kernel vulnerability not assessed",
    "cve-glibc": "Fix missing in the phones' glibc (pkgbuilds/glibc stands in for ALARM's)",
    "cve-elsewhere": "Fixed upstream, not on the phones and unknown to Arch's tracker (check, assess)",
    "android-microg": "microG for Android is older (pkgbuilds/pocketarch-waydroid/google.json)",
    "android-webview": "WebView of the Android image is older (rebuild the image)",
    "android-patch": "Android image behind the security patch level (rebuild the image)",
    "approval": "Held back by the approval (tools/candidate.sh, tools/freigabe.py)",
    "alarm": "Fork behind ALARM",
    "upstream": "Upstream moved on",
}


def fetch(url):
    return outside.fetch_json(url, "pocketarch-project-check", TIMEOUT)


def read_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return set(data.get("seen", [])), data.get("summary_day")
    except (OSError, ValueError, AttributeError, TypeError):
        return set(), None


def write_state(path, seen, summary_day):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump({"seen": sorted(seen), "summary_day": summary_day}, f)
    os.replace(path + ".part", path)


def items_of(data):
    items = data.get("items") if isinstance(data, dict) else None
    return [i for i in (items if isinstance(items, list) else [])
            if isinstance(i, dict) and isinstance(i.get("id"), str)]


def print_items(items, most):
    print(f"  ({outside.NOTE})")
    left = len(items) - most
    items = items[:most]
    for kind, title in KINDS.items():
        group = [i for i in items if i.get("kind") == kind]
        if group:
            print(f"  {title}:")
            for item in group:
                print(f"    | {outside.clean(item.get('text'))}")
    for item in items:
        if not known(item):
            print(f"    | {outside.clean(item.get('text'))}")
    if left > 0:
        print(f"    and {left} more")


def known(item):
    return isinstance(item.get("kind"), str) and item["kind"] in KINDS


def summary(items):
    counts = {}
    for item in items:
        kind = item["kind"] if known(item) else "other"
        counts[kind] = counts.get(kind, 0) + 1
    return ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items()))


def main(argv=None, fetcher=None, now=None):
    parser = argparse.ArgumentParser(description="What the daily project watch found")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--url", default=URL)
    parser.add_argument("--state", default=STATE)
    args = parser.parse_args(argv)
    now = time.time() if now is None else now
    try:
        data = (fetcher or fetch)(args.url)
    except (OSError, ValueError) as e:
        print(f"project-check: the list of the project watch could not be read: {outside.clean(e)}")
        return 2
    items = items_of(data)
    checked = data.get("checked") if isinstance(data, dict) else None
    if not isinstance(checked, (int, float)) or now - checked > STALE:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(checked)) if isinstance(checked, (int, float)) else "never"
        print(f"project-check: the project watch has not run since {when} "
              "(pocketarch-project-watch.timer on the project server)")
    errors = data.get("errors") if isinstance(data, dict) else None
    for error in errors[:10] if isinstance(errors, list) else []:
        print(f"project-check: the watch could not check | {outside.clean(error)}")
    seen, summary_day = read_state(args.state)
    new = [i for i in items if i["id"] not in seen]
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    if args.all:
        print(f"project-check: {len(items)} open:")
        print_items(items, len(items))
    elif new:
        print(f"project-check: {len(new)} new from the daily project watch:")
        print_items(new, MOST)
    if items and (new or summary_day != today) and not args.all:
        print(f"project-check: open in all: {summary(items)} (tools/project-check.py --all)")
        summary_day = today
    elif not items and not args.quiet:
        print("project-check: nothing open")
    write_state(args.state, {i["id"] for i in items}, summary_day)
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
