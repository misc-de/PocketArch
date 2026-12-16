# The power menu of unl0kr (0019 of pkgbuilds/buffybox), in the program as built: main() with LVGL,
# our themes and fonts, compiled for the host from the prepared tree. Only the hardware below is a
# stand-in (c/fake_unl0kr.c): a display in memory, a finger that follows a script, and a reboot()
# that says what it was asked. Checked: the button at the top right opens the menu, each button does
# what it says and only that, the menu closes without doing anything, the look is that of Phosh's
# power menu, and every label pocketarch-crypt passes has its letters in the menu's font.

import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import PKG, REPO
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = [pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache"),
              pytest.mark.skipif(not shutil.which("gcc"), reason="no gcc")]

CFLAGS = ["-std=gnu11", "-O0", "-w", "-I.", "-Iunl0kr", "-DLV_BIG_ENDIAN_SYSTEM=0",
          "-DLV_USE_DRAW_SW_ASM=LV_DRAW_SW_ASM_NONE", "-DLV_USE_LINUX_FBDEV=1",
          "-DLV_USE_LINUX_DRM=0", "-DLV_USE_SDL=0", '-DPROJECT_VERSION="3.6.0"']
# What unl0kr does not use of LVGL, left out for the time it takes
UNUSED = re.compile(r"lvgl/src/(libs/(?!bin_decoder)|drivers/(?!lv_drivers|display/fb|fb)|others/"
                    r"|draw/(?!sw/|lv_|convert|snapshot|eve_stub)|themes/(default|mono|simple))")
