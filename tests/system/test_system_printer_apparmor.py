# plinius-pdf-printer (keeps a PDF queue that is never the default next to a real printer) and
# plinius-apparmor-load (loads only the phone's own profiles), with their install scripts and
# the "expected" list GNOME Settings compares against. lpstat/lpadmin/apparmor_parser are stubs.

import os
import re
import stat
import subprocess

import pytest

from conftest import PKG, REPO
from system_helpers import call_scriptlet, rewritten_copy, run, scriptlet

PDF = PKG / "pocketarch-pdf-printer"
AA = PKG / "pocketarch-apparmor"


# --- plinius-pdf-printer ---

def printer(fake_bin, *, running=True, pdf=True, default=None, dests=("PDF",)):
    fake_bin.stub("lpstat", f'''
[ "$LC_ALL" = C ] || exit 9
case $1 in
-r) exit {0 if running else 1} ;;
-p) [ "$2" = PDF ] && exit {0 if pdf else 1}; exit 1 ;;
-d) {f'echo "system default destination: {default}"' if default else 'echo "no system default destination"'} ;;
-e) printf "%s\\n" {" ".join(dests)} ;;
esac''')
    fake_bin.stub("lpadmin")
    r = run(["sh", PDF / "plinius-pdf-printer"], fake_bin.env(isolated=True, LC_ALL="de_DE.UTF-8"))
    assert r.returncode == 0, r.stderr
    return fake_bin.calls("lpadmin")


def test_pdf_nothing_without_scheduler(fake_bin):
    assert printer(fake_bin, running=False, pdf=False) == []


def test_pdf_queue_created_and_made_default_when_alone(fake_bin):
    calls = printer(fake_bin, pdf=False, dests=())
    assert calls[0][:6] == ["-p", "PDF", "-E", "-v", "cups-pdf:/", "-m"]
    assert "printer-is-shared=false" in calls[0]
    assert calls[1:] == [["-d", "PDF"]]


def test_pdf_real_printer_replaces_pdf_as_default(fake_bin):
    assert printer(fake_bin, default="PDF", dests=("PDF", "Laser")) == [["-d", "Laser"]]


def test_pdf_real_printer_becomes_default_when_none_is_set(fake_bin):
    assert printer(fake_bin, dests=("PDF", "Office")) == [["-d", "Office"]]


def test_pdf_users_choice_of_a_real_printer_stays(fake_bin):
    assert printer(fake_bin, default="Office", dests=("PDF", "Laser", "Office")) == []


def test_pdf_stays_default_when_alone(fake_bin):
    # Nothing to change: no lpadmin, so its own write does not start the path unit again
    assert printer(fake_bin, default="PDF", dests=("PDF",)) == []


def test_pdf_similar_name_is_a_real_printer(fake_bin):
    assert printer(fake_bin, default="PDF", dests=("PDF", "PDF-Office")) == [["-d", "PDF-Office"]]


def test_pdf_install_enables_and_starts_only_on_running_system(tmp_path, fake_bin):
    fake_bin.stub("systemctl")
    run_dir = tmp_path / "run-systemd"
    script = scriptlet("pocketarch-pdf-printer", tmp_path, {"/run/systemd/system": run_dir})
    env = fake_bin.env(isolated=True)
    assert call_scriptlet(script, "post_install", env).returncode == 0
    assert fake_bin.calls("systemctl") == [
        ["enable", "plinius-pdf-printer.service", "plinius-pdf-printer.path"]]
    run_dir.mkdir()
    assert call_scriptlet(script, "post_install", env).returncode == 0
    assert fake_bin.calls("systemctl")[1:] == [
        ["enable", "plinius-pdf-printer.service", "plinius-pdf-printer.path"],
        ["start", "plinius-pdf-printer.path"], ["start", "plinius-pdf-printer.service"]]
    assert call_scriptlet(script, "pre_remove", env).returncode == 0
    assert fake_bin.calls("systemctl")[-1] == [
        "disable", "--now", "plinius-pdf-printer.path", "plinius-pdf-printer.service"]


# --- plinius-apparmor-load ---

