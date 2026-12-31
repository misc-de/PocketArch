# plinius-pkg (pkgbuilds/pocketarch-software): the root helper's checks and decisions, tested as
# single functions (its top level needs root and starts a system unit): package name check,
# exit code mapping of failed pacman runs, the --overwrite rule for stray files, the channel
# switch in pacman.conf, the battery rule, the lock and the install order.
#
# Every program is a stub on an isolated PATH; the fixed system paths are replaced by paths
# in tmp_path before the functions are sourced.

import fcntl
import os
import re
import shutil
import stat
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import PKG, bash_functions

SCRIPT = PKG / "pocketarch-software" / "plinius-pkg"


def functions(*names, replace=None):
    code = bash_functions(SCRIPT, "die", *names)
    for old, new in (replace or {}).items():
        assert old in code, f"{old} no longer in plinius-pkg"
        code = code.replace(old, str(new))
    return code


@pytest.fixture
def bash(fake_bin, tmp_path):
    def run(code, *args, **env):
        prelude = (f"set -euo pipefail\nRUN={tmp_path}\nOUT={tmp_path}/pacman.out\n"
                   "SANDBOX=()\nMIN_BATTERY=10\n")
        return subprocess.run(["bash", "-c", prelude + code, "plinius-pkg", *args],
                              env=fake_bin.env(isolated=True, **env), capture_output=True, text=True)
    return run


# --- Package names ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["glibc", "gtk4", "lib32-foo", "xorg-server", "python-gobject",
                                  "c++utilities", "foo@bar", "_x", "0ad", "linux-firmware.x"])
def test_valid_package_names(bash, name):
    assert bash(functions("check_pkgnames") + 'check_pkgnames "$@"', "glibc", name).returncode == 0


@pytest.mark.parametrize("name", ["-Syu", "--overwrite=*", "Glibc", "a b", "", "x\ny", "../etc",
                                  ".hidden", "foo/bar", "foo;rm", "füß", "-"])
def test_invalid_package_names_are_refused(bash, name):
    r = bash(functions("check_pkgnames") + 'check_pkgnames "$@"; echo passed', "glibc", name)
    assert r.returncode == 1 and "passed" not in r.stdout
    assert "invalid package name" in r.stderr


# --- Exit code of a failed pacman run --------------------------------------------------------

@pytest.mark.parametrize("output, code", [
    (":: pocketarch-freigabe-5-1 and glibc-2.45-1 are in conflict\n", 8),
    (":: glibc-2.45-1 and pocketarch-freigabe-5-1 are in conflict\n", 8),
    (":: foo-1-1 and bar-2-1 are in conflict\n", 1),
    ("error: failed retrieving file 'x.pkg.tar.zst' from mirror : The requested URL returned error: 404\n", 4),
    ("error: failed to commit transaction (conflicting files)\n", 1),
    ("", 1),
])
def test_classify(bash, tmp_path, output, code):
    (tmp_path / "pacman.out").write_text(output)
    r = bash(functions("held", "classify") + "classify")
    assert r.returncode == code


# --- Stray files in the way of our packages ----------------------------------------------------

PACMAN_FILES = """
case "$1" in
	-Slq) [ "$2" = "$REPO" ] && printf '%s\\n' muga pocketarch-software; exit 0 ;;
	-Qqo) case "$2" in /usr/owned*) echo other; exit 0 ;; esac; exit 1 ;;
esac
exit 2
"""


@pytest.fixture
def stray(bash, fake_bin, tmp_path):
    fake_bin.stub("pacman", PACMAN_FILES)
    conf = tmp_path / "pacman.conf"
    conf.write_text("[pocketarch]\nServer = https://plinius.example/repo/$arch\n")

    def run(output, repo="pocketarch"):
        (tmp_path / "pacman.out").write_text(output)
        return bash(functions("own_repo", "stray_overwrites", replace={"/etc/pacman.conf": conf})
                    + "stray_overwrites", REPO=repo)
    return run


