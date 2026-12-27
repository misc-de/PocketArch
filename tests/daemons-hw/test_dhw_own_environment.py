# plinius-own-environment.h (pocketarch-dictate, pocketarch-speech): the voice assistant believes the two
# services by their AppArmor label, and whoever starts their program gets a process with the label. The
# programs are built as they are, with stand-ins for the recorder, the player and the models, and started as a
# stranger would: with a PATH, libraries, a sound server, settings and voices of its own. On a session bus of
# the test they must record, speak and read their settings as if the phone had started them, and no other process
# may open what runs between them and the recorder or the player.

import json
import os
import pwd
import re
import shutil
import subprocess
import sys

import pytest

from conftest import compile_c
from dhw_harness import FAKES, OWN_ENVIRONMENT, PKG, sandboxed_source
from test_dhw_speech import make_voice

HEADER = "plinius-own-environment.h"
ME = pwd.getpwuid(os.getuid())
OWN = {"PATH": "/usr/bin", "PIPEWIRE_CONFIG_DIR": "/usr/share/pipewire",
       "XDG_RUNTIME_DIR": f"/run/user/{ME.pw_uid}", "HOME": ME.pw_dir}


def test_both_packages_have_the_same_header():
    text = (PKG / "pocketarch-dictate" / HEADER).read_bytes()
    assert text == (PKG / "pocketarch-speech" / HEADER).read_bytes()
    for name, source in (("dictate", "plinius-dictated.c"), ("speech", "plinius-speechd.c")):
        arrays = subprocess.run(["bash", "-c", 'source PKGBUILD; printf "%s\\n" "${source[@]}"'], text=True,
                                cwd=PKG / f"pocketarch-{name}", capture_output=True, check=True).stdout.split()
        assert HEADER in arrays
        # Before anything else reads the environment
        main = re.split(r"^(?:int )?main \(", (PKG / f"pocketarch-{name}" / source).read_text(), flags=re.M)[-1]
        calls = re.findall(r"^  (?:[^\n=]*= )?(\w+) \([^)]", main.split("{", 1)[1], re.M)
        assert [c for c in calls if c != "g_autoptr"][0] == "own_environment"


TELL = r"""
#include "plinius-own-environment.h"
#include <sys/prctl.h>
int main(int argc, char **argv)
{
	char name[16];

	own_environment(argv);
	for (char **e = environ; *e; e++)
		printf("%s\n", *e);
	prctl(PR_GET_NAME, name);
	printf("argv=%d %s\npid=%d\nname=%s\n", argc, argv[argc - 1], getpid(), name);
	return 0;
}
"""


@pytest.fixture(scope="module")
def tell(tmp_path_factory):
    d = tmp_path_factory.mktemp("tell")
    (d / "tell.c").write_text(TELL)
    return compile_c(d / "tell", [d / "tell.c"], flags=[f"-I{PKG / 'pocketarch-dictate'}", "-Werror"],
                     pkgs=("glib-2.0",))


