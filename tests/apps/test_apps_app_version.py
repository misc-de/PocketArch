# pocketarch-app-version (pkgbuilds/pocketarch-software) and what plinius-pkg does with it: an app
# goes back to the version before its last update, with the packages that need the newer one, and
# forward again; updates leave it alone until something newer than the skipped version is out, or
# the rest of the system needs it.
#
# Packages: the real pacman (fakeroot) on a root, cache, log and repository in tmp_path, with
# packages of a few bytes. Flatpak: a stand-in that keeps its apps and its remote in a JSON file.
# plinius-pkg runs as a copy whose system paths point into tmp_path, as its unit's inner call.

import io
import json
import os
import shutil
import subprocess
import tarfile

import pytest

from conftest import PKG, load_script

DIR = PKG / "pocketarch-software"
NEEDED = ("pacman", "fakeroot", "repo-add", "bsdtar", "vercmp")
pytestmark = pytest.mark.skipif(not all(shutil.which(t) for t in NEEDED), reason="needs " + ", ".join(NEEDED))

FLATPAK = r'''#!/usr/bin/python3 -I
import json, os, sys
store = os.path.join(os.path.dirname(__file__), "flatpak.json")
s = json.load(open(store))
args = [a for a in sys.argv[1:] if a not in ("--system", "--noninteractive", "-y", "--app")]
s["calls"].append(args)
apps, remote, code = s["apps"], s["remote"], 0
ref = lambda a: f"{a}/aarch64/stable"
if args == ["remotes", "--columns=name"]:
    print("flathub")
elif args[0] == "list":
    for a, (commit, version) in sorted(apps.items()):
        if args[1] == "--columns=application,version":
            print(a, version, sep="\t") if not a.endswith(".Locale") else None
        elif args[1] == "--columns=ref":
            print(ref(a))
        else:
            print(a, commit)
elif args[0] == "info":
    if args[2] not in apps:
        sys.exit("error: not installed")
    print({"--show-commit": apps[args[2]][0], "--show-origin": "flathub", "--show-ref": "app/" + ref(args[2])}[args[1]])
elif args[:3] == ["remote-info", "--show-commit", "flathub"]:
    if s.get("offline"):
        sys.exit("error: no network")
    print(remote[args[3].split("/")[1]][-1][0])
elif args[0] == "update":
    commit = [a.split("=")[1] for a in args if a.startswith("--commit=")]
    names = [a.split("/")[0] for a in args[1:] if not a.startswith("--")] or list(apps)
    for a in names:
        if a == s.get("broken"):
            code = 1
            continue
        apps[a] = next(v for v in remote[a] if v[0] == commit[0]) if commit else remote[a][-1]
json.dump(s, open(store, "w"))
sys.exit(code)
'''


