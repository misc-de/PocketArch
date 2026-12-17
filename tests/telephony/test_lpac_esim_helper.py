# plinius-esim (package lpac): the helper through which GNOME Settings runs lpac with pkexec, as
# the system user plinius-esim. Which arguments each of its two names takes, what lpac gets (the
# environment, the trust store, the account through setpriv), and that only plinius-esim may use
# oFono's eUICC channel. setpriv and lpac are stand-ins that log and answer.

import json
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import PKG

HELPER = PKG / "lpac/plinius-esim"
ICCID = "8949020000012345678"


@pytest.fixture
def esim(tmp_path):
    """The helper under both names, with stand-ins for setpriv and lpac and both bundles."""
    log = tmp_path / "lpac.jsonl"
    lpac = tmp_path / "lpac"
    lpac.write_text(f"""#!/usr/bin/python3 -I
import json, os, sys
store = os.environ.get("LPAC_HTTP_TRUST_STORE")
trust = open(store).read() if store else None
mode = oct(os.stat(store).st_mode & 0o777) if store else None
dmode = oct(os.stat(os.path.dirname(store)).st_mode & 0o777) if store else None
with open({str(log)!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ), "trust": trust,
                        "mode": mode, "dmode": dmode}}) + "\\n")
print('{{"type":"lpa","payload":{{"code":0}}}}')
sys.exit(int(os.environ.get("LPAC_APDU_OFONO_MODEM", "/ril_0")[-1]) * 3)
""")
    lpac.chmod(0o755)
    setpriv = tmp_path / "setpriv"
    setpriv.write_text(f'#!/bin/bash\nwhile [ "$1" != -- ]; do echo "$1" >> "{tmp_path}/setpriv.log"; shift; done\n'
                       'shift\nexec "$@"\n')
    setpriv.chmod(0o755)
    (tmp_path / "ca.crt").write_text("SYSTEM CAS\n")
    (tmp_path / "gsma.pem").write_text("GSMA CI ROOTS\n")
    text = HELPER.read_text()
    for old, new in (("LPAC=/usr/bin/lpac", f"LPAC={lpac}"), ("SETPRIV=/usr/bin/setpriv", f"SETPRIV={setpriv}"),
                     ("SYSTEM_CA=/etc/ssl/certs/ca-certificates.crt", f"SYSTEM_CA={tmp_path}/ca.crt"),
                     ("GSMA_CI=/usr/share/lpac/gsma-ci-bundle.pem", f"GSMA_CI={tmp_path}/gsma.pem")):
        assert old in text
        text = text.replace(old, new)
    for name in ("plinius-esim-read", "plinius-esim-manage", "plinius-esim-other"):
        f = tmp_path / name
        f.write_text(text)
        f.chmod(0o755)
    tmp = tmp_path / "tmp"
    tmp.mkdir()

    class Esim:
        path = tmp_path

        def run(self, name, *args):
            env = {"PATH": os.environ["PATH"], "TMPDIR": str(tmp), "LPAC_HTTP_SSL_VERIFY": "0",
                   "LPAC_APDU": "pcsc"}
            return subprocess.run([str(tmp_path / f"plinius-esim-{name}"), *args], capture_output=True,
                                  text=True, env=env, timeout=30)

        def calls(self):
            return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

        def setpriv(self):
            return (tmp_path / "setpriv.log").read_text().split()

        def leftovers(self):
            return list(tmp.iterdir())
    return Esim()


@pytest.mark.parametrize("name, args", [
    ("read", ["/ril_0", "chip", "info"]),
    ("read", ["/ril_1", "profile", "list"]),
    ("manage", ["/ril_0", "profile", "enable", ICCID]),
    ("manage", ["/ril_0", "profile", "enable", ICCID, "1"]),
    ("manage", ["/ril_0", "profile", "disable", ICCID + "F", "1"]),
    ("manage", ["/ril_0", "profile", "delete", ICCID]),
    ("manage", ["/ril_0", "profile", "nickname", ICCID]),
    ("manage", ["/ril_0", "profile", "nickname", ICCID, "Work phone"]),
    ("manage", ["/ril_0", "profile", "download", "-a", "LPA:1$smdp.example.com$M"]),
    ("manage", ["/ril_0", "profile", "download", "-a", "LPA:1$smdp.example.com$M", "-c", "1234"]),
    ("manage", ["/ril_0", "notification", "process", "-a", "-r"]),
])
def test_takes(esim, name, args):
    r = esim.run(name, *args)
    (c,) = esim.calls()
    assert c["argv"] == args[1:]
    assert r.stdout == '{"type":"lpa","payload":{"code":0}}\n'
    # lpac's exit code is the helper's (the stand-in exits with 3 for /ril_1)
    assert r.returncode == (3 if args[0] == "/ril_1" else 0)


