# ofono-sailfish 0006: GetServingCellInformation (the signal details in the desktop's network card)
# answers once and with the right values. Before, oFono answered with the cells it already knew
# while it was still setting up the request, answered again with the next update and aborted: mobile
# network, calls and data were gone until it had started again. RSRP and RSRQ were swapped, and
# given in dB instead of the index the API promises.
#
# The driver from the prepared tree runs in c/ofono_cellinfo_netmon_harness.c.

import subprocess
import time
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

HARNESS = Path(__file__).parent / "c/ofono_cellinfo_netmon_harness.c"
SANITIZE = ["-fsanitize=address,undefined", "-fno-sanitize-recover=undefined"]

# What the three files use of oFono's internal header
OFONO_H = """#pragma once
#include <glib.h>
#include <limits.h>
#include <stdlib.h>
#include <ofono/types.h>
#include <ofono/log.h>
#include <ofono/cell-info.h>
#define ofono_warn(...) g_warning(__VA_ARGS__)
"""


@pytest.fixture(scope="module")
def netmon(tmp_path_factory):
    d = tmp_path_factory.mktemp("ofono-netmon")
    try:
        r = run_prepare("ofono-sailfish", d / "src")
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    tree = next((d / "src").rglob("plugins/cellinfo-netmon.c")).parent.parent
    build = d / "build"
    build.mkdir()
    for name in ("plugins/cellinfo-netmon.c", "src/cell-info-control.c",
                 "src/cell-info-control.h", "src/cell-info.c"):
        (build / Path(name).name).write_text((tree / name).read_text())
    (build / "ofono").symlink_to(tree / "include")
    (tree / "include/version.h").write_text('#define OFONO_VERSION "test"\n')  # configure's
    (build / "ofono.h").write_text(OFONO_H)
    program = compile_c(d / "netmon", [HARNESS, *sorted(build.glob("*.c"))],
                        flags=["-DOFONO_API_SUBJECT_TO_CHANGE", f"-I{build}", *SANITIZE],
                        pkgs=["glib-2.0"])

    def run(*steps):
        r = subprocess.run([program, *steps], capture_output=True, text=True, timeout=30)
        assert (r.returncode, r.stderr) == (0, "")
        return r.stdout.splitlines()

    return run


def test_known_cells_are_not_answered_twice(netmon):
    # The modem reported a cell to an earlier request; the next one gets the fresh value, once
    assert netmon("cell=117,14", "request", "wait=20", "cell=115,13", "wait=20", "cell=116,14",
                  "wait=20") == ["reply Strength=14 RSRP=26 RSRQ=14"]


def test_an_unchanged_cell_is_answered_before_the_caller_gives_up(netmon):
    # desk-network.py waits 2 seconds
    start = time.monotonic()
    assert netmon("cell=117,14", "request", "wait=1900") == ["reply Strength=14 RSRP=24 RSRQ=12"]
    assert time.monotonic() - start < 4


def test_requests_one_after_the_other(netmon):
    assert netmon("request", "cell=100,10", "request", "cell=101,10", "request", "request",
                  "cell=102,10", "wait=20") == [
        "reply Strength=14 RSRP=41 RSRQ=20", "reply Strength=14 RSRP=40 RSRQ=20", "busy",
        "reply Strength=14 RSRP=39 RSRQ=20"]


def test_the_modem_goes_away_during_a_request(netmon):
    assert netmon("cell=100,10", "request", "modem-gone", "cell=101,10", "wait=1900") == [
        "gone, disabled"]


@pytest.mark.parametrize("cell, values", [
    ("140,20", " RSRP=1 RSRQ=0"),       # the weakest Android reports
    ("44,3", " RSRP=97 RSRQ=34"),       # the strongest
    ("80,34", " RSRP=61 RSRQ=0"),       # RSRQ below the index's range
    ("80,-3", " RSRP=61 RSRQ=34"),      # and above it
    ("2147483647,2147483647", ""),      # not measured
    ("0,10", " RSRQ=20"),               # no power at all: not a measurement
])
def test_the_index_of_3gpp_ts_27_007(netmon, cell, values):
    assert netmon("request", f"cell={cell}") == [f"reply Strength=14{values}"]
