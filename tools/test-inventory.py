#!/usr/bin/env python3
# Which parts of the repository have tests: own code per package and risk category (lines by
# language, patches), whether the package has a check() and how many tests under tests/ name it.
#
# Usage: tools/test-inventory.py [--markdown]
#
# A test file counts for a package when it names the package's directory (pkgbuilds/NAME or
# PKG / "NAME"); for tools/ when it names the tool file.

import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Risk categories: what goes wrong when the code is wrong
CATEGORIES = [
    ("boot", "Boot, encryption, kernel (phone does not start, data lost)", [
        "pocketarch-crypt", "pocketarch-crypt-ramdisk", "plinius-kernel", "ctwo-kernel",
        "plinius-kmod", "pocketarch-rollback", "pocketarch-bootcheck", "hybris-tls-relocate",
        "pocketarch-progress", "buffybox", "pocketarch-account", "pocketarch-home", "pocketarch-swap", "lxc-android-halium",
        "libhybris"]),
    ("security", "Access and security (lock screen, permissions, network filter)", [
        "pocketarch-pinguard", "pocketarch-pattern", "pocketarch-face", "biomd", "pocketarch-security",
        "pocketarch-dnsfilter", "pocketarch-apparmor", "pocketarch-ssh", "pocketarch-usb",
        "pocketarch-login-keyring", "pocketarch-netlog", "pocketarch-widevine", "pocketarch-udfps",
        "pocketarch-wayvnc", "pocketarch-fido-nfc", "glibc"]),
    ("release", "Updates and releases (what reaches the phone)", [
        "tools", "pocketarch-software", "pocketarch-freigabe", "pocketarch-keyring", "pocketarch-health"]),
    ("telephony", "Telephony, modem, emergency calls", [
        "ofono2mm", "ofono-binder-plugin", "ofono-binder-plugin-ext-mtk", "ofono-sailfish",
        "mmsd4ofono", "pocketarch-gnome-calls", "pocketarch-chatty", "pocketarch-satellite",
        "pocketarch-callfocus", "pocketarch-aml", "lpac", "libgbinder-radio", "furios-gps-contribute",
        "wifi-calling-bridge"]),
    ("hardware", "Hardware bridges and power", [
        "audio-hal-bridge", "camera-hal-bridge", "gnss-nmea-bridge", "sensor-proxy-bridge",
        "vibrator-ff-bridge", "pocketarch-energy", "plinius-sar", "mt6878-wlan-sar", "pocketarch-wake", "pocketarch-charge",
        "plinius-suspend", "pocketarch-mce", "pocketarch-torch", "pocketarch-backlight-wake",
        "hybris-gbm", "hybris-vulkan", "gl4es", "pocketarch-vkmark", "pocketarch-tflite", "mt6878-vdec", "sm8635-vidc", "plinius-device", "mt6878-device", "vienna-device", "ctwo-device", "pocketarch-base", "bluebinder",
        "pocketarch-pipewire-audio", "pocketarch-pipewire-pulse", "furios-audio-bt-reconnect", "pocketarch-bluez-obex",
        "pocketarch-wpa_supplicant", "nfcd", "libncicore", "pocketarch-dictate", "cups-plinius",
        "pocketarch-pdf-printer", "pocketarch-headset", "openscq30-cli", "pocketarch-geoclue",
        "pocketarch-sound-theme-freedesktop"]),
    ("ui", "User interface (shell, settings, apps)", [
        "pocketarch-gnome-control-center", "pocketarch-phosh", "pocketarch-phosh-tour", "pocketarch-phoc",
        "pocketarch-stevia", "pocketarch-snapshot", "pocketarch-gnome-clocks", "pocketarch-gnome-contacts", "pocketarch-libhandy", "pocketarch-gtk3", "pocketarch-gtk4", "pocketarch-mutter", "pocketarch-waybar", "pocketarch-desktop",
        "pocketarch-wlroots0.20", "pocketarch-xorg-xwayland",
        "pocketarch-remote", "pocketarch-cardshare", "pocketarch-screentime", "pocketarch-ambient",
        "pocketarch-assist",
        "pocketarch-apps", "pocketarch-nfc-lab", "pocketarch-benchmark", "pocketarch-gnome-usage", "pocketarch-gnome-online-accounts",
        "pocketarch-gnome-bluetooth", "pocketarch-xdg-desktop-portal-wlr", "pocketarch-xdg-desktop-portal", "pocketarch-xdg-desktop-portal-phosh", "mobile-config-firefox",
        "muga", "emilia", "schwupp", "yt-dlp"]),
]
CODE = {".c": "C", ".cc": "C", ".cpp": "C", ".h": "C", ".py": "Python", ".sh": "Shell",
        ".lua": "Lua", ".js": "JS", ".install": "Shell", ".hook": "Shell"}


def git_files():
    out = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], check=True,
                         capture_output=True).stdout.decode()
    # A file moved or deleted in the working tree stays in the index until the change is staged
    return [f for f in out.split("\0") if f and os.path.lexists(os.path.join(ROOT, f))]


