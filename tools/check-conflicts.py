#!/usr/bin/env python3
"""Checks our packages for file conflicts with ALARM (doc/packaging.md, "Rules for our packages").

Usage: tools/check-conflicts.py DB-DIR PACKAGE.pkg.tar.* [...]
DB-DIR contains core/extra/alarm.files.tar.gz from an ALARM mirror (x86_64: core/extra).
Files of packages listed in conflict= of our package are replaced on purpose and not reported, nor
those of packages that conflict with ours themselves (their %CONFLICTS% names our package or what
it provides): pacman never installs both. The same goes for ALARM's package of the same name
(a stand-in: ours is installed in its place).
Exit status 1 if any conflict is found.
"""
import os
import sys
import tarfile


def dep_name(dep):
    """The name of a dependency or conflict entry, without its version."""
    for op in "<>=":
        dep = dep.split(op)[0]
    return dep


def pkginfo(t, key):
    """The values of one key of the .PKGINFO, without versions."""
    info = t.extractfile(".PKGINFO").read().decode()
    return {dep_name(line.split(" = ", 1)[1]) for line in info.splitlines()
            if line.startswith(f"{key} = ")}


def declared_conflicts(t):
    """Packages from conflict = ... in .PKGINFO; we replace their files on purpose."""
    return pkginfo(t, "conflict")


def alarm_files(dbdir):
    """File path -> ["repo/pkgname-ver-rel", ...], every package of the ALARM .files databases
    that has it, and "repo/pkgname-ver-rel" -> the names in its %CONFLICTS%."""
    owner, conflicts = {}, {}
    for repo in ("core", "extra", "alarm"):
        # x86_64 (preview) has no alarm repo
        if not os.path.exists(f"{dbdir}/{repo}.files.tar.gz"):
            continue
        with tarfile.open(f"{dbdir}/{repo}.files.tar.gz") as t:
            for m in t.getmembers():
                pkg = f"{repo}/{m.name.split('/')[0]}"
                # %CONFLICTS% is in desc, in older databases in depends
                if m.name.endswith(("/desc", "/depends")):
                    fields = t.extractfile(m).read().decode(errors="replace").split("\n\n")
                    for field in fields:
                        if field.startswith("%CONFLICTS%\n"):
                            names = field.split("\n")[1:]
                            conflicts.setdefault(pkg, set()).update(dep_name(c) for c in names if c)
                if not m.name.endswith("/files"):
                    continue
                for line in t.extractfile(m).read().decode(errors="replace").splitlines()[1:]:
                    if line and not line.endswith("/"):
                        owner.setdefault(line, []).append(pkg)
    return owner, conflicts


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    owner, conflicts = alarm_files(sys.argv[1])
    found = 0
    for pkgfile in sys.argv[2:]:
        with tarfile.open(pkgfile) as t:
            replaced = declared_conflicts(t) | pkginfo(t, "pkgname")
            ours = pkginfo(t, "pkgname") | pkginfo(t, "provides")
            for name in t.getnames():
                if name.startswith(".") or name.endswith("/"):
                    continue
                for other in owner.get(name, ()):
                    if other.split("/")[1].rsplit("-", 2)[0] in replaced:
                        continue
                    if conflicts.get(other, set()) & ours:
                        continue
                    print(f"{pkgfile.rsplit('/', 1)[-1]}: {name}  <->  {other}")
                    found += 1
    print(f"{found} conflict(s)")
    sys.exit(1 if found else 0)


if __name__ == "__main__":
    main()
