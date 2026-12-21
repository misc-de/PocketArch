# plinius-faced.service of pocketarch-face, the face unlock of every phone, and the drop-in with
# which plinius-device puts it on the Plinius's NPU: the service itself names no MediaTek device
# or library (on another phone the models run on the CPU), the drop-in brings the APU, the Mali GPU
# for ArmNN's OpenCL, the vendor directories and the device units to wait for; together they are
# the unit the Plinius always had.

import re

from dhw_harness import PKG

FACE = PKG / "pocketarch-face"
DEVICE = PKG / "plinius-device"
UNIT = (FACE / "plinius-faced.service").read_text()
DROPIN = (DEVICE / "plinius-faced-mt6878.conf").read_text()
RULES = (DEVICE / "71-mt6878-npu.rules").read_text()
SYSTEM_DEFAULT = re.search(r"HYBRIS_LD_LIBRARY_PATH=(\S+)",
                           (PKG / "pocketarch-base/50-plinius-hybris-system.conf").read_text())[1]


def settings(text):
    """[(section, key, value)] of a unit file, comments left out"""
    section, out = None, []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section = line.strip("[]")
            continue
        key, value = line.split("=", 1)
        out.append((section, key, value))
    return out


def values(text, section, key):
    return [v for s, k, v in settings(text) if s == section and k == key]


def test_the_service_names_nothing_of_mediatek():
    lines = [f"{k}={v}" for _, k, v in settings(UNIT)]
    assert not [line for line in lines if re.search(r"mali|apusys|mt6878|HYBRIS_LD_LIBRARY_PATH", line)]
    # What the camera needs through libhybris stays on every phone
    allowed = values(UNIT, "Service", "DeviceAllow")
    for node in ("/dev/binderfs/binder", "/dev/binderfs/hwbinder", "/dev/binderfs/vndbinder",
                 "/dev/ashmem"):
        assert any(a.startswith(node) for a in allowed), node


def test_the_drop_in_brings_the_npu_and_the_gpu():
    assert sorted(values(DROPIN, "Service", "DeviceAllow")) == ["/dev/apusys rw", "/dev/mali0 rw"]
    for key in ("Wants", "After"):
        assert values(DROPIN, "Unit", key) == ["dev-mali0.device dev-apusys.device"]
    (env,) = values(DROPIN, "Service", "Environment")
    path = env.removeprefix("HYBRIS_LD_LIBRARY_PATH=").split(":")
    # The system's default first, then the vendor directories ArmNN needs for OpenCL
    assert path[:len(SYSTEM_DEFAULT.split(":"))] == SYSTEM_DEFAULT.split(":")
    assert {"/vendor/lib64", "/vendor/lib64/mt6878", "/vendor/lib64/egl/mt6878",
            "/vendor/lib64/egl"} <= set(path)


def test_the_device_units_waited_for_exist():
    (rule,) = [line for line in RULES.splitlines() if line and not line.startswith("#")]
    assert 'SUBSYSTEM=="misc"' in rule and 'TAG+="systemd"' in rule
    nodes = re.search(r'KERNEL=="([^"]+)"', rule)[1].split("|")
    units = values(DROPIN, "Unit", "Wants")[0].split()
    assert sorted(units) == sorted(f"dev-{n}.device" for n in nodes)


def test_plinius_device_installs_both_and_pocketarch_face_neither():
    device = (DEVICE / "PKGBUILD").read_text()
    assert ('install -Dm644 plinius-faced-mt6878.conf '
            '"$pkgdir/usr/lib/systemd/system/plinius-faced.service.d/mt6878.conf"') in device
    assert 'install -Dm644 71-mt6878-npu.rules -t "$pkgdir/usr/lib/udev/rules.d"' in device
    face = (FACE / "PKGBUILD").read_text()
    assert "rules" not in face and "mt6878.conf" not in face
