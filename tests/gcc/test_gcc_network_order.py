# Network (0123): the Proxy group comes before the VPN group, both below Bluetooth; the DNS
# Filter's group goes on top from C (0073), so the page reads DNS Filter, Proxy, VPN.

import re

import pytest

from gcc_harness import Unavailable, prepared_tree


def test_proxy_above_vpn_on_the_network_page():
    try:
        tree = prepared_tree()
    except Unavailable as e:
        pytest.skip(str(e))
    blp = (tree.root / "panels" / "network" / "cc-network-panel.blp").read_text()
    page = blp[blp.index('name: "network-page";'):]
    groups = re.findall(r"Adw\.PreferencesGroup(?: (\w+))? \{\s*(?:visible: \w+;\s*)?(?:title: _\(\"([^\"]+)\"\);)?", page)
    titles = [title or name or "wired" for name, title in groups]
    assert titles == ["wired", "Bluetooth", "Proxy", "VPN"], titles
    # The proxy row and the VPN list are still those the C file binds
    assert "$CcListRow proxy_row {" in page and "ListBox box_vpn {" in page
    c = (tree.root / "panels" / "network" / "cc-network-panel.c").read_text()
    assert "gtk_widget_get_ancestor (self->proxy_row, ADW_TYPE_PREFERENCES_PAGE)" in c
    assert "adw_preferences_page_insert (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (dns_filter), 0)" in c
