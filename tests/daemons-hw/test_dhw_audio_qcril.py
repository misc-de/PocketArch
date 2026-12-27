# audio-hal-bridge on Qualcomm: qcril's call parameters for the HAL (qcril-audio.c). Without them
# Qualcomm's AudioReach HAL leaves a call silent. qcril-audio registers with qcril's
# IQcRilAudio/slotN (libgbinder is the scripted fakes/gbinder.h: qcril's replies and requests are
# scripted values, what qcril-audio sends shows in the log), looks for slots for two minutes after
# its start and for one that went away until it is back, and hands qcril's parameters to the
# bridge. The bridge's side (the HAL calls, the new registration when a call starts) runs in the
# bridge's own harness.

import functools
import os
import socket

import pytest

from dhw_audio_helpers import Bus, audio  # noqa: F401 (fixture)
from dhw_harness import PKG, build_harness, run, sandboxed_source

SRC = PKG / "audio-hal-bridge" / "qcril-audio.c"

HARNESS = r"""
#define _GNU_SOURCE
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <gbinder.h>

/* qcril per slot: 0 not there, k its k-th start. Each slot of each start is a binder object of
 * its own: qcril_objs[2 * k + slot]. */
static int qcril_now[2] = {1, 1};
static struct fake_gb_obj qcril_objs[8];
static GBinderRemoteObjectNotifyFunc death_fn[8];
static void *death_user[8];

static int obj_index(GBinderRemoteObject *o)
{
	for (int i = 0; i < 8; i++)
		if (o == &qcril_objs[i])
			return i;
	return -1;
}

/* The start of qcril an object is of, -1 for none */
static int start_of(GBinderRemoteObject *o)
{
	int i = obj_index(o);
	return i < 0 ? -1 : i / 2;
}

static GBinderServiceManager *my_sm_new(const char *dev)
{
	fake_gb_logf("servicemanager %s\n", dev);
	return getenv("FAKE_NO_BINDER") ? NULL : &fake_gb_instance;
}
#define gbinder_servicemanager_new my_sm_new
static GBinderRemoteObject *my_get(GBinderServiceManager *sm, const char *name, int *status)
{
	int slot = name[strlen(name) - 1] - '1';
	fake_gb_logf("get-service %s\n", name);
	*status = 0;
	return qcril_now[slot] ? &qcril_objs[2 * qcril_now[slot] + slot] : NULL;
}
#define gbinder_servicemanager_get_service_sync my_get
static gulong my_death(GBinderRemoteObject *o, GBinderRemoteObjectNotifyFunc fn, void *user)
{
	int i = obj_index(o);
	fake_gb_logf("death-handler %d\n", i / 2);
	death_fn[i] = fn;
	death_user[i] = user;
	return 10 + i / 2;
}
#define gbinder_remote_object_add_death_handler my_death
static void my_remove_handler(GBinderRemoteObject *o, gulong id)
{
	fake_gb_logf("remove-handler %lu\n", id);
}
#define gbinder_remote_object_remove_handler my_remove_handler
static GBinderLocalObject *my_local(GBinderServiceManager *sm, const char *iface, GBinderLocalTransactFunc fn,
				    void *user)
{
	fake_gb_logf("local-object %s\n", iface);
	return &fake_gb_instance;
}
#define gbinder_servicemanager_new_local_object my_local
static void my_stability(GBinderLocalObject *o, int stability)
{
	fake_gb_logf("stability %#x\n", stability);
}
#define gbinder_local_object_set_stability my_stability
static GBinderClient *my_client(GBinderRemoteObject *o, const char *iface)
{
	fake_gb_logf("client %s\n", iface);
	return &fake_gb_instance;
}
#define gbinder_client_new my_client
/* The timer of the next look for a slot: fired by the test */
static GSourceFunc timer_fn;
static gpointer timer_data;
static guint my_timeout(guint s, GSourceFunc fn, gpointer data)
{
	fake_gb_logf("timer %us\n", s);
	timer_fn = fn;
	timer_data = data;
	return 7;
}
#define g_timeout_add_seconds my_timeout
static gboolean my_source_remove(guint id)
{
	fake_gb_logf("timer-removed %u\n", id);
	timer_fn = NULL;
	return TRUE;
}
#define g_source_remove my_source_remove

#include "qcril-audio.c"

/* The HAL, as the bridge hands it on */
static int token;
static int set_cb(void *data, const char *kv)
{
	fake_gb_logf("hal-set %s data=%d\n", kv, data == &token);
	return getenv("FAKE_SET_FAILS") ? -22 : 0;
}
static char *get_cb(void *data, const char *keys)
{
	fake_gb_logf("hal-get %s\n", keys);
	return getenv("FAKE_GET_NONE") ? NULL : strdup("isCRSsupported=0");
}

/* i<n> int32, s<text> string16, n null string16, o an object */
static FakeGbValue vals[64];
static int n_vals;
static int parse(const char *spec)
{
	g_auto(GStrv) t = g_strsplit(spec ? spec : "", ",", -1);
	int first = n_vals;
	for (int i = 0; t[i] && *t[i] && n_vals < 64; i++) {
		vals[n_vals] = (FakeGbValue){t[i][0]};
		if (t[i][0] == 's')
			vals[n_vals].s = g_strdup(t[i] + 1);
		else
			vals[n_vals].i = g_ascii_strtoll(t[i] + 1, NULL, 0);
		n_vals++;
	}
	return first;
}
static FakeGbReply replies[16];

static void flush_log(void)
{
	printf("gb=%s\n", fake_gb_log ? g_strdelimit(fake_gb_log->str, "\n", ';') : "");
	if (fake_gb_log)
		g_string_truncate(fake_gb_log, 0);
}

/* Commands, one per argument:
 *   new, renew, free        qcril_audio_new("/dev/binder", ...), _renew, _free
 *   reply|<status>|<values> the next reply of qcril to setRequestInterface (in order)
 *   slot|<n>|<k>            slot n served by qcril's k-th start (0: not at all)
 *   die|<k>                 qcril's k-th start ends: its death handler runs
 *   tick                    the timer of the next look fires
 *   request|<slot>|<code>|<flags>|<values>[|<iface>]  qcril calls our request interface
 *   earpiece|<0|1>          qcril_audio_earpiece
 *   oneway-fails            qcril takes no more answers
 *   state                   what qcril-audio knows */
int main(int argc, char **argv)
{
	struct qcril_audio *q = NULL;
	fake_gb_replies = replies;
	for (int k = 1; k < argc; k++) {
		g_auto(GStrv) a = g_strsplit(argv[k], "|", -1);
		printf("> %s\n", argv[k]);
		if (!strcmp(a[0], "new")) {
			q = qcril_audio_new("/dev/binder", set_cb, get_cb, &token);
			printf("new=%s\n", q ? "yes" : "null");
		} else if (!strcmp(a[0], "renew")) {
			qcril_audio_renew(q);
		} else if (!strcmp(a[0], "free")) {
			qcril_audio_free(q);
			q = NULL;
		} else if (!strcmp(a[0], "reply")) {
			int first = parse(a[2]);
			replies[fake_gb_replies_n++] = (FakeGbReply){vals + first, n_vals - first, atoi(a[1])};
		} else if (!strcmp(a[0], "slot")) {
			qcril_now[atoi(a[1]) - 1] = atoi(a[2]);
		} else if (!strcmp(a[0], "die")) {
			/* both slots of that start of qcril */
			for (int i = 2 * atoi(a[1]); i < 2 * atoi(a[1]) + 2; i++)
				if (death_fn[i])
					death_fn[i](&qcril_objs[i], death_user[i]);
		} else if (!strcmp(a[0], "tick")) {
			GSourceFunc fn = timer_fn;
			timer_fn = NULL;
			if (fn)
				printf("tick=%s\n", fn(timer_data) ? "again" : "done");
			else
				printf("tick=none\n");
		} else if (!strcmp(a[0], "request")) {
			struct slot *s = &q->slots[atoi(a[1]) - 1];
			int status = 99, first = parse(a[4]);
			fake_gb_request_vals = vals + first;
			fake_gb_request_n = n_vals - first;
			fake_gb_request_iface = a[5] ? a[5] : REQUEST_IFACE;
			GBinderLocalReply *reply = on_request(&fake_gb_instance, &fake_gb_instance, strtoul(a[2], NULL, 0),
							      atoi(a[3]), &status, s);
			printf("request status=%d reply=%s\n", status, reply ? "yes" : "null");
		} else if (!strcmp(a[0], "earpiece")) {
			qcril_audio_earpiece(atoi(a[1]));
		} else if (!strcmp(a[0], "oneway-fails")) {
			fake_gb_transact_fails = TRUE;
		} else if (!strcmp(a[0], "state")) {
			for (int i = 0; i < SLOTS; i++)
				printf("slot%d connected=%d known=%d request=%d response=%d\n", i + 1,
				       start_of(q->slots[i].remote), q->slots[i].known, q->slots[i].request != NULL,
				       q->slots[i].response != NULL);
			printf("retry=%u tries=%u\n", q->retry, q->tries);
		}
		flush_log();
	}
	return 0;
}
"""