@pytest.mark.parametrize("name, args", [
    ("read", []),
    ("read", ["/ril_0"]),
    ("read", ["/dev/null", "chip", "info"]),
    ("read", ["/ril_10", "chip", "info"]),
    ("read", ["ril_0", "chip", "info"]),
    ("read", ["/ril_0", "chip", "info", "extra"]),
    # Reading takes no changes and no --unverified
    ("read", ["/ril_0", "profile", "enable", ICCID]),
    ("read", ["/ril_0", "profile", "delete", ICCID]),
    ("read", ["/ril_0", "notification", "process", "-a", "-r"]),
    ("read", ["/ril_0", "--unverified", "chip", "info"]),
    # Changing takes only what Settings asks for
    ("manage", ["/ril_0", "chip", "info"]),
    ("manage", ["/ril_0", "profile", "list"]),
    ("manage", ["/ril_0", "profile", "enable", "not-an-iccid"]),
    ("manage", ["/ril_0", "profile", "enable", ICCID, "0"]),
    ("manage", ["/ril_0", "profile", "enable", ICCID, "1", "2"]),
    ("manage", ["/ril_0", "profile", "delete"]),
    ("manage", ["/ril_0", "profile", "delete", "123"]),
    ("manage", ["/ril_0", "profile", "nickname", ICCID, "a", "b"]),
    ("manage", ["/ril_0", "profile", "download", "-c", "1234"]),
    ("manage", ["/ril_0", "profile", "download", "-a", "X", "-x", "1234"]),
    ("manage", ["/ril_0", "notification", "process"]),
    ("manage", ["/ril_0", "notification", "remove", "-a"]),
    ("manage", ["/ril_0", "chip", "purge"]),
    ("manage", ["/ril_0", "--unverified"]),
    ("other", ["/ril_0", "chip", "info"]),
])
def test_refuses(esim, name, args):
    r = esim.run(name, *args)
    assert r.returncode == 2
    assert r.stderr.startswith("plinius-esim: ")
    assert esim.calls() == []


def test_lpac_runs_as_plinius_esim_with_its_own_environment(esim):
    esim.run("read", "/ril_1", "chip", "info")
    (c,) = esim.calls()
    assert esim.setpriv() == ["--reuid=plinius-esim", "--regid=plinius-esim", "--clear-groups",
                              "--no-new-privs"]
    store = c["env"].pop("LPAC_HTTP_TRUST_STORE")
    # Nothing of the caller's environment (pkexec's own is cleaned anyway)
    assert c["env"] == {"LPAC_APDU": "ofono", "LPAC_APDU_OFONO_MODEM": "/ril_1",
                        "LPAC_HTTP_SSL_VERIFY": "1", "LC_ALL": "C.UTF-8", "PATH": "/usr/bin"}
    assert store.endswith("/trust.pem")
    # plinius-esim reads it through a directory others may pass but not list
    assert c["trust"] == "SYSTEM CAS\n\nGSMA CI ROOTS\n"
    assert (c["mode"], c["dmode"]) == ("0o444", "0o711")
    # and it is gone once lpac ended
    assert esim.leftovers() == []


def test_unverified_only_when_asked_and_without_a_trust_store(esim):
    esim.run("manage", "/ril_0", "--unverified", "profile", "download", "-a", "LPA:1$x$M")
    (c,) = esim.calls()
    assert c["argv"] == ["profile", "download", "-a", "LPA:1$x$M"]
    assert c["env"]["LPAC_HTTP_SSL_VERIFY"] == "0"
    assert "LPAC_HTTP_TRUST_STORE" not in c["env"]
    assert esim.leftovers() == []


