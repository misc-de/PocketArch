# The packages' new names (pocketarch-transition), played through with the real pacman in a root of
# its own (user namespace, no network): a phone with the old packages updates with -Syu, the empty
# packages remove themselves (plinius-renamed), and plinius-rollback takes the update back. The old
# package is a stand-in, the new one has the real install script of pocketarch-widevine: removing
# that package deletes the module it downloaded, which neither way may do.

import re
import shutil
import subprocess

import pytest

from conftest import PKG
from test_system_cups_transition import add_shell, build, makepkg, pytestmark  # noqa: F401

TOOLS = ("bash", "mkdir", "rm", "vercmp")
NAMES = dict(re.findall(r"^\t(\S+):(\S+)$", (PKG / "pocketarch-transition/PKGBUILD").read_text(), re.M))


def relations(directory):
    """(package names, {field: values}) of a PKGBUILD, split packages' conflicts included."""
    script = '''source "$1" >/dev/null 2>&1
        for n in "${pkgname[@]}"; do echo "pkgname $n"; done
        for f in depends makedepends checkdepends optdepends provides replaces conflicts; do
            declare -n a=$f; for v in "${a[@]}"; do echo "$f $v"; done; done'''
    out = subprocess.run(["bash", "-c", script, "_", str(directory / "PKGBUILD")],
                         capture_output=True, text=True, check=False).stdout
    fields = {}
    for line in out.splitlines():
        key, value = line.split(" ", 1)
        fields.setdefault(key, []).append(value)
    return fields


def epoch(text):
    found = re.search(r"^epoch=(\d+)", text, re.M)
    return int(found[1]) if found else 0


def transition_version():
    """EPOCH:VER-REL of the empty packages, as pacman -Q shows it."""
    return subprocess.run(["bash", "-c", 'source "$1" >/dev/null 2>&1; echo "${epoch:+$epoch:}$pkgver-$pkgrel"',
                           "_", str(PKG / "pocketarch-transition/PKGBUILD")],
                          capture_output=True, text=True, check=True).stdout.strip()


ALL = {d.name: relations(d) for d in sorted(PKG.iterdir()) if (d / "PKGBUILD").exists()}


def test_every_old_name_leads_to_a_package_that_shuts_the_old_one_out():
    owner = {n: d for d, f in ALL.items() for n in f.get("pkgname", [])
             if d not in ("pocketarch-transition", "phoc-plinius-test058")}
    for old, new in NAMES.items():
        assert new in owner, f"{old}: there is no package {new}"
        assert old not in owner, f"{old} is still a package"
        # Above every version the old package had, whose epoch the new one carries on, and not above
        # the empty one, which would otherwise not count as an update or be shut out as well
        text = (PKG / owner[new] / "PKGBUILD").read_text()
        conflict = re.search(rf"'{re.escape(old)}<(\d+):0'", text)
        assert conflict, f"{new} needs the conflict"
        assert epoch(text) < int(conflict[1]) <= epoch((PKG / "pocketarch-transition/PKGBUILD").read_text()), new
    assert sorted(ALL["pocketarch-transition"]["pkgname"]) == sorted(NAMES)


def test_nothing_refers_to_an_old_name():
    wrong = []
    for d, fields in ALL.items():
        if d in ("pocketarch-transition", "phoc-plinius-test058"):
            continue
        for field in ("depends", "makedepends", "checkdepends", "optdepends", "provides", "replaces"):
            for value in fields.get(field, []):
                if re.split(r"[<>=:]", value)[0] in NAMES:
                    wrong.append(f"{d}: {field} {value}")
    assert not wrong


def test_the_names_follow_the_scheme():
    for new in NAMES.values():
        assert new.startswith(("pocketarch-", "mt6878-", "plinius-"))


@pytest.mark.parametrize("old,new", sorted(NAMES.items()))
def test_install_scripts_know_the_old_name(old, new):
    script = PKG / new / f"{new}.install"
    if not script.exists() or new == "pocketarch-keyring":
        return
    text = script.read_text()
    subprocess.run(["bash", "-n", str(script)], check=True)
    if "post_install()" in text:
        assert f"/var/lib/pacman/local/{old}-[0-9]*" in text
    for name in re.findall(r"^(p\w+_remove)\(\)", text, re.M):
        body = text.split(f"{name}() {{\n", 1)[1]
        assert body.splitlines()[1].strip() == "[ ! -e /run/plinius-rollback-renamed ] || return 0", name


