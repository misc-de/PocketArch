# plinius-dnsfilter as a running daemon (c/dsec_dnsfilter_live_harness.c): the carrier's MMS
# servers it takes from oFono's MMS contexts, so that with "only what is allowed" mmsd may look up
# those and nothing else (any user can start a unit called mmsd.service). oFono
# is a stand-in on the harness's system bus; its signals are handed to the daemon by command.

from dnsf_live_helpers import live  # noqa: F401

MODEMS = ("ofono [('/ril_0', {'Interfaces': <['org.ofono.SimManager', 'org.ofono.ConnectionManager']>}), "
          "('/ril_1', {'Interfaces': <['org.ofono.SimManager']>}), ('/ril_2', {})]")
CONTEXTS = ("ofonoctx [('/ril_0/context1', {'Type': <'internet'>, 'MessageCenter': <''>}), "
            "('/ril_0/context2', {'Type': <'mms'>, 'MessageCenter': <'http://mms.carrier.example/mms'>, "
            "'MessageProxy': <'proxy.gateway.example:8080'>})]")
KNOWN = "mms mms.carrier.example,proxy.gateway.example carrier.example"


def test_servers_from_ofono_and_asked_again_on_its_signals(live):
    r = live.run(
        # At start oFono is not there: nothing known, and no timer pending
        "mms", "timers on_mms_refresh",
        MODEMS, CONTEXTS,
        # A new modem: asked again after a short pause, once for a burst of signals
        "ofonosig org.ofono.Manager ModemAdded ('/ril_0', @a{sv} {})",
        "ofonosig org.ofono.ConnectionManager ContextAdded ('/ril_0/context2', @a{sv} {})",
        "timers on_mms_refresh", "fire on_mms_refresh", "mms",
        # Changes that do not touch the servers ask nothing
        "ofonosig org.ofono.ConnectionContext PropertyChanged ('Active', <true>)",
        "ofonosig org.ofono.ConnectionManager PropertyChanged ('Attached', <true>)",
        "ofonosig org.ofono.Modem PropertyChanged ('Online', <true>)",
        "ofonosig org.ofono.Modem PropertyChanged ('bad',)",
        "timers on_mms_refresh",
        # The MMSC set anew (Chatty, mmsd), the modem's interfaces, oFono itself: asked again
        "ofonosig org.ofono.ConnectionContext PropertyChanged ('MessageCenter', <'http://mms.other.example/'>)",
        "fire on_mms_refresh",
        "ofonosig org.ofono.Modem PropertyChanged ('Interfaces', <@as []>)", "fire on_mms_refresh",
        # oFono gone: no servers
        "ofono -", "ofonosig org.freedesktop.DBus NameOwnerChanged ('org.ofono', ':1.4', '')",
        "fire on_mms_refresh", "mms",
        # Modems, but the contexts do not come
        MODEMS, "ofonoctx -", "ofonosig org.ofono.Manager ModemRemoved (@o '/ril_1',)",
        "fire on_mms_refresh", "mms", quits=False)
    assert r[0] == "mms - - GetModems /"
    assert r[1] == "timers -"
    assert r[6] == "timers 200"
    assert r[7] == "fired 1"
    # Only the modem with a ConnectionManager is asked for its contexts
    assert r[8] == KNOWN + " GetModems /,GetContexts /ril_0"
    assert r[13] == "timers -"
    assert r[15] == "fired 1" and r[17] == "fired 1"
    # Asked again twice more, then once without oFono
    assert r[21] == "mms - - " + ",".join(["GetModems /,GetContexts /ril_0"] * 2 + ["GetModems /"])
    assert r[26] == "mms - - GetModems /,GetContexts /ril_0"


def test_an_ofono_that_is_too_busy_keeps_the_servers(live):
    added = "ofonosig org.ofono.Manager ModemAdded ('/ril_0', @a{sv} {})"
    r = live.run(MODEMS, CONTEXTS, added, "fire on_mms_refresh", "mms",
                 "ofonobusy 1", added, "fire on_mms_refresh", "mms", "timers on_mms_refresh",
                 "ofonobusy 0", "fire on_mms_refresh", "mms", "timers on_mms_refresh", quits=False)
    assert r[4] == KNOWN + " GetModems /,GetModems /,GetContexts /ril_0"
    # Asked again later, with the servers known before in force until then
    assert r[8] == KNOWN + " GetModems /"
    assert r[9] == "timers 10000"
    assert r[12] == KNOWN + " GetModems /,GetContexts /ril_0"
    assert r[13] == "timers -"


def test_a_change_while_ofono_is_asked_asks_again(live):
    added = "ofonosig org.ofono.Manager ModemAdded ('/ril_0', @a{sv} {})"
    r = live.run(MODEMS, CONTEXTS, "ofonowait", added, "fire on_mms_refresh",
                 added, "fire on_mms_refresh", "timers on_mms_refresh",
                 "ofonoanswer", "timers on_mms_refresh", "fire on_mms_refresh", "mms", quits=False)
    # No second question beside the first; one after it, which finds the servers
    assert r[7] == "timers -"
    assert r[9] == "timers 200"
    assert r[11] == KNOWN + " GetModems /,GetModems /,GetModems /,GetContexts /ril_0"


def test_without_a_system_bus_nothing_is_known(live):
    r = live.run("mms", sysbus=False, quits=False)
    assert r[0] == "mms none"
