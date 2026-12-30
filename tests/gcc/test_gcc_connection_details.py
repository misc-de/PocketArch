# Network (0137): the connection editor (Wi-Fi, OpenVPN, WireGuard and the others) shows the
# options of a connection on its first page and has no row "Details" any more.

import re

import pytest

from gcc_harness import Unavailable, prepared_tree


@pytest.fixture(scope="module")
def editor():
    try:
        tree = prepared_tree()
    except Unavailable as e:
        pytest.skip(str(e))
    return tree.root / "panels" / "network" / "connection-editor"


def body(source, name):
    """The definition of a function (GNOME's style: name at the start of a line, "}" too)."""
    start = source.index(f"\n{name} (")
    return source[start:source.index("\n}\n", start)]


def test_the_options_stand_between_the_settings_and_the_rows(editor):
    blp = (editor / "connection-editor.blp").read_text()
    order = re.findall(r"(?:Adw\.Bin|ListBox) (info_page|inline_page|options_page|pages_list|forget_page) \{", blp)
    assert order == ["info_page", "inline_page", "options_page", "pages_list", "forget_page"]


def test_all_three_switches_are_in_the_group_that_moves(editor):
    blp = (editor / "details-page.blp").read_text()
    group = blp[blp.index("Adw.PreferencesGroup options_group {"):blp.index("Adw.PreferencesGroup forget_group {")]
    assert re.findall(r"Adw\.SwitchRow (\w+) \{", group) == ["auto_connect_row", "all_user_row", "restrict_data_row"]
    # No group stays behind on the page nobody can open
    assert re.findall(r"Adw\.PreferencesGroup ?(\w*) \{", blp) == ["info_group", "options_group", "forget_group"]
    c = (editor / "ce-page-details.c").read_text()
    assert "CEPageDetails, options_group);" in c
    assert "adw_preferences_page_remove (ADW_PREFERENCES_PAGE (page), self->options_group);" in \
        body(c, "ce_page_details_take_options")


def test_details_gets_no_row_and_the_others_keep_their_order(editor):
    c = (editor / "net-connection-editor.c").read_text()
    assert "NetConnectionEditor, options_page);" in c
    init = body(c, "page_initialized")
    details = init[init.index("if (CE_IS_PAGE_DETAILS (page)) {"):]
    details = details[:details.index("\n    }\n")]
    assert "show_details (self, page);" in details and "return;" in details
    # The initialization is counted as done here too, or the spinner would stay
    assert "g_slist_remove (self->initializing_pages, page)" in details and "recheck_initialization (self);" in details
    assert init.index("show_details (self, page);") < init.index("new_navigation_page (page)")
    # The VPN page comes last (its secrets) but goes first: pages without a row do not count
    assert "!CE_IS_PAGE_DETAILS (page) && !CE_IS_PAGE_WIREGUARD (page)" in body(c, "page_has_row")
    assert "gtk_list_box_insert (self->pages_list, row, row_position);" in init


def test_the_details_page_lives_as_long_as_its_switches(editor):
    c = (editor / "net-connection-editor.c").read_text()
    assert "self->details_page = g_object_ref_sink (page);" in body(c, "show_details")
    assert "g_clear_object (&self->details_page);" in body(c, "net_connection_editor_finalize")
    # Back at the list of VPN types: nothing of the picked type stays
    popped = body(c, "navigation_popped_cb")
    assert "adw_bin_set_child (self->options_page, NULL);" in popped
    assert "g_clear_object (&self->details_page);" in popped


def test_a_connection_that_may_not_be_changed_keeps_its_switches_insensitive(editor):
    c = (editor / "net-connection-editor.c").read_text()
    assert "gtk_widget_set_sensitive (GTK_WIDGET (self->options_page), sensitive);" in body(c, "update_sensitivity")
