# AppArmor and code without a path (doc/confinement.md#labels), patch 0005 of both kernels: a library
# in a memfd may be mapped as code only where the profile allows it, so that
# LD_PRELOAD=/proc/self/fd/N does not run code of others under a label services trust. The code under
# test is the kernel's own, cut out of the patched source as in test_release_kernel_modem_access.py.

import errno
import re
import subprocess
from pathlib import Path

import pytest

from conftest import PKG, compile_c
from test_release_kernel_modem_access import definition, tree  # noqa: F401 (fixture)

pytestmark = pytest.mark.slow

HARNESS = Path(__file__).parent / "c" / "kernel_apparmor_memfd_harness.c"
FILE = "security/apparmor/file.c"
NAME = "/memfd:"
DENIED = str(-errno.EACCES)


@pytest.fixture(scope="module")
def run(tree, tmp_path_factory):  # noqa: F811
    source = (tree / FILE).read_text()
    work = tmp_path_factory.mktemp("harness")
    (work / "extracted.h").write_text("\n".join([
        *re.findall(r"^#define AA_NO_PATH_NAME .*$", source, re.M),
        definition(source, "__aa_path_perm"),
        definition(source, "__file_no_path_perm"),
        definition(source, "aa_file_perm")]))
    program = compile_c(work / "harness", [HARNESS], flags=["-I", str(work)])

    def call(*args):
        r = subprocess.run([str(program), *args], capture_output=True, text=True, timeout=10)
        assert r.returncode == 0, r.stderr
        result, asked = r.stdout.strip().split(" ", 1)
        return result, asked
    return call


@pytest.mark.parametrize("request_", ["m", "rm", "rwm"])
def test_code_in_a_memfd_needs_the_profiles_leave(run, request_):
    assert run("enforce", "nopath", "own", request_) == (DENIED, NAME)
    assert run("enforce", "nopath", "own", request_, "/usr/lib/libc.so") == (DENIED, NAME)
    assert run("enforce", "nopath", "own", request_, NAME) == ("0", NAME)


def test_data_in_a_memfd_is_nobodys_business(run):
    # Shared memory with the compositor, PipeWire's buffers
    for request in ("r", "w", "rw"):
        assert run("enforce", "nopath", "own", request) == ("0", "-")


def test_complain_mode_and_unconfined_programs_go_on(run):
    assert run("complain", "nopath", "own", "rm") == ("0", NAME)
    assert run("unconfined", "nopath", "own", "rm") == ("0", "-")


def test_what_else_has_no_path_is_as_before(run):
    assert run("enforce", "path", "own", "rm") == ("0", "its path")
    assert run("enforce", "socket", "own", "rm") == ("0", "its socket")
    assert run("enforce", "device", "own", "rm") == ("0", "-")
    # Opened by an unconfined program and handed over: the program maps it because it wants to. The
    # loader opens /proc/self/fd/N anew, as the program's own
    assert run("enforce", "nopath", "unconfined", "rm") == ("0", "-")


def test_the_labels_name_the_kernels_name(tree):  # noqa: F811
    name = re.search(r'^#define AA_NO_PATH_NAME "(\S+)"$', (tree / FILE).read_text(), re.M).group(1)
    assert name == NAME
    denying = [f.name for f in (PKG / "pocketarch-apparmor").glob("plinius.*")
               if f"\n  deny {name}{{,**}} m,\n" in f.read_text()]
    assert len(denying) == 13
    # Android's runtime maps its compiled code from a memfd: its profile allows every file
    assert "\n  file,\n" in (PKG / "pocketarch-waydroid" / "plinius.waydroid").read_text()
