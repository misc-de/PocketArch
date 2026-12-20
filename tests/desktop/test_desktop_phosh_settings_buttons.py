# pocketarch-phosh 0169: at the bottom of the unfolded panel the gear (right) opens GNOME Settings,
# three dots (left) open phosh-mobile-settings. 0170: the clock row's shift below the camera hole
# is padding of the black card instead of a transparent margin, so no strip of the half
# transparent background stays open above the card.

import re
import xml.etree.ElementTree as ET

from conftest import PKG

PHOSH = PKG / "pocketarch-phosh"
BUTTONS = next(PHOSH.glob("0169-top-panel-*.patch"))
CARD = next(PHOSH.glob("0170-top-panel-*.patch"))


def part(patch, path):
    """The diff of one file in a patch."""
    text = patch.read_text().split(f"+++ b/{path}\n", 1)[1]
    return text.split("\ndiff --git", 1)[0].split("\n-- \n", 1)[0]


def hunks(patch, path):
    lines = part(patch, path).splitlines()
    removed = "\n".join(line[1:] for line in lines if line.startswith("-"))
    added = "\n".join(line[1:] for line in lines if line.startswith("+"))
    return removed, added


def after(patch, path):
    """The file's lines as the patch leaves them (context and added lines, per hunk)."""
    return "\n".join(line[1:] for line in part(patch, path).splitlines()
                     if line[:1] in (" ", "+"))


def dots_button():
    """The revealer 0169 adds, parsed as XML."""
    _removed, added = hunks(BUTTONS, "src/ui/top-panel.ui")
    fragment = re.search(r"^ {16}<child>\n.*?\n {16}</child>$", added, re.M | re.S).group(0)
    return ET.fromstring(fragment)


def props(element):
    return {p.get("name"): p.text for p in element.findall("property")}


def test_the_dots_open_mobile_settings_at_the_bottom_left():
    child = dots_button()
    revealer = child.find("object")
    assert revealer.get("class") == "GtkRevealer"
    assert revealer.get("id") == "launch_mobile_settings_revealer"
    button = revealer.find("child/object")
    p = props(button)
    assert button.get("class") == "GtkButton"
    assert button.get("id") == "btn_mobile_settings"
    assert p["action-name"] == "panel.launch-mobile-panel"
    assert p["action-target"] == '("topbar", [<"">])'
    assert p["halign"] == "start" and p["valign"] == "end"
    assert p["name"] == "settings-more"
    image = props(button.find("child/object"))
    assert image["icon-name"] == "view-more-symbolic"
    # the 16 px of a button symbol, like the lock and power buttons
    assert "pixel-size" not in image


def test_both_look_like_the_lock_and_power_buttons():
    _removed, added = hunks(BUTTONS, "src/ui/top-panel.ui")
    assert added.count('<class name="phosh-topbar-button"/>') == 2
    removed, _added = hunks(BUTTONS, "src/ui/top-panel.ui")
    assert removed.count('<property name="pixel-size">24</property>') == 1
    assert "pixel-size" not in added
    assert 'id="btn_settings">' in added
    # the upstream rule that took the gear's background is gone
    removed, added = hunks(BUTTONS, "src/stylesheet/common.css")
    assert "#settings-gear {\n  background: none;\n}" in removed and not added.strip()


def test_the_gap_below_is_the_revealers_not_the_buttons():
    # a margin of the button would count into the height the size group gives it
    _removed, added = hunks(BUTTONS, "src/ui/top-panel.ui")
    for rid in ("launch_mobile_settings_revealer", "launch_settings_revealer"):
        part = after(BUTTONS, "src/ui/top-panel.ui").split(f'id="{rid}">', 1)[1]
        part = part.split("<child>", 1)[0]
        assert '<property name="margin-bottom">6</property>' in part
    assert added.count('<property name="margin-bottom">6</property>') == 2