OLD = """
pkgname=plinius-widevine; pkgver=0.1; pkgrel=1; arch=(any)
backup=(etc/widevine.conf etc/untouched.conf)
install=old.install
package() { install -d "$pkgdir"/etc "$pkgdir"/usr/lib/plinius-widevine
  echo stock > "$pkgdir"/etc/widevine.conf; echo stock > "$pkgdir"/etc/untouched.conf
  echo old > "$pkgdir"/usr/lib/plinius-widevine/program; }
"""
OLD_INSTALL = "post_install() { echo old-install >> /log; }\npost_upgrade() { echo old-upgrade >> /log; }\n" \
              "pre_remove() { echo old-remove >> /log; }\npost_remove() { rm -rf /var/lib/plinius-widevine; }\n"
NEW = OLD.replace("pkgname=plinius-widevine; pkgver=0.1", "pkgname=pocketarch-widevine; pkgver=0.4") \
    .replace("old.install", "new.install").replace("echo old", "echo new") \
    + "conflicts=('plinius-widevine<1:0')\n"


# gtk3, pipewire-audio and wpa_supplicant had an epoch under the old name already
@pytest.fixture(params=[("", 1), ("2:", 3)], ids=["no-epoch", "epoch"])
def phone(request, tmp_path):
    ep, above = request.param
    epoch_line = f"epoch={ep[:-1]}" if ep else ""
    root = tmp_path / "root"
    (root / "var/lib/pacman").mkdir(parents=True)
    add_shell(root, TOOLS)
    (root / "run").mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    log = root / "pacman.log"
    conf = tmp_path / "pacman.conf"
    conf.write_text("[options]\nArchitecture = auto\nSigLevel = Never\nDisableSandbox\n"
                    f"RootDir = {root}\nDBPath = {root}/var/lib/pacman/\nCacheDir = {cache}/\n"
                    f"LogFile = {log}\nHookDir = {root}/hooks/\n[sim]\nServer = file://{repo}\n")
    # The programs of the phone under test run the same pacman
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, line in (("pacman", f'exec /usr/bin/pacman --config {conf} --noconfirm "$@"'),
                       ("pacman-conf", f'exec /usr/bin/pacman-conf --config {conf} "$@"')):
        (bin_ / name).write_text(f"#!/bin/bash\n{line}\n")
        (bin_ / name).chmod(0o755)

    def run(*args, check=True, **env):
        r = subprocess.run(["unshare", "-r", *args], capture_output=True, text=True, timeout=120,
                           env={"PATH": f"{bin_}:/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", **env})
        assert not check or r.returncode == 0, r.stdout + r.stderr
        return r.stdout

    def package(name, text, install=None, installname=None):
        src = tmp_path / "src" / f"{name}-0"
        src.mkdir(parents=True)
        (src / "PKGBUILD").write_text(text)
        if install:
            (src / installname).write_text(install)
        (tmp_path / "out").mkdir(exist_ok=True)
        return makepkg(src, tmp_path / "out")

    old = package("plinius-widevine", epoch_line + OLD, OLD_INSTALL, "old.install")
    shutil.copy(old, cache)
    run("pacman", "-U", str(old), str(build(tmp_path, "other", "1", "pkgname=other; pkgver=1; pkgrel=1; "
                                            "arch=(any)\npackage() { :; }\n")))
    # The phone as its owner has it: a changed setting, the module downloaded
    (root / "etc/widevine.conf").write_text("mine\n")
    (root / "var/lib/plinius-widevine").mkdir(parents=True)
    (root / "var/lib/plinius-widevine/current").write_text("cdm")
    (root / "log").write_text("")
    # The repository after: the new package, and the empty one cut down to this name
    package("pocketarch-widevine", epoch_line + NEW.replace("<1:0", f"<{above}:0"),
            (PKG / "pocketarch-widevine/pocketarch-widevine.install").read_text(), "new.install")
    pkgbuild = (PKG / "pocketarch-transition/PKGBUILD").read_text()
    pkgbuild = re.sub(r"_renamed=\(\n.*?\n\)", "_renamed=(\n\tplinius-widevine:pocketarch-widevine\n)", pkgbuild,
                      flags=re.S)
    src = tmp_path / "src" / "plinius-widevine-1"
    shutil.copytree(PKG / "pocketarch-transition", src)
    (src / "PKGBUILD").write_text(pkgbuild)
    dest = tmp_path / "transition"
    dest.mkdir()
    makepkg(src, dest)
    for p in [*dest.glob("*.zst"), *(tmp_path / "out").glob("pocketarch-widevine-*.zst")]:
        shutil.copy(p, repo)
    subprocess.run(["repo-add", "-q", str(repo / "sim.db.tar.gz"), *map(str, repo.glob("*.zst"))],
                   check=True, capture_output=True, timeout=60)
    run.root, run.log, run.tmp, run.ep = root, log, tmp_path, ep
    run.packages = lambda: dict(line.split() for line in run("pacman", "-Q").splitlines())
    return run


