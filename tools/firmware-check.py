#!/usr/bin/python3 -I
"""Reports the phone's firmware builds on Volla's servers that nobody has examined yet.

The project server lists them twice a day (tools/firmware-watch/plinius-firmware-watch); this
compares that list with tools/firmware-watch/examined. A new build may carry fixes of the
manufacturer's drivers (the Mali GPU driver, the modem): it is worth comparing with what the
phone has (and, for Ubuntu Touch, with devices/ansuz/ut-build.sha256), and then adding to examined.

Usage: tools/firmware-check.py [--quiet] [--url URL] [--examined FILE]
  --quiet  print nothing when there is nothing new and no error (for a session start hook)
Exit status: 0 nothing new, 1 new builds, 2 the list could not be read.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import outside  # noqa: E402  (what comes from a server: limited, cleaned, marked)

URL = "https://repo.pocketarch.eu/security/firmware/ansuz.json"
EXAMINED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "firmware-watch", "examined")
TIMEOUT = 10
MOST = 40
SOURCE_NAMES = {"volla-os": "Volla OS", "ubports": "Ubuntu Touch"}


def fetch(url):
    return outside.fetch_json(url, "plinius-firmware-check", TIMEOUT)


def read_examined(path):
    """{(source, id)} of the examined file; comments and empty lines left out."""
    examined = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            parts = line.split("#", 1)[0].split()
            if len(parts) == 2:
                examined.add(tuple(parts))
    return examined


def new_builds(data, examined):
    """[(source, build)] of the list that are not examined, and the errors the server named."""
    found, errors = [], []
    sources = data.get("sources") if isinstance(data, dict) else None
    for key, source in (sources if isinstance(sources, dict) else {}).items():
        if not isinstance(source, dict):
            continue
        if source.get("error"):
            errors.append(f"{key}: {source['error']}")
        builds = source.get("builds")
        for build in builds if isinstance(builds, list) else []:
            if isinstance(build, dict) and (key, build.get("id")) not in examined:
                found.append((key, build))
    return found, errors


def describe(key, build):
    size = build.get("size")
    text = f"{SOURCE_NAMES.get(key, key)} {build.get('id')} (published {build.get('published')}"
    if isinstance(size, (int, float)) and size:
        text += f", {size / 1e9:.1f} GB"
    return text + f"): {build.get('url')}"


def main(argv=None, fetcher=None):
    parser = argparse.ArgumentParser(description="New firmware builds on Volla's servers")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--url", default=URL)
    parser.add_argument("--examined", default=EXAMINED)
    args = parser.parse_args(argv)
    try:
        data = (fetcher or fetch)(args.url)
    except (OSError, ValueError) as e:
        print(f"firmware-check: the list of firmware builds could not be read: {outside.clean(e)}")
        return 2
    found, errors = new_builds(data, read_examined(args.examined))
    for error in errors:
        print(f"firmware-check: the server could not read | {outside.clean(error)}")
    if found:
        print("firmware-check: new firmware builds for the phone, not examined yet "
              "(compare them with the phone's, then add them to tools/firmware-watch/examined):")
        print(f"  ({outside.NOTE})")
        for key, build in found[:MOST]:
            print(f"  | {outside.clean(describe(key, build))}")
        if len(found) > MOST:
            print(f"  and {len(found) - MOST} more")
        return 1
    if not args.quiet and not errors:
        print("firmware-check: no new firmware builds")
    return 0


if __name__ == "__main__":
    sys.exit(main())