def test_a_size_group_makes_them_as_high_as_the_clock_row():
    _removed, added = hunks(BUTTONS, "src/ui/top-panel.ui")
    assert '<object class="GtkBox" id="box_clock_labels">' in added
    group = re.search(r'^  <object class="GtkSizeGroup">\n.*?\n  </object>$', added,
                      re.M | re.S).group(0)
    root = ET.fromstring(group)
    assert props(root)["mode"] == "vertical"
    assert [w.get("name") for w in root.findall("widgets/widget")] == [
        "box_clock_labels", "btn_mobile_settings", "btn_settings"]
    # the clock and date column, which the lock and power buttons fill: it replaces the unnamed
    # vertical box in the center of the clock row
    removed, _added = hunks(BUTTONS, "src/ui/top-panel.ui")
    assert '              <object class="GtkBox">' in removed.splitlines()
    assert '<child type="center">\n              <object class="GtkBox" id="box_clock_labels">' in \
        after(BUTTONS, "src/ui/top-panel.ui")


def test_the_dots_are_the_first_child_before_the_arrow():
    ui = after(BUTTONS, "src/ui/top-panel.ui")
    box = ui.index('<object class="GtkBox">')
    dots = ui.index('id="launch_mobile_settings_revealer"')
    arrow = ui.index('<child type="center">\n                  <object class="PhoshArrow" id="arrow">')
    assert box < dots < arrow
    assert ui[box:dots].count("<child>") == 1


def test_the_gear_opens_gnome_settings_without_a_panel():
    removed, added = hunks(BUTTONS, "src/ui/top-panel.ui")
    assert "panel.launch-mobile-panel" in removed and "action-target" in removed
    gear = after(BUTTONS, "src/ui/top-panel.ui").split("panel.launch-settings</property>", 1)[1]
    assert gear.split("</object>", 1)[0].count('<property name="name">settings-gear</property>') == 1
    assert "action-target" not in gear

    _removed, code = hunks(BUTTONS, "src/top-panel.c")
    body = code.split("on_launch_settings_activated (GSimpleAction", 1)[1].split("\n}\n", 1)[0]
    assert 'g_desktop_app_info_new ("org.gnome.Settings.desktop")' in body
    # no action: org.freedesktop.Application.Activate, GNOME Settings stays on its page
    assert "phosh_util_activate_action (G_APP_INFO (info), NULL, NULL, self->cancel," in body
    assert "on_open_panel_ready, self);" in body
    assert body.index("if (self->on_lockscreen)") < body.index("g_desktop_app_info_new")
    assert "if (info == NULL)" in body
    assert "phosh_settings_hide_details" in body
    assert "#include <gio/gdesktopappinfo.h>" in code
    assert '{ .name = "launch-settings", .activate = on_launch_settings_activated },' in code


def test_both_buttons_follow_the_panel_and_the_lock_screen():
    _removed, code = hunks(BUTTONS, "src/top-panel.c")
    assert ("gtk_revealer_set_reveal_child (GTK_REVEALER (self->launch_mobile_settings_revealer),\n"
            "                                 progress <= 0.0);") in code
    assert re.search(r'lookup_action \(G_ACTION_MAP \(self->actions\), "launch-settings"\);\n'
                     r'\s+g_object_bind_property \(self, "on-lockscreen",\n'
                     r'\s+action, "enabled",\n'
                     r'\s+G_BINDING_SYNC_CREATE \| G_BINDING_INVERT_BOOLEAN\);', code)
    assert re.search(r'self->launch_mobile_settings_revealer,\n\s+"visible",\n'
                     r'\s+G_BINDING_SYNC_CREATE \| G_BINDING_INVERT_BOOLEAN\);', code)
    assert ("gtk_widget_class_bind_template_child (widget_class, PhoshTopPanel, "
            "launch_mobile_settings_revealer);") in code
    assert "GtkWidget *launch_mobile_settings_revealer;" in code


def test_both_are_as_far_in_as_the_lock_and_power_buttons():
    removed, added = hunks(BUTTONS, "src/top-panel.c")
    # margins, not padding: the buttons have a background now
    assert '"  padding-right: %dpx;"' in removed
    assert '"#settings-gear {"\n                         "  margin-right: %dpx;"' in \
        after(BUTTONS, "src/top-panel.c")
    assert '"#settings-more {"\n                         "  margin-left: %dpx;"' in added
    assert "settings_inset = MAX (launch_settings_revealer_shift, CLOCK_ROW_INSET);" in added
    assert "settings_inset, settings_inset);" in added
    assert "#define CLOCK_ROW_INSET 22 /* px */" in added


