# The contacts of GNOME Calls (pocketarch-gnome-calls 0017) say behind each number what kind it is:
# mobile, work, home, fax … in small dimmed letters, as the contact has it (vCard's TYPE).
#
# c/contacts_row_harness.c shows calls-contacts-row.c of the prepared tree with stand-ins for the
# contacts (c/folks_stand_in.h), without a screen (gtk4-broadwayd).

import gettext
import re
import shutil
import subprocess

import pytest

import call_screen
import contacts_row
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

LANGUAGES = ("de", "es", "fr", "it", "nl", "pl", "pt", "ru")
NUMBER = "+498001234567"


@pytest.fixture(scope="module")
def calls(tmp_path_factory):
    work = tmp_path_factory.mktemp("contact-numbers-src")
    try:
        r = run_prepare("pocketarch-gnome-calls", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src/calls"


@pytest.fixture(scope="module")
def show(calls, tmp_path_factory):
    program = contacts_row.build(compile_c, calls, tmp_path_factory.mktemp("contact-numbers"))
    if program is None:
        pytest.skip("no glib-compile-resources on the host")
    with call_screen.display(4) as env:
        if env is None:
            pytest.skip("no broadwayd on the host, or it did not start")

        def run(*contacts, width=477, again=None):
            """[(name, [{"dial": number, "texts": [{label, at, cut, small, dim}]}])]"""
            args = [a for contact in contacts for a in ("--", *contact)][1:]
            r = subprocess.run([str(program), str(width), "-", *args], capture_output=True,
                               text=True, timeout=60,
                               env={**env, **({"CONTACTS_AGAIN": again} if again else {})})
            if r.returncode == 77:
                pytest.skip("the harness found no display")
            assert r.returncode == 0, r.stdout + r.stderr
            assert not re.search("CRITICAL|WARNING", r.stderr), r.stderr
            result = []
            for line in r.stdout.splitlines():
                kind, _, rest = line.partition(" ")
                if kind == "contact":
                    result.append((rest, []))
                elif kind == "number":
                    result[-1][1].append({"texts": []})
                elif kind == "dial":
                    result[-1][1][-1]["dial"] = rest
                elif kind == "label":
                    result[-1][1][-1]["texts"].append({"label": rest})
                else:
                    values = [int(n) for n in rest.split()]
                    result[-1][1][-1]["texts"][-1][kind] = values if kind == "at" else values[0]
            return result
        yield run


def labels(contact):
    return [[t["label"] for t in number["texts"]] for number in contact[1]]


KINDS = {
    "type=cell": "Mobile",
    "type=work": "Work",
    "type=home": "Home",
    "type=fax": "Fax",
    "type=pager": "Pager",
    "type=car": "Car",
    "type=main": "Main",
    "type=x-evolution-assistant": "Assistant",
    "type=x-evolution-company": "Company",
    # As address books really write them
    "type=home;type=voice": "Home",
    "type=voice;type=work;type=pref": "Work",
    "type=work;type=fax": "Work Fax",
    "type=fax;type=home": "Home Fax",
    # What it reaches says more than where it is
    "type=cell;type=work": "Mobile",
    "type=home;type=cell": "Mobile",
    # vCard 4 with several in one value, and letters of any size
    "type=voice, WORK": "Work",
    "type=Cell": "Mobile",
    # A name of the person's own goes first, unless it is empty
    "type=other;x-google-label=Holiday home": "Holiday home",
    "type=cell;x-google-label= ": "Mobile",
}
UNKNOWN = ["", ";type=voice", ";type=other", ";type=", ";type=pref", ";type=workshop", ";value=uri"]


def test_the_kind_is_behind_the_number(show):
    contacts = show(*[(kind, f"{NUMBER};{kind}") for kind in KINDS])
    assert {c[0]: labels(c) for c in contacts} == {k: [[NUMBER, v]] for k, v in KINDS.items()}


def test_a_number_without_a_kind_stands_alone(show):
    contacts = show(*[(f"n{i}", NUMBER + kind) for i, kind in enumerate(UNKNOWN)])
    assert [labels(c) for c in contacts] == [[[NUMBER]]] * len(UNKNOWN)


def test_each_number_has_its_own_kind_and_is_dialed_without_it(show):
    contact, = show(("Alex", "0800111;type=cell", "0800222;type=work", "0800333"))
    assert labels(contact) == [["0800111", "Mobile"], ["0800222", "Work"], ["0800333"]]
    assert [n["dial"] for n in contact[1]] == ["0800111", "0800222", "0800333"]


def test_the_kind_is_small_and_dimmed(show):
    contact, = show(("Alex", f"{NUMBER};type=cell"))
    number, kind = contact[1][0]["texts"]
    assert (number["small"], number["dim"]) == (0, 1), "the number looks as before"
    assert (kind["small"], kind["dim"]) == (1, 1)
    assert 0 < kind["at"][0] - (number["at"][0] + number["at"][2]) <= 12
    assert kind["at"][3] < number["at"][3]


def test_a_long_name_of_a_kind_leaves_the_number_whole(show):
    contact, = show(("Alex", f"{NUMBER};x-google-label=" + "Holiday home by the sea " * 4), width=360)
    number, kind = contact[1][0]["texts"]
    assert (number["cut"], kind["cut"]) == (0, 1)
    assert kind["at"][0] + kind["at"][2] < 360


def test_an_endless_number_does_not_make_the_page_wider(show):
    contact, = show(("Alex", "0123456789" * 8 + ";type=cell"), width=360)
    number, kind = contact[1][0]["texts"]
    assert number["cut"] == 1
    assert kind["at"][0] + kind["at"][2] < 360


def test_a_kind_that_changes_is_shown_anew(show):
    before, after = show(("Alex", "0800111;type=cell", "0800222;type=home"), again="0800111;type=work")
    assert labels(before) == [["0800111", "Mobile"], ["0800222", "Home"]]
    assert labels(after) == [["0800111", "Work"]]


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_kind_is_translated(calls, tmp_path, language):
    if shutil.which("msgfmt") is None:
        pytest.skip("no msgfmt on the host")
    source = (calls / "src/calls-contacts-row.c").read_text()
    kinds = set(re.findall(r'C_ ?\("phone number", "([^"]+)"\)', source))
    assert kinds == {v for v in KINDS.values() if v != "Holiday home"}
    mo = tmp_path / "calls.mo"
    subprocess.run(["msgfmt", "-c", "-o", str(mo), str(calls / f"po/{language}.po")], check=True,
                   capture_output=True)
    with mo.open("rb") as f:
        # Without a translation pgettext gives the text back, but "Fax" is "Fax" in most languages
        catalog = gettext.GNUTranslations(f)._catalog
    for kind in kinds:
        assert catalog.get(f"phone number\x04{kind}"), kind
    assert "src/calls-contacts-row.c" in (calls / "po/POTFILES.in").read_text().splitlines()


def test_the_pkgbuild_applies_the_patch():
    patch = next((PKG / "pocketarch-gnome-calls").glob("0017-*.patch"))
    text = (PKG / "pocketarch-gnome-calls/PKGBUILD").read_text()
    assert f'patch -d calls -Np1 -i "$srcdir/{patch.name}"' in text