class Loader:
    def __init__(self, tmp_path, fake_bin):
        self.tmp = tmp_path
        self.bin = fake_bin
        self.profiles = tmp_path / "profiles"
        self.profiles.mkdir()
        for name in ("plinius.a", "plinius.b", "plinius.c"):
            (self.profiles / name).write_text(f"profile {name} {{}}\n")
        (self.profiles / "subdir").mkdir()  # only files are profiles
        self.conf = tmp_path / "etc"
        self.conf.mkdir()
        self.cache = tmp_path / "cache"
        self.run_dir = tmp_path / "run"
        self.sec = tmp_path / "security"
        (self.sec / "apparmor").mkdir(parents=True)
        (self.sec / "lsm").write_text("capability,landlock,lockdown,yama,apparmor,bpf\n")
        (self.sec / "apparmor/profiles").write_text(
            "plinius.a (complain)\nlsb_release (enforce)\nplinius.b (enforce)\n")
        self.script = rewritten_copy(AA / "plinius-apparmor-load", tmp_path / "load", {
            "/usr/share/plinius-apparmor/profiles": self.profiles,
            "conf=/etc/plinius-apparmor": f"conf={self.conf}",
            "/var/cache/plinius-apparmor": self.cache,
            "/run/plinius-apparmor": self.run_dir,
            "/sys/kernel/security": self.sec,
        }, check_left=("/sys/", "=/etc", "=/var/", "=/usr/", "=/run/"))
        fake_bin.stub("apparmor_parser", 'case "${@: -1}" in *plinius.b) exit 1 ;; esac')

    def run(self, *args):
        return run(["sh", self.script, *args], self.bin.env(isolated=True))

    def loaded(self):
        return [c[-1].rsplit("/", 1)[-1] for c in self.bin.calls("apparmor_parser")]


@pytest.fixture
def loader(tmp_path, fake_bin):
    return Loader(tmp_path, fake_bin)


def test_apparmor_loads_each_profile_and_survives_a_bad_one(loader):
    r = loader.run()
    assert r.returncode == 0  # never fails the boot
    assert loader.loaded() == ["plinius.a", "plinius.b", "plinius.c"]
    assert loader.bin.calls("apparmor_parser")[0] == [
        "--replace", "--write-cache", f"--cache-loc={loader.cache}",
        str(loader.profiles / "plinius.a")]
    assert "plinius.b could not be loaded" in r.stderr and "1 profile(s) not loaded" in r.stderr
    assert loader.cache.is_dir()


def test_apparmor_complain_switch(loader):
    (loader.conf / "complain").touch()
    assert loader.run().returncode == 0
    assert all("--Complain" in c for c in loader.bin.calls("apparmor_parser"))


def test_apparmor_off_switch(loader):
    (loader.conf / "off").touch()
    r = loader.run()
    assert r.returncode == 0 and "nothing loaded" in r.stdout
    assert loader.bin.calls("apparmor_parser") == []


@pytest.mark.parametrize("off, wish, off_after", [
    (False, "off\n", True), (True, "on\n", False), (True, "off", True), (False, "on", False),
    (True, "typo\n", True), (False, "", False)])
def test_apparmor_the_first_run_after_a_start_carries_out_the_switch(loader, off, wish, off_after):
    if off:
        (loader.conf / "off").touch()
    (loader.conf / "next").write_text(wish)
    assert loader.run().returncode == 0
    assert (loader.conf / "off").exists() is off_after
    assert not (loader.conf / "next").exists()
    assert bool(loader.loaded()) is not off_after


def test_apparmor_the_switch_waits_for_the_next_start(loader):
    # A package update or a choice in Settings loads the profiles again while the phone runs
    loader.run()
    (loader.conf / "next").write_text("off\n")
    loader.run()
    assert not (loader.conf / "off").exists() and (loader.conf / "next").exists()
    assert len(loader.loaded()) == 6
    (loader.run_dir / "started").unlink()  # /run is empty after a start
    assert "nothing loaded" in loader.run().stdout
    assert len(loader.loaded()) == 6


def test_apparmor_a_switch_that_fails_leaves_the_profiles_on(loader):
    loader.bin.stub("touch", 'case $1 in */off) exit 1 ;; esac; exec /usr/bin/touch "$@"')
    (loader.conf / "next").write_text("off\n")
    r = loader.run()
    assert r.returncode == 0 and "switching all profiles off failed" in r.stderr
    assert loader.loaded() and (loader.conf / "next").exists()


def test_apparmor_inactive_kernel(loader):
    (loader.sec / "lsm").write_text("capability,landlock,yama\n")
    r = loader.run()
    assert r.returncode == 0 and "not active" in r.stdout
    assert loader.bin.calls("apparmor_parser") == []


def test_apparmor_lsm_word_match(loader):
    # "apparmor" has to be a whole entry of the list, not part of a longer name
    (loader.sec / "lsm").write_text("capability,notapparmorx\n")
    loader.run()
    assert loader.bin.calls("apparmor_parser") == []


def test_apparmor_status_lists_only_plinius_profiles(loader):
    r = loader.run("--status")
    assert r.returncode == 0
    assert r.stdout == "plinius.a (complain)\nplinius.b (enforce)\n"
    assert loader.bin.calls("apparmor_parser") == []


