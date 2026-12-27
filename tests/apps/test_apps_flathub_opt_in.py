# pocketarch-flathub-opt-in (pkgbuilds/pocketarch-software), its pacman hook and the install script
# that runs it once: Flathub stays off until the owner turns it on in Settings (plinius-pkg
# flathub-enable). The remote file Arch's flatpak brings goes after every install and upgrade that
# brings it; with --remote a flathub remote that came from that file goes too, unless its catalog
# was fetched, anything is installed from it or FuriHub is on.
#
# The remote file and flatpak's directory are in tmp_path; flatpak is a stub that logs its calls.

import subprocess

import pytest

from conftest import PKG

SOFTWARE = PKG / "pocketarch-software"
SCRIPT = SOFTWARE / "pocketarch-flathub-opt-in"
HOOK = SOFTWARE / "pocketarch-flathub-opt-in.hook"
INSTALL = SOFTWARE / "pocketarch-software.install"
INSTALLED = "/usr/share/libalpm/scripts/pocketarch-flathub-opt-in"

# flatpak's repository config after it took Arch's remote file, as on a phone
CONFIG = """\
[core]
repo_version=1
mode=bare-user-only
min-free-space-size=500MB
xa.applied-remotes=flathub;

[remote "flathub"]
url=https://dl.flathub.org/repo/
xa.title=Flathub
gpg-verify=true
"""

FLATPAK = """
case "$1" in
	remotes) [ -z "${REMOTES_RC:-}" ] || exit "$REMOTES_RC"; printf '%s\\n' ${REMOTES-flathub} ;;
	list) [ -z "${LIST_RC:-}" ] || exit "$LIST_RC"; printf '%s\\n' ${ORIGINS:-} ;;
	remote-delete) exit "${DELETE_RC:-0}" ;;
esac
exit 0
"""


@pytest.fixture
def opt_in(tmp_path, fake_bin):
    remotes_d = tmp_path / "remotes.d"
    remotes_d.mkdir()
    repofile = remotes_d / "flathub.flatpakrepo"
    repofile.write_text("[Flatpak Repo]\nUrl=https://dl.flathub.org/repo/\n")
    flatpak_dir = tmp_path / "flatpak"
    (flatpak_dir / "repo").mkdir(parents=True)
    (flatpak_dir / "repo" / "config").write_text(CONFIG)
    fake_bin.stub("flatpak", FLATPAK)
    text = SCRIPT.read_text()
    for old in ("FLATPAKREPO=/usr/share/flatpak/remotes.d/flathub.flatpakrepo\n",
                "FLATPAK_DIR=/var/lib/flatpak\n"):
        assert text.count(old) == 1, f"{old!r} no longer in the script"
    copy = tmp_path / "pocketarch-flathub-opt-in"
    copy.write_text(text.replace("=/usr/share/flatpak/remotes.d/flathub.flatpakrepo", f"={repofile}")
                    .replace("=/var/lib/flatpak\n", f"={flatpak_dir}\n"))

    def run(*args, **env):
        return subprocess.run(["sh", str(copy), *args], capture_output=True, text=True, timeout=20,
                              env=fake_bin.env(isolated=True, **env))
    run.repofile, run.dir, run.bin = repofile, flatpak_dir, fake_bin
    return run


def deleted(opt_in):
    return ["remote-delete", "--system", "flathub"] in opt_in.bin.calls("flatpak")


def test_hook_removes_the_file_and_asks_flatpak_nothing(opt_in):
    r = opt_in()
    assert r.returncode == 0, r.stderr
    assert not opt_in.repofile.exists()
    assert opt_in.bin.calls("flatpak") == []
    # Again, with the file gone already
    assert opt_in().returncode == 0


def test_remote_from_the_file_without_catalog_goes(opt_in):
    r = opt_in("--remote")
    assert r.returncode == 0, r.stderr
    assert not opt_in.repofile.exists()
    assert deleted(opt_in)
    assert r.stdout == "Flathub is off until it is turned on in Settings\n"


@pytest.mark.parametrize("applied", ["xa.applied-remotes=flathub;", "xa.applied-remotes=other;flathub;"])
def test_remote_noted_among_others(opt_in, applied):
    config = opt_in.dir / "repo" / "config"
    config.write_text(CONFIG.replace("xa.applied-remotes=flathub;", applied))
    assert opt_in("--remote").returncode == 0
    assert deleted(opt_in)


@pytest.mark.parametrize("applied", [None, "xa.applied-remotes=", "xa.applied-remotes=myflathub;",
                                     "xa.applied-remotes=flathub-beta;", "#xa.applied-remotes=flathub;"])
def test_remote_added_otherwise_stays(opt_in, applied):
    # Added by hand or by plinius-pkg before Arch's flatpak brought the file: not from there
    config = opt_in.dir / "repo" / "config"
    lines = CONFIG.replace("xa.applied-remotes=flathub;\n", f"{applied}\n" if applied is not None else "")
    config.write_text(lines)
    assert opt_in("--remote").returncode == 0
    assert opt_in.bin.calls("flatpak") == []
    assert not opt_in.repofile.exists()


def test_without_repository_flatpak_is_not_asked(opt_in):
    # Asking flatpak would create the repository and take the remote file
    (opt_in.dir / "repo" / "config").unlink()
    assert opt_in("--remote").returncode == 0
    assert opt_in.bin.calls("flatpak") == []


