# pocketarch-gnome-contacts 0001: a nickname belongs to one contact only.
#
# The voice assistant takes a contact's nickname as the name it is meant by (pocketarch-ai,
# exact_contacts), so GNOME Contacts does not save one another contact has already. What counts as the
# same nickname is decided in contacts-nicknames.vala, a file of its own that needs only GLib: it comes
# out of the patch here and is asked the same questions as the assistant's own comparison.

import re
import shutil
import subprocess

import pytest

from conftest import PKG

CONTACTS = PKG / "pocketarch-gnome-contacts"
PATCH = next(CONTACTS.glob("0001-*.patch"))
LANGS = ("de", "es", "fr", "it", "nl", "pl", "pt", "ru")
MAIN = """
int main (string[] args) {
  stdout.printf ("%s\\n", Contacts.Nicknames.find_shared (args[1], args[2]) ?? "(none)");
  return 0;
}
"""


@pytest.fixture(scope="module")
def shared(tmp_path_factory):
    for tool in ("valac", "git"):
        if not shutil.which(tool):
            pytest.skip(f"{tool} is not installed")
    d = tmp_path_factory.mktemp("nicknames")
    # A new file needs no source tree to apply to
    subprocess.run(["git", "apply", "--include=src/core/contacts-nicknames.vala", str(PATCH)], cwd=d, check=True)
    (d / "main.vala").write_text(MAIN)
    subprocess.run(["valac", "-q", "-d", str(d), "-o", "shared", str(d / "main.vala"),
                    str(d / "src/core/contacts-nicknames.vala")], check=True, capture_output=True)

    def run(field, other):
        r = subprocess.run([str(d / "shared"), field, other], check=True, capture_output=True, text=True,
                           env={"LC_ALL": "C.UTF-8"})
        return r.stdout.rstrip("\n")
    return run


@pytest.mark.parametrize("field,other,nick", [
    ("Daniel", "Daniel", "Daniel"),
    (" daniel ", "DANIEL", "daniel"),
    ("Rene", "René", "Rene"),
    ("Big-Dan", "big  dan", "Big-Dan"),
    ("Dan, Daniel", "Dani,Daniel", "Daniel"),  # several in one field: the one taken is named
    ("Аня", "аня", "Аня"),
])
def test_the_same_nickname(shared, field, other, nick):
    assert shared(field, other) == nick


@pytest.mark.parametrize("field,other", [
    ("Daniel", "Daniela"), ("Daniel", "Daniel M."), ("Аня", "Оля"),
    ("", ""), (" , ", ","), ("Daniel", ""), ("", "Daniel"),  # no nickname is none two contacts share
])
def test_another_nickname(shared, field, other):
    assert shared(field, other) == "(none)"


def test_the_message_is_translated():
    text = PATCH.read_text(encoding="utf-8")
    for lang in LANGS:
        part = re.search(rf"^diff --git a/po/{lang}\.po .*?(?=^diff --git )", text, re.M | re.S)[0]
        added = "\n".join(line[1:] for line in part.splitlines() if line.startswith("+") and line[1:2] != "+")
        assert re.search(r'^msgid "Nickname Already in Use"\nmsgstr ".+"$', added, re.M), lang
        body = re.search(r'^"only\."\nmsgstr ""\n((?:".*"\n?)+)', added, re.M)
        assert body and body[1].count("%s") == 2, lang  # the nickname and the name of the other contact


def test_it_takes_the_place_of_gnome_contacts():
    text = (CONTACTS / "PKGBUILD").read_text()
    for line in ('provides=("gnome-contacts=$pkgver")', "conflicts=(gnome-contacts)", "replaces=(gnome-contacts)"):
        assert line in text
