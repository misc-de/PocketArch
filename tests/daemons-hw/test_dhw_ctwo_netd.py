# ctwo-netd (ctwo-device): netd's interface for vendor daemons, which Qualcomm's nicmd waits for
# before it brings up the modem's data interfaces. libgbinder is the scripted fakes/gbinder.h:
# nicmd's calls are scripted values with the caller's uid, what ctwo-netd replies shows in the log.
# main() runs for real until SIGTERM, with the service manager's presence scripted.

import functools
import os

import pytest

from dhw_harness import PKG, build_harness, run, sandboxed_source

SRC = PKG / "ctwo-device" / "ctwo-netd.c"

HARNESS = r"""
#define _GNU_SOURCE
#include <glib.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <gbinder.h>

static GBinderServiceManager *my_sm_new(const char *dev)
{
	if (getenv("FAKE_NO_BINDER"))
		return NULL;
	return gbinder_servicemanager_new(dev);
}
#define gbinder_servicemanager_new my_sm_new
static GBinderServiceManagerFunc presence_fn;
static gulong my_presence(GBinderServiceManager *sm, GBinderServiceManagerFunc fn, void *user)
{
	presence_fn = fn;
	return 1;
}
#define gbinder_servicemanager_add_presence_handler my_presence
static GBinderLocalObject *my_local(GBinderServiceManager *sm, const char *iface, GBinderLocalTransactFunc fn,
				    void *user)
{
	fake_gb_logf("local-object %s\n", iface);
	return gbinder_servicemanager_new_local_object(sm, iface, fn, user);
}
#define gbinder_servicemanager_new_local_object my_local
static void my_stability(GBinderLocalObject *o, int stability)
{
	fake_gb_logf("stability %d\n", stability);
}
#define gbinder_local_object_set_stability my_stability

/* awake|<s> and asleep|<s> move the clocks */
#include <time.h>
static long clock_awake = 1000, clock_all = 5000;
static int my_clock(clockid_t id, struct timespec *t)
{
	*t = (struct timespec){id == CLOCK_BOOTTIME ? clock_all : clock_awake, 0};
	return 0;
}
#define clock_gettime my_clock

#define main real_main
#include "ctwo-netd.c"
#undef main

/* i<n> int32, l<n> int64, s<text> string16, n null string16 */
static FakeGbValue vals[16];
static int parse(FakeGbValue *v, const char *spec)
{
	g_auto(GStrv) t = g_strsplit(spec ? spec : "", ",", -1);
	int n = 0;
	for (int i = 0; t[i] && *t[i] && n < 16; i++) {
		v[n] = (FakeGbValue){t[i][0]};
		if (t[i][0] == 's')
			v[n].s = g_strdup(t[i] + 1);
		else
			v[n].i = g_ascii_strtoll(t[i] + 1, NULL, 0);
		n++;
	}
	return n;
}

static void flush_log(void)
{
	printf("gb=%s\n", fake_gb_log ? g_strdelimit(fake_gb_log->str, "\n", ';') : "");
	if (fake_gb_log)
		g_string_truncate(fake_gb_log, 0);
}

/* The commands, one per argument: call|code|uid|values, presence|0 or 1, added|status (the service
 * manager's answer to the registration); then SIGTERM, unless ctwo-netd is ending already */
static char **script;
static gboolean run_script(gpointer data)
{
	flush_log();
	for (char **arg = script; *arg; arg++) {
		g_auto(GStrv) a = g_strsplit(*arg, "|", -1);
		if (!strcmp(a[0], "call")) {
			int status = 99;
			fake_gb_sender_euid = atoi(a[2]);
			fake_gb_request_vals = vals;
			fake_gb_request_n = parse(vals, a[3]);
			GBinderLocalReply *reply = on_netd(netd, NULL, strtoul(a[1], NULL, 0), 0, &status, NULL);
			printf("call %s status=%d reply=%s\n", a[1], status, reply ? "yes" : "null");
		} else if (!strcmp(a[0], "presence")) {
			fake_gb_sm_present = atoi(a[1]);
			presence_fn(sm, NULL);
			printf("presence %s\n", a[1]);
		} else if (!strcmp(a[0], "awake")) {
			clock_awake += atoi(a[1]);
			clock_all += atoi(a[1]);
		} else if (!strcmp(a[0], "asleep")) {
			clock_all += atoi(a[1]);
		} else if (!strcmp(a[0], "added")) {
			on_added(sm, atoi(a[1]), NULL);
		}
		flush_log();
	}
	if (!exit_status)
		raise(SIGTERM);
	return G_SOURCE_REMOVE;
}

int main(int argc, char **argv)
{
	script = argv + 1;
	fake_gb_sm_present = !getenv("FAKE_SM_ABSENT");
	g_idle_add(run_script, NULL);
	int rc = real_main();
	printf("rc=%d\n", rc);
	flush_log();
	return 0;
}
"""

