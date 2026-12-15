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
    titles = [title or name for name, title in groups]
    assert titles == ["container_wired", "Bluetooth", "Proxy", "VPN"], titles
    # The proxy row and the VPN list are still those the C file binds
    assert "$CcListRow proxy_row {" in page and "ListBox box_vpn {" in page
    c = (tree.root / "panels" / "network" / "cc-network-panel.c").read_text()
    assert "gtk_widget_get_ancestor (self->proxy_row, ADW_TYPE_PREFERENCES_PAGE)" in c
    assert "adw_preferences_page_insert (ADW_PREFERENCES_PAGE (page), ADW_PREFERENCES_GROUP (dns_filter), 0)" in c


def test_the_group_of_wired_devices_shows_only_with_a_device():
    # 0125: empty but visible, the group doubled the space between DNS Filter and Proxy
    try:
        tree = prepared_tree()
    except Unavailable as e:
        pytest.skip(str(e))
    network = tree.root / "panels" / "network"
    blp = (network / "cc-network-panel.blp").read_text()
    assert re.search(r"Adw\.PreferencesGroup container_wired \{\s*visible: false;\s*Box box_wired \{", blp)
    c = (network / "cc-network-panel.c").read_text()
    assert "CcNetworkPanel, container_wired);" in c
    assert ("gtk_widget_set_visible (self->container_wired, "
            "self->ethernet_devices->len + self->mobile_devices->len > 0);") in c
    # Every place that fills or empties the group updates it afterwards
    add = c[c.index("\npanel_add_device ("):c.index("\npanel_remove_device (")]
    for array in ("ethernet_devices", "mobile_devices"):
        case = add[add.index(f"g_ptr_array_add (self->{array}"):]
        assert "update_wired_section (self);" in case[:case.index("break;")]
    remove = c[c.index("\npanel_remove_device ("):c.index("\nconnection_state_changed (")]
    assert remove.index("g_ptr_array_remove (self->mobile_devices") < remove.index("update_wired_section (self);")
