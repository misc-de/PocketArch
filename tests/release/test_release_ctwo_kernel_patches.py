# ctwo-kernel's patches on top of its source commit (plinius-kernel's): the files plinius-kernel
# applies as well, and 0009 of its own. vhci devices register no suspend notifier: the Bluetooth
# core would disconnect every link before each suspend, the Edge 50 Ultra's Bluetooth driver,
# busy with that, refused the suspend, and a headset dropped and reconnected every ten seconds
# while the display was off (doc/standby.md). The Plinius gets the same from its plinius-btsuspend
# module. Read from the real source: the files come from the commit's tarball next to the
# PKGBUILD (tools/kernel-source.sh); without it the tests are skipped.

import re
import shutil
import subprocess
import tarfile

import pytest

from conftest import PKG, TOOLS, load_script

KPKG = PKG / "ctwo-kernel"
KMI = load_script(TOOLS / "kernel-kmi.py")

VHCI = "drivers/bluetooth/hci_vhci.c"
CORE = "net/bluetooth/hci_core.c"
SYNC = "net/bluetooth/hci_sync.c"
QUIRK = "set_bit(HCI_QUIRK_NO_SUSPEND_NOTIFIER, &hdev->quirks);"

pytestmark = pytest.mark.slow


def patches():
    r = subprocess.run(["bash", "-c", '. ./PKGBUILD; printf "%s\\n" "${source[@]}"'], cwd=KPKG,
                       check=True, capture_output=True, text=True)
    return [KPKG / s for s in r.stdout.splitlines() if s.endswith(".patch")]


def own_patches():
    return [p for p in patches() if not (PKG / "plinius-kernel" / p.name).is_file()]


def touched(patch):
    return re.findall(r"^\+\+\+ b/(\S+)$", patch.read_text(), re.M)


def function(text, name):
    """The body of a C function defined at the top level, up to its closing brace."""
    m = re.search(rf"^(?:static )?int {name}\([^)]*\)\n\{{\n(.*?)^\}}", text, re.M | re.S)
    assert m, name
    return m.group(1)


@pytest.fixture(scope="module")
def trees(tmp_path_factory):
    """(original, patched, results): the files the patches touch and the tests read."""
    commit = re.search(r"^_kcommit=(\S+)$", (KPKG / "PKGBUILD").read_text(), re.M).group(1)
    tarball = KPKG / f"plinius-kernel-{commit}.tar.gz"
    if not tarball.is_file():
        pytest.skip("no kernel source: the tarball of tools/kernel-source.sh is not there")
    files = {f for p in patches() for f in touched(p)} | {VHCI, CORE, SYNC}
    base = tmp_path_factory.mktemp("ctwo-kernel-patches")
    orig, new = base / "orig", base / "new"
    prefix = f"plinius-kernel-{commit}/"
    with tarfile.open(tarball) as tar:
        for member in tar:
            rel = member.name.removeprefix(prefix)
            if member.isfile() and rel in files:
                out = orig / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(tar.extractfile(member).read())
    missing = [f for f in sorted(files) if not (orig / f).is_file()]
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


def test_shared_patches_are_plinius_kernels():
    # The PKGBUILD names them the same files as plinius-kernel's, and only 0009 as its own
    shared = [p for p in patches() if p not in own_patches()]
    assert [p.name[:4] for p in shared] == ["0001", "0002", "0003", "0004", "0005", "0006", "0007",
                                            "0008"]
    for p in shared:
        assert p.read_bytes() == (PKG / "plinius-kernel" / p.name).read_bytes(), p.name
    assert [p.name for p in own_patches()] == ["0009-Bluetooth-vhci-No-suspend-notifier.patch"]
    assert "0009, vhci devices register no suspend notifier" in (KPKG / "PKGBUILD").read_text()


def test_own_patches_change_no_type_definitions(trees):
    # A changed type a vendor module reaches would change the CRCs it imports
    orig, new, _ = trees
    for rel in {f for p in own_patches() for f in touched(p)}:
        old = KMI.definitions((orig / rel).read_text(errors="replace"), genksyms=True)
        now = KMI.definitions((new / rel).read_text(errors="replace"), genksyms=True)
        assert old == now, rel


def test_vhci_sets_the_quirk_before_it_registers(trees):
    orig, new, _ = trees
    assert QUIRK not in (orig / VHCI).read_text()
    body = function((new / VHCI).read_text(), "__vhci_create_device")
    assert body.count(QUIRK) == 1
    assert body.index(QUIRK) < body.index("hci_register_dev(hdev)")


def test_the_quirk_keeps_the_notifier_away(trees):
    _, new, _ = trees
    core = (new / CORE).read_text()
    # The only registration of a PM notifier in the Bluetooth core, and it checks the quirk ...
    assert core.count("register_pm_notifier(&hdev->suspend_notifier)") == 2  # register, unregister
    reg = function(core, "hci_register_suspend_notifier")
    assert re.search(r"!test_bit\(HCI_QUIRK_NO_SUSPEND_NOTIFIER, &hdev->quirks\)\) \{\n"
                     r"\s*hdev->suspend_notifier\.notifier_call = hci_suspend_notifier;\n"
                     r"\s*ret = register_pm_notifier", reg)
    # ... which hci_register_dev() reaches, after the driver has set its quirks
    assert "hci_register_suspend_notifier(hdev)" in function(core, "hci_register_dev")
    # Unregistering a device without one leaves the PM chain alone
    unreg = function(core, "hci_unregister_suspend_notifier")
    assert re.search(r"if \(hdev->suspend_notifier\.notifier_call\) \{\n"
                     r"\s*ret = unregister_pm_notifier", unreg)


def test_without_the_notifier_no_link_is_cut_for_a_suspend(trees):
    # Why: the suspend path disconnects every link before it asks the driver about wakeup, which
    # vhci never offers by itself (force_wakeup in debugfs only)
    _, new, _ = trees
    suspend = function((new / SYNC).read_text(), "hci_suspend_sync")
    assert suspend.index("hci_disconnect_all_sync(hdev, HCI_ERROR_REMOTE_POWER_OFF)") \
        < suspend.index("!hdev->wakeup(hdev)")
    vhci = (new / VHCI).read_text()
    assert re.search(r"static bool vhci_wakeup\(struct hci_dev \*hdev\)\n\{\n.*?"
                     r"return data->wakeup;", vhci, re.S)
