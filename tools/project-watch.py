#!/usr/bin/env python3
"""What the project has to do for a channel's phones, checked once a day (doc/packaging.md,
"The project watch"). The phones say nothing about it themselves.

Three questions, one list:
  1. Updates (tools/status.py): newer releases of what our packages build from, forks behind
     ALARM, and the packages the channel's approval (pocketarch-freigabe) holds back. Phones
     hold back every -Syu while one waits, security updates included.
  2. Vulnerabilities: the Arch security tracker and the kernel lists matched as a phone matches
     them (plinius-cve-update), against the packages a phone of the channel has instead of
     installed ones: our packages at the channel's versions, ALARM packages at the version a
     phone can get (the mirror's, or the approval's limit when the mirror is past it), from the
     image selection of every phone (devices/<codename>/packages), all our packages and
     everything they depend on. The kernel lists are those of every phone's kernel (the
     <name>-kernel package of its list, release "<version>-<name><pkgrel>").
     Each issue is sorted by what it asks of us:
       cve-approval        the fixed version is on the mirrors, the approval holds it back
       cve-ours            our package (or the upstream version our fork provides) is older
                           than the fix
       cve-unassessed      no fix reaches the phone and nobody has assessed the issue
       kernel-unassessed   a listed kernel CVE (score 7 and up) without an assessment; one item
                           per CVE, naming every kernel that lists it
     Issues assessed as affected or mitigated are known: only counted.

  3. What that tracker does not know (tools/watch_sources.py): fixes in Debian's tracker and
     glibc's advisories, and what Android on the phones is behind (microG, WebView, security patch
     level). A source that cannot be had is an error in the list, no more.

Result (OUTPUT, written atomically; "-" prints it):
  {"version": 1, "checked": UNIX_TIME, "channel": ..., "errors": [TEXT, ...],
   "counts": {kind: number, ..., "known": number},
   "items": [{"id", "kind", "text", "first_seen": UNIX_TIME}, ...]}
"first_seen" comes from the previous result in OUTPUT, by "id": the id leaves out what changes
without news (commit ids of a branch that moved on, the build numbers of a project that tags
every build), so an item stays the same item.
tools/project-check.py reports the items not seen before.

On the project server this is a copy installed with the files it imports (tools/publish-project-watch.sh),
and --tree names a clone of the repository as it is on GitHub: read as data, nothing in it is run
(its PKGBUILDs by tools/pkgbuild_data.py).

Usage: tools/project-watch.py [--tree DIR] [--cache DIR] [--channel beta] [--channel-db PATH] [--tracker PATH|URL]
           [--assessments PATH|URL] [--kernel PATH|URL with {release}] [--android PATH|URL]
           [--no-upstream] [--no-sources] OUTPUT
Without the options, everything comes from the channel on repo.pocketarch.eu, for the tree this
script is in; --cache is where the mirrors' databases go (build/cache there).
"""
import argparse
import importlib.machinery
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import freigabe  # noqa: E402  (mirror databases, ARCH, paths)
import pkgbuild_data  # noqa: E402  (PKGBUILDs read without running them)
import status  # noqa: E402  (upstream and fork checks)
import watch_sources  # noqa: E402  (Debian's tracker, glibc's advisories, Android)

SERVER = "https://repo.pocketarch.eu"
CHANNEL_DB = SERVER + "/{channel}/{arch}/pocketarch.db"
TRACKER = SERVER + "/security/arch/issues.json"
ASSESSMENTS = SERVER + "/security/assessments.json"
KERNEL = SERVER + "/security/kernel/{release}.json"
ANDROID = SERVER + "/{channel}/{arch}/android.json"
# The program of the phones, next to this script where it is installed; never from --tree
CVE_UPDATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plinius-cve-update")
if not os.path.exists(CVE_UPDATE):
    CVE_UPDATE = os.path.join(freigabe.ROOT, "pkgbuilds", "pocketarch-security", "plinius-cve-update")