def test_turned_on_in_settings_stays(opt_in):
    # plinius-pkg flathub-enable fetched the catalog
    (opt_in.dir / "appstream" / "flathub" / "aarch64").mkdir(parents=True)
    assert opt_in("--remote").returncode == 0
    assert opt_in.bin.calls("flatpak") == []


@pytest.mark.parametrize("env", [
    {"ORIGINS": "flathub"},                # an app or runtime from it
    {"ORIGINS": "furihub flathub"},
    {"REMOTES": "flathub furihub"},        # FuriHub takes its runtimes from Flathub
    {"REMOTES": "furihub"},                # no flathub remote (any more)
    {"REMOTES": ""},
    {"REMOTES_RC": "1"},                   # flatpak cannot tell: nothing is changed
    {"LIST_RC": "1"},
])
def test_remote_in_use_or_unknown_stays(opt_in, env):
    r = opt_in("--remote", **env)
    assert r.returncode == 0, r.stderr
    assert not deleted(opt_in)
    assert not opt_in.repofile.exists()


def test_other_origins_do_not_count(opt_in):
    assert opt_in("--remote", ORIGINS="furihub flathub-beta").returncode == 0
    assert deleted(opt_in)


def test_failed_removal_is_reported_and_holds_nothing_back(opt_in):
    r = opt_in("--remote", DELETE_RC="1")
    assert r.returncode == 0
    assert deleted(opt_in)
    assert r.stdout == ""
    assert r.stderr == "pocketarch-flathub-opt-in: could not remove the remote flathub\n"


def test_without_flatpak(opt_in):
    (opt_in.bin.path / "flatpak").unlink()
    r = opt_in("--remote")
    assert r.returncode == 0, r.stderr
    assert not opt_in.repofile.exists()


def test_hook_runs_whenever_the_file_comes():
    hook = HOOK.read_text().splitlines()
    assert "Type = Path" in hook
    assert {line for line in hook if line.startswith("Operation")} == {"Operation = Install",
                                                                      "Operation = Upgrade"}
    assert [line for line in hook if line.startswith("Target")] == [
        "Target = usr/share/flatpak/remotes.d/flathub.flatpakrepo"]
    assert "When = PostTransaction" in hook
    assert f"Exec = {INSTALLED}" in hook
    # Not with --remote: a remote the owner made by hand later is theirs
    assert not any("--remote" in line for line in hook if line.startswith("Exec"))
    pkgbuild = (SOFTWARE / "PKGBUILD").read_text()
    assert 'install -Dm755 pocketarch-flathub-opt-in -t "$pkgdir/usr/share/libalpm/scripts"' in pkgbuild
    assert 'install -Dm644 pocketarch-flathub-opt-in.hook -t "$pkgdir/usr/share/libalpm/hooks"' in pkgbuild


# vercmp as pacman's: -1, 0 or 1 (enough for pkgver-pkgrel without epoch)
VERCMP = ('if [ "$1" = "$2" ]; then echo 0; elif [ "$(printf "%s\\n%s\\n" "$1" "$2" | sort -V | head -1)"'
          ' = "$1" ]; then echo -1; else echo 1; fi')


@pytest.mark.parametrize("func, args, installed, runs", [
    ("post_install", ["0.12-53"], None, True),             # a new installation
    ("post_upgrade", ["0.12-53", "0.12-52"], None, True),  # the update that brings the hook
    ("post_upgrade", ["0.12-53", "0.12-44"], None, True),
    ("post_upgrade", ["0.12-54", "0.12-53"], None, False),  # later: the owner's choice stays
    ("post_upgrade", ["0.12-53", "0.12-53"], None, False),  # reinstalled
    # Renamed from plinius-software (pocketarch-transition): an update from the old version
    ("post_install", ["0.12-53"], "plinius-software-0.12-44", True),
])
def test_install_script_removes_the_remote_once_and_never_fails(tmp_path, fake_bin, func, args,
                                                               installed, runs):
    tool = fake_bin.stub("pocketarch-flathub-opt-in", 'echo "ran $*" >> "$LOG"; exit 1')
    rename = fake_bin.stub("plinius-repo-rename")
    mirrors = fake_bin.stub("pocketarch-https-mirrors")
    fake_bin.stub("vercmp", VERCMP)
    text = INSTALL.read_text()
    assert text.count(INSTALLED + " --remote || true") == 2
    local = tmp_path / "local"
    local.mkdir()
    if installed:
        (local / installed).mkdir()
    script = tmp_path / "pocketarch-software.install"
    script.write_text(text.replace(INSTALLED, str(tool))
                      .replace("/usr/lib/plinius-software/plinius-repo-rename", str(rename))
                      .replace("/usr/lib/plinius-software/pocketarch-https-mirrors", str(mirrors))
                      .replace("/var/lib/pacman/local/", f"{local}/"))
    log = tmp_path / "log"
    r = subprocess.run(["bash", "-c", f'set -e; . "{script}"; {func} {" ".join(args)}'],
                       capture_output=True, text=True, env=fake_bin.env(isolated=True, LOG=log))
    assert r.returncode == 0, r.stderr
    assert (log.read_text() if log.exists() else "") == ("ran --remote\n" if runs else "")
