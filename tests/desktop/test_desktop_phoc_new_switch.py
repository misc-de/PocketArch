# pocketarch-phoc 0059: libinput 1.33 knows a switch (a camera's lens cover) the embedded wlroots
# 0.20.2 does not, and its build stopped at -Werror=switch. switch_type_from_libinput () runs here
# as the patch leaves it, built as wlroots builds it, against a libinput with the new switch.

import subprocess

from conftest import PKG, compile_c

PATCH = next((PKG / "pocketarch-phoc").glob("0059-*.patch"))

HARNESS = r"""
#include <stdbool.h>
#include <stdio.h>

#define HAVE_LIBINPUT_SWITCH_KEYPAD_SLIDE 1
enum libinput_switch { LIBINPUT_SWITCH_LID = 1, LIBINPUT_SWITCH_TABLET_MODE,
                       LIBINPUT_SWITCH_KEYPAD_SLIDE, LIBINPUT_SWITCH_CAMERA_LENS_COVER };
enum wlr_switch_type { WLR_SWITCH_TYPE_LID, WLR_SWITCH_TYPE_TABLET_MODE, WLR_SWITCH_TYPE_KEYPAD_SLIDE };

@CODE@

int
main (void)
{
  for (int type = LIBINPUT_SWITCH_LID; type <= LIBINPUT_SWITCH_CAMERA_LENS_COVER; type++) {
    enum wlr_switch_type out = -1;
    bool known = switch_type_from_libinput (type, &out);
    printf ("%d:%d ", known, (int) out);
  }
  return 0;
}
"""


def hunk(*, patched):
    """The lines of the patch's only hunk before or after it."""
    lines = PATCH.read_text().split("\n@@ ", 1)[1].splitlines()[1:]
    keep = " +" if patched else " -"
    return "".join(line[1:] + "\n" for line in lines if line[:1] in keep)


def function(*, patched):
    """switch_type_from_libinput (), which the hunk shows whole."""
    return hunk(patched=patched).split("\n}\n", 1)[0] + "\n}\n"


def test_patch_applies_in_the_middle_of_the_file(tmp_path):
    # GNU patch looks for a hunk with less context after the change than before it only at the end
    source = tmp_path / "backend/libinput/switch.c"
    source.parent.mkdir(parents=True)
    source.write_text("// before\n" * 26 + hunk(patched=False) + "// after\n" * 20)
    subprocess.run(["patch", "-d", tmp_path, "-Np1", "-i", PATCH], check=True, timeout=10)
    assert source.read_text() == "// before\n" * 26 + hunk(patched=True) + "// after\n" * 20


def test_a_switch_wlroots_does_not_know_is_skipped(tmp_path):
    source = tmp_path / "switch.c"
    source.write_text(HARNESS.replace("@CODE@", function(patched=True)))
    program = compile_c(tmp_path / "switch", [source], flags=["-Werror=switch"])
    out = subprocess.run([program], capture_output=True, text=True, timeout=10, check=True).stdout
    assert out.split() == ["1:0", "1:1", "1:2", "0:-1"]


def test_without_the_patch_the_build_stops(tmp_path):
    source = tmp_path / "switch.c"
    source.write_text(HARNESS.replace("@CODE@", function(patched=False)))
    r = subprocess.run(["cc", "-std=gnu11", "-Werror=switch", "-c", "-o", tmp_path / "switch.o", source],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and "LIBINPUT_SWITCH_CAMERA_LENS_COVER" in r.stderr
