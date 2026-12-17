# Shared helpers for the host-side tests (run with tools/run-tests.sh, see tests/README.md).
#
# Nothing here touches the running system: scripts get their programs from stubs in a temporary
# directory, and paths they write to are pointed into tmp_path.

import importlib.machinery
import importlib.util
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.dont_write_bytecode = True

# Nothing a test starts or imports may reach the desktop or the buses of the person running the
# tests: GTK imported in this process would otherwise open their display, and a GDBus call
# their session or system bus. Tests that need a display or a bus start their own (Broadway,
# a private dbus-daemon) and set these themselves; a pytest run inside such a test (tests/apps/
# test_apps_software_ui.py) says so with PLINIUS_TEST_OWN_DISPLAY and keeps what it was given.
if not os.environ.get("PLINIUS_TEST_OWN_DISPLAY"):
    for _name in ("DISPLAY", "WAYLAND_DISPLAY", "GDK_BACKEND", "XAUTHORITY"):
        os.environ.pop(_name, None)
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/plinius-tests/session-bus"
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/nonexistent/plinius-tests/system-bus"

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "pkgbuilds"
TOOLS = REPO / "tools"


def load_script(path, name=None):
    """Import a Python script (also one without .py) as a module, without running its main."""
    path = Path(path)
    name = name or "script_" + path.name.replace("-", "_").replace(".", "_")
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(path)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def git_files(*paths):
    """Versioned files below the given repository paths, without those deleted in the working tree
    but not committed yet (a renamed patch)."""
    out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--", *map(str, paths)],
                         check=True, capture_output=True).stdout
    return [REPO / p for p in out.decode().split("\0") if p and os.path.lexists(REPO / p)]


class FakeBin:
    """A directory of stand-in programs that log their arguments.

    stub(name, script) writes a shell stub; every call appends its arguments (each ended by NUL,
    the call by \\036 and NUL, all in one write) to <dir>/<name>.log. env() is os.environ with
    the stubs first in PATH, or with only the stubs and the basic tools (isolated=True, so
    nothing real is reached by accident).
    """

    BASIC = ("sh", "bash", "cat", "printf", "echo", "sed", "awk", "grep", "tr", "cut", "head",
             "tail", "sort", "uniq", "wc", "mkdir", "rm", "mv", "cp", "ln", "ls", "stat", "test",
             "basename", "dirname", "readlink", "realpath", "touch", "chmod", "date", "env",
             "find", "xargs", "tee", "id", "sleep", "true", "false", "cmp", "diff", "od", "dd",
             "truncate", "mktemp", "seq", "expr", "install", "sha256sum", "gzip", "zstd", "lz4",
             "python3", "tac", "rev", "paste", "join", "comm", "fold", "nproc", "getopt",
             "flock", "timeout", "sync", "base64", "xxd", "cpio", "tar", "gettext")

    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)

    def stub(self, name, script="exit 0"):
        f = self.path / name
        log = self.path / (name + ".log")
        f.write_text("#!/bin/bash\n"
                     # One printf, one write: calls at the same time do not mix
                     f'printf "%s\\0" "$@" $\'\\036\' >> "{log}"\n'
                     + script + "\n")
        f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return f

    def calls(self, name):
        log = self.path / (name + ".log")
        if not log.exists():
            return []
        records = log.read_text().split("\036\0")[:-1]
        return [r.split("\0")[:-1] for r in records]

    def env(self, isolated=False, **extra):
        env = dict(os.environ)
        if isolated:
            real = self.path / ".real"
            real.mkdir(exist_ok=True)
            for tool in self.BASIC:
                found = shutil.which(tool)
                if found and not (real / tool).exists() and not (self.path / tool).exists():
                    (real / tool).symlink_to(found)
            env["PATH"] = f"{self.path}:{real}"
        else:
            env["PATH"] = f"{self.path}:{env.get('PATH', '')}"
        env["LC_ALL"] = "C.UTF-8"
        env.pop("LANGUAGE", None)
        env.update({k: str(v) for k, v in extra.items()})
        return env


