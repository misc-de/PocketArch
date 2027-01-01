# The source of plinius-kernel: its source commit with the patches prepare() applies on top (none
# while every fix is in the commit), against the real files of that commit. Patches apply without
# fuzz, change no struct/union/enum/typedef definition (as genksyms sees it: a changed type the
# vendor modules reach changes the CRCs they import, and build() fails), and change header inline
# functions only where the config never compiles them. The merge of a linux-6.1.y release keeps
# the genksyms view of the types the vendor modules use, against the commit they were checked with.
# The files come from the commit's tarball next to the PKGBUILD (tools/kernel-source.sh) or from
# build/kernel-trial; without either the tests are skipped.
#
# The fixes below were the patches 0001-0010 of 6.1.193-101..111; since 6.1.194-1 they are part
# of the source commit.
#
# CVE-2025-68304 (0001): the Bluetooth receive path must look up hci_conn and take what it needs
# from it in one hdev->lock section, never with the lock dropped in between.
# 0002: l2cap_recv_acldata() must put the l2cap_conn reference it holds on every way out.
# 0003: no transfer may land in a missing buffer: MediaTek's AFE copy op writes into the buffer its
# hostless PCMs lack, silence and in-kernel transfers write into it without a driver op; the ADSP
# PCMs (the speaker) have no buffer either but copy into their own and must keep working.
# CVE-2026-99676 (0004, 0005): lockless socket lookups take their reference with acquire ordering
# and new socket refcounts are published with release ordering (arm64 is weakly ordered).
# CVE-2026-64109 (0006): unix_stream_data_wait() reads the tail of the receive queue and its
# length under the queue lock; 6.1 keeps the length check (sendpage() still grows the tail).
# CVE-2026-139098 (0007): tcp_abort() checks TCP_CLOSE again under the BH lock.
# CVE-2026-98980 (0008): a refwalk does not step onto a name unlinked under it while its mounts
# were looked up (it would reveal the entry those mounts covered).
# CVE-2026-99932 (0009): ufshcd_abort() no longer completes a command whose doorbell bit is clear.
# CVE-2024-56591 (0010): the works of a hci_conn are cancelled once more at the end of its
# deletion, since 6.1 cannot disable them.
#
# 6.1.194-2, patches 0001-0008:
# CVE-2026-143150 (0001): inet_csk_accept() takes fastopenq.lock for every TCP accept, so it never
# drops a request_sock that reqsk_fastopen_remove() still uses (6.1 has no syn_fastopen_child).
# CVE-2026-143604 (0002): fuse_direntplus_link() keeps its own inode reference across
# d_splice_alias(), which eats one on error.
# CVE-2026-143210 (0003): a failed zerocopy send gives back the truesize and accounting it added.
# CVE-2026-143234 (0004): a stolen fclone head goes back through kfree_skbmem().
# CVE-2026-90256 (0005): hci_conn::l2cap_data is set, cleared and read by l2cap_disconn_ind()
# under one lock of l2cap_core.c (struct hci_conn has no proto_lock in 6.1).
# CVE-2026-139085, CVE-2026-139082 (0006-0008): l2cap_sock_shutdown() and the deferred setup of
# l2cap_sock_recvmsg() take conn->lock before chan->lock through l2cap_chan_lock_conn().
#
# 6.1.194-3, patches 0009-0012:
# CVE-2026-142913, CVE-2026-142910 (0009, 0010): snd_pcm_delay(), snd_pcm_forward() and
# snd_pcm_rewind() hold a positive buffer_accessing count across their DMA sync, so HW_FREE cannot
# free the buffer under it.
# CVE-2026-143777 (0011): the writers of hdev->link_keys and SMP's key update take one mutex of
# hci_core.c (struct hci_dev has no link_keys_lock in 6.1).
# CVE-2026-143136 (0012): direct GRO pulls invalidate frag0 first, and dev_gro_receive() copies
# from frag0 only while frag0_len is set; gro.h stays as it is.
#
# 6.1.194-4, patch 0013 (no CVE, doc/confinement.md): an unconfined task of a regular user
# (uid 1000-60000) without CAP_MAC_ADMIN may not change its AppArmor profile, so a label names a
# program; system accounts (systemd's AppArmorProfile= after User=) and queries keep it.
#
# 6.1.194-5, patch 0014 (no CVE, doc/auracast.md): the management interface reports the
# controller's ISO Broadcaster and Sync Receiver LE features as the settings BlueZ checks before it
# offers a broadcast source or sink endpoint (Auracast), with the bits BlueZ's lib/mgmt.h has.
#
# 6.1.194-6, patch 0015 (no CVE, doc/auracast.md): BT_ISO_QOS takes the encryption flag and
# Broadcast Code from 6.4's longer layout (BlueZ's struct bt_iso_bcast_qos) and hands them to LE
# Create BIG and LE BIG Create Sync, so an Auracast broadcast can have a password. They stay out of
# struct hci_conn and struct bt_iso_qos; the code is wiped after use.
#
# 6.1.195-1: the patches 0001-0015 are commits of the source commit. 6.1.195 brings 0003, 0004,
# 0012 and upstream's version of 0011 itself: its link_keys_lock of struct hci_dev is again one
# static mutex of hci_core.c, and GRO uses 6.1.195's gro_pull_from_frag0(), which falls back to
# pskb_may_pull() once frag0_len is cleared.
#
# 6.1.196-1: header_ops->parse keeps two parameters (the bonding fix that adds one is not taken),
# xfrm_state and pci_dev keep their genksyms view, advertising sets stay addressed by their instance
# (android14-6.1 has no adv->handle), and the maple tree fix for an emptied tree is ported to
# mas_next_slot()/mas_prev_slot().
#
# 6.1.196-2, patches 0001-0003: copies of a packet's page fragments (0001, CVE-2026-146038) and
# pages appended to a packet (0002, CVE-2026-146177) take their page references with
# try_get_page(), which refuses a page at its limit; 0003 (CVE-2026-146023, our own 6.1 variant)
# lets ip6_dst_gc() skip a route cleanup another CPU runs instead of waiting for it, below
# net.ipv6.route.max_size, which 6.1 still has.
#
# 6.1.196-3: the patches 0001-0003 are commits of the source commit, which also merges
# android14-6.1 at android14-6.1-2026-12_r3 and is the source of ctwo-kernel too. unhashed_state
# of struct inet_connection_sock lives in android_kabi_reserved1 behind android14-6.1's
# inet_csk_unhashed_state()/inet_csk_set_unhashed_state() instead of our own ANDROID_KABI_USE.
# The Qualcomm modules of the Edge 50 Ultra reach types the MediaTek ones do not: xhci_hcd keeps
# dma_mask_bits (VIA VL805) in KABI slot 2, sdhci_host's tuning_err, ucsi_connector's lock_key,
# i3c_device's node and the sound/core.h include of sound/pcm.h are hidden from genksyms.
#
# 6.1.196-5, patches 0001-0002 (no CVE, doc/security.md#nf_tables): nf_tables is built for the
# firewalls of VPN apps. Its generation cursor lives in struct nftables_pernet instead of struct
# net (0001), so struct net is what the vendor modules were built against, without nf_tables; the
# helpers that read it are compiled only with nf_tables, which the vendor modules never had. Only
# CAP_NET_ADMIN of the initial user namespace reaches nf_tables and nft_compat (0002).
# 6.1.196-6, patches 0003-0004 (no CVE, doc/confinement.md#the-modem-past-ofono): the way to the
# modem for the phone's services only (test_release_kernel_modem_access.py runs them). Patch 0005
# (doc/confinement.md#labels): executable mappings of a memfd are checked as "/memfd:"
# (test_release_kernel_apparmor_memfd.py runs it). Patch 0006 (same page): no label by path in a user
# namespace (test_release_kernel_apparmor_userns.py runs it).
# Patch 0007 (same page): a person's program chooses no profile through one in complain mode either
# (test_release_kernel_apparmor_complain.py runs it).
# 6.1.196-7, patch 0008 (no CVE, doc/auracast.md#kernel): a broadcast in an advertising set a program
# made (test_release_kernel_per_adv.py runs it). 6.1.196-8: the same patch leaves that set on when BlueZ
# adds it again, and gives it a random address.
#
# 6.1.194: sk_buff keeps vlan_present (the vendor modules have the old VLAN helpers compiled in)
# and GRO compares the protocol on that check (CVE-2026-143201); l2cap_conn_del() cancels the
# works, which take conn->lock since 6.1.194, before it takes the lock, and deletes the HCI
# channel once; the cpufreq cache fixes run on android14-6.1's __resolve_freq().

import re
import shutil
import subprocess
import tarfile

import pytest

from conftest import PKG, REPO, TOOLS, load_script

KPKG = PKG / "plinius-kernel"
KMI = load_script(TOOLS / "kernel-kmi.py")

# Header inline functions a patch may change: stubs for a configuration this kernel does not use,
# with the option that must be on so they are never compiled
DISABLED_STUBS = {
    ("inline", "sco_recv_scodata"): "BT_BREDR",
    ("inline", "iso_recv"): "BT_LE",
}

# Every file the tests below read, besides those the patches touch (none since 6.1.196-3: the
# commit carries the former patches)
FILES = {
    "drivers/cpufreq/cpufreq.c", "drivers/ufs/core/ufshcd.c", "fs/fuse/readdir.c", "fs/namei.c",
    "include/linux/if_vlan.h", "include/linux/refcount.h", "include/linux/skbuff.h",
    "include/net/ip6_fib.h", "net/ipv4/ip_output.c", "net/ipv6/ip6_fib.c", "net/ipv6/route.c",
    "include/net/bluetooth/hci.h", "include/net/bluetooth/hci_core.h",
    "include/net/bluetooth/l2cap.h", "include/net/bluetooth/mgmt.h", "include/net/gro.h",
    "lib/maple_tree.c", "net/bluetooth/hci_sync.c", "net/ethernet/eth.c",
    "net/bluetooth/hci_conn.c", "net/bluetooth/hci_core.c", "net/bluetooth/hci_event.c",
    "net/bluetooth/iso.c", "net/bluetooth/l2cap_core.c", "net/bluetooth/l2cap_sock.c",
    "net/bluetooth/mgmt.c", "net/bluetooth/sco.c", "net/bluetooth/smp.c", "net/core/filter.c",
    "net/core/gro.c", "net/core/skbuff.c", "net/core/sock_reuseport.c", "net/ipv4/esp4_offload.c",
    "net/ipv4/inet_connection_sock.c", "net/ipv4/inet_hashtables.c",
    "net/ipv4/inet_timewait_sock.c", "net/ipv4/syncookies.c", "net/ipv4/tcp.c",
    "net/ipv4/tcp_fastopen.c", "net/ipv4/udp_offload.c", "net/ipv6/esp6_offload.c",
    "net/ipv6/inet6_hashtables.c", "net/unix/af_unix.c", "security/apparmor/domain.c",
    "sound/core/pcm_lib.c", "sound/core/pcm_native.c", "sound/soc/soc-component.c",
}