def language(path):
    ext = os.path.splitext(path)[1]
    if os.path.basename(path).startswith("test-") or path.startswith("tests/"):
        return None
    if ext in CODE:
        if ext == ".hook":
            with open(os.path.join(ROOT, path), errors="replace") as f:
                if "[Trigger]" in f.read():
                    return None
        return CODE[ext]
    if ext:
        return None
    try:
        with open(os.path.join(ROOT, path), "rb") as f:
            first = f.readline(200).decode("utf-8", "replace")
    except OSError:
        return None
    if first.startswith("#!"):
        if "python" in first:
            return "Python"
        if re.search(r"\b(ba)?sh\b", first):
            return "Shell"
    return None


def lines(path):
    with open(os.path.join(ROOT, path), "rb") as f:
        return sum(1 for _ in f)


def count_tests(text):
    return len(re.findall(r"^\s*(?:async\s+)?def test_", text, re.M))


def main():
    files = git_files()
    pkgs = {}
    for f in files:
        parts = f.split("/")
        if parts[0] == "pkgbuilds" and len(parts) > 2:
            name = parts[1]
        elif parts[0] == "tools":
            name = "tools"
        else:
            continue
        p = pkgs.setdefault(name, {"loc": {}, "patches": 0, "check": False, "tests": 0,
                                   "own_tests": 0})
        if f.endswith(".patch"):
            p["patches"] += 1
            continue
        if parts[-1] == "PKGBUILD":
            with open(os.path.join(ROOT, f)) as fh:
                p["check"] = bool(re.search(r"^check\(\)", fh.read(), re.M))
            continue
        if os.path.basename(f).startswith("test-"):
            p["own_tests"] += 1
        lang = language(f)
        if lang:
            p["loc"][lang] = p["loc"].get(lang, 0) + lines(f)

    tests = {}
    for dirpath, _, names in os.walk(os.path.join(ROOT, "tests")):
        for n in names:
            if n.startswith("test_") and n.endswith(".py"):
                with open(os.path.join(dirpath, n)) as fh:
                    tests[os.path.join(dirpath, n)] = fh.read()
    for name, p in pkgs.items():
        if name == "tools":
            pat = re.compile(r"tools/|TOOLS\s*/")
        else:
            pat = re.compile(rf"pkgbuilds/{re.escape(name)}\b|PKG\s*/\s*[\"']{re.escape(name)}[\"']")
        for path, text in tests.items():
            if "/tests/lint/" in path:
                continue
            if pat.search(text):
                p["tests"] += count_tests(text)

    md = "--markdown" in sys.argv
    known = {n for _, _, names in CATEGORIES for n in names}
    cats = CATEGORIES + [("other", "Upstream builds without own code", sorted(set(pkgs) - known))]
    total = {"loc": 0, "tested_loc": 0, "pkgs": 0, "tested": 0}
    for key, title, names in cats:
        rows = [(n, pkgs[n]) for n in names if n in pkgs]
        if not rows:
            continue
        print(f"\n## {title} [{key}]\n" if md else f"\n== {title} [{key}]")
        if md:
            print("| Package | Own code (lines) | Patches | check() | Tests under tests/ |")
            print("|---|---|---|---|---|")
        loc_sum = tested_sum = 0
        for n, p in sorted(rows, key=lambda r: -sum(r[1]["loc"].values())):
            loc = sum(p["loc"].values())
            langs = ", ".join(f"{k} {v}" for k, v in sorted(p["loc"].items(), key=lambda x: -x[1]))
            has = p["tests"] > 0 or p["check"]
            loc_sum += loc
            tested_sum += loc if has else 0
            total["pkgs"] += 1 if loc or p["patches"] else 0
            total["tested"] += 1 if has and (loc or p["patches"]) else 0
            if md:
                print(f"| {n} | {loc} ({langs or '–'}) | {p['patches']} | "
                      f"{'yes' if p['check'] else '–'} | {p['tests'] or '–'} |")
            else:
                print(f"  {n:34} {loc:6} lines  {p['patches']:3} patches  "
                      f"check={'yes' if p['check'] else 'no ':3}  tests={p['tests']:4}  {langs}")
        total["loc"] += loc_sum
        total["tested_loc"] += tested_sum
        share = 100 * tested_sum / loc_sum if loc_sum else 0
        print(f"\n{share:.0f} % of {loc_sum} lines in packages with tests" if md else
              f"  -> {share:.0f} % of {loc_sum} lines in packages with tests")
    share = 100 * total["tested_loc"] / total["loc"] if total["loc"] else 0
    print(f"\nTotal: {total['tested']}/{total['pkgs']} packages with own code or patches have "
          f"tests; {share:.0f} % of {total['loc']} own lines are in packages with tests; "
          f"{sum(count_tests(t) for t in tests.values())} test functions under tests/")


if __name__ == "__main__":
    main()