VERSION, HASH = 0x00ffffff, 0x00fffffe
ADD_IF, ADD_ROUTE, CREATE, DESTROY, REMOVE_IF, REMOVE_ROUTE, SET_FWD, SET_IPFWD = range(1, 9)
RADIO, SYSTEM, ROOT, APP = 1001, 1000, 0, 10057
EX_SECURITY, EX_SERVICE_SPECIFIC = -1, -8
ENONET, EBUSY, EBADMSG = 64, 16, 74
# What Android's libandroid_net asks of a handle: with any other lower half it answers EINVAL
MAGIC = 0xcafed00d


def handle(net):
    return (net << 32) | MAGIC


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("ctwo-netd")
    sandboxed_source(SRC, d, [('"/run/ctwo-netd/ims-hangs"', 'getenv("HANG_FILE")')], allow=("/dev/binder",))
    return build_harness(d, "ctwo_netd", HARNESS)


@pytest.fixture
def netd(built):
    return functools.partial(run, built)


@pytest.fixture
def hung(netd, tmp_path):
    """Runs the script; whether a hang was noted, and what was said."""
    def go(*script, file=tmp_path / "ims-hangs"):
        file.unlink(missing_ok=True) if file.parent.is_dir() else None
        r = netd(f"call|{CREATE}|{RADIO}|", *script, env={**os.environ, "HANG_FILE": str(file)})
        return file.exists(), r.stderr
    return go


def ims_round(*between, name="r_rmnet_data1"):
    """IMS over the Wi-Fi brought up and removed again, with what happens in between."""
    return [f"call|{ADD_IF}|{RADIO}|l{handle(1)},s{name}", *between, f"call|{REMOVE_IF}|{RADIO}|l{handle(1)},s{name}",
            "awake|6"]


def calls(out):
    """Per call: its line and the log of the reply after it."""
    lines = out.splitlines()
    return [(line, lines[i + 1][3:]) for i, line in enumerate(lines)
            if line.startswith("call ") and lines[i + 1].startswith("gb=")]


def created(net):
    # no exception, then OemNetwork: there, its size, networkHandle, packetMark
    return f"i32 0;i32 1;i32 16;i64 {handle(net)};i32 {net | 0x30000};"


def test_registered_with_vendor_stability_and_ends_on_sigterm(netd):
    r = netd()
    lines = r.stdout.splitlines()
    assert lines[0] == ("gb=servicemanager /dev/binder;local-object android.system.net.netd.INetd;"
                        "stability 3;add-service android.system.net.netd.INetd/default;")
    assert lines[-2:] == ["rc=0", "gb="]
    assert "ctwo-netd: android.system.net.netd.INetd/default registered" in r.stderr


def test_version_and_hash_of_the_vendors_interface(netd):
    c = calls(netd(f"call|{VERSION}|{RADIO}|", f"call|{HASH}|{RADIO}|").stdout)
    assert c == [(f"call {VERSION} status=0 reply=yes", "i32 0;i32 1;"),
                 (f"call {HASH} status=0 reply=yes", "i32 0;s16 df6b978ed394ebbb7970a8d4110e4b29c9b8736b;")]


def test_oem_networks_take_netds_lowest_free_id(netd):
    r = netd(*[f"call|{CREATE}|{RADIO}|"] * 3, f"call|{DESTROY}|{RADIO}|l{handle(2)}",
             f"call|{CREATE}|{RADIO}|", f"call|{CREATE}|{RADIO}|")
    replies = [log for _, log in calls(r.stdout)]
    assert replies == [created(1), created(2), created(3), "i32 0;", created(2), created(4)]
    assert "ctwo-netd: OEM network 2 destroyed" in r.stderr