# The source commit of 6.1.193-plinius100..111, whose types the vendor modules were checked
# against (2560 CRCs): a later merge of linux-6.1.y keeps them as genksyms sees them
KMI_BASE = "68ec656752b738e6c420def339c66b98e8c36792"

# The types a linux-6.1.y merge changed, with the header that defines them; each keeps its
# genksyms view through a KABI slot, a hole or padding, or a __GENKSYMS__ shield
KMI_TYPES = {
    ("struct", "sk_buff"): "include/linux/skbuff.h",
    ("struct", "net_device"): "include/linux/netdevice.h",
    ("struct", "inet_connection_sock"): "include/net/inet_connection_sock.h",
    ("struct", "cpufreq_policy"): "include/linux/cpufreq.h",
    ("struct", "inet_bind_bucket"): "include/net/inet_hashtables.h",
    ("struct", "nf_queue_entry"): "include/net/netfilter/nf_queue.h",
    ("struct", "kernel_clone_args"): "include/linux/sched/task.h",
    ("struct", "phylink_pcs"): "include/linux/phylink.h",
    ("struct", "bpf_prog_aux"): "include/linux/bpf.h",
    ("enum", "bpf_iter_feature"): "include/linux/bpf.h",
    ("struct", "l2cap_conn"): "include/net/bluetooth/l2cap.h",
    ("struct", "saved_syn"): "include/net/request_sock.h",
    ("struct", "xsk_buff_pool"): "include/net/xsk_buff_pool.h",
    ("struct", "netns_nf"): "include/net/netns/netfilter.h",
    ("enum", "skb_drop_reason"): "include/net/dropreason.h",
    ("struct", "blkcg_gq"): "block/blk-cgroup.h",
    ("struct", "key"): "include/linux/key.h",
    ("struct", "io_uring_task"): "include/linux/io_uring_types.h",
    ("struct", "io_ring_ctx"): "include/linux/io_uring_types.h",
    ("struct", "kernfs_open_file"): "include/linux/kernfs.h",
    ("struct", "vlan_dev_priv"): "include/linux/if_vlan.h",
    ("struct", "unix_vertex"): "include/net/af_unix.h",
    ("struct", "mr_mfc"): "include/linux/mroute_base.h",
    ("struct", "tcp_request_sock"): "include/linux/tcp.h",
    ("struct", "xfrm_translator"): "include/net/xfrm.h",
    ("struct", "xfrm_state"): "include/net/xfrm.h",
    ("struct", "pci_dev"): "include/linux/pci.h",
    ("struct", "header_ops"): "include/linux/netdevice.h",
    ("struct", "snd_pcm_runtime"): "include/sound/pcm.h",
}

# Google's android14-6.1-2026-12_r3, whose KMI the Edge 50 Ultra's Qualcomm modules were built
# against (ctwo-kernel, the same source commit), and the types linux-6.1.y changed that only they
# reach: plinius-kernel took those changes as they were, the MediaTek modules never see them
KMI_BASE_GKI = "d5fd2bb1ed6e2ea9bc1301b88493dff624655475"
KMI_TYPES_GKI = {
    ("struct", "xhci_hcd"): "drivers/usb/host/xhci.h",
    ("struct", "sdhci_host"): "drivers/mmc/host/sdhci.h",
    ("struct", "ucsi_connector"): "drivers/usb/typec/ucsi/ucsi.h",
    ("struct", "i3c_device"): "include/linux/i3c/master.h",
}

pytestmark = pytest.mark.slow


def pkgbuild_var(name):
    m = re.search(rf"^{name}=(\S+)$", (KPKG / "PKGBUILD").read_text(), re.M)
    assert m, name
    return m.group(1)


def patches():
    r = subprocess.run(["bash", "-c", '. ./PKGBUILD; printf "%s\\n" "${source[@]}"'], cwd=KPKG,
                       check=True, capture_output=True, text=True)
    return [KPKG / s for s in r.stdout.splitlines() if s.endswith(".patch")]


def touched(patch):
    return re.findall(r"^\+\+\+ b/(\S+)$", patch.read_text(), re.M)


def fetch(commit, files, dest):
    """The files of the commit below dest, from its tarball or from build/kernel-trial."""
    tarball = KPKG / f"plinius-kernel-{commit}.tar.gz"
    repo = REPO / "build" / "kernel-trial"
    if tarball.is_file():
        prefix = f"plinius-kernel-{commit}/"
        with tarfile.open(tarball) as tar:
            for member in tar:
                rel = member.name.removeprefix(prefix)
                if member.isfile() and rel in files:
                    out = dest / rel
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(tar.extractfile(member).read())
        return
    if not (repo / ".git").exists():
        pytest.skip("no kernel source: neither the tarball of tools/kernel-source.sh nor build/kernel-trial")
    for rel in files:
        r = subprocess.run(["git", "-C", str(repo), "show", f"{commit}:{rel}"], capture_output=True)
        if r.returncode:
            pytest.skip(f"{commit} not in build/kernel-trial")
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(r.stdout)


@pytest.fixture(scope="module")
def trees(tmp_path_factory):
    """(original, patched) trees of the files the patches touch; patched is None without patches."""
    commit = pkgbuild_var("_kcommit")
    files = sorted({f for p in patches() for f in touched(p)} | FILES | set(KMI_TYPES.values())
                   | set(KMI_TYPES_GKI.values()))
    base = tmp_path_factory.mktemp("kernel-patches")
    orig, new = base / "orig", base / "new"
    fetch(commit, set(files), orig)
    missing = [f for f in files if not (orig / f).is_file()]
    assert not missing, f"not in {commit}: {missing}"
    shutil.copytree(orig, new)
    results = []
    for p in patches():
        r = subprocess.run(["patch", "-d", str(new), "-Np1", "-F0", "--no-backup-if-mismatch",
                            "-i", str(p)], capture_output=True, text=True)
        results.append((p.name, r.returncode, r.stdout + r.stderr))
    return orig, new, results


def test_patches_apply_without_fuzz(trees):
    _, new, results = trees
    failed = [(name, out) for name, rc, out in results if rc]
    assert not failed, failed
    assert not list(new.rglob("*.rej"))


# Types a patch may change: defined in a .c file whose exported symbols cannot reach them, so no
# CRC sees them (test_private_types_reach_no_export)
PRIVATE_TYPES = {
    ("net/bluetooth/iso.c", "iso_pinfo"),
    ("net/bluetooth/iso.c", "iso_bcast_qos_code"),
    ("net/bluetooth/hci_conn.c", "bis_create"),
}


# Types patch 0001 changes, each with the test that shows no vendor module sees the change
NF_TABLES_TYPES = {
    ("include/net/net_namespace.h", "net"): "test_struct_net_is_the_one_without_nf_tables",
    ("include/net/netfilter/nf_tables.h", "nftables_pernet"):
        "test_vendor_modules_import_nothing_of_nf_tables",
}

# Header inlines patch 0001 changes: compiled only with nf_tables, which the vendor modules' kernel
# (UT's config) does not build
NF_TABLES_INLINES = {
    ("include/net/netfilter/nf_tables.h", ("inline", "nft_gencursor_next")),
    ("include/net/netfilter/nf_tables.h", ("inline", "nft_genmask_cur")),
}

NET_H = "include/net/net_namespace.h"
NFT_H = "include/net/netfilter/nf_tables.h"
# Upstream's member of struct net, there only with nf_tables
NFT_MEMBER = ("#if defined(CONFIG_NF_TABLES) || defined(CONFIG_NF_TABLES_MODULE)\n"
              "\tstruct netns_nftables\tnft;\n#endif\n")


def changed_files(trees):
    orig, new, _ = trees
    return [p.relative_to(new) for p in new.rglob("*") if p.is_file()
            and p.read_bytes() != (orig / p.relative_to(new)).read_bytes()]


def test_patches_change_no_type_definitions(trees):
    orig, new, _ = trees
    changed = []
    for rel in changed_files(trees):
        old = KMI.definitions((orig / rel).read_text(errors="replace"), genksyms=True)
        now = KMI.definitions((new / rel).read_text(errors="replace"), genksyms=True)
        changed += [f"{rel}: {k[0]} {k[1]}" for k in sorted(set(old) | set(now))
                    if old.get(k) != now.get(k) and (str(rel), k[1]) not in PRIVATE_TYPES
                    and (str(rel), k[1]) not in NF_TABLES_TYPES]
    assert not changed, f"KMI types changed by a patch: {changed}"


def test_header_inlines_change_only_in_unused_stubs(trees):
    orig, new, _ = trees
    config = (KPKG / "config").read_text()
    for rel in changed_files(trees):
        if rel.suffix != ".h":
            continue
        old = KMI.inline_items((orig / rel).read_text(errors="replace"))
        now = KMI.inline_items((new / rel).read_text(errors="replace"))
        for key in sorted(set(old) | set(now)):
            if old.get(key) == now.get(key):
                continue
            # A new inline cannot be compiled into a vendor module built before it existed
            if key not in old:
                continue
            if (str(rel), key) in NF_TABLES_INLINES:
                assert "\n# CONFIG_NF_TABLES is not set\n" in config
                assert inside_nf_tables_block((new / rel).read_text(), key[1])
                continue
            assert key in DISABLED_STUBS, f"{rel}: inline {key} changed, compiled into modules"
            assert f"\nCONFIG_{DISABLED_STUBS[key]}=y\n" in config, (
                f"{key[1]}: its stub is compiled without CONFIG_{DISABLED_STUBS[key]}")


