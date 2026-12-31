# Typing with word suggestions (pocketarch-stevia 0015), through Stevia's own input surface and its
# words completer (stevia_harness.py): what a text field gets for each key and for a suggestion
# picked from the bar. Every letter reaches the field at once, so a search finds as it is typed;
# a suggestion replaces the word typed so far.

import pytest

import stevia_harness
from stevia_harness import Unavailable

WORDS = ["hello", "help", "helmet", "world", "wlan", "grüße", "hallo"]


@pytest.fixture(scope="module")
def stevia(tmp_path_factory):
    try:
        build = stevia_harness.prepared_build()
        session = stevia_harness.Session(build, tmp_path_factory.mktemp("stevia"))
    except Unavailable as e:
        pytest.skip(str(e))
    yield session
    session.close()


@pytest.fixture(scope="module")
def words(tmp_path_factory):
    d = tmp_path_factory.mktemp("words")
    (d / "en.words").write_text("\n".join(WORDS) + "\n")
    return d


# A text field of purpose normal. Stevia takes its completer when a language layout comes up,
# which the first field of the session does not do on its own here (the layout is up already):
# a terminal field (purpose 13) before it switches away and back. The list loads in a thread:
# a moment for it.
FIELD = ("surface", "field:active=1,purpose=13", "field:purpose=0,hint=0", "wait:300")


def run(stevia, words, *steps):
    try:
        result = stevia.run(*FIELD, *steps, schemas="shipped", service=False, words=words)
    except Unavailable as e:
        pytest.skip(str(e))
    assert result.problems() == []
    return result


def to_field(result, step, n=0):
    """What the field got during a step: commits, deletions and preedit, in order."""
    return [line for line in result.block(step, n)
            if line.startswith(("commit ", "delete ", "preedit "))]


def keys(*symbols):
    return [f"key:{s}" for s in symbols]


def suggested(result, n=0):
    """The words of the bar after the n-th "completions" step; Stevia adds emoji whose names
    match after them, which are not ours."""
    line, = result.block("completions", n)
    shown = line[line.index("[") + 1:line.index("]")].split()
    return [w for w in shown if w.isalpha()], line.endswith("active=1")


def test_every_letter_reaches_the_field_at_once(stevia, words):
    r = run(stevia, words, *keys("w", "l", "a"), "completions", "key:n")
    assert [to_field(r, f"key:{c}") for c in "wlan"] == \
        [["commit w"], ["commit l"], ["commit a"], ["commit n"]]
    assert "preedit" not in r.text
    # The bar still suggests from what was typed
    assert suggested(r) == (["wlan"], True)


def test_suggestions_from_three_letters_on(stevia, words):
    r = run(stevia, words, "key:h", "completions", "key:e", "completions", "key:l",
            "completions")
    assert [suggested(r, i) for i in range(3)] == [
        ([], True), ([], True), (["hello", "help", "helmet"], True)]


def test_a_picked_suggestion_replaces_the_word_typed(stevia, words):
    r = run(stevia, words, *keys("h", "e", "l"), "pick:help", "completions")
    assert to_field(r, "pick:help") == ["delete 3 0", "commit help "]
    assert r.block("completions") == ["completions [] active=1"]


def test_the_word_is_replaced_by_its_bytes(stevia, words):
    # ü is two bytes: the field deletes bytes before the cursor
    r = run(stevia, words, *keys("g", "r", "ü"), "pick:grüße")
    assert to_field(r, "pick:grüße") == ["delete 4 0", "commit grüße "]


def test_backspace_takes_back_a_letter_of_the_word(stevia, words):
    r = run(stevia, words, *keys("g", "r", "ü", "KEY_BACKSPACE", "KEY_BACKSPACE"),
            "completions", *keys("e", "e"), "pick:hello")
    assert to_field(r, "key:KEY_BACKSPACE", 0) == ["delete 2 0", "commit "]
    assert to_field(r, "key:KEY_BACKSPACE", 1) == ["delete 1 0", "commit "]
    assert r.block("completions") == ["completions [] active=1"]
    # "gee" is left of the word: the suggestion replaces those three bytes
    assert to_field(r, "pick:hello") == ["delete 3 0", "commit hello "]


def test_backspace_without_a_word_is_left_to_the_keyboard(stevia, words):
    # Nothing of a word to take back: Stevia's own backspace (a key press), no deletion of ours
    r = run(stevia, words, "key:KEY_BACKSPACE")
    assert to_field(r, "key:KEY_BACKSPACE") == []


