# plinius-repo-rename and the install script of pocketarch-software that runs it: our repo is
# [pocketarch] (it was [plinius]), and the AUR is off unless the owner turns it on. pacman.conf
# gets the section renamed, the sync database moves to the new name; [aur] is dropped once (on
# the update to 0.12-45 and a new installation), never again later. Our old address
# (plinius.cais.de/repo) moves to repo.pocketarch.eu in the same channel, any other server stays.
# A second run changes nothing. pacman.conf and the database directory are in tmp_path (PLINIUS_PACMAN_CONF,
# PLINIUS_PACMAN_DB); chown is a stub.

import subprocess

import pytest

from conftest import PKG

SCRIPT = PKG / "pocketarch-software" / "plinius-repo-rename"
INSTALL = PKG / "pocketarch-software" / "pocketarch-software.install"

# As mkimage.sh wrote it before the renaming, on ALARM's pacman.conf
OLD = """\
[options]
DisableSandboxFilesystem
HoldPkg     = pacman glibc
Architecture = aarch64

[plinius]
SigLevel = Required
Server = https://plinius.example.org/repo/beta/aarch64

[core]
Include = /etc/pacman.d/mirrorlist

[extra]
Include = /etc/pacman.d/mirrorlist

[alarm]
Include = /etc/pacman.d/mirrorlist

[aur]
Include = /etc/pacman.d/mirrorlist
"""

NEW = """\
[options]
DisableSandboxFilesystem
HoldPkg     = pacman glibc
Architecture = aarch64

[pocketarch]
SigLevel = Required
Server = https://plinius.example.org/repo/beta/aarch64

[core]
Include = /etc/pacman.d/mirrorlist

[extra]
Include = /etc/pacman.d/mirrorlist

[alarm]
Include = /etc/pacman.d/mirrorlist

"""


@pytest.fixture
def rename(tmp_path, fake_bin):
    fake_bin.stub("chown")
    conf = tmp_path / "etc" / "pacman.conf"
    conf.parent.mkdir()
    conf.write_text(OLD)
    conf.chmod(0o640)
    sync = tmp_path / "db" / "sync"
    sync.mkdir(parents=True)
    for name, content in (("plinius.db", "our database"), ("plinius.db.sig", "its signature"),
                          ("aur.db", "aur"), ("core.db", "core")):
        (sync / name).write_text(content)

    def run(*args, **env):
        r = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=30,
                           env=fake_bin.env(isolated=True, PLINIUS_PACMAN_CONF=conf,
                                            PLINIUS_PACMAN_DB=f"{tmp_path}/db/", **env))
        assert r.returncode == 0, r.stderr
        return r
    run.conf, run.sync, run.bin = conf, sync, fake_bin
    return run


def files(directory):
    return {p.name: p.read_text() for p in directory.iterdir()}


def test_renames_the_section_drops_aur_and_moves_the_database(rename):
    r = rename("--drop-aur")
    assert rename.conf.read_text() == NEW
    assert r.stdout == (f"plinius-repo-rename: {rename.conf}: [plinius] is [pocketarch] now\n"
                        f"plinius-repo-rename: {rename.conf}: [aur] dropped\n")
    assert rename.conf.stat().st_mode & 0o777 == 0o640
    assert not list(rename.conf.parent.glob(".pacman.conf.*"))
    [chown] = rename.bin.calls("chown")
    assert chown[0] == f"--reference={rename.conf}"
    # The same file under the new name: its signature is over the content
    assert files(rename.sync) == {"pocketarch.db": "our database", "pocketarch.db.sig": "its signature",
                                  "core.db": "core"}


def test_a_second_run_changes_nothing(rename):
    rename("--drop-aur")
    before = rename.conf.stat().st_mtime_ns
    r = rename("--drop-aur")
    assert r.stdout == ""
    assert rename.conf.read_text() == NEW and rename.conf.stat().st_mtime_ns == before
    assert files(rename.sync) == {"pocketarch.db": "our database", "pocketarch.db.sig": "its signature",
                                  "core.db": "core"}
    assert len(rename.bin.calls("chown")) == 1


def test_without_drop_aur_the_aur_stays(rename):
    # Turned on by the owner (plinius-pkg aur-enable): later updates leave it alone
    r = rename()
    assert rename.conf.read_text() == NEW + "[aur]\nInclude = /etc/pacman.d/mirrorlist\n"
    assert r.stdout == f"plinius-repo-rename: {rename.conf}: [plinius] is [pocketarch] now\n"
    assert files(rename.sync) == {"pocketarch.db": "our database", "pocketarch.db.sig": "its signature",
                                  "aur.db": "aur", "core.db": "core"}
    assert rename().stdout == ""


