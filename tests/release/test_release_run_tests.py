# tools/run-tests.sh around pytest: a test that fails among the others gets one more run on its
# own, and a full run feeds the test gate (tools/test-gate.py) of tools/publish.sh. The script
# runs as a copy in a small tree in tmp_path (tools/ with run-tests.sh, test-gate.py and
# test-shards.py, one package, a few real pytest files), so the tests it runs are these files.
# However a run ends, programs its tests left running end with it and only the logs of a red run
# stay in /tmp; conftest.py's stop_programs_below does the same at the end of every pytest run.
# A run killed outright gets to neither: the next one clears what it left (sweep_dead_runs), and
# the buffers GTK3's broadway leaves in /dev/shm (remove_orphaned_broadway_buffers).

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import (TOOLS, remove_orphaned_broadway_buffers, stop_programs_below,
                      sweep_dead_runs)

OK = "def test_ok():\n    assert True\n"
# Fails the first time it runs in this tree, passes after
WOBBLY = """from pathlib import Path


def test_wobbly():
    seen = Path(__file__).with_name("seen")
    if not seen.exists():
        seen.write_text("1")
        assert False, "first run"
"""
BROKEN = "def test_broken():\n    assert False, 'always'\n"
# Fails after writing to its tmp_path, so its group has a base directory to leave behind
BROKEN_WRITES = """def test_broken_writes(tmp_path):
    (tmp_path / "big").write_bytes(bytes(1024))
    assert False, "always"
"""
# Leaves a program running whose command line names a path in its tmp_path, as gpg does with
# the gpg-agent of a GNUPGHOME there
LEAVES = """import subprocess
import sys
from pathlib import Path


def test_leaves_a_program(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)",
                          str(tmp_path / "home")])
    Path(__file__).with_name("left").write_text(str(p.pid))
"""
# Says where it runs, then waits to be interrupted
HANGS = """import os
import time
from pathlib import Path


def test_hangs(tmp_path):
    Path(__file__).with_name("hangs").write_text(f"{os.getpid()} {tmp_path}")
    time.sleep(300)
"""
SLEEP = [sys.executable, "-c", "import time; time.sleep(300)"]