def test_apparmor_owner_modes(loader):
    # GNOME Settings › Access Control (plinius-apparmor-set): enforce, complain or off per profile
    (loader.profiles / "plinius.c").write_text(
        "# flags=(complain) in a comment stays\n"
        "profile plinius.c /usr/bin/c flags=(complain, attach_disconnected) {\n"
        "  profile sub flags=(complain) {\n  }\n}\n")
    (loader.conf / "modes").write_text("plinius.a off\nplinius.b complain\nplinius.c enforce\n")
    r = loader.run()
    assert r.returncode == 0
    calls = loader.bin.calls("apparmor_parser")
    assert calls == [
        ["--remove", str(loader.profiles / "plinius.a")],
        ["--replace", "--skip-cache", "--Complain", str(loader.profiles / "plinius.b")],
        ["--replace", "--skip-cache", str(loader.run_dir / "plinius.c")]]
    assert (loader.run_dir / "plinius.c").read_text() == (
        "# flags=(complain) in a comment stays\n"
        "profile plinius.c /usr/bin/c flags=(attach_disconnected) {\n"
        "  profile sub {\n  }\n}\n")
    # The profile itself is not touched
    assert "complain, attach" in (loader.profiles / "plinius.c").read_text()


@pytest.mark.parametrize("flags, left", [("(attach_disconnected, complain)", " flags=(attach_disconnected)"),
                                         ("(complain)", ""),
                                         ("(attach_disconnected)", " flags=(attach_disconnected)")])
def test_apparmor_enforce_takes_complain_out_of_the_flags(loader, flags, left):
    (loader.profiles / "plinius.a").write_text(f"profile plinius.a{' flags=' + flags} {{}}\n")
    (loader.conf / "modes").write_text("plinius.a enforce\n")
    loader.run()
    assert (loader.run_dir / "plinius.a").read_text() == f"profile plinius.a{left} {{}}\n"


def test_apparmor_off_unloads_only_what_is_loaded(loader):
    # plinius.c is not in the kernel: nothing to take out
    (loader.conf / "modes").write_text("plinius.c off\n")
    loader.run()
    assert loader.loaded() == ["plinius.a", "plinius.b"]
    assert all(c[0] == "--replace" for c in loader.bin.calls("apparmor_parser"))


def test_apparmor_off_that_cannot_be_taken_out(loader):
    loader.bin.stub("apparmor_parser", '[ "$1" = --remove ] && exit 1; exit 0')
    (loader.conf / "modes").write_text("plinius.a off")  # no newline at the end
    r = loader.run()
    assert r.returncode == 0
    assert "plinius.a could not be taken out" in r.stderr and "1 profile(s) not loaded" in r.stderr


def test_apparmor_last_line_of_a_profile_counts_and_unknown_modes_are_recommended(loader):
    (loader.conf / "modes").write_text("plinius.a off\n\nplinius.a complain\nplinius.c kill\nplinius.cc off\n")
    loader.run()
    calls = loader.bin.calls("apparmor_parser")
    assert calls[0] == ["--replace", "--skip-cache", "--Complain", str(loader.profiles / "plinius.a")]
    assert calls[2] == ["--replace", "--write-cache", f"--cache-loc={loader.cache}",
                        str(loader.profiles / "plinius.c")]


def test_apparmor_complain_brake_beats_the_owner_but_off_stays_off(loader):
    (loader.conf / "complain").touch()
    (loader.conf / "modes").write_text("plinius.a off\nplinius.c enforce\n")
    loader.run()
    calls = loader.bin.calls("apparmor_parser")
    assert calls == [["--remove", str(loader.profiles / "plinius.a")],
                     ["--replace", "--skip-cache", "--Complain", str(loader.profiles / "plinius.b")],
                     ["--replace", "--skip-cache", "--Complain", str(loader.profiles / "plinius.c")]]


# --- plinius-apparmor-set (GNOME Settings › Access Control, through pkexec) ---

class Setter:
    def __init__(self, tmp_path, fake_bin):
        self.bin = fake_bin
        self.share = tmp_path / "share"
        self.share.mkdir()
        (self.share / "expected").write_text("plinius.a\nplinius.b\nplinius.ofonod\n")
        (self.share / "units").write_text("ofono plinius.ofonod\nother plinius.b\nofono-helper plinius.ofonod")
        self.conf = tmp_path / "etc"
        self.kernel = tmp_path / "profiles"
        self.kernel.write_text("plinius.a (enforce)\nplinius.ofonod//sub (complain)\n")
        self.load = fake_bin.stub("load")
        fake_bin.stub("systemctl")
        self.script = rewritten_copy(AA / "plinius-apparmor-set", tmp_path / "set", {
            "share=/usr/share/plinius-apparmor": f"share={self.share}",
            "conf=/etc/plinius-apparmor": f"conf={self.conf}",
            "kernel=/sys/kernel/security/apparmor/profiles": f"kernel={self.kernel}",
            "load=/usr/lib/plinius-apparmor/plinius-apparmor-load": f"load={self.load}",
        }, check_left=("/sys/", "=/etc", "=/usr/"))

    def run(self, *args):
        return run(["sh", self.script, *args], self.bin.env(isolated=True))

    def modes(self):
        return (self.conf / "modes").read_text()