@pytest.mark.parametrize("old_name", [False, True])
def test_stray_files_of_our_packages_get_overwrite_options(stray, tmp_path, old_name):
    if old_name:  # before plinius-repo-rename: the packages of our repo under its old name
        (tmp_path / "pacman.conf").write_text("[plinius]\nServer = https://plinius.example/repo/$arch\n")
    r = stray("error: failed to commit transaction (conflicting files)\n"
              "muga: /usr/lib/python3.14/site-packages/muga/panorama.py exists in filesystem\n"
              "pocketarch-software: /usr/share/plinius-software/old file.txt exists in filesystem\n"
              "Errors occurred, no packages were upgraded.\n", "plinius" if old_name else "pocketarch")
    assert r.returncode == 0
    assert r.stdout.splitlines() == ["--overwrite=usr/lib/python3.14/site-packages/muga/panorama.py",
                                     "--overwrite=usr/share/plinius-software/old file.txt"]


@pytest.mark.parametrize("line", [
    "glibc: /usr/lib/libc.so.6 exists in filesystem",                  # not a package of ours
    "muga: /usr/owned/file exists in filesystem",                      # another package owns it
    "muga: /usr/lib/muga/a.py exists in filesystem (owned by other)",  # pacman says so itself
    "muga: /usr/lib/muga/*.py exists in filesystem",                   # would be a pattern
    "muga: /usr/lib/muga/[a].py exists in filesystem",
    "muga: relative/path exists in filesystem",
])
def test_stray_files_refused_when_anything_else_is_in_the_way(stray, line):
    r = stray(f"muga: /usr/lib/muga/ok.py exists in filesystem\n{line}\n")
    assert r.returncode != 0 and r.stdout == ""


def test_stray_files_none(stray):
    assert stray("error: something else\n").returncode != 0


# --- Channel switch in pacman.conf -----------------------------------------------------------

CONF = """\
[options]
HoldPkg = pacman glibc
[core]
Server = https://mirror.example/core/beta/aarch64
[pocketarch]
SigLevel = Required DatabaseOptional
Server = https://plinius.example/repo/$arch
#Server = https://old.example/repo/$arch
[extra]
Server = https://mirror.example/$arch/extra
"""


@pytest.fixture
def channel(bash, fake_bin, tmp_path):
    fake_bin.stub("chown")
    conf = tmp_path / "etc" / "pacman.conf"
    conf.parent.mkdir()
    conf.write_text(CONF)
    conf.chmod(0o640)
    code = functions("own_repo", "set_channel", replace={"/etc/.pacman.conf.XXXXXX": tmp_path / "etc" / ".pacman.conf.XXXXXX",
                                             "/etc/pacman.conf": conf})

    def run(want):
        return bash(code + f"set_channel {want}")
    return conf, run


def test_channel_beta_and_back(channel):
    conf, run = channel
    r = run("beta")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "Server = https://plinius.example/repo/beta/$arch\n"
    assert conf.read_text() == CONF.replace("Server = https://plinius.example/repo/$arch",
                                            "Server = https://plinius.example/repo/beta/$arch")
    # Twice beta stays beta
    assert run("beta").returncode == 0
    assert "beta/beta" not in conf.read_text()
    assert run("stable").returncode == 0
    assert conf.read_text() == CONF
    assert run("stable").returncode == 0
    assert conf.read_text() == CONF
    assert conf.stat().st_mode & 0o777 == 0o640
    assert not list(conf.parent.glob(".pacman.conf.*"))


@pytest.mark.parametrize("name", ["pocketarch", "plinius"])
def test_channel_rewrites_every_server_line_of_our_repo_only(channel, name):
    # plinius: the section's old name, until plinius-repo-rename renamed it
    conf, run = channel
    conf.write_text(f"[{name}]\n  Server=https://a.example/r/aarch64  \nServer = https://b.example/r/$arch\n"
                    "Include = /etc/pacman.d/mirrorlist\n[other]\nServer = https://c.example/x/$arch\n")
    r = run("beta")
    assert r.returncode == 0
    assert r.stdout == "Server = https://a.example/r/beta/aarch64\nServer = https://b.example/r/beta/$arch\n"
    assert conf.read_text() == (f"[{name}]\nServer = https://a.example/r/beta/aarch64\n"
                                "Server = https://b.example/r/beta/$arch\n"
                                "Include = /etc/pacman.d/mirrorlist\n[other]\nServer = https://c.example/x/$arch\n")


def test_channel_without_our_section_or_server_changes_nothing(channel):
    conf, run = channel
    conf.write_text("[core]\nServer = https://x/$arch\n")
    r = run("beta")
    assert r.returncode == 1 and "no repo [pocketarch]" in r.stderr
    conf.write_text("[pocketarch]\nSigLevel = Never\n[core]\nServer = https://x/$arch\n")
    r = run("beta")
    assert r.returncode == 1 and "no Server line in the [pocketarch] section" in r.stderr
    assert conf.read_text() == "[pocketarch]\nSigLevel = Never\n[core]\nServer = https://x/$arch\n"
    assert not list(conf.parent.glob(".pacman.conf.*"))


