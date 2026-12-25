# pocketarch-waydroid's network script as package() installs it: waydroid0 stays on iptables also on
# a kernel with nf_tables (plinius-kernel and ctwo-kernel since 6.1.196-5), where nft answers.
# Arch's package installs it with USE_NFTABLES=1, which would take an nftables table there. The
# phone's firewall is iptables-legacy: with forwarding off, plinius-forward-set's FORWARD policy
# drops what no rule there accepts, and Android's ACCEPT rules in nftables would not let its
# traffic past it. prepare() and package() run as in makepkg, on the pinned Waydroid commit of the
# source cache.

import re
import shutil
import subprocess

import pytest

from conftest import PKG
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

NAME = "pocketarch-waydroid"
NET = "usr/lib/waydroid/data/scripts/waydroid-net.sh"
# What lets Android's traffic through FORWARD (upstream) and patch 0006: only answers into the
# container, from it only DNS and DHCP to the phone, no adb
RULES = (
    "-I FORWARD -i ${LXC_BRIDGE} -j ACCEPT",
    "-I INPUT -i ${LXC_BRIDGE} -j DROP",
    "-I INPUT -i ${LXC_BRIDGE} -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
    "-I FORWARD -o ${LXC_BRIDGE} -j DROP",
    "-I OUTPUT -o ${LXC_BRIDGE} -p tcp --dport 5555 -j REJECT",
)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """(srcdir, pkgdir) after prepare() and package()."""
    work = tmp_path_factory.mktemp("waydroid-net")
    try:
        r = run_prepare(NAME, work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "LC_ALL": "C.UTF-8",
           "srcdir": str(work / "src"), "pkgdir": str(work / "pkg"), "startdir": str(PKG / NAME)}
    r = subprocess.run(["bash", "-c", 'set -eE; cd "$startdir"; source ./PKGBUILD; '
                        'cd "$srcdir"; package'], env=env, capture_output=True, text=True,
                       timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    yield work / "src", work / "pkg"
    shutil.rmtree(work, ignore_errors=True)


def takes_nftables(script, tmp_path):
    """Whether the script's use_nft() chooses nftables on a kernel with nf_tables: nft answers."""
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    (stubs / "nft").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "nft").chmod(0o755)
    text = script.read_text()
    setting = re.search(r'^LXC_USE_NFT="\w+"$', text, re.M).group(0)
    use_nft = re.search(r"^use_nft\(\) \{\n.*?^\}$", text, re.M | re.S).group(0)
    r = subprocess.run(["bash", "-c", f'{setting}\n{use_nft}\nNFT="$(command -v nft)"\nuse_nft'],
                       env={"PATH": f"{stubs}:/usr/bin:/bin"})
    return r.returncode == 0


def body(text, name):
    m = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}$", text, re.M | re.S)
    assert m, name
    return m.group(1)


def test_waydroid0_stays_on_iptables_with_nf_tables(built, tmp_path):
    _, pkg = built
    assert not takes_nftables(pkg / NET, tmp_path)


def test_arch_s_way_would_take_nftables(built, tmp_path):
    # The same Makefile with Arch's USE_NFTABLES=1: the switch the package leaves out
    src, _ = built
    dest = tmp_path / "arch"
    subprocess.run(["make", "-C", str(src / "waydroid"), "install", f"DESTDIR={dest}",
                    "USE_NFTABLES=1"], check=True, capture_output=True)
    assert takes_nftables(dest / NET, tmp_path)


def test_android_s_rules_are_where_the_forward_policy_is(built):
    _, pkg = built
    iptables = body((pkg / NET).read_text(), "start_iptables")
    for rule in RULES:
        assert f"$IPTABLES_BIN $use_iptables_lock {rule}" in iptables, rule
    # plinius-forward-set sets the policy of iptables-legacy's FORWARD (DROP while forwarding is
    # off), never one of nftables
    forward = (PKG / "pocketarch-forward/plinius-forward-set").read_text()
    assert re.search(r'for tool in iptables-legacy ip6tables-legacy; do\n\t+"\$tool" -w -P '
                     r'FORWARD "\$policy"', forward)
    assert "nft " not in forward


def test_the_tools_of_the_iptables_setup_are_dependencies():
    r = subprocess.run(["bash", "-c", '. ./PKGBUILD; printf "%s\\n" "${depends[@]}"'],
                       cwd=PKG / NAME, check=True, capture_output=True, text=True)
    depends = r.stdout.split()
    assert "iptables" in depends
    assert "nftables" not in depends