KERNEL_SUFFIX = "-kernel"
TIMEOUT = 120
LIMIT = 64 * 1024 * 1024
# Commit ids in status.py's lines ("HEAD 1a2b3c4d5e past pin ..."): they change as a branch
# moves, the item does not
COMMIT = re.compile(r"\b[0-9a-f]{10}\b")
# Build numbers of a project that tags every build ("llama.cpp: build b13710 past b13023"):
# several new ones a day, the item stays the same
BUILD = re.compile(r"\bbuild \S+ past \S+")


def use_tree(root):
    """The repository to look at: where its files are read from."""
    global PACKAGED_ASSESSMENTS, MKIMAGE, DEVICES, RECOMMENDED, GOOGLE
    PACKAGED_ASSESSMENTS = os.path.join(root, "pkgbuilds", "pocketarch-security", "assessments.json")
    MKIMAGE = os.path.join(root, "image", "mkimage.sh")
    DEVICES = os.path.join(root, "devices")
    RECOMMENDED = os.path.join(root, "pkgbuilds", "pocketarch-apps", "recommended.list")
    GOOGLE = os.path.join(root, "pkgbuilds", "pocketarch-waydroid", "google.json")
    status.PKGBUILDS = os.path.join(root, "pkgbuilds")


use_tree(freigabe.ROOT)


def update_id(kind, line):
    """The id of an item from one of status.py's lines: without commit ids and build numbers."""
    return f"{kind}:{BUILD.sub('build * past *', COMMIT.sub('*', line))}"


def cve_update():
    """plinius-cve-update as a module: the phone's own matching."""
    loader = importlib.machinery.SourceFileLoader("plinius_cve_update", CVE_UPDATE)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def read(source, limit=LIMIT):
    """Bytes of a file or URL."""
    if re.match(r"https?://", source):
        request = urllib.request.Request(source, headers={"User-Agent": freigabe.USER_AGENT})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            data = answer.read(limit + 1)
    else:
        with open(source, "rb") as f:
            data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{source}: larger than {limit} bytes")
    return data


def read_json(source):
    return json.loads(read(source).decode("utf-8"))


def channel_packages(db_bytes):
    """name -> desc fields of every package in a channel database (debug packages left out)."""
    with tempfile.NamedTemporaryFile(suffix=".db") as f:
        f.write(db_bytes)
        f.flush()
        return {fields["NAME"][0]: fields for _entry, fields in freigabe.db_entries(f.name, "desc")
                if fields.get("NAME") and fields.get("VERSION") and not fields["NAME"][0].endswith("-debug")}


def mirror_packages():
    """name -> desc fields of the mirrors' packages, first repository first (core before extra)."""
    result = {}
    for repo in freigabe.REPOS:
        for _entry, fields in freigabe.db_entries(freigabe.fetch(repo, "db", 0), "desc"):
            if fields.get("NAME") and fields.get("VERSION"):
                result.setdefault(fields["NAME"][0], fields)
    return result


def approval_limits(ours):
    """{name: version} the channel's approval allows at most (its "name>version" conflicts)."""
    approval = ours.get("pocketarch-freigabe", {})
    return dict(m.groups() for m in (re.fullmatch(r"([^<>=]+)>([^<>=]+)", c)
                                     for c in approval.get("CONFLICTS", [])) if m)


def phone_version(name, mirror, limits, vercmp):
    """The version of an ALARM package a phone of the channel can have."""
    version = mirror[name]["VERSION"][0]
    limit = limits.get(name)
    return limit if limit and vercmp(version, limit) > 0 else version


def device_lists():
    """The package lists of the phones (devices/<codename>/packages), by codename."""
    try:
        codenames = sorted(os.listdir(DEVICES))
    except OSError:
        return []
    return [path for path in (os.path.join(DEVICES, c, "packages") for c in codenames)
            if os.path.isfile(path)]


def list_names(path):
    """The package names of a list (one per line, "#" starts a comment); none without the file."""
    try:
        with open(path, encoding="utf-8") as f:
            return [line.split("#", 1)[0].split()[0] for line in f if line.split("#", 1)[0].split()]
    except OSError:
        return []


def image_selection():
    """The packages an image installs: image/mkimage.sh's list, every phone's, the recommended."""
    names = []
    with open(MKIMAGE, encoding="utf-8") as f:
        text = f.read()
    block = re.search(r"^packages=\((.*?)\)$", text, re.S | re.M)
    names += block.group(1).split() if block else []
    for path in device_lists() + [RECOMMENDED]:
        names += list_names(path)
    return names