# --- The AUR on and off in pacman.conf ------------------------------------------------------------

@pytest.fixture
def aur(bash, fake_bin, tmp_path):
    fake_bin.stub("chown")
    conf = tmp_path / "etc" / "pacman.conf"
    conf.parent.mkdir()
    conf.write_text(CONF)
    conf.chmod(0o640)
    sync = tmp_path / "db" / "sync"
    sync.mkdir(parents=True)
    fake_bin.stub("pacman-conf", f'[ "$1" = DBPath ] && echo "{tmp_path}/db/"')
    code = functions("set_aur", replace={"/etc/.pacman.conf.XXXXXX": tmp_path / "etc" / ".pacman.conf.XXXXXX",
                                         "/etc/pacman.conf": conf})

    def run(state):
        r = bash(code + f"set_aur {state}")
        assert r.returncode == 0, r.stderr
        return r
    run.conf, run.sync = conf, sync
    return run


def test_aur_on_and_off(aur):
    aur("on")
    assert aur.conf.read_text() == CONF + "\n[aur]\nInclude = /etc/pacman.d/mirrorlist\n"
    assert aur.conf.stat().st_mode & 0o777 == 0o640
    # Twice on is once on
    aur("on")
    assert aur.conf.read_text().count("[aur]") == 1
    (aur.sync / "aur.db").write_text("its database")
    (aur.sync / "core.db").write_text("core")
    aur("off")
    assert aur.conf.read_text() == CONF
    assert sorted(p.name for p in aur.sync.iterdir()) == ["core.db"]
    assert not list(aur.conf.parent.glob(".pacman.conf.*"))


def test_aur_off_and_on_again_piles_up_no_blank_lines(aur):
    # As in ALARM's pacman.conf: a blank line between the sections, [aur] last
    aur.conf.write_text("[core]\nInclude = m\n\n[alarm]\nInclude = m\n\n[aur]\nInclude = m\n\n")
    aur("off")
    assert aur.conf.read_text() == "[core]\nInclude = m\n\n[alarm]\nInclude = m\n"
    for _ in range(3):
        aur("on")
        aur("off")
    assert aur.conf.read_text() == "[core]\nInclude = m\n\n[alarm]\nInclude = m\n"
    aur("on")
    assert aur.conf.read_text() == "[core]\nInclude = m\n\n[alarm]\nInclude = m\n\n[aur]\nInclude = /etc/pacman.d/mirrorlist\n"


def test_aur_without_pacman_conf(bash, fake_bin, tmp_path):
    code = functions("set_aur", replace={"/etc/.pacman.conf.XXXXXX": tmp_path / ".pacman.conf.XXXXXX",
                                         "/etc/pacman.conf": tmp_path / "none"})
    r = bash(code + "set_aur on")
    assert r.returncode == 1 and "cannot read" in r.stderr
    assert not list(tmp_path.glob(".pacman.conf.*"))


@pytest.mark.parametrize("text, name", [
    ("[pocketarch]\nServer = x\n", "pocketarch"),
    ("[plinius]\nServer = x\n", "plinius"),                       # not renamed yet
    ("[plinius]\nServer = x\n[pocketarch]\nServer = x\n", "pocketarch"),
    ("[core]\nServer = x\n", "pocketarch"),                       # none: the name it should have
])
def test_own_repo(bash, tmp_path, text, name):
    conf = tmp_path / "pacman.conf"
    conf.write_text(text)
    r = bash(functions("own_repo", replace={"/etc/pacman.conf": conf}) + "own_repo")
    assert r.returncode == 0 and r.stdout == name + "\n"


# --- Battery rule ------------------------------------------------------------------------------

@pytest.fixture
def battery(bash, tmp_path):
    supplies = tmp_path / "power_supply"
    supplies.mkdir()
    code = functions("battery_ok", replace={"/sys/class/power_supply": supplies})

    def supply(name, **values):
        d = supplies / name
        d.mkdir()
        for key, value in values.items():
            (d / key).write_text(f"{value}\n")

    def ok():
        return bash(code + "battery_ok").returncode == 0
    return supply, ok


