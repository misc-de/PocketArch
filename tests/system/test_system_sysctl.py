# The kernel settings of our packages (/usr/lib/sysctl.d): systemd-sysctl skips a line it
# cannot parse with only a warning in the journal, so a typo would silently leave the kernel's
# default. Every line is "key = value" (or a comment), no key is set twice, and the hardening the
# phone relies on is there.

import re
import shutil
import subprocess

import pytest

from conftest import PKG

DEVICE = PKG / "plinius-device"
BASE = PKG / "pocketarch-base"
CTWO_MODEM = PKG / "ctwo-device/60-ctwo-modem.conf"
FILES = [BASE / "60-plinius-hardening.conf", DEVICE / "60-plinius-memory.conf"]


def settings(path):
    out = {}
    for n, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        m = re.fullmatch(r"-?([a-z0-9_]+(?:[./][a-z0-9_*-]+)+)\s*=\s*(\S+)", line)
        assert m, f"{path.name}:{n}: not 'key = value': {line!r}"
        key = m.group(1).replace("/", ".")
        assert key not in out, f"{path.name}:{n}: {key} set twice"
        out[key] = m.group(2)
    return out


def test_both_files_are_installed():
    assert all(f.is_file() for f in FILES)
    # The hardening applies to every phone, the memory settings are this phone's
    assert 'install -Dm644 60-plinius-hardening.conf -t "$pkgdir/usr/lib/sysctl.d"' in (
        BASE / "PKGBUILD").read_text()
    assert 'install -Dm644 60-plinius-memory.conf -t "$pkgdir/usr/lib/sysctl.d"' in (
        DEVICE / "PKGBUILD").read_text()


@pytest.mark.parametrize("path", [*FILES, CTWO_MODEM], ids=lambda p: p.name)
def test_every_line_parses(path):
    assert settings(path)


def test_no_key_in_both_files():
    hardening, memory = (settings(f) for f in FILES)
    assert not set(hardening) & set(memory)


def test_ptrace_only_for_root():
    # Yama 2: a program the person runs cannot start Messages or Phone as its child and take it
    # over with their AppArmor label (doc/confinement.md)
    assert settings(BASE / "60-plinius-hardening.conf")["kernel.yama.ptrace_scope"] == "2"


def test_hardening_kept():
    s = settings(BASE / "60-plinius-hardening.conf")
    assert s["kernel.dmesg_restrict"] == "1"
    assert s["kernel.unprivileged_bpf_disabled"] == "2"
    assert s["fs.suid_dumpable"] == "0"


def test_ctwo_modem_connections_set_no_ipv6_default_route(tmp_path):
    # The vendor's init.qcom.sh turns the default of new interfaces on again; udev then runs
    # systemd-sysctl for each one that appears (99-systemd.rules), as here in a network namespace
    assert 'install -Dm644 60-ctwo-modem.conf -t "$pkgdir/usr/lib/sysctl.d"' in (
        PKG / "ctwo-device/PKGBUILD").read_text()
    sysctl = "/usr/lib/systemd/systemd-sysctl"
    if not (shutil.which("unshare") and shutil.which("ip") and shutil.which(sysctl)):
        pytest.skip("needs unshare, ip and systemd-sysctl")
    script = tmp_path / "run.sh"
    script.write_text(f"""set -e
ip link add probe type dummy || exit 77
conf=/proc/sys/net/ipv6/conf
echo 1 > $conf/default/accept_ra_defrtr || exit 77
for i in rmnet_data3 r_rmnet_data2 wlan0; do
    ip link add $i type dummy
    {sysctl} --prefix=/net/ipv6/conf/$i {CTWO_MODEM}
    echo $i $(cat $conf/$i/accept_ra_defrtr)
done
""")
    r = subprocess.run(["unshare", "-rn", "bash", str(script)], capture_output=True, text=True)
    if r.returncode == 77 or "unshare" in r.stderr:
        pytest.skip(f"no network namespace here: {r.stderr}")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[:3] == ["rmnet_data3 0", "r_rmnet_data2 0", "wlan0 1"]
