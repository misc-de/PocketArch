# pocketarch-xdg-desktop-portal-phosh 0001: the call that starts the file chooser's backend is answered.
#
# D-Bus delivers it together with the bus name. ashpd's Builder::build() requests the name while
# zbus is still setting up the task that takes calls; lost there, xdg-desktop-portal waited 25 seconds
# and every app that asks it at its start waited along. zbus waits for that task only when its
# connection is built with an object, so the patch builds the connection that way and gives it to ashpd.

import re

from conftest import PKG, REPO

PORTAL = PKG / "pocketarch-xdg-desktop-portal-phosh"
PATCH = next(PORTAL.glob("0001-*.patch"))


def added():
    return "\n".join(l[1:] for l in PATCH.read_text().splitlines() if l.startswith("+") and l[:3] != "+++")


def test_calls_are_taken_before_the_name_is_requested():
    code = added()
    listening = code.index(".serve_at(READY_PATH, ObjectManager)?")
    assert listening < code.index("builder.build_with_connection(connection).await")
    # The way that requests the name first is gone
    assert "builder.build().await" not in code
    assert "-    if let Err(error) = builder.build().await {" in PATCH.read_text().splitlines()


def test_the_object_is_not_above_the_portals_own():
    # An ObjectManager above them would announce each of the portal's interfaces
    path, = re.findall(r'READY_PATH: &str = "(.+)";', added())
    assert not "/org/freedesktop/portal/desktop".startswith(path)


def test_updates_take_it_in_place_of_alarms():
    pkgbuild = (PORTAL / "PKGBUILD").read_text()
    for line in ('provides=("xdg-desktop-portal-phosh=$pkgver" xdg-desktop-portal-impl)',
                 "conflicts=(xdg-desktop-portal-phosh)", "replaces=(xdg-desktop-portal-phosh)"):
        assert line in pkgbuild
    assert PATCH.name in pkgbuild
    assert " pocketarch-xdg-desktop-portal-phosh " in (REPO / "image/mkimage.sh").read_text()
