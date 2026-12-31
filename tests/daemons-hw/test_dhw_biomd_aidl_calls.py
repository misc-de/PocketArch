# biomd 0013: the calls to the fingerprint HAL do not wait for it on the thread it reports to.
#
# The HAL's reports (ISessionCallback) are synchronous calls, answered on biomd's main thread. The
# Jiiov HAL of the Edge 50 Neo holds its lock while it reports: when biomd waited for its cancel()
# at that moment, both waited for each other for good. So every call to the session is asynchronous
# now, one after the other, as their order counts.
#
# src/fingerprint_binder_aidl.c of the prepared tree (from the source cache) runs against the fake
# libgbinder (fakes/gbinder.h); the harness answers each asynchronous call when the test says so.

import pytest

from dhw_harness import build_harness, run, sandboxed_source
from prepare_helper import SRCDEST, Unavailable, run_prepare

# ISession, in the order of the AIDL file
ENROLL, AUTHENTICATE, ENUMERATE, REMOVE = 3, 4, 6, 7
CLOSE = 11
DOWN, UP, UI_READY = 12, 13, 14
CANCEL = 1

HARNESS = r"""
#include <stdio.h>
#include "fingerprint_binder_aidl.c"

gboolean biom_shared_secret_negotiate(GBinderServiceManager *sm) { return FALSE; }

#define I(x) { 'i', (x), 0, NULL }
static const FakeGbValue ok_void[] = { I(0) };
static const FakeGbValue ok_object[] = { I(0), { 'o', 0, 0, NULL } };
static const FakeGbValue ok_no_object[] = { I(0) };
static const FakeGbValue refused[] = { I(-5) };

static BiomFingerprintAidl *aidl;

static void on_error(gpointer data, FingerprintError error, guint32 vendor) { fake_gb_logf("error %d\n", error); }
static void on_authenticated(gpointer data, guint32 finger, guint32 group) { fake_gb_logf("finger %u\n", finger); }

/* The HAL answers the call it was given; the next one goes out only then */
static void
answer(const FakeGbValue *vals, int n, int status)
{
	GBinderClientReplyFunc fn = fake_gb_reply_fn;

	if (!fn) {
		fake_gb_logf("nothing to answer\n");
		return;
	}
	fake_gb_reply_fn = NULL;
	fake_gb_reply_vals = vals;
	fake_gb_reply_n = n;
	fn(&fake_gb_instance, status == GBINDER_STATUS_OK ? &fake_gb_instance : NULL, status, fake_gb_reply_user);
}

int
main(int argc, char **argv)
{
	int i;

	aidl = g_new0(BiomFingerprintAidl, 1);
	aidl->sm = aidl->session_remote = aidl->fingerprint_remote = &fake_gb_instance;
	aidl->session_client = aidl->fingerprint_client = &fake_gb_instance;
	aidl->available = TRUE;
	aidl->sensor_radius = 101;
	aidl->callbacks.error = on_error;
	aidl->callbacks.authenticated = on_authenticated;
	g_queue_init(&aidl->calls);

	for (i = 1; i < argc; i++) {
		const char *s = argv[i];

		if (!strcmp(s, "ok"))
			answer(ok_void, 1, GBINDER_STATUS_OK);
		else if (!strcmp(s, "ok-empty"))
			answer(ok_void, 0, GBINDER_STATUS_OK);
		else if (!strcmp(s, "ok-signal"))
			answer(ok_object, 2, GBINDER_STATUS_OK);
		else if (!strcmp(s, "ok-no-signal"))
			answer(ok_no_object, 1, GBINDER_STATUS_OK);
		else if (!strcmp(s, "refused"))
			answer(refused, 1, GBINDER_STATUS_OK);
		else if (!strcmp(s, "gone"))
			answer(NULL, 0, GBINDER_STATUS_DEAD_OBJECT);
		else if (!strcmp(s, "dead"))
			fake_gb_dead = TRUE;
		else if (!strcmp(s, "transact-fails"))
			fake_gb_transact_fails = TRUE;
		else if (!strcmp(s, "unavailable"))
			aidl->available = FALSE;
		else if (!strcmp(s, "report"))
			/* onAuthenticationFailed, while a call may be waiting for its answer */
			fingerprint_aidl_handle_authentication_failed(aidl);
		else if (!strcmp(s, "cleanup"))
			fingerprint_aidl_cleanup(aidl);
		else
			fake_gb_logf("%s=%d\n", s,
				!strcmp(s, "enroll") ? fingerprint_aidl_perform_enrollment(aidl, NULL, 60) :
				!strcmp(s, "authenticate") ? fingerprint_aidl_perform_authentication(aidl) :
				!strcmp(s, "cancel") ? fingerprint_aidl_cancel_operation(aidl) :
				!strcmp(s, "enumerate") ? fingerprint_aidl_setup(aidl) :
				!strcmp(s, "remove") ? fingerprint_aidl_remove_fingerprint(aidl, 7) :
				!strcmp(s, "down") ? fingerprint_aidl_pointer_down(aidl, 600, 2392) :
				!strcmp(s, "up") ? fingerprint_aidl_pointer_up(aidl) :
				!strcmp(s, "ui-ready") ? fingerprint_aidl_ui_ready(aidl) : -1);
	}
	printf("%s", fake_gb_log ? fake_gb_log->str : "");
	return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("biomd")
    try:
        r = run_prepare("biomd", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    tree = work / "src" / "biomd"
    out = work / "harness"
    out.mkdir()
    for header in ("fingerprint_binder_aidl.h", "fingerprint_hidl_backend.h", "fingerprint_backend.h",
                   "shared_secret.h"):
        if (tree / "include" / header).is_file():
            sandboxed_source(tree / "include" / header, out, [])
    sandboxed_source(tree / "src" / "fingerprint_binder_aidl.c", out,
                     [('"/var/lib/biomd', f'"{out}/state')], allow=("/dev/binder",))
    return build_harness(out, "aidl_calls", HARNESS, flags=[f"-I{tree}/include"],
                         pkgs=("glib-2.0", "gio-2.0"))


def calls(harness, *steps):
    """What went to the HAL (its code), what biomd answered and reported, in order."""
    out = []
    for line in run(harness, *steps).stdout.splitlines():
        if line.startswith("tx-async "):
            _, code, _, flags = line.split()
            assert flags == "0"
            out.append(int(code))
        elif line.startswith("tx-oneway "):
            out.append(("one-way", int(line.split()[1])))
        elif line.startswith("tx "):
            raise AssertionError(f"waited for the HAL: {line}")
        elif "=" in line or line.startswith(("error", "finger", "nothing", "client-cancel")):
            out.append(line)
    return out


def test_a_report_is_answered_while_a_cancel_waits_for_the_hal(harness):
    # The deadlock: cancel() goes out, the HAL reports before it answers
    assert calls(harness, "authenticate", "ok-signal", "cancel", "report", "ok", "authenticate") == [
        AUTHENTICATE, "authenticate=1", CANCEL, "cancel=1", "finger 0", AUTHENTICATE, "authenticate=1"]


def test_calls_go_out_one_after_the_other_in_their_order(harness):
    assert calls(harness, "authenticate", "down", "ui-ready", "up", "ok-signal", "ok", "ok", "ok") == [
        AUTHENTICATE, "authenticate=1", "down=1", "ui-ready=1", "up=1", DOWN, UI_READY, UP]


def test_a_cancel_waits_for_the_operation_that_is_still_on_its_way(harness):
    assert calls(harness, "authenticate", "cancel", "authenticate", "ok-signal", "ok", "ok-signal",
                 "cancel") == [
        AUTHENTICATE, "authenticate=1", "cancel=1", "authenticate=1", CANCEL, AUTHENTICATE,
        CANCEL, "cancel=1"]


def test_a_cancel_of_an_operation_still_in_the_queue(harness):
    assert calls(harness, "enumerate", "authenticate", "cancel", "ok", "ok-signal", "ok") == [
        ENUMERATE, "enumerate=1", "authenticate=1", "cancel=1", AUTHENTICATE, CANCEL]


def test_nothing_to_cancel(harness):
    assert calls(harness, "cancel", "down", "cancel") == ["cancel=0", DOWN, "down=1", "cancel=0"]
    # Cancelled once is enough, and what comes after it still goes out
    assert calls(harness, "authenticate", "ok-signal", "cancel", "cancel", "up", "ok", "ok") == [
        AUTHENTICATE, "authenticate=1", CANCEL, "cancel=1", "cancel=1", "up=1", UP]
    # An operation without a cancellation signal
    assert calls(harness, "authenticate", "ok-no-signal", "cancel") == [
        AUTHENTICATE, "authenticate=1", "cancel=0"]


def test_the_empty_reply_of_a_oneway_cancel_is_no_failure(harness):
    r = run(harness, "authenticate", "ok-signal", "cancel", "ok-empty", "up", "ok")
    assert r.stderr == ""
    r = run(harness, "authenticate", "ok-signal", "cancel", "gone", "up", "ok")
    assert "ICancellationSignal::cancel: binder transaction failed" in r.stderr
    assert "tx-async 13 " in r.stdout


@pytest.mark.parametrize("answer", ["refused", "gone"])
def test_an_operation_the_hal_refuses_is_reported_and_the_queue_goes_on(harness, answer):
    # 1: FINGERPRINT_ERROR_HW_UNAVAILABLE
    assert calls(harness, "authenticate", "up", answer, "refused") == [
        AUTHENTICATE, "authenticate=1", "up=1", "error 1", UP]


def test_a_call_that_does_not_get_out(harness):
    assert calls(harness, "transact-fails", "authenticate", "up") == [
        AUTHENTICATE, "error 1", "authenticate=1", UP, "up=1"]


def test_no_operation_without_a_hal(harness):
    assert calls(harness, "dead", "authenticate", "enroll") == ["authenticate=0", "enroll=0"]
    names = ["authenticate", "enroll", "cancel", "enumerate", "remove", "down", "up", "ui-ready"]
    assert calls(harness, "unavailable", *names) == [f"{n}=0" for n in names]


def test_enroll_and_remove(harness):
    assert calls(harness, "enroll", "ok-signal", "cancel", "ok", "remove") == [
        ENROLL, "enroll=1", CANCEL, "cancel=1", REMOVE, "remove=1"]


def test_the_end_waits_for_nobody(harness):
    # With a call under way and others behind it
    assert calls(harness, "authenticate", "down", "cleanup") == [
        AUTHENTICATE, "authenticate=1", "down=1", "client-cancel 1", ("one-way", CLOSE)]
