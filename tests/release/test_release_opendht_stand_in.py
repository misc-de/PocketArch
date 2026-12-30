# pkgbuilds/opendht stands in for ALARM's opendht under its name (doc/packaging.md, "Stand-ins"):
# the same version, rebuilt against the asio of ALARM's jami-daemon.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, TOOLS, load_script

DIR = PKG / "opendht"
# ALARM's, with the older asio in it, and its next rebuild
ALARM, NEXT = "1:4.4.2.1-1", "1:4.4.2.1-2"


@pytest.fixture(scope="module")
def text():
    return (DIR / "PKGBUILD").read_text()


@pytest.fixture(scope="module")
def version(text):
    epoch, pkgver, pkgrel = (re.search(rf"^{k}=(.+)$", text, re.M)[1] for k in ("epoch", "pkgver", "pkgrel"))
    return f"{epoch}:{pkgver}-{pkgrel}"


def vercmp(a, b):
    if not shutil.which("vercmp"):
        pytest.skip("pacman's vercmp missing on the host")
    return int(subprocess.check_output(["vercmp", a, b]))


def test_it_replaces_alarms_and_gives_way_to_its_rebuild(version, text):
    assert vercmp(version, ALARM) > 0
    assert vercmp(version, NEXT) < 0
    assert not re.search(r"^\s*(replaces|conflicts|provides)=", text, re.M)


def test_the_encrypted_calls_ask_for_it(version):
    # Without it the update of the service could come before the library it needs
    needs = re.search(r"'opendht>=([^']+)'", (PKG / "pocketarch-securecall" / "PKGBUILD").read_text())[1]
    assert needs == version


def test_built_against_the_asio_of_libjami(text):
    assert "'asio>=1.40.0'" in text


def test_status_names_the_rebuild_of_alarm(version, monkeypatch):
    st = load_script(TOOLS / "status.py")
    info = st.srcinfo(DIR)
    vercmp(ALARM, NEXT)     # skips without pacman
    assert st.check_alarm("opendht", info, {"opendht": ALARM}) == []
    line, = st.check_alarm("opendht", info, {"opendht": NEXT})
    assert line.startswith(f"opendht: ALARM has {NEXT}, our stand-in is at {version}: drop it")