def running(pid):
    """True while pid is a live process (not gone, not a zombie waiting to be reaped)."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def gone(pid, timeout=10):
    end = time.monotonic() + timeout
    while running(pid):
        if time.monotonic() > end:
            return False
        time.sleep(0.1)
    return True


class Tree:
    def __init__(self, tmp_path):
        self.root = tmp_path / "volla"
        (self.root / "tools").mkdir(parents=True)
        for s in ("run-tests.sh", "test-gate.py", "test-shards.py"):
            shutil.copy(TOOLS / s, self.root / "tools" / s)
        pkg = self.root / "pkgbuilds" / "foo"
        pkg.mkdir(parents=True)
        (pkg / "PKGBUILD").write_text("pkgname=foo\npkgver=1\npkgrel=1\n")
        (self.root / "tests").mkdir()
        self.result = self.root / "build" / "test-pass.json"
        self.tmp = tmp_path / "tmp"
        self.tmp.mkdir()

    def tests(self, **files):
        for name, text in files.items():
            (self.root / "tests" / f"test_{name}.py").write_text(text)

    def run(self, *args):
        # Neither the outer coverage measurement nor its gcov directory reaches the inner run:
        # it would measure the copies in tmp_path
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("COVERAGE_", "PLINIUS_", "PYTEST_"))}
        env.update(TMPDIR=str(self.tmp), GIT_CEILING_DIRECTORIES=str(self.root.parent))
        r = subprocess.run(["bash", str(self.root / "tools/run-tests.sh"), *args], env=env,
                           cwd=self.root, capture_output=True, text=True, timeout=300)
        # A red run with groups keeps its logs in /tmp for reading; the test reads r instead
        self.kept = []
        for logs in re.findall(r"Logs of the groups: (\S+)/\*\.log", r.stdout):
            assert logs.startswith("/tmp/plinius-tests.")
            self.kept = sorted(p.name + ("/" if p.is_dir() else "") for p in Path(logs).iterdir())
            shutil.rmtree(logs)
        return r

    def passed(self):
        return json.loads(self.result.read_text())


@pytest.fixture
def tree(tmp_path):
    if not shutil.which("nproc"):
        pytest.skip("nproc missing")
    return Tree(tmp_path)


def out(r):
    return f"exit {r.returncode}\n{r.stdout}\n{r.stderr}"


def test_green_full_run_records_the_packages(tree):
    tree.tests(ok=OK)
    r = tree.run("--jobs", "2")
    assert r.returncode == 0, out(r)
    p = tree.passed()
    assert list(p["packages"]) == ["foo"] and p["wobbly"] == []
    assert "test gate: 1 package directories passed the full run" in r.stderr
    assert list(tree.tmp.iterdir()) == []  # the snapshot is gone


def test_single_process_full_run_counts_too(tree):
    tree.tests(ok=OK)
    r = tree.run("--jobs", "1")
    assert r.returncode == 0, out(r)
    assert list(tree.passed()["packages"]) == ["foo"]


def test_a_wobbly_test_passes_when_run_again_alone(tree):
    tree.tests(ok=OK, wobbly=WOBBLY)
    r = tree.run("--jobs", "2")
    assert r.returncode == 0, out(r)
    assert "FAILED tests/test_wobbly.py::test_wobbly" in r.stdout
    assert "again alone: 1 passed" in r.stdout
    assert "WOBBLY (failed among the others, passed alone): tests/test_wobbly.py::test_wobbly" \
        in r.stdout
    assert tree.passed()["wobbly"] == ["tests/test_wobbly.py::test_wobbly"]


@pytest.mark.parametrize("dies, status", [
    ("import os\n\n\ndef test_dies():\n    os._exit(139)\n", 139),
    ("import os\n\n\ndef test_dies():\n    os._exit(1)\n", 1),  # as if tests had failed
    ("import os\n\n\ndef test_dies():\n    os._exit(0)\n", 0),  # as if all had passed
    ("import os\n\n\ndef test_dies():\n    os.kill(os.getpid(), 9)\n", 137),
])
def test_a_group_that_died_stays_red_when_a_wobbly_test_passes(tree, dies, status):
    tree.tests(dies=dies, wobbly=WOBBLY)
    tree.result.parent.mkdir()
    tree.result.write_text('{"earlier": true}')
    r = tree.run("--jobs", "2")
    assert r.returncode == 1, out(r)
    assert "WOBBLY (failed among the others, passed alone): tests/test_wobbly.py" in r.stdout
    assert re.search(rf"^DIED: group \d did not run to its end \(exit status {status}\)$",
                     r.stdout, re.M), out(r)
    assert not tree.result.exists()


def test_a_file_that_failed_to_load_stays_red_when_it_loads_alone(tree):
    """pytest runs none of the group's tests then, only this file's run again."""
    loads_later = WOBBLY.replace("def test_wobbly():\n", "if True:\n") + "\n\n" + OK
    tree.tests(loads=loads_later, ok=OK)
    r = tree.run("--jobs", "2")
    assert r.returncode == 1, out(r)
    assert "again alone: 1 passed" in r.stdout
    assert "DIED: group" in r.stdout and "(exit status 2)" in r.stdout
    assert not tree.result.exists()


@pytest.mark.parametrize("shards", ["raise SystemExit(1)\n", "print('tests/test_ok.py')\n1 / 0\n",
                                    ""])
def test_without_groups_nothing_counts_as_tested(tree, shards):
    tree.tests(ok=OK)
    (tree.root / "tools" / "test-shards.py").write_text(shards)
    r = tree.run("--jobs", "2")
    assert r.returncode == 1, out(r)
    assert "nothing was tested" in r.stderr
    assert not tree.result.exists()


def test_a_group_without_a_selected_test_did_not_die(tree):
    tree.tests(ok=OK, wobbly=WOBBLY)
    r = tree.run("--jobs", "2", "-k", "wobbly")
    assert r.returncode == 0, out(r)
    assert "1 deselected" in r.stdout and "DIED" not in r.stdout


def test_a_single_test_by_name_runs(tree):
    tree.tests(ok=OK + "\n\n" + BROKEN)
    r = tree.run("--jobs", "2", "tests/test_ok.py::test_ok")
    assert r.returncode == 0 and "1 passed" in r.stdout, out(r)
    r = tree.run("--jobs", "2", "tests/test_ok.py::test_broken")
    assert r.returncode == 1 and "1 failed" in r.stdout, out(r)


def test_a_broken_test_stays_red_and_takes_the_gate_back(tree):
    tree.tests(ok=OK)
    assert tree.run("--jobs", "2").returncode == 0
    tree.tests(broken=BROKEN)
    r = tree.run("--jobs", "2")
    assert r.returncode == 1, out(r)
    assert "again alone: 1 failed" in r.stdout
    assert "WOBBLY" not in r.stdout
    assert not tree.result.exists()
    assert "no package counts as tested" in r.stderr


def test_single_process_gets_no_second_run(tree):
    tree.tests(wobbly=WOBBLY)
    r = tree.run("--jobs", "1")
    assert r.returncode == 1, out(r)
    assert "again alone" not in r.stdout
    assert not tree.result.exists()


@pytest.mark.parametrize("args", [["tests/test_ok.py"], ["--quick"], ["-k", "ok"]])
def test_a_partial_run_leaves_the_gate_alone(tree, args):
    tree.tests(ok=OK, broken=BROKEN)
    tree.result.parent.mkdir()
    tree.result.write_text('{"earlier": true}')
    r = tree.run("--jobs", "2", *args)
    assert "test gate" not in r.stderr, out(r)
    assert tree.result.read_text() == '{"earlier": true}'


def test_a_red_run_keeps_only_the_logs_of_its_groups(tree):
    tree.tests(ok=OK, broken=BROKEN_WRITES)
    r = tree.run("--jobs", "2")
    assert r.returncode == 1, out(r)
    # No base directory of a group (the tests' tmp_path) and none of the second run alone
    # .kept: a later run leaves them for a day; .owner: whose run it was
    assert tree.kept == [".kept", ".owner", "0.log", "0.xml", "1.log", "1.xml", "again.log",
                         "failed"], tree.kept


def test_programs_the_tests_left_running_end_with_the_run(tree):
    tree.tests(ok=OK, leaves=LEAVES)
    r = tree.run("--jobs", "2")
    pid = int((tree.root / "tests" / "left").read_text())
    try:
        assert r.returncode == 0, out(r)
        assert gone(pid)
    finally:
        if running(pid):
            os.kill(pid, signal.SIGKILL)


def as_from_a_shell():
    """Ctrl-C as a shell hands it on: a bash that starts with SIGINT ignored cannot trap it, and
    pytest's process may carry an ignored or blocked SIGINT from a test before (GLib, a daemon)."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGINT])