def test_an_update_and_the_way_back_lose_nothing(phone):
    root = phone.root
    phone("pacman", "-Syu")
    assert phone.packages() == {"plinius-widevine": transition_version(), "pocketarch-widevine": f"{phone.ep}0.4-1", "other": "1-1"}
    assert (root / "usr/lib/plinius-widevine/program").read_text() == "new\n"
    # No script of the old package ran, and the new one's took it as an update from 0.1
    assert (root / "log").read_text() == ""
    assert (root / "etc/widevine.conf").read_text() == "mine\n"
    assert (root / "var/lib/plinius-widevine/current").read_text() == "cdm"
    # (its script compares versions, and the real package never had an epoch)
    assert phone.ep or (root / "etc/plinius-widevine/enabled").exists()
    assert "nothing to do" in phone("pacman", "-Syu")

    # The empty package goes; the update stays the last one for the way back
    assert "pocketarch-widevine" not in phone("pacman", "-Qqe")
    phone("bash", str(PKG / "pocketarch-software/plinius-renamed"), PLINIUS_RENAMED_TRIES="1",
          PLINIUS_RENAMED_PAUSE="0")
    # Installed on purpose before, so it still is: no leftover for pacman -Qdt
    assert "pocketarch-widevine" in phone("pacman", "-Qqe").split()
    assert phone.packages() == {"pocketarch-widevine": f"{phone.ep}0.4-1", "other": "1-1"}

    marker = root / "run/plinius-rollback-renamed"
    out = phone("bash", str(PKG / "pocketarch-rollback/plinius-rollback"), "run", "--noconfirm",
                PLINIUS_ROLLBACK_LOG=str(phone.log), PLINIUS_ROLLBACK_MARKER=str(marker))
    assert "Renamed by it, goes: pocketarch-widevine" in out
    assert phone.packages() == {"plinius-widevine": f"{phone.ep}0.1-1", "other": "1-1"}
    assert (root / "usr/lib/plinius-widevine/program").read_text() == "old\n"
    assert (root / "etc/widevine.conf").read_text() == "mine\n"
    assert (root / "var/lib/plinius-widevine/current").read_text() == "cdm"
    assert not marker.exists()


def test_the_way_back_before_the_empty_packages_are_gone(phone):
    phone("pacman", "-Syu")
    phone("bash", str(PKG / "pocketarch-rollback/plinius-rollback"), "run", "--noconfirm",
          PLINIUS_ROLLBACK_LOG=str(phone.log),
          PLINIUS_ROLLBACK_MARKER=str(phone.root / "run/plinius-rollback-renamed"))
    assert phone.packages() == {"plinius-widevine": f"{phone.ep}0.1-1", "other": "1-1"}
    assert (phone.root / "etc/widevine.conf").read_text() == "mine\n"
    assert (phone.root / "var/lib/plinius-widevine/current").exists()


def test_removing_the_new_package_still_cleans_up(phone):
    phone("pacman", "-Syu")
    phone("pacman", "-R", "plinius-widevine")
    phone("pacman", "-R", "pocketarch-widevine")
    assert not (phone.root / "var/lib/plinius-widevine").exists()