def kernel_packages():
    """The kernels of the phones: the <name>-kernel packages of their lists, in codename order."""
    names = []
    for path in device_lists():
        names += [n for n in list_names(path) if n.endswith(KERNEL_SUFFIX) and n not in names]
    return names


def dependency_name(dep):
    """"glibc>=2.40" -> "glibc"; "libfoo.so=1-64" -> "libfoo.so"."""
    return re.split(r"[<>=]", dep, maxsplit=1)[0]


def resolve(start, ours, mirror):
    """Every package a phone with start installed has: name -> "ours" or "alarm". Our repository
    comes first, like [pocketarch] in the phone's pacman.conf; a name nobody has is left out."""
    provided = {}
    for origin, packages in (("ours", ours), ("alarm", mirror)):
        for name, fields in packages.items():
            for p in fields.get("PROVIDES", []):
                provided.setdefault(dependency_name(p), (origin, name))
    found, todo = {}, list(start)
    while todo:
        want = dependency_name(todo.pop())
        if want in ours:
            hit = ("ours", want)
        elif want in mirror:
            hit = ("alarm", want)
        else:
            hit = provided.get(want)
        if not hit or hit[1] in found:
            continue
        origin, name = hit
        found[name] = origin
        todo += (ours if origin == "ours" else mirror)[name].get("DEPENDS", [])
    return found


def phone_state(selection, ours, mirror, limits, vercmp):
    """(versions, provides) as plinius-cve-update's installed_packages gives them on a phone."""
    versions, provides = {}, {}
    for name, origin in resolve(selection, ours, mirror).items():
        fields = (ours if origin == "ours" else mirror)[name]
        version = fields["VERSION"][0] if origin == "ours" else phone_version(name, mirror, limits, vercmp)
        versions[name] = version
        for p in fields.get("PROVIDES", []) + fields.get("REPLACES", []):
            base, _, pver = p.partition("=")
            provides.setdefault(base, (name, pver or version))
    return versions, provides


def kernel_release(ours, package):
    """The release of a kernel package in the channel ("6.1.195-plinius1" for plinius-kernel
    6.1.195-1: its LOCALVERSION is the package's name without "-kernel" and the pkgrel), None
    without it."""
    fields = ours.get(package)
    if not fields:
        return None
    version = fields["VERSION"][0].split(":")[-1]
    pkgver, _, pkgrel = version.rpartition("-")
    return f"{pkgver}-{package[:-len(KERNEL_SUFFIX)]}{pkgrel}"


def cve_items(issues, ours, mirror, vercmp):
    """Items for the issues plinius-cve-update's match found, one per group and package; and the
    number of known ones (assessed as affected or mitigated)."""
    items, known = {}, 0
    for issue in issues:
        package, fixed, group = issue["package"], issue["fixed"], issue["group"]
        if package in ours:
            kind = "cve-ours" if fixed else None
        elif fixed and package in mirror and vercmp(mirror[package]["VERSION"][0], fixed) >= 0:
            kind = "cve-approval"
        else:
            kind = None
        if kind is None:
            if issue["assessment"]:
                known += 1
                continue
            kind = "cve-unassessed"
        key = f"{kind}:{group}:{package}"
        item = items.setdefault(key, {"id": key, "kind": kind, "cves": [], "package": package,
                                      "installed": issue["installed"], "fixed": fixed,
                                      "group": group, "severity": issue["severity"],
                                      "type": issue["type"]})
        item["cves"].append(issue["cve"])
    result = []
    for item in items.values():
        cves = ", ".join(sorted(set(item.pop("cves"))))
        what = {"cve-approval": f"fixed in {item['fixed']} on the mirrors, held back by the approval",
                "cve-ours": f"fixed in {item['fixed']}, our package is older",
                "cve-unassessed": (f"fixed in {item['fixed']}, not on the mirrors yet; " if item["fixed"]
                                   else "no fix; ") + "not assessed"}[item["kind"]]
        item["text"] = (f"{item['package']} {item['installed']}: {item['group']} ({cves}), "
                        f"{item['severity']} {item['type']}: {what}")
        result.append(item)
    return result, known


