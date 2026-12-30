# pkgbuilds/yt-dlp stands in for ALARM's yt-dlp under its name (doc/packaging.md, "Stand-ins"): it
# has to be an upgrade of it, and installable from what ALARM has.

import re
import shutil
import subprocess

import pytest

from conftest import PKG, TOOLS, load_script

DIR = PKG / "yt-dlp"
# The state of ALARM's yt-dlp that YouTube refuses
ALARM = "2025.12.08-2"


@pytest.fixture(scope="module")
def text():
    return (DIR / "PKGBUILD").read_text()


@pytest.fixture(scope="module")
def info():
    return load_script(TOOLS / "pkgbuild_data.py").srcinfo(DIR / "PKGBUILD", "aarch64")


def test_it_is_an_upgrade_of_alarms_package(info, text):
    if not shutil.which("vercmp"):
        pytest.skip("pacman's vercmp missing on the host")
    assert info["pkgname"] == ["yt-dlp"]
    version = f"{info['pkgver']}-{re.search(r'^pkgrel=(.+)$', text, re.M)[1]}"
    assert int(subprocess.check_output(["vercmp", version, ALARM])) > 0
    assert not re.search(r"^\s*(replaces|conflicts|epoch)=", text, re.M)


def test_it_needs_nothing_alarm_does_not_have(text):
    depends = re.search(r"^depends=\((.*?)\)", text, re.S | re.M)[1].split()
    assert "python" in depends
    assert not {"yt-dlp-ejs", "deno"} & set(depends)


def test_the_source_is_the_release_of_its_version(info):
    source, = info["source"]
    assert source.endswith(f"/releases/download/{info['pkgver']}/yt-dlp.tar.gz")


def test_the_tools_know_it_as_a_stand_in():
    status = load_script(TOOLS / "status.py")
    assert "yt-dlp" in status.STAND_INS
    assert "yt-dlp" in status.DATED_RELEASES
    assert status.UPSTREAM["yt-dlp"][0] == "https://github.com/yt-dlp/yt-dlp.git"