def test_an_interrupted_run_ends_its_groups_and_leaves_nothing_in_tmp(tree):
    tree.tests(ok=OK, hangs=HANGS)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("COVERAGE_", "PLINIUS_", "PYTEST_"))}
    env.update(TMPDIR=str(tree.tmp), GIT_CEILING_DIRECTORIES=str(tree.root.parent))
    run = subprocess.Popen(["bash", str(tree.root / "tools/run-tests.sh"), "--jobs", "2"],
                           env=env, cwd=tree.root, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, preexec_fn=as_from_a_shell)
    started = tree.root / "tests" / "hangs"
    group = None
    try:
        end = time.monotonic() + 120
        while not started.exists() or not started.read_text():
            assert run.poll() is None and time.monotonic() < end, "the test never started"
            time.sleep(0.1)
        pid, base = started.read_text().split(" ", 1)
        group = int(pid)
        work = Path(base).parents[1]  # <work>/<group>/<test>0
        assert work.name.startswith("plinius-tests.")
        # The script names itself as the owner, for the sweep of a run killed outright
        assert (work / ".owner").read_text().strip() == str(run.pid)
        run.send_signal(signal.SIGINT)  # what Ctrl-C does to the script; the groups ignore it
        output = run.communicate(timeout=60)[0]
        assert run.returncode == 130, output
        assert gone(group)
        assert not work.exists()
        assert list(tree.tmp.iterdir()) == []  # the snapshot of the test gate is gone too
    finally:
        if run.poll() is None:
            run.kill()
            run.wait()
        if group and running(group):
            os.kill(group, signal.SIGKILL)


