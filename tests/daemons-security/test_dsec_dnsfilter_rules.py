# plinius-dnsfilter daemon logic (plinius-dnsfilter.c through c/dsec_dnsfilter_daemon_harness.c):
# which rule decides for a name and an app, what the user may enter as a rule over D-Bus, the
# server specs, the network domains that may see names in plain text, and who may change the
# settings (against a scripted bus). Nothing is started.

import re

import pytest

from conftest import PKG
from dsec_helpers import CDIR, build, run_harness

DNSFILTER = PKG / "pocketarch-dnsfilter"


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    return build(tmp_path_factory.mktemp("dnsfilter-daemon"), "dnsfilter-daemon-harness",
                 [CDIR / "dsec_dnsfilter_daemon_harness.c", DNSFILTER / "appid.c",
                  DNSFILTER / "dnsmsg.c", DNSFILTER / "filter.c"],
                 flags=["-Wno-unused-parameter", "-Wno-missing-field-initializers",
                        "-Wno-unused-variable", "-Wno-unused-but-set-variable"],
                 pkgs=["gio-unix-2.0", "libsoup-3.0"])


def run(harness, *cmds):
    out = run_harness(harness, "\n".join(cmds) + "\n")
    assert len(out) == len(cmds), out
    return out


def decide(harness, tmp_path, name, app=None, rules=(), lists=(), pre=()):
    cmds = list(pre)
    for r in rules:
        cmds.append("rule " + r)
    cmds.append("rebuild")
    for i, text in enumerate(lists):
        f = tmp_path / f"list{i}.txt"
        f.write_text(text)
        cmds.append(f"list L{i} {f}")
    cmds.append(f"decide {name} {app or ''}".rstrip())
    return run(harness, *cmds)[-1]


# ---- Decisions ----

@pytest.mark.parametrize("name,app,rules,lists,result", [
    ("ads.test", None, [], [], "PASSED -"),
    ("ads.test", None, ["||ads.test^"], [], "BLOCKED_RULE ||ads.test^"),
    ("x.ads.test", None, ["||ads.test^"], [], "BLOCKED_RULE ||ads.test^"),
    ("x.ads.test", None, ["|ads.test^"], [], "PASSED -"),
    ("ads.test", None, [], ["||ads.test^"], "BLOCKED_LIST L0"),
    # An own exception beats any list, also $important
    ("ads.test", None, ["@@||ads.test^"], ["||ads.test^$important"], "ALLOWED_RULE @@||ads.test^"),
    # Own rules: the exception wins, however specific the block is
    ("x.ads.test", None, ["||x.ads.test^", "@@||ads.test^"], [], "ALLOWED_RULE @@||ads.test^"),
    # Lists: an exception beats a block, $important beats an exception of another list
    ("ads.test", None, [], ["||ads.test^", "@@||ads.test^"], "ALLOWED_LIST L1"),
    ("ads.test", None, [], ["@@||ads.test^", "||ads.test^$important"], "BLOCKED_LIST L1"),
    # Rules for one app
    ("ads.test", "app/firefox", ["||ads.test^$app=app/firefox"], [],
     "BLOCKED_RULE ||ads.test^$app=app/firefox"),
    ("ads.test", "app/other", ["||ads.test^$app=app/firefox"], [], "PASSED -"),
    ("ads.test", None, ["||ads.test^$app=app/firefox"], [], "PASSED -"),
    ("ads.test", "app/firefox", ["||ads.test^", "@@||ads.test^$app=app/firefox"], [],
     "ALLOWED_RULE @@||ads.test^$app=app/firefox"),
    ("ads.test", "app/maps", ["||ads.test^", "@@||ads.test^$app=app/firefox"], [],
     "BLOCKED_RULE ||ads.test^"),
    ("ads.test", "app/firefox", ["@@||ads.test^", "||ads.test^$app=app/firefox"], [],
     "BLOCKED_RULE ||ads.test^$app=app/firefox"),
    # Firefox' canary: no DNS over HTTPS behind the filter's back, whatever the rules say
    ("use-application-dns.net", None, ["@@||use-application-dns.net^"], [], "BLOCKED_SPECIAL -"),
    # What the phone itself needs is never blocked
    ("ping.archlinux.org", None, ["||archlinux.org^"], ["||ping.archlinux.org^$important"],
     "ALLOWED_SYSTEM -"),
    ("ping.nolog.pocketarch.eu", None, ["||pocketarch.eu^"], ["||ping.nolog.pocketarch.eu^$important"],
     "ALLOWED_SYSTEM -"),
    ("x.raw.githubusercontent.com", None, ["||githubusercontent.com^"], [], "ALLOWED_SYSTEM -"),
    ("evilping.archlinux.org", None, ["||archlinux.org^"], [], "BLOCKED_RULE ||archlinux.org^"),
    ("ping.archlinux.org.evil.test", None, ["||evil.test^"], [], "BLOCKED_RULE ||evil.test^"),
    ("nmcheck.gnome.org.", None, [], ["||nmcheck.gnome.org.^"], "PASSED -"),
])
def test_decide(harness, tmp_path, name, app, rules, lists, result):
    assert decide(harness, tmp_path, name, app, rules, lists) == result


