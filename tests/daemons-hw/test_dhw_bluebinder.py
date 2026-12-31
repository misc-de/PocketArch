# bluebinder 0004: ISO data (LE Audio) through a HIDL HAL of version 1.1.
#
# The Bluetooth HAL of the Edge 50 Ultra is HIDL 1.1. bluebinder asked for 1.0 alone, which has no
# method for ISO data, and dropped what the kernel sent of a broadcast: the controller set it up and
# got no audio (doc/auracast.md). It also waited for the replies of the dropped packets, so it spun at
# full load and passed on nothing any more.
#
# bluebinder.c of the prepared tree (from the source cache) runs against a libgbinder of its own
# (fakes/bluebinder/gbinder.h) that logs the interface and number of every call. The numbers are
# those of Android's IBluetoothHci.hal and IBluetoothHciCallbacks.hal: a method that came with 1.1
# goes by the 1.1 name and counts on after those of 1.0, an inherited one stays with 1.0.

import pytest

from dhw_harness import FAKES, build_harness, run, sandboxed_source
from prepare_helper import SRCDEST, Unavailable, run_prepare

HIDL_10, HIDL_11 = ("android.hardware.bluetooth@1.0::IBluetoothHci", "android.hardware.bluetooth@1.1::IBluetoothHci")
AIDL = "android.hardware.bluetooth.IBluetoothHci"
# How each HAL registers itself; 1.1 is there under both names, as on the Edge 50 Ultra
HALS = {"hidl10": f"{HIDL_10}/default", "hidl11": f"{HIDL_10}/default {HIDL_11}/default", "aidl": f"{AIDL}/default"}