def test_a_space_ends_the_word_and_only_the_space_is_added(stevia, words):
    r = run(stevia, words, *keys("w", "l", "a"), "key: ", "completions", "pick:hello")
    assert to_field(r, "key: ") == ["commit  "]
    assert r.block("completions") == ["completions [] active=1"]
    # The word ended: a suggestion picked now replaces nothing
    assert to_field(r, "pick:hello") == ["commit hello "]


def test_punctuation_ends_the_word_without_an_automatic_space(stevia, words):
    r = run(stevia, words, *keys("a", "b", "c", "."))
    assert to_field(r, "key:.") == ["commit ."]


def test_punctuation_after_a_suggestion_takes_the_place_of_its_space(stevia, words):
    r = run(stevia, words, *keys("h", "e", "l"), "pick:hello",
            "field:text=hello ,cursor=6", "key:,")
    assert to_field(r, "key:,") == ["delete 1 0", "commit , "]


def test_a_word_typed_twice_is_suggested(stevia, words):
    word = keys("z", "y", "x", "w", "v", " ")
    r = run(stevia, words, *word, *word, *keys("z", "y", "x"), "completions")
    assert r.block("completions") == ["completions [zyxwv] active=1"]


def test_moving_the_cursor_forgets_the_word(stevia, words):
    # A tap elsewhere in the field: the app reports a change it made itself (cause 1)
    r = run(stevia, words, *keys("h", "e", "l"), "field:text=hel,cursor=0,cause=1",
            "completions", "field:cause=0", "pick:hello")
    assert r.block("completions") == ["completions [] active=1"]
    assert to_field(r, "pick:hello") == ["commit hello "]


def test_enter_goes_to_the_field_as_a_key_and_ends_the_word(stevia, words):
    # Stevia presses Enter on the virtual keyboard: nothing of it through the input method
    r = run(stevia, words, *keys("h", "e", "l"), "key:KEY_ENTER", "completions", "pick:hello")
    assert to_field(r, "key:KEY_ENTER") == []
    assert suggested(r) == ([], True)
    assert to_field(r, "pick:hello") == ["commit hello "]


def test_hidden_fields_get_no_suggestions_and_plain_keys(stevia, words):
    r = run(stevia, words, "field:hint=0x40", *keys("h", "e", "l"), "completions")
    assert [to_field(r, f"key:{c}") for c in "hel"] == [["commit h"], ["commit e"],
                                                         ["commit l"]]
    assert r.block("completions") == ["completions [] active=0"]


# ----- Backspace held: whole words, of the field the cursor is in -----

# A field with text the app put there itself (cause 1): nothing of it is a word being typed
TEXT = "field:active=1,purpose=0,hint=0,text=some words,cursor=10,cause=1"
# Held, backspace repeats after half a second; the harness never lets go of the key
HOLD = ("started", "key:KEY_BACKSPACE", "wait:900")


def held(result):
    """What the field got while backspace was held; it did repeat (each one is felt)."""
    lines = result.block("wait:900")
    assert "feedback key-pressed" in lines
    return [line for line in lines if line.startswith(("commit ", "delete ", "preedit "))]


def test_held_backspace_deletes_whole_words(stevia, words):
    r = run(stevia, words, TEXT, *HOLD)
    assert held(r)[0] == "delete 5 0"


@pytest.mark.parametrize("field", [
    # A terminal (purpose 13) has no text to tell: a deletion made GTK's terminal crash, with
    # the length of the last word of the field before
    pytest.param("field:purpose=13,hint=0,text=,cursor=0,cause=0", id="terminal"),
    # The same for a field with suggestions that tells nothing of its text
    pytest.param("field:purpose=0,hint=0,text=,cursor=0,cause=0", id="silent"),
    # Never a guess in a hidden field
    pytest.param("field:hint=0x40,text=secret,cursor=6,cause=1", id="hidden"),
])
def test_held_backspace_deletes_nothing_by_the_text_of_another_field(stevia, words, field):
    r = run(stevia, words, TEXT, "field:active=0", "field:active=1", field, *HOLD)
    assert held(r) == []


def test_held_backspace_goes_by_the_text_of_the_new_field(stevia, words):
    r = run(stevia, words, TEXT, "field:active=0",
            "field:active=1,text=a longer one,cursor=8,cause=1", *HOLD)
    assert held(r)[0] == "delete 6 0"