@pytest.fixture
def setter(tmp_path, fake_bin):
    return Setter(tmp_path, fake_bin)


@pytest.mark.parametrize("args, message", [
    ([], "usage:"), (["plinius.a"], "usage:"), (["plinius.a", "off", "x"], "usage:"),
    (["plinius.x", "off"], "no profile plinius.x"), (["plinius", "off"], "no profile plinius"),
    (["plinius.a", "kill"], "no mode kill"), (["plinius.a", ""], "no mode"),
])
def test_apparmor_set_refuses_what_it_does_not_know(setter, args, message):
    r = setter.run(*args)
    assert r.returncode == 2 and message in r.stderr
    assert not setter.conf.exists()
    assert setter.bin.calls("systemctl") == []


@pytest.mark.parametrize("off, wish, left", [
    (False, "off", "off\n"), (True, "on", "on\n"), (False, "on", None), (True, "off", None)])
def test_apparmor_set_all_leaves_the_wish_for_the_next_start(setter, off, wish, left):
    setter.conf.mkdir()
    (setter.conf / "modes").write_text("plinius.a off\n")
    (setter.conf / "next").write_text("on\n" if off else "off\n")  # chosen before, taken back or again
    if off:
        (setter.conf / "off").touch()
    r = setter.run("--all", wish)
    assert r.returncode == 0, r.stderr
    following = setter.conf / "next"
    assert (following.read_text() if following.exists() else None) == left
    if left:
        assert oct(following.stat().st_mode & 0o777) == "0o644"
    # As it is stays: no profile is loaded or taken out now, no mode forgotten
    assert (setter.conf / "off").exists() is off
    assert setter.modes() == "plinius.a off\n"
    assert setter.bin.calls("systemctl") == [] and setter.bin.calls("load") == []
    assert not list(setter.conf.glob(".*"))


def test_apparmor_set_all_knows_only_on_and_off(setter):
    r = setter.run("--all", "complain")
    assert r.returncode == 2 and "not complain" in r.stderr
    assert not setter.conf.exists()


def test_apparmor_set_restarts_nothing_while_all_profiles_are_off(setter):
    setter.conf.mkdir()
    (setter.conf / "off").touch()
    assert setter.run("plinius.b", "enforce").returncode == 0
    assert setter.modes() == "plinius.b enforce\n"
    assert setter.bin.calls("systemctl") == [["restart", "plinius-apparmor.service"]]


def test_apparmor_set_stores_the_choice_and_loads_through_systemd(setter):
    r = setter.run("plinius.a", "complain")
    assert r.returncode == 0, r.stderr
    assert setter.modes() == "plinius.a complain\n"
    assert oct((setter.conf / "modes").stat().st_mode & 0o777) == "0o644"
    assert [f.name for f in setter.conf.iterdir()] == ["modes"]
    # It was loaded: the mode changes in place, nothing restarts
    assert setter.bin.calls("systemctl") == [["restart", "plinius-apparmor.service"]]
    assert setter.bin.calls("load") == []


def test_apparmor_set_keeps_the_other_lines_and_recommended_drops_its_own(setter):
    setter.conf.mkdir()
    (setter.conf / "modes").write_text("plinius.b off\nplinius.a enforce\nplinius.ab off\n"
                                       "plinius.a\tcomplain\n# kept\nplinius.a")
    assert setter.run("plinius.a", "recommended").returncode == 0
    assert setter.modes() == "plinius.b off\nplinius.ab off\n# kept\n"
    assert setter.run("plinius.b", "enforce").returncode == 0
    assert setter.modes() == "plinius.ab off\n# kept\nplinius.b enforce\n"


def test_apparmor_set_loads_directly_when_systemd_does_not_answer(setter):
    setter.bin.stub("systemctl", "exit 1")
    assert setter.run("plinius.a", "off").returncode == 0
    assert setter.bin.calls("load") == [[]]


def test_apparmor_set_restarts_the_services_of_a_profile_that_was_out(setter):
    # plinius.ofonod//sub is a sub-profile; plinius.ofonod itself is not loaded
    r = setter.run("plinius.ofonod", "enforce")
    assert r.returncode == 0
    assert setter.bin.calls("systemctl") == [["restart", "plinius-apparmor.service"],
                                             ["try-restart", "ofono.service"],
                                             ["try-restart", "ofono-helper.service"]]


def test_apparmor_set_restart_that_fails_is_reported(setter):
    setter.bin.stub("systemctl", '[ "$1" = try-restart ] && exit 1; exit 0')
    r = setter.run("plinius.b", "recommended")
    assert r.returncode == 0
    assert "other.service could not be restarted" in r.stderr


