# lxc-android-halium: what PocketArch changes in UT's container start (boot completion through the
# container's setprop, no clock setting from Android).

import subprocess

from conftest import PKG

LXC = PKG / "lxc-android-halium"


def package_lines():
    return (LXC / "PKGBUILD").read_text()


def test_boot_completion_set_through_the_container():
    text = (LXC / "boot-completion-in-container.conf").read_text()
    lines = [l for l in text.splitlines() if l and not l.startswith("#")]
    # The host's setprop (libhybris) and its condition replaced, not added to
    assert lines[:3] == ["[Service]", "ExecCondition=", "ExecStart="]
    starts = [l.split("=", 1)[1] for l in lines[3:]]
    assert starts == [f"lxc-attach -n android -- /system/bin/setprop {p}"
                      for p in ("dev.bootcomplete 1", "sys.boot_completed 1", "init.svc.bootanim stopped")]
    assert ('"$pkgdir/$u/android-set-boot-completion-property.service.d/pocketarch.conf"'
            in package_lines())


def cap_drop_commands():
    """The two lines of package() that change the container's capabilities."""
    lines = [l.strip() for l in package_lines().splitlines()]
    return [l for l in lines if "lxc.cap.drop" in l]


def test_container_may_not_set_the_clock(tmp_path):
    grep, sed = cap_drop_commands()
    config = tmp_path / "config"
    config.write_text("lxc.rootfs.path = /x\nlxc.cap.drop = mac_admin mac_override\nlxc.autodev = 0\n")
    script = f'pkgdir={tmp_path}; l=.\ncd {tmp_path}\n{grep.replace("$pkgdir/$l/", "")}\n{sed.replace("$pkgdir/$l/", "")}\n'
    subprocess.run(["bash", "-euc", script], check=True)
    assert config.read_text().splitlines()[1] == "lxc.cap.drop = mac_admin mac_override sys_time"


def test_changed_upstream_line_stops_the_build(tmp_path):
    grep, sed = cap_drop_commands()
    config = tmp_path / "config"
    config.write_text("lxc.cap.drop = mac_admin\n")
    script = f'cd {tmp_path}\n{grep.replace("$pkgdir/$l/", "")}\n{sed.replace("$pkgdir/$l/", "")}\n'
    r = subprocess.run(["bash", "-euc", script])
    assert r.returncode != 0
    assert config.read_text() == "lxc.cap.drop = mac_admin\n"