def test_stop_programs_below_ends_only_what_runs_below_the_directory(tmp_path, fake_bin, monkeypatch):
    fake_bin.stub("gpgconf")
    monkeypatch.setenv("PATH", f"{fake_bin.path}:{os.environ['PATH']}")
    below, beside = tmp_path / "base", tmp_path / "base2"
    home = below / "t0" / "gnupg"
    procs = [subprocess.Popen([*SLEEP, str(below / "t0" / "x")]),
             # Named as gpg's agent: its socket directory in /run/user goes as well
             subprocess.Popen(["gpg-agent", *SLEEP[1:], "--homedir", str(home)],
                              executable=sys.executable),
             subprocess.Popen([*SLEEP, str(beside / "x")]),  # a prefix, not below
             subprocess.Popen([*SLEEP, str(below)])]  # the directory itself
    try:
        stopped = stop_programs_below(below)
        assert sorted(stopped) == sorted(p.pid for p in procs[:2])
        for p in procs[:2]:
            assert p.wait(timeout=10) == -signal.SIGTERM
        assert all(p.poll() is None for p in procs[2:])
        assert fake_bin.calls("gpgconf") == [["--homedir", str(home), "--remove-socketdir"]]
    finally:
        for p in procs:
            p.kill()
            p.wait()


def dead_pid():
    """The id of a process that has ended."""
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def old(path, age=7200):
    t = time.time() - age
    os.utime(path, (t, t))


def test_a_run_killed_outright_is_cleared_by_the_next(tmp_path):
    tmp, own = tmp_path / "tmp", tmp_path / "own" / "0"
    own.mkdir(parents=True)
    dead = tmp / "plinius-tests.dead"
    (dead / "0" / "t0").mkdir(parents=True)
    (dead / ".owner").write_text(f"{dead_pid()}\n")
    left = subprocess.Popen([*SLEEP, str(dead / "0" / "t0" / "x")])
    # Alive: its run-tests.sh still runs
    live = tmp / "plinius-tests.live"
    live.mkdir()
    owner = subprocess.Popen(["bash", "-c", "sleep 300; :", "run-tests.sh"])
    (live / ".owner").write_text(f"{owner.pid}\n")
    beside = subprocess.Popen([*SLEEP, str(live / "x")])
    # Another process under the dead run's id is no run-tests.sh
    reused = tmp / "plinius-tests.reused"
    reused.mkdir()
    (reused / ".owner").write_text(f"{beside.pid}\n")
    try:
        assert sorted(sweep_dead_runs(own, tmp=tmp)) == [dead, reused]
        assert left.wait(timeout=10) == -signal.SIGTERM
        assert not dead.exists() and not reused.exists()
        assert live.is_dir() and owner.poll() is None and beside.poll() is None
    finally:
        for p in (left, owner, beside):
            p.kill()
            p.wait()


def test_the_sweep_leaves_its_own_run_and_fresh_logs_of_a_red_one(tmp_path):
    tmp = tmp_path / "tmp"
    mine = tmp / "plinius-tests.mine"
    own = mine / "3"
    own.mkdir(parents=True)
    (mine / ".owner").write_text(f"{dead_pid()}\n")  # would go, were it not this run's
    kept = tmp / "plinius-tests.kept"
    kept.mkdir()
    (kept / ".owner").write_text(f"{dead_pid()}\n")
    (kept / ".kept").touch()
    stale = tmp / "plinius-tests.stale"
    stale.mkdir()
    (stale / ".owner").write_text(f"{dead_pid()}\n")
    (stale / ".kept").touch()
    old(stale / ".kept", 2 * 86400)
    (tmp / "plinius-tests.file").write_text("")  # not a directory
    assert sweep_dead_runs(own, tmp=tmp) == [stale]
    assert mine.is_dir() and kept.is_dir() and not stale.exists()