class Phone:
    """A phone with a cache, a repository and pacman's log, all in tmp_path."""

    def __init__(self, tmp_path, fake_bin):
        self.tmp, self.bin = tmp_path, fake_bin
        self.root, self.cache, self.repo = tmp_path / "root", tmp_path / "cache", tmp_path / "repo"
        self.dbpath, self.log = self.root / "var/lib/pacman", tmp_path / "pacman.log"
        self.state = tmp_path / "state" / "app-versions.json"
        for d in (self.dbpath / "sync", self.dbpath / "local", self.cache, self.repo, tmp_path / "run",
                  tmp_path / "power"):
            d.mkdir(parents=True)
        conf = tmp_path / "pacman.conf"
        conf.write_text(f"[options]\nRootDir = {self.root}\nDBPath = {self.dbpath}\nCacheDir = {self.cache}\n"
                        f"LogFile = {self.log}\nArchitecture = auto\nSigLevel = Never\nDisableSandbox\n"
                        f"[pocketarch]\nServer = file://{self.repo}\n")
        real = shutil.which("pacman")
        fake_bin.stub("pacman", f'export PATH=/usr/bin:/bin\ncase " $* " in *" --print "*|" -Q"*|*" -Si "*) '
                                f'exec {real} --config {conf} "$@" ;; esac\n'
                                f'exec {shutil.which("fakeroot")} {real} --config {conf} "$@"')
        # As with the default path: DBPath ends with a slash
        fake_bin.stub("pacman-conf", f'export PATH=/usr/bin:/bin\n[[ $1 != DBPath ]] || {{ echo "{self.dbpath}/"; exit; }}\n'
                                     f'exec {shutil.which("pacman-conf")} --config {conf} "$@"')
        for tool in ("vercmp", "bsdtar", "md5sum"):
            (fake_bin.path / tool).symlink_to(shutil.which(tool))
        fake_bin.stub("id", "echo 0")
        fake_bin.stub("plinius-repo-stamp")
        fake_bin.stub("plinius-restart", 'echo "{}"')
        fake_bin.stub("systemd-inhibit", 'while [[ $1 == --* ]]; do shift; done; exec "$@"')
        self.flatpak_store = fake_bin.path / "flatpak.json"
        self.releases = 0

    def package(self, name, version, *depends, app=False, cached=True, extra=()):
        """A package file in the cache; app: with a launcher (its lines)."""
        info = [f"pkgname = {name}", f"pkgbase = {name}", f"pkgver = {version}", "pkgdesc = x", "arch = any",
                "size = 1", *(f"depend = {d}" for d in depends), *extra]
        files = {".PKGINFO": "\n".join(info) + "\n", f"usr/share/{name}/version": version}
        if app:
            files[f"usr/share/applications/{name}.desktop"] = "[Desktop Entry]\n" + (app if app is not True else "")
        out = self.cache / f"{name}-{version}-any.pkg.tar.gz"
        with tarfile.open(out, "w:gz") as tar:
            for path, text in files.items():
                member = tarfile.TarInfo(path)
                member.size = len(text)
                tar.addfile(member, io.BytesIO(text.encode()))
        return out

    def pacman(self, *args):
        r = subprocess.run([str(self.bin.path / "pacman"), "--noconfirm", *map(str, args)], capture_output=True,
                           text=True, env=self.bin.env())
        assert r.returncode == 0, r.stdout + r.stderr

    def release(self, *files):
        """The repository now has these packages (nothing else)."""
        content = {f.name: f.read_bytes() for f in files}  # some are in the repository already
        for f in self.repo.iterdir():
            f.unlink()
        for name, data in content.items():
            (self.repo / name).write_bytes(data)
        subprocess.run(["repo-add", "-q", str(self.repo / "pocketarch.db.tar.gz"), *map(str, self.repo.glob("*any*"))],
                       check=True, capture_output=True)
        # pacman only fetches a database with a newer time, in seconds
        self.releases += 1
        os.utime(self.repo / "pocketarch.db.tar.gz", times=(1_900_000_000 + self.releases,) * 2)

    def update(self, *files):
        """The way to a newer state as the phone has gone it: released, then pacman -Syu."""
        self.release(*files)
        self.pacman("-Syu")

    def installed(self):
        out = subprocess.run([str(self.bin.path / "pacman"), "-Q"], capture_output=True, text=True,
                             env=self.bin.env()).stdout
        return dict(line.split() for line in out.splitlines())

    def flatpaks(self, apps=None, **remote):
        s = {"apps": apps or {}, "remote": remote, "calls": []}
        self.flatpak_store.write_text(json.dumps(s))
        f = self.bin.path / "flatpak"
        f.write_text(FLATPAK)
        f.chmod(0o755)

    def flatpak(self, **change):
        s = json.loads(self.flatpak_store.read_text())
        if change:
            s.update(change)
            self.flatpak_store.write_text(json.dumps(s))
        return s

    def helper(self):
        """plinius-pkg and pocketarch-app-version with their paths in tmp_path."""
        t = self.tmp
        for name, paths in {
            "pocketarch-app-version": {
                '"/var/lib/plinius-pkg/app-versions.json"': f'"{self.state}"', '"/var/log/pacman.log"': f'"{self.log}"',
                '"/usr/share/applications/"': f'"{self.root}/usr/share/applications/"'},
            "plinius-pkg": {
                "RUN=/run/plinius-pkg\n": f"RUN={t}/run\n",
                "/usr/lib/plinius-software/plinius-restart\n": f"{self.bin.path}/plinius-restart\n",
                "/usr/lib/plinius-software/plinius-repo-stamp\n": f"{self.bin.path}/plinius-repo-stamp\n",
                "/usr/lib/plinius-software/pocketarch-app-version\n": f"{t}/pocketarch-app-version\n",
                "/usr/lib/waydroid-plinius/": f"{t}/none/", "/etc/locale.conf": f"{t}/locale.conf",
                "/etc/pacman.conf": f"{t}/pacman.conf", "find /proc ": f"find {t}/run ",
                "/var/lib/pacman/db.lck": f"{self.dbpath}/db.lck", "/sys/class/power_supply": f"{t}/power"},
        }.items():
            text = (DIR / name).read_text()
            for old, new in paths.items():
                assert old in text, f"{old} no longer in {name}: update the test"
                text = text.replace(old, new)
            (t / name).write_text(text)
            (t / name).chmod(0o755)
        return t / "plinius-pkg"

    def pkg(self, *args):
        r = subprocess.run(["bash", str(self.helper()), *args], capture_output=True, text=True, timeout=120,
                           env=self.bin.env(isolated=True, PLINIUS_PKG_UNIT=1))
        # pocketarch-rollback's hook: two versions of each package stay in the cache
        self.paccache()
        return r

    def paccache(self):
        subprocess.run(["bash", "-c", 'cd "$1"; ls | sed -E "s/-[^-]+-[^-]+-any.*//" | sort -u | while read -r n; do '
                        'ls | grep -E "^$n-[^-]+-[^-]+-any" | sort -V | head -n -2 | xargs -r rm -f; done', "x",
                        str(self.cache)], check=True)

    def entries(self):
        return json.loads(self.state.read_text())