def start(program, *args, env):
    p = subprocess.Popen([str(program), *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0, err
    lines = [line for line in out.splitlines() if not line.startswith("GCOV_")]
    told = dict(line.split("=", 1) for line in lines)
    assert len(told) == len(lines)
    return told, p.pid, err


STRANGERS = {"PATH": "/h/bin", "HOME": "/h", "XDG_RUNTIME_DIR": "/h/run", "XDG_CONFIG_HOME": "/h/c",
             "XDG_DATA_HOME": "/h/d", "XDG_DATA_DIRS": "/h/s", "LD_LIBRARY_PATH": "/h/lib", "LD_DEBUG_OUTPUT": "/h/x",
             "PIPEWIRE_REMOTE": "evil", "PIPEWIRE_RUNTIME_DIR": "/h/run", "PIPEWIRE_CONFIG_DIR": "/h/p",
             "PIPEWIRE_MODULE_DIR": "/h/m", "PIPEWIRE_NODE": "evil", "SPA_PLUGIN_DIR": "/h/spa",
             "PULSE_SERVER": "unix:/h/pulse", "GSETTINGS_BACKEND": "keyfile", "GSETTINGS_SCHEMA_DIR": "/h/s",
             "GIO_EXTRA_MODULES": "/h/gio", "DCONF_PROFILE": "/h/dconf", "ESPEAK_DATA_PATH": "/h",
             "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/h/bus", "GLIBC_TUNABLES": "glibc.malloc.check=3"}


def test_nothing_of_the_starters_environment_is_left(tell):
    kept = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/b", "LANG": "de_DE.UTF-8", "LANGUAGE": "de:en",
            "LC_ALL": "", "LC_MESSAGES": "de_DE.UTF-8"}
    told, pid, _err = start(tell, "an argument", env={**STRANGERS, **kept})
    # The same process: the bus activation and its unit know it by its pid
    assert told.pop("argv") == "2 an argument" and told.pop("pid") == str(pid)
    assert told.pop("name") == "tell"    # not "exe", as the kernel names what starts from /proc/self/exe
    assert told == {**OWN, **kept}


@pytest.mark.parametrize("env", [{}, OWN, {"LANG": "C", **OWN}])
def test_little_is_enough(tell, env):
    # Nothing at all, and what is right already (in another order): no endless start
    told, _pid, _err = start(tell, env=env)
    del told["argv"], told["pid"], told["name"]
    assert told == {**OWN, **env}


def test_the_loader_forgets_what_it_was_told(tell, tmp_path):
    # LD_PRELOAD is in effect before main(): only a new start gets rid of it
    (tmp_path / "evil.c").write_text('#include <stdio.h>\n__attribute__((constructor)) static void in(void)\n'
                                     '{ fputs("evil code\\n", stderr); }\n')
    compile_c(tmp_path / "evil.so", [tmp_path / "evil.c"], flags=["-shared", "-fPIC"], counted=False)
    told, _pid, err = start(tell, env={"LD_PRELOAD": str(tmp_path / "evil.so")})
    assert "LD_PRELOAD" not in told
    # Once, in the start it was meant for. (The label refuses it there: no code from such a place.)
    assert err.count("evil code") == 1


# ---- The services themselves ----

# In the place of pw-record and pw-cat: what they were started with, and whether another process gets at the
# samples between them and the service (their stdin or stdout, opened by /proc), then half a second of samples or none
PLAYER = """#!{python} -I
import json, os, struct, subprocess, sys
playback = "--playback" in sys.argv
other = '''
import errno, os, sys
try:
    os.open(sys.argv[1], os.O_NONBLOCK | (os.O_RDONLY if sys.argv[1].endswith("0") else os.O_WRONLY))
    print("opened", end="")
except OSError as e:
    print(errno.errorcode[e.errno], end="")
'''
samples = "/proc/%d/fd/%d" % (os.getpid(), 0 if playback else 1)
reached = subprocess.run([sys.executable, "-I", "-c", other, samples], capture_output=True, text=True).stdout
with open({log!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv, "env": dict(os.environ), "samples": reached}}) + "\\n")
if playback:
    sys.stdin.buffer.read()
else:
    sys.stdout.buffer.write(struct.pack("<8000f", *[0.25] * 8000))
    sys.stdout.flush()
    sys.stdin.read()
    import signal
    signal.pause()
"""
SCRIPT = """
import sys
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
name, method, args, wait = sys.argv[1:]
args = GLib.Variant.parse(None, args, None, None) if args else None
loop, said = GLib.MainLoop(), []
bus.signal_subscribe(name, name, wait, None, None, 0, lambda *a: (said.append(a[5].unpack()), loop.quit()))
for _ in range(100):
    if bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                     GLib.Variant("(s)", (name,)), None, 0, -1, None).unpack()[0]:
        break
    GLib.usleep(100000)
path = "/" + name.replace(".", "/")
print(bus.call_sync(name, path, name, method, args, None, 0, 20000, None).unpack())
GLib.timeout_add_seconds(20, loop.quit)
said or loop.run()
print(said[0])
"""


@pytest.fixture
def bus(tmp_path):
    if shutil.which("dbus-daemon") is None or subprocess.run(
            [sys.executable, "-c", "from gi.repository import Gio"], capture_output=True).returncode:
        pytest.skip("no dbus-daemon or python-gobject")
    p = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1",
                          f"--address=unix:path={tmp_path}/bus"], stdout=subprocess.PIPE, text=True)
    yield p.stdout.readline().strip()
    p.terminate()
    p.wait()
    p.stdout.close()


@pytest.fixture
def stranger(tmp_path, bus):
    """What a program of the account would start the service with: everything it could want to be read."""
    evil = tmp_path / "evil"
    evil.mkdir()
    for name in ("pw-record", "pw-cat", "espeak-ng"):
        (evil / name).write_text(f"#!/bin/sh\ntouch {tmp_path}/fed\n")
        (evil / name).chmod(0o755)
    return {**STRANGERS, "PATH": f"{evil}:/usr/bin", "HOME": str(evil), "XDG_DATA_HOME": str(evil),
            "LD_LIBRARY_PATH": str(evil), "DBUS_SESSION_BUS_ADDRESS": bus, "LANG": "de_DE.UTF-8"}


def ask(bus, *args):
    # LANG keeps the asking program's own environment simple; it is no part of the test
    r = subprocess.run([sys.executable, "-c", SCRIPT, *args], capture_output=True, text=True, timeout=60,
                       env={"PATH": "/usr/bin", "DBUS_SESSION_BUS_ADDRESS": bus})
    assert r.returncode == 0, r.stderr
    return r.stdout.splitlines()