# ---- Only what is allowed (AllowedOnly) ----

# The rules a phone starts with, in the order of pocketarch-dnsfilter.install
ALLOWED = [f"@@||{name}^" for name in re.findall(
    r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.sub(r"#.*", "", re.search(
        r"^_allowed=\((.*?)^\)", (PKG / "pocketarch-dnsfilter/pocketarch-dnsfilter.install").read_text(), re.M | re.S).group(1)))]


# oFono's MMS context of the SIM card: the MMSC and the proxy
MMS_CONTEXT = ("mmsctx [('/ril_0/context2', {'Type': <'mms'>, "
               "'MessageCenter': <'http://mms.provider.test/servlets/mms'>, "
               "'MessageProxy': <'proxy.provider.test:8080'>})]")


@pytest.mark.parametrize("name,app,rules,result", [
    # No rule: blocked, also for an app and for a service of the system
    ("shop.test", None, [], "BLOCKED_UNLISTED -"),
    ("shop.test", "app/firefox", [], "BLOCKED_UNLISTED -"),
    # All of Android asks as this service: it may not pass as a part of the system
    ("shop.test", "system/waydroid-container.service", [], "BLOCKED_UNLISTED -"),
    # An own rule opens it, with its subdomains or without, for all or for one app
    ("www.shop.test", None, ["@@||shop.test^"], "ALLOWED_RULE @@||shop.test^"),
    ("www.shop.test", None, ["@@|shop.test^"], "BLOCKED_UNLISTED -"),
    ("shop.test", "app/firefox", ["@@||shop.test^$app=app/firefox"],
     "ALLOWED_RULE @@||shop.test^$app=app/firefox"),
    ("shop.test", "app/maps", ["@@||shop.test^$app=app/firefox"], "BLOCKED_UNLISTED -"),
    ("shop.test", None, ["||shop.test^"], "BLOCKED_RULE ||shop.test^"),
    # The phone itself: the connectivity check, location, MMS
    ("ping.archlinux.org", None, [], "ALLOWED_SYSTEM -"),
    ("ping.nolog.pocketarch.eu", None, [], "ALLOWED_SYSTEM -"),
    ("api.beacondb.net", None, [], "ALLOWED_SYSTEM -"),
    ("mms.provider.test", "user/mmsd.service", [], "ALLOWED_SYSTEM -"),
    ("MMS.Provider.Test.", "user/mmsd.service", [], "ALLOWED_SYSTEM -"),
    ("proxy.provider.test", "user/mmsd.service", [], "ALLOWED_SYSTEM -"),
    ("mmsc2.provider.test", "user/mmsd.service", [], "ALLOWED_SYSTEM -"),
    ("mms.provider.test", "app/firefox", [], "BLOCKED_UNLISTED -"),
    # mmsd's unit name is no key to every name: anyone can start a unit called mmsd.service
    ("shop.test", "user/mmsd.service", [], "BLOCKED_UNLISTED -"),
    ("provider.test", "user/mmsd.service", [], "BLOCKED_UNLISTED -"),
    ("mms.provider.test.evil.test", "user/mmsd.service", [], "BLOCKED_UNLISTED -"),
    ("evilprovider.test", "user/mmsd.service", [], "BLOCKED_UNLISTED -"),
    # ... which an own rule still blocks, unlike the connectivity check
    ("mms.provider.test", "user/mmsd.service", ["||provider.test^"], "BLOCKED_RULE ||provider.test^"),
    # Updates and GPS assistance: by the rules of pocketarch-dnsfilter.install, so gone with them
    ("repo.pocketarch.eu", None, [], "BLOCKED_UNLISTED -"),
    ("repo.pocketarch.eu", None, ALLOWED, "ALLOWED_RULE @@||repo.pocketarch.eu^"),
    # Our old address, once allowed by pocketarch-dnsfilter.install, now only by an older rule
    ("plinius.cais.de", None, ALLOWED, "BLOCKED_UNLISTED -"),
    ("de3.mirror.archlinuxarm.org", None, ALLOWED, "ALLOWED_RULE @@||archlinuxarm.org^"),
    ("ugepodownload.mediatek.com", None, ALLOWED, "ALLOWED_RULE @@||ugepodownload.mediatek.com^"),
    ("archlinux.org", None, ALLOWED, "BLOCKED_UNLISTED -"),
    ("notarchlinuxarm.org", None, ALLOWED, "BLOCKED_UNLISTED -"),
    # The local network: it never leaves it
    ("printer.local", None, [], "ALLOWED_SYSTEM -"),
    ("router", None, [], "ALLOWED_SYSTEM -"),
    ("1.2.0.10.in-addr.arpa", None, [], "ALLOWED_SYSTEM -"),
    ("nas.home.example", None, [], "ALLOWED_SYSTEM -"),
    ("home.example.test", None, [], "BLOCKED_UNLISTED -"),
    ("use-application-dns.net", None, [], "BLOCKED_SPECIAL -"),
])
def test_only_allowed_names_pass(harness, tmp_path, name, app, rules, result):
    assert decide(harness, tmp_path, name, app, rules,
                  pre=["only 1", "domain ~home.example", MMS_CONTEXT]) == result


