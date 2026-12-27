# plinius-launch.c (pocketarch-ai, pocketarch-remote): the program file of a Python program that others
# trust by its AppArmor label. A label attached to a script could be taken by swapping a link to it while
# Python starts; so the label belongs to a compiled program that runs the script by its fixed path, in its
# own process. Built and packaged by the packages' own build() and package(), run against scripts of the test.

import json
import os
import re
import shutil
import subprocess

import pytest

from conftest import PKG, compile_c

SOURCE = "plinius-launch.c"
PROGRAMS = [
    ("pocketarch-ai", "usr/lib/plinius-ai/plinius-ai-assistant", "usr/lib/plinius-ai/python/plinius-ai-assistant",
     "plinius-ai-assistant.py", "plinius.ai"),
    ("pocketarch-ai", "usr/bin/plinius-ai-conversations", "usr/lib/plinius-ai/python/plinius-ai-conversations",
     "plinius-ai-conversations.py", "plinius.ai-conversations"),
    ("pocketarch-remote", "usr/bin/plinius-remote", "usr/lib/plinius-remote/plinius-remote",
     "plinius-remote.py", "plinius.remote"),
]
TELL = """
import json, os, sys
print(json.dumps({"argv": sys.argv, "isolated": sys.flags.isolated, "path": sys.path, "prefix": sys.prefix,
                  "pid": os.getpid(), "exe": os.readlink("/proc/self/exe"), "comm": open("/proc/self/comm").read(),
                  "typelibs": os.environ.get("GI_TYPELIB_PATH"), "home": os.environ.get("HOME")}))
"""


@pytest.fixture(scope="module")
def packages(tmp_path_factory):
    """The two packages' files, from build() and package() in a copy of their directory."""
    roots = {}
    for name in ("pocketarch-ai", "pocketarch-remote"):
        base = tmp_path_factory.mktemp(name)
        shutil.copytree(PKG / name, base / "src", ignore=shutil.ignore_patterns("src", "pkg", "*.pkg.tar*"))
        subprocess.run(["bash", "-c", 'set -e; source PKGBUILD; srcdir=$PWD; pkgdir=$1; build; package', "-",
                        str(base / "pkg")], cwd=base / "src", check=True, capture_output=True,
                       env={"PATH": "/usr/bin:/bin"})
        roots[name] = base / "pkg"
    return roots


@pytest.mark.parametrize("name, program, script, source, label", PROGRAMS)
def test_the_label_belongs_to_a_program_not_a_script(packages, name, program, script, source, label):
    root = packages[name]
    profile = (PKG / "pocketarch-apparmor" / label).read_text()
    assert re.search(rf"^profile {re.escape(label)} /{program} flags=", profile, re.M)
    data = (root / program).read_bytes()
    assert data.startswith(b"\x7fELF") and (root / program).stat().st_mode & 0o777 == 0o755
    # It runs the script by its whole path; the script itself is no program anyone could start
    assert b"\0/" + script.encode() + b"\0" in data
    assert (root / script).read_bytes() == (PKG / name / source).read_bytes()
    assert (root / script).stat().st_mode & 0o777 == 0o644


def test_no_label_is_attached_to_a_script_of_ours():
    # Any package that installs a script where a profile finds its program
    attached = {m.group(1) for f in (PKG / "pocketarch-apparmor").glob("plinius.*")
                for m in re.finditer(r"^profile \S+ (/\S+)", f.read_text(), re.M)}
    assert len(attached) > 10
    for pkgbuild in PKG.glob("*/PKGBUILD"):
        for src, dest in re.findall(r'^\s*install -Dm755 (\S+) "\$pkgdir(/\S+)"', pkgbuild.read_text(), re.M):
            f = pkgbuild.parent / src
            assert not (dest in attached and f.is_file() and f.read_bytes().startswith(b"#!")), (pkgbuild, dest)


@pytest.fixture
def launcher(tmp_path):
    script = tmp_path / "script"
    script.write_text(TELL)
    return compile_c(tmp_path / "some-program", [PKG / "pocketarch-remote" / SOURCE],
                     flags=[f'-DSCRIPT="{script}"', "-Werror"]), script


def start(program, *args, **env):
    p = subprocess.Popen([str(program), *args], stdout=subprocess.PIPE, text=True,
                         env={"PATH": "/usr/bin:/bin", **env})
    out, _ = p.communicate(timeout=60)
    assert p.returncode == 0
    return json.loads(out), p.pid


def test_it_runs_its_script_isolated_in_its_own_process(launcher, tmp_path):
    program, script = launcher
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "json.py").write_text("raise SystemExit('code of another program')\n")
    said, pid = start(program, "--desktop", "a b", PYTHONPATH=str(evil), PYTHONHOME=str(evil),
                      GI_TYPELIB_PATH=str(evil), HOME="/h")
    assert said["argv"] == [str(script), "--desktop", "a b"]
    assert said["isolated"] == 1 and str(evil) not in said["path"] and said["prefix"] == "/usr"
    assert said["typelibs"] is None and said["home"] == "/h"
    # No other program file, whose own label (or none) it would get; the name stays the program's
    assert (said["pid"], said["exe"], said["comm"]) == (pid, str(program), "some-program\n")


def test_the_name_it_is_started_by_chooses_no_script(launcher, tmp_path):
    # A link swapped after the kernel opened the program: Python would open what it points to now
    program, script = launcher
    link = tmp_path / "link"
    link.symlink_to(program)
    said, _pid = start(link)
    assert said["argv"] == [str(script)]
    (tmp_path / "other.py").write_text("print('code of another program')")
    p = subprocess.run([str(tmp_path / "other.py")], executable=str(program), capture_output=True, text=True,
                       env={"PATH": "/usr/bin"}, timeout=60)
    assert json.loads(p.stdout)["argv"] == [str(script)]


def test_both_packages_have_the_same_launcher():
    assert (PKG / "pocketarch-ai" / SOURCE).read_bytes() == (PKG / "pocketarch-remote" / SOURCE).read_bytes()


def test_the_programs_import_under_it(launcher, tmp_path):
    # GObject introspection's modules find Python's functions in the process, as in python3 itself
    if subprocess.run(["/usr/bin/python3", "-I", "-c", "import gi"], capture_output=True).returncode:
        pytest.skip("no python-gobject on the host")
    program, script = launcher
    script.write_text("import ctypes, sqlite3\nfrom gi.repository import Gio, GLib\n"
                      "print(GLib.Variant('s', 'fine').unpack(), Gio.File.new_for_path('/').get_path())\n")
    r = subprocess.run([str(program)], capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin"})
    assert (r.returncode, r.stdout) == (0, "fine /\n"), r.stderr