def kernel_items(kernels):
    """Items for the listed kernel CVEs nobody has assessed, from [(package, listed), ...]: one
    per CVE, naming every kernel that lists it (an assessment covers all of them); and the
    number of assessed ones."""
    items, known = {}, 0
    for package, listed in kernels:
        for k in listed:
            if k.get("assessment"):
                known += 1
                continue
            item = items.setdefault(k["cve"], {
                "id": f"kernel-unassessed:{k['cve']}", "kind": "kernel-unassessed", "kernels": [],
                "detail": f"{k['cve']} ({k['score']}, {k['type']}): {k.get('title') or ''}; "
                          f"fixed in {k['fixed'] or 'no release'}; not assessed"})
            item["kernels"].append(f"{package} {k['installed']}")
    result = []
    for item in items.values():
        item["text"] = f"{', '.join(item.pop('kernels'))}: {item.pop('detail')}"
        result.append(item)
    return result, known


def update_items(ours, mirror, limits, upstream, vercmp, errors):
    """Items for status.py's upstream and fork lines and for what the approval holds back; a
    PKGBUILD that cannot be read goes to errors."""
    items = []
    if upstream:
        pkgs = sorted(d for d in os.listdir(status.PKGBUILDS)
                      if os.path.isfile(os.path.join(status.PKGBUILDS, d, "PKGBUILD")))
        infos = {}
        for p in pkgs:
            try:
                infos[p] = pkgbuild_data.srcinfo(os.path.join(status.PKGBUILDS, p, "PKGBUILD"), freigabe.ARCH)
            except (OSError, ValueError) as e:
                errors.append(f"pkgbuilds/{p}: {e}")
        # (a package built on another one's upstream needs that one's version as well)
        pkgs = [p for p in infos if status.SAME_UPSTREAM.get(p, p) in infos]
        mirror_versions = {name: f["VERSION"][0] for name, f in mirror.items()}
        lines = [("upstream", line) for p in pkgs for line in status.check_upstream(p, infos[p], infos)]
        lines += [("alarm", line) for p in pkgs for line in status.check_alarm(p, infos[p], mirror_versions)]
        items += [{"id": update_id(kind, line), "kind": kind, "text": line} for kind, line in lines]
    for name, limit in sorted(limits.items()):
        # A package of ours under ALARM's name (a stand-in) comes from us: ALARM's holds nothing up
        if name in mirror and name not in ours and vercmp(mirror[name]["VERSION"][0], limit) > 0:
            items.append({"id": f"approval:{name}:{mirror[name]['VERSION'][0]}", "kind": "approval",
                          "text": f"{name}: approved {limit}, mirror {mirror[name]['VERSION'][0]}"})
    return items


def source_items(args, ours, mirror, state, assessments, tracked, vercmp, errors):
    """(items, number of known ones) of watch_sources, each source on its own: one that is down or
    has changed its form costs only what it would have said. tracked: the CVEs of the Arch tracker."""
    versions, provides = state
    items, known = [], 0
    broken = (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration)

    def attempt(what, get):
        try:
            return get()
        except broken as e:
            errors.append(f"{what}: {e.__class__.__name__}: {e}")
            return None

    covered = set(tracked)
    if "glibc" in versions:
        found = attempt("glibc advisories", lambda: watch_sources.advisory_items(
            watch_sources.advisories(read, os.path.join(freigabe.CACHE, "glibc-advisories")),
            versions["glibc"], assessments))
        if found:
            items += found[0]
            known += found[1]
            covered |= found[2]
    packages = watch_sources.upstream_packages(versions, ours, mirror, provides)
    found = attempt("Debian's tracker", lambda: watch_sources.debian_items(
        read(watch_sources.DEBIAN, watch_sources.DEBIAN_LIMIT), packages, ours, covered, assessments, vercmp))
    if found:
        items += found[0]
        known += found[1]
    items += attempt("microG", lambda: watch_sources.microg_items(
        read_json(watch_sources.MICROG), read_json(GOOGLE))) or []
    images = attempt("Android image", lambda: watch_sources.android_images(
        read_json(args.android or ANDROID.format(channel=args.channel, arch=freigabe.ARCH))))
    if images:
        items += attempt("WebView", lambda: watch_sources.webview_items(read(watch_sources.WEBVIEW), images)) or []
        items += attempt("Android's patch level", lambda: watch_sources.patch_items(
            read(watch_sources.PATCH_LEVEL.format(version=images[0]["lineage"])), images)) or []
    return items, known