@pytest.mark.parametrize("units", [True, False])
def test_apparmor_set_off_or_without_units_restarts_nothing(setter, units):
    if not units:
        (setter.share / "units").unlink()
        assert setter.run("plinius.ofonod", "complain").returncode == 0
    else:
        assert setter.run("plinius.ofonod", "off").returncode == 0
    assert setter.bin.calls("systemctl") == [["restart", "plinius-apparmor.service"]]


def test_apparmor_set_that_cannot_write_its_file(setter, tmp_path):
    setter.conf.write_text("")  # a file where the directory belongs
    r = setter.run("plinius.a", "off")
    assert r.returncode == 1
    assert setter.bin.calls("systemctl") == []


def test_apparmor_pre_remove_unloads_every_profile(tmp_path, fake_bin):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "plinius.x").write_text("")
    (profiles / "plinius.y").write_text("")
    fake_bin.stub("apparmor_parser", "exit 1")  # not loaded: still no failure
    script = scriptlet("pocketarch-apparmor", tmp_path, {
        "/usr/share/plinius-apparmor/profiles": profiles,
        "/usr/lib/plinius-apparmor/plinius-apparmor-load": fake_bin.stub("load"),
        "/run/systemd/system": tmp_path / "no-systemd",
    })
    env = fake_bin.env(isolated=True)
    assert call_scriptlet(script, "pre_remove", env).returncode == 0
    assert fake_bin.calls("apparmor_parser") == [["--remove", str(profiles / "plinius.x")],
                                                 ["--remove", str(profiles / "plinius.y")]]


def install_script(tmp_path, fake_bin, *, systemd):
    run_dir = tmp_path / "run-systemd"
    if systemd:
        run_dir.mkdir()
    return scriptlet("pocketarch-apparmor", tmp_path, {
        "/usr/lib/plinius-apparmor/plinius-apparmor-load": fake_bin.stub("load", "exit 1"),
        "/run/systemd/system": run_dir,
    })


def test_apparmor_upgrade_loads_through_systemd(tmp_path, fake_bin):
    # pacman may run in an SSH session (profile plinius.ssh), which may not load policy itself
    fake_bin.stub("systemctl")
    script = install_script(tmp_path, fake_bin, systemd=True)
    assert call_scriptlet(script, "post_upgrade", fake_bin.env(isolated=True)).returncode == 0
    assert fake_bin.calls("systemctl") == [["daemon-reload"], ["restart", "plinius-apparmor.service"]]
    assert fake_bin.calls("load") == []


def test_apparmor_install_loads_directly_when_systemd_fails(tmp_path, fake_bin):
    fake_bin.stub("systemctl", '[ "$1" = restart ] && exit 1; exit 0')
    script = install_script(tmp_path, fake_bin, systemd=True)
    assert call_scriptlet(script, "post_install", fake_bin.env(isolated=True)).returncode == 0
    assert fake_bin.calls("load") == [[]]


def test_apparmor_install_without_systemd_loads_directly(tmp_path, fake_bin):
    # The image build's chroot: no service manager, a failing loader does not fail the install
    fake_bin.stub("systemctl", "exit 1")
    script = install_script(tmp_path, fake_bin, systemd=False)
    assert call_scriptlet(script, "post_install", fake_bin.env(isolated=True)).returncode == 0
    assert fake_bin.calls("systemctl") == [["daemon-reload"]]
    assert fake_bin.calls("load") == [[]]


# --- the expected list and the profiles of the package ---

def pkgbuild_arrays(*names):
    # Sourcing a PKGBUILD only sets variables and defines functions
    code = f'source "{AA / "PKGBUILD"}"; ' + "; ".join(
        f'printf "%s " "${{{n}[@]}}"; echo' for n in names)
    out = subprocess.run(["bash", "-c", code], capture_output=True, text=True, check=True,
                         env={"PATH": "/usr/bin:/bin"}).stdout
    return [line.split() for line in out.splitlines()]


def test_expected_lists_exactly_the_packaged_profiles():
    profiles, = pkgbuild_arrays("_profiles")
    expected = (AA / "expected").read_text().split()
    assert expected == sorted(expected) and len(set(expected)) == len(expected)
    assert expected == sorted(f"plinius.{p}" for p in profiles)


@pytest.mark.parametrize("name", (AA / "expected").read_text().split())
def test_profile_file_declares_its_own_name(name):
    text = (AA / name).read_text()
    declared = re.findall(r"^profile\s+(\S+)", text, re.M)
    assert declared[:1] == [name]


def test_every_dropin_points_at_a_packaged_profile():
    profiles, units = pkgbuild_arrays("_profiles", "_units")
    for entry in units:
        unit, profile = entry.split(":")
        assert profile in profiles, entry