def stop_programs_below(base):
    """End every program of this user whose command line names a path below base (a gpg-agent
    started for a GNUPGHOME there, a private dbus-daemon, ...), and drop the socket directory
    in /run/user that GnuPG keeps for such a home. Returns the process ids it signalled."""
    prefix = os.fsencode(f"{base}/")
    me, uid = os.getpid(), os.getuid()
    stopped = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or int(proc.name) == me:
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            argv = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue  # gone meanwhile
        if not any(prefix in a for a in argv):
            continue
        try:
            os.kill(int(proc.name), signal.SIGTERM)
        except OSError:
            continue
        stopped.append(int(proc.name))
        if os.path.basename(argv[0]) == b"gpg-agent" and b"--homedir" in argv[:-1]:
            home = argv[argv.index(b"--homedir") + 1]
            if shutil.which("gpgconf"):
                subprocess.run(["gpgconf", "--homedir", os.fsdecode(home), "--remove-socketdir"],
                               capture_output=True)
    return stopped


def _owner_alive(directory):
    """Whether the run that owns a temporary directory still runs: True or False, None when the
    directory names no owner. tools/run-tests.sh writes its process id to .owner, pytest its own
    to .lock of a numbered pytest-N (and removes that lock when it ends normally)."""
    for marker, name in ((".owner", b"run-tests.sh"), (".lock", b"pytest")):
        try:
            pid = int((directory / marker).read_text().split()[0])
        except (OSError, ValueError, IndexError):
            continue
        try:
            return name in Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return False
    return None


def _unowned_run_alive(directory, quiet=600):
    """A plinius-tests directory without .owner (just made, or from a run-tests.sh before it
    wrote one) counts as alive while a pytest of it runs or one of its logs grew lately."""
    arg = os.fsencode(f"--basetemp={directory}/")
    for proc in Path("/proc").iterdir():
        try:
            if proc.name.isdigit() and any(a.startswith(arg) for a in
                                           (proc / "cmdline").read_bytes().split(b"\0")):
                return True
        except OSError:
            continue
    try:
        newest = max([p.stat().st_mtime for p in directory.glob("*.log")]
                     + [directory.stat().st_mtime])
    except OSError:
        return False
    return time.time() - newest < quiet


def sweep_dead_runs(own, tmp=Path("/tmp"), kept_for=86400):
    """Clear what runs left that never reached their own cleanup: a run-tests.sh or pytest killed
    outright (SIGKILL, a stopped background task) leaves its agents and buses running and its
    directory in /tmp, gigabytes after a few runs. Every /tmp/plinius-tests.* and numbered
    pytest-N beside own whose run is gone: the programs below it end, a plinius-tests directory
    is removed (pytest rotates its pytest-N itself). The logs a red run keeps (.kept) stay for a
    day. Returns the directories it cleared."""
    own = Path(own)
    numbered = []
    if own.parent.name.startswith("pytest-of-"):
        numbered = [d for d in own.parent.glob("pytest-*") if d.is_dir()]
    swept = []
    for d in [*Path(tmp).glob("plinius-tests.*"), *numbered]:
        if d == own or d in own.parents or not d.is_dir():
            continue
        ours = d.name.startswith("plinius-tests.")
        try:
            if ours and time.time() - (d / ".kept").stat().st_mtime < kept_for:
                continue
        except OSError:
            pass
        alive = _owner_alive(d)
        if alive is None and ours:
            alive = _unowned_run_alive(d)
        if alive:
            continue
        stop_programs_below(d)
        if ours:
            shutil.rmtree(d, ignore_errors=True)
        swept.append(d)
    return swept


def remove_orphaned_broadway_buffers(min_age=60, shm=Path("/dev/shm")):
    """GTK3's broadway backend hands a window's pixels to broadwayd in a file shm/bdw-* (width x
    height x 4 bytes, 3 MiB for 1024x768), which broadwayd removes once it has mapped it, the
    client when it frees the surface. A client or broadwayd a test ends before that leaves the
    file behind, in memory: about 80 per full run, gigabytes after a day of runs. Removes those
    of this user that no process holds open or maps and that are older than min_age seconds (one
    being made right now is not mapped yet). Returns the names it removed."""
    uid, now = os.getuid(), time.time()
    candidates = {}
    try:
        for f in Path(shm).glob("bdw-*"):
            st = f.lstat()
            if st.st_uid == uid and stat.S_ISREG(st.st_mode) and now - st.st_mtime >= min_age:
                candidates[f.name] = f
    except OSError:
        return []
    if not candidates:
        return []
    prefix = f"{Path(shm)}/"
    used = re.compile(re.escape(prefix) + r"(bdw-[A-Za-z0-9]+)")
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            for name in used.findall((proc / "maps").read_text(errors="replace")):
                candidates.pop(name, None)
            for fd in (proc / "fd").iterdir():
                target = os.readlink(fd)
                if target.startswith(prefix):
                    candidates.pop(target[len(prefix):], None)
        except OSError:
            continue  # gone meanwhile, or not ours to read (and then not mapping our 0600 files)
    removed = []
    for name, f in sorted(candidates.items()):
        try:
            f.unlink()
        except OSError:
            continue
        removed.append(name)
    return removed