def test_without_the_gsma_roots_lpac_uses_the_systems_store(esim):
    (esim.path / "gsma.pem").unlink()
    esim.run("read", "/ril_0", "chip", "info")
    (c,) = esim.calls()
    assert "LPAC_HTTP_TRUST_STORE" not in c["env"] and c["env"]["LPAC_HTTP_SSL_VERIFY"] == "1"


def test_without_system_cas_only_the_gsma_roots(esim):
    (esim.path / "ca.crt").unlink()
    esim.run("read", "/ril_0", "chip", "info")
    assert esim.calls()[0]["trust"] == "\nGSMA CI ROOTS\n"


def test_trust_store_is_removed_also_when_lpac_fails(esim):
    r = esim.run("read", "/ril_1", "profile", "list")
    assert r.returncode == 3 and esim.leftovers() == []


# ----- what the package installs -----

def test_package_installs_both_names_the_policy_the_account_and_the_bus_policy():
    pkgbuild = (PKG / "lpac/PKGBUILD").read_text()
    for line in ('install -Dm755 plinius-esim "$pkgdir/usr/lib/plinius-esim/plinius-esim-read"',
                 'install -Dm755 plinius-esim "$pkgdir/usr/lib/plinius-esim/plinius-esim-manage"',
                 'install -Dm644 org.plinius.esim.policy -t "$pkgdir/usr/share/polkit-1/actions"',
                 'install -Dm644 plinius-esim.sysusers "$pkgdir/usr/lib/sysusers.d/plinius-esim.conf"',
                 'install -Dm644 plinius-esim.conf -t "$pkgdir/usr/share/dbus-1/system.d"'):
        assert line in pkgbuild
    assert "util-linux" in pkgbuild and "polkit" in pkgbuild   # setpriv, pkexec
    assert (PKG / "lpac/plinius-esim").stat().st_mode & 0o111
    sysusers = (PKG / "lpac/plinius-esim.sysusers").read_text()
    assert [line.split()[:3] for line in sysusers.splitlines() if line and not line.startswith("#")] == [
        ["u", "plinius-esim", "-"]]


def test_policy_reads_freely_and_asks_before_a_change():
    root = ET.parse(PKG / "lpac/org.plinius.esim.policy").getroot()
    actions = {a.get("id"): a for a in root.findall("action")}
    assert set(actions) == {"org.plinius.esim.read", "org.plinius.esim.manage"}
    lang = "{http://www.w3.org/XML/1998/namespace}lang"
    for name, allow, path in (("read", "yes", "/usr/lib/plinius-esim/plinius-esim-read"),
                              ("manage", "auth_self_keep", "/usr/lib/plinius-esim/plinius-esim-manage")):
        a = actions[f"org.plinius.esim.{name}"]
        d = a.find("defaults")
        assert (d.findtext("allow_any"), d.findtext("allow_inactive"), d.findtext("allow_active")) == (
            "no", "no", allow)
        assert a.find("annotate[@key='org.freedesktop.policykit.exec.path']").text == path
        for tag in ("description", "message"):
            assert {e.get(lang) for e in a.findall(tag)} == {None, "de", "es", "fr", "it", "nl", "pl",
                                                             "pt", "ru"}


def policies(path):
    root = ET.parse(path).getroot()
    return {(p.get("user"), p.get("group")): [(a.get("send_interface"), a.get("send_member"))
                                              for a in p.findall("allow")]
            for p in root.findall("policy")}


def test_only_plinius_esim_reaches_the_euicc_channel():
    assert policies(PKG / "lpac/plinius-esim.conf") == {
        ("plinius-esim", None): [("org.ofono.Manager", "GetModems"),
                                 ("org.plinius.ofono.EuiccChannel", None)]}
    # The phone's user only finds the modems (Settings looks for the one with an eUICC)
    assert policies(PKG / "ofono-sailfish/plinius-euicc.conf") == {
        (None, "radio"): [("org.ofono.Manager", "GetModems")]}
    # and no other bus policy of ours opens it
    opened = [f.relative_to(PKG).as_posix() for f in PKG.glob("*/*.conf")
              if 'send_interface="org.plinius.ofono.EuiccChannel"' in f.read_text()]
    assert opened == ["lpac/plinius-esim.conf"]