def test_usage(rename, tmp_path):
    r = subprocess.run(["bash", str(SCRIPT), "--all"], capture_output=True, text=True,
                       env=rename.bin.env(isolated=True, PLINIUS_PACMAN_CONF=rename.conf,
                                          PLINIUS_PACMAN_DB=f"{tmp_path}/db/"))
    assert r.returncode == 2 and "usage: plinius-repo-rename [--drop-aur]" in r.stderr
    assert rename.conf.read_text() == OLD


def test_a_pocketarch_section_already_there_wins(rename):
    # pacman refuses a repo named twice: [plinius] goes, [pocketarch] stays as it is
    rename.conf.write_text("[pocketarch]\nServer = https://new.example/$arch\n[plinius]\n"
                           "Server = https://old.example/$arch\n[core]\nInclude = m\n")
    (rename.sync / "pocketarch.db").write_text("the new database")
    rename("--drop-aur")
    assert rename.conf.read_text() == "[pocketarch]\nServer = https://new.example/$arch\n[core]\nInclude = m\n"
    # A database and its signature only move together: no old signature next to the new database
    assert files(rename.sync) == {"pocketarch.db": "the new database", "core.db": "core"}


def test_a_database_without_signature_moves_alone(rename):
    (rename.sync / "plinius.db.sig").unlink()
    (rename.sync / "plinius.files").write_text("its files")
    rename("--drop-aur")
    assert files(rename.sync) == {"pocketarch.db": "our database", "pocketarch.files": "its files",
                                  "core.db": "core"}


def test_only_aur_to_drop(rename):
    # An image of mkimage.sh from now: [pocketarch] there, ALARM's pacman.conf brought [aur]
    rename.conf.write_text(NEW + "[aur]\nInclude = /etc/pacman.d/mirrorlist\n")
    for f in ("plinius.db", "plinius.db.sig"):
        (rename.sync / f).unlink()
    assert rename("--drop-aur").stdout == f"plinius-repo-rename: {rename.conf}: [aur] dropped\n"
    assert rename.conf.read_text() == NEW
    assert files(rename.sync) == {"core.db": "core"}


# pacman.conf of a phone on our old address, in the channel given
def on_old_address(path, scheme="https"):
    return NEW.replace("https://plinius.example.org/repo/beta/aarch64", f"{scheme}://plinius.cais.de/repo/{path}")


@pytest.mark.parametrize("scheme", ["https", "http"])
@pytest.mark.parametrize("path, moved", [
    ("beta/aarch64", "beta/aarch64"),
    ("aarch64", "aarch64"),          # stable
    ("beta/$arch", "beta/$arch"),
])
def test_our_old_address_moves_in_the_same_channel(rename, scheme, path, moved):
    rename.conf.write_text(on_old_address(path, scheme))
    r = rename()
    assert r.stdout == f"plinius-repo-rename: {rename.conf}: [pocketarch] is on repo.pocketarch.eu now\n"
    assert rename.conf.read_text() == NEW.replace("https://plinius.example.org/repo/beta/aarch64",
                                                  f"https://repo.pocketarch.eu/{moved}")
    assert rename.conf.stat().st_mode & 0o777 == 0o640
    assert rename().stdout == ""


def test_renamed_and_moved_in_one_run(rename):
    # A phone that has neither step yet: both in one rewrite of pacman.conf
    rename.conf.write_text(OLD.replace("https://plinius.example.org/repo/", "https://plinius.cais.de/repo/"))
    r = rename("--drop-aur")
    assert r.stdout == (f"plinius-repo-rename: {rename.conf}: [plinius] is [pocketarch] now\n"
                        f"plinius-repo-rename: {rename.conf}: [aur] dropped\n"
                        f"plinius-repo-rename: {rename.conf}: [pocketarch] is on repo.pocketarch.eu now\n")
    assert rename.conf.read_text() == NEW.replace("https://plinius.example.org/repo/", "https://repo.pocketarch.eu/")
    assert len(rename.bin.calls("chown")) == 1


