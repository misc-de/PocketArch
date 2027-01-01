"""bluetoothd with LE Audio only while audio is shared (pocketarch-auracast, doc/auracast.md).

BlueZ offers a broadcast source only with its experimental interfaces and the kernel's ISO socket,
both chosen at bluetoothd's start (-E, --kernel=UUID). Both bring parsers any device in range can
reach, so bluetoothd has them only while pocketarch-le-audio.service runs: a link in /run hands
the options to bluetooth.service. The start ends every connection; the end waits until nothing is
connected. BlueZ and systemctl are stand-ins here.
"""
import os
import pathlib
import re
import subprocess
import sys

import pytest

from conftest import load_script

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG = ROOT / "pkgbuilds" / "pocketarch-auracast"
BASE = ROOT / "pkgbuilds" / "pocketarch-base"
APPARMOR = ROOT / "pkgbuilds" / "pocketarch-apparmor"

# The kernel's ISO socket feature (net/bluetooth/mgmt.c iso_socket_uuid; the one
# `btmgmt exp-iso` switches)
ISO_SOCKET = "6fbaf188-05e0-496a-9885-d6ddfdb4e03e"

# BlueZ 5.88's plugins that load only with -E (".experimental = true" in their btd_profile or
# adapter driver, or a check of the experimental flag in their init): bap is the one the
# broadcast source needs (profiles/audio/media.c endpoint_init_broadcast_source, bap.c)
EXPERIMENTAL_PLUGINS = {"admin", "asha", "bap", "bass", "csip", "gmap", "hfp", "mcp", "micp",
                        "tmap", "vcp", "fastpair", "rap"}


def lines(path):
    return [l for l in path.read_text().splitlines() if l and not l.startswith("#")]


# --- the options ----------------------------------------------------------------------------------

def variables():
    """bluetoothd-le-audio.env: the variables a start line of bluetoothd gets while audio is shared."""
    return dict(line.split("=", 1) for line in lines(PKG / "bluetoothd-le-audio.env"))


def start_line(dropin, shared):
    """bluetoothd's arguments by a drop-in's last ExecStart, expanded as systemd does: ${NAME} stays
    inside its word, $NAME as a word of its own becomes as many words as it holds."""
    values = variables() if shared else dict.fromkeys(variables(), "")
    words = []
    for word in [l for l in lines(dropin) if l.startswith("ExecStart=")][-1].split("=", 1)[1].split():
        if word.startswith("$") and not word.startswith("${"):
            words += values[word[1:]].split()
        else:
            words.append(re.sub(r"\$\{(\w+)\}", lambda m: values[m[1]], word))
    return words


def options():
    return start_line(PKG / "bluetooth-le-audio.conf", True)[1:]


def test_without_the_link_bluetoothd_starts_as_arch_ships_it():
    assert lines(PKG / "bluetooth-le-audio.conf") == [
        "[Service]",
        "Environment=LE_AUDIO= LE_AUDIO_KERNEL= LE_AUDIO_KERNEL_TOO=",
        # "-": no link, no options; read after Environment=, so its value counts when it is there
        "EnvironmentFile=-/run/pocketarch-le-audio/bluetoothd.env",
        "ExecStart=",
        # Not ${LE_AUDIO}: that would be one argument, also an empty one
        "ExecStart=/usr/lib/bluetooth/bluetoothd $LE_AUDIO $LE_AUDIO_KERNEL"]
    assert start_line(PKG / "bluetooth-le-audio.conf", False) == ["/usr/lib/bluetooth/bluetoothd"]


def test_the_edge_50_ultras_start_line_has_the_same_options_beside_its_own_feature():
    """bluetoothd takes only its first --kernel ("list already set" for the next): the codec offload
    a headset's voice needs there and the ISO socket have to be in one."""
    ours = ROOT / "pkgbuilds/ctwo-device/ctwo-bluetooth-offload.conf"
    offload = "--kernel=a6695ace-ee7f-4fb9-881a-5fac66c629af"
    assert start_line(ours, False) == ["/usr/lib/bluetooth/bluetoothd", offload]
    shared = start_line(ours, True)
    assert [a for a in shared if a.startswith("--kernel")] == [f"{offload},{ISO_SOCKET}"]
    assert [a for a in shared[1:] if not a.startswith("--kernel")] == \
        [a for a in options() if not a.startswith("--kernel")]
    # The drop-in comes after ours, whose variables stay
    pkgbuild = (ROOT / "pkgbuilds/ctwo-device/PKGBUILD").read_text()
    assert "bluetooth.service.d/60-ctwo-sco-offload.conf" in pkgbuild
    assert "'pocketarch-auracast>=0.1-5'" in pkgbuild