def test_no_more_than_netds_fifty_oem_networks(netd):
    r = netd(*[f"call|{CREATE}|{RADIO}|"] * 51)
    replies = [log for _, log in calls(r.stdout)]
    assert replies[49] == created(50)
    assert replies[50] == f"i32 {EX_SERVICE_SPECIFIC};s16 No free OEM network;i32 0;i32 {EBUSY};"


def test_interfaces_and_routes_of_a_network_succeed(netd):
    r = netd(f"call|{CREATE}|{RADIO}|", f"call|{ADD_IF}|{RADIO}|l{handle(1)},srmnet_data1",
             f"call|{ADD_ROUTE}|{RADIO}|l{handle(1)},srmnet_data1,s192.0.2.0/24,s",
             f"call|{REMOVE_ROUTE}|{RADIO}|l{handle(1)},srmnet_data1,s192.0.2.0/24,s",
             f"call|{REMOVE_IF}|{RADIO}|l{handle(1)},srmnet_data1",
             f"call|{ADD_IF}|{RADIO}|l{handle(1)},n")
    assert [c for c in calls(r.stdout)][1:] == [
        (f"call {code} status=0 reply=yes", "i32 0;") for code in (ADD_IF, ADD_ROUTE, REMOVE_ROUTE, REMOVE_IF, ADD_IF)]
    assert "ctwo-netd: rmnet_data1 added to OEM network 1" in r.stderr
    assert "ctwo-netd: rmnet_data1 removed from OEM network 1" in r.stderr
    assert "ctwo-netd: (none) added to OEM network 1" in r.stderr
    # routes are NetworkManager's: their addresses are not logged
    assert "192.0.2" not in r.stderr


@pytest.mark.parametrize("code", [DESTROY, ADD_IF, REMOVE_IF, ADD_ROUTE, REMOVE_ROUTE])
@pytest.mark.parametrize("value", [handle(2),           # not created
                                   handle(0), handle(51),  # outside netd's OEM IDs
                                   (1 << 32) | 0xfacade,  # not netd's magic
                                   "none"])             # no handle at all
def test_an_unknown_network_is_netds_enonet(netd, code, value):
    spec = "" if value == "none" else f"l{value},srmnet_data1"
    c = calls(netd(f"call|{CREATE}|{RADIO}|", f"call|{code}|{RADIO}|{spec}").stdout)
    assert c[1] == (f"call {code} status=0 reply=yes",
                    f"i32 {EX_SERVICE_SPECIFIC};s16 No such OEM network;i32 0;i32 {ENONET};")


def test_a_destroyed_network_is_unknown(netd):
    c = calls(netd(f"call|{CREATE}|{RADIO}|", f"call|{DESTROY}|{RADIO}|l{handle(1)}",
                   f"call|{ADD_IF}|{RADIO}|l{handle(1)},srmnet_data1").stdout)
    assert c[2][1] == f"i32 {EX_SERVICE_SPECIFIC};s16 No such OEM network;i32 0;i32 {ENONET};"


@pytest.mark.parametrize("code,spec", [(SET_FWD, "srmnet_data1,swlan0,i1"), (SET_IPFWD, "i1")])
def test_forwarding_left_to_the_linux_side(netd, code, spec):
    assert calls(netd(f"call|{code}|{SYSTEM}|{spec}").stdout) == [(f"call {code} status=0 reply=yes", "i32 0;")]


@pytest.mark.parametrize("uid", [RADIO, SYSTEM, ROOT])
def test_root_system_and_radio_may_call(netd, uid):
    assert calls(netd(f"call|{CREATE}|{uid}|").stdout)[0][1] == created(1)


@pytest.mark.parametrize("uid", [APP, 1002, 2000])
def test_other_callers_refused(netd, uid):
    r = netd(f"call|{CREATE}|{uid}|", f"call|{CREATE}|{RADIO}|")
    c = calls(r.stdout)
    assert c[0] == (f"call {CREATE} status=0 reply=yes", f"i32 {EX_SECURITY};s16 Caller not allowed;i32 0;")
    # nothing was taken for the refused caller
    assert c[1][1] == created(1)
    assert f"ctwo-netd: call {CREATE} from uid {uid} refused" in r.stderr