def inside_nf_tables_block(src, name):
    """True when the definition of the static inline name lies in an #if IS_ENABLED(CONFIG_NF_TABLES)
    block of src (nested conditionals counted)."""
    depth, inside = 0, None
    for line in src.splitlines():
        if re.match(r"\s*#\s*if", line):
            depth += 1
            if inside is None and line.strip() == "#if IS_ENABLED(CONFIG_NF_TABLES)":
                inside = depth
        elif re.match(r"\s*#\s*(else|elif)\b", line) and depth == inside:
            inside = None
        elif re.match(r"\s*#\s*endif\b", line):
            if depth == inside:
                inside = None
            depth -= 1
        elif re.match(rf"static inline [\w *]+\b{name}\(", line):
            return inside is not None
    raise AssertionError(f"no definition of {name}")


def function(src, name):
    """The body of the (non-static-inline) function definition name in src."""
    m = re.search(rf"^[a-z][\w *]*\b{name}\([^;{{]*\)\n\{{\n", src, re.M)
    assert m, f"no definition of {name}"
    end = src.index("\n}\n", m.end())
    return src[m.end():end]


def under_lock(body, *steps):
    """True when every step is in body between the first hci_dev_lock and the last hci_dev_unlock,
    and the lookup comes before the first unlock."""
    lock, unlock = body.find("hci_dev_lock(hdev)"), body.rfind("hci_dev_unlock(hdev)")
    lookup = body.find("hci_conn_hash_lookup_handle(hdev, handle)")
    return (0 <= lock < lookup < body.find("hci_dev_unlock(hdev)")
            and all(lock < body.find(s) < unlock for s in steps))