def test_battery_limit_is_ten_percent():
    # The tests below set MIN_BATTERY themselves; the script itself must say 10
    assert re.search(r"^MIN_BATTERY=10$", SCRIPT.read_text(), re.M)


def test_battery_ok_without_any_supply(battery):
    _supply, ok = battery
    assert ok()


@pytest.mark.parametrize("supplies, expected", [
    ({"battery": {"type": "Battery", "capacity": 9, "status": "Discharging"}}, False),
    ({"battery": {"type": "Battery", "capacity": 10, "status": "Discharging"}}, True),
    ({"battery": {"type": "Battery", "capacity": 5, "status": "Charging"}}, True),
    ({"battery": {"type": "Battery", "capacity": 5, "status": "Discharging"},
      "ac": {"type": "Mains", "online": 1}}, True),
    ({"battery": {"type": "Battery", "capacity": 5, "status": "Discharging"},
      "usb": {"type": "USB", "online": 0}}, False),
    ({"battery": {"type": "Battery", "capacity": 5, "status": "Not charging"},
      "usb": {"type": "USB", "online": 1}}, True),
    ({"b1": {"type": "Battery", "capacity": 90, "status": "Discharging"},
      "b2": {"type": "Battery", "capacity": 9, "status": "Discharging"}}, False),
    ({"battery": {"type": "Battery", "status": "Discharging"}}, True),  # capacity unreadable
])
def test_battery_rule(battery, supplies, expected):
    supply, ok = battery
    for name, values in supplies.items():
        supply(name, **values)
    assert ok() is expected


# --- Lock -------------------------------------------------------------------------------------

def proc_tree(root, *processes):
    """A /proc with (PID, program file, real UID, effective UID) each"""
    for pid, exe, ruid, euid in processes:
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "exe").symlink_to(exe)
        (d / "status").write_text(f"Name:\tpacman\nPid:\t{pid}\nUid:\t{ruid}\t{euid}\t{euid}\t{euid}\n")
    root.mkdir(exist_ok=True)
    return root


@pytest.fixture
def check_lock(bash, tmp_path):
    lock = tmp_path / "db.lck"

    def run(proc="/proc", pacman="/usr/bin/pacman"):
        lock.write_text("")
        r = bash(functions("pacman_running", "check_lock", replace={
            "/var/lib/pacman/db.lck": lock, "find /proc ": f"find {proc} ", "/usr/bin/pacman": pacman})
            + "check_lock; echo go")
        if r.returncode == 0:
            assert r.stdout == "go\n" and not lock.exists()
            assert "interrupted operation" in r.stderr
        else:
            assert r.returncode == 9 and lock.exists()  # a running pacman keeps its lock
            assert "pacman is already running" in r.stderr
        return r.returncode
    return run


@pytest.mark.parametrize("exe", ["/usr/bin/pacman",
                                 "/usr/bin/pacman (deleted)"])  # while it updates itself
def test_lock_held_by_roots_pacman(check_lock, tmp_path, exe):
    assert check_lock(proc_tree(tmp_path / "proc", (7, "/usr/bin/phosh", 1000, 1000), (812, exe, 0, 0))) == 9


def test_lock_left_over(check_lock, tmp_path):
    assert check_lock(proc_tree(tmp_path / "proc", (1, "/usr/lib/systemd/systemd", 0, 0))) == 0


@pytest.mark.parametrize("process", [
    (900, "/home/user/pacman", 1000, 1000),       # any program under that name
    (900, "/usr/bin/su", 1000, 0),                # started through a link called pacman
    (900, "/usr/bin/pacman", 1000, 1000),         # a query, in Settings or a terminal
    (900, "/usr/bin/pacman-conf", 0, 0),          # reads the configuration only
], ids=lambda p: p[1].rsplit("/", 1)[1] + f"-{p[2]}")
def test_other_processes_cannot_hold_the_lock(check_lock, tmp_path, process):
    assert check_lock(proc_tree(tmp_path / "proc", process)) == 0


def test_a_program_called_pacman_does_not_block_updates(check_lock, tmp_path):
    """With the real /proc: a user's process of that name, and even of that program file"""
    pacman = tmp_path / "app" / "pacman"
    pacman.parent.mkdir()
    shutil.copy(shutil.which("sleep"), pacman)
    p = subprocess.Popen([pacman, "60"])
    try:
        while Path(f"/proc/{p.pid}/comm").read_text() != "pacman\n":
            time.sleep(0.01)
        assert check_lock(pacman=tmp_path / "other") == 0
        assert check_lock(pacman=pacman) == (9 if os.getuid() == 0 else 0)
    finally:
        p.kill()
        p.wait()


