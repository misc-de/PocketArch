"""What the Arch security tracker does not say, for the project watch (tools/project-watch.py):
fixes other sources know of, and what Android on the phones is behind.

  cve-elsewhere   Debian's security tracker: Debian's development branch has a fix in an upstream
                  version newer than the phone's. Only that much is certain enough to report: an
                  open issue says nothing about us, and a fix Debian patched into our version
                  cannot be told from the version number.
  cve-glibc       glibc's own advisories: the fix is on the release branch of the phone's version,
                  after its commit ("2.43+r22" is the 22nd after the release), or on none of it.
  android-microg  microG's repository has newer apps than google.json of the tree.
  android-webview LineageOS has merged, or has in review, a newer Chromium WebView than the one in
                  the channel's Android image. Its apps show web pages with it.
  android-patch   LineageOS is at a newer security patch level than the channel's Android image.

Each function takes the data of its source and returns items as project-watch.py's; none runs
anything of what it reads. A source of an unexpected form is a ValueError, KeyError or TypeError.
"""
import calendar
import json
import os
import re
import time

DEBIAN = "https://security-tracker.debian.org/tracker/data/json"
DEBIAN_LIMIT = 256 * 1024 * 1024
ADVISORIES = "https://forge.sourceware.org/api/v1/repos/glibc/glibc-mirror/contents/advisories?ref=master"
ADVISORY = "https://forge.sourceware.org/glibc/glibc-mirror/raw/branch/master/advisories/{name}"
MICROG = "https://microg.org/fdroid/repo/index-v1.json"
WEBVIEW = ("https://review.lineageos.org/changes/?q=project:LineageOS/"
           "android_external_chromium-webview_prebuilt_arm64+branch:main&n=50")
PATCH_LEVEL = ("https://raw.githubusercontent.com/LineageOS/android_vendor_lineage/lineage-{version}/release/"
               "flag_values/bp4a/RELEASE_PLATFORM_SECURITY_PATCH.textproto")

# Debian's name of a source package where ALARM's pkgbase is another one (see debian_name)
DEBIAN_NAMES = {
    "apache": "apache2", "cracklib": "cracklib2", "fmt": "fmtlib", "freetype2": "freetype",
    "gdk-pixbuf2": "gdk-pixbuf", "glib2": "glib2.0", "gnupg": "gnupg2", "gnutls": "gnutls28",
    "gtk3": "gtk+3.0", "libcups": "cups", "libgcrypt": "libgcrypt20", "libical": "libical3",
    "libjxl": "jpeg-xl", "libnl": "libnl3", "libpng": "libpng1.6", "libsoup": "libsoup2.4", "libxfont2": "libxfont", "libtiff": "tiff", "libusb": "libusb-1.0", "networkmanager": "network-manager",
    "networkmanager-openvpn": "network-manager-openvpn", "pango": "pango1.0", "pcsclite": "pcsc-lite",
    "polkit": "policykit-1", "procps-ng": "procps", "sqlite": "sqlite3", "webkit2gtk-4.1": "webkit2gtk",
    "webkitgtk-6.0": "webkit2gtk", "wpa_supplicant": "wpa", "xorg-xwayland": "xwayland", "xz": "xz-utils",
    "zstd": "libzstd",
}
CVE = re.compile(r"CVE-\d{4}-\d+")


def upstream_version(version):
    """The upstream part of a Debian or Arch version: without epoch, revision and Debian's marks of
    repacked sources ("1:2.42+dfsg-3" -> "2.42"); None when it does not start with a digit."""
    version = version.split(":", 1)[-1]
    version = version.rsplit("-", 1)[0]
    version = version.rsplit("+really", 1)[-1]
    version = re.split(r"[+~.](?:dfsg|ds|repack)", version, maxsplit=1)[0]
    # Debian's "~" is before the release (8.24.0~rc1); pacman has "8.24.0rc1" there, and "~" after it
    version = re.sub(r"~(?=[a-z])", "", version)
    return version if version[:1].isdigit() else None


def debian_packages(data, wanted):
    """(name, {cve: entry}) of the wanted source packages. The document is 100 MB: each package is
    read on its own and dropped again (as a whole it would take a gigabyte). Latin-1 keeps one
    byte per character; of the texts only names and versions are used, which are ASCII."""
    text = data.decode("latin-1")
    decoder = json.JSONDecoder()
    space = re.compile(r"[ \t\r\n]*")
    at = space.match(text).end()
    if text[at:at + 1] != "{":
        raise ValueError("no JSON object")
    at = space.match(text, at + 1).end()
    while text[at:at + 1] != "}":
        name, at = decoder.raw_decode(text, at)
        at = space.match(text, at).end()
        if not isinstance(name, str) or text[at:at + 1] != ":":
            raise ValueError("no package name")
        entries, at = decoder.raw_decode(text, space.match(text, at + 1).end())
        if name in wanted:
            yield name, entries
        at = space.match(text, at).end()
        if text[at:at + 1] == ",":
            at = space.match(text, at + 1).end()
        elif text[at:at + 1] != "}":
            raise ValueError("no end of a package")