def test_package_installs_the_helper_its_policy_and_the_units_of_each_profile(tmp_path):
    pkgdir = tmp_path / "pkg"
    subprocess.run(["bash", "-c", f'set -e; source PKGBUILD; srcdir="{AA}"; pkgdir="{pkgdir}"; package'],
                   cwd=AA, check=True, env={"PATH": "/usr/bin:/bin"})
    lib = pkgdir / "usr/lib/plinius-apparmor"
    assert sorted(f.name for f in lib.iterdir()) == ["plinius-apparmor-load", "plinius-apparmor-set"]
    assert all(f.stat().st_mode & 0o777 == 0o755 for f in lib.iterdir())
    assert (pkgdir / "usr/share/polkit-1/actions/org.plinius.apparmor.policy").is_file()
    _, units = pkgbuild_arrays("_profiles", "_units")
    listed = (pkgdir / "usr/share/plinius-apparmor/units").read_text().splitlines()
    assert listed == [f"{u.split(':')[0]} plinius.{u.split(':')[1]}" for u in units]
    assert "ofono plinius.ofonod" in listed and "sshd plinius.ssh" in listed


def test_policy_runs_the_helper_with_an_administrators_pin():
    import xml.etree.ElementTree as ET
    root = ET.parse(AA / "org.plinius.apparmor.policy").getroot()
    action, = root.findall("action")
    assert action.get("id") == "org.plinius.apparmor.set"
    assert action.find("defaults/allow_active").text == "auth_admin_keep"
    assert action.find("defaults/allow_any").text == "no"
    assert action.find("defaults/allow_inactive").text == "no"
    path = {a.get("key"): a.text for a in action.findall("annotate")}
    assert path == {"org.freedesktop.policykit.exec.path": "/usr/lib/plinius-apparmor/plinius-apparmor-set"}


def profile_head(name):
    m = re.search(r"^profile\s+(\S+)(?:\s+(/\S+))?\s+flags=\(([^)]*)\)\s*\{$",
                  (AA / name).read_text(), re.M)
    assert m, name
    return m.group(2), [f.strip() for f in m.group(3).split(",")]


def rules(name):
    body = (AA / name).read_text().split("{", 1)[1].rsplit("}", 1)[0]
    return [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith("#")]


@pytest.mark.parametrize("name,path", [
    ("plinius.mmsd", "/usr/lib/mmsd/main.py"),        # /usr/bin/mmsd links to it
    ("plinius.obexd", "/usr/lib/bluetooth/obexd"),
    ("plinius.chatty", "/usr/bin/chatty"),
    ("plinius.calls", "/usr/bin/gnome-calls"),
    ("plinius.ai", "/usr/lib/plinius-ai/plinius-ai-assistant"),
    ("plinius.wireplumber", "/usr/bin/wireplumber"),
    ("plinius.ai-conversations", "/usr/bin/plinius-ai-conversations"),
    ("plinius.appaccess-agent", "/usr/lib/plinius-appaccess/plinius-appaccess-agent"),
    ("plinius.assist", "/usr/bin/plinius-assist"),
    ("plinius.remote", "/usr/bin/plinius-remote"),
    ("plinius.dictated", "/usr/lib/plinius-dictate/plinius-dictated"),
    ("plinius.speechd", "/usr/lib/plinius-speech/plinius-speechd"),
    ("plinius.securecall", "/usr/lib/pocketarch-securecall/pocketarch-securecall"),
    ("plinius.stevia", "/usr/bin/phosh-osk-stevia"),
])
def test_programs_of_the_user_attach_by_path(name, path):
    # A user's service manager or Phosh may not put a process into a profile (plinius-kernel
    # 0013): these profiles must find their program by its path
    assert profile_head(name)[0] == path


@pytest.mark.parametrize("package,program,name", [
    ("dictate", "plinius-dictated", "org.plinius.Dictate1"), ("speech", "plinius-speechd", "org.plinius.Speech1"),
])
def test_the_bus_starts_the_program_with_the_label(package, program, name):
    # The voice assistant tells these two services only by the label: what the bus starts has to be the very
    # file the profile is attached to, and the assistant has to know the label by its name
    path = profile_head(program.replace("plinius-", "plinius."))[0]
    pkg = REPO / "pkgbuilds" / f"pocketarch-{package}"
    assert f"\nExec={path}\n" in (pkg / f"{name}.service").read_text()
    assert re.search(rf'install -Dm755 {program}\b.* -t "\$pkgdir{os.path.dirname(path)}"', (pkg / "PKGBUILD").read_text())
    assistant = (REPO / "pkgbuilds/pocketarch-ai/plinius-ai-assistant.py").read_text()
    assert f'("{program.replace("plinius-", "plinius.")}", "{path}")' in assistant


TRUSTED = ["plinius.chatty", "plinius.calls", "plinius.ai", "plinius.wireplumber",
           "plinius.ai-conversations", "plinius.appaccess-agent", "plinius.assist", "plinius.dictated", "plinius.remote",
           "plinius.securecall", "plinius.speechd",
           "plinius.stevia", "plinius.phosh"]