POWER_BUTTON = "\uf011"  # LV_SYMBOL_POWER in the header
CLOSE = "\ue012"
WIDTH, HEIGHT, DPI = 1080, 2400, 429  # the Volla


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """(prepared tree of buffybox, unl0kr for the host)"""
    work = tmp_path_factory.mktemp("unl0kr-menu")
    try:
        r = run_prepare("buffybox", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    libs = subprocess.run(["pkg-config", "--cflags", "--libs", "inih", "libudev", "xkbcommon"],
                          capture_output=True, text=True)
    if libs.returncode != 0:
        pytest.skip("inih, libudev or xkbcommon missing on the host")
    tree = work / "src/buffybox"
    objects = work / "objects"
    objects.mkdir()

    sources = [str(p.relative_to(tree)) for p in sorted((tree / "lvgl/src").rglob("*.c"))]
    sources = [s for s in sources if not UNUSED.match(s)]
    # The program's own list, without the parts that talk to the hardware
    main = (tree / "meson.build").read_text() + (tree / "unl0kr/meson.build").read_text()
    sources += [s for s in re.findall(r"'(shared/[\w/]+\.c)'", main)
                if s not in ("shared/display.c", "shared/indev.c", "shared/terminal.c")]
    sources += [os.path.normpath(f"unl0kr/{s}") for s in re.findall(
        r"'([\w./]+\.c)'", main.split("unl0kr_sources = files(")[1].split(")")[0])]
    sources += ["squeek2lvgl/sq2lv.c", str(REPO / "tests/boot/c/fake_unl0kr.c")]

    def compiled(source):
        out = objects / (source.strip("/").replace("/", "_") + ".o")
        ends = ["-Dreboot=fake_reboot", "-Dsync=fake_sync"] if source == "unl0kr/main.c" else []
        r = subprocess.run(["gcc", *CFLAGS, *ends, "-c", source, "-o", str(out)], cwd=tree,
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-3000:]
        return str(out)

    with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        files = list(pool.map(compiled, sources))
    program = work / "unl0kr"
    r = subprocess.run(["gcc", "-o", str(program), *files, *libs.stdout.split(), "-lm", "-lpthread"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-3000:]
    yield tree, program
    shutil.rmtree(work, ignore_errors=True)


@pytest.fixture
def unl0kr(built, tmp_path):
    """Runs the prompt with the finger's steps; returns (exit code, stdout, log lines)."""
    def run(*steps, theme="plinius-original", args=()):
        log = tmp_path / "log"
        log.write_text("")
        conf = tmp_path / "unl0kr.conf"
        conf.write_text(f"[theme]\ndefault={theme}\nalternate={theme}\n[keyboard]\nautohide=false\n")
        r = subprocess.run([str(built[1]), "-n", "-g", f"{WIDTH}x{HEIGHT}", "-d", str(DPI), "-C",
                            str(conf), "-m", "Password to unlock", *args], timeout=60,
                           env={"FAKE_LOG": str(log), "FAKE_SCRIPT": "\n".join(steps),
                                "PATH": "/usr/bin:/bin"}, capture_output=True, text=True)
        return r.returncode, r.stdout, log.read_text().splitlines()
    return run


LABELS = ("--power-off-label", "Ausschalten", "--restart-label", "Neustart")


@pytest.mark.parametrize("button,how", [("Ausschalten", "power-off"), ("Neustart", "restart")])
def test_each_button_does_what_it_says(unl0kr, button, how):
    code, out, log = unl0kr(f"tapon {POWER_BUTTON}", f"tapon {button}", "quit", args=LABELS)
    # The disks are synced first; no password is printed
    assert (code, out, log) == (42, "", ["SYNC", f"REBOOT {how}"])


def test_the_menu_opens_only_on_the_button_and_in_english_without_labels(unl0kr):
    code, _, log = unl0kr("has Power Off", f"tapon {POWER_BUTTON}", "has Power Off", "has Restart", "quit")
    assert (code, log) == (0, ["NO Power Off", "YES Power Off", "YES Restart"])


@pytest.mark.parametrize("close", [f"tapon {CLOSE}", "tap 540 400", "tap 540 2000"])
def test_closing_the_menu_does_nothing_else(unl0kr, close):
    code, out, log = unl0kr(f"tapon {POWER_BUTTON}", "has Restart", close, "has Restart",
                            # and it opens again
                            f"tapon {POWER_BUTTON}", "has Restart", "quit")
    assert (code, out, log) == (0, "", ["YES Restart", "NO Restart", "YES Restart"])


def test_the_keyboard_behind_the_menu_types_nothing(unl0kr):
    key, enter = "tap 540 2000", "tap 970 2325"
    _, typed, _ = unl0kr(key, enter)
    assert len(typed) == 1
    # The same tap closes the menu, the next one types again
    assert unl0kr(f"tapon {POWER_BUTTON}", key, key, enter)[:2] == (0, typed)


def test_a_tap_on_the_card_beside_its_buttons_keeps_the_menu(unl0kr):
    code, _, log = unl0kr(f"tapon {POWER_BUTTON}", "area Power Off", "quit")
    card = [int(v) for v in log[2].split()[-4:]]
    code, _, log = unl0kr(f"tapon {POWER_BUTTON}", f"tap {card[0] + 12} {(card[1] + card[3]) // 2}",
                          "has Restart", "quit")
    assert (code, log) == (0, ["YES Restart"])


def picture(path):
    data = path.read_bytes()
    head, pixels = data.split(b"\n", 1)
    assert head == b"P6 %d %d 255" % (WIDTH, HEIGHT)
    return lambda x, y: "%02x%02x%02x" % tuple(pixels[3 * (y * WIDTH + x):3 * (y * WIDTH + x) + 3])


def test_the_look_of_phoshs_power_menu(unl0kr, tmp_path):
    shot, pressed = tmp_path / "menu.ppm", tmp_path / "pressed.ppm"
    _, _, log = unl0kr(f"tapon {POWER_BUTTON}", "area Ausschalten", "area Neustart", f"area {CLOSE}",
                       f"shot {shot}", "presson Neustart", f"shot {pressed}", "quit", args=LABELS)
    areas = [[int(v) for v in line.split()[-4:]] for line in log]
    (off_label, off, card, screen), (restart_label, restart), close = areas[:4], areas[4:6], areas[9]
    assert screen == [0, 0, WIDTH - 1, HEIGHT - 1]
    # The card in the middle of the screen, as wide as its content
    assert abs(card[0] + card[2] - WIDTH) <= 2 and abs(card[1] + card[3] - HEIGHT) <= 2
    assert 400 < card[2] - card[0] < 600
    # Two buttons of one width below each other, as high as Phosh's (62 px at 2.27), labels in line
    assert (off[0], off[2]) == (restart[0], restart[2]) and off[3] < restart[1]
    assert abs(off[3] - off[1] - 140) < 4 and off_label[0] == restart_label[0]
    # The round button sits on the corner of the card
    assert close[0] < card[2] < close[2] and close[1] < card[1] < close[3]

    at, down = picture(shot), picture(pressed)
    # Adwaita's dark surface; flat buttons, darker while pressed
    beside = (restart[0] + 30, (restart[1] + restart[3]) // 2)
    assert at(card[0] + 12, (card[1] + card[3]) // 2) == "353535" == at(*beside)
    assert down(*beside) == "1e1e1e" and down(off[0] + 30, beside[1] - 140) == "353535"
    # The screen behind is dimmed to a fifth (#242424), the label is white
    assert at(WIDTH // 2, 400) == "070707"
    assert "ffffff" in {at(x, (off_label[1] + off_label[3]) // 2) for x in range(off_label[0], off_label[2])}


@pytest.mark.parametrize("theme,color", [("plinius-glass", "2b2838"), ("breezy-light", None)])
def test_the_menu_takes_the_colors_of_the_theme(unl0kr, built, tmp_path, theme, color):
    if not color:  # no popover colors in the theme: those of its message box
        source = (built[0] / "shared/themes.c").read_text().split(f'.name = "{theme}"')[1]
        color = re.search(r"\.msgbox = \{.*?\.bg_color = 0x(\w+)", source, re.S).group(1).lower()
    shot = tmp_path / "menu.ppm"
    _, _, log = unl0kr(f"tapon {POWER_BUTTON}", "area Restart", f"shot {shot}", "quit", theme=theme)
    card = [int(v) for v in log[2].split()[-4:]]
    r, g, b = (int(picture(shot)(card[0] + 12, (card[1] + card[3]) // 2)[i:i + 2], 16) for i in (0, 2, 4))
    want = [int(color[i:i + 2], 16) for i in (0, 2, 4)]
    assert all(abs(a - w) <= 1 for a, w in zip((r, g, b), want))


def test_every_translated_label_is_in_the_font_of_the_menu(built):
    font = (built[0] / "shared/fonts/font_menu_bold.c").read_text(encoding="utf-8")
    letters = set(re.search(r"--symbols (.*)", font).group(1))
    labels = {"Switch off", "Restart"}
    for po in (PKG / "pocketarch-crypt").glob("*.po"):
        for text in ("Switch off", "Restart"):
            found = re.search(rf'^msgid "{text}"\nmsgstr "(.+)"$', po.read_text(encoding="utf-8"), re.M)
            assert found, (po.name, text)
            labels.add(found.group(1))
    assert len(labels) > 10
    assert {c for c in "".join(labels) if c not in letters} == set()