@pytest.fixture
def phone(tmp_path, fake_bin):
    return Phone(tmp_path, fake_bin)


@pytest.fixture
def tool(phone, monkeypatch, capsys):
    """pocketarch-app-version in this process: (exit status, output)."""
    mod = load_script(DIR / "pocketarch-app-version")
    monkeypatch.setattr(mod, "STATE", str(phone.state))
    monkeypatch.setattr(mod, "LOG", str(phone.log))
    monkeypatch.setattr(mod, "APPLICATIONS", f"{phone.root}/usr/share/applications/")
    monkeypatch.setenv("PATH", phone.bin.env()["PATH"])

    def call(*args):
        capsys.readouterr()
        code = mod.main([str(a) for a in args])
        return code, capsys.readouterr().out
    call.mod = mod
    return call


def info(tool, name, kind="pacman"):
    code, out = tool("info", kind, name)
    return json.loads(out) if code == 0 else None


@pytest.fixture
def updated(phone):
    """app 1 → 2 with its languages, which need the same version, and lib, which needs nothing."""
    old = [phone.package("app", "1.0-1", app=True), phone.package("app-lang", "1.0-1", "app>=1.0"),
           phone.package("lib", "1-1")]
    new = [phone.package("app", "2.0-1", app=True), phone.package("app-lang", "2.0-1", "app>=2.0"),
           phone.package("lib", "2-1")]
    phone.pacman("-U", *old)
    phone.update(*new)
    return phone


# --- Which earlier version there is -------------------------------------------------------------

def test_the_version_before_the_last_update_and_what_goes_along(updated, tool):
    assert info(tool, "app") == {"earlier": "1.0-1", "latest": "2.0-1", "held": False, "with": ["app-lang"]}
    # Only a question: nothing changed, nothing noted
    assert updated.installed() == {"app": "2.0-1", "app-lang": "2.0-1", "lib": "2-1"}
    assert not updated.state.exists()