def debian_name(base, version):
    """Debian's source package for a pkgbase of ALARM."""
    if base in DEBIAN_NAMES:
        return DEBIAN_NAMES[base]
    if base == "python":  # one source package per series: python3.14
        return "python" + ".".join(version.split(":")[-1].split("-")[0].split(".")[:2])
    if base == "gstreamer" or base.startswith("gst-plugins-"):
        return base + "1.0"
    return base.removeprefix("python-")


def upstream_packages(names, ours, mirror, provides):
    """[(package, pkgbase of the upstream project, version)] of the packages a phone has. Of ours
    only those that follow an upstream project under its name or as pocketarch-<name>, at the
    version they provide: another program's version (pocketarch-apparmor) says nothing."""
    found = {}
    for name, version in names.items():
        if name not in ours:
            fields = mirror.get(name, {})
            base = fields.get("BASE", [name])[0]
            found.setdefault(base, (base, base, version))
            continue
        base = ours[name].get("BASE", [name])[0]
        upstream = name.removeprefix("pocketarch-")
        if upstream == name:
            found.setdefault(base, (base, base, version))
        elif provides.get(upstream, ("",))[0] == name:
            found[upstream] = (name, mirror.get(upstream, {}).get("BASE", [upstream])[0], provides[upstream][1])
    return sorted(set(found.values()))


def debian_items(data, packages, ours, elsewhere, assessments, vercmp):
    """(items, number of known ones) for the fixes of Debian's development branch a phone does not
    have. packages: upstream_packages(); ours: names of our packages; elsewhere: CVEs the Arch
    tracker already covers. A fix in a snapshot after our own version ("2.12.2+git20261219") is
    left out for a package of ours: those pin commits after the release too, which their version
    does not say."""
    wanted = {}
    for package, base, version in packages:
        mine = upstream_version(version)
        if mine:
            wanted.setdefault(debian_name(base, version), []).append((package, version, mine))
    items, known, compared = {}, 0, {}
    for source, entries in debian_packages(data, wanted):
        for cve, entry in entries.items():
            sid = entry["releases"].get("sid", {})
            if (not CVE.fullmatch(cve) or cve in elsewhere or sid.get("status") != "resolved"
                    or sid.get("urgency") == "unimportant"):
                continue
            fixed = upstream_version(sid.get("fixed_version", "0"))
            if not fixed or fixed == "0":  # "0": never affected
                continue
            release = re.split(r"[+~.]git", fixed, maxsplit=1)[0]
            for package, version, mine in wanted[source]:
                pair = (mine, release if package in ours else fixed)
                if pair not in compared:
                    compared[pair] = vercmp(*pair) < 0
                if not compared[pair]:
                    continue
                if cve in assessments:
                    known += 1
                    continue
                items.setdefault((package, version, fixed), []).append(cve)
    return [{"id": f"cve-elsewhere:{package}:{fixed}", "kind": "cve-elsewhere",
             "text": f"{package} {version}: {', '.join(sorted(cves))}: fixed in {fixed} (Debian's tracker)"}
            for (package, version, fixed), cves in sorted(items.items())], known


def advisories(read, cache):
    """{name: text} of glibc's advisories. Each is fetched once per state of it (its git blob)."""
    os.makedirs(cache, exist_ok=True)
    found = {}
    for entry in json.loads(read(ADVISORIES)):
        name, blob = entry["name"], entry["sha"]
        if not re.fullmatch(r"GLIBC-SA-\d{4}-\d{4}", name) or not re.fullmatch(r"[0-9a-f]{40,64}", blob):
            continue
        path = os.path.join(cache, blob)
        try:
            with open(path, "rb") as f:
                text = f.read()
        except OSError:
            text = read(ADVISORY.format(name=name))
            with open(path + ".part", "wb") as f:
                f.write(text)
            os.replace(path + ".part", path)
        found[name] = text.decode("utf-8", "replace")
    if not found:
        raise ValueError("no glibc advisories")
    return found