def test_nothing_else_gives_bluetoothd_the_experimental_interfaces():
    for path in [*(ROOT / "pkgbuilds").glob("*/*.conf"), *(ROOT / "pkgbuilds").glob("*/*.service")]:
        if path.is_file():
            for line in path.read_text(errors="replace").splitlines():
                if line.startswith("ExecStart=") and "bluetoothd" in line:
                    assert not re.search(r"\s-E\b|--experimental|" + ISO_SOCKET, line), path


def test_only_the_iso_socket_of_the_kernel_experiments():
    assert options()[0] == "-E"
    # A bare --kernel or --kernel=true would switch on every kernel experiment (debug, LL privacy,
    # offload codecs ...); only the ISO socket is named
    assert [a for a in options() if a.startswith("--kernel")] == [f"--kernel={ISO_SOCKET}"]


def test_experimental_plugins_but_bap_stay_out():
    (noplugin,) = [a for a in options() if a.startswith("--noplugin=")]
    # No patterns: a "*" would also match plugins the phone needs (a2dp, avrcp, the GATT ones)
    assert set(noplugin.split("=", 1)[1].split(",")) == EXPERIMENTAL_PLUGINS - {"bap"}


# --- pocketarch-le-audio --------------------------------------------------------------------------

@pytest.fixture
def mod():
    return load_script(PKG / "pocketarch-le-audio.py", "pocketarch_le_audio_under_test")


class Phone:
    """BlueZ and systemd: bluetoothd reads the link at its start and ends every connection"""

    def __init__(self, mod, monkeypatch, tmp_path):
        self.mod, self.link = mod, tmp_path / "bluetoothd.env"
        self.le_audio, self.powered, self.blocked, self.comes = False, True, False, True
        self.connected = []
        self.calls, self.sleeps = [], []
        self.on_sleep = lambda: None
        self.now = 0.0
        monkeypatch.setattr(mod, "LINK", str(self.link))
        monkeypatch.setattr(mod, "systemctl", self.systemctl)
        monkeypatch.setattr(mod, "has_le_audio", lambda: self.le_audio)
        monkeypatch.setattr(mod.time, "sleep", self.sleep)
        monkeypatch.setattr(mod.time, "monotonic", lambda: self.now)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        self.on_sleep()

    def systemctl(self, *args):
        self.calls.append(args)
        if args == ("restart", "bluetooth.service"):
            self.le_audio = self.link.is_symlink()
            if self.le_audio:
                assert os.readlink(self.link) == "/usr/lib/pocketarch-auracast/bluetoothd-le-audio.env"
            self.connected = []
            self.powered = not self.blocked
        return ""

    def call_sync(self, name, path, iface, method, params, reply, flags, timeout, cancel):
        from gi.repository import GLib
        V = GLib.Variant
        assert name == "org.bluez"
        if method == "Set":
            assert params.unpack() == ("org.bluez.Adapter1", "Powered", False)
            self.powered = False
            return None
        assert method == "GetManagedObjects"
        if not self.comes:
            raise GLib.Error("no BlueZ")
        exps = [ISO_SOCKET] if self.le_audio else []
        objects = {"/org/bluez/hci0": {"org.bluez.Adapter1": {
            "Powered": V("b", self.powered), "ExperimentalFeatures": V("as", exps),
            "PowerState": V("s", "off-blocked" if self.blocked else "on")}}}
        for i, on in enumerate(self.connected):
            objects[f"/org/bluez/hci0/dev_{i}"] = {"org.bluez.Device1": {"Connected": V("b", on)}}
        return V("(a{oa{sa{sv}}})", (objects,))


RESTART = ("restart", "bluetooth.service")
LATER = ("start", "--no-block", "pocketarch-le-audio-off.service")


@pytest.fixture
def phone(mod, monkeypatch, tmp_path):
    return Phone(mod, monkeypatch, tmp_path)


def test_on_starts_bluetoothd_anew_once(mod, phone):
    assert mod.switch_on(phone) == 0
    assert phone.le_audio and phone.calls == [RESTART]
    # Shared again before bluetoothd lost the options: nothing is cut off
    phone.connected = [True]
    assert mod.switch_on(phone) == 0
    assert phone.calls == [RESTART] and phone.connected == [True]