def pattern(glob):
    """AppArmor's file globs as a regular expression, of what these profiles use."""
    out = ""
    for part in re.findall(r"\*\*|[*{},]|[^*{},]+", glob):
        out += {"**": ".*", "*": "[^/]*", "{": "(", ",": "|", "}": ")"}.get(part) or re.escape(part)
    # Behind a slash something has to follow
    return re.compile(re.sub(r"/(\.\*|\[\^/\]\*)$", r"/[^/]\1", out))


def code_from(name, path):
    """What the profile says to an executable mapping: "allow", "deny" (holds in complain mode as
    well) or None (no rule: refused, logged)."""
    said = None
    for line in rules(name):
        m = re.fullmatch(r"(deny )?(/\S*) ([a-z]*m[a-z]*),", line)
        if m and pattern(m[2]).fullmatch(path):
            if m[1]:
                return "deny"
            said = "allow"
    return said


@pytest.mark.parametrize("name", TRUSTED)
def test_trusted_app_labels_keep_foreign_code_out(name):
    attach, flags = profile_head(name)
    r = rules(name)
    # Enforced: everything is allowed but code of others (Phosh's not yet, see its file)
    assert ("complain" in flags) == (name == "plinius.phosh")
    # Files of another mount namespace (LD_PRELOAD=/proc/PID/root/…, a tmpfs mounted there at a place
    # with another name) get names below a directory of their own, and files without a path one name
    # (the kernels' patch 0005); neither may bring code in
    assert "attach_disconnected.path=/disconnected" in flags
    assert "deny /disconnected/** m," in r and "deny /memfd:{,**} m," in r
    # Programs they start never carry the label; the label never changes
    assert "/** pux," in r
    assert not [l for l in r if l.startswith("change_profile")]
    # (encrypted calls have their engine in a program of its own, from the same package)
    assert not [l for l in r if re.search(r"\b(ix|pix|Ix|PIx)\b", l)
                and l != "/usr/lib/pocketarch-securecall/pocketarch-securecall-jami ix,"]


@pytest.mark.parametrize("name", TRUSTED)
@pytest.mark.parametrize("place", [
    "/home/user", "/home/user/.local/lib", "/root", "/run/user/32011", "/dev/shm",
    "/run/media/user/STICK", "/media/stick", "/mnt/stick",  # a stick the person mounts
    "/tmp", "/var/tmp", "/var/spool/mail",                  # 1777 in Arch's filesystem package
    "/userdata/home/user",                                  # /home is bound from there (home.mount)
    "/userdata/.fscrypt/policies",                          # 1777 (mount-android-partitions)
    # Android's /data, with directories its rc files make 0777, and its other names on the host
    "/android/data/vendor/vcodec", "/var/lib/android-data/vendor/vcodec",
    "/userdata/android-data/vendor/vcodec", "/var/lib/lxc/android/rootfs/data/vendor/vcodec",
    "/disconnected/opt", "/memfd:",
])
def test_no_code_from_where_others_can_write(name, place):
    # Refused by a rule of its own: only that holds while a profile just logs (Phosh's, and all of
    # them with /etc/plinius-apparmor/complain)
    assert code_from(name, f"{place}/x.so") == "deny"


@pytest.mark.parametrize("name", TRUSTED)
def test_code_from_programs_and_android_libraries_is_allowed(name):
    for path in (profile_head(name)[0], "/usr/lib/libc.so.6", "/usr/lib/purple-2/x.so",
                 "/usr/lib/python3.14/lib-dynload/x.so", "/usr/lib/libhybris/linker/q.so",
                 "/android/system/lib64/libEGL.so", "/android/system/system_ext/lib64/x.so",
                 "/android/system/product/lib64/x.so", "/android/system_ext/lib64/x.so",
                 "/android/product/lib64/x.so", "/android/odm/lib64/x.so",
                 "/android/vendor/lib64/egl/mt6878/libGLES_mali.so",
                 "/android/apex/com.android.vndk.v34/lib64/x.so",
                 "/android/apex/com.android.runtime/lib64/bionic/libc.so", "/dev/mali0"):
        assert code_from(name, path) == "allow", path
    # Nowhere else, whatever a later package or the owner puts there; reading stays open
    for path in ("/opt/x.so", "/srv/x.so", "/etc/x.so", "/android/x.so", "/android/metadata/x.so",
                 "/x.so", "/dev/mqueue/x"):
        assert code_from(name, path) is None, path
    assert "/{,**} rwlk," in rules(name)