# --- One operation at a time -------------------------------------------------------------------

@pytest.fixture
def start(fake_bin, tmp_path):
    """The outer invocation, which starts the unit: systemd is a stub, the operation ends at once"""
    text = SCRIPT.read_text()
    for old, new in {"RUN=/run/plinius-pkg": f"RUN={tmp_path}/run", "/run/plinius-pkg": f"{tmp_path}/plinius-pkg",
                     "-o root -g root ": "", "/etc/locale.conf": f"{tmp_path}/none"}.items():
        assert old in text, f"{old} no longer in plinius-pkg"
        text = text.replace(old, new)
    script = tmp_path / "script"
    script.write_text(text)
    fake_bin.stub("id", "echo 0")
    fake_bin.stub("systemctl", 'case $1 in is-active) exit 3 ;; show) echo 0 ;; esac')
    fake_bin.stub("systemd-run", f'umask > "{tmp_path}/umask"; echo 0 > "{tmp_path}/run/rc"')

    def run():
        return subprocess.run(["bash", script, "upgrade"], env=fake_bin.env(isolated=True), capture_output=True,
                              text=True, timeout=30, umask=0o022)
    return run


def test_only_root_can_open_the_lock_of_an_operation(start, tmp_path):
    # As root made it before others could hold it: open to them, and held
    old = tmp_path / "plinius-pkg.lock"
    old.write_text("")
    with open(old) as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        r = start()
    assert r.returncode == 0, r.stderr
    locks = [p for p in tmp_path.glob("plinius-pkg*") if p != old]
    assert [stat.S_IMODE(p.stat().st_mode) for p in locks] == [0o600]
    # The log stays readable for the app, as does what the operation writes
    assert stat.S_IMODE((tmp_path / "run/log").stat().st_mode) == 0o644
    assert (tmp_path / "umask").read_text().strip() == "0022"


@pytest.mark.parametrize("code", [0, 6])
def test_the_end_of_an_operation_is_told_after_its_result(start, fake_bin, tmp_path, code):
    # The update notification watches the file (plinius-software, PKG_DONE) and then checks again
    assert start().returncode == 0
    argv = fake_bin.calls("systemd-run")[0]
    shell = argv[argv.index("/bin/bash"):]
    assert shell[1] == "-c" and shell[-1] == "upgrade"
    fake_bin.stub("operation", f'[ ! -e "{tmp_path}/plinius-pkg-done" ] || exit 99; exit {code}')
    subprocess.run([*shell[:4], fake_bin.path / "operation"], check=True, env=fake_bin.env(isolated=True))
    assert (tmp_path / "run/rc").read_text() == f"{code}\n"
    assert (tmp_path / "plinius-pkg-done").stat().st_size > 0
    software = (SCRIPT.parent / "plinius-software").read_text()
    assert 'PKG_DONE = "/run/plinius-pkg-done"' in software
    assert "DONE=/run/plinius-pkg-done" in SCRIPT.read_text()


def test_two_operations_do_not_start_at_once(start, tmp_path):
    assert start().returncode == 0
    (lock,) = tmp_path.glob("plinius-pkg*.lock")
    with open(lock) as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        r = start()
    assert r.returncode == 9 and "another software operation is still running" in r.stderr
    assert start().returncode == 0


# --- Install: download first, then install ----------------------------------------------------

PACMAN_INSTALL = """
[ "$1" = -Qqu ] && { printf '%s' "${QQU:-}"; exit 0; }
for a; do
	case "$a" in
		-Sw|-S) [ "$HTTP_USER_AGENT" = "Plinius Arch Linux" ] || exit 98 ;;
	esac
	case "$a" in
		-Sw) printf '%s\\n' "${SW_OUT:-}"; exit "${SW_RC:-0}" ;;
		-S) printf '%s\\n' "${S_OUT:-}"; exit "${S_RC:-0}" ;;
	esac
done
exit 0
"""


@pytest.fixture
def install(bash, fake_bin):
    fake_bin.stub("pacman", PACMAN_INSTALL)
    fake_bin.stub("systemd-inhibit", 'while [[ $1 == --* ]]; do shift; done; exec "$@"')
    fake_bin.stub("pocketarch-app-version", '[ "$*" = "ignored pacman" ] && printf "%s" "$KEPT"')
    code = "APP_VERSION=pocketarch-app-version\n" + functions("inhibit", "run", "held", "classify", "pacman_install")

    def run(*pkgs, **env):
        return bash(code + 'pacman_install "$@"', *pkgs, **env)
    return run