@pytest.mark.parametrize("code", [0, 9, 0x5F4E5446, 0x00fffffd])
def test_unknown_transactions(netd, code):
    r = netd(f"call|{code}|{APP}|")
    assert calls(r.stdout) == [(f"call {code} status={-EBADMSG} reply=null", "")]
    assert f"ctwo-netd: unknown call {code}" in r.stderr


def test_registered_again_when_the_service_manager_comes_back(netd):
    r = netd(f"call|{CREATE}|{RADIO}|", "presence|0", "presence|1", f"call|{CREATE}|{RADIO}|")
    out = r.stdout.splitlines()
    assert out[out.index("presence 0") + 1] == "gb="
    assert out[out.index("presence 1") + 1] == "gb=add-service android.system.net.netd.INetd/default;"
    # nicmd's networks went with the old container: the IDs start again
    assert [log for _, log in calls(r.stdout)] == [created(1), created(1)]
    assert "ctwo-netd: servicemanager ended" in r.stderr


def test_registered_once_the_service_manager_is_there(netd):
    r = netd("presence|1", env={**os.environ, "FAKE_SM_ABSENT": "1"})
    out = r.stdout.splitlines()
    assert "add-service" not in out[0]
    assert out[out.index("presence 1") + 1] == "gb=add-service android.system.net.netd.INetd/default;"


def test_refused_registration_ends_with_an_error(netd):
    r = netd("added|-1")
    assert r.stdout.splitlines()[-2:] == ["rc=1", "gb="]
    assert "ctwo-netd: android.system.net.netd.INetd/default not registered: -1" in r.stderr


def test_without_the_binder_device_it_ends(netd):
    r = netd(env={**os.environ, "FAKE_NO_BINDER": "1"})
    assert r.stdout.splitlines() == ["rc=1", "gb="]
    assert "ctwo-netd: no /dev/binder" in r.stderr


# --- nicmd hangs: imsd gives IMS over the Wi-Fi up after 120 seconds, over and over -----------------------------
GIVEN_UP = ims_round("awake|120")


def test_two_rounds_given_up_in_a_row_are_a_hang(hung):
    assert hung(*GIVEN_UP)[0] is False  # one is normal after boot
    noted, err = hung(*GIVEN_UP, *GIVEN_UP)
    assert noted and err.count("IMS over the Wi-Fi given up 2 times in a row") == 1
    # The count starts anew: after a restart of nicmd that did not help it takes two more
    assert hung(*GIVEN_UP * 3)[1].count("in a row") == 1
    assert hung(*GIVEN_UP * 4)[1].count("in a row") == 2


@pytest.mark.parametrize("seconds,noted", [(109, False), (110, True), (135, True), (136, False), (3, False)])
def test_only_imsds_time_counts(hung, seconds, noted):
    assert hung(*ims_round(f"awake|{seconds}") * 2)[0] is noted


def test_a_connection_that_stood_ends_the_row(hung):
    assert hung(*GIVEN_UP, *ims_round("awake|433"), *GIVEN_UP)[0] is False


def test_the_time_asleep_may_count_or_not(hung):
    assert hung(*ims_round("awake|120", "asleep|600") * 2)[0]
    assert hung(*ims_round("awake|40", "asleep|80") * 2)[0]
    assert not hung(*ims_round("awake|40", "asleep|600") * 2)[0]


def test_other_interfaces_do_not_count(hung):
    assert not hung(*ims_round("awake|120", name="rmnet_data2") * 3)[0]
    # The interface removed is not the one added last, or none was added
    remove = f"call|{REMOVE_IF}|{RADIO}|l{handle(1)},s"
    assert not hung(*[f"call|{ADD_IF}|{RADIO}|l{handle(1)},sr_rmnet_data1", "awake|120", remove + "r_rmnet_data2"] * 3)[0]
    assert not hung(remove + "r_rmnet_data1", f"call|{REMOVE_IF}|{RADIO}|l{handle(1)},n")[0]


def test_a_new_container_starts_the_count_anew(hung):
    again = ["presence|0", "presence|1", f"call|{CREATE}|{RADIO}|"]
    assert not hung(*GIVEN_UP, *again, *GIVEN_UP)[0]


def test_a_hang_that_cannot_be_noted_is_said(hung, tmp_path):
    noted, err = hung(*GIVEN_UP * 2, file=tmp_path / "missing" / "ims-hangs")
    assert not noted and "ims-hangs: No such file or directory" in err
