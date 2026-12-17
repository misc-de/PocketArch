# mobile-config-firefox: plinius-prefs.js, our Firefox defaults. Every line is a comment or one
# pref() call, no pref twice (the later one would silently win), and the defaults that keep
# Firefox from calling home stay as they are.

import json
import re
import subprocess
import sys

from conftest import PKG

PREFS = PKG / "mobile-config-firefox" / "plinius-prefs.js"
CALL = re.compile(r'^pref\("([^"]+)",\s*(.+)\);$')


def prefs():
    found = {}
    for n, line in enumerate(PREFS.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        m = CALL.match(line)
        assert m, f"line {n} is no pref() call: {line}"
        name, value = m.group(1), json.loads(m.group(2))
        assert name not in found, f"{name} set twice (line {n})"
        found[name] = value
    return found


def test_every_line_is_one_pref_call():
    assert prefs()


def test_no_region_lookup_at_mozilla():
    p = prefs()
    assert p["browser.region.network.url"] == ""
    assert p["browser.region.update.enabled"] is False


def test_firefox_asks_no_servers_of_its_own_in_the_background():
    p = prefs()
    # Wi-Fi login pages: NetworkManager checks (our server) and Phosh offers the page
    assert p["network.captive-portal-service.enabled"] is False
    assert p["network.connectivity-service.enabled"] is False
    # No codec downloads; Widevine comes from pocketarch-widevine with its own autoupdate off
    assert p["media.gmp-manager.updateEnabled"] is False
    assert p["media.gmp-gmpopenh264.enabled"] is False
    assert p["media.gmp-gmpopenh264.autoupdate"] is False
    widevine = (PKG / "pocketarch-widevine" / "plinius-widevine.js").read_text()
    assert 'pref("media.gmp-widevinecdm.autoupdate", false);' in widevine
    # The search engine sees searches, not every key typed
    assert p["browser.search.suggest.enabled"] is False


def policy_script():
    pkgbuild = (PKG / "mobile-config-firefox" / "PKGBUILD").read_text()
    m = re.search(r"<<-'EOF'\n(.*?)\n\tEOF\n", pkgbuild, re.S)
    assert m, "no policy script in the PKGBUILD"
    # <<- strips the leading tabs
    return "\n".join(line.lstrip("\t") for line in m.group(1).splitlines()) + "\n"


def test_our_add_ons_are_forced_and_never_updated_from_amo(tmp_path):
    path = tmp_path / "policies.json"
    upstream = {"uBlock0@raymondhill.net": {
        "installation_mode": "normal_installed",
        "install_url": "https://addons.mozilla.org/firefox/downloads/latest/ublock-origin/latest.xpi",
        "default_area": "menupanel"}}
    path.write_text(json.dumps({"policies": {"DisableTelemetry": True,
                                             "ExtensionSettings": upstream}}))
    subprocess.run([sys.executable, "-I", "-", str(path)], input=policy_script(), text=True,
                   check=True)
    policies = json.loads(path.read_text())["policies"]
    extensions = policies["ExtensionSettings"]
    assert sorted(extensions) == ["multimedia@de.cais", "send-to-tv@de.cais",
                                  "swipe-gestures@de.cais", "uBlock0@raymondhill.net"]
    for addon_id, settings in extensions.items():
        assert settings["installation_mode"] == "force_installed"
        assert settings["install_url"].startswith("file:///")
        assert settings["install_url"].endswith(f"/{addon_id}.xpi")
        assert settings["private_browsing"] is True
        assert settings["updates_disabled"] is True
    # upstream's own keys stay
    assert extensions["uBlock0@raymondhill.net"]["default_area"] == "menupanel"
    assert policies["DisableTelemetry"] is True
    assert policies["EnableTrackingProtection"] == {"Category": "strict", "Locked": False}