def watch(args, previous):
    """The result (see the module's description)."""
    errors, items, known = [], [], 0
    cve = cve_update()
    vercmp = cve.vercmp
    ours = channel_packages(read(args.channel_db or CHANNEL_DB.format(channel=args.channel, arch=freigabe.ARCH)))
    mirror = mirror_packages()
    limits = approval_limits(ours)
    items += update_items(ours, mirror, limits, args.upstream, vercmp, errors)

    try:
        packaged = json.load(open(PACKAGED_ASSESSMENTS, encoding="utf-8"))
    except (OSError, ValueError) as e:
        packaged = None
        errors.append(f"assessments in the tree: {e}")
    try:
        central = read_json(args.assessments)
    except (OSError, ValueError) as e:
        central = None
        errors.append(f"assessments {args.assessments}: {e}")
    assessments, extra = cve.merge_assessments(packaged, central)
    # Every package of ours counts as installed, as in tools/candidate.sh: better an issue too
    # many than one missed
    versions, provides = phone_state(image_selection() + sorted(ours), ours, mirror, limits, vercmp)
    tracked = set()
    try:
        tracker = read_json(args.tracker)
        found, n = cve_items(cve.match(tracker, versions, provides, assessments), ours, mirror, vercmp)
        items += found
        known += n
        tracked = {c for group in tracker for c in group.get("issues", [])}
    except (OSError, ValueError, TypeError) as e:
        errors.append(f"tracker {args.tracker}: {e}")
    kernels = []
    for package in kernel_packages():
        release = kernel_release(ours, package)
        if release is None:
            errors.append(f"no {package} in the channel")
            continue
        source = args.kernel.format(release=release)
        try:
            listed, _summary = cve.kernel_issues(read_json(source), release.split("-")[0], assessments,
                                                 {e["cve"] for e in extra}, release)
            kernels.append((package, listed))
        except (OSError, ValueError, TypeError, AttributeError) as e:
            errors.append(f"kernel list {source}: {e}")
    found, n = kernel_items(kernels)
    items += found
    known += n

    if args.sources:
        found, n = source_items(args, ours, mirror, (versions, provides), assessments, tracked, vercmp, errors)
        items += found
        known += n

    now = int(time.time())
    seen = {i.get("id"): i.get("first_seen") for i in (previous or {}).get("items", []) if isinstance(i, dict)}
    for item in items:
        item["first_seen"] = seen.get(item["id"]) or now
    counts = {}
    for item in items:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    counts["known"] = known
    return {"version": 1, "checked": now, "channel": args.channel, "errors": errors,
            "counts": counts, "items": items}


def write(path, result):
    text = json.dumps(result, indent=1, sort_keys=True) + "\n"
    if path == "-":
        sys.stdout.write(text)
        return
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".project-watch.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--tree")
    parser.add_argument("--cache")
    parser.add_argument("--channel", default="beta")
    parser.add_argument("--channel-db")
    parser.add_argument("--tracker", default=TRACKER)
    parser.add_argument("--assessments", default=ASSESSMENTS)
    parser.add_argument("--kernel", default=KERNEL)
    parser.add_argument("--android")
    parser.add_argument("--no-upstream", dest="upstream", action="store_false")
    parser.add_argument("--no-sources", dest="sources", action="store_false")
    parser.add_argument("output")
    args = parser.parse_args(argv)
    if args.tree:
        use_tree(args.tree)
    if args.cache:
        freigabe.CACHE = args.cache
    previous = None
    if args.output != "-":
        try:
            with open(args.output, encoding="utf-8") as f:
                previous = json.load(f)
        except (OSError, ValueError):
            pass
    write(args.output, watch(args, previous))
    return 0


if __name__ == "__main__":
    sys.exit(main())