def test_mms_servers_from_the_contexts(harness):
    ctx = "mmsctx [('/ril_{n}/context{n}', {{'Type': <'{type}'>, 'MessageCenter': <'{mc}'>, 'MessageProxy': <'{px}'>}})]"
    out = run(harness, "mmsclear",
              # Proxy as host:port, MMSC as a URL with a port; names in lower case, no trailing dot
              ctx.format(n=0, type="mms", mc="http://MMS.Carrier.Example.:8002/mms", px="Proxy.Gateway.Example:80"),
              # Another SIM card: an MMSC of two labels has no domain of its own, addresses need no lookup
              ctx.format(n=1, type="mms", mc="https://carrier2.example/", px="[2001:db8::1]:8080"),
              ctx.format(n=2, type="mms", mc="http://192.0.2.1/mms", px="192.0.2.2"),
              # Contexts of other types, empty and broken values add nothing
              ctx.format(n=3, type="internet", mc="http://web.example/", px="web-proxy.example"),
              ctx.format(n=4, type="mms", mc="", px=""),
              ctx.format(n=5, type="mms", mc="http://", px=":80"),
              "mmsctx [('/ril_6/context1', {'MessageCenter': <'http://notype.example/'>})]",
              "mmsserver mms.carrier.example", "mmsserver mmsc.carrier.example",
              "mmsserver carrier.example", "mmsserver carrier2.example", "mmsserver www.carrier2.example",
              "mmsserver proxy.gateway.example.", "mmsserver sub.proxy.gateway.example", "mmsclear",
              "mmsserver mms.carrier.example")
    assert out[1] == "mms.carrier.example,proxy.gateway.example carrier.example"
    assert out[2] == "mms.carrier.example,proxy.gateway.example,carrier2.example carrier.example"
    assert out[3:8] == [out[2]] * 5
    # Hosts of the MMSC's domain count (mmsd fetches from them too), the domain itself and the
    # proxy's do not; with nothing known, nothing passes
    assert out[8:] == ["yes", "yes", "no", "yes", "no", "yes", "no", "ok", "no"]


