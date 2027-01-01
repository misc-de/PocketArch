# NetworkManager's defaults for Wi-Fi on every phone (pocketarch-base, 50-plinius-nm.conf). Without
# power save the Wi-Fi chip of MediaTek's phones listens all the time and keeps the SoC out of its
# deepest sleep: 142 instead of 58 mA on the Edge 50 Neo (doc/standby.md).

import configparser
from fnmatch import fnmatch

from conftest import PKG

CONF = PKG / "pocketarch-base" / "50-plinius-nm.conf"
ENABLE = "3"  # NMSettingWirelessPowersave: 0 default, 1 ignore, 2 disable, 3 enable


def defaults(interface):
    """The connection defaults of the file that NetworkManager takes for this interface"""
    conf = configparser.ConfigParser(interpolation=None, strict=True)
    conf.optionxform = str
    conf.read_string(CONF.read_text())
    found = {}
    for name in conf.sections():
        if name != "connection" and not name.startswith("connection-"):
            continue
        section = dict(conf[name])
        devices = section.pop("match-device", "interface-name:*").split(",")
        if any(fnmatch(interface, device.removeprefix("interface-name:")) for device in devices):
            # The first matching section wins in NetworkManager (NetworkManager.conf(5))
            found = {**section, **found}
    return found


def test_wlan0_saves_power_and_still_wakes_the_phone():
    values = defaults("wlan0")
    assert values["wifi.powersave"] == ENABLE
    # Power save without Wake on WLAN would still lose the link on every suspend
    assert values["wifi.wake-on-wlan"] == "2"


def test_the_hotspot_keeps_the_drivers_setting():
    assert "wifi.powersave" not in defaults("ap0")