@pytest.fixture(scope="session", autouse=True)
def _stop_leftover_programs(tmp_path_factory):
    """What a test left running in its temporary directory ends with the run: hundreds of
    forgotten agents add up over many runs, and their files fill /tmp. What runs killed before
    their end left goes when the next one starts, broadway's buffers in /dev/shm as well."""
    sweep_dead_runs(tmp_path_factory.getbasetemp())
    remove_orphaned_broadway_buffers()
    yield
    stop_programs_below(tmp_path_factory.getbasetemp())
    # Those of the last test are only moments old; making one takes microseconds
    remove_orphaned_broadway_buffers(min_age=0.5)


@pytest.fixture(autouse=True)
def _keep_locale():
    """Some programs call locale.setlocale() when imported: no test may leave its locale (a
    German decimal comma, say) to the next one."""
    import locale
    saved = locale.setlocale(locale.LC_ALL)
    yield
    locale.setlocale(locale.LC_ALL, saved)


@pytest.fixture
def fake_bin(tmp_path):
    return FakeBin(tmp_path / "bin")


# tools/run-tests.sh --coverage: C programs are built with gcov's counters (and -O0, so every line
# keeps its own counter); the list of builds goes to this directory, tools/c-coverage.py reads the
# counters once the tests are done.
GCOV_DIR = os.environ.get("PLINIUS_TEST_GCOV")


def compile_c(out, sources, *, flags=(), pkgs=(), cc=None, counted=True):
    """Compile C sources for the host into out; skips the test when a library is missing.
    counted=False: never with gcov's counters, for a program that is itself the subject of a test
    (its machine code must stay as the compiler normally makes it)."""
    cc = cc or os.environ.get("CC", "cc")
    if shutil.which(cc) is None:
        pytest.skip(f"no C compiler ({cc})")
    pc_flags = []
    if pkgs:
        if shutil.which("pkg-config") is None:
            pytest.skip("no pkg-config")
        r = subprocess.run(["pkg-config", "--cflags", "--libs", *pkgs], capture_output=True,
                           text=True)
        if r.returncode != 0:
            pytest.skip(f"missing on the host: {' '.join(pkgs)}")
        pc_flags = r.stdout.split()
    gcov = GCOV_DIR and counted
    opt = ["-O0", "--coverage", "-fprofile-update=atomic"] if gcov else ["-O1"]
    cmd = [cc, "-std=gnu11", *opt, "-g", "-Wall", "-Wno-unused-function", "-o", str(out),
           *map(str, sources), *flags, *pc_flags]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, f"{' '.join(cmd)}\n{r.stderr}"
    if gcov:
        with open(os.path.join(GCOV_DIR, "builds.txt"), "a") as f:
            f.write(f"{os.path.abspath(out)}\n")
    return Path(out)


def device_files(root, device="ansuz", packages=None):
    """devices/DEVICE/device.conf, its packages and halium/ in a copied tree, as load_device of
    tools/lib.sh reads them; the pin files are the test's own. packages: another list."""
    there = Path(root) / "devices" / device
    there.mkdir(parents=True)
    shutil.copy2(REPO / "devices" / device / "device.conf", there)
    if packages is None:
        shutil.copy2(REPO / "devices" / device / "packages", there)
    else:
        (there / "packages").write_text(packages)
    shutil.copytree(REPO / "halium", Path(root) / "halium")


def bash_functions(script, *names):
    """Source only the named function definitions of a bash script (for unit tests of scripts
    whose top level does real work). Returns bash code to put before the test commands."""
    text = Path(script).read_text()
    lines = text.splitlines()
    out = []
    for name in names:
        start = None
        for i, line in enumerate(lines):
            s = line.strip()
            if s.startswith((f"{name}()", f"{name} ()", f"function {name}")):
                start = i
                break
        assert start is not None, f"{name} not found in {script}"
        if lines[start].rstrip().endswith("}") and "{" in lines[start]:
            out.append(lines[start])  # one-line function
            continue
        for j in range(start, len(lines)):
            out.append(lines[j])
            # Function bodies in this repository close with a "}" at the start of a line
            if j > start and lines[j].startswith("}"):
                break
        else:
            raise AssertionError(f"end of {name} not found in {script}")
    return "\n".join(out) + "\n"