def test_the_lists_have_no_say_in_an_allowlist(harness, tmp_path):
    lists = ["@@||shop.test^", "||ads.test^"]
    # Neither does an exception of a list open a name, nor does a block name the list as the reason
    for name in ("shop.test", "ads.test"):
        assert decide(harness, tmp_path, name, lists=lists, pre=["only 1"]) == "BLOCKED_UNLISTED -"
    assert decide(harness, tmp_path, "ads.test", rules=["@@||ads.test^"], lists=["||ads.test^$important"],
                  pre=["only 1"]) == "ALLOWED_RULE @@||ads.test^"
    # Back with the lists: as before
    assert decide(harness, tmp_path, "ads.test", lists=lists, pre=["only 1", "only 0"]) == "BLOCKED_LIST L1"


def test_what_the_allowlist_opens_is_no_exception_with_the_lists(harness, tmp_path):
    # With the blocklists the rules for the phone's services hold as well, MMS is a name like any other
    assert decide(harness, tmp_path, "repo.pocketarch.eu", rules=ALLOWED,
                  lists=["||pocketarch.eu^"]) == "ALLOWED_RULE @@||repo.pocketarch.eu^"
    assert decide(harness, tmp_path, "mms.provider.test", "user/mmsd.service",
                  lists=["||provider.test^"]) == "BLOCKED_LIST L0"


def test_a_pause_lets_everything_through_an_allowlist(harness, tmp_path):
    assert decide(harness, tmp_path, "shop.test", pre=["only 1", "pause 600"]) == "UNFILTERED -"


def test_filter_off_or_paused_filters_nothing(harness, tmp_path):
    assert decide(harness, tmp_path, "ads.test", rules=["||ads.test^"],
                  pre=["enable 0"]) == "UNFILTERED -"
    assert decide(harness, tmp_path, "ads.test", rules=["||ads.test^"],
                  pre=["pause 600"]) == "UNFILTERED -"
    assert decide(harness, tmp_path, "ads.test", rules=["||ads.test^"],
                  pre=["pause -5"]) == "BLOCKED_RULE ||ads.test^"


def test_stored_rules_that_do_not_parse_are_inert(harness, tmp_path):
    # A rules file edited by hand: broken lines must neither block nor crash
    rules = ["||ads.test^$app=", "||x.test^$app=bad key", "garbage^^", "$app=app/firefox",
             "||ads.test^$app=app/firefox$important"]
    assert decide(harness, tmp_path, "ads.test", "app/firefox", rules) == "PASSED -"


# ---- Rules as the user enters them (AddRule) ----

