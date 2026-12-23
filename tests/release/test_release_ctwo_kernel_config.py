# ctwo-kernel's ctwo.config for the Edge 50 Ultra's standby: VTs for greetd and logind, but no
# kernel console on them, so that no VT switch comes before a suspend (doc/standby.md). The reason
# is read from the real source: the files come from the commit's tarball next to the PKGBUILD
# (tools/kernel-source.sh); without it those tests are skipped.

import re
import tarfile

import pytest

from conftest import PKG

KPKG = PKG / "ctwo-kernel"
CONFIG = KPKG / "ctwo.config"

# What VT_CONSOLE_SLEEP builds (kernel/power/console.c) and VT_CONSOLE exports besides
VT_CONSOLE_SYMBOLS = {"pm_vt_switch_required", "pm_vt_switch_unregister", "vt_kmsg_redirect"}

SOURCE_FILES = ("drivers/tty/Kconfig", "kernel/power/Makefile", "include/linux/suspend.h",
                "include/linux/pm.h", "init/Kconfig", "arch/arm64/configs/gki_defconfig")


def config_lines():
    return [line for line in CONFIG.read_text().splitlines()
            if line.startswith("CONFIG_") or re.fullmatch(r"# CONFIG_\w+ is not set", line)]


@pytest.fixture(scope="module")
def source():
    commit = re.search(r"^_kcommit=(\S+)$", (KPKG / "PKGBUILD").read_text(), re.M).group(1)
    tarball = KPKG / f"plinius-kernel-{commit}.tar.gz"
    if not tarball.is_file():
        pytest.skip("no kernel source: the tarball of tools/kernel-source.sh is not there")
    prefix = f"plinius-kernel-{commit}/"
    files = {}
    with tarfile.open(tarball) as tar:
        for member in tar:
            rel = member.name.removeprefix(prefix)
            if member.isfile() and rel in SOURCE_FILES:
                files[rel] = tar.extractfile(member).read().decode()
                if len(files) == len(SOURCE_FILES):
                    break
    assert set(files) == set(SOURCE_FILES)
    return files


def kconfig_entry(text, name):
    """The lines of one Kconfig entry, up to the next one."""
    keywords = "config|menuconfig|choice|endchoice|menu|endmenu|if|endif|source"
    m = re.search(rf"^config {name}\n(.*?)(?=^(?:{keywords})\b|\Z)", text, re.M | re.S)
    assert m, name
    return m.group(1)


def test_vts_stay_but_no_kernel_console_on_them():
    lines = config_lines()
    assert "CONFIG_VT=y" in lines
    assert "# CONFIG_VT_CONSOLE is not set" in lines
    assert not [line for line in lines if line.startswith("CONFIG_VT_CONSOLE")]
    # Each option once: merge_config.sh would take the last of two
    names = [re.search(r"CONFIG_\w+", line).group(0) for line in lines]
    assert len(names) == len(set(names))


def test_without_vt_console_no_vt_switch_before_a_suspend(source):
    # VT_CONSOLE_SLEEP comes only with VT_CONSOLE ...
    sleep = kconfig_entry(source["drivers/tty/Kconfig"], "VT_CONSOLE_SLEEP")
    assert re.search(r"^\s*depends on VT_CONSOLE && PM_SLEEP$", sleep, re.M)
    # ... and only it builds the switch (pm_prepare_console); suspend calls empty stubs without it
    assert re.search(r"^obj-\$\(CONFIG_VT_CONSOLE_SLEEP\)\s+\+= console\.o$",
                     source["kernel/power/Makefile"], re.M)
    stubs = source["include/linux/suspend.h"]
    m = re.search(r"#ifdef CONFIG_VT_CONSOLE_SLEEP\n(.*?)#else\n(.*?)#endif", stubs, re.S)
    assert m and "pm_prepare_console" in m.group(1)
    assert re.search(r"static inline void pm_prepare_console\(void\)\n\{\n\}", m.group(2))


def test_the_option_can_be_switched_off(source):
    # VT_CONSOLE asks only with EXPERT, which gki_defconfig gets through EMBEDDED; otherwise
    # kconfig keeps its default y and build() stops with "not taken"
    console = kconfig_entry(source["drivers/tty/Kconfig"], "VT_CONSOLE")
    assert re.search(r'^\s*bool "[^"]+" if EXPERT$', console, re.M)
    assert re.search(r"^\s*select EXPERT$", kconfig_entry(source["init/Kconfig"], "EMBEDDED"), re.M)
    assert "CONFIG_EMBEDDED=y" in source["arch/arm64/configs/gki_defconfig"].splitlines()


def test_vendor_modules_use_nothing_vt_console_provides(source):
    # Without VT_CONSOLE_SLEEP these are inline stubs (pm.h), no exports; a vendor module that
    # imported one would no longer load. build() checks the CRCs of every import.
    m = re.search(r"#ifdef CONFIG_VT_CONSOLE_SLEEP\n(.*?)#else\n(.*?)#endif",
                  source["include/linux/pm.h"], re.S)
    assert m and "static inline void pm_vt_switch_required" in m.group(2)
    imported = {line.split()[1] for line in (KPKG / "vendor-needs.txt").read_text().splitlines()
                if line and not line.startswith("#")}
    assert len(imported) > 1000
    assert not imported & VT_CONSOLE_SYMBOLS