def advisory_items(texts, version, assessments):
    """(items, number of known ones, CVEs covered) for a glibc of the given version. The fixes on
    the version's release branch are one item (one new commit has them all), named after the last
    commit that is needed: another advisory makes it a new one."""
    m = re.match(r"(?:\d+:)?(\d+)\.(\d+)(?:\+r(\d+)\b)?", version)
    if not m:
        raise ValueError(f"glibc version {version}")
    series, commit = (int(m[1]), int(m[2])), int(m[3] or 0)

    def commits(text, field):
        return [((int(a), int(b)), int(n or 0)) for a, b, n in
                re.findall(rf"^{field}: [0-9a-f]+ \((\d+)\.(\d+)(?:-(\d+))?\)", text, re.M)]

    items, known, covered, branch, needed = [], 0, set(), [], 0
    for name, text in sorted(texts.items()):
        cves = re.findall(r"^CVE-Id: (CVE-\d{4}-\d+)", text, re.M)
        fixes, broken = commits(text, "Fix-Commit"), commits(text, "Vulnerable-Commit")
        rejected = text.startswith("REJECTED")
        if not fixes and not rejected:
            continue  # says nothing about versions: Debian's tracker may
        covered.update(cves)
        if rejected:
            continue
        if broken and min(broken)[0] > series:
            continue  # came with a later release
        here = [n for s, n in fixes if s == series]
        # Without a commit on our branch the release with the fix decides ("(2.42)": it has it)
        fixed = commit >= max(here) if here else min(s for s, _n in fixes) <= series
        if fixed:
            continue
        if cves and all(c in assessments for c in cves):
            known += len(cves)
        elif here:
            branch += cves or [name]
            needed = max(needed, *here)
        else:
            items.append({"id": f"cve-glibc:{name}", "kind": "cve-glibc",
                          "text": f"glibc {version}: {', '.join(cves) or name}: not fixed on the branch of "
                                  f"{series[0]}.{series[1]} ({name})"})
    if branch:
        items.insert(0, {"id": f"cve-glibc:{series[0]}.{series[1]}-{needed}", "kind": "cve-glibc",
                         "text": f"glibc {version}: {', '.join(branch)}: fixed on release/{series[0]}.{series[1]}/master, "
                                 f"commit {needed} after the release has them all"})
    return items, known, covered


def microg_items(index, variants):
    """The apps of google.json's microG that microG's repository has newer."""
    behind, codes = [], []
    microg = next(v for v in variants["variants"] if v["id"] == "microg")
    for entry in microg["files"]:
        m = re.search(r"/([A-Za-z0-9_.]+)-(\d+)\.apk$", entry.get("url", ""))
        if not m:
            continue
        newest = max(index["packages"][m[1]], key=lambda v: v["versionCode"])
        if newest["versionCode"] > int(m[2]):
            behind.append(f"{m[1]} {newest['versionName']}")
            codes.append(str(newest["versionCode"]))
    if not behind:
        return []
    return [{"id": f"android-microg:{'-'.join(codes)}", "kind": "android-microg",
             "text": f"microG: {', '.join(behind)}; google.json has {microg['version']}"}]


def android_images(manifest):
    """The images an android.json of a channel describes: its own and those for phones without
    32-bit programs (arm64_only), each with version, built, lineage and security_patch."""
    return [m for m in [manifest, *manifest.values()]
            if isinstance(m, dict) and {"version", "built", "security_patch", "lineage"} <= set(m)]


def webview_items(changes, images):
    """One item when LineageOS has a newer WebView than an image: the image has the newest that was
    merged before it was built. changes: Gerrit's answer, with its guard line in front."""
    merged, review = [], []
    for change in json.loads(changes.removeprefix(b")]}'")):
        m = re.fullmatch(r"Update Chromium Webview \S+ to (\d+(?:\.\d+)+)", change["subject"])
        if not m:
            continue
        version = tuple(int(n) for n in m[1].split("."))
        if change["status"] == "MERGED":
            when = calendar.timegm(time.strptime(change["submitted"].split(".")[0], "%Y-%m-%d %H:%M:%S"))
            merged.append((version, when))
        elif change["status"] == "NEW":
            review.append(version)
    behind = []
    newest, state = max([(v, 1) for v, _when in merged] + [(v, 0) for v in review])
    for image in images:
        inside = max(v for v, when in merged if when < image["built"])
        if inside < newest:
            behind.append(f"{image['version']} has {'.'.join(map(str, inside))}")
    if not behind:
        return []
    text = ".".join(map(str, newest))
    state = "merged" if state else "in review"
    return [{"id": f"android-webview:{text}:{state}", "kind": "android-webview",
             "text": f"WebView {text} ({state} at LineageOS); the Android image {', '.join(behind)}"}]


def patch_items(flag, images):
    """One item when LineageOS is at a newer security patch level than an image."""
    level = re.search(r'string_value:\s*"(\d{4}-\d\d-\d\d)"', flag.decode("utf-8", "replace"))[1]
    behind = [f"{i['version']} has {i['security_patch']}" for i in images if i["security_patch"] < level]
    if not behind:
        return []
    return [{"id": f"android-patch:{level}", "kind": "android-patch",
             "text": f"Security patch level {level} at LineageOS; the Android image {', '.join(behind)}"}]