def test_hci_core_rx_leaves_the_lookup_to_the_protocols(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/hci_core.c").read_text()
    for name in ("hci_acldata_packet", "hci_scodata_packet", "hci_isodata_packet"):
        body = function(src, name)
        assert "hci_conn_hash_lookup_handle" not in body, f"{name} looks up hci_conn itself"
        assert "struct hci_conn" not in body, name


def test_l2cap_rx_holds_conn_before_the_lock_is_dropped(trees):
    _, new, _ = trees
    body = function((new / "net/bluetooth/l2cap_core.c").read_text(), "l2cap_recv_acldata")
    assert under_lock(body, "hci_conn_enter_active_mode(hcon", "hcon->l2cap_data",
                      "l2cap_conn_hold_unless_zero(conn)")
    # After the unlock nothing touches hcon any more
    assert "hcon" not in body[body.rfind("hci_dev_unlock(hdev)"):]


@pytest.mark.parametrize("path,name,data,use", [
    ("net/bluetooth/sco.c", "sco_recv_scodata", "hcon->sco_data", "sco_recv_frame(conn"),
    ("net/bluetooth/iso.c", "iso_recv", "hcon->iso_data", "iso_recv_conn(conn"),
])
def test_sco_iso_rx_use_conn_only_under_the_lock(trees, path, name, data, use):
    # 6.1's sco_conn and iso_conn have no reference count: the lock covers every use of conn,
    # as sco_conn_del() and iso_conn_del() free it under hdev->lock
    _, new, _ = trees
    body = function((new / path).read_text(), name)
    assert under_lock(body, data, use)
    assert "hcon" not in body[body.rfind("hci_dev_unlock(hdev)"):]


def test_l2cap_rx_puts_its_conn_reference_on_every_exit(trees):
    # Past the hold (and its "if (!conn)" exit) every way out passes l2cap_conn_put(conn):
    # one return at the very end, behind the put, and every goto to a label before that put
    _, new, _ = trees
    body = function((new / "net/bluetooth/l2cap_core.c").read_text(), "l2cap_recv_acldata")
    after = body[body.rfind("hci_dev_unlock("):]
    start = after.index("if (!conn)")
    tail = after[after.index("\n\t}\n", start) + 3:]
    put = tail.rfind("l2cap_conn_put(conn);")
    assert put >= 0, "no put of the reference"
    returns = [m.start() for m in re.finditer(r"\breturn\b", tail)]
    assert len(returns) == 1 and returns[0] > put, "a return skips l2cap_conn_put()"
    assert re.fullmatch(r"l2cap_conn_put\(conn\);\s*return 0;\s*", tail[put:]), (
        "the put is not the last step before the return")
    for label in set(re.findall(r"\bgoto (\w+);", tail)):
        m = re.search(rf"^{label}:$", tail, re.M)
        assert m and m.start() < put, f"goto {label} skips l2cap_conn_put()"


def test_pcm_without_a_buffer_keeps_driver_copy_ops(trees):
    # The ADSP PCMs (DSP_Playback_Primary: the speaker) have no dma_area but a copy op of their
    # own; refusing them silenced the speaker. pcm_sanity_check() stays as it is upstream.
    orig, new, _ = trees
    body = function((new / "sound/core/pcm_lib.c").read_text(), "pcm_sanity_check")
    assert body == function((orig / "sound/core/pcm_lib.c").read_text(), "pcm_sanity_check")
    assert "!substream->ops->copy_user && !runtime->dma_area" in body


def test_pcm_without_a_buffer_refuses_default_transfers(trees):
    # A write without data fills silence, and an in-kernel transfer without copy_kernel copies,
    # straight into dma_area
    _, new, _ = trees
    xfer = function((new / "sound/core/pcm_lib.c").read_text(), "__snd_pcm_lib_xfer")
    silence = xfer.index("transfer = fill_silence;")
    guard = re.search(r"if \(!is_playback \|\|\n\t\t    \(!substream->ops->fill_silence && "
                      r"!runtime->dma_area\)\)\n\t\t\treturn -EINVAL;", xfer)
    assert guard and guard.start() < silence, xfer
    kernel = xfer.index("else if (in_kernel) {")
    default = xfer.index("default_write_copy_kernel")
    guard = re.search(r"\t\telse if \(!runtime->dma_area\)\n\t\t\treturn -EINVAL;", xfer[kernel:])
    assert guard and kernel + guard.start() < default, xfer
    assert xfer.index("err = pcm_sanity_check(substream);") < xfer.index("writer(")


def test_afe_copy_op_refused_without_a_buffer(trees):
    # MediaTek's AFE op copies into the NULL dma_area of a hostless PCM, and hardened usercopy
    # restarts the phone; it sits in a vendor module, so the ASoC core tells it by its name
    _, new, _ = trees
    src = (new / "sound/soc/soc-component.c").read_text()
    copy = function(src, "snd_soc_pcm_component_copy_user")
    guard = re.search(r"if \(!substream->runtime->dma_area &&\n[\t ]+"
                      r"soc_component_copies_to_dma_area\(component\)\)\n\t+return -EINVAL;", copy)
    assert guard and guard.start() < copy.index("component->driver->copy_user("), copy
    m = re.search(r"^static noinline bool soc_component_copies_to_dma_area\(", src, re.M)
    assert m, "no soc_component_copies_to_dma_area()"
    helper = src[m.start():src.index("\n}\n", m.start())]
    assert 'afe_copy_user[] = "mtk_afe_pcm_copy_user";' in helper
    # The name of a module symbol comes as "name [module]": the whole name must match
    assert "sprint_symbol_no_offset(name, op);" in helper
    assert "!strncmp(name, afe_copy_user, len) &&" in helper
    assert "(name[len] == '\\0' || name[len] == ' ')" in helper
    # Any other op (the ADSP's ring buffer copy) goes on to the driver
    assert helper.rstrip().endswith("WRITE_ONCE(other_op, op);\n\treturn false;")


def test_pcm_without_a_buffer_gets_no_silence(trees):
    # sw_params silence_size makes snd_pcm_playback_silence() fill the same missing dma_area
    _, new, _ = trees
    body = function((new / "sound/core/pcm_lib.c").read_text(), "snd_pcm_playback_silence")
    guard = re.search(r"\tif \(!runtime->dma_area\)\n\t\treturn;", body)
    assert guard, "no early return without a buffer"
    assert guard.start() < body.index("fill_silence_frames(")
    assert guard.start() < body.index("runtime->silence_size")


def inline_body(src, name):
    """The body of the static inline function name in src."""
    m = re.search(rf"^static inline [^;{{]*\b{name}\([^;{{]*\)\n\{{\n", src, re.M)
    assert m, f"no inline {name}"
    return src[m.end():src.index("\n}\n", m.end())]


def test_refcount_has_acquire_and_release_helpers(trees):
    orig, new, _ = trees
    src = (new / "include/linux/refcount.h").read_text()
    assert "atomic_try_cmpxchg_acquire(&r->refs, &old, old + i)" in inline_body(
        src, "__refcount_add_not_zero_acquire")
    assert "__refcount_inc_not_zero_acquire(r, NULL)" in inline_body(
        src, "refcount_inc_not_zero_acquire")
    assert "atomic_set_release(&r->refs, n)" in inline_body(src, "refcount_set_release")
    # The existing helpers stay as they were: the vendor modules have them compiled in
    old = (orig / "include/linux/refcount.h").read_text()
    for name in ("__refcount_add_not_zero", "refcount_inc_not_zero", "refcount_set"):
        assert inline_body(src, name) == inline_body(old, name), name


@pytest.mark.parametrize("path,name", [
    ("net/ipv4/inet_hashtables.c", "__inet_lookup_established"),
    ("net/ipv6/inet6_hashtables.c", "__inet6_lookup_established"),
    ("net/ipv4/inet_timewait_sock.c", "inet_twsk_purge"),
])
def test_lockless_socket_lookups_acquire(trees, path, name):
    # The lookups that check the socket again after taking the reference (as upstream; the
    # IPv6 listener lookup and others keep the plain increment)
    _, new, _ = trees
    body = function((new / path).read_text(), name)
    assert "refcount_inc_not_zero_acquire(&sk->sk_refcnt)" in body
    assert "refcount_inc_not_zero(&sk->sk_refcnt)" not in body


def test_bpf_sk_assign_acquires(trees):
    _, new, _ = trees
    src = (new / "net/core/filter.c").read_text()
    start = src.index("BPF_CALL_3(bpf_sk_assign,")
    body = src[start:src.index("\n}\n", start)]
    assert "refcount_inc_not_zero_acquire(&sk->sk_refcnt)" in body


@pytest.mark.parametrize("path,stores", [
    ("net/ipv4/inet_connection_sock.c", ["&nreq->rsk_refcnt, 2 + 1", "&nreq->rsk_refcnt, 1"]),
    ("net/ipv4/syncookies.c", ["&req->rsk_refcnt, 1"]),
    ("net/ipv4/tcp_fastopen.c", ["&req->rsk_refcnt, 2"]),
    ("net/ipv4/inet_timewait_sock.c", ["&tw->tw_refcnt, 3"]),
])
def test_new_socket_refcounts_are_released(trees, path, stores):
    _, new, _ = trees
    src = (new / path).read_text()
    for store in stores:
        assert f"refcount_set_release({store});" in src, store
        assert f"refcount_set({store});" not in src, store


def test_request_migration_sets_the_refcount_after_the_timer(trees):
    _, new, _ = trees
    body = function((new / "net/ipv4/inet_connection_sock.c").read_text(), "reqsk_timer_handler")
    assert body.index("timer_setup(&nreq->rsk_timer") < body.index(
        "refcount_set_release(&nreq->rsk_refcnt, 2 + 1)")


def test_unix_data_wait_reads_the_tail_under_the_queue_lock(trees):
    _, new, _ = trees
    body = function((new / "net/unix/af_unix.c").read_text(), "unix_stream_data_wait")
    lock = body.index("spin_lock(&sk->sk_receive_queue.lock);")
    unlock = body.index("spin_unlock(&sk->sk_receive_queue.lock);")
    assert lock < body.index("skb_peek_tail(&sk->sk_receive_queue)") < unlock
    assert lock < body.index("tail_len = tail ? tail->len : 0;") < unlock
    # The length check stays (6.1's sendpage() appends to the tail), on the copy taken locked
    assert "tail_len != last_len" in body
    assert "tail->len" not in body[unlock:]


def test_tcp_abort_checks_close_again_under_the_bh_lock(trees):
    _, new, _ = trees
    body = function((new / "net/ipv4/tcp.c").read_text(), "tcp_abort")
    bh = body.index("bh_lock_sock(sk);")
    check = body.index("if (!listener && sk->sk_state == TCP_CLOSE)")
    assert bh < check < body.index("tcp_done_with_error(sk, err);")
    assert body.index("listener = true;") < bh
    # The early way out still unlocks and releases the socket
    out = body.index("\nout:\n")
    assert check < out and body.index("bh_unlock_sock(sk);", out) < body.index("release_sock(sk);", out)
    assert body.rstrip().endswith("return ret;")


def test_refwalk_refuses_a_name_unlinked_under_it(trees):
    _, new, _ = trees
    src = (new / "fs/namei.c").read_text()
    m = re.search(r"^static bool unlink_may_reveal\(", src, re.M)
    assert m, "no unlink_may_reveal()"
    helper = src[m.start():src.index("\n}\n", m.start())]
    # The exceptions come first: "..", LOOKUP_DOWN, a retry with LOOKUP_REVAL, a crossed mount
    checks = ["if (flags & WALK_NOFOLLOW)", "if (nd->flags & LOOKUP_REVAL)",
              "if (path->mnt != nd->path.mnt)", "if (likely(!cant_mount(dentry)))",
              "if (!d_unlinked(dentry))", "dput(path->dentry);"]
    pos = [helper.index(c) for c in checks]
    assert pos == sorted(pos), helper
    assert helper.count("return true;") == 1 and helper.rstrip().endswith("return true;")
    # Only the refwalk branch of step_into() checks, before it lets go of the old path
    body = function(src, "step_into")
    guard = body.index("if (unlikely(unlink_may_reveal(nd, flags, &path, dentry)))\n"
                       "\t\t\t\treturn ERR_PTR(-ESTALE);")
    rcu = body.index("if (nd->flags & LOOKUP_RCU) {")
    assert rcu < guard < body.index("dput(nd->path.dentry);") < body.index("nd->path = path;")


def test_ufs_abort_does_not_complete_a_finished_command(trees):
    _, new, _ = trees
    body = function((new / "drivers/ufs/core/ufshcd.c").read_text(), "ufshcd_abort")
    assert "__ufshcd_transfer_req_compl" not in body
    assert "without a notifying intr" not in body
    # The rest of the abort stays: try to abort, then clear the request
    assert "err = ufshcd_try_to_abort_task(hba, tag);" in body
    assert "ufshcd_clear_outstanding_reqs(hba, BIT(tag))" in body


def test_hci_conn_works_cancelled_at_the_end_of_the_deletion(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/hci_conn.c").read_text()
    body = function(src, "hci_conn_cleanup")
    works = ("disc_work", "auto_accept_work", "idle_work")
    cancels = [body.index(f"cancel_delayed_work_sync(&conn->{w});") for w in works]
    # After every step that may still drop the connection, before the sysfs reference goes
    for step in ("hci_chan_list_flush(conn);", "hci_conn_hash_del(hdev, conn);",
                 "conn->cleanup(conn);", "hdev->notify(hdev, HCI_NOTIFY_CONN_DEL);"):
        assert body.index(step) < min(cancels), step
    assert max(cancels) < body.index("hci_conn_del_sysfs(conn);")
    # hci_conn_del() still cancels them first, as before
    deletion = function(src, "hci_conn_del")
    for w in works:
        assert deletion.index(f"cancel_delayed_work_sync(&conn->{w});") < deletion.index(
            "hci_conn_cleanup(conn);")


@pytest.fixture(scope="module")
def kmi_base(tmp_path_factory):
    """The headers of KMI_TYPES in KMI_BASE."""
    base = tmp_path_factory.mktemp("kernel-kmi-base")
    fetch(KMI_BASE, set(KMI_TYPES.values()), base)
    return base


@pytest.fixture(scope="module")
def kmi_base_gki(tmp_path_factory):
    """The headers of KMI_TYPES_GKI in KMI_BASE_GKI."""
    base = tmp_path_factory.mktemp("kernel-kmi-base-gki")
    fetch(KMI_BASE_GKI, set(KMI_TYPES_GKI.values()), base)
    return base


def same_genksyms_view(base, new, key, path):
    config = (KPKG / "config").read_text()
    old = KMI.definitions(configured((base / path).read_text(errors="replace"), config),
                          genksyms=True)
    now = KMI.definitions(configured((new / path).read_text(errors="replace"), config),
                          genksyms=True)
    assert now[key] == old[key], f"{key[1]} changed for genksyms"


@pytest.mark.parametrize("key", sorted(KMI_TYPES), ids=lambda k: k[1])
def test_merged_types_keep_their_genksyms_view(trees, kmi_base, key):
    _, new, _ = trees
    same_genksyms_view(kmi_base, new, key, KMI_TYPES[key])


@pytest.mark.parametrize("key", sorted(KMI_TYPES_GKI), ids=lambda k: k[1])
def test_gki_types_keep_their_genksyms_view(trees, kmi_base_gki, key):
    _, new, _ = trees
    same_genksyms_view(kmi_base_gki, new, key, KMI_TYPES_GKI[key])


def configured(src, config):
    """src with its #ifdef/#ifndef CONFIG_* blocks resolved as the config builds them; other
    conditionals stay."""
    on = set(re.findall(r"^CONFIG_(\w+)=[ym]$", config, re.M))
    out, stack = [], []  # (resolved here, branch kept)
    for line in src.splitlines():
        active = all(keep for _, keep in stack)
        m = re.match(r"\s*#\s*(ifdef|ifndef)\s+CONFIG_(\w+)\s*$", line)
        if m:
            stack.append((True, (m.group(2) in on) == (m.group(1) == "ifdef")))
        elif re.match(r"\s*#\s*if", line):
            stack.append((False, True))
            if active:
                out.append(line)
        elif re.match(r"\s*#\s*else\b", line) and stack and stack[-1][0]:
            stack[-1] = (True, not stack[-1][1])
        elif re.match(r"\s*#\s*endif\b", line) and stack:
            ours, _ = stack.pop()
            if not ours and all(keep for _, keep in stack):
                out.append(line)
        elif active:
            out.append(line)
    return "\n".join(out) + "\n"


def test_sk_buff_keeps_vlan_present(trees):
    # The vendor modules have skb_vlan_tag_present() and __vlan_hwaccel_put_tag() compiled in,
    # with vlan_present as the first bit of its byte and remcsum_offload further on
    _, new, _ = trees
    skbuff = (new / "include/linux/skbuff.h").read_text()
    body = KMI.definitions(skbuff)[("struct", "sk_buff")]
    assert "__u8 vlan_present:1;" in body and "vlan_all" not in body
    assert body.index("__u8 vlan_present:1;") < body.index("__u8 remcsum_offload:1;")
    assert "#define PKT_VLAN_PRESENT_BIT\t0" in skbuff
    vlan = (new / "include/linux/if_vlan.h").read_text()
    assert "#define skb_vlan_tag_present(__skb)\t((__skb)->vlan_present)" in vlan
    assert "skb->vlan_present = 1;" in inline_body(vlan, "__vlan_hwaccel_put_tag")


def test_gro_compares_protocol_and_vlan_tag(trees):
    # CVE-2026-143201: packets of another protocol are not merged, on 6.1.193's vlan check
    _, new, _ = trees
    src = (new / "net/core/gro.c").read_text()
    start = src.index("static void gro_list_prepare(")
    body = src[start:src.index("\n}\n", start)]
    dev = body.index("diffs = (unsigned long)p->dev ^ (unsigned long)skb->dev;")
    proto = body.index("diffs |= p->protocol != skb->protocol;")
    vlan = body.index("diffs |= skb_vlan_tag_present(p) ^ skb_vlan_tag_present(skb);")
    tag = body.index("diffs |= skb_vlan_tag_get(p) ^ skb_vlan_tag_get(skb);")
    assert dev < proto < vlan < tag < body.index("diffs |= skb_metadata_differs(p, skb);")


def test_l2cap_conn_del_cancels_the_works_before_the_lock(trees):
    # info_timer, id_addr_update_work and pending_rx_work take conn->lock: cancelling them
    # synchronously with it held would wait on itself
    _, new, _ = trees
    body = function((new / "net/bluetooth/l2cap_core.c").read_text(), "l2cap_conn_del")
    lock = body.index("mutex_lock(&conn->lock);")
    for work in ("cancel_delayed_work_sync(&conn->info_timer);",
                 "cancel_work_sync(&conn->id_addr_update_work);",
                 "cancel_work_sync(&conn->pending_rx_work);"):
        assert body.count(work) == 1 and body.index(work) < lock, work
    # The HCI channel goes once, after the pointer is cleared (plinius22), under the lock
    assert body.count("hci_chan_del(") == 1
    clear = body.index("WRITE_ONCE(conn->hchan, NULL);")
    assert lock < clear < body.index("hci_chan_del(hchan);") < body.index(
        "mutex_unlock(&conn->lock);")


def test_l2cap_has_no_chan_lock_left(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/l2cap_core.c").read_text()
    assert "conn->chan_lock" not in src
    body = function(src, "l2cap_recv_acldata")
    assert body.index("mutex_lock(&conn->lock);") < body.index("\nunlock:\n\tmutex_unlock(&conn->lock);")


def test_cpufreq_cache_written_only_by_resolve_freq(trees):
    # cached_target_freq/cached_resolved_idx belong to the fast_switch path; set_policy and
    # __cpufreq_driver_target() no longer race with it
    _, new, _ = trees
    src = (new / "drivers/cpufreq/cpufreq.c").read_text()
    resolve = function(src, "__resolve_freq")
    assert "cached_" not in resolve and "*idx_p = idx;" in resolve
    public = function(src, "cpufreq_driver_resolve_freq")
    assert "&policy->cached_resolved_idx" in public and "policy->cached_target_freq = " in public
    target = function(src, "__cpufreq_driver_target")
    assert "__resolve_freq(policy, target_freq, relation, &idx);" in target
    assert "__target_index(policy, idx);" in target and "cached_resolved_idx" not in target


@pytest.mark.parametrize("path", ["net/bluetooth/hci_conn.c", "net/bluetooth/hci_core.c",
                                  "net/bluetooth/hci_event.c", "net/bluetooth/l2cap_core.c"])
def test_hci_error_codes_used_are_defined(trees, path):
    # android14-6.1 lacks some of linux-6.1.y's HCI error defines; 6.1.194 uses
    # HCI_ERROR_UNSUPPORTED_REMOTE_FEATURE, which has to be 0x1a (f6685a96c8c8)
    _, new, _ = trees
    defined = dict(re.findall(r"^#define (HCI_ERROR_\w+)\s+(0x[0-9a-f]+)",
                              (new / "include/net/bluetooth/hci.h").read_text(), re.M))
    used = set(re.findall(r"\bHCI_ERROR_\w+", (new / path).read_text()))
    assert used <= set(defined), sorted(used - set(defined))
    assert defined.get("HCI_ERROR_UNSUPPORTED_REMOTE_FEATURE") == "0x1a"


def test_fastopen_accept_always_takes_the_lock(trees):
    _, new, _ = trees
    body = function((new / "net/ipv4/inet_connection_sock.c").read_text(), "inet_csk_accept")
    check = body.index("if (sk->sk_protocol == IPPROTO_TCP) {")
    lock = body.index("spin_lock_bh(&queue->fastopenq.lock);")
    # tfo_listener is only looked at with the lock held
    assert check < lock < body.index("if (tcp_rsk(req)->tfo_listener) {") < body.index(
        "spin_unlock_bh(&queue->fastopenq.lock);")
    assert body.count("tcp_rsk(req)->tfo_listener") == 1


def test_fuse_direntplus_link_holds_its_inode_across_the_splice(trees):
    _, new, _ = trees
    body = function((new / "fs/fuse/readdir.c").read_text(), "fuse_direntplus_link")
    hold = body.index("ihold(inode); /* d_splice_alias() eats a reference */")
    splice = body.index("alias = d_splice_alias(inode, dentry);")
    error = body.index("if (IS_ERR(dentry)) {", splice)
    success = body.index("\t\tiput(inode);\n\t}\n", error)
    assert hold < splice < error
    # The error path lowers nlookup on the inode it still holds, then lets it go
    err = body[error:success]
    assert err.index("fi->nlookup--;") < err.index("iput(inode);") < err.index("return PTR_ERR(dentry);")
    assert "IS_ERR(inode)" not in body
    # Without an inode nothing is spliced
    assert body.index("return -ENOMEM;") < hold


def test_zerocopy_error_gives_the_accounting_back(trees):
    _, new, _ = trees
    body = function((new / "net/core/skbuff.c").read_text(), "skb_zerocopy_iter_stream")
    assert "unsigned int orig_truesize = skb->truesize;" in body
    trim = body.index("if (!___pskb_trim(skb, orig_len)) {")
    steps = ["skb->truesize -= delta_truesize;", "sk_wmem_queued_add(sk, -delta_truesize);",
             "if (!skb_zcopy_pure(skb))", "sk_mem_uncharge(sk, delta_truesize);"]
    pos = [body.index(st) for st in steps]
    assert trim < pos[0] and pos == sorted(pos)
    assert pos[-1] < body.index("skb->sk = save_sk;")


def test_stolen_heads_free_fclones_by_their_kind(trees):
    _, new, _ = trees
    src = (new / "net/core/skbuff.c").read_text()
    body = function(src, "napi_skb_free_stolen_head")
    fclone = body.index("if (skb->fclone != SKB_FCLONE_UNAVAILABLE) {")
    assert fclone < body.index("kfree_skbmem(skb);") < body.index("napi_skb_cache_put(skb);")
    partial = function(src, "kfree_skb_partial")
    assert "kmem_cache_free" not in partial and "kfree_skbmem(skb);" in partial


def test_l2cap_data_under_its_lock(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/l2cap_core.c").read_text()
    assert src.count("static DEFINE_SPINLOCK(l2cap_data_lock);") == 1
    lock, unlock = "spin_lock(&l2cap_data_lock);", "spin_unlock(&l2cap_data_lock);"
    ind = function(src, "l2cap_disconn_ind")
    assert ind.index(lock) < ind.index("conn = hcon->l2cap_data;") < ind.index(
        "ret = conn->disc_reason;") < ind.index(unlock)
    delete = function(src, "l2cap_conn_del")
    assert delete.index(lock) < delete.index("hcon->l2cap_data = NULL;") < delete.index(
        unlock) < delete.index("l2cap_conn_put(conn);")
    # l2cap_conn_add() publishes conn only once it is set up
    add = src[src.index("static struct l2cap_conn *l2cap_conn_add(struct hci_conn *hcon)\n{"):]
    add = add[:add.index("\n}\n")]
    publish = add.index(lock)
    assert add.index("conn->disc_reason = HCI_ERROR_REMOTE_USER_TERM;") < publish < add.index(
        "hcon->l2cap_data = conn;") < add.index(unlock)
    assert add.count("hcon->l2cap_data = conn;") == 1 and add.count("conn->hcon = hci_conn_get(hcon);") == 1


def test_l2cap_lock_conn_takes_conn_before_chan(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/l2cap_core.c").read_text()
    body = function(src, "l2cap_chan_lock_conn")
    hold = body.index("conn = l2cap_conn_hold_unless_zero(chan->conn);")
    mutex = body.index("mutex_lock(&conn->lock);")
    relock = body.index("l2cap_chan_lock(chan);", mutex)
    # The connection is checked again with both held, and the attempt repeated if it changed
    assert hold < body.index("l2cap_chan_unlock(chan);") < mutex < relock < body.index(
        "if (chan->conn != conn) {") < body.index("continue;")
    unlock = function(src, "l2cap_chan_unlock_conn")
    assert unlock.index("l2cap_chan_unlock(chan);") < unlock.index("mutex_unlock(&conn->lock);") < \
        unlock.index("l2cap_conn_put(conn);")
    close = function(src, "l2cap_chan_close_unlocked")
    assert close.index("l2cap_chan_lock_conn(chan)") < close.index("l2cap_chan_close(chan, reason);") < \
        close.index("l2cap_chan_unlock_conn(chan, have_conn);")


def test_l2cap_sock_shutdown_closes_with_conn_locked(trees):
    _, new, _ = trees
    body = function((new / "net/bluetooth/l2cap_sock.c").read_text(), "l2cap_sock_shutdown")
    assert "l2cap_chan_close(chan" not in body and "mutex_lock(" not in body
    release = body.index("sk->sk_shutdown |= SEND_SHUTDOWN;\n\trelease_sock(sk);")
    assert release < body.index("l2cap_chan_close_unlocked(chan, 0);") < body.index(
        "lock_sock(sk);", release)


def test_l2cap_deferred_setup_holds_conn_and_chan(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/l2cap_sock.c").read_text()
    body = function(src, "l2cap_sock_defer")
    locked = body.index("have_conn = l2cap_chan_lock_conn(chan);")
    # The socket lock comes last (conn > chan > sk) and is let go before the responses
    assert locked < body.index("lock_sock(sk);", locked)
    for rsp in ("__l2cap_ecred_conn_rsp_defer(chan);", "__l2cap_le_connect_rsp_defer(chan);",
                "__l2cap_connect_rsp_defer(chan);"):
        at = body.index(rsp)
        assert locked < body.rindex("release_sock(sk);", 0, at) < at < body.index(
            "l2cap_chan_unlock_conn(chan, have_conn);")
    assert body.index("err = -ENOTCONN;") < body.index("l2cap_chan_unlock_conn(chan, have_conn);")
    recv = function(src, "l2cap_sock_recvmsg")
    assert "rsp_defer" not in recv
    assert recv.index("err = l2cap_sock_defer(sk);") < recv.index("bt_sock_recvmsg")


@pytest.mark.parametrize("name,sync", [
    ("snd_pcm_delay", "snd_pcm_dma_buffer_sync(substream, SNDRV_DMA_SYNC_CPU);"),
    ("snd_pcm_forward", "snd_pcm_dma_buffer_sync(substream, SNDRV_DMA_SYNC_DEVICE);"),
    ("snd_pcm_rewind", "snd_pcm_dma_buffer_sync(substream, SNDRV_DMA_SYNC_DEVICE);"),
])
def test_pcm_sync_holds_buffer_access(trees, name, sync):
    # A positive buffer_accessing count from before the state check to after the DMA sync makes
    # HW_FREE (which takes it negative) fail with -EBUSY instead of freeing the buffer
    _, new, _ = trees
    body = function((new / "sound/core/pcm_native.c").read_text(), name)
    take = body.index("if (!atomic_inc_unless_negative(&runtime->buffer_accessing))\n\t\treturn -EBUSY;")
    give = body.index("atomic_dec(&runtime->buffer_accessing);")
    assert take < body.index("snd_pcm_stream_lock_irq(substream);") < body.index(sync) < give
    assert body.count("atomic_dec(&runtime->buffer_accessing);") == 1
    # No way out between taking and giving back the count
    assert "return" not in body[body.index("return -EBUSY;") + 1:give]
    assert body.rstrip().endswith(("return ret;", "return err;"))


def test_pcm_hw_free_still_excludes_buffer_access(trees):
    _, new, _ = trees
    body = function((new / "sound/core/pcm_native.c").read_text(), "snd_pcm_hw_free")
    assert body.index("result = snd_pcm_buffer_access_lock(runtime);") < body.index(
        "result = do_hw_free(substream);")


def test_link_key_writers_take_the_link_keys_lock(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/hci_core.c").read_text()
    assert src.count("static DEFINE_MUTEX(link_keys_lock);") == 1
    lock, unlock = "mutex_lock(&link_keys_lock);", "mutex_unlock(&link_keys_lock);"
    for name, step in (("hci_link_keys_clear", "list_del_rcu(&key->list);"),
                       ("hci_remove_link_key", "list_del_rcu(&key->list);"),
                       ("hci_del_link_key", "list_del_rcu(&key->list);"),
                       ("hci_add_link_key", "key = __hci_add_link_key(hdev, conn, bdaddr, val, type, pin_len,")):
        body = function(src, name)
        assert body.index(lock) < body.index(step) < body.rindex(unlock), name
    # The early exit of hci_remove_link_key() lets go of the lock
    remove = function(src, "hci_remove_link_key")
    assert remove.index(unlock) < remove.index("return -ENOENT;")
    assert "lockdep_assert_held(&link_keys_lock);" in function(src, "__hci_add_link_key")
    assert function(src, "hci_link_keys_lock").strip() == lock
    assert function(src, "hci_link_keys_unlock").strip() == unlock
    # hci_del_link_key() removes the key only while it is still on the list
    delete = function(src, "hci_del_link_key")
    assert delete.index("if (k == key) {") < delete.index("list_del_rcu(&key->list);")
    # The lock is not in struct hci_dev: the vendor modules see that type
    header = (new / "include/net/bluetooth/hci_core.h").read_text()
    assert "link_keys_lock" not in KMI.definitions(header)[("struct", "hci_dev")]


def test_smp_updates_link_keys_under_the_lock(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/smp.c").read_text()
    body = function(src, "smp_notify_keys")
    lock = body.index("hci_link_keys_lock(hdev);")
    steps = ["key = __hci_add_link_key(hdev,", "mgmt_new_link_key(hdev, key, persistent);",
             "list_del_rcu(&key->list);", "kfree_rcu(key, rcu);", "hci_link_keys_unlock(hdev);"]
    pos = [body.index(st) for st in steps]
    assert lock < pos[0] and pos == sorted(pos)
    assert "hci_add_link_key(" not in body.replace("__hci_add_link_key(", "")
    # hdev->lock stays out of it (ordered before the channel lock SMP holds)
    assert "hci_dev_lock(" not in body


def test_link_key_notify_deletes_debug_keys_by_reference(trees):
    _, new, _ = trees
    body = function((new / "net/bluetooth/hci_event.c").read_text(), "hci_link_key_notify_evt")
    assert "list_del_rcu(" not in body and "kfree_rcu(" not in body
    assert body.index("key->type == HCI_LK_DEBUG_COMBINATION") < body.index(
        "hci_del_link_key(hdev, key);")


def test_gro_pulls_from_frag0_only_while_it_is_valid(trees):
    _, new, _ = trees
    src = (new / "net/core/gro.c").read_text()
    helper = function(src, "gro_pull_from_frag0")
    assert helper.index("if (grow <= 0)\n\t\treturn true;") < helper.index(
        "if (unlikely(!NAPI_GRO_CB(skb)->frag0_len))\n\t\treturn pskb_may_pull(skb, hlen);") < helper.index(
        "memcpy(skb_tail_pointer(skb), NAPI_GRO_CB(skb)->frag0, grow);")
    # The former own helper of the 6.12 port is gone with 6.1.195's fix
    assert "gro_try_pull_from_frag0" not in src
    body = function(src, "dev_gro_receive")
    assert "\npull:\n" not in body
    # A held packet has its headers in the linear part before it goes on the list
    hold = body.index("if (unlikely(!gro_pull_from_frag0(skb, skb_gro_offset(skb))))\n\t\tgoto normal;")
    assert body.index("if (NAPI_GRO_CB(skb)->flush)\n\t\tgoto normal;") < hold < body.index(
        "list_add(&skb->list, &gro_list->list);")
    normal = body.index("\nnormal:\n")
    assert re.fullmatch(
        r"\s*ret = GRO_NORMAL;\s*gro_pull_from_frag0\(skb, skb_gro_offset\(skb\)\);\s*goto ok;\s*",
        body[normal + len("\nnormal:\n"):])


@pytest.mark.parametrize("path,name,pull", [
    ("net/ipv4/udp_offload.c", "udp_gro_receive_segment",
     "if (!pskb_may_pull(skb, skb_gro_offset(skb))) {"),
    ("net/ipv4/esp4_offload.c", "esp4_gro_receive", "if (!pskb_pull(skb, offset))"),
    ("net/ipv6/esp6_offload.c", "esp6_gro_receive", "if (!pskb_pull(skb, offset))"),
])
def test_gro_direct_pulls_invalidate_frag0_first(trees, path, name, pull):
    _, new, _ = trees
    body = function((new / path).read_text(), name)
    assert body.count(pull) == 1
    at = body.index(pull)
    assert body.rindex("skb_gro_frag0_invalidate(skb);", 0, at) == body.rindex(";", 0, at) - len(
        "skb_gro_frag0_invalidate(skb)")


def test_gro_header_slow_invalidates_frag0_before_the_pull(trees):
    # 6.1.195 invalidates frag0 before the slow pull, which can free what frag0 points to even
    # when it fails. 6.1's helper clears pointer and length, so skb_gro_network_header() falls
    # back to skb->data; the vendor modules have the former order compiled in, which clears
    # both after a successful pull and is no less safe for the kernel's own GRO handlers.
    _, new, _ = trees
    gro = (new / "include/net/gro.h").read_text()
    slow = inline_body(gro, "skb_gro_header_slow")
    assert slow.index("skb_gro_frag0_invalidate(skb);") < slow.index("if (!pskb_may_pull(skb, hlen))")
    assert slow.count("skb_gro_frag0_invalidate(skb);") == 1
    invalidate = inline_body(gro, "skb_gro_frag0_invalidate")
    assert "NAPI_GRO_CB(skb)->frag0 = NULL;" in invalidate
    assert "NAPI_GRO_CB(skb)->frag0_len = 0;" in invalidate


def test_apparmor_unconfined_regular_user_cannot_choose_a_profile(trees):
    _, new, _ = trees
    src = (new / "security/apparmor/domain.c").read_text()
    helper = function(src, "aa_regular_user")
    assert "from_kuid(&init_user_ns, kuid)" in helper
    assert "return (uid >= 1000 && uid <= 60000) || uid_is_login_or_app(kuid);" in helper
    body = function(src, "aa_change_profile")
    person = body.index("person = !(flags & AA_CHANGE_TEST) && aa_regular_user(current_uid()) &&\n"
                        "\t\t !capable(CAP_MAC_ADMIN);\n")
    guard = body.index("if (person && unconfined(label)) {")
    assert person < guard
    refusal = body[guard:body.index("}", guard)]
    assert "error = -EPERM;" in refusal and "goto audit;" in refusal
    # After the request is known (the audit names it), before the name is parsed or a null
    # profile is made for it, and before any label is built or replaced
    assert body.index("op = OP_CHANGE_PROFILE;") < guard < body.index("aa_label_parse(")
    assert guard < body.index("aa_replace_current_label(") and guard < body.index("aa_set_current_onexec(")
    # change_hat stays refused to every unconfined task, as before
    assert 'info = "unconfined can not change_hat";' in function(src, "aa_change_hat")


def test_mgmt_reports_iso_broadcaster_and_sync_receiver(trees):
    _, new, _ = trees
    # The values of BlueZ (lib/mgmt.h) and of the Core spec's LE feature bits 30 and 31
    mgmt_h = (new / "include/net/bluetooth/mgmt.h").read_text()
    assert re.search(r"^#define MGMT_SETTING_ISO_BROADCASTER\tBIT\(20\)$", mgmt_h, re.M)
    assert re.search(r"^#define MGMT_SETTING_ISO_SYNC_RECEIVER\tBIT\(21\)$", mgmt_h, re.M)
    hci_h = (new / "include/net/bluetooth/hci.h").read_text()
    assert re.search(r"^#define HCI_LE_ISO_BROADCASTER\t+0x40$", hci_h, re.M)
    assert re.search(r"^#define HCI_LE_ISO_SYNC_RECEIVER\t+0x80$", hci_h, re.M)
    core = (new / "include/net/bluetooth/hci_core.h").read_text()
    assert "#define sync_recv_capable(dev) ((dev)->le_features[3] & HCI_LE_ISO_SYNC_RECEIVER)\n" in core
    src = (new / "net/bluetooth/mgmt.c").read_text()
    # BlueZ checks the current settings; supported keeps current a part of it
    for name in ("get_supported_settings", "get_current_settings"):
        body = function(src, name)
        assert "\tif (bis_capable(hdev))\n\t\tsettings |= MGMT_SETTING_ISO_BROADCASTER;\n" in body, name
        assert "\tif (sync_recv_capable(hdev))\n\t\tsettings |= MGMT_SETTING_ISO_SYNC_RECEIVER;\n" in body, name


def test_private_types_reach_no_export(trees):
    # genksyms sees a type of a .c file only through what that file exports
    _, new, _ = trees
    for path in sorted({p for p, _ in PRIVATE_TYPES}):
        src = (new / path).read_text()
        names = {n for p, n in PRIVATE_TYPES if p == path}
        assert not path.startswith("include/"), path
        for sym in re.findall(r"^EXPORT_SYMBOL(?:_GPL)?\((\w+)\);", src, re.M):
            m = re.search(rf"^[a-z][\w *]*\b{sym}\(([^;{{]*)\)\n\{{", src, re.M)
            assert m, f"no definition of {sym} in {path}"
            head = src[m.start():m.end()]
            assert not any(n in head for n in names), f"{sym} reaches {names}"
    assert not re.search(r"^EXPORT_SYMBOL", (new / "net/bluetooth/iso.c").read_text(), re.M)


def test_iso_takes_the_broadcast_code_of_the_longer_qos(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/iso.c").read_text()
    # BlueZ's struct bt_iso_bcast_qos: 6.1's struct bt_iso_qos (32 bytes), then encryption at
    # offset 32 and bcode at 33; the private struct has that layout
    assert re.search(r"struct iso_bcast_qos_code \{\n\tstruct bt_iso_qos\tqos;\n"
                     r"\t__u8\t+encryption;\n\t__u8\t+bcode\[16\];\n\};", src)
    body = function(src, "iso_sock_setsockopt")
    case = body[body.index("case BT_ISO_QOS:"):body.index("case BT_ISO_BASE:")]
    assert "if (optlen >= offsetofend(struct iso_bcast_qos_code, bcode)) {" in case
    # Only 0x01 encrypts (unicast leaves the bytes unused); a short QoS clears an earlier code
    assert "iso_pi(sk)->bc_encryption = bq.encryption == 0x01;" in case
    assert "memzero_explicit(&bq, sizeof(bq));" in case
    short = case[case.index("} else {"):]
    assert "iso_pi(sk)->bc_encryption = 0x00;" in short and "memzero_explicit(iso_pi(sk)->bc_code" in short
    # The QoS checks stay in front: a rejected QoS changes nothing
    assert case.index("check_qos(&qos)") < case.index("offsetofend")
    assert "memzero_explicit(iso_pi(sk)->bc_code" in function(src, "iso_sock_destruct")
    assert ("iso_pi(sk)->base, iso_pi(sk)->bc_encryption,\n\t\t\t       iso_pi(sk)->bc_code);"
            in function(src, "iso_connect_bis"))
    assert "iso_pi(sk)->bc_encryption,\n\t\t\t\t\t\t     iso_pi(sk)->bc_code);" in src


def test_hci_conn_sends_the_broadcast_code_and_wipes_it(trees):
    _, new, _ = trees
    src = (new / "net/bluetooth/hci_conn.c").read_text()
    for name, cmd in (("hci_le_create_big", "cp.bis"), ("hci_le_big_create_sync", "pdu.cp")):
        body = function(src, name)
        assert f"{cmd}.encryption = encryption;" in body, name
        assert f"memcpy({cmd}.bcode, bcode, sizeof({cmd}.bcode));" in body, name
        send = body.index("hci_send_cmd(")
        assert body.index("memzero_explicit(", send) > send, f"{name} keeps the code on the stack"
        assert body.rstrip().endswith("return err;"), name
    # The code travels with the hci_conn reference and is freed with it on every way
    connect = function(src, "hci_connect_bis")
    assert "bc->conn = hci_conn_get(conn);" in connect
    assert "hci_cmd_sync_queue(hdev, create_big_sync, bc," in connect
    assert connect.count("kfree_sensitive(bc);") == 2
    done = function(src, "create_big_complete")
    assert done.rstrip().endswith("hci_conn_put(conn);\n\tkfree_sensitive(bc);")
    assert "bc->encryption" in function(src, "create_big_sync")


def test_header_parse_keeps_its_two_parameters(trees):
    # The vendor modules import eth_header_parse() and have dev_parse_header() compiled in: a third
    # parameter would put haddr where the kernel reads dev
    _, new, _ = trees
    ops = KMI.definitions((new / "include/linux/netdevice.h").read_text())[("struct", "header_ops")]
    assert "int (*parse)(const struct sk_buff *skb, unsigned char *haddr);" in ops
    assert "return dev->header_ops->parse(skb, haddr);" in inline_body(
        (new / "include/linux/netdevice.h").read_text(), "dev_parse_header")
    assert re.search(r"^int eth_header_parse\(const struct sk_buff \*skb, unsigned char \*haddr\)$",
                     (new / "net/ethernet/eth.c").read_text(), re.M)
    # The loop the reverted fix bounds needs stacked bonding or team devices
    config = (KPKG / "config").read_text()
    assert "# CONFIG_BONDING is not set" in config and "# CONFIG_NET_TEAM is not set" in config


def test_xfrm_gc_list_has_storage_of_its_own(trees):
    # 6.1.196's fix: gclist no longer shares bydst, which RCU readers may still walk; the new
    # member is added at the end, bydst stays where the union was
    _, new, _ = trees
    src = (new / "include/net/xfrm.h").read_text()
    body = src[src.index("struct xfrm_state {"):]
    body = body[:body.index("\n};\n")]
    real = body[body.index("#else"):]
    assert real.index("struct hlist_node\tbydst;") < real.index("struct hlist_node\tbysrc;")
    assert body.rstrip().endswith("struct hlist_node\tgclist;\n#endif")
    assert body.count("gclist;") == 2  # the union of the genksyms view and the own member


def test_pci_dev_firmware_bus_number_in_padding(trees):
    _, new, _ = trees
    src = (new / "include/linux/pci.h").read_text()
    body = src[src.index("struct pci_dev {"):]
    body = body[:body.index("\n};\n")]
    assert "#define PCI_NUM_RESET_METHODS 7" in src  # 7 bytes, the 8th is padding
    after = body[body.index("u8 reset_methods[PCI_NUM_RESET_METHODS];"):]
    assert after.index("unsigned char\tfw_sec_busnr;") < after.index("ANDROID_KABI_RESERVE(1);")
    assert body.count("fw_sec_busnr") == 1


def test_advertising_sets_are_addressed_by_their_instance(trees):
    # android14-6.1's adv_info has no handle apart from the instance
    _, new, _ = trees
    adv = KMI.definitions((new / "include/net/bluetooth/hci_core.h").read_text())[("struct", "adv_info")]
    assert "handle" not in adv
    assert "adv->handle" not in (new / "net/bluetooth/hci_sync.c").read_text()


def test_maple_tree_restart_into_a_tree_without_nodes(trees):
    # Port of "maple_tree: fix rcu reader NULL dereference after the tree is emptied" to
    # android14-6.1's iterators: a restart after a dead node that finds no node ends the walk
    _, new, _ = trees
    src = (new / "lib/maple_tree.c").read_text()
    assert "mas_rewalk_if_dead" not in src
    for name, end in (("mas_next_slot", "return mas_next_no_node(mas);"),
                      ("mas_prev_slot", "entry = mas_prev_no_node(mas, save_point, min);")):
        m = re.search(rf"^(?:static )?void \*{name}\(struct ma_state \*mas, [^)]*\)\n\{{\n", src, re.M)
        assert m, name
        body = src[m.end():src.index("\n}\n", m.end())]
        dead = body[body.index("\ndead:\n"):]
        assert dead.index("mas_rewalk(mas, save_point);") < dead.index(
            "if (likely(mas_searchable(mas)))\n\t\tgoto retry;") < dead.index(end), name
        # Every dead node goes there, none restarts on its own
        assert body.count("goto retry;") == 1, name
    # Both helpers come before their callers
    assert src.index("static inline void *mas_next_no_node(") < src.index("static void *mas_prev_slot(")


def definition(src, name):
    """Like function(), also for a definition whose return type stands on the line before."""
    m = re.search(rf"^(?:[a-z][\w *]*\b)?{name}\([^;{{]*\)\n\{{\n", src, re.M)
    assert m, f"no definition of {name}"
    return src[m.end():src.index("\n}\n", m.end())]


SKB_FRAG_COPIES = ("__pskb_copy_fclone", "pskb_expand_head", "skb_zerocopy",
                   "pskb_carve_inside_header", "pskb_carve_inside_nonlinear")


def test_skb_frag_copies_take_limited_references(trees):
    # 0001: every copy of fragment references can fail at the page's limit, and gives back what
    # it took when it does
    _, new, _ = trees
    hdr = (new / "include/linux/skbuff.h").read_text()
    m = re.search(r"^static __always_inline __must_check bool skb_frag_try_ref\(struct sk_buff \*skb,"
                  r"\n\s+int f\)\n\{\n", hdr, re.M)
    assert m
    assert "return page && try_get_page(page);" in hdr[m.end():hdr.index("\n}\n", m.end())]
    all_refs = inline_body(hdr, "skb_frags_try_ref")
    assert all_refs.index("if (unlikely(!skb_frag_try_ref(skb, i))) {") < all_refs.index(
        "while (i--)\n\t\t\t\t__skb_frag_unref(&skb_shinfo(skb)->frags[i], false);")
    src = (new / "net/core/skbuff.c").read_text()
    for name in SKB_FRAG_COPIES:
        body = definition(src, name)
        assert "skb_frag_ref(" not in body, name
        assert "skb_frag_try_ref(" in body or "!skb_frags_try_ref(skb)" in body, name
    copy = function(src, "__pskb_copy_fclone")
    assert copy.index("if (!skb_frag_try_ref(n, i)) {") < copy.index(
        "skb_shinfo(n)->nr_frags = i;\n\t\t\t\tkfree_skb(n);")
    zerocopy = definition(src, "skb_zerocopy")
    assert "skb_shinfo(to)->nr_frags = j;\n\t\t\treturn -ENOMEM;" in zerocopy
    carve = function(src, "pskb_carve_inside_nonlinear")
    fail = carve[carve.index("if (!skb_frag_try_ref(skb, i)) {"):]
    assert fail.index("__skb_frag_unref(&shinfo->frags[k], false);") < fail.index(
        "kfree(data);") < fail.index("return -ENOMEM;")


def test_appended_pages_take_limited_references(trees):
    # 0002: skb_append_pagefrags() refuses a page at its limit with -EFAULT; 6.1's two callers
    # neither retry nor turn it into -EMSGSIZE
    _, new, _ = trees
    body = function((new / "net/core/skbuff.c").read_text(), "skb_append_pagefrags")
    assert "get_page(page);" not in body.replace("try_get_page(page)", "")
    assert body.index("if (!try_get_page(page))\n\t\t\treturn -EFAULT;") < body.index(
        "skb_fill_page_desc_noacc(skb, i, page, offset, size);")
    unix = function((new / "net/unix/af_unix.c").read_text(), "unix_stream_sendpage")
    efault = unix.index("if (err == -EFAULT) {")
    assert efault < unix.index("spin_unlock(&other->sk_receive_queue.lock);\n\t\tgoto err_state_unlock;")
    assert efault < unix.index("if (err) {\n\t\ttail = skb;\n\t\tgoto alloc_skb;")
    ip = (new / "net/ipv4/ip_output.c").read_text()
    start = ip.index("ssize_t\tip_append_page(")
    append = ip[start:ip.index("\n}\n", start)]
    assert "err = skb_append_pagefrags(skb, page, offset, len);\n\t\tif (err)\n\t\t\tgoto error;" in append
    assert "err = -EMSGSIZE;\n\t\t\tgoto error;\n\t\t}\n\n\t\tskb_shinfo(skb)->flags" not in append


def test_ipv6_dst_gc_skips_a_running_cleanup_below_max_size(trees):
    # 0003: below max_size ip6_dst_gc() only tries the lock and tests the interval under it;
    # past max_size it waits, as dst_alloc() then fails without a run
    _, new, _ = trees
    fib = (new / "net/ipv6/ip6_fib.c").read_text()
    try_run = function(fib, "fib6_try_run_gc")
    lock = try_run.index("if (!spin_trylock_bh(&net->ipv6.fib6_gc_lock))\n\t\treturn false;")
    test = try_run.index("run = !time_after(net->ipv6.ip6_rt_last_gc + min_interval, jiffies);")
    assert lock < test < try_run.index("__fib6_run_gc(") < try_run.index(
        "spin_unlock_bh(&net->ipv6.fib6_gc_lock);")
    run = function(fib, "fib6_run_gc")
    assert run.index("spin_lock_bh(&net->ipv6.fib6_gc_lock);") < run.index("__fib6_run_gc(expires, net);")
    assert "lockdep_assert_held(&net->ipv6.fib6_gc_lock);" in fib
    assert "bool fib6_try_run_gc(struct net *net, int min_interval);" in (
        new / "include/net/ip6_fib.h").read_text()
    gc = function((new / "net/ipv6/route.c").read_text(), "ip6_dst_gc")
    assert gc.index("if (entries > rt_max_size)\n\t\tfib6_run_gc(") < gc.index(
        "else if (!fib6_try_run_gc(net, rt_min_interval))\n\t\tgoto out;") < gc.index(
        "entries = dst_entries_get_slow(ops);\n\tif (entries < ops->gc_thresh)")
    # dst_alloc() still fails only when the cleanup leaves more than max_size
    assert "return entries > rt_max_size;" in gc


def test_unhashed_state_only_through_the_android14_accessors(trees):
    """android14-6.1 keeps unhashed_state in android_kabi_reserved1 when the KABI reserves are
    on (GKI): a direct icsk->unhashed_state would not build there, a second KABI_USE of slot 1
    would give it other storage than the accessors read."""
    _, new, _ = trees
    header = (new / "include/net/inet_connection_sock.h").read_text()
    body = header[header.index("struct inet_connection_sock {"):]
    body = body[:body.index("\n};")]
    assert "ANDROID_KABI_RESERVE(1);" in body
    assert "ANDROID_KABI_USE(1" not in body
    getter = inline_body(header, "inet_csk_unhashed_state")
    setter = inline_body(header, "inet_csk_set_unhashed_state")
    assert "android_kabi_reserved1" in getter and "android_kabi_reserved1 = state" in setter
    for rel in ("net/ipv4/inet_connection_sock.c", "net/ipv4/inet_hashtables.c",
                "net/ipv4/inet_timewait_sock.c", "net/core/sock_reuseport.c"):
        src = (new / rel).read_text()
        assert not re.search(r"(->|\.)unhashed_state\b", src), rel
        assert "unhashed_state(" in src, rel


def test_new_members_of_qualcomm_reached_types_keep_the_layout(trees):
    """What genksyms does not see must not move a member either: dma_mask_bits in a KABI slot,
    the others at the end, of the same size, or empty."""
    _, new, _ = trees
    xhci = (new / "drivers/usb/host/xhci.h").read_text()
    body = xhci[xhci.index("struct xhci_hcd {"):]
    body = body[:body.index("\n};")]
    assert "ANDROID_KABI_USE(2, unsigned int dma_mask_bits);" in body
    assert len(re.findall(r"\bdma_mask_bits\);", body)) == 1
    assert re.search(r"int\s+page_size;\n\s*/\*[^*]*\*/\n\s*int\s+page_shift;", body)
    sdhci = (new / "drivers/mmc/host/sdhci.h").read_text()
    assert re.search(r"#ifdef __GENKSYMS__\n\s*unsigned int\s+tuning_err;.*\n#else\n\s*int\s+tuning_err;",
                     sdhci)
    i3c = (new / "include/linux/i3c/master.h").read_text()
    dev = i3c[i3c.index("struct i3c_device {"):]
    dev = dev[:dev.index("\n};") + 3]
    assert dev.rstrip().endswith("struct list_head node;\n#endif\n};")
    pcm = (new / "include/sound/pcm.h").read_text()
    assert re.search(r"#ifndef __GENKSYMS__\n(/\*.*\*/\n)?#include <sound/core.h>\n#endif", pcm)


def test_struct_net_is_the_one_without_nf_tables(trees):
    orig, new, _ = trees
    before, after = (orig / NET_H).read_text(), (new / NET_H).read_text()
    struct = ("struct", "net")
    # The vendor modules' kernel built struct net without nf_tables, so without upstream's member
    assert "\n# CONFIG_NF_TABLES is not set\n" in (KPKG / "config").read_text()
    assert NFT_MEMBER in before
    without = KMI.definitions(before.replace(NFT_MEMBER, ""), genksyms=True)[struct]
    # With nf_tables on, the patched struct is that one, member for member
    assert KMI.definitions(after, genksyms=True)[struct] == without
    assert "netns_nftables" not in KMI.definitions(after)[struct]
    # The member is what would have changed it
    assert KMI.definitions(before, genksyms=True)[struct] != without


def test_generation_cursor_lives_in_nftables_pernet(trees):
    _, new, _ = trees
    header = (new / NFT_H).read_text()
    pernet = KMI.definitions(header)[("struct", "nftables_pernet")]
    assert re.search(r"\bu8 gencursor;", pernet)
    # Every reader and the one writer go through nft_pernet(); struct net has no cursor to read
    for rel in (NFT_H, "net/netfilter/nf_tables_api.c", "net/netfilter/nf_tables_core.c"):
        code = KMI.strip_comments((new / rel).read_text())
        assert "->nft." not in code and "net->nft" not in code, rel
    assert "nft_pernet(net)->gencursor + 1 == 1 ? 1 : 0" in header
    assert "READ_ONCE(nft_pernet(net)->gencursor)" in header
    assert "READ_ONCE(nft_pernet(net)->gencursor)" in (new / "net/netfilter/nf_tables_core.c").read_text()
    commit = function((new / "net/netfilter/nf_tables_api.c").read_text(), "nf_tables_commit")
    assert "struct nftables_pernet *nft_net = nft_pernet(net);" in commit
    assert "nft_net->gencursor = nft_gencursor_next(net);" in commit
    # nft_pernet() is defined before the helpers that use it, outside the nf_tables block
    assert header.index("static inline struct nftables_pernet *nft_pernet(") < header.index(
        "static inline unsigned int nft_gencursor_next(")
    assert not inside_nf_tables_block(header, "nft_pernet")


@pytest.mark.parametrize("package", ["plinius-kernel", "ctwo-kernel"])
def test_vendor_modules_import_nothing_of_nf_tables(package):
    # struct nftables_pernet and the nf_tables helpers reach a module only through an nf_tables
    # symbol (all of them named nft_*, __nft_* or nf_tables_*); neither phone's vendor modules
    # import one (their kernels had no nf_tables)
    needs = (PKG / package / "vendor-needs.txt").read_text().splitlines()
    imported = {line.split()[1] for line in needs if line and not line.startswith("#")}
    assert len(imported) > 1000
    assert not [s for s in imported if s.startswith(("nft_", "__nft_", "nf_tables_"))], package


def test_nf_tables_answers_only_to_the_initial_namespace_admin(trees):
    _, new, _ = trees
    src = (new / "net/netfilter/nfnetlink.c").read_text()
    denied = function(src, "nfnetlink_nft_denied")
    # nf_tables and nft_compat, against the initial user namespace (netlink_capable), not the
    # network namespace's own (netlink_net_capable, which every subsystem keeps)
    assert "NFNL_SUBSYS_NFTABLES" in denied and "NFNL_SUBSYS_NFT_COMPAT" in denied
    assert "!netlink_capable(skb, CAP_NET_ADMIN)" in denied
    assert "netlink_net_capable" not in denied
    assert "if (!netlink_net_capable(skb, CAP_NET_ADMIN)) {" in function(src, "nfnetlink_rcv")
    # Single messages: before the subsystem is looked up or its module requested
    single = function(src, "nfnetlink_rcv_msg")
    check = single.index("if (nfnetlink_nft_denied(skb, NFNL_SUBSYS_ID(type)))\n\t\treturn -EPERM;")
    assert check < single.index("replay:") < single.index("nfnetlink_get_subsys(type)")
    # Batches: on the subsystem of the batch, before it is cloned, locked or its module requested
    batch = function(src, "nfnetlink_rcv_batch")
    check = batch.index("if (nfnetlink_nft_denied(skb, subsys_id))\n"
                        "\t\treturn netlink_ack(skb, nlh, -EPERM, NULL);")
    assert batch.index("if (subsys_id >= NFNL_SUBSYS_COUNT)") < check < batch.index("replay:")
    assert check < batch.index("netlink_skb_clone(oskb") < batch.index("nfnl_lock(subsys_id)")
    # Every message of a batch belongs to the batch's subsystem
    assert re.search(r"if \(NFNL_SUBSYS_ID\(type\) != subsys_id\) \{\n\t\t\terr = -EINVAL;",
                     batch)
