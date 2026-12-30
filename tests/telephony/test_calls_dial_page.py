# The dial page of GNOME Calls (pocketarch-gnome-calls 0004, 0015, 0016): the number twice as large
# as before and without a frame, in the middle between the top of the page and the keys; the SIM
# selection in the middle between the dial button and the bottom of the page. A long number gets
# smaller letters instead of being cut off, and whatever is entered, the keys stay where they are.
#
# c/dial_page_harness.c shows calls-new-call-box.c and libcall-ui's dial pad of the prepared tree
# with stand-ins for the SIM slots, without a screen (gtk4-broadwayd).

import functools
import re
import subprocess
from itertools import pairwise

import pytest

import call_screen
import dial_page
from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

WIDTH, HEIGHT = 477, 850  # the page on the phone, between header bar and view switcher
SHORT, LONG, ENDLESS = "0800 1234567", "+49 800 1234567890123", "0123456789" * 5


@pytest.fixture(scope="module")
def src(tmp_path_factory):
    work = tmp_path_factory.mktemp("dial-page-src")
    try:
        r = run_prepare("pocketarch-gnome-calls", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src"


@pytest.fixture(scope="module")
def show(src, tmp_path_factory):
    built = dial_page.build(compile_c, src, tmp_path_factory.mktemp("dial-page"))
    if built is None:
        pytest.skip("no glib-compile-resources or glib-compile-schemas on the host")
    program, page_env = built
    with call_screen.display(4) as env:
        if env is None:
            pytest.skip("no broadwayd on the host, or it did not start")

        @functools.cache  # broadwayd without a browser shows about one frame a second
        def run(*numbers, width=WIDTH, height=HEIGHT, slots=1):
            """For each number {part: (x, y, width, height, mapped), "font": pixels, …}"""
            r = subprocess.run([str(program), str(width), str(height), str(slots),
                                ",".join(numbers)], capture_output=True, text=True, timeout=90,
                               env={**env, **page_env})
            if r.returncode == 77:
                pytest.skip("the harness found no display")
            assert r.returncode == 0, r.stdout + r.stderr
            assert not re.search("CRITICAL|WARNING", r.stderr), r.stderr
            result = []
            for line in r.stdout.splitlines():
                kind, *rest = line.split(" ")
                if kind == "number":
                    result.append({})
                elif len(rest) == 1:
                    result[-1][kind] = float(rest[0])
                else:
                    result[-1][kind] = tuple(int(n) for n in rest)
            return result
        yield run


def bottom(part):
    return part[1] + part[3]


def middle(part):
    return part[0] + part[2] / 2


@pytest.mark.parametrize("slots", [1, 2])
def test_the_number_is_in_the_middle_between_the_top_and_the_keys(show, slots):
    page, = show(SHORT, slots=slots)
    above, below = page["entry"][1], page["keys"][1] - bottom(page["entry"])
    assert abs(above - below) <= 1
    assert above > 40, "more than the smallest gap: the page has room"
    assert abs(middle(page["entry"]) - WIDTH / 2) <= 1


def test_the_sim_selection_is_in_the_middle_between_the_dial_button_and_the_bottom(show):
    page, = show(SHORT, slots=2)
    assert page["slots"][4] == 1
    above = page["slots"][1] - bottom(page["dial"])
    below = page["page"][3] - bottom(page["slots"])
    assert abs(above - below) <= 1 and above > 40
    assert abs(middle(page["slots"]) - WIDTH / 2) <= 1


def test_with_one_sim_there_is_no_selection(show):
    page, = show(SHORT)
    assert page["slots"][4] == 0


def test_the_keys_keep_clear_of_the_bottom_edge(show):
    for slots in (1, 2):
        page, = show(SHORT, slots=slots)
        assert page["page"][3] - bottom(page["dial"]) > 40
        assert abs(middle(page["keys"]) - WIDTH / 2) <= 1


def test_the_digits_are_twice_as_large_and_the_hint_is_not(show):
    empty, number = show("-", SHORT)
    assert number["font"] == 48
    assert empty["placeholder"] == 24
    assert number["text"] < number["digits"][2]


def test_there_is_no_frame_around_it(show, src):
    page, = show(SHORT)
    assert page["frame"] == 0
    css = (src / "libcall-ui/src/style.css").read_text()
    rule = css[css.index("cui-dialpad      .phone-number-entry {"):].split("}")[0]
    assert "outline: none;" in rule, "nor the ring of the focus"
    # Calls' stylesheet has the same priority: a size there would win or lose by chance
    assert "phone-number-entry" not in (src / "calls/src/style.css").read_text()


def test_a_long_number_gets_smaller_digits_and_is_seen_whole(show):
    short, long, again = show(SHORT, LONG, SHORT)
    assert 24 < long["font"] < 48
    assert long["digits"][2] - 12 <= long["text"] <= long["digits"][2]
    assert again == short, "large again when it is short again"


def test_the_digits_never_get_smaller_than_before(show):
    page, = show(ENDLESS)
    assert page["font"] == 24
    assert page["text"] > page["digits"][2], "the field scrolls, as before"
    assert page["page"][2] == WIDTH, "and the page does not get wider"


def test_the_keys_stay_where_they_are_whatever_is_entered(show):
    pages = show("-", "1", SHORT, LONG, ENDLESS, "-")
    for part in ("entry", "keys", "dial", "delete"):
        for before, after in pairwise(pages):
            assert before[part] == after[part], part


def test_a_page_that_gets_narrower_or_wider_fits_the_digits_anew(show):
    wide, narrow = show("+49 800 1234567", width="477x360")
    assert wide["font"] == 48 and narrow["font"] < 48
    assert narrow["text"] <= narrow["digits"][2]
    narrow, wide = show("+49 800 1234567", width="360x477")
    assert narrow["font"] < 48 and wide["font"] == 48


def test_a_low_page_scrolls_and_keeps_everything_one_below_the_other(show):
    page, = show(SHORT, height=300, slots=2)
    parts = [page[p] for p in ("entry", "keys", "dial", "slots")]
    for upper, lower in pairwise(parts):
        assert bottom(upper) < lower[1]


def test_the_voip_address_stays_in_the_middle_of_the_page(show):
    page, = show("-", slots="voip")
    assert (page["entry"][4], page["keys"][4], page["address"][4]) == (0, 0, 1)
    assert abs(page["address"][1] + page["address"][3] / 2 - HEIGHT / 2) <= 12


def test_the_pkgbuild_applies_both_patches():
    text = (PKG / "pocketarch-gnome-calls/PKGBUILD").read_text()
    for tree, number in (("libcall-ui", "0015"), ("calls", "0016")):
        patch = next((PKG / "pocketarch-gnome-calls").glob(f"{number}-*.patch"))
        assert f'patch -d {tree} -Np1 -i "$srcdir/{patch.name}"' in text