AUDIO = "vendor.qti.hardware.radio.am.IQcRilAudio"
REQUEST = "vendor.qti.hardware.radio.am.IQcRilAudioRequest"
RESPONSE = "vendor.qti.hardware.radio.am.IQcRilAudioResponse"
OK_REPLY = "reply|0|i0,o"  # setRequestInterface: no exception, the response interface
QUERY, SET, VERSION, HASH = 1, 2, 0x00ffffff, 0x00fffffe
ONEWAY = 1
CALL_ACTIVE = "vsid=297816064;call_state=2;call_type=LTE;crs_call=false"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("qcril-audio")
    # Relative, in the directory a test runs in
    sandboxed_source(SRC, d, [('"/dev/socket/cutback"', '"cutback"')])
    return build_harness(d, "qcril_audio", HARNESS)


@pytest.fixture
def qcril(built, tmp_path):
    def go(*cmds, cwd=tmp_path, **env):
        return run(built, *cmds, env={**os.environ, **env}, cwd=cwd)
    return go


def logs(out):
    """Per command: its gb= log (the first after it; the last command of a name wins)."""
    lines, found = out.splitlines(), {}
    for i, line in enumerate(lines):
        if line.startswith("> "):
            found[line] = next(x[3:] for x in lines[i + 1:] if x.startswith("gb="))
    return found


