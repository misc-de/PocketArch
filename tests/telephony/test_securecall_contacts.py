# pocketarch-securecall's address book (contacts.cpp as built) with a stand-in for libebook whose
# address books take the time the test gives them: asking never keeps the main loop waiting, one
# address book does not wait for another, and there is exactly one answer.

import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c

HERE = Path(__file__).parent
SRC = PKG / "pocketarch-securecall"


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    d = tmp_path_factory.mktemp("securecall-contacts")
    return compile_c(d / "contacts", [HERE / "c" / "securecall_contacts_harness.cpp", SRC / "contacts.cpp"],
                     cc="c++", flags=["-std=c++20", "-Wextra", f"-I{SRC}", f"-I{HERE / 'c' / 'libebook'}",
                                      "-fsanitize=address,undefined", "-fno-sanitize-recover=undefined"],
                     pkgs=["gio-2.0"])


def ask(harness, *books):
    r = subprocess.run([str(harness), *books], capture_output=True, text=True, timeout=60,
                       env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0 and "ERROR" not in r.stderr, r.stderr
    answer, rest = r.stdout.splitlines()
    word, steps, at_once = re.fullmatch(r"(yes|no) after (\d+) steps(, at once)?", answer).groups()
    count, cancelled = re.fullmatch(r"(\d+) answer, (\d+) cancelled", rest).groups()
    assert count == "1" and not at_once
    return word, int(steps), int(cancelled), r.stderr


@pytest.mark.parametrize("books,word", [
    (["10 10 yes"], "yes"),
    (["10 10 no"], "no"),
    (["10 10 no", "20 20 yes"], "yes"),
    (["fail 0 no", "10 10 yes"], "yes"),
    (["fail 0 no", "10 10 error"], "no"),
    ([], "no"),
])
def test_whether_a_number_is_a_contact(harness, books, word):
    assert ask(harness, *books)[0] == word


def test_the_main_loop_runs_while_an_address_book_opens(harness):
    word, steps, _, _ = ask(harness, "600 300 yes")
    assert word == "yes" and steps >= 6


def test_one_slow_address_book_does_not_delay_the_others(harness):
    # The answer of the fast one is enough; the slow one is given up
    word, steps, cancelled, _ = ask(harness, "20000 0 no", "50 50 yes")
    assert word == "yes" and steps <= 5 and cancelled == 1


def test_an_address_book_that_never_answers_counts_as_no(harness):
    word, steps, cancelled, err = ask(harness, "30000 0 yes")
    assert word == "no" and 80 <= steps <= 130 and cancelled == 1
    word, _, cancelled, err = ask(harness, "registry 30000", "0 0 yes")
    assert word == "no" and cancelled == 1 and "address book:" not in err


def test_without_a_registry_there_are_no_contacts(harness):
    word, _, _, err = ask(harness, "registry fail", "0 0 yes")
    assert word == "no" and "address book: no such address book" in err