def test_a_library_the_earlier_version_needs_goes_back_too(phone, tool):
    phone.pacman("-U", phone.package("lib", "1-1", extra=["provides = libx.so=1-64"]),
                 phone.package("app", "1-1", "libx.so=1-64", app=True))
    phone.update(phone.package("lib", "2-1", extra=["provides = libx.so=2-64"]),
                 phone.package("app", "2-1", "libx.so=2-64", app=True))
    assert info(tool, "app") == {"earlier": "1-1", "latest": "2-1", "held": False, "with": ["lib"]}


def test_no_choice_without_an_update_an_app_or_the_file(updated, tool):
    updated.pacman("-U", updated.package("new", "1-1", app=True))
    assert info(tool, "new") is None         # never updated
    assert info(tool, "lib") is None         # no app of its own
    assert info(tool, "missing") is None     # not installed
    (updated.cache / "app-lang-1.0-1-any.pkg.tar.gz").unlink()
    assert info(tool, "app") is None         # what has to go along is gone from the cache
    (updated.cache / "app-1.0-1-any.pkg.tar.gz").unlink()
    assert info(tool, "app") is None


@pytest.mark.parametrize("launcher, shown", [("NoDisplay=true\n", False), ("Hidden = true\n", False),
                                             ("Name=A\n[Desktop Action x]\nNoDisplay=true\n", True)])
def test_only_an_app_that_is_shown(phone, tool, launcher, shown):
    phone.pacman("-U", phone.package("app", "1-1", app=launcher))
    phone.update(phone.package("app", "2-1", app=launcher))
    assert (info(tool, "app") is not None) is shown


def test_a_launcher_that_cannot_be_read_is_no_app(updated, tool):
    (updated.root / "usr/share/applications/app.desktop").unlink()
    assert info(tool, "app") is None


def test_what_the_approval_limits_never_goes_back_alone(updated, tool):
    updated.pacman("-U", updated.package("pocketarch-freigabe", "1-1", extra=["conflict = app-lang>2.0-1",
                                                                             "conflict = other>1"]))
    assert info(tool, "app") is None


def test_a_dependency_from_the_repository_is_no_way_back(phone, tool):
    # The earlier version needs a package that is not installed any more
    helper = phone.package("helper", "1-1")
    phone.pacman("-U", helper, phone.package("app", "1-1", "helper", app=True))
    new = phone.package("app", "2-1", app=True)
    phone.update(new, helper)
    phone.pacman("-R", "helper")
    assert info(tool, "app") is None


def test_after_a_step_back_by_hand_there_is_nothing_earlier(updated, tool):
    updated.pacman("-U", *updated.cache.glob("app*-1.0-1-*"))
    assert info(tool, "app") is None


def test_without_a_log_or_with_a_broken_state(updated, tool):
    updated.state.parent.mkdir()
    updated.state.write_text("{")
    assert info(tool, "app")["earlier"] == "1.0-1"
    updated.log.unlink()
    assert info(tool, "app") is None


def test_the_cache_file_is_exactly_the_version(phone, tool):
    for name in ("app-1-1-2-any.pkg.tar.gz", "app-1-1-any.pkg.tar.gz.sig", "app-1-1-any.pkg.tar.gz.part"):
        (phone.cache / name).write_text("")
    assert tool.mod.cached("app", "1-1") is None
    phone.package("app", "1-1")
    assert tool.mod.cached("app", "1-1") == str(phone.cache / "app-1-1-any.pkg.tar.gz")


# --- Back and forward (plinius-pkg app-version) ---------------------------------------------------