def connect(slot, obj):
    # qcril's service, its death handler, our request interface (VINTF), setRequestInterface with it,
    # the response interface it returned
    return (f"get-service {AUDIO}/slot{slot};death-handler {obj};local-object {REQUEST};stability 0x3f;"
            f"client {AUDIO};request 1;object set;tx 1;client {RESPONSE};")


# ---- registration ----

def test_registers_with_both_slots_at_the_start(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", "state")
    out = r.stdout
    assert logs(out)["> new"] == f"servicemanager /dev/binder;{connect(1, 1)}{connect(2, 1)}"
    assert "slot1 connected=1 known=1 request=1 response=1" in out
    assert "slot2 connected=1 known=1 request=1 response=1" in out
    # Both there: no timer
    assert "retry=0 tries=0" in out
    for slot in (1, 2):
        assert f"audio-hal-bridge: slot{slot}: qcril hands its call parameters to the HAL here" in r.stderr


def test_without_a_binder_nothing_at_all(qcril):
    r = qcril("new", "renew", "free", FAKE_NO_BINDER="1")
    assert "new=null" in r.stdout
    assert logs(r.stdout)["> renew"] == "" and logs(r.stdout)["> free"] == ""
    assert r.stderr == ""


@pytest.mark.parametrize("reply", ["reply|-1|", "reply|0|i-1", "reply|0|i0", "reply|0|"])
def test_a_refusal_leaves_the_slot_unconnected(qcril, reply):
    # A failed transaction, an exception, no response object, no status at all
    r = qcril(reply, OK_REPLY, "new", "state")
    log = logs(r.stdout)["> new"]
    assert log.startswith(f"servicemanager /dev/binder;get-service {AUDIO}/slot1;death-handler 1;local-object {REQUEST};"
                          f"stability 0x3f;client {AUDIO};request 1;object set;tx 1;drop;remove-handler 11;")
    assert "slot1 connected=-1 known=0 request=0 response=0" in r.stdout
    assert "slot2 connected=1 known=1" in r.stdout
    assert "audio-hal-bridge: slot1: qcril refused us (" in r.stderr
    # Never served: looked for again
    assert "timer 2s" in log


def test_the_refusal_names_status_and_exception(qcril):
    r = qcril("reply|-1|", "reply|0|i-3", "new")
    assert "audio-hal-bridge: slot1: qcril refused us (-1, exception -1)" in r.stderr
    assert "audio-hal-bridge: slot2: qcril refused us (0, exception -3)" in r.stderr


# ---- looking for slots ----

def test_a_slot_not_there_is_looked_for_two_minutes_only(qcril):
    # MediaTek: neither slot ever comes
    r = qcril("slot|1|0", "slot|2|0", "new", *["tick"] * 61, "state")
    out = r.stdout
    assert logs(out)["> new"] == (f"servicemanager /dev/binder;get-service {AUDIO}/slot1;get-service {AUDIO}/slot2;"
                                  "timer 2s;")
    assert out.count("tick=done") == 60
    # The 60th look was the last: no timer after it, the 61st tick finds none
    lines = out.splitlines()
    assert lines[len(lines) - 1 - lines[::-1].index("> tick") + 1] == "tick=none"
    assert "retry=0 tries=60" in out
    assert r.stderr == ""


def test_a_slot_that_comes_later_is_taken(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "slot|2|0", "new", "tick", "slot|2|1", "tick", "state")
    lines = r.stdout.splitlines()
    first, second = [i for i, line in enumerate(lines) if line == "> tick"]
    # Each look only for the missing slot
    assert lines[first + 2] == f"gb=get-service {AUDIO}/slot2;timer 2s;"
    assert lines[second + 2] == f"gb={connect(2, 1)}"
    assert "slot2 connected=1 known=1" in r.stdout and "retry=0" in r.stdout


def test_qcril_gone_and_back(qcril):
    # qcril restarts: its slots are looked for until they are back, past the two minutes of the start
    r = qcril(*[OK_REPLY] * 4, "new", "slot|1|0", "slot|2|0", "die|1", "state", *["tick"] * 70,
              "slot|1|2", "slot|2|2", "tick", "state")
    out = r.stdout
    # Our objects of the old qcril go, one timer for the next look
    assert logs(out)["> die|1"] == "drop;remove-handler 11;timer 2s;drop;remove-handler 11;"
    assert "slot1 connected=-1 known=1 request=0 response=0" in out
    assert out.count("tick=done") == 71
    assert "slot1 connected=2 known=1 request=1 response=1" in out
    assert "slot2 connected=2 known=1 request=1 response=1" in out
    for slot in (1, 2):
        assert f"audio-hal-bridge: slot{slot}: qcril gone, waiting for it" in r.stderr
        assert r.stderr.count(f"audio-hal-bridge: slot{slot}: qcril hands its call parameters to the HAL here") == 2


def test_renew_looks_for_a_missing_slot(qcril):
    # Past the two minutes of the start: a call starts, slot1 registers again with the qcril it
    # knows, slot2 is looked for and found
    r = qcril(OK_REPLY, OK_REPLY, OK_REPLY, "slot|2|0", "new", *["tick"] * 60, "slot|2|2", "renew", "state")
    out = r.stdout
    assert logs(out)["> renew"] == (f"client {AUDIO};request 1;object set;tx 1;client {RESPONSE};{connect(2, 2)}")
    assert "slot2 connected=2 known=1" in out


def test_renew_registers_again(qcril):
    r = qcril(OK_REPLY, OK_REPLY, OK_REPLY, OK_REPLY, "new", "renew", "state")
    assert logs(r.stdout)["> renew"] == (f"client {AUDIO};request 1;object set;tx 1;client {RESPONSE};" * 2)
    assert "slot1 connected=1 known=1 request=1 response=1" in r.stdout


def test_a_refused_renew_keeps_the_old_answer_path(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "reply|-1|", "reply|-1|", "new", "renew", "state")
    assert "slot1 connected=1 known=1 request=1 response=1" in r.stdout
    assert r.stderr.count("qcril refused us (-1") == 2


def test_free_drops_everything(qcril):
    r = qcril(OK_REPLY, "reply|-1|", "new", "free")
    # slot2 refused, so the timer of its look runs: it goes, then both slots' objects
    assert logs(r.stdout)["> free"] == "timer-removed 7;drop;remove-handler 11;"
    r = qcril("renew", "free")
    assert logs(r.stdout)["> renew"] == "" and logs(r.stdout)["> free"] == ""


# ---- qcril's requests ----

def test_call_parameters_go_to_the_hal_and_qcril_hears_it_went(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", f"request|1|{SET}|{ONEWAY}|i42,s{CALL_ACTIVE}")
    assert logs(r.stdout)[f"> request|1|{SET}|{ONEWAY}|i42,s{CALL_ACTIVE}"] == (
        f"hal-set {CALL_ACTIVE} data=1;request 2;i32 42;i32 0;tx-oneway 2;")
    assert "request status=0 reply=null" in r.stdout
    assert f"audio-hal-bridge: slot1: call parameters {CALL_ACTIVE}\n" in r.stderr


def test_a_refusal_of_the_hal_is_audio_error_1(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", f"request|2|{SET}|{ONEWAY}|i7,scall_state=1", FAKE_SET_FAILS="1")
    assert logs(r.stdout)[f"> request|2|{SET}|{ONEWAY}|i7,scall_state=1"] == (
        "hal-set call_state=1 data=1;request 2;i32 7;i32 1;tx-oneway 2;")
    assert "audio-hal-bridge: slot2: call parameters call_state=1, refused" in r.stderr


def test_no_parameters_at_all_is_a_failure(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", f"request|1|{SET}|{ONEWAY}|i3,n")
    assert logs(r.stdout)[f"> request|1|{SET}|{ONEWAY}|i3,n"] == "request 2;i32 3;i32 1;tx-oneway 2;"
    assert "audio-hal-bridge: slot1: call parameters missing, refused" in r.stderr


def test_a_query_is_answered_from_the_hal(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", f"request|1|{QUERY}|{ONEWAY}|i5,sisCRSsupported")
    assert logs(r.stdout)[f"> request|1|{QUERY}|{ONEWAY}|i5,sisCRSsupported"] == (
        "hal-get isCRSsupported;request 1;i32 5;s16 isCRSsupported=0;tx-oneway 1;")
    assert "audio-hal-bridge: slot1: qcril asks for isCRSsupported: isCRSsupported=0" in r.stderr


@pytest.mark.parametrize("values,env", [("i5,sfoo", {"FAKE_GET_NONE": "1"}), ("i5,n", {})])
def test_a_query_without_an_answer_gets_an_empty_one(qcril, values, env):
    r = qcril(OK_REPLY, OK_REPLY, "new", f"request|1|{QUERY}|{ONEWAY}|{values}", **env)
    assert logs(r.stdout)[f"> request|1|{QUERY}|{ONEWAY}|{values}"].endswith("request 1;i32 5;s16 ;tx-oneway 1;")


def test_not_oneway_gets_the_status_header(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", f"request|1|{SET}|0|i1,scall_state=1")
    assert logs(r.stdout)[f"> request|1|{SET}|0|i1,scall_state=1"].endswith("tx-oneway 2;i32 0;")
    assert "request status=0 reply=yes" in r.stdout


def test_version_and_hash_of_the_interface(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", f"request|1|{VERSION}|0|", f"request|1|{HASH}|0|")
    assert logs(r.stdout)[f"> request|1|{VERSION}|0|"] == "i32 0;i32 1;"
    assert logs(r.stdout)[f"> request|1|{HASH}|0|"] == "i32 0;s16 7807b67b5d557d9479da5c0f34c525bf48aaec90;"


@pytest.mark.parametrize("cmd", [f"request|1|3|0|", f"request|1|{SET}|0|i1,sx|{AUDIO}"])
def test_unknown_requests_fail(qcril, cmd):
    r = qcril(OK_REPLY, OK_REPLY, "new", cmd)
    assert "request status=-1 reply=null" in r.stdout
    assert logs(r.stdout)[f"> {cmd}"] == ""


def test_an_answer_qcril_does_not_take(qcril):
    r = qcril(OK_REPLY, OK_REPLY, "new", "oneway-fails", f"request|1|{SET}|{ONEWAY}|i1,scall_state=1")
    assert "audio-hal-bridge: slot1: qcril took no answer (-1)" in r.stderr


def test_no_answer_without_a_response_interface(qcril):
    # slot1's qcril died: a late request of it is handled, but goes nowhere
    r = qcril(OK_REPLY, OK_REPLY, "new", "slot|1|0", "die|1", f"request|1|{SET}|{ONEWAY}|i1,scall_state=1")
    assert logs(r.stdout)[f"> request|1|{SET}|{ONEWAY}|i1,scall_state=1"] == "hal-set call_state=1 data=1;"


# ---- the bridge's side ----

def test_the_bridge_hands_qcrils_parameters_to_its_hal(audio):
    out = audio("open-hal", f"qcril-set:{CALL_ACTIVE}", "fail:set_parameters", "qcril-set:call_state=1")
    lines = out.splitlines()
    assert lines[-4:] == [f"hal {CALL_ACTIVE}", "qcril-set ret=0", "hal call_state=1", "qcril-set ret=-22"]


def test_the_bridge_answers_qcrils_queries_from_its_hal(audio):
    out = audio("open-hal", "qcril-get:isCRSsupported", "fail:get_parameters", "qcril-get:isCRSsupported",
                "qcril-get:isCRSsupported:nohal")
    lines = out.splitlines()
    assert lines[-5:] == ["hal-get isCRSsupported", "qcril-get isCRSsupported=0", "hal-get isCRSsupported",
                          "qcril-get (null)", "qcril-get (null)"]


# feedbackd's ringtone (test_dhw_audio_bt.py)
RINGTONE = ["global:85:Node:media.class=Stream/Output/Audio;client.id=7",
            "node-info:85:application.process.binary=feedbackd;media.role=event;media.name=phone-incoming-call"]


def test_ringing_registers_with_qcril_again_once(audio):
    out = audio("setup", "qcril:1", *RINGTONE, "idle", "global:86:Node:media.class=Stream/Output/Audio;client.id=7",
                RINGTONE[1].replace("85", "86"), "idle")
    # The next ring of the same call: no second time
    assert out.count("qcril-renew ours") == 1


def test_ringing_without_qcril(audio):
    assert "qcril-renew" not in audio("setup", *RINGTONE, "idle")


@pytest.fixture(scope="module")
def bus(tmp_path_factory):
    b = Bus(tmp_path_factory.mktemp("bus"))
    yield b.address
    b.stop()


def test_call_mode_registers_with_qcril_again(audio, bus):
    r = audio.main(["dbus-wait", "dbus:SelectMode:(uint32 1,)", "barrier", "dbus:SelectMode:(uint32 1,)", "barrier",
                    "delay:300:barrier", "sigterm"], bus=bus)
    out = r.stdout
    assert "qcril-new /dev/binder set=1 get=1" in out
    # Once at the start of call mode, not again while it lasts; gone at the end
    assert out.count("qcril-renew ours") == 1
    assert out.splitlines().index("qcril-renew ours") > out.splitlines().index("audio-hal-bridge: call mode")
    assert "qcril-free ours" in out


def test_call_mode_without_qcril(audio, bus):
    r = audio.main(["dbus-wait", "dbus:SelectMode:(uint32 1,)", "barrier", "delay:300:barrier", "sigterm"],
                   "fail:qcril_new", bus=bus)
    assert "qcril-renew" not in r.stdout
    assert "qcril-free none" in r.stdout


# ---- the earpiece, for Motorola's transmit power at the head ----

def test_the_earpiece_is_told_to_the_radio_service(qcril, tmp_path):
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(tmp_path / "cutback"))
        server.listen(4)
        server.settimeout(5)
        r = qcril("earpiece|1", "earpiece|0")
        # A connection each: valid, plays or not; closed right after
        for plays in (1, 0):
            with server.accept()[0] as client:
                client.settimeout(5)
                assert client.recv(500) == bytes([1, plays])
                assert client.recv(500) == b""
    assert r.stderr == ""


def test_no_such_socket_is_another_phone(qcril):
    assert qcril("earpiece|1").stderr == ""


def test_a_socket_that_refuses_is_told_once(qcril, tmp_path):
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(tmp_path / "cutback"))  # nobody listens
        r = qcril("earpiece|1", "earpiece|0", "earpiece|1")
    assert r.stderr.count("audio-hal-bridge: the radio service does not hear about the earpiece: ") == 1
