# lxc-android-halium: what PocketArch changes in UT's container start (boot completion through the
# container's setprop, no clock setting from Android, no world-writable tmpfs).

import ast
import re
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


def test_no_tmpfs_of_android_is_open_to_all():
    # tmpfs defaults to 1777. Libraries are loaded from below /android/apex, and the profiles of
    # programs services trust allow them as root's (pocketarch-apparmor)
    patches = {p.name: p.read_text() for p in LXC.glob("000*.patch")}
    options = {}
    for name, text in patches.items():
        assert f'patch -Np1 -i "$srcdir/{name}"' in package_lines(), name
        added = "\n".join(l[1:] for l in text.splitlines() if l.startswith("+") and l[:3] != "+++")
        if name.startswith("0001"):
            options["/android/mnt"] = re.search(r"mount -t tmpfs -o (\S+) android_mnt /android/mnt", added)[1]
        else:
            command = ast.literal_eval(re.search(r"\[.*\]", added, re.S)[0])
            assert command[:4] == ["mount", "-t", "tmpfs", "-o"] and command[-1] == "/android/apex"
            options[command[-1]] = command[4]
    assert set(options) == {"/android/mnt", "/android/apex"}
    for given in options.values():
        assert {"mode=0755", "uid=0", "nosuid", "nodev"} <= set(given.split(","))