def test_back_and_forward_again(updated, tool):
    r = updated.pkg("app-version", "app", "earlier")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "downgrading app..." in r.stdout
    assert updated.installed() == {"app": "1.0-1", "app-lang": "1.0-1", "lib": "2-1"}
    held = {"earlier": "1.0-1", "latest": "2.0-1", "held": True, "with": ["app-lang"]}
    assert info(tool, "app") == held
    assert updated.state.stat().st_mode & 0o777 == 0o644
    assert json.loads(tool("status")[1]) == {"kept": [["app", "1.0-1", "2.0-1"], ["app-lang", "1.0-1", "2.0-1"]],
                                             "updated": []}
    # Not twice
    assert updated.pkg("app-version", "app", "earlier").returncode == 1
    r = updated.pkg("app-version", "app", "latest")
    assert r.returncode == 0, r.stdout + r.stderr
    assert updated.installed() == {"app": "2.0-1", "app-lang": "2.0-1", "lib": "2-1"}
    # The choice is the same as before
    assert info(tool, "app") == {**held, "held": False}
    assert updated.entries()["pacman"] == {}
    assert updated.pkg("app-version", "app", "latest").returncode == 1


def test_forward_without_the_file_waits_for_the_update(updated):
    updated.pkg("app-version", "app", "earlier")
    (updated.cache / "app-2.0-1-any.pkg.tar.gz").unlink()
    r = updated.pkg("app-version", "app", "latest")
    assert r.returncode == 3 and "the next update brings it" in r.stderr
    assert updated.installed()["app"] == "1.0-1"


@pytest.mark.parametrize("args", [["app"], ["app", "older"], ["app", "1.0-1"], ["-Syu", "earlier"],
                                  ["app", "earlier", "x"], ["../app", "earlier"], ["lib", "earlier"]])
def test_only_known_versions_of_apps(updated, args):
    before = updated.installed()
    assert updated.pkg("app-version", *args).returncode == 1
    assert updated.installed() == before


def test_a_failed_transaction_notes_nothing(updated, tool):
    path = updated.cache / "app-1.0-1-any.pkg.tar.gz"
    # Something of nobody stands where the package puts its file
    (updated.root / "usr/share/app/version").unlink()
    (updated.root / "usr/share/app/version").mkdir()
    assert path.exists()
    r = updated.pkg("app-version", "app", "earlier")
    assert r.returncode == 1, r.stdout
    assert not updated.state.exists()


# --- Updates leave it alone ---------------------------------------------------------------------

def test_updates_skip_only_the_version_it_was_taken_back_from(updated, tool):
    updated.pkg("app-version", "app", "earlier")
    lib = updated.package("lib", "3-1")
    v2 = [updated.repo / f"app{x}-2.0-1-any.pkg.tar.gz" for x in ("", "-lang")]
    updated.release(lib, *v2)
    r = updated.pkg("upgrade")
    assert r.returncode == 0, r.stdout + r.stderr
    assert updated.installed() == {"app": "1.0-1", "app-lang": "1.0-1", "lib": "3-1"}
    assert tool("ignored", "pacman") == (0, "app\napp-lang\n")
    # Something newer: updated again, and the version before it is the one that was in use
    updated.release(lib, updated.package("app", "3.0-1", app=True), updated.package("app-lang", "3.0-1", "app>=3.0"))
    assert updated.pkg("upgrade").returncode == 0
    assert updated.installed() == {"app": "3.0-1", "app-lang": "3.0-1", "lib": "3-1"}
    assert info(tool, "app") == {"earlier": "1.0-1", "latest": "3.0-1", "held": False, "with": ["app-lang"]}
    assert json.loads(tool("status")[1]) == {"kept": [], "updated": []}


def test_a_group_is_released_together(updated, tool):
    updated.pkg("app-version", "app", "earlier")
    db = updated.tmp / "check"
    (db / "sync").mkdir(parents=True)
    updated.release(updated.package("app", "2.0-1", app=True), updated.package("app-lang", "2.0-2", "app>=2.0"))
    shutil.copy(updated.repo / "pocketarch.db.tar.gz", db / "sync" / "pocketarch.db")
    # By the databases of the update check: its answer, not the system's older state
    assert tool("ignored", "pacman", "--dbpath", db) == (0, "")
    assert tool("ignored", "pacman") == (0, "app\napp-lang\n")