def test_anew_starts_bluetoothd_anew_in_any_case(mod, phone):
    mod.switch_on(phone)
    phone.connected = [True]
    assert mod.switch_on(phone, anew=True) == 0
    assert phone.le_audio and phone.calls == [RESTART, RESTART] and phone.connected == []


def test_on_fails_when_bluetoothd_does_not_come(mod, phone, capsys):
    phone.comes = False
    assert mod.switch_on(phone) == 1
    assert "did not come with the ISO socket" in capsys.readouterr().err
    assert sum(phone.sleeps) < 11


def test_off_at_once_while_nothing_is_connected(mod, phone):
    mod.switch_on(phone)
    phone.connected = [False, False]
    assert mod.switch_off(phone, wait=False) == 0
    assert not phone.link.is_symlink() and not phone.le_audio
    assert phone.calls == [RESTART, RESTART] and phone.powered
    # bluetoothd without them already: left alone
    assert mod.switch_off(phone, wait=False) == 0
    assert phone.calls == [RESTART, RESTART]


def test_off_waits_for_the_connections_to_end(mod, phone):
    mod.switch_on(phone)
    phone.connected = [False, True]
    phone.calls.clear()
    assert mod.switch_off(phone, wait=False) == 0
    # Nothing cut off; bluetoothd's next start, whoever causes it, is without the options
    assert phone.calls == [LATER] and phone.connected == [False, True] and not phone.link.is_symlink()

    def leaves():
        if len(phone.sleeps) == 3:
            phone.connected = [False, False]
    phone.sleeps.clear()
    phone.on_sleep = leaves
    assert mod.switch_off(phone, wait=True) == 0
    assert phone.sleeps == [30, 30, 30] and phone.calls == [LATER, RESTART] and not phone.le_audio


def test_off_later_after_someone_elses_restart(mod, phone):
    mod.switch_on(phone)
    phone.link.unlink()
    phone.connected = [True]
    phone.calls.clear()
    phone.on_sleep = lambda: phone.systemctl("restart", "bluetooth.service")
    assert mod.switch_off(phone, wait=True) == 0
    assert phone.calls == [RESTART]     # the other one alone


def test_bluetooth_that_was_off_stays_off(mod, phone):
    mod.switch_on(phone)
    phone.powered = False
    mod.switch_off(phone, wait=False)
    assert phone.powered is False and not phone.le_audio
    # Airplane mode: the adapter does not come on by itself, and nobody waits for it
    phone.blocked = True
    phone.le_audio = True
    phone.sleeps.clear()
    mod.switch_off(phone, wait=False)
    assert phone.powered is False and phone.sleeps == []


def test_has_le_audio_reads_the_running_bluetoothd(mod, monkeypatch):
    p = subprocess.Popen([sys.executable, "-c", "input()", "-E", f"--kernel={ISO_SOCKET}"], stdin=subprocess.PIPE)
    asked = []
    try:
        monkeypatch.setattr(mod, "systemctl", lambda *a: asked.append(a) or str(p.pid))
        end = mod.time.monotonic() + 10
        while not mod.has_le_audio() and mod.time.monotonic() < end:
            pass
        assert mod.has_le_audio() is True
        assert asked[0] == ("show", "--property=MainPID", "--value", "bluetooth.service")
    finally:
        p.communicate(b"\n")
    for pid in (str(os.getpid()), "0", ""):
        monkeypatch.setattr(mod, "systemctl", lambda *a, pid=pid: pid)
        assert mod.has_le_audio() is False


def test_main(mod, monkeypatch, capsys):
    monkeypatch.setattr(mod.Gio, "bus_get_sync", lambda *a: "bus")
    seen = []
    monkeypatch.setattr(mod, "switch_on", lambda bus, anew: seen.append(("on", anew)) or 1)
    monkeypatch.setattr(mod, "switch_off", lambda bus, wait: seen.append(("off", wait)) or 0)
    assert [mod.main(["x", a]) for a in ("on", "anew", "off", "off-later")] == [1, 1, 0, 0]
    assert seen == [("on", False), ("on", True), ("off", False), ("off", True)]
    assert mod.main(["x"]) == 2 and mod.main(["x", "maybe"]) == 2
    assert "usage" in capsys.readouterr().err


# --- the units and the rule -----------------------------------------------------------------------

