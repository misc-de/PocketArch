# pocketarch-https-mirrors (pkgbuilds/pocketarch-software) and the install script that runs it: the
# three http mirrors of ALARM that older images had behind the https one leave the phone's
# mirrorlist, all of ALARM's with a valid certificate take their place, once; every other line of
# the owner stays. The mirrorlist is in tmp_path (POCKETARCH_MIRRORLIST); chown is a stub.

import subprocess

import pytest

from conftest import PKG, REPO

SCRIPT = PKG / "pocketarch-software" / "pocketarch-https-mirrors"
INSTALL = PKG / "pocketarch-software" / "pocketarch-software.install"


def server(*urls):
    return "".join(f"Server = {u}/$arch/$repo\n" for u in urls)


ALARM = "mirror.archlinuxarm.org"
# As images up to December 2026 have it
OLD = server(f"https://de3.{ALARM}", f"http://de.{ALARM}", f"http://eu.{ALARM}", f"http://{ALARM}")
NEW = server(f"https://de3.{ALARM}", f"https://fl.us.{ALARM}", f"https://ca.us.{ALARM}")


@pytest.fixture
def mirrors(tmp_path, fake_bin):
    fake_bin.stub("chown")
    path = tmp_path / "pacman.d" / "mirrorlist"
    path.parent.mkdir()

    def run(text=None):
        if text is not None:
            path.write_text(text)
            path.chmod(0o644)
        r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, timeout=30,
                           env=fake_bin.env(isolated=True, POCKETARCH_MIRRORLIST=path))
        assert r.returncode == 0, r.stderr
        assert [p.name for p in path.parent.iterdir()] in ([], ["mirrorlist"])
        run.out = r.stdout
        return path.read_text() if path.exists() else None
    run.path, run.bin = path, fake_bin
    return run


def test_the_list_of_older_images_becomes_that_of_new_ones(mirrors):
    assert mirrors(OLD) == NEW
    assert mirrors.path.stat().st_mode & 0o777 == 0o644
    assert "only https mirrors of Arch Linux ARM now" in mirrors.out
    [chown] = mirrors.bin.calls("chown")
    assert chown[0] == f"--reference={mirrors.path}"
    # A second run has nothing to do
    before = mirrors.path.stat().st_mtime_ns
    assert mirrors() == NEW and mirrors.out == "" and mirrors.path.stat().st_mtime_ns == before


def test_new_images_and_installed_phones_get_the_same_list():
    r = subprocess.run(["bash", "-c", f'set -euo pipefail; . "{REPO}/tools/lib.sh"; phone_mirrorlist'],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout == NEW


@pytest.mark.parametrize("text", [
    NEW,
    server(f"http://dk.{ALARM}", f"https://de3.{ALARM}"),           # an http mirror the owner chose
    f"#Server = http://eu.{ALARM}/$arch/$repo\n" + NEW,             # only a comment
    server("http://printer.local/alarm"),
    "",
])
def test_a_list_without_the_old_http_lines_stays(mirrors, text):
    assert mirrors(text) == text and mirrors.out == ""


@pytest.mark.parametrize("text, expected", [
    # Lines of the owner keep their place, a mirror already there is not named twice
    ("# mine\n" + server(f"https://ca.us.{ALARM}", "http://printer.local/alarm", f"https://de3.{ALARM}",
                         f"http://eu.{ALARM}") + "# end\n",
     "# mine\n" + server(f"https://ca.us.{ALARM}", "http://printer.local/alarm", f"https://de3.{ALARM}",
                         f"https://fl.us.{ALARM}") + "# end\n"),
    # ALARM's own default
    ("## Geo-IP\n" + server(f"http://{ALARM}"), "## Geo-IP\n" + NEW),
    (f"Server\t=\thttp://de.{ALARM}/$arch/$repo/ \n", NEW),
])
def test_an_edited_list_only_loses_the_http_lines(mirrors, text, expected):
    assert mirrors(text) == expected


def test_without_a_mirrorlist(mirrors):
    assert mirrors() is None and mirrors.out == ""


@pytest.mark.parametrize("func, args, installed, runs", [
    ("post_upgrade", ["0.12-56", "0.12-55"], None, True),
    ("post_upgrade", ["0.12-57", "0.12-56"], None, False),   # later: the owner's choice stays
    ("post_install", ["0.12-56"], None, False),              # a new image has the new list
    ("post_install", ["0.12-56"], "plinius-software-0.12-44", True),
])
def test_install_script_runs_it_once_and_never_fails(tmp_path, fake_bin, func, args, installed, runs):
    text = INSTALL.read_text()
    log = tmp_path / "log"
    local = tmp_path / "local"
    local.mkdir()
    if installed:
        (local / installed).mkdir()
    fake_bin.stub("vercmp", 'if [ "$1" = "$2" ]; then echo 0; elif [ "$(printf "%s\\n%s\\n" "$1" "$2" | '
                  'sort -V | head -1)" = "$1" ]; then echo -1; else echo 1; fi')
    for path, code in (("/usr/lib/plinius-software/plinius-repo-rename", ""),
                       ("/usr/share/libalpm/scripts/pocketarch-flathub-opt-in", ""),
                       ("/usr/lib/plinius-software/pocketarch-https-mirrors", 'echo ran >> "$LOG"; exit 1')):
        assert path in text
        text = text.replace(path, str(fake_bin.stub(path.rsplit("/", 1)[1], code)))
    script = tmp_path / "pocketarch-software.install"
    script.write_text(text.replace("/var/lib/pacman/local/", f"{local}/"))
    r = subprocess.run(["bash", "-c", f'set -e; . "{script}"; {func} {" ".join(args)}'], capture_output=True,
                       text=True, env=fake_bin.env(isolated=True, LOG=log))
    assert r.returncode == 0, r.stderr
    assert log.exists() is runs


def test_the_package_installs_it():
    assert "pocketarch-https-mirrors" in (PKG / "pocketarch-software" / "PKGBUILD").read_text().split("package()")[1]
