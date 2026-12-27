# lxc-android-halium: what PocketArch changes in UT's container start (boot completion through the
# container's setprop, no clock setting from Android, no world-writable tmpfs).

import ast
import re
import subprocess

import pytest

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


def socket_mount_commands():
    """The grep and the sed of package() that move the container's /dev/socket."""
    text = package_lines().replace("\\\n", "")
    return [l.strip().replace("$pkgdir/$l/", "") for l in text.splitlines() if "lxc.mount.entry" in l]


@pytest.mark.parametrize("line,moved", [
    ("lxc.mount.entry = /dev/socket dev/socket bind bind,create=dir 0 0",
     "lxc.mount.entry = /dev/halium/socket dev/socket bind bind,create=dir 0 0"),
    # Changed upstream: the build stops, the sockets never stay open by accident
    ("lxc.mount.entry = /dev/socket dev/socket none bind,create=dir 0 0", None)])
def test_the_containers_sockets_lie_where_only_root_enters(tmp_path, line, moved):
    grep, sed = socket_mount_commands()
    other = "lxc.mount.entry = /dev/binderfs dev/binderfs bind bind,create=dir,optional 0 0"
    (tmp_path / "config").write_text(f"{other}\n{line}\n")
    r = subprocess.run(["bash", "-euc", f"cd {tmp_path}\n{grep}\n{sed}\n"])
    assert (r.returncode == 0) == bool(moved)
    assert (tmp_path / "config").read_text() == f"{other}\n{moved or line}\n"


def test_directories_of_the_containers_sockets():
    entries = [l.split() for l in (LXC / "lxc-android-halium.tmpfiles").read_text().splitlines()
               if l and not l.startswith("#")]
    by_path = {e[1]: (e[0], *e[2:5]) for e in entries}
    assert by_path["/dev/halium"] == ("d", "0700", "root", "root")
    # Android's services, which are not root, go through the container's own mount of this one
    assert by_path["/dev/halium/socket"] == ("d", "0755", "root", "root")
    assert by_path["/dev/socket"] == ("d", "0755", "root", "root")
    # The recording service's FIFO is one of the container's; nothing lies in the host's by itself
    assert by_path["/dev/halium/socket/micshm"] == ("p", "0660", "1013", "1013")
    assert not [p for p in by_path if p.startswith("/dev/socket/")]


def unit(name):
    found = {}
    for l in (LXC / name).read_text().splitlines():
        if "=" in l and not l.startswith("#"):
            key, value = l.split("=", 1)
            found.setdefault(key, []).append(value)
    return found


def test_the_hosts_sockets_come_with_the_container():
    service, container = unit("pocketarch-android-sockets.service"), unit("lxc-android-config.service")
    name = "pocketarch-android-sockets.service"
    # lxc-android-ready waits for the property socket this service makes
    assert name in " ".join(container["Wants"]).split() and name in " ".join(container["After"]).split()
    assert "lxc-android-config.service" in " ".join(service["Before"]).split()
    assert service["Type"] == ["notify"] and service["Restart"] == ["always"]
    assert service["StartLimitIntervalSec"] == ["0"] and service["DefaultDependencies"] == ["no"]
    # Early in the boot: ordered after nothing that waits for sysinit.target itself
    assert service["After"] == ["systemd-tmpfiles-setup-dev.service"]
    program = service["ExecStart"][0]
    assert f'install -Dm755 "$srcdir/{program.rsplit("/", 1)[1]}" -t "$pkgdir{program.rsplit("/", 1)[0]}"' \
        in package_lines()
    assert f'install -Dm644 "$srcdir/{name}" -t "$pkgdir/usr/lib/systemd/system"' in package_lines()
    # Linking Android's sockets needs one capability, and no mount of its own below /dev
    assert service["CapabilityBoundingSet"] == ["CAP_FOWNER"]
    assert not {"PrivateDevices", "ReadWritePaths", "ReadOnlyPaths", "BindPaths", "InaccessiblePaths",
                "User"} & set(service)
