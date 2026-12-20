# pocketarch-gnome-calls 0008: a call screen that says which network carries the call. Under the
# encryption indicator it reads VoWiFi, VoNR, VoLTE or GSM, from the Access property of
# org.plinius.WifiCalling1 (wifi-calling-bridge); without that service the line stays hidden, so
# SIP calls and other systems look as they did.
#
# The line lives in libcall-ui, the subproject Calls builds. Checked are the place of the label in
# the prepared tree's .ui, and the behaviour of update_network() itself: the function is taken out
# of the patched source and compiled against a cut-down display, with the proxy and the two GTK
# calls faked, so what runs here is the code as shipped.

import re
import subprocess
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

CALLS = PKG / "pocketarch-gnome-calls"
PATCH = next(CALLS.glob("0008-call-display-*.patch"))
BRIDGE = PKG / "wifi-calling-bridge" / "wifi-calling-bridge.c"

HARNESS = r"""
#include <gio/gio.h>
#include <stdio.h>
#include <string.h>

/* The call display, cut down to what the line needs */
typedef struct {
	GDBusProxy *voice;
	void *network;
} CuiCallDisplay;

/* What the Wi-Fi calling service reports: "-" nothing, "number" a value of the wrong type */
static const char *fake_access;
static GVariant *fake_cached(GDBusProxy *proxy, const char *name)
{
	printf("asked=%s\n", name);
	if (!strcmp(fake_access, "-"))
		return NULL;
	if (!strcmp(fake_access, "number"))
		return g_variant_ref_sink(g_variant_new_int32(5));
	return g_variant_ref_sink(g_variant_new_string(fake_access));
}
#define g_dbus_proxy_get_cached_property fake_cached
#define gtk_label_set_label(label, text) printf("label=%s\n", (text))
#define gtk_widget_set_visible(widget, on) printf("visible=%d\n", (on))
#define GTK_WIDGET(x) (x)

/* ---- the function as the patched source has it ---- */
@UPDATE_NETWORK@
/* ---- */

int main(int argc, char **argv)
{
	CuiCallDisplay display = { NULL, NULL };

	fake_access = argv[1];
	/* The proxy is never dereferenced: the cached property is scripted above */
	if (strcmp(argv[1], "no-service"))
		display.voice = (GDBusProxy *) &display;
	update_network(&display);
	return 0;
}
"""


def function(text, signature):
    """One function of a C file, from its return type to the brace that closes it. The signature
    ends with the opening brace, so a forward declaration of the same function is not it."""
    start = text.index(signature)
    depth = 0
    for i in range(text.index("{", start), len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if not depth:
                return text[start:i + 1]
    raise AssertionError(f"{signature} does not end")


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("calls-network-label")
    try:
        r = run_prepare("pocketarch-gnome-calls", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "libcall-ui" / "src"


@pytest.fixture(scope="module")
def harness(prepared, tmp_path_factory):
    d = tmp_path_factory.mktemp("network-label-harness")
    source = (prepared / "cui-call-display.c").read_text()
    body = function(source, "static void\nupdate_network (CuiCallDisplay *self)\n{")
    assert "VoWiFi" in body, "the wrong function was taken out"
    (d / "harness.c").write_text(HARNESS.replace("@UPDATE_NETWORK@", body))
    return compile_c(d / "network-label", [d / "harness.c"], pkgs=("gio-2.0",))


def shown(harness, access):
    """What the line says for that value of Access, and whether it is there at all"""
    r = subprocess.run([str(harness), access], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    out = dict(line.split("=", 1) for line in r.stdout.splitlines())
    return out.get("label"), out["visible"] == "1"


def test_the_pkgbuild_patches_the_subproject(prepared):
    """libcall-ui, not Calls: the call display and the encryption line are its own."""
    pkgbuild = (CALLS / "PKGBUILD").read_text()
    assert f'patch -d libcall-ui -Np1 -i "$srcdir/{PATCH.name}"' in pkgbuild
    assert PATCH.name in pkgbuild.split("sha256sums")[0], "the patch is a source of the package"


def test_the_line_sits_under_the_encryption_indicator(prepared):
    ui = ET.parse(prepared / "cui-call-display.ui").getroot()
    status = [o for o in ui.iter("object") if o.get("id") == "call_status"]
    assert len(status) == 1, "the box that holds the status of a call"
    children = [c.find("object").get("id") for c in status[0].findall("child")]
    # 0009 puts the line on end-to-end encryption below it (test_calls_encrypt.py)
    assert children[:3] == ["status", "encryption_indicator", "network"]


def test_the_line_is_a_quiet_one_and_starts_hidden(prepared):
    ui = ET.parse(prepared / "cui-call-display.ui").getroot()
    label = [o for o in ui.iter("object") if o.get("id") == "network"][0]
    assert label.get("class") == "GtkLabel"
    visible = [p.text for p in label.findall("property") if p.get("name") == "visible"]
    assert visible == ["False"], "nothing is shown until a network is known"
    classes = [c.get("name") for c in label.find("style").findall("class")]
    assert classes == ["dim-label", "caption"], "smaller and dimmer than the call's state"


@pytest.mark.parametrize("access,expected", [
    ("wifi", "VoWiFi"),
    ("nr", "VoNR"),
    ("lte", "VoLTE"),
    ("gsm", "GSM"),
])
def test_it_names_the_network(harness, access, expected):
    assert shown(harness, access) == (expected, True)


@pytest.mark.parametrize("access", ["", "umts", "number", "-", "no-service"])
def test_a_network_it_cannot_name_leaves_the_line_away(harness, access):
    """A SIP call, an unknown technology, or no Wi-Fi calling service at all."""
    assert shown(harness, access) == ("", False)


def test_the_names_are_the_ones_the_service_publishes(harness):
    """The call screen and wifi-calling-bridge have to agree on the values of Access."""
    daemon = BRIDGE.read_text()
    contract = next(line for line in daemon.splitlines() if "no network carries calls" in line)
    documented = re.findall(r'"(\w+)"', contract)
    assert documented == ["wifi", "nr", "lte", "gsm"], "what the interface promises"
    names = (function(daemon, "static const char *cellular_access(void)\n{")
             + function(daemon, "static void voice_update(void)\n{"))
    for value in documented:
        assert f'"{value}"' in names, f"the service never reports {value}"
        assert shown(harness, value)[1], f"the call screen does not know {value}"


def test_the_names_need_no_translation(prepared):
    """VoWiFi, VoNR, VoLTE and GSM are the same in every language, so none is marked for it."""
    source = (prepared / "cui-call-display.c").read_text()
    body = function(source, "static void\nupdate_network (CuiCallDisplay *self)\n{")
    assert "_(" not in body
    ui = ET.parse(prepared / "cui-call-display.ui").getroot()
    label = [o for o in ui.iter("object") if o.get("id") == "network"][0]
    marked = [p.get("name") for p in label.iter() if p.get("translatable")]
    assert marked == [], "the label carries no text that a translator would see"
