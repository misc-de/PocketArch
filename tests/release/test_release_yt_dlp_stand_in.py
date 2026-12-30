# pkgbuilds/yt-dlp stands in for ALARM's yt-dlp under its name (doc/packaging.md, "Stand-ins"): it
# has to be an upgrade of it, and installable from what ALARM has.

import pathlib
import re
import shutil
import subprocess

import pytest

from conftest import PKG, TOOLS, load_script

DIR = PKG / "yt-dlp"
# The state of ALARM's yt-dlp that YouTube refuses
ALARM = "2025.12.08-2"


@pytest.fixture(scope="module")
def text():
    return (DIR / "PKGBUILD").read_text()


@pytest.fixture(scope="module")
def info():
    return load_script(TOOLS / "pkgbuild_data.py").srcinfo(DIR / "PKGBUILD", "aarch64")


def test_it_is_an_upgrade_of_alarms_package(info, text):
    if not shutil.which("vercmp"):
        pytest.skip("pacman's vercmp missing on the host")
    assert info["pkgname"] == ["yt-dlp"]
    version = f"{info['pkgver']}-{re.search(r'^pkgrel=(.+)$', text, re.M)[1]}"
    assert int(subprocess.check_output(["vercmp", version, ALARM])) > 0
    assert not re.search(r"^\s*(replaces|epoch)=", text, re.M)


def test_it_needs_nothing_alarm_does_not_have(text):
    depends = re.search(r"^depends=\((.*?)\)", text, re.S | re.M)[1].split()
    assert "python" in depends
    assert not {"yt-dlp-ejs", "deno"} & set(depends)
    # what yt-dlp-js starts
    assert {"bubblewrap", "webkitgtk-6.0"} <= set(depends)


def test_the_source_is_the_release_of_its_version(info):
    assert info["source"][0].endswith(f"/releases/download/{info['pkgver']}/yt-dlp.tar.gz")


def test_yt_dlp_is_given_the_runtime(text):
    options = [l for l in (DIR / "yt-dlp.conf").read_text().splitlines() if l and l[0] != "#"]
    assert options == ["--js-runtimes quickjs:/usr/lib/yt-dlp/yt-dlp-js"]
    assert 'yt-dlp-js" -t "$pkgdir/usr/lib/yt-dlp"' in text
    assert 'yt-dlp.conf" -t "$pkgdir/etc"' in text


def runtime(*args, **kw):
    return subprocess.run(["sh", DIR / "yt-dlp-js", *args], capture_output=True, text=True, timeout=60, **kw)


def test_the_runtime_answers_as_quickjs(fake_bin):
    """yt-dlp reads the version with this pattern and warns below 0.12."""
    r = runtime("--help", env=fake_bin.env())
    version = re.search(r"^QuickJS(?:-ng)?\s+version\s+(\S+)", r.stdout, re.M)[1]
    assert tuple(map(int, version.split("."))) >= (0, 12, 0)


@pytest.mark.parametrize("args", [(), ("--script",), ("--script", "a", "b"), ("/etc/passwd",)])
def test_the_runtime_takes_nothing_else(fake_bin, args):
    fake_bin.stub("bwrap")
    r = runtime(*args, env=fake_bin.env())
    assert r.returncode == 2
    assert "usage: " in r.stderr
    assert fake_bin.calls("bwrap") == []


def test_the_script_runs_shut_in(fake_bin, tmp_path):
    fake_bin.stub("bwrap")
    script = tmp_path / "a task.js"
    assert runtime("--script", str(script), env=fake_bin.env()).returncode == 0
    args, = fake_bin.calls("bwrap")
    assert {"--unshare-all", "--clearenv", "--die-with-parent", "--new-session"} <= set(args)
    assert "--share-net" not in args
    # the system's programs and the script are all it sees of the disk, and it can write neither
    binds = [args[i:i + 3] for i, a in enumerate(args) if "bind" in a]
    assert binds == [["--ro-bind", "/usr", "/usr"], ["--ro-bind", str(script), "/script.js"]]
    assert args[-4:] == ["/usr/lib/webkitgtk-6.0/jsc", "-e", "globalThis.console = {log: print}", "/script.js"]


def test_the_sandbox_with_the_real_jsc(tmp_path):
    if not (shutil.which("bwrap") and pathlib.Path("/usr/lib/webkitgtk-6.0/jsc").exists()):
        pytest.skip("bubblewrap or WebKitGTK 6.0 missing on the host")
    if subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True).returncode:
        pytest.skip("no user namespaces here")
    secret = tmp_path / "secret"
    secret.write_text("x")
    script = tmp_path / "task.js"
    script.write_text(f"""let seen = "nothing";
        try {{ seen = readFile("{secret}"); }} catch (e) {{}}
        console.log(JSON.stringify([1 + 1, seen]));""")
    r = runtime("--script", str(script))
    assert r.returncode == 0, r.stderr
    assert r.stdout == '[2,"nothing"]\n'


def test_the_tools_know_it_as_a_stand_in():
    status = load_script(TOOLS / "status.py")
    assert "yt-dlp" in status.STAND_INS
    assert "yt-dlp" in status.DATED_RELEASES
    assert status.UPSTREAM["yt-dlp"][0] == "https://github.com/yt-dlp/yt-dlp.git"