def test_a_dependency_stays_a_dependency(phone):
    phone("pacman", "-D", "--asdeps", "plinius-widevine")
    phone("pacman", "-Syu")
    phone("bash", str(PKG / "pocketarch-software/plinius-renamed"), PLINIUS_RENAMED_TRIES="1",
          PLINIUS_RENAMED_PAUSE="0")
    assert phone("pacman", "-Qqe").split() == ["other"]
    assert "pocketarch-widevine" in phone.packages()


def test_the_cleanup_waits_for_pacman_and_gives_up(phone):
    phone("pacman", "-Syu")
    lock = phone.root / "var/lib/pacman/db.lck"
    lock.write_text("")
    script = ["bash", str(PKG / "pocketarch-software/plinius-renamed")]
    env = {"PLINIUS_RENAMED_TRIES": "2", "PLINIUS_RENAMED_PAUSE": "0"}
    assert phone(*script, check=False, **env) == ""
    assert "plinius-widevine" in phone.packages()
    lock.unlink()
    phone(*script, **env)
    assert "plinius-widevine" not in phone.packages()
    assert phone(*script, **env) == ""  # nothing left to remove


def installed_dir(name):
    """The directory pacman gives the empty package NAME in its database: NAME-EPOCH:VER-REL."""
    return f"{name}-{transition_version()}"


def test_the_service_starts_while_the_empty_packages_are_there(tmp_path):
    # Its condition on a database with an empty package of the first renaming (plinius-software) or
    # of a later one alone (plinius-crypt-ramdisk), and on ones with real packages only: the real
    # plinius-software it replaced, the new name, an ALARM package with an epoch
    unit = (PKG / "pocketarch-software/plinius-renamed.service").read_text()
    pattern = re.search(r"^ConditionPathExistsGlob=/var/lib/pacman/local/(\S+)$", unit, re.M)[1]

    def met(*installed):
        local = tmp_path / str(len(list(tmp_path.iterdir())))
        local.mkdir()
        for name in installed:
            (local / name).mkdir()
        return subprocess.run(["bash", "-c", 'cd "$1" && compgen -G "$2"', "_", str(local), pattern],
                              capture_output=True, check=False).returncode == 0

    assert met(installed_dir("plinius-software"), "pocketarch-software-0.12-52")
    assert met(installed_dir("plinius-crypt-ramdisk"), "pocketarch-software-0.12-52")
    assert not met("plinius-software-0.12-42")
    assert not met("pocketarch-crypt-ramdisk-0.1-22", "pocketarch-gtk3-1:3.24.52-2", "glib2-2.88.1-1")


@pytest.mark.parametrize("present,starts", [("empty", True), ("later", True), ("several", True),
                                            ("old", False), ("none", False)])
def test_the_install_script_starts_the_cleanup(tmp_path, present, starts):
    # The real scriptlet, its absolute paths moved into tmp_path, systemctl a stand-in that logs
    local = tmp_path / "var/lib/pacman/local"
    local.mkdir(parents=True)
    (tmp_path / "run/systemd/system").mkdir(parents=True)
    (tmp_path / "usr/lib/systemd/system").mkdir(parents=True)
    (tmp_path / "usr/lib/systemd/system/plinius-renamed.service").write_text("")
    # The empty plinius-software of the first renaming; the one of a later renaming alone, after the
    # first ones were removed; several at once
    if present in ("empty", "several"):
        (local / installed_dir("plinius-software")).mkdir()
    if present in ("later", "several"):
        (local / installed_dir("plinius-crypt-ramdisk")).mkdir()
    if present == "old":
        (local / "plinius-software-0.12-42").mkdir()
    text = (PKG / "pocketarch-transition/pocketarch-transition.install").read_text()
    text = re.sub(r"(?<=[ >])(?=/(run|usr/lib/systemd|var/lib/pacman)/)", str(tmp_path), text)
    script = tmp_path / "transition.install"
    script.write_text(text)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "systemctl").write_text(f'#!/bin/bash\necho "$*" >> {tmp_path}/calls\n')
    (bin_ / "systemctl").chmod(0o755)
    subprocess.run(["bash", "-c", 'source "$1"; post_upgrade', "_", str(script)], check=True,
                   env={"PATH": f"{bin_}:/usr/bin:/bin"})
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    assert ("start --no-block plinius-renamed.service" in calls) is starts
    assert (tmp_path / "run/plinius-renamed").exists() is starts
