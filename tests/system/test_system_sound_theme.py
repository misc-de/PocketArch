# pocketarch-sound-theme-freedesktop and the AER sounds elsewhere: the package takes the place of
# sound-theme-freedesktop with every sound of it, our own sounds over them in the format
# libcanberra reads, and nothing that would sound twice or at every key.

import re
import subprocess
import wave

import pytest

from conftest import PKG

THEME = PKG / "pocketarch-sound-theme-freedesktop"
GCC = PKG / "pocketarch-gnome-control-center"
STEREO = "usr/share/sounds/freedesktop/stereo"
AER = sorted(p.name for p in THEME.glob("*.oga"))
# What freedesktop's theme 0.8 ships, without the links its Makefile makes
UPSTREAM = """alarm-clock-elapsed audio-channel-front-center audio-channel-front-left
    audio-channel-front-right audio-channel-rear-center audio-channel-rear-left
    audio-channel-rear-right audio-channel-side-left audio-channel-side-right audio-test-signal
    audio-volume-change bell camera-shutter complete device-added device-removed dialog-information
    dialog-warning message message-new-instant phone-incoming-call phone-outgoing-busy
    phone-outgoing-calling service-login service-logout suspend-error trash-empty""".split()
LINKS = {"power-plug": "device-added", "power-unplug": "device-removed",
         "network-connectivity-established": "device-added",
         "network-connectivity-lost": "device-removed", "screen-capture": "camera-shutter",
         "dialog-error": "dialog-warning", "window-question": "dialog-warning"}


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    """package() of the PKGBUILD, with a stand-in for freedesktop's archive."""
    tmp = tmp_path_factory.mktemp("sound-theme")
    src, pkg = tmp / "src", tmp / "pkg"
    up = src / "sound-theme-freedesktop-0.8"
    (up / "stereo").mkdir(parents=True)
    pkg.mkdir()
    for name in UPSTREAM:
        (up / "stereo" / f"{name}.oga").write_text("freedesktop " + name)
    (up / "index.theme.in").write_text("[Sound Theme]\n_Name=Default\nDirectories=stereo\n")
    (up / "CREDITS").write_text("credits")
    for f in THEME.iterdir():
        (src / f.name).write_bytes(f.read_bytes())
    subprocess.run(["bash", "-euo", "pipefail", "-c", 'source "$srcdir/PKGBUILD"; cd "$srcdir"; package'],
                   env={"PATH": "/usr/bin", "srcdir": str(src), "pkgdir": str(pkg)}, check=True)
    return pkg


def test_every_sound_of_the_theme_is_there(installed):
    d = installed / STEREO
    names = {p.name for p in d.iterdir()}
    assert names == {f"{n}.oga" for n in [*UPSTREAM, *LINKS, "window-attention", "message-new-email"]}
    for link, target in LINKS.items():
        assert (d / f"{link}.oga").readlink().name == f"{target}.oga"
        assert (d / f"{link}.oga").exists()
    assert (installed / "usr/share/sounds/freedesktop/index.theme").read_text().splitlines()[1] == "Name=Default"


def test_own_sounds_take_the_place_of_freedesktops(installed):
    for name in AER:
        f = installed / STEREO / name
        assert not f.is_symlink()
        assert f.read_bytes() == (THEME / name).read_bytes()
    assert (installed / STEREO / "camera-shutter.oga").read_text() == "freedesktop camera-shutter"


def test_every_own_sound_is_installed():
    listed = re.search(r"_aer=\((.*?)\n\)", (THEME / "PKGBUILD").read_text(), re.S).group(1)
    assert sorted(line.split()[0] for line in listed.strip().splitlines()) == AER


def test_no_sound_at_the_end_of_a_call_or_at_every_key():
    # feedbackd's default theme names both; audio-hal-bridge plays the end of a call itself
    assert not {"phone-hangup.oga", "key-pressed.oga", "button-pressed.oga"} & set(AER)


@pytest.mark.parametrize("path", [*THEME.glob("*.oga"), *GCC.glob("*.ogg")], ids=lambda p: p.name)
def test_sounds_are_ogg_vorbis_at_48_khz(path):
    data = path.read_bytes()
    # The first page holds the identification header: "\x01vorbis", version, channels, rate
    head = data[28:28 + 16]
    assert data[:4] == b"OggS" and head[:7] == b"\x01vorbis"
    assert head[11] == 2 and int.from_bytes(head[12:16], "little") == 48000


@pytest.mark.parametrize("name", ["call-end", "call-busy", "call-connected"])
def test_the_sounds_of_a_call_are_pcm(name):
    with wave.open(str(PKG / "audio-hal-bridge" / f"{name}.wav")) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (2, 2, 48000)


def test_settings_finds_every_sound_it_lists(installed):
    panel = (GCC / "cc-feedback-panel.c").read_text()
    names = re.findall(r'\{ FREEDESKTOP "([^"]+)"', panel)
    assert len(names) >= 13 and all((installed / STEREO / n).exists() for n in names)
    assert sorted(re.findall(r'\{ GNOME_ALERTS "([^"]+)"', panel)) == sorted(p.name for p in GCC.glob("*.ogg"))