@pytest.mark.parametrize("text,rule", [
    ("ads.test", "||ads.test^"),
    ("ADS.Test", "||ads.test^"),
    ("  ads.test  ", "||ads.test^"),
    ("https://ads.test/path?x=1", "||ads.test^"),
    ("http://ads.test:8080/", "||ads.test^"),
    ("http://user@ads.test/", "ERROR"),          # "@" reads as an exception mark
    ("bücher.test", "||xn--bcher-kva.test^"),
    ("@@||ads.test^", "@@||ads.test^"),
    ("|ads.test^", "|ads.test^"),
    ("*.ads.test", "||ads.test^"),
    ("0.0.0.0 ads.test", "|ads.test^"),
    ("||ads.test^$important", "||ads.test^$important"),
    ("||ads.test^$app=app/firefox", "||ads.test^$app=app/firefox"),
    ("ads.test$app=app/firefox", "||ads.test^$app=app/firefox"),
    ("@@||ads.test^$app=android/uid_10123", "@@||ads.test^$app=android/uid_10123"),
    ("||ads.test^$badfilter", "ERROR"),
    ("||ads.test^$app=", "ERROR"),
    ("||ads.test^$app=bad key", "ERROR"),
    ("||ads.test^$important$app=app/x", "ERROR"),
    ("||ads.test^$app=app/x$important", "ERROR"),
    ("$app=app/x", "ERROR"),
    ("", "ERROR"),
    ("   ", "ERROR"),
    ("*", "ERROR"),
    ("||*^", "ERROR"),
    ("ads.test/path", "ERROR"),
    ("javascript:alert(1)", "ERROR"),
    ("/regex/", "ERROR"),
    ("||ads*.test^", "ERROR"),
    ("10.0.0.1 mapped.test", "ERROR"),
    ("0.0.0.0 localhost", "ERROR"),
])
def test_canonical_rule(harness, text, rule):
    assert run(harness, "canon " + text) == [rule]


@pytest.mark.parametrize("text", [
    "a.test\n||b.test^", "a.test\nb.test", "||a.test^\n@@||b.test^", "a.test\r\nb.test",
    "||a.test^$app=app/x\n||b.test^", "a.test\n", "\x00a.test", "a.te\x00st",
])
def test_canonical_rule_never_carries_a_line_break(harness, text):
    # Own rules are stored one per line: a rule with a line break would smuggle in a second one
    out, = run(harness, "canonhex " + text.encode().hex())
    assert out != "LINEBREAK"


@pytest.mark.parametrize("rule,split", [
    ("||a.test^$app=app/x", "app/x ||a.test^"),
    ("||a.test^", "- ||a.test^"),
    ("||a.test^$app=", "- ||a.test^$app="),
    ("@@|a.test^$app=user/pipewire.service", "user/pipewire.service @@|a.test^"),
])
def test_app_rule_split(harness, rule, split):
    assert run(harness, "split " + rule) == [split]


@pytest.mark.parametrize("key,ok", [
    ("app/firefox", True), ("android/uid_10123", True), ("system/NetworkManager.service", True),
    ("user/session.scope", True), ("app/org.gnome.Fractal", True), ("a@b+c~d:e", True),
    ("x" * 255, True), ("x" * 256, False), ("", False), ("a b", False), ("a$b", False),
    ("app/ä", False), ("a,b", False), ("a^b", False), ("a|b", False), ("a\\b", False),
])
def test_valid_app_key(harness, key, ok):
    assert run(harness, "appkey " + key) == ["yes" if ok else "no"]


# ---- Where names may go ----

@pytest.mark.parametrize("domain,ok", [
    ("lan", True), ("LAN", True), ("home", True), ("local", True), ("internal", True),
    ("localdomain", True), ("example.com", True), ("corp.example", True),
    ("example.co.uk", True), ("a.b.co.uk", True),
    # A network that hands out a public suffix would get every such name in plain text
    ("com", False), ("de", False), ("co.uk", False), ("CO.UK", False), ("com.au", False),
    ("", False), (".", False), ("com.", False), ("lan.", False),
])
def test_usable_network_domain(harness, domain, ok):
    assert run(harness, "usable " + domain) == ["yes" if ok else "no"]


