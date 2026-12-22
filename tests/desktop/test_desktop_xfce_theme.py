# XFCE on a monitor at the phone's port starts with Agata in its Nord dark edition: xfconf
# defaults for xsettings (GTK) and xfwm4 (window borders) in pocketarch-desktop, the theme in
# agata-gtk-theme, built from upstream's repository at a fixed commit. Its package() runs here on
# a tree laid out as upstream's: only the parts for GTK and Xfwm4 are installed.

import re
import subprocess
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG

DESK = PKG / "pocketarch-desktop"
AGATA = PKG / "agata-gtk-theme"
XFCONF = "/usr/share/plinius-desktop/xsession/xfce4/xfconf/xfce-perchannel-xml"
THEME = "Agata-Nord-Dark"


def value(path, *names):
    """The value of the property at names in an xfconf channel file."""
    node = ET.parse(path).getroot()
    for name in names:
        node = next(p for p in node.findall("property") if p.get("name") == name)
    return node.get("type"), node.get("value")


@pytest.mark.parametrize("source, channel, names", [
    ("xsession-xsettings.xml", "xsettings", ("Net", "ThemeName")),
    ("xsession-xfwm4.xml", "xfwm4", ("general", "theme")),
])
def test_xfce_starts_with_agata_nord_dark(source, channel, names):
    root = ET.parse(DESK / source).getroot()
    assert (root.tag, root.get("name")) == ("channel", channel)
    assert value(DESK / source, *names) == ("string", THEME)
    # Installed where the X session's own config directory has xfconf's defaults
    pkgbuild = (DESK / "PKGBUILD").read_text()
    assert re.search(rf'install -Dm644 {source} \\\n\t+"\$pkgdir{XFCONF}/{channel}.xml"', pkgbuild)
    assert f"\t{source}\n" in pkgbuild


def test_the_session_reads_that_directory():
    text = (DESK / "plinius-desktop-session").read_text()
    assert 'XSESSION_CONFIG = "/usr/share/plinius-desktop/xsession"' in text
    assert XFCONF.startswith("/usr/share/plinius-desktop/xsession/")


def test_agata_comes_with_xfce():
    source = (PKG / "pocketarch-gnome-control-center" / "cc-plinius-external-display.c").read_text()
    packages = re.search(r"xfce_packages\[\] = \{(.*?)\};", source, re.S).group(1)
    assert '"agata-gtk-theme"' in packages and '"xfwm4"' in packages


def test_agata_is_built_from_a_fixed_commit_of_upstream():
    pkgbuild = (AGATA / "PKGBUILD").read_text()
    commit = re.search(r"^_commit=([0-9a-f]{40})$", pkgbuild, re.M)
    assert commit
    assert 'git+https://github.com/deividsonorio/agata-gtk-theme.git#commit=$_commit' in pkgbuild
    assert "aur.archlinux.org" not in pkgbuild


@pytest.fixture
def upstream(tmp_path):
    """A source tree laid out as upstream's: four editions with every part, and the license."""
    src = tmp_path / "src" / "agata"
    for edition in ("Nord-Dark", "Nord-Light", "Gruvbox-Dark", "Gruvbox-Light"):
        theme = src / "themes" / f"Agata-{edition}"
        for part in ("gtk-2.0", "gtk-3.0", "gtk-4.0", "metacity-1", "xfwm4", "gnome-shell", "cinnamon",
                     "plank"):
            (theme / part / "assets").mkdir(parents=True)
            (theme / part / "assets" / "a.png").write_bytes(b"png")
            (theme / part / "main.css").write_text("x")
            (theme / part / "main.css").chmod(0o600)
        (theme / "index.theme").write_text(f"[Desktop Entry]\nName=Agata-{edition}\n")
    (src / "LICENSE").write_text("GNU GENERAL PUBLIC LICENSE\n")
    (src / "install.sh").write_text("exit 1\n")
    return tmp_path


def test_agata_installs_gtk_and_xfwm4_only(upstream):
    pkg = upstream / "pkg"
    subprocess.run(["bash", "-c", f'set -euo pipefail; source "{AGATA}/PKGBUILD"; srcdir="{upstream}/src"; '
                    f'pkgdir="{pkg}"; cd "$srcdir"; package'], check=True)
    themes = pkg / "usr" / "share" / "themes"
    assert sorted(p.name for p in themes.iterdir()) == [
        "Agata-Gruvbox-Dark", "Agata-Gruvbox-Light", "Agata-Nord-Dark", "Agata-Nord-Light"]
    nord = themes / THEME
    assert sorted(p.name for p in nord.iterdir()) == [
        "gtk-2.0", "gtk-3.0", "gtk-4.0", "index.theme", "metacity-1", "xfwm4"]
    assert (nord / "xfwm4" / "assets" / "a.png").read_bytes() == b"png"
    # Readable by everyone, whatever the checkout's modes
    assert (nord / "gtk-3.0" / "main.css").stat().st_mode & 0o777 == 0o644
    assert (nord / "gtk-3.0" / "assets").stat().st_mode & 0o777 == 0o755
    assert (pkg / "usr" / "share" / "licenses" / "agata-gtk-theme" / "LICENSE").is_file()
