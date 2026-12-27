# Android's own PulseAudio server (pocketarch-waydroid: pocketarch-android-pulse.conf, .socket,
# .service) with the microphone rule of pocketarch-appaccess. The real PipeWire, WirePlumber and
# pipewire-pulse run in a bubblewrap sandbox with their own runtime directory, network and pid
# namespace: nothing of the session or the sound card of the machine is there. The rule reads the
# cgroups of the phone's services from the command lines, the only thing changed in it.

import json
import re
import shutil
import subprocess
import sys

import pytest

from conftest import PKG

WAYDROID = PKG / "pocketarch-waydroid"
APPACCESS = PKG / "pocketarch-appaccess"
CONF = "pocketarch-android-pulse.conf"
UNITS = "pocketarch-android-pulse"
PROGRAMS = ("bwrap", "pipewire", "wireplumber", "pipewire-pulse", "pactl", "parec", "pacat", "pw-dump",
            "systemd-socket-activate")
SESSION = "/user.slice/user-1000.slice/user@1000.service/session.slice/"

# Runs in the sandbox; prints what each client got as JSON
PROBE = r'''
import json, os, signal, subprocess, sys, time
RUN = os.environ["XDG_RUNTIME_DIR"]
ANDROID, NATIVE = RUN + "/pocketarch-android-pulse/native", RUN + "/pulse/native"
os.makedirs(os.path.dirname(ANDROID), 0o700)
log = open("/tmp/log", "w")
started = []

def start(*argv, **env):
    p = subprocess.Popen(argv, env={**os.environ, **env}, stdout=log, stderr=log)
    started.append(p)
    return p

def wait(what, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if (got := what()):
            return got
        time.sleep(0.1)
    log.flush()
    sys.exit("timeout\n" + open("/tmp/log").read()[-4000:])

def pulse(server, *argv):
    return subprocess.run(argv, env={**os.environ, "PULSE_SERVER": "unix:" + server},
                          capture_output=True, text=True, timeout=15)

def graph():
    r = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=15)
    return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []

def props(o):
    return (o.get("info") or {}).get("props") or {}

def linked(server, name, *argv, seconds=15):
    """Starts a stream called name; the nodes it is linked to and how much it recorded"""
    out = open("/tmp/" + name, "wb")
    p = subprocess.Popen([*argv, "--client-name", name, "--stream-name", name, "--raw"],
                         env={**os.environ, "PULSE_SERVER": "unix:" + server},
                         stdin=open("/dev/zero", "rb"), stdout=out, stderr=log)
    end, others, node, access = time.monotonic() + seconds, set(), None, None
    try:
        while time.monotonic() < end and not others:
            time.sleep(0.3)
            objects = graph()
            nodes = {o["id"]: props(o) for o in objects if o["type"].endswith("Node")}
            node = next((i for i, x in nodes.items() if x.get("media.name") == name), node)
            client = nodes.get(node, {}).get("client.id")
            access = next((props(o).get("pipewire.access") for o in objects if o["id"] == client), access)
            for o in objects:
                if o["type"].endswith("Link"):
                    ends = {o["info"]["output-node-id"], o["info"]["input-node-id"]}
                    if node in ends:
                        others |= {nodes[i]["node.name"] for i in ends - {node}}
        while others and argv[0] == "parec" and time.monotonic() < end and not os.path.getsize("/tmp/" + name):
            time.sleep(0.1)
    finally:
        p.kill()
        p.wait()
    return {"stream": node is not None, "linked": sorted(others), "recorded": os.path.getsize("/tmp/" + name) > 0,
            "access": access}

out = {}
try:
    start("pipewire")
    wait(lambda: os.path.exists(RUN + "/pipewire-0"))
    start("wireplumber")
    start("pipewire-pulse")
    # As pocketarch-android-pulse.socket does it: the socket is handed over, the server starts with
    # the first connection
    start("systemd-socket-activate", "-l", ANDROID, "-E", "XDG_RUNTIME_DIR", "-E", "XDG_CONFIG_HOME", "-E", "HOME",
          "-E", "PULSE_RUNTIME_PATH", "pipewire", "-c", "pocketarch-android-pulse.conf",
          PULSE_RUNTIME_PATH=os.path.dirname(ANDROID))
    wait(lambda: os.path.exists(NATIVE) and os.path.exists(ANDROID))
    for server in (NATIVE, ANDROID):
        wait(lambda: "speaker" in pulse(server, "pactl", "list", "short", "sinks").stdout
             and "mic" in pulse(server, "pactl", "list", "short", "sources").stdout)
    for name, server in (("session", NATIVE), ("android", ANDROID)):
        fifo = "/tmp/fifo-" + name
        r = {"load": [], "unload": pulse(server, "pactl", "unload-module", "1").returncode}
        for module in (["module-native-protocol-tcp", "auth-anonymous=1", "listen=127.0.0.1", "port=4999"],
                       ["module-pipe-sink", "file=" + fifo], ["module-null-sink"]):
            p = pulse(server, "pactl", "load-module", *module)
            r["load"].append([p.returncode, p.stderr.strip()])
        r["fifo"] = os.path.exists(fifo)
        r["tcp"] = "4999" in subprocess.run(["ss", "-Hltn"], capture_output=True, text=True).stdout \
            if os.path.exists("/usr/bin/ss") else None
        if name == "session":
            for m in reversed(pulse(server, "pactl", "list", "short", "modules").stdout.splitlines()):
                if "4999" in m or fifo in m or "module-null-sink" in m:
                    pulse(server, "pactl", "unload-module", m.split()[0])
        r["play"] = linked(server, name + "-play", "pacat", "-p", "-d", "speaker")
        r["mic"] = linked(server, name + "-mic", "parec")
        r["named"] = linked(server, name + "-named", "parec", "-d", "mic")
        r["monitor"] = linked(server, name + "-monitor", "parec", "-d", "speaker.monitor", seconds=4)
        out[name] = r
finally:
    for p in reversed(started):
        p.terminate()
    for p in started:
        p.wait(10)
print(json.dumps(out))
'''

