# pocketarch-waydroid: how Android starts. The container service runs from boot on once Waydroid is
# initialised, the battery and NFC bridges start with it, and the install script enables the
# container service once (systemctl and vercmp are stubs).

import subprocess

import pytest

from conftest import PKG, load_script

INSTALL = PKG / "pocketarch-waydroid" / "pocketarch-waydroid.install"
# vercmp as pacman's for the versions used here: older than 1.6.3-6 gives -1
VERCMP = r'''
case "$1" in 1.6.3-[1-5]) echo -1 ;; 1.6.3-6) echo 0 ;; *) echo 1 ;; esac
'''


def unit(path):
    """The sections of a unit file; repeated keys (After=) are joined, as systemd adds them up."""
    text = {}
    section = None
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section = text.setdefault(line[1:-1], {})
            continue
        key, _, value = line.partition("=")
        section[key] = (section.get(key, "") + " " + value).strip()
    return text


def scriptlet(fake_bin, func, *args, active=False, container="STOPPED"):
    fake_bin.stub("systemctl", f'[[ $1 == is-active ]] && exit {0 if active else 3}\nexit 0')
    fake_bin.stub("vercmp", VERCMP)
    fake_bin.stub("lxc-info", f"echo {container}")
    fake_bin.stub("systemd-run")
    q = " ".join(args)
    r = subprocess.run(["bash", "-c", f'. "{INSTALL}"; {func} {q}'], env=fake_bin.env(isolated=True),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return fake_bin.calls("systemctl")


def test_bridges_for_android_only_start_with_the_container():
    dropin = unit(PKG / "pocketarch-waydroid" / "50-plinius.conf")["Unit"]
    for bridge in ("health-hal-bridge.service", "nfc-hal-bridge.service"):
        assert bridge in dropin["Wants"].split() and bridge in dropin["After"].split()
        service = unit(PKG / bridge.removesuffix(".service") / bridge)
        assert service["Install"]["WantedBy"] == "waydroid-container.service"
    # The bridges Linux needs anyway are started by their own [Install], here only ordered
    for bridge in ("sensor-proxy-bridge.service", "gnss-nmea-bridge.service", "vibrator-ff-bridge.service"):
        assert bridge in dropin["After"].split() and bridge not in dropin["Wants"].split()
    assert "waydroid-plinius-screen.service" in dropin["Wants"].split()


def test_container_needs_an_initialised_waydroid():
    dropin = unit(PKG / "pocketarch-waydroid" / "50-plinius.conf")["Unit"]
    assert dropin["ConditionPathExists"] == "/var/lib/waydroid/waydroid.cfg"


RELOAD = ["reload", "plinius-apparmor.service"]


def test_install_enables_the_container(fake_bin):
    assert scriptlet(fake_bin, "post_install", "1.6.3-6") == [["enable", "waydroid-container.service"], RELOAD]


IS_ACTIVE = ["is-active", "-q", "waydroid-container.service"]
# A newer microG goes into Android without a visit to Settings, on a running phone right away
GOOGLE = ["start", "--no-block", "waydroid-plinius-google.timer", "waydroid-plinius-google.service"]


@pytest.mark.parametrize("old, enabled", [("1.6.3-5", True), ("1.6.3-6", False), ("1.6.3-7", False)])
def test_upgrade_enables_it_only_once(fake_bin, old, enabled):
    calls = scriptlet(fake_bin, "post_upgrade", "1.6.3-7", old)
    assert calls == ([["enable", "waydroid-container.service"]] if enabled else []) + [RELOAD, IS_ACTIVE, GOOGLE]


def test_upgrade_restarts_the_container_manager_without_android(fake_bin):
    # Its patches only count once it starts again
    calls = scriptlet(fake_bin, "post_upgrade", "1.6.3-17", "1.6.3-16", active=True)
    assert calls == [RELOAD, IS_ACTIVE, ["try-restart", "waydroid-container.service"], GOOGLE]
    assert fake_bin.calls("systemd-run") == []


@pytest.mark.parametrize("container", ["RUNNING", "FROZEN"])
def test_upgrade_waits_for_android_to_stop(fake_bin, tmp_path, container):
    calls = scriptlet(fake_bin, "post_upgrade", "1.6.3-17", "1.6.3-16", active=True, container=container)
    assert calls == [RELOAD, IS_ACTIVE, GOOGLE]
    run = fake_bin.calls("systemd-run")[0]
    assert run[:4] == ["-q", "--collect", "--unit=waydroid-plinius-restart", "-p"]
    assert run[5:7] == ["sh", "-c"]
    # The waiter: sleeps while Android runs, then restarts the manager
    states = tmp_path / "states"
    states.write_text(f"{container}\n{container}\nSTOPPED\n")
    fake_bin.stub("lxc-info", f'head -n1 "{states}"; sed -i 1d "{states}"')
    fake_bin.stub("sleep")
    fake_bin.stub("systemctl")
    subprocess.run(["sh", "-c", run[7]], env=fake_bin.env(isolated=True), check=True, timeout=10)
    assert len(fake_bin.calls("sleep")) == 2
    assert fake_bin.calls("systemctl")[-1] == ["try-restart", "waydroid-container.service"]


def test_upgrade_without_the_container_manager_running(fake_bin):
    assert scriptlet(fake_bin, "post_upgrade", "1.6.3-17", "1.6.3-16") == [RELOAD, IS_ACTIVE, GOOGLE]
    assert fake_bin.calls("lxc-info") == [] and fake_bin.calls("systemd-run") == []


def test_profile_load_never_fails_the_install(fake_bin):
    # In the image build systemctl fails: the install goes on, plinius-apparmor loads it at boot
    fake_bin.stub("systemctl", "exit 1")
    fake_bin.stub("vercmp", VERCMP)
    for func in ("post_install 1.6.3-14", "post_upgrade 1.6.3-14 1.6.3-13"):
        r = subprocess.run(["bash", "-c", f'. "{INSTALL}"; {func}; echo done'],
                           env=fake_bin.env(isolated=True), capture_output=True, text=True)
        assert r.returncode == 0 and r.stdout == "done\n", func


def test_profile_is_installed_where_plinius_apparmor_loads_it():
    pkgbuild = (PKG / "pocketarch-waydroid" / "PKGBUILD").read_text()
    assert 'install -Dm644 plinius.waydroid -t "$pkgdir/usr/share/plinius-apparmor/profiles"' in pkgbuild
    assert "'pocketarch-apparmor'" in pkgbuild
    loader = (PKG / "pocketarch-apparmor" / "plinius-apparmor-load").read_text()
    assert "profiles=/usr/share/plinius-apparmor/profiles" in loader


def test_googles_services_are_updated_by_a_timer():
    service = unit(PKG / "pocketarch-waydroid" / "waydroid-plinius-google.service")
    google = load_script(PKG / "pocketarch-waydroid" / "waydroid-plinius-google")
    assert service["Service"]["ExecStart"] == "/usr/lib/waydroid-plinius/waydroid-plinius-google update"
    # Nothing runs before a choice was made in Settings, and "later" is no failed unit
    assert service["Unit"]["ConditionPathExists"] == google.STATE
    assert set(service["Service"]["SuccessExitStatus"].split()) == {
        str(c) for c in (google.EXIT_UNREACHABLE, google.EXIT_LATER, google.EXIT_NOTHING)}
    # The sandbox leaves open what it writes
    assert google.STATE.startswith(service["Service"]["ReadWritePaths"] + "/")
    assert google.OVERLAY.startswith(service["Service"]["ReadWritePaths"] + "/")
    assert google.CACHE.startswith("/var/cache/" + service["Service"]["CacheDirectory"] + "/")
    timer = unit(PKG / "pocketarch-waydroid" / "waydroid-plinius-google.timer")
    assert timer["Timer"]["OnBootSec"] and timer["Timer"]["OnUnitInactiveSec"]
    pkgbuild = (PKG / "pocketarch-waydroid" / "PKGBUILD").read_text()
    assert 'ln -s ../waydroid-plinius-google.timer -t "$pkgdir/usr/lib/systemd/system/timers.target.wants"' in pkgbuild


def test_android_with_the_session():
    files = PKG / "pocketarch-waydroid"
    service = unit(files / "pocketarch-android-autostart.service")
    assert service["Service"]["ExecStart"] == "/usr/bin/waydroid session start"
    # Nothing without a set-up Android; it comes and goes with the session (Phosh's Wayland socket)
    assert service["Unit"]["ConditionPathExists"] == "/var/lib/waydroid/waydroid.cfg"
    for key in ("After", "PartOf"):
        assert service["Unit"][key] == "graphical-session.target"
    assert service["Install"]["WantedBy"] == "graphical-session.target"
    # "Stop" in Settings ends it: nothing brings it back before the next session
    assert "Restart" not in service["Service"]
    # The container manager comes up after Phosh: waited for, and systemd waits for that
    wait = service["Service"]["ExecStartPre"].split()
    assert wait[:3] == ["/usr/bin/gdbus", "wait", "--system"] and wait[-1] == "id.waydro.Container"
    assert int(service["Service"]["TimeoutStartSec"]) > int(wait[wait.index("--timeout") + 1])
    # Installed, but on for nobody until Settings enables it
    pkgbuild = (files / "PKGBUILD").read_text()
    assert 'install -Dm644 pocketarch-android-autostart.service -t "$pkgdir/usr/lib/systemd/user"' in pkgbuild
    assert "../pocketarch-android-autostart.service" not in pkgbuild
    panel = (PKG / "pocketarch-gnome-control-center" / "cc-android-panel.c").read_text()
    assert '"/usr/lib/systemd/user/pocketarch-android-autostart.service"' in panel


def test_remove_disables_the_container(fake_bin):
    assert scriptlet(fake_bin, "pre_remove", "1.6.3-6") == [["disable", "waydroid-container.service"]]
