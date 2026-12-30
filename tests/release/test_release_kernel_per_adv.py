# A broadcast in an advertising set a program made (doc/auracast.md#kernel), patch 0008 of both
# kernels: Share Audio registers its announcement (name, Broadcast ID) with BlueZ, and the kernel
# sends the broadcast in that set. BlueZ's set is connectable while the phone can be paired, and a
# controller refuses periodic advertising on such a set, so the kernel sets it up again. The code
# under test is the kernel's own, cut out of the patched source as in
# test_release_kernel_modem_access.py, in front of a controller that keeps the Core spec's rules.

import re
import subprocess
from pathlib import Path

import pytest

from conftest import compile_c
from test_release_kernel_modem_access import definition, tree  # noqa: F401 (fixture)

pytestmark = pytest.mark.slow

HARNESS = Path(__file__).parent / "c" / "kernel_per_adv_harness.c"
SYNC, HCI_H = "net/bluetooth/hci_sync.c", "include/net/bluetooth/hci.h"
STRUCTS = ("hci_cp_le_set_ext_adv_params", "hci_rp_le_set_ext_adv_params", "hci_cp_ext_adv_set",
           "hci_cp_le_set_ext_adv_data", "hci_cp_le_set_ext_adv_enable", "hci_cp_le_set_per_adv_params",
           "hci_cp_le_set_per_adv_data", "hci_cp_le_set_per_adv_enable")
FUNCTIONS = ("hci_disable_ext_adv_instance_sync", "hci_set_ext_adv_data_sync",
             "hci_setup_ext_adv_instance_sync", "hci_enable_ext_advertising_sync", "hci_start_ext_adv_sync",
             "hci_disable_per_advertising_sync", "hci_set_per_adv_params_sync", "hci_set_per_adv_data_sync",
             "hci_enable_per_advertising_sync", "hci_adv_bcast_annoucement", "hci_start_per_adv_sync")
# HCI commands: advertising parameters, data and enable (+ on, - off) of the set, periodic advertising
# parameters, data and enable
PARAMS, DATA, ON, OFF = "2036", "2037", "2039+", "2039-"
PERIODIC = ["203e", "203f", "2040+"]
ID, NAME = "06165218010203", "03305041"  # the program's Broadcast ID, the program's name
MADE_ID = "06165218ababab"  # the kernel's own


@pytest.fixture(scope="module")
def run(tree, tmp_path_factory):  # noqa: F811
    source = (tree / SYNC).read_text()
    header = (tree / HCI_H).read_text()
    work = tmp_path_factory.mktemp("harness")
    defines = re.findall(r"^#define (?:HCI_OP_LE_SET_(?:EXT|PER)_ADV_\w+|HCI_ADV_PHY_\w+|LE_LEGACY_\w+|"
                         r"LE_EXT_ADV_\w+|LE_SET_ADV_DATA_\w+|HCI_MAX_(?:EXT|PER)_AD_LENGTH)\s.*$", header, re.M)
    structs = [re.search(rf"^struct {s} \{{\n.*?^\}} __packed;\n", header, re.M | re.S).group(0) for s in STRUCTS]
    (work / "types.h").write_text("\n".join(defines + structs))
    (work / "extracted.h").write_text("\n".join(definition(source, f) for f in FUNCTIONS))
    program = compile_c(work / "harness", [HARNESS], flags=["-I", str(work)])

    def call(*args):
        r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=10)
        assert r.returncode == 0, r.stderr
        *starts, kernel, controller, data = r.stdout.splitlines()
        commands = [(s.split(" = ")[0].split()[1:], int(s.split(" = ")[1])) for s in starts]
        return commands, kernel.split()[1:], controller.split()[1:], data.partition(" ")[2]
    return call


def test_a_programs_connectable_set_becomes_a_broadcast(run):
    starts, kernel, controller, data = run("program", "1", "id")
    # Disabled, set up again as non-connectable, enabled, and only then made periodic
    assert starts == [([OFF, PARAMS, ON, *PERIODIC], 0)]
    assert kernel == ["set", "periodic"] and controller == ["0000", "enabled", "periodic"]
    # The program's Broadcast ID stays the only one
    assert data == ID


def test_a_programs_set_without_a_broadcast_id_gets_one(run):
    starts, _, controller, data = run("program", "1", "other")
    assert starts == [([OFF, PARAMS, ON, DATA, *PERIODIC], 0)]
    assert controller == ["0000", "enabled", "periodic"] and data == MADE_ID + NAME


def test_a_phone_that_cannot_be_paired_starts_the_same_way(run):
    assert run("program", "0", "id") == run("program", "1", "id")


def test_a_broadcast_without_a_programs_set_is_as_before(run):
    starts, kernel, controller, data = run("none", "1", "-")
    assert starts == [([PARAMS, ON, DATA, *PERIODIC], 0)]
    assert kernel == ["set", "periodic"] and controller == ["0000", "enabled", "periodic"]
    assert data == MADE_ID


def test_a_periodic_set_is_not_set_up_again(run):
    starts, _, controller, _ = run("periodic", "1", "id")
    assert starts == [(PERIODIC, 0)] and controller == ["0000", "enabled", "periodic"]


@pytest.mark.parametrize("refused", [PARAMS, "2039", "203e", "203f", "2040"])
def test_a_failed_start_leaves_the_set_for_the_next(run, refused):
    (_, err), = run("program", "1", "id", refused)[0]
    assert err == -5
    starts, kernel, _, data = run("program", "1", "id", refused)
    assert kernel == ["set"] and data == ID     # there, but not periodic
    starts, kernel, controller, data = run("program", "1", "id", refused, "again")
    # Set up again from the start, not only marked
    assert starts[0][1] == -5 and starts[1][1] == 0 and PARAMS in starts[1][0]
    assert kernel == ["set", "periodic"] and controller == ["0000", "enabled", "periodic"] and data == ID


def test_a_failed_start_takes_its_own_set_back(run):
    starts, kernel, _, _ = run("none", "1", "-", "203e")
    assert starts[0][1] == -5 and kernel == ["none"]