def test_every_directory_all_can_write_to_is_refused():
    # The base system of the build chroot, with Arch's filesystem package
    root = REPO / "build/chroot/root"
    if not (root / "usr/bin").is_dir():
        pytest.skip("no build chroot")
    open_to_all = []
    for d, subdirs, _ in os.walk(root):
        kept = []
        for s in subdirs:
            path = os.path.join(d, s)
            try:
                mode = os.lstat(path).st_mode
            except OSError:
                continue
            if stat.S_ISDIR(mode):
                kept.append(s)
                if mode & stat.S_IWOTH:
                    open_to_all.append("/" + os.path.relpath(path, root))
        subdirs[:] = [s for s in kept if os.path.join(d, s) not in
                      (f"{root}/proc", f"{root}/sys", f"{root}/dev")]
    assert {"/tmp", "/var/tmp", "/var/spool/mail"} <= set(open_to_all)
    for name in TRUSTED:
        for d in open_to_all:
            assert code_from(name, f"{d}/x.so") == "deny", (name, d)


def test_ssh_sessions_keep_their_label_and_may_only_drop_it():
    attach, flags = profile_head("plinius.ssh")
    r = rules("plinius.ssh")
    assert attach is None and "complain" not in flags
    assert "/** pix," in r
    assert [l for l in r if l.startswith("change_profile")] == [
        "change_profile -> unconfined,", "change_profile -> plinius.waydroid,"]


def test_ssh_sessions_may_start_programs_in_the_container():
    # lxc-attach execs inside the container's mount namespace; attach_disconnected names that
    # path "/", which "/**" does not match: without its own rule enforce refuses the exec
    _, flags = profile_head("plinius.ssh")
    assert "attach_disconnected" in flags
    assert "/ ix," in rules("plinius.ssh")


@pytest.mark.parametrize("name", ["plinius.bluetoothd", "plinius.nfcd", "plinius.ssh",
                                  "plinius.geoclue", "plinius.dnsfilter", "plinius.avahi-daemon",
                                  "plinius.netlogd"])
def test_measured_profiles_are_enforced(name):
    # Gone to enforce once their logged accesses were in their rules (tools/aa-denials.sh)
    _, flags = profile_head(name)
    assert "complain" not in flags


def test_ofonod_waits_for_an_emergency_dry_run():
    # Emergency calls run in ofonod: a missing rule must not be able to stop one
    head = (AA / "plinius.ofonod").read_text().split("profile plinius.ofonod", 1)[0]
    assert "enforce only after an emergency dry run" in head
    assert "complain" in profile_head("plinius.ofonod")[1]


def test_nfcd_power_helper_may_bind_its_bus_client_socket():
    # plinius-nfc-power runs busctl in nfcd's profile; busctl binds an abstract socket of its own
    assert 'unix (bind) type=stream addr="@*/bus/busctl/*",' in rules("plinius.nfcd")


def test_ssh_sessions_may_link_files_without_a_name():
    # An O_TMPFILE file has no name: without mediate_deleted AppArmor refuses its linkat() with
    # ENOENT even in complain mode, and `sudo pacman -Syu` over SSH could not write hwdb.bin
    _, flags = profile_head("plinius.ssh")
    assert "mediate_deleted" in flags
    assert "l" in next(l for l in rules("plinius.ssh") if l.startswith("/{,**} "))


def test_package_puts_sshd_and_no_user_unit_into_a_profile(tmp_path):
    subprocess.run(["bash", "-c", f'set -e; cd "{AA}"; source PKGBUILD; pkgdir="{tmp_path}"; package'],
                   check=True, capture_output=True, env={"PATH": "/usr/bin:/bin"})
    dropin = tmp_path / "usr/lib/systemd/system/sshd.service.d/80-plinius-apparmor.conf"
    assert "AppArmorProfile=-plinius.ssh" in dropin.read_text().splitlines()
    assert not (tmp_path / "usr/lib/systemd/user").exists()


def test_package_takes_the_messages_whole_through_the_audit_socket(tmp_path):
    # package() run for real into a temporary pkgdir, from the package's own directory
    subprocess.run(["bash", "-c", f'set -e; cd "{AA}"; source PKGBUILD; pkgdir="{tmp_path}"; package'],
                   check=True, capture_output=True, env={"PATH": "/usr/bin:/bin"})
    system = tmp_path / "usr/lib/systemd/system"
    for wants in ("sockets.target.wants", "systemd-journald.service.wants"):
        link = system / wants / "systemd-journald-audit.socket"
        assert link.is_symlink() and str(link.readlink()) == "../systemd-journald-audit.socket"
    conf = (tmp_path / "usr/lib/systemd/journald.conf.d/60-plinius-apparmor-audit.conf").read_text()
    settings = [l for l in conf.splitlines() if l and not l.startswith("#")]
    # keep, not yes: journald must not switch the kernel's syscall auditing on
    assert settings == ["[Journal]", "Audit=keep"]
    assert sorted(p.name for p in (tmp_path / "usr/share/plinius-apparmor/profiles").iterdir()) \
        == (AA / "expected").read_text().split()
