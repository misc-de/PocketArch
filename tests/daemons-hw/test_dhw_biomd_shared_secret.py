# biomd 0012: the key of the hardware auth tokens, agreed with KeyMint when nobody else did.
#
# Gatekeeper signs its HardwareAuthToken with an HMAC key it shares with KeyMint; on Android
# keystore2 agrees on it at every start, Halium has no keystore2. On the Edge 50 Ultra (QSEE)
# IGatekeeper::verify therefore failed and the fingerprint HAL refused every enrollment
# ("Fail: hat"). biomd now runs the negotiation itself when verify fails: the parameters of every
# ISharedSecret instance that answers, handed to each of them, the sharing checks compared.
#
# src/shared_secret.c of the prepared tree (from the source cache) runs against the fake
# libgbinder (fakes/gbinder.h), which scripts each reply and logs what would go over binder.

import subprocess

import pytest

from dhw_harness import build_harness, run, sandboxed_source
from prepare_helper import SRCDEST, Unavailable, run_prepare

SS = "android.hardware.security.sharedsecret.ISharedSecret"

HARNESS = r"""
#include <stdio.h>
#include "shared_secret.c"

#define I(x) { 'i', (x), 0, NULL }
#define B(str, len) { 'b', (len), 0, (str) }
#define P(n) { 'P', (n), 0, NULL }
#define NULLSTR { 'n', 0, 0, NULL }

/* getSharedSecretParameters: no exception, SharedSecretParameters { seed, nonce } */
static const FakeGbValue params_default[] = { I(0), P(2), B("abc", 3), B("nonce-tee", 9) };
static const FakeGbValue params_strongbox[] = { I(0), P(2), B(NULL, 0), B("xy", 2) };
/* a service-specific error: exception -8, no message, no stack trace, ErrorCode -85
 * (HARDWARE_NOT_YET_AVAILABLE) */
static const FakeGbValue not_yet[] = { I(-8), NULLSTR, I(0), I(-85) };
/* another exception (EX_SECURITY) */
static const FakeGbValue security[] = { I(-1), NULLSTR, I(0) };
/* a null parcelable */
static const FakeGbValue params_null[] = { I(0), P(-1) };
/* a parcelable without its nonce */
static const FakeGbValue params_short[] = { I(0), P(1), B("abc", 3) };
/* no parcelable at all */
static const FakeGbValue params_missing[] = { I(0) };
static const FakeGbValue no_header[] = { { 0 } };
/* computeSharedSecret: the sharing check */
static const FakeGbValue check_a[] = { I(0), B("check-a", 7) };
static const FakeGbValue check_b[] = { I(0), B("check-b", 7) };
static const FakeGbValue check_empty[] = { I(0), B(NULL, 0) };

#define R(vals) { vals, G_N_ELEMENTS(vals), GBINDER_STATUS_OK }
#define R0 { no_header, 0, GBINDER_STATUS_OK }
#define FAILED { NULL, 0, GBINDER_STATUS_FAILED }

static void
script(const FakeGbReply *replies, int n)
{
	fake_gb_replies = replies;
	fake_gb_replies_n = n;
	fake_gb_replies_pos = 0;
}
#define SCRIPT(...) do { \
	static const FakeGbReply r[] = { __VA_ARGS__ }; \
	script(r, G_N_ELEMENTS(r)); \
} while (0)

int
main(int argc, char **argv)
{
	const char *s = argv[1];
	gboolean sm = TRUE;

	fake_gb_log_bytes = TRUE;

	if (!strcmp(s, "both")) {
		SCRIPT(R(params_default), R(params_strongbox), R(check_a), R(check_a));
	} else if (!strcmp(s, "strongbox-not-yet")) {
		SCRIPT(R(params_default), R(not_yet), R(check_a));
	} else if (!strcmp(s, "strongbox-missing")) {
		fake_gb_missing_service = SS_AIDL "/strongbox";
		SCRIPT(R(params_default), R(check_a));
	} else if (!strcmp(s, "default-unreachable")) {
		SCRIPT(FAILED, R(params_strongbox), R(check_b));
	} else if (!strcmp(s, "disagree")) {
		SCRIPT(R(params_default), R(params_strongbox), R(check_a), R(check_b));
	} else if (!strcmp(s, "one-computes")) {
		SCRIPT(R(params_default), R(params_strongbox), R(security), R(check_b));
	} else if (!strcmp(s, "none-computes")) {
		SCRIPT(R(params_default), R(params_strongbox), R(not_yet), FAILED);
	} else if (!strcmp(s, "empty-check")) {
		SCRIPT(R(params_default), R(params_strongbox), R(check_empty), R(check_a));
	} else if (!strcmp(s, "no-answers")) {
		SCRIPT(R(not_yet), R(security));
	} else if (!strcmp(s, "unreadable")) {
		SCRIPT(R(params_null), R(params_short));
	} else if (!strcmp(s, "no-parcelable")) {
		SCRIPT(R(params_missing), R0);
	} else if (!strcmp(s, "no-service")) {
		fake_gb_no_service = TRUE;
		SCRIPT(R(params_default));
	} else if (!strcmp(s, "no-manager")) {
		sm = FALSE;
	} else {
		return 2;
	}

	printf("result=%d\n", biom_shared_secret_negotiate(sm ? gbinder_servicemanager_new("/dev/binder") : NULL));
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
    sandboxed_source(tree / "include" / "shared_secret.h", out, [])
    sandboxed_source(tree / "src" / "shared_secret.c", out, [])
    return build_harness(out, "shared_secret", HARNESS)


def negotiate(harness, scenario):
    r = run(harness, scenario)
    lines = r.stdout.splitlines()
    assert lines[0].startswith("result=")
    return lines[0] == "result=1", lines[1:], r.stderr


def compute_request(*params):
    """The log lines of computeSharedSecret with these (seed, nonce) pairs, as hex."""
    lines = ["request 2", f"i32 {len(params)}"]
    for seed, nonce in params:
        lines.append("parcelable {")
        for b in (seed, nonce):
            lines.append(f"i32 {len(b)}")
            if b:
                lines.append(f"bytes {len(b)} {b.hex()}")
                pad = -len(b) % 4
                if pad:
                    lines.append(f"bytes {pad} " + "00" * pad)
        lines.append("}")
    lines.append("tx 2")
    return lines


TEE = (b"abc", b"nonce-tee")
STRONGBOX = (b"", b"xy")


def test_every_instance_gets_the_parameters_of_all(harness):
    ok, log, err = negotiate(harness, "both")
    assert ok
    assert log[:7] == ["servicemanager /dev/binder", f"get-service {SS}/default", "request 1", "tx 1",
                       f"get-service {SS}/strongbox", "request 1", "tx 1"]
    # The same list, in the same order, to each instance; byte[] padded to 4
    request = compute_request(TEE, STRONGBOX)
    assert log[7:] == request + request
    assert "with 2 KeyMint instances" in err


def test_a_strongbox_not_ready_yet_is_left_out(harness):
    ok, log, err = negotiate(harness, "strongbox-not-yet")
    assert ok
    assert log[-len(compute_request(TEE)):] == compute_request(TEE)
    assert log.count("tx 2") == 1
    assert "ISharedSecret/strongbox::getSharedSecretParameters: HAL returned error -85, left out" in err
    assert "with 1 KeyMint instance\n" in err


def test_without_a_strongbox_the_tee_alone(harness):
    ok, log, err = negotiate(harness, "strongbox-missing")
    assert ok
    assert f"get-service {SS}/strongbox" in log
    assert log[-len(compute_request(TEE)):] == compute_request(TEE)
    assert log.count("tx 1") == 1


def test_an_unreachable_instance_is_left_out(harness):
    ok, log, err = negotiate(harness, "default-unreachable")
    assert ok
    assert log[-len(compute_request(STRONGBOX)):] == compute_request(STRONGBOX)
    assert "ISharedSecret/default::getSharedSecretParameters: binder transaction failed (status -1)" in err


def test_different_keys_are_a_failure(harness):
    ok, _, err = negotiate(harness, "disagree")
    assert not ok
    assert "derived different keys" in err


def test_one_instance_that_took_the_key_is_enough(harness):
    # A KeyMint that refuses to compute keeps the key it had; the one that took it counts
    ok, _, err = negotiate(harness, "one-computes")
    assert ok
    assert "ISharedSecret/default::computeSharedSecret: HAL returned exception -1, left out" in err
    assert "with 1 KeyMint instance\n" in err


def test_no_instance_took_a_key(harness):
    ok, _, err = negotiate(harness, "none-computes")
    assert not ok
    assert "HAL returned error -85" in err
    assert "computeSharedSecret: binder transaction failed" in err
    assert "Agreed" not in err


def test_a_reply_without_a_sharing_check(harness):
    ok, _, err = negotiate(harness, "empty-check")
    assert ok
    assert "ISharedSecret/default::computeSharedSecret: no sharing check in the reply" in err
    assert "with 1 KeyMint instance\n" in err


def test_no_instance_answers(harness):
    ok, log, err = negotiate(harness, "no-answers")
    assert not ok
    assert "request 2" not in log
    assert "No KeyMint to agree on the key" in err


@pytest.mark.parametrize("scenario", ["unreadable", "no-parcelable"])
def test_unreadable_parameters_are_left_out(harness, scenario):
    ok, log, err = negotiate(harness, scenario)
    assert not ok
    assert "request 2" not in log
    assert "ISharedSecret/default: unreadable SharedSecretParameters, left out" in err


def test_a_reply_without_status_header(harness):
    ok, _, err = negotiate(harness, "no-parcelable")
    assert "ISharedSecret/strongbox::getSharedSecretParameters: reply carried no status header" in err


def test_no_sharedsecret_service(harness):
    ok, log, err = negotiate(harness, "no-service")
    assert not ok
    assert "request 1" not in log
    assert "No KeyMint" in err


def test_no_service_manager(harness):
    ok, log, _ = negotiate(harness, "no-manager")
    assert not ok
    assert log == []


def test_enrollment_asks_gatekeeper_again_after_agreeing(harness):
    """In the prepared tree the negotiation sits between a failed verify and the token check, and
    the Makefile builds it into biomd."""
    tree = harness.parent.parent / "src" / "biomd"
    src = (tree / "src" / "fingerprint_binder_aidl.c").read_text()
    body = src[src.index("fingerprint_aidl_perform_enrollment("):]
    body = body[:body.index("ISession::enroll")]
    first = body.index("fingerprint_aidl_gatekeeper_verify(")
    retry = body.index("if (!have_token && biom_shared_secret_negotiate(self->sm))")
    again = body.index("fingerprint_aidl_gatekeeper_verify(", retry)
    assert first < retry < again < body.index("g_free(handle)") < body.index("Could not mint")
    assert "src/shared_secret.c" in (tree / "Makefile").read_text()


def test_scenario_names(harness):
    r = subprocess.run([str(harness), "nonsense"], capture_output=True)
    assert r.returncode == 2