def test_0170_puts_them_as_far_in_as_the_clock_rows_padding():
    removed, added = hunks(CARD, "src/top-panel.c")
    assert "#define CLOCK_ROW_INSET 22 /* px */" in removed
    assert "CLOCK_ROW_INSET" not in added
    assert "settings_inset = MAX (launch_settings_revealer_shift, CLOCK_BOX_PADDING);" in added


def test_the_card_spans_the_width_and_is_square_at_the_top():
    removed, added = hunks(CARD, "src/stylesheet/common.css")
    assert removed.count("margin-left: 6px;") == 2 and removed.count("margin-right: 6px;") == 2
    assert "border-top-left-radius: 24px;" in removed
    assert "border-top-right-radius: 24px;" in removed
    assert "margin" not in added and "radius" not in added
    css = after(CARD, "src/stylesheet/common.css")
    clock = css.split(".phosh-clock-box {", 1)[1].split("}", 1)[0]
    assert "padding: 16px;" in clock and "background-color: @phosh_bg_color;" in clock
    menu = css.split("widget.phosh-settings-menu > scrolledwindow {", 1)[1].split("}", 1)[0]
    # the bottom corners stay round
    assert "border-bottom-left-radius: 24px;" in menu
    assert "border-bottom-right-radius: 24px;" in menu
    assert "margin" not in menu


def test_the_clock_row_has_no_transparent_margin_any_more():
    removed, added = hunks(CARD, "src/top-panel.c")
    assert "gtk_widget_set_margin_top (self->box_clock, top_margin);" in removed
    assert "set_margin_top" not in added
    assert "clock_box_shift = phosh_layout_manager_get_clock_box_shift (layout_manager);" in added
    assert '"phosh-top-panel .phosh-clock-box {"\n                         "  padding-top: %upx;"' \
        in added
    assert "CLOCK_BOX_PADDING + clock_box_shift);" in added
    assert "#define CLOCK_BOX_PADDING 16 /* px */" in added
    assert "padding: 16px;" in after(CARD, "src/stylesheet/common.css")


def test_the_padding_constant_matches_the_stylesheet():
    # 0052 gives the clock row its card look with this padding; 0170 adds the shift on top
    card = next(PHOSH.glob("0052-top-panel-*.patch")).read_text()
    rule = card.split(".phosh-clock-box {", 1)[1].split("}", 1)[0]
    assert re.search(r"^\s*padding: 16px;$", rule, re.M)
    assert "background-color: @phosh_bg_color;" in rule


def test_each_patch_adds_one_placeholder_and_one_argument():
    for patch, placeholder, removed_args, added_args in (
            (BUTTONS, "%dpx", "launch_settings_revealer_shift);",
             "settings_inset, settings_inset);"),
            (CARD, "%upx", "settings_inset, settings_inset);",
             "settings_inset, settings_inset,\n"
             "                         CLOCK_BOX_PADDING + clock_box_shift);")):
        removed, added = hunks(patch, "src/top-panel.c")
        assert len(re.findall(r"%[du]px", added)) - len(re.findall(r"%[du]px", removed)) == 1
        assert placeholder in added
        assert removed.splitlines()[-1].strip() == removed_args
        assert added_args in added


def test_the_pkgbuild_applies_both_after_the_power_menu_with_checksums():
    pkgbuild = (PHOSH / "PKGBUILD").read_text()
    applied = re.findall(r'patch -d phosh -Np1 -i "\$srcdir/(\d{4})-', pkgbuild)
    assert applied[applied.index("0168"):applied.index("0168") + 3] == ["0168", "0169", "0170"]
    for patch in (BUTTONS, CARD):
        assert f"\t{patch.name}\n" in pkgbuild
    assert "the top bar's settings button stay with phosh-mobile-settings" not in pkgbuild