NODES = """context.objects = [
%s]
""" % "".join("""    { factory = adapter args = {
        factory.name = support.null-audio-sink node.name = %s node.description = %s
        media.class = %s audio.position = [ FL FR ] object.linger = true priority.session = 1000
        adapter.auto-port-config = { mode = dsp monitor = true position = preserve } } }
""" % (name, name, media) for name, media in (("speaker", "Audio/Sink"), ("mic", "Audio/Source/Virtual")))


def missing():
    absent = [p for p in PROGRAMS if not shutil.which(p)]
    if absent:
        return "missing: " + ", ".join(absent)
    r = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"], capture_output=True)
    return "bwrap makes no sandbox here" if r.returncode else None


@pytest.fixture(scope="module")
def sound(tmp_path_factory):
    why = missing()
    if why:
        pytest.skip(why)
    config = tmp_path_factory.mktemp("sound")
    data = config / "data" / "wireplumber" / "scripts"
    (data / "plinius").mkdir(parents=True)
    (data / "lib").mkdir()
    (config / "pipewire" / "pipewire.conf.d").mkdir(parents=True)
    (config / "wireplumber" / "wireplumber.conf.d").mkdir(parents=True)
    (config / "verdicts").mkdir()
    shutil.copy(WAYDROID / CONF, config / "pipewire")
    (config / "pipewire" / "pipewire.conf.d" / "nodes.conf").write_text(NODES)
    shutil.copy(APPACCESS / "70-plinius-microphone-access.conf", config / "wireplumber" / "wireplumber.conf.d")
    shutil.copy(APPACCESS / "plinius-appaccess-microphone.lua", data / "lib")
    hook = (APPACCESS / "find-plinius-microphone-access.lua").read_text()
    real = "  return info and info:get_cgroup ()\n"
    assert hook.count(real) == 1
    (data / "plinius" / "find-plinius-microphone-access.lua").write_text(hook.replace(real, f'''
  local args = {{}}
  for i = 0, (info and info:get_n_args () or 0) - 1 do args[#args + 1] = info:get_arg (i) end
  args = table.concat (args, " ")
  if args:find ("{CONF}", 1, true) then return "0::{SESSION}{UNITS}.service" end
  if args:find ("pipewire-pulse", 1, true) then return "0::{SESSION}pipewire-pulse.service" end
  return "0::{SESSION}other.service"
'''))
    # Everything of the account that is asked is refused: what Android gets it gets as Android
    (config / "verdicts" / "microphone-1000.conf").write_text(
        'plinius.microphone = { default = "deny" apps = {} cgroups = {} }\n')
    (config / "probe.py").write_text(PROBE)
    r = subprocess.run(
        ["bwrap", "--unshare-all", "--die-with-parent", "--uid", "1000", "--gid", "1000",
         "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
         "--symlink", "usr/lib", "/lib64", "--ro-bind", "/etc/ld.so.cache", "/etc/ld.so.cache",
         "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run", "--dir", "/run/user/1000",
         "--ro-bind", str(config / "verdicts"), "/run/plinius-appaccess", "--ro-bind", str(config), "/config",
         "--dir", "/tmp/home", "--clearenv", "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp/home",
         "--setenv", "XDG_RUNTIME_DIR", "/run/user/1000", "--setenv", "XDG_CONFIG_HOME", "/config",
         "--setenv", "XDG_DATA_HOME", "/config/data", "--setenv", "WIREPLUMBER_DEBUG", "2,s-client:4",
         "--setenv", "LC_ALL", "C", sys.executable, "/config/probe.py"],
        capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout[-1000:] + r.stderr[-4000:]
    return json.loads(r.stdout.splitlines()[-1])


def test_android_loads_no_modules(sound):
    session, android = sound["session"], sound["android"]
    # What the session's server does for any client: a TCP port on every address asked for, a
    # file at any path
    assert [code for code, _ in session["load"]] == [0, 0, 0] and session["fifo"] and session["tcp"] is not False
    assert all(code != 0 and "Access denied" in error for code, error in android["load"]), android["load"]
    assert not android["fifo"] and not android["tcp"] and android["unload"] != 0



def stream(node, recorded, access):
    return {"stream": True, "linked": [node] if node else [], "recorded": recorded, "access": access}


def test_android_plays_and_records_from_the_microphone(sound):
    # Every app of the account is refused the microphone here: Android gets it as Android, which
    # asks its apps itself, by the access its server gives each client
    for kind, node, recorded in (("play", "speaker", False), ("mic", "mic", True), ("named", "mic", True)):
        assert sound["android"][kind] == stream(node, recorded, "plinius-android"), kind


def test_android_does_not_record_what_the_phone_plays(sound):
    assert sound["android"]["monitor"] == stream(None, False, "plinius-android")
    # A program of the session records it as before
    assert sound["session"]["monitor"] == stream("speaker", True, "unrestricted")


def unit(name):
    return (WAYDROID / name).read_text()


def test_the_units_give_the_server_its_socket():
    socket, service = unit(UNITS + ".socket"), unit(UNITS + ".service")
    assert "\nListenStream=%t/pocketarch-android-pulse/native\n" in socket
    # Handed over by systemd it keeps this mode (a socket pipewire-pulse opens itself is 0777)
    assert "\nSocketMode=0600\nDirectoryMode=0700\n" in socket
    assert f"\nExecStart=/usr/bin/pipewire -c {CONF}\n" in service
    assert "\nEnvironment=PULSE_RUNTIME_PATH=%t/pocketarch-android-pulse\n" in service
    # Not in app.slice: there the microphone rule takes it for an app; and it needs no network
    assert "\nSlice=session.slice\n" in service and "\nRestrictAddressFamilies=AF_UNIX\n" in service
    addresses = re.findall(r"address = \"([^\"]+)\"", unit(CONF))
    assert addresses == ["unix:native"]


def test_the_package_brings_it_and_nothing_for_the_session_s_server():
    pkgbuild = unit("PKGBUILD")
    package = pkgbuild[pkgbuild.index("\npackage()"):]
    assert f'install -Dm644 {CONF} -t "$pkgdir/usr/share/pipewire"' in package
    assert f'{UNITS}.socket {UNITS}.service \\\n\t\t-t "$pkgdir/usr/lib/systemd/user"' in package
    assert f'ln -s ../{UNITS}.socket -t "$pkgdir/usr/lib/systemd/user/sockets.target.wants"' in package
    assert "pipewire-pulse.conf.d" not in package