def test_install_downloads_before_installing(install, fake_bin):
    assert install("gnome-maps", "x").returncode == 0
    calls = fake_bin.calls("pacman")
    assert calls == [["-Qqu"],
                     ["--noconfirm", "--noprogressbar", "-Sw", "--needed", "gnome-maps", "x"],
                     ["--noconfirm", "--noprogressbar", "-S", "--needed", "gnome-maps", "x"]]
    inhibit = fake_bin.calls("systemd-inhibit")[0]
    assert "--what=sleep:shutdown" in inhibit


def test_install_refused_while_the_database_is_newer(install, fake_bin):
    r = install("gnome-maps", QQU="glibc\n")
    assert r.returncode == 3
    assert fake_bin.calls("pacman") == [["-Qqu"]]


def test_install_with_an_app_at_its_earlier_version(install, fake_bin):
    # The app is behind the database on purpose; anything else still means an outdated system
    assert install("gnome-maps", QQU="muga\n", KEPT="muga\n").returncode == 0
    assert install("gnome-maps", QQU="muga\nmuga-extra\n", KEPT="muga\n").returncode == 3


def test_install_missing_file_on_the_server_leaves_the_system_alone(install, fake_bin):
    r = install("gnome-maps", SW_RC=1, SW_OUT="error: The requested URL returned error: 404")
    assert r.returncode == 4
    assert [c[2] for c in fake_bin.calls("pacman")[1:]] == ["-Sw"]


def test_install_held_by_approval(install):
    r = install("glibc", S_RC=1, S_OUT=":: pocketarch-freigabe-5-1 and glibc-2.45-1 are in conflict")
    assert r.returncode == 8 and "held back" in r.stderr
    # Also when the download run already stops there
    r = install("glibc", SW_RC=1, SW_OUT=":: glibc-2.45-1 and pocketarch-freigabe-5-1 are in conflict")
    assert r.returncode == 8


# --- Flatpak remotes ---------------------------------------------------------------------------

FLATPAK = """
case "$1" in
	list) printf '%s\\n' ${ORIGINS:-} ;;
	remotes) printf '%s\\n' flathub furihub ;;
esac
exit 0
"""


@pytest.mark.parametrize("origins, code, deleted", [("flathub", 5, False), ("furihub", 0, True),
                                                    ("", 0, True)])
def test_remote_disable_only_without_its_apps(bash, fake_bin, origins, code, deleted):
    fake_bin.stub("flatpak", FLATPAK)
    fake_bin.stub("systemd-inhibit", 'while [[ $1 == --* ]]; do shift; done; exec "$@"')
    r = bash(functions("inhibit", "flatpak_run", "remote_enabled", "remote_disable")
             + "remote_disable flathub", ORIGINS=origins)
    assert r.returncode == code
    assert (["remote-delete", "--system", "flathub"] in fake_bin.calls("flatpak")) is deleted


# --- polkit: which commands Settings may run, each with the owner's password ---------------------

def test_polkit_actions_name_commands_of_plinius_pkg():
    actions = ET.parse(SCRIPT.parent / "org.plinius.software.policy").getroot().findall("action")
    outer = re.search(r"^\t\t(install\|remove\|.*)\) ;;$", SCRIPT.read_text(), re.M).group(1).split("|")
    langs = {"de", "es", "fr", "it", "nl", "pl", "pt", "ru"}
    argv1 = []
    for a in actions:
        cmd = a.find("annotate[@key='org.freedesktop.policykit.exec.argv1']").text
        argv1.append(cmd)
        assert a.get("id") == f"org.plinius.software.{cmd}"
        assert a.find("annotate[@key='org.freedesktop.policykit.exec.path']").text == \
            "/usr/lib/plinius-software/plinius-pkg"
        assert a.find("defaults/allow_active").text in ("auth_admin", "auth_admin_keep")
        for tag in ("description", "message"):
            assert {e.get("{http://www.w3.org/XML/1998/namespace}lang") for e in a.findall(tag)} == langs | {None}
    assert set(argv1) <= set(outer)
    assert {"aur-enable", "aur-disable"} <= set(argv1)