@pytest.mark.parametrize("conf", [
    # Another server (a project of its own) and names that only look like ours
    "[pocketarch]\nServer = https://plinius.example.org/repo/aarch64\n",
    "[pocketarch]\nServer = https://pliniusXcais.de/repo/aarch64\n",
    "[pocketarch]\nServer = https://plinius.cais.de.example/repo/aarch64\n",
    "[pocketarch]\nServer = https://plinius.cais.de/images/aarch64\n",
    # Our address outside our section, and in a comment
    "[pocketarch]\nServer = https://repo.pocketarch.eu/aarch64\n[mine]\nServer = https://plinius.cais.de/repo/aarch64\n",
    "[pocketarch]\n#Server = https://plinius.cais.de/repo/aarch64\nServer = https://repo.pocketarch.eu/aarch64\n",
])
def test_other_servers_stay(rename, conf):
    rename.conf.write_text(conf)
    assert rename().stdout == ""
    assert rename.conf.read_text() == conf


def test_without_pacman_conf(rename):
    rename.conf.unlink()
    assert rename().stdout == ""
    assert "plinius.db" in files(rename.sync)


def test_database_path_from_pacman_conf(rename, tmp_path):
    # On the phone: DBPath as pacman-conf reads it
    rename.bin.stub("pacman-conf", f'[ "$*" = "--config {rename.conf} DBPath" ] || exit 1; echo "{tmp_path}/db/"')
    r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, timeout=30,
                       env=rename.bin.env(isolated=True, PLINIUS_PACMAN_CONF=rename.conf))
    assert r.returncode == 0, r.stderr
    assert "pocketarch.db" in files(rename.sync)


# vercmp as pacman's: -1, 0 or 1 (enough for pkgver-pkgrel without epoch)
VERCMP = 'if [ "$1" = "$2" ]; then echo 0; elif [ "$(printf "%s\\n%s\\n" "$1" "$2" | sort -V | head -1)" = "$1" ]; then echo -1; else echo 1; fi'


@pytest.mark.parametrize("func, args, installed, flag", [
    ("post_install", ["0.12-45"], None, "--drop-aur"),            # a new installation
    ("post_upgrade", ["0.12-45", "0.12-44"], None, "--drop-aur"),  # the update that brings the switch
    ("post_upgrade", ["0.12-46", "0.12-45"], None, ""),            # later: the owner's choice stays
    ("post_upgrade", ["0.12-45", "0.12-45"], None, ""),            # reinstalled
    # Renamed from plinius-software (pocketarch-transition): an update from the old version
    ("post_install", ["0.12-46"], "plinius-software-0.12-44", "--drop-aur"),
    ("post_install", ["0.12-46"], "plinius-software-0.12-45", ""),
    # The empty transition package under the old name is no version of ours
    ("post_install", ["0.12-46"], "plinius-software-1:1-2", "--drop-aur"),
    ("post_install", ["0.12-46"], "plinius-software-extra-0.1-1", "--drop-aur"),
])
def test_install_script_drops_the_aur_once_and_never_fails(tmp_path, fake_bin, func, args, installed, flag):
    # A failure holds no update back: plinius-pkg reads the old name as well
    tool = fake_bin.stub("plinius-repo-rename", 'echo "ran $*" >> "$LOG"; exit 1')
    fake_bin.stub("vercmp", VERCMP)
    text = INSTALL.read_text()
    assert text.count("/usr/lib/plinius-software/plinius-repo-rename") == 3
    script = tmp_path / "pocketarch-software.install"
    local = tmp_path / "local"
    local.mkdir()
    if installed:
        (local / installed).mkdir()
    assert "/var/lib/pacman/local/" in text
    # The Flathub step (test_apps_flathub_opt_in.py) never reaches the real system
    opt_in = fake_bin.stub("pocketarch-flathub-opt-in")
    # The mirrorlist (test_apps_https_mirrors.py) neither
    mirrors = fake_bin.stub("pocketarch-https-mirrors")
    script.write_text(text.replace("/usr/lib/plinius-software/plinius-repo-rename", str(tool))
                      .replace("/usr/lib/plinius-software/pocketarch-https-mirrors", str(mirrors))
                      .replace("/usr/share/libalpm/scripts/pocketarch-flathub-opt-in", str(opt_in))
                      .replace("/var/lib/pacman/local/", f"{local}/"))
    log = tmp_path / "log"
    r = subprocess.run(["bash", "-c", f'set -e; . "{script}"; {func} {" ".join(args)}'], capture_output=True,
                       text=True, env=fake_bin.env(isolated=True, LOG=log))
    assert r.returncode == 0, r.stderr
    assert log.read_text() == f"ran {flag}\n"