HARNESS = r"""
#define main bluebinder_main
#include "bluebinder.c"
#undef main

/* bluebinder starts, talks to the HAL and gives up at /dev/rfkill, which is not there */
static int start(void)
{
	char *argv[] = { "bluebinder", NULL };
	int r = bluebinder_main(1, argv);
	printf("clients left: %d\n", fake_clients);
	return r;
}

static void from_kernel(struct proxy *p, guint8 type)
{
	/* handle 4, two bytes: a command has opcode and length in their place */
	guint8 pkt[] = { type, 0x04, 0x00, 0x02, 0x00, 0xaa, 0xbb };
	host_write_packet(p, pkt, sizeof(pkt));
	printf("waiting for %d\n", p->binder_replies_pending);
	if (p->binder_replies_pending)
		fake_reply_fn(NULL, &fake_remote_reply, GBINDER_STATUS_OK, fake_reply_user);
	printf("waiting for %d\n", p->binder_replies_pending);
}

static void from_hal(struct proxy *p, int fd, const char *iface, guint code)
{
	static const guint8 data[] = { 0x04, 0x20, 0x02, 0x00, 0xcc, 0xdd };
	GBinderRemoteRequest req = { .iface = iface, .data = data, .len = sizeof(data) };
	guint8 got[64];
	int st = -7, i, n;
	GBinderLocalReply *r = bluebinder_callbacks_transact(&fake_object, &req, code, 0, &st, p);
	n = read(fd, got, sizeof(got));
	printf("%s %u: %s, status %d,", iface, code, r ? "answered" : "refused", st);
	for (i = 0; i < n; i++)
		printf(" %02x", got[i]);
	printf("\n");
}

int main(int argc, char **argv)
{
	const char *hal = argv[1];
	struct proxy p = { 0 };
	int fds[2];

	setvbuf(stdout, NULL, _IONBF, 0);
	fake_services = argv[2];
	p.protocol = !strcmp(hal, "aidl") ? &protocol_aidl : !strcmp(hal, "hidl11") ? &protocol_hidl_1_1 : &protocol_hidl;
	fake_callback = p.protocol->callback_iface;
	fake_callback_code = p.protocol->rx_init_complete;
	if (!strcmp(argv[3], "start"))
		return start();

	p.loop = g_main_loop_new(NULL, FALSE);
	p.sm = gbinder_servicemanager_new("/dev/hwbinder");
	p.remote = &fake_remote;
	open_clients(&p);
	if (!strcmp(argv[3], "died")) {
		binder_remote_died(NULL, &p);
		printf("clients left: %d\n", fake_clients);
	} else if (!strcmp(argv[3], "send")) {
		from_kernel(&p, strtol(argv[4], NULL, 0));
		from_kernel(&p, strtol(argv[4], NULL, 0));
	} else {
		if (pipe(fds) || fcntl(fds[0], F_SETFL, O_NONBLOCK))
			return 1;
		p.channel = g_io_channel_unix_new(fds[1]);
		g_io_channel_set_encoding(p.channel, NULL, NULL);
		g_io_channel_set_buffered(p.channel, FALSE);
		from_hal(&p, fds[0], argv[4], atoi(argv[5]));
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("bluebinder")
    try:
        r = run_prepare("bluebinder", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    (source,) = (work / "src").glob("bluebinder-*/bluebinder.c")
    out = work / "harness"
    out.mkdir()
    # "/dev/hwbinder" only names the fake's service manager
    sandboxed_source(source, out, [(f'"{p}', f'"{out}/not-there{p}') for p in ("/dev/rfkill", "/dev/vhci", "/sys/class")],
                     allow=("/dev/hwbinder",))
    return build_harness(out, "bluebinder", HARNESS, flags=[f"-I{FAKES / 'bluebinder'}", "-pthread"], fakes=False)


def play(harness, hal, *args):
    r = run(harness, hal, HALS[hal], *args)
    return r.stdout.splitlines(), r.stderr


# The callback interface, initialize and close of each HAL
@pytest.mark.parametrize("hal,looks,objects,initialize,close", [
    ("aidl", [f"get binder {AIDL}/default: yes"], [f"{AIDL}Callbacks"], (AIDL, 2), (AIDL, 1)),
    ("hidl11", [f"get binder {AIDL}/default: no", f"get hwbinder {HIDL_11}/default: yes"],
     [f"{HIDL_11}Callbacks", f"{HIDL_10}Callbacks"], (HIDL_11, 6), (HIDL_10, 5)),
    ("hidl10", [f"get binder {AIDL}/default: no", f"get hwbinder {HIDL_11}/default: no",
                f"get hwbinder {HIDL_10}/default: yes"], [f"{HIDL_10}Callbacks"], (HIDL_10, 1), (HIDL_10, 5)),
])
def test_starts_with_the_newest_interface_the_hal_has(harness, hal, looks, objects, initialize, close):
    out, err = play(harness, hal, "start")
    assert [l for l in out if not l.startswith("Connected")] == [
        *looks, "object " + " ".join(objects), "call %s %d object" % initialize, "call %s %d" % close,
        "clients left: 0"]
    assert "Bluetooth binder initialized successfully" in err


@pytest.mark.parametrize("hal,packet,iface,code,kind", [
    ("hidl11", 5, HIDL_11, 7, "h"),
    # What 1.0 had stays with 1.0: command, ACL, SCO
    ("hidl11", 1, HIDL_10, 2, "h"), ("hidl11", 2, HIDL_10, 3, "h"), ("hidl11", 3, HIDL_10, 4, "h"),
    ("hidl10", 1, HIDL_10, 2, "h"), ("hidl10", 2, HIDL_10, 3, "h"), ("hidl10", 3, HIDL_10, 4, "h"),
    ("aidl", 1, AIDL, 4, "a"), ("aidl", 2, AIDL, 3, "a"), ("aidl", 3, AIDL, 6, "a"), ("aidl", 5, AIDL, 5, "a"),
])
def test_packets_of_the_kernel_reach_the_hal(harness, hal, packet, iface, code, kind):
    out, _ = play(harness, hal, "send", packet)
    # Without the byte that tells the packet's type; the next one waits for the reply to this one
    assert out == [f"send {iface} {code} {kind}:04000200aabb", "waiting for 1", "waiting for 0"] * 2


def test_iso_data_without_a_method_for_it_is_dropped_and_not_waited_for(harness):
    out, err = play(harness, "hidl10", "send", 5)
    assert out == ["waiting for 0"] * 4
    assert err.splitlines() == ["The HAL takes no packets of type 0x05, dropping them"]


def test_an_unknown_packet_is_not_waited_for_either(harness):
    out, err = play(harness, "hidl11", "send", 9)
    assert out == ["waiting for 0"] * 4 and "incorrect packet type" in err


@pytest.mark.parametrize("hal,iface,code,packet", [
    ("hidl11", f"{HIDL_11}Callbacks", 5, "05"),
    ("hidl11", f"{HIDL_10}Callbacks", 2, "04"), ("hidl11", f"{HIDL_10}Callbacks", 3, "02"),
    ("hidl11", f"{HIDL_10}Callbacks", 4, "03"),
    ("hidl10", f"{HIDL_10}Callbacks", 3, "02"), ("aidl", f"{AIDL}Callbacks", 4, "05"),
])
def test_data_of_the_controller_reaches_the_kernel(harness, hal, iface, code, packet):
    out, _ = play(harness, hal, "receive", iface, code)
    assert out == [f"{iface} {code}: answered, status 0, {packet} 04 20 02 00 cc dd"]


def test_an_interface_the_hal_does_not_have_is_refused(harness):
    out, _ = play(harness, "hidl10", "receive", f"{HIDL_11}Callbacks", 5)
    assert out[0].startswith(f"{HIDL_11}Callbacks 5: refused, status ") and out[0].endswith(",")


@pytest.mark.parametrize("hal,clients,service", [("hidl11", 2, HIDL_11), ("hidl10", 1, HIDL_10), ("aidl", 1, AIDL)])
def test_a_hal_that_comes_back_gets_its_clients_again(harness, hal, clients, service):
    out, _ = play(harness, hal, "died")
    assert out[0] == f"get hwbinder {service}/default: yes" and out[-1] == f"clients left: {clients}"
