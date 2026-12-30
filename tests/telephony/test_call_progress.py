# What the caller hears before the other side answers: the ringback tone when the network sends
# none (ext-mtk 0004, ofono-sailfish 0007) and why a Qualcomm IMS call ended (ext-qti 0002 with
# ofono-binder-plugin 0009). The functions the patches add are cut out of the prepared sources and
# run in c/call_progress_harness.c; audio-hal-bridge's side is in daemons-hw/test_dhw_audio_call_end.py.

import re
import subprocess
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

HARNESS = Path(__file__).parent / "c/call_progress_harness.c"

ALERT, CONNECTED, ACTIVE, DISCONNECTED = 2, 6, 132, 133


def function(source, name):
    """The definition of a function, from its return type to its closing brace."""
    m = re.search(rf"^(?:[\w* ]+\n)*(?:[\w* ]+ )?\*?{name}\([^;{{]*\)\n\{{\n.*?^\}}\n", source, re.M | re.S)
    assert m, f"{name} is not where the test looks"
    return m.group(0)


def enum(source, member):
    """The enum with this member."""
    return next(e for e in re.findall(r"^typedef enum[^{;]*\{.*?^\} ?\w+;\n", source, re.M | re.S)
                if re.search(rf"\b{member}\b", e))


@pytest.fixture(scope="module")
def trees(tmp_path_factory):
    found = {}
    for package in ("ofono-sailfish", "ofono-binder-plugin", "ofono-binder-plugin-ext-mtk",
                    "ofono-binder-plugin-ext-qti"):
        work = tmp_path_factory.mktemp(package)
        try:
            r = run_prepare(package, work)
        except Unavailable as e:
            pytest.skip(str(e))
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        found[package] = work / "src"

    def read(package, name):
        return next(found[package].rglob(name)).read_text()
    return read


@pytest.fixture(scope="module")
def progress(trees, tmp_path_factory):
    d = tmp_path_factory.mktemp("call-progress")
    qti = "ofono-binder-plugin-ext-qti"
    (d / "progress.inc").write_text("\n".join([
        enum(trees("ofono-binder-plugin", "binder_ext_call.h"), "BINDER_EXT_CALL_DISCONNECT_BUSY"),
        enum(trees(qti, "qti_radio_ext_types.h"), "QTI_RADIO_CALL_FAIL_CAUSE_SIP_BUSY"),
        function(trees("ofono-binder-plugin-ext-mtk", "mtk_ims_call.c"), "mtk_ims_call_update_ringback"),
        function(trees(qti, "qti_radio_ext_aidl.c"), "qti_radio_ext_aidl_read_fail_cause"),
        function(trees(qti, "qti_ims_call.c"), "qti_ims_call_disconnect_reason"),
        function(trees("ofono-sailfish", "voicecall.c"), "ofono_voicecall_ringback_tone_notify"),
    ]))
    program = compile_c(d / "progress", [HARNESS], flags=[f"-I{d}"], pkgs=["glib-2.0"])

    def run(*steps):
        r = subprocess.run([program, *steps], capture_output=True, text=True, timeout=30)
        assert (r.returncode, r.stderr) == (0, "")
        return r.stdout.splitlines()
    return run


@pytest.mark.parametrize("steps, tones", [
    ([(1, 130, 1), (1, ALERT, 0), (1, ACTIVE, 1)], ["on", "off"]),
    ([(1, ALERT, 0), (1, DISCONNECTED, 0)], ["on", "off"]),
    ([(1, ALERT, 1), (1, CONNECTED, 1)], []),                    # the network's own tone
    ([(1, ALERT, 0), (1, ALERT, 0), (1, ALERT, 1)], ["on", "off"]),  # it comes later
    ([(2, ALERT, 0), (1, 131, 0), (1, DISCONNECTED, 0)], ["on"]),    # the call beside it
    ([(1, 0, 0), (1, ACTIVE, 0), (1, DISCONNECTED, 0)], []),     # an incoming call
])
def test_mediatek_asks_for_the_tone(progress, steps, tones):
    assert progress(*(f"mtk,{c},{m},{t}" for c, m, t in steps)) == [f"tone {t}" for t in tones]


def test_mediatek_takes_it_from_the_third_string(trees):
    for name in ("mtk_radio_ext_aidl.c", "mtk_radio_ext_hidl.c"):
        assert re.search(r"emit_call_info\(self, atoi\(data\[0\]\), atoi\(data\[1\]\),\s+"
                         r"atoi\(data\[2\]\) != 0, atoi\(data\[5\]\), data\[6\]\);",
                         trees("ofono-binder-plugin-ext-mtk", name))


@pytest.mark.parametrize("size, cause, expected", [
    (12, 3, "cause 3 busy"), (12, 522, "cause 522 busy"), (12, 534, "cause 534 busy"),
    (12, 2, "cause 2 unknown"), (4, 522, "cause 522 busy"),
    (0, 522, "cause 0 unknown"), (3, 522, "cause 0 unknown"),  # none, or cut off
])
def test_qualcomm_tells_busy(progress, size, cause, expected):
    assert progress(f"qti,{size},{cause}") == [expected]


def test_ofono_tells_everyone(progress):
    signal = "/ril_0 org.ofono.VoiceCallManager.RingbackTone b"
    assert progress("ofono,1,0", "ofono,0,1") == [f"{signal} 1", f"{signal} 0", "agent 0"]