def test_the_system_goes_first_when_it_needs_the_newer_version(updated, tool):
    updated.pacman("-U", updated.package("other", "1-1", app=True))
    updated.release(*[updated.cache / f"{n}-any.pkg.tar.gz" for n in ("app-2.0-1", "app-lang-2.0-1", "lib-2-1")],
                    updated.package("other", "2-1", app=True))
    updated.pacman("-Syu")
    for app in ("app", "other"):
        assert updated.pkg("app-version", app, "earlier").returncode == 0
    keep = [f for f in updated.repo.glob("*-any*") if not f.name.startswith("lib")]
    updated.release(updated.package("lib", "3-1", "app>=2.0"), *keep)
    r = updated.pkg("upgrade")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "needs newer versions of apps kept at an earlier one" in r.stderr
    # Only the app that was in the way
    assert updated.installed() == {"app": "2.0-1", "app-lang": "2.0-1", "lib": "3-1", "other": "1-1"}
    assert json.loads(tool("status")[1]) == {
        "kept": [["other", "1-1", "2-1"]], "updated": [["app", "1.0-1", "2.0-1"], ["app-lang", "1.0-1", "2.0-1"]]}
    # Said once: the next update clears it
    assert updated.pkg("upgrade").returncode == 6
    assert json.loads(tool("status")[1])["updated"] == []


def test_give_up_all_when_pacman_names_none(updated, tool, tmp_path):
    updated.pkg("app-version", "app", "earlier")
    out = tmp_path / "out"
    out.write_text(":: unable to satisfy dependency 'libapp.so=2-64' required by lib\napp is mentioned elsewhere\n")
    assert tool("give-up", out) == (0, "")
    # The update failed after all: the app stays where it is and is left alone again
    assert tool("end-upgrade") == (0, "")
    assert tool("ignored", "pacman") == (0, "app\napp-lang\n")


def test_begin_upgrade_after_an_interrupted_one(updated, tool, tmp_path):
    updated.pkg("app-version", "app", "earlier")
    (tmp_path / "out").write_text("")
    tool("give-up", tmp_path / "out")
    assert tool("ignored", "pacman") == (0, "")
    assert tool("begin-upgrade") == (0, "app\napp-lang\n")


def test_the_signature_goes_with_the_skipped_file(updated, tool):
    updated.pkg("app-version", "app", "earlier")
    sig = updated.cache / "app-2.0-1-any.pkg.tar.gz.sig"
    sig.write_text("")
    updated.release(updated.package("app", "3.0-1", app=True))
    updated.pacman("-Sy")
    assert tool("begin-upgrade") == (0, "")
    assert not sig.exists() and not (updated.cache / "app-2.0-1-any.pkg.tar.gz").exists()
    assert (updated.cache / "app-1.0-1-any.pkg.tar.gz").exists()


def test_other_apps_can_still_be_installed(updated):
    updated.pkg("app-version", "app", "earlier")
    new = updated.package("new", "1-1")
    updated.release(*updated.repo.glob("*-any*"), new)
    updated.pacman("-Sy")
    # Behind the database on purpose is no outdated system
    r = updated.pkg("install", "new")
    assert r.returncode == 0, r.stdout + r.stderr
    updated.release(updated.package("lib", "3-1"), new)
    updated.pacman("-Sy")
    assert updated.pkg("install", "new").returncode == 3


# --- Flatpak apps -------------------------------------------------------------------------------

A, B = "org.example.A", "org.example.B"


@pytest.fixture
def flat(updated):
    """org.example.A (with its languages) and B, both updated from 1 to 2 by plinius-pkg."""
    two = {A: [["a1", "1"], ["a2", "2"]], f"{A}.Locale": [["l1", ""], ["l2", ""]], B: [["b1", "1"], ["b2", "2"]]}
    updated.flatpaks({n: v[0] for n, v in two.items()}, **two)
    assert updated.pkg("upgrade").returncode == 7
    return updated