def test_a_run_without_owner_counts_by_its_pytest_and_its_logs(tmp_path):
    tmp, own = tmp_path / "tmp", tmp_path / "own"
    own.mkdir()
    running_group = tmp / "plinius-tests.group"
    (running_group / "0").mkdir(parents=True)
    old(running_group / "0")
    old(running_group)
    group = subprocess.Popen([*SLEEP, f"--basetemp={running_group}/0"])
    writing = tmp / "plinius-tests.writing"
    writing.mkdir()
    (writing / "0.log").write_text("....")
    old(writing)
    quiet = tmp / "plinius-tests.quiet"
    quiet.mkdir()
    (quiet / "0.log").write_text("....")
    old(quiet / "0.log")
    old(quiet)
    try:
        assert sweep_dead_runs(own, tmp=tmp) == [quiet]
        assert running_group.is_dir() and writing.is_dir() and not quiet.exists()
    finally:
        group.kill()
        group.wait()


def test_numbered_pytest_directories_lose_their_programs_but_stay(tmp_path):
    base = tmp_path / "pytest-of-someone"
    own, killed, ended, alive = (base / f"pytest-{n}" for n in (4, 1, 2, 3))
    for d in (own, killed, ended, alive):
        d.mkdir(parents=True)
    (killed / ".lock").write_text(str(dead_pid()))  # pytest removes it when it ends normally
    holder = subprocess.Popen([*SLEEP, "pytest"])
    (alive / ".lock").write_text(str(holder.pid))
    procs = {d: subprocess.Popen([*SLEEP, str(d / "x")]) for d in (killed, ended, alive)}
    try:
        swept = sweep_dead_runs(own, tmp=tmp_path / "none")
        assert sorted(swept) == [killed, ended]
        for d in (killed, ended):
            assert procs[d].wait(timeout=10) == -signal.SIGTERM
            assert d.is_dir()
        assert procs[alive].poll() is None
    finally:
        for p in (holder, *procs.values()):
            p.kill()
            p.wait()


HOLD = """import mmap, sys, time
f = open(sys.argv[1], "r+b")
if sys.argv[2] == "map":
    m = mmap.mmap(f.fileno(), 0)
    f.close()
print("ok", flush=True)
time.sleep(300)
"""


def test_orphaned_broadway_buffers_go_those_in_use_stay(tmp_path):
    shm = tmp_path / "shm"
    shm.mkdir()
    names = ("bdw-orphan", "bdw-mapped", "bdw-open", "bdw-fresh", "gdk-other")
    for n in names:
        (shm / n).write_bytes(b"\0" * 4096)
    (shm / "bdw-dir").mkdir()
    holders = [subprocess.Popen([sys.executable, "-c", HOLD, str(shm / n), how],
                                stdout=subprocess.PIPE, text=True)
               for n, how in (("bdw-mapped", "map"), ("bdw-open", "open"))]
    try:
        for h in holders:
            assert h.stdout.readline() == "ok\n"
        for n in (*names, "bdw-dir"):
            if n != "bdw-fresh":
                old(shm / n)
        assert remove_orphaned_broadway_buffers(shm=shm) == ["bdw-orphan"]
        assert sorted(p.name for p in shm.iterdir()) == sorted(
            ["bdw-dir", "bdw-fresh", "bdw-mapped", "bdw-open", "gdk-other"])
        # Once nothing holds them any more they go as well; the fresh one with min_age 0
        for h in holders:
            h.kill()
            h.wait()
        assert remove_orphaned_broadway_buffers(min_age=0, shm=shm) == [
            "bdw-fresh", "bdw-mapped", "bdw-open"]
        assert remove_orphaned_broadway_buffers(shm=tmp_path / "missing") == []
    finally:
        for h in holders:
            h.kill()
            h.wait()
