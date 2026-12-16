# mobile-config-firefox: plinius-home.css puts Firefox' start page into the middle of the phone's
# screen. Firefox ignores a broken rule or a missing import without a word, so both are checked.

import re
import subprocess

from conftest import PKG

DIR = PKG / "mobile-config-firefox"
CSS = re.sub(r"/\*.*?\*/", "", (DIR / "plinius-home.css").read_text(), flags=re.S)
# Nova's three columns: two sides of 150 px, at least 334 px between them, two gaps of 12 px and
# 24 px of padding on each side
THREE_COLUMNS = 2 * 150 + 334 + 2 * 12 + 2 * 24


def rule(selector):
    """The declarations of the one rule whose selector ends in SELECTOR."""
    found = re.findall(re.escape(selector) + r"\s*\{([^{}]*)\}", CSS)
    assert len(found) == 1, selector
    return found[0]


def test_one_column_wherever_three_do_not_fit():
    assert CSS.count("{") == CSS.count("}")
    assert re.findall(r"@media \(width < (\d+)px\)", CSS) == [str(THREE_COLUMNS)]
    assert "grid-template-columns: minmax(0, 1fr) !important" in rule("\n        .nova-enabled.container")


def test_every_declaration_wins_over_the_page():
    # The theme is a user sheet: without !important the page's own rules win
    declarations = re.findall(r"^\s+[a-z-]+: [^;{}]+;", CSS, flags=re.M)
    assert declarations
    assert [d for d in declarations if "!important" not in d] == []


def test_search_and_content_stay_below_the_sides():
    assert "grid-row: 5 " in rule(":has(> .search-wrapper) .content")
    assert "grid-row: 3 " in rule("> .sticky-search-sentinel")


def test_release_theme_imports_it():
    # The PKGBUILD's own printf line, run as package() does
    text = (DIR / "PKGBUILD").read_text()
    line = re.search(r"^\tprintf '@import .*?main\.css\"$", text, flags=re.M | re.S).group(0)
    out = subprocess.run(["bash", "-c", line.replace('>>"$_theme/main.css"', "")],
                         check=True, capture_output=True, text=True).stdout
    base = "chrome://mobileconfigfirefox/content/themes/release/chrome/"
    assert out.splitlines() == [f'@import "{base}{name}";'
                                for name in ("plinius-fullscreen.css", "plinius-home.css")]
    assert '"$srcdir/plinius-home.css" -t "$_theme/chrome"' in text


def test_no_line_above_a_page_with_the_toolbars_below():
    css = re.sub(r"/\*.*?\*/", "", (DIR / "plinius-fullscreen.css").read_text(), flags=re.S)
    assert css.count("{") == css.count("}")
    # Only in the phone's layout, where mobile-config-firefox puts the toolbars below the page
    phone = css[css.index("@media (max-width: 700px)"):]
    assert '@media not (-moz-pref("mcf.toolbar.positionOnTop"))' in phone
    body = re.search(r"#tabbrowser-tabpanels > :not\(\.split-view-panel\) \.browserContainer \{([^{}]*)\}", phone).group(1)
    assert "border-block-start: none !important;" in body
    assert "--content-area-start-radius: 0 !important;" in body
