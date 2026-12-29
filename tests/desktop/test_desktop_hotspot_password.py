# The hotspot's password is typed on another device. pocketarch-phosh 0190 and
# pocketarch-gnome-control-center 0136 make one up without 0 and O, 1, I and l, which are hard to
# tell apart, and the page of a running hotspot in GNOME Settings shows it in monospace. That page
# also shows a name or password with & or <, which were taken as markup before.
#
# c/hotspot_password_harness.c runs the functions of the prepared sources.

import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

C = Path(__file__).parent / "c"
ALIKE = set("0O1Il")
LETTERS_AND_DIGITS = {chr(c) for c in range(128) if chr(c).isalnum()}


def prepared(name, tmp_path_factory):
    work = tmp_path_factory.mktemp(name)
    try:
        r = run_prepare(name, work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src"


def function(text, head):
    """The function whose name line is head, with the line of its type before it"""
    at = text.index("\n" + head + "\n{") + 1
    start = text.rindex("\n", 0, at - 1) + 1
    return text[start:text.index("\n}\n", at) + 3]


@pytest.fixture(scope="module")
def dialog(tmp_path_factory):
    src = prepared("pocketarch-gnome-control-center", tmp_path_factory)
    return (src / "gnome-control-center/panels/network/cc-wifi-hotspot-dialog.c").read_text()


@pytest.fixture(scope="module")
def harness(dialog, tmp_path_factory):
    phosh = prepared("pocketarch-phosh", tmp_path_factory)
    manager = (phosh / "phosh/src/wifi-manager.c").read_text()
    d = tmp_path_factory.mktemp("hotspot-password")
    row = re.search(r"^set_property_row \(.*\)$", dialog, re.M).group(0)
    blocks = {"PHOSH_KEY": function(manager, "generate_wpa_key (void)"),
              "GCC_KEY": function(dialog, "get_random_wpa_key (void)"),
              "GCC_ROW": function(dialog, row)}
    flags = []
    for name, text in blocks.items():
        (d / f"{name}.c").write_text(text)
        flags.append(f'-D{name}="{d / f"{name}.c"}"')
    return compile_c(d / "harness", [C / "hotspot_password_harness.c"], flags=flags,
                     pkgs=["pango"])


def run(harness, *args):
    r = subprocess.run([str(harness), *args], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    return [line.split(" ", 1) for line in r.stdout.splitlines()]


@pytest.mark.parametrize("program", ["phosh", "gcc"])
def test_a_made_up_password_has_no_look_alikes(harness, program):
    keys = [key for name, key in run(harness, "keys", "2000") if name == program]
    assert len(keys) == 2000
    assert {len(key) for key in keys} == {8}  # the shortest WPA takes
    # 16000 characters: each of the 57 others comes up, none of the look-alikes
    assert set("".join(keys)) == LETTERS_AND_DIGITS - ALIKE
    assert len(set(keys)) == 2000


def test_the_password_shows_in_monospace(harness):
    assert run(harness, "row", "1", "aIl1O0bc") == \
        [["visible", "1"], ["text", "aIl1O0bc"], ["family", "Monospace"]]
    assert run(harness, "row", "0", "ultra") == [["visible", "1"], ["text", "ultra"]]


@pytest.mark.parametrize("value", ["Tom & Jerry", "a<b>c</tt>", "&amp;", "100 % sure"])
def test_a_name_or_password_with_markup_shows_as_it_is(harness, value):
    assert ["text", value] in run(harness, "row", "0", value)
    assert ["text", value] in run(harness, "row", "1", value)


def test_a_row_without_a_value_is_hidden(harness):
    assert run(harness, "row", "1")[0] == ["visible", "0"]


def test_only_the_password_is_in_monospace(dialog):
    assert dict(re.findall(r"set_property_row \(self->hotspot_(\w+)_row, \w+, (\w+)\);", dialog)) \
        == {"name": "FALSE", "security": "FALSE", "password": "TRUE"}
