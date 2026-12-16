# pocketarch-phosh 0155: Log Out in the power menu and in the quick settings' system menu with a
# single account too, instead of only with a second account (0088).

import re

from conftest import PKG

PHOSH = PKG / "pocketarch-phosh"
PATCH = next(PHOSH.glob("0155-shell-Log-Out-*.patch"))


def hunks(path):
    """The lines the patch removes and adds in one file."""
    part = PATCH.read_text().split(f"+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    lines = part.splitlines()
    removed = "\n".join(line[1:] for line in lines if line.startswith("-"))
    added = "\n".join(line[1:] for line in lines if line.startswith("+"))
    return removed, added


def test_both_buttons_are_visible_from_the_start():
    for ui, indent in (("src/ui/power-menu.ui", 16), ("src/ui/top-panel.ui", 12)):
        removed, added = hunks(ui)
        assert removed == " " * indent + '<property name="visible">0</property>'
        assert added == " " * indent + '<property name="visible">1</property>'
        # the line changed is the one right below btn_logout
        part = PATCH.read_text().split(f"+++ b/{ui}\n", 1)[1]
        assert re.search(r'id="btn_logout">\n-\s+<property name="visible">0', part)


def test_no_menu_hides_log_out_any_more():
    removed, added = hunks("src/top-panel.c")
    assert "on_menu_system_show (PhoshTopPanel *self)" in removed
    assert 'g_signal_connect_object (self->menu_system, "show"' in removed
    assert "gtk_widget_set_visible" not in added
    assert "set_enabled" not in added
    removed, added = hunks("src/power-menu-manager.c")
    assert "phosh_power_menu_set_show_logout" in removed and not added


def test_the_account_count_is_gone():
    removed, _added = hunks("src/util.c")
    assert "phosh_util_plinius_has_other_accounts (void)" in removed
    assert "#include <pwd.h>" in removed
    removed, _added = hunks("src/power-menu.c")
    assert "phosh_power_menu_set_show_logout (PhoshPowerMenu *self, gboolean show_logout)" in removed
    for header, name in (("src/util.h", "phosh_util_plinius_has_other_accounts"),
                         ("src/power-menu.h", "phosh_power_menu_set_show_logout")):
        removed, added = hunks(header)
        assert name in removed and not added


def test_the_lock_screen_still_turns_log_out_off():
    # 0088 disables the action while the shell is locked; 0155 leaves that alone
    assert "power-menu-manager.c" in PATCH.read_text()
    assert '"logout");\n  g_simple_action_set_enabled (G_SIMPLE_ACTION (action), !locked);' in \
        next(PHOSH.glob("0088-shell-Log-Out-*.patch")).read_text().replace("\n+", "\n")
    removed, _added = hunks("src/power-menu-manager.c")
    assert "!locked" not in removed


def test_no_later_patch_uses_what_0155_removes():
    number = int(PATCH.name[:4])
    for patch in sorted(PHOSH.glob("[0-9][0-9][0-9][0-9]-*.patch")):
        if int(patch.name[:4]) <= number:
            continue
        text = patch.read_text()
        assert "plinius_has_other_accounts" not in text, patch.name
        assert "set_show_logout" not in text, patch.name


def test_the_pkgbuild_applies_it_after_the_camera_light_with_its_checksum():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0154") + 1] == "0155"
    assert f"\t{PATCH.name}\n" in pkgbuild