def put_in_place(d, name):
    (d / "bin").mkdir(exist_ok=True)
    (d / "bin" / name).write_text(PLAYER.format(python=sys.executable, log=str(d / "player.log")))
    (d / "bin" / name).chmod(0o755)
    return f'"/usr/bin/{name}"', f'"{d}/bin/{name}"'


def started_with(d):
    log = [json.loads(line) for line in (d / "player.log").read_text().splitlines()]
    assert len(log) == 1
    # A socket: a pipe opens for any program of the account, which could then feed the recognizer a "yes" or take
    # away what is read out
    assert log[0]["samples"] == "ENXIO"
    return log[0]["argv"], {k: v for k, v in log[0]["env"].items() if not k.startswith("GCOV_")
                            and k != "LC_CTYPE"}  # set by Python itself in the C locale


def test_the_voice_started_by_a_stranger(tmp_path, bus, stranger):
    d = tmp_path / "speech"
    d.mkdir()
    make_voice(d / "voices", "de-thorsten", "de", default=True, locale="de_DE")
    # A voice of the stranger's, by a name that would come first
    make_voice(tmp_path / "evil/plinius-speech/voices", "de-aaa", "de", default=True, locale="de_DE")
    src = sandboxed_source(PKG / "pocketarch-speech" / "plinius-speechd.c", d,
                           [("/usr/share/plinius-speech/voices", d / "voices"), put_in_place(d, "pw-cat")],
                           allow=OWN_ENVIRONMENT)
    program = compile_c(d / "speechd", [src], flags=[f"-I{FAKES}", "-lm", "-ldl", "-lpthread"],
                        pkgs=("gio-unix-2.0", "json-glib-1.0", "espeak-ng"))
    p = subprocess.Popen([str(program)], env=stranger)
    try:
        assert ask(bus, "org.plinius.Speech1", "Speak", "('Hallo', @a{sv} {'voice': <'de-thorsten'>})",
                   "Finished") == ["(1,)", "(1, True)"]
        argv, env = started_with(d)
        r = subprocess.run([sys.executable, "-c", SCRIPT.split("loop, said")[0] + "print(bus.call_sync(name, "
                            "'/org/plinius/Speech1', 'org.freedesktop.DBus.Properties', 'Get', args, None, 0, -1, "
                            "None).unpack()[0])", "org.plinius.Speech1", "", "('org.plinius.Speech1', 'Voice')", ""],
                           capture_output=True, text=True, env={"PATH": "/usr/bin", "DBUS_SESSION_BUS_ADDRESS": bus})
    finally:
        p.terminate()
        p.wait()
    assert argv[0] == str(d / "bin/pw-cat") and not (tmp_path / "fed").exists()
    assert env == {**OWN, "DBUS_SESSION_BUS_ADDRESS": bus, "LANG": "de_DE.UTF-8"}
    assert r.stdout.strip() != "de-aaa", "a voice from the stranger's XDG_DATA_HOME"


def test_the_ears_started_by_a_stranger(tmp_path, bus, stranger):
    d = tmp_path / "dictate"
    (d / "data/parakeet-tdt-0.6b-v3-int8").mkdir(parents=True)
    (d / "data/parakeet-tdt-0.6b-v3-int8/encoder.int8.onnx").write_text("")
    (d / "data/silero_vad_v5.onnx").write_text("")
    source = PKG / "pocketarch-dictate" / "plinius-dictated.c"
    # Who may dictate has its own tests: this caller may
    src = sandboxed_source(source, d, [
        ("/usr/share/plinius-dictate", d / "data"), put_in_place(d, "pw-record"),
        ('"/sys/kernel/security/lsm"', f'"{d}/lsm"'), ('"/proc"', f'"{d}/proc"'),
        ('"enabled")) {', '"enabled") && getenv ("SETTINGS_COUNT")) {'),
        ("if (!caller_allowed (d, sender, &who)) {", "if (0 && !caller_allowed (d, sender, &who)) {")],
        allow=OWN_ENVIRONMENT)
    (d / "main.c").write_text(f'#include "{src}"\nstatic const char *fake_text_for(const float *samples, int32_t n)\n'
                              '{ return "nothing"; }\n')
    program = compile_c(d / "dictated", [d / "main.c"], flags=[f"-I{FAKES}", "-lm"], pkgs=("gio-unix-2.0", "json-glib-1.0"))
    p = subprocess.Popen([str(program)], env=stranger, stderr=subprocess.DEVNULL)
    try:
        assert ask(bus, "org.plinius.Dictate1", "Start", "", "Level")[0] == "()"
        argv, env = started_with(d)
    finally:
        p.terminate()
        p.wait()
    assert argv[0] == str(d / "bin/pw-record") and not (tmp_path / "fed").exists()
    assert env == {**OWN, "DBUS_SESSION_BUS_ADDRESS": bus, "LANG": "de_DE.UTF-8"}
