# GTK 3 without a screen: gtk3's broadwayd for the harnesses that lay out or draw real widgets.
# Use: from broadway_helper import display  # noqa: F401 (a fixture)

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def display():
    """gtk3's broadwayd on a unix socket of its own; yields the environment for GTK"""
    tool = shutil.which("broadwayd")
    if tool is None:
        pytest.skip("no broadwayd (gtk3) on the host")
    # Unix socket paths are short: a directory of our own in /tmp
    run = Path(tempfile.mkdtemp(prefix="broadway-", dir="/tmp"))
    daemon = subprocess.Popen([tool, "-u", str(run / "http"), ":7"],
                              env=dict(os.environ, XDG_RUNTIME_DIR=str(run)),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while not (run / "http").exists():
            if daemon.poll() is not None or time.monotonic() > deadline:
                pytest.skip("broadwayd did not start")
            time.sleep(0.01)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(run),
               "XDG_RUNTIME_DIR": str(run), "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":7",
               "NO_AT_BRIDGE": "1", "GSETTINGS_BACKEND": "memory", "LC_ALL": "C.UTF-8"}
        for name in ("PLINIUS_TEST_GCOV", "GCOV_PREFIX", "GCOV_PREFIX_STRIP"):
            if name in os.environ:
                env[name] = os.environ[name]
        yield env
    finally:
        daemon.terminate()
        try:
            daemon.wait(5)
        except subprocess.TimeoutExpired:
            daemon.kill()
        shutil.rmtree(run, ignore_errors=True)