def test_units():
    on = lines(PKG / "pocketarch-le-audio.service")
    program = "/usr/bin/python3 -I /usr/lib/pocketarch-auracast/pocketarch-le-audio"
    assert f"ExecStart={program} on" in on
    assert f"ExecReload={program} anew" in on
    # Also when the start failed
    assert f"ExecStopPost={program} off" in on
    assert "RemainAfterExit=yes" in on and "RuntimeDirectory=pocketarch-le-audio" in on
    # Shared again while the end still waits for the connections: that ends
    assert "Conflicts=pocketarch-le-audio-off.service" in on
    assert any(l.startswith("After=") and "pocketarch-le-audio-off.service" in l for l in on)
    assert f"ExecStart={program} off-later" in lines(PKG / "pocketarch-le-audio-off.service")
    for name in ("pocketarch-le-audio.service", "pocketarch-le-audio-off.service"):
        unit = lines(PKG / name)
        assert "[Install]" not in unit and "CapabilityBoundingSet=" in unit


@pytest.mark.parametrize("unit,verb,active,answer", [
    ("pocketarch-le-audio.service", "start", True, "yes"),
    ("pocketarch-le-audio.service", "stop", True, "yes"),
    ("pocketarch-le-audio.service", "reload", True, "yes"),
    ("pocketarch-le-audio.service", "restart", True, "undefined"),
    ("pocketarch-le-audio.service", "reload", False, "undefined"),
    ("bluetooth.service", "reload", True, "undefined"),
    ("pocketarch-le-audio.service", "start", False, "undefined"),
    ("bluetooth.service", "start", True, "undefined"),
    ("pocketarch-le-audio-off.service", "stop", True, "undefined"),
])
def test_rule_allows_this_unit_in_the_active_session(unit, verb, active, answer):
    rule = (PKG / "60-pocketarch-le-audio.rules").read_text()
    script = f"""var rule; var polkit = {{Result: {{YES: "yes"}}, addRule: function(f) {{ rule = f; }}}};
{rule}
var action = {{id: "org.freedesktop.systemd1.manage-units",
              lookup: function(k) {{ return {{unit: "{unit}", verb: "{verb}"}}[k]; }}}};
var out = String(rule(action, {{local: true, active: {str(active).lower()}}}));
"""
    from shutil import which
    engine = next((e for e in ("duk", "node", "gjs", "qjs") if which(e)), None)
    if engine is None:
        pytest.skip("no JavaScript engine")
    script += "console.log(out);" if engine in ("node", "qjs") else "print(out);"
    r = subprocess.run([engine, "-c" if engine == "gjs" else "-e", script], capture_output=True, text=True, timeout=30)
    assert r.stdout.strip() == answer, r.stderr


def test_installed():
    pkgbuild = (PKG / "PKGBUILD").read_text()
    assert ('install -Dm644 bluetooth-le-audio.conf '
            '"$pkgdir/usr/lib/systemd/system/bluetooth.service.d/55-pocketarch-le-audio.conf"') in pkgbuild
    assert ('install -Dm755 pocketarch-le-audio.py '
            '"$pkgdir/usr/lib/pocketarch-auracast/pocketarch-le-audio"') in pkgbuild
    assert 'bluetoothd-le-audio.env -t "$pkgdir/usr/lib/pocketarch-auracast"' in pkgbuild
    # pocketarch-base gives every phone Arch's bluetoothd
    assert "le-audio" not in (BASE / "PKGBUILD").read_text()


def test_comes_to_every_phone_with_a_kernel_that_can_broadcast():
    """No dependency on one phone's kernel, which must never come to another (the Edge 50 Ultra got
    the Plinius's that way once); an older one of ours is ruled out instead."""
    text = subprocess.run(["bash", "-c", '. ./PKGBUILD; printf "%s\\n" "${depends[@]}" -- "${conflicts[@]}"'],
                          cwd=PKG, check=True, capture_output=True, text=True).stdout
    depends, conflicts = (part.split() for part in text.split("--\n"))
    assert not [d for d in depends if "kernel" in d]
    assert {"plinius-kernel<6.1.196-8", "ctwo-kernel<6.1.196-10"} <= set(conflicts)


def test_no_other_dropin_sets_the_start_line():
    # The other drop-ins for bluetooth.service: no binder (device) and the AppArmor profile; a
    # second ExecStart there would run after ours and drop the options
    others = [BASE / "90-plinius-no-binder.conf"]
    assert all("ExecStart" not in p.read_text() for p in others)
    apparmor = (APPARMOR / "PKGBUILD").read_text()
    block = apparmor[apparmor.index("80-plinius-apparmor.conf") - 400:apparmor.index("80-plinius-apparmor.conf")]
    assert "ExecStart" not in block