@pytest.mark.parametrize("name,local", [
    ("router", True), ("printer.local", True), ("PRINTER.LOCAL", True), ("nas.lan", True),
    ("x.home.arpa", True), ("4.3.2.10.in-addr.arpa", True), ("1.1.168.192.in-addr.arpa", True),
    ("1.20.172.in-addr.arpa", True), ("1.31.172.in-addr.arpa", True),
    ("1.15.172.in-addr.arpa", False), ("1.32.172.in-addr.arpa", False),
    ("1.1.1.1.in-addr.arpa", False), ("a.notlocal", False), ("example.com", False),
    ("1.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.8.e.f.ip6.arpa", True),
])
def test_local_names(harness, name, local):
    assert run(harness, "local " + name) == ["yes" if local else "no"]


@pytest.mark.parametrize("addr,is_self", [
    ("127.0.0.1", True), ("127.0.0.53", True), ("::1", True), ("0.0.0.0", True), ("::", True),
    ("::ffff:127.0.0.1", True), ("127.0.0.1#53", True), ("::1%lo", True),
    ("9.9.9.9", False), ("not-an-address", False), ("", False),
])
def test_server_is_self(harness, addr, is_self):
    # Our own address as an upstream would send every question back to ourselves
    assert run(harness, "self " + addr) == ["yes" if is_self else "no"]


# The Servers property takes a list only if upstream_parse() takes every entry


@pytest.mark.parametrize("spec,parsed", [
    ("9.9.9.9", "udp 9.9.9.9:53"),
    ("  9.9.9.9  ", "udp 9.9.9.9:53"),
    ("udp://9.9.9.9", "udp 9.9.9.9:53"),
    ("9.9.9.9:5353", "udp 9.9.9.9:5353"),
    ("2620:fe::fe", "udp [2620:fe::fe]:53"),
    ("[2620:fe::fe]:5353", "udp [2620:fe::fe]:5353"),
    ("tls://dns.quad9.net", "tls dns.quad9.net 853"),
    ("tls://dns.quad9.net:8853", "tls dns.quad9.net 8853"),
    ("tls://9.9.9.9", "tls 9.9.9.9 853"),
    ("https://dns.quad9.net/dns-query", "https https://dns.quad9.net/dns-query"),
    # A plain server must be an address: a name would need DNS to find DNS
    ("dns.quad9.net", "ERROR"),
    ("udp://dns.quad9.net", "ERROR"),
    # GUri and GNetworkAddress give "" as the host of these
    ("https://", "ERROR"),
    ("https:///dns-query", "ERROR"),
    ("tls://", "ERROR"),
    ("", "ERROR"),
    ("9.9.9.9:99999", "ERROR"),
])
def test_upstream_specs(harness, spec, parsed):
    assert run(harness, "upstream " + spec) == [parsed]


# ---- Who may change settings ----

@pytest.mark.parametrize("bus,result", [
    ([], "allowed"),                                     # the user of the active session
    (["bus caller 0"], "allowed"),                       # root
    (["bus caller 0", "bus session -"], "allowed"),
    (["bus caller 1002"], "denied"),                     # another user
    (["bus caller -1"], "denied"),                       # the bus does not know the sender
    (["bus session -"], "denied"),                       # nobody in front of the phone
    (["bus session badtype"], "denied"),
    (["bus suid -1"], "denied"),
    (["bus suid -2"], "denied"),
    (["bus caller 1002", "bus suid 1002", "bus groups 1002,998"], "allowed"),
    # 0.1-12: the user in front of the phone must also be an administrator (L15)
    (["bus caller 1002", "bus suid 1002", "bus groups 1002"], "denied"),
    (["bus groups none"], "denied"),
    (["bus groups -"], "denied"),                        # the bus gave no groups
    (["bus wheel -1"], "denied"),                        # no group wheel at all
    (["bus wheel 10"], "denied"),                        # 998 is not wheel here
    (["bus caller 0", "bus groups -", "bus wheel -1"], "allowed"),  # root needs neither
])
def test_check_caller(harness, bus, result):
    out = run(harness, *bus, "caller :1.42")
    assert out[-1].split()[0] == result