def test_flatpak_back_forward_and_updates(flat, tool):
    assert info(tool, A, "flatpak") == {"earlier": "1", "latest": "2", "held": False, "with": []}
    r = flat.pkg("flatpak-version", A, "earlier")
    assert r.returncode == 0, r.stdout + r.stderr
    assert flat.flatpak()["apps"][A] == ["a1", "1"]
    assert info(tool, A, "flatpak")["held"] is True
    assert json.loads(tool("status")[1])["kept"] == [[A, "1", "2"]]
    assert flat.pkg("flatpak-version", A, "earlier").returncode == 1
    # An update takes everything but the app and its extensions
    remote = flat.flatpak()["remote"]
    remote[B].append(["b3", "3"])
    remote[f"{A}.Locale"].append(["l3", ""])
    flat.flatpak(remote=remote)
    assert flat.pkg("upgrade").returncode == 7
    assert flat.flatpak()["apps"] == {A: ["a1", "1"], f"{A}.Locale": ["l2", ""], B: ["b3", "3"]}
    assert info(tool, B, "flatpak") == {"earlier": "2", "latest": "3", "held": False, "with": []}
    assert info(tool, A, "flatpak")["held"] is True
    # Forward again
    assert flat.pkg("flatpak-version", A, "latest").returncode == 0
    assert flat.flatpak()["apps"][A] == ["a2", "2"]
    assert info(tool, A, "flatpak") == {"earlier": "1", "latest": "2", "held": False, "with": []}


def test_a_newer_flatpak_version_ends_the_wait(flat, tool):
    flat.pkg("flatpak-version", A, "earlier")
    assert tool("ignored", "flatpak") == (0, f"{A}\n")
    remote = flat.flatpak()["remote"]
    remote[A].append(["a3", "3"])
    flat.flatpak(remote=remote, offline=True)
    assert tool("ignored", "flatpak") == (0, f"{A}\n")  # no answer from the remote
    flat.flatpak(offline=False)
    assert tool("ignored", "flatpak") == (0, "")
    assert flat.pkg("upgrade").returncode == 7
    assert info(tool, A, "flatpak") == {"earlier": "1", "latest": "3", "held": False, "with": []}


def test_only_kept_flatpaks_leaves_nothing_to_update(flat):
    s = flat.flatpak()
    flat.flatpak(apps={A: s["apps"][A]})
    flat.pkg("flatpak-version", A, "earlier")
    flat.flatpak(calls=[])
    assert flat.pkg("upgrade").returncode == 6
    assert not [c for c in flat.flatpak()["calls"] if c[0] == "update"]


def test_a_failed_flatpak_update_still_notes_the_others(flat, tool):
    remote = flat.flatpak()["remote"]
    remote[A].append(["a3", "3"])
    remote[B].append(["b3", "3"])
    flat.flatpak(remote=remote, broken=B)
    r = flat.pkg("upgrade")
    assert "updating the Flatpak apps failed" in r.stderr
    assert info(tool, A, "flatpak")["earlier"] == "2"
    assert info(tool, B, "flatpak")["latest"] == "2"


def test_flatpaks_changed_elsewhere_or_removed_have_no_choice(flat, tool):
    apps = flat.flatpak()["apps"]
    apps[A] = ["other", "9"]
    del apps[B]
    flat.flatpak(apps=apps)
    assert info(tool, A, "flatpak") is None and info(tool, B, "flatpak") is None
    assert flat.pkg("flatpak-version", B, "earlier").returncode == 1
    assert flat.pkg("flatpak-version", "--all", "latest").returncode == 1
    assert flat.pkg("flatpak-version", A).returncode == 1


# --- The program itself ---------------------------------------------------------------------------

def test_programs_that_are_missing_or_hang(tool, monkeypatch):
    assert tool.mod.run("no-such-program") == (127, "")
    assert tool.mod.run("sleep", "5", timeout=0.1) == (127, "")


@pytest.mark.parametrize("args", [[], ["info"], ["plan", "app", "oldest", "/x"], ["info", "snap", "x"]])
def test_usage(tool, args):
    assert tool(*args)[0] == 2
