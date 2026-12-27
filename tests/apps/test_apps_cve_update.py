# plinius-cve-update (pkgbuilds/pocketarch-security): signature and age checks of the central
# assessments, the kernel list, matching the tracker list against the pacman database.
#
# Nothing reaches the network (urllib.request.urlopen is replaced), every path the program
# reads or writes points into tmp_path, the signing keys are throw-away keys (apps_gpgkeys).

import io
import json
import shutil
import subprocess
import sys
import urllib.error

import pytest

from apps_gpgkeys import gpg_keys  # noqa: F401  (fixture)
from conftest import PKG, load_script

SCRIPT = PKG / "pocketarch-security" / "plinius-cve-update"
needs_vercmp = pytest.mark.skipif(shutil.which("vercmp") is None, reason="no vercmp (pacman)")


@pytest.fixture(scope="module")
def mod():
    return load_script(SCRIPT)


class Response(io.BytesIO):
    """What urlopen returns: a readable body that is also a context manager."""


class FakeNet:
    """urlopen stand-in: answers by URL from a dict (bytes, or an exception to raise)."""

    def __init__(self):
        self.answers = {}
        self.calls = []

    def __call__(self, req, timeout=None):
        assert req.get_header("User-agent") == "Plinius Arch Linux"
        url = req.full_url
        self.calls.append(url)
        answer = self.answers.get(url, urllib.error.URLError("no route to host"))
        if callable(answer):
            answer = answer()
        if isinstance(answer, BaseException):
            raise answer
        return Response(answer)


def http_error(url, code):
    return urllib.error.HTTPError(url, code, "error", {}, None)


@pytest.fixture
def env(mod, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    local = tmp_path / "local"
    local.mkdir()
    for name, value in (("STATE_DIR", state), ("KEYRING", tmp_path / "plinius.gpg"),
                        ("TRUSTED", tmp_path / "trusted"), ("REVOKED", tmp_path / "revoked"),
                        ("ASSESSMENTS", tmp_path / "packaged.json"), ("PACMAN_LOCAL", local)):
        monkeypatch.setattr(mod, name, str(value))
    net = FakeNet()
    monkeypatch.setattr(mod.urllib.request, "urlopen", net)
    monkeypatch.setattr(mod, "NETWORK_RETRY_DELAY", 0)
    monkeypatch.setattr(mod, "MIN_GROUPS", 1)  # the lists here are short
    # Never the PC's own NetworkManager: not metered unless a test says so
    monkeypatch.setattr(mod, "metered", lambda: False)
    return tmp_path, net


@pytest.fixture
def signed(mod, env, gpg_keys):
    """The trusted test key installed as the repository key; returns a signing helper."""
    tmp, _net = env
    keys, trusted, attacker = gpg_keys
    (tmp / "plinius.gpg").write_bytes(keys.export(trusted))
    (tmp / "trusted").write_text(f"# repo keys\n{trusted.lower()}:4:\n")
    (tmp / "revoked").write_text("")

    class Signer:
        fpr, other = trusted, attacker

        @staticmethod
        def sign(data, by=trusted):
            return keys.sign(by, data)
    return Signer


def central(updated, **assessments):
    return json.dumps({"updated": updated, "assessments": assessments}).encode()


# --- Signature check (verify) ----------------------------------------------------------------

def test_valid_signature_is_accepted(mod, signed):
    data = central(100)
    assert mod.verify(data, signed.sign(data)) is True


def test_tampered_data_is_rejected(mod, signed):
    data = central(100, **{"CVE-1": {"status": "affected"}})
    sig = signed.sign(data)
    assert mod.verify(data.replace(b"affected", b"fixed\x00\x00\x00"), sig) is False
    assert mod.verify(data + b" ", sig) is False


def test_truncated_or_garbage_signature_is_rejected(mod, signed):
    data = central(100)
    sig = signed.sign(data)
    assert mod.verify(data, sig[: len(sig) // 2]) is False
    assert mod.verify(data, b"") is False
    assert mod.verify(data, b"\x00" * len(sig)) is False


def test_signature_by_an_untrusted_key_is_rejected_even_if_in_the_keyring(mod, signed, env, gpg_keys):
    # gpgv itself would accept any key of the keyring: the fingerprint check must refuse it
    tmp, _net = env
    keys, trusted, attacker = gpg_keys
    (tmp / "plinius.gpg").write_bytes(keys.export(trusted, attacker))
    data = central(100)
    assert mod.verify(data, signed.sign(data, by=attacker)) is False
    assert mod.verify(data, signed.sign(data)) is True


def test_revoked_key_is_rejected(mod, signed, env):
    tmp, _net = env
    (tmp / "revoked").write_text(signed.fpr + "\n")
    data = central(100)
    assert mod.verify(data, signed.sign(data)) is False


def test_no_trusted_key_or_no_keyring_rejects(mod, signed, env):
    tmp, _net = env
    data = central(100)
    sig = signed.sign(data)
    (tmp / "trusted").write_text("# empty\n")
    assert mod.verify(data, sig) is False
    (tmp / "trusted").write_text(signed.fpr + ":4:\n")
    (tmp / "plinius.gpg").unlink()
    assert mod.verify(data, sig) is False
    (tmp / "plinius.gpg").write_text("not a key\n")
    assert mod.verify(data, sig) is False


def test_fingerprints_formats(mod, tmp_path):
    f = tmp_path / "list"
    f.write_text("# comment\nabc:4:\n\nDEF\n  ghi:3:  \n")
    assert mod.fingerprints(str(f)) == {"ABC", "DEF", "GHI"}
    assert mod.fingerprints(str(tmp_path / "missing")) == set()


def test_dearmor_strips_headers_and_checksum(mod):
    armored = ("-----BEGIN PGP PUBLIC KEY BLOCK-----\nComment: test\n\n"
               "aGVsbG8g\nd29ybGQ=\n=abcd\n-----END PGP PUBLIC KEY BLOCK-----\n")
    assert mod.dearmor(armored) == b"hello world"
    with pytest.raises(StopIteration):
        mod.dearmor("no armor here")
    with pytest.raises(ValueError):
        mod.dearmor("-----BEGIN PGP X-----\n\n@@@@\n-----END PGP X-----\n")


# --- Central assessments: download, replay protection, kept copy -----------------------------

def serve_central(net, signer, data, sig=None):
    net.answers[MOD_URL] = data
    net.answers[MOD_URL + ".sig"] = signer.sign(data) if sig is None else sig


MOD_URL = "https://repo.pocketarch.eu/security/assessments.json"


def test_download_central_keeps_a_signed_list(mod, env, signed):
    tmp, net = env
    data = central(200, **{"CVE-1": {"status": "fixed", "date": "2026-11-01"}})
    serve_central(net, signed, data)
    mod.download_central()
    assert (tmp / "state" / "assessments.json").read_bytes() == data
    assert mod.load_central()["updated"] == 200


def test_download_central_refuses_a_bad_signature_and_keeps_nothing(mod, env, signed):
    tmp, net = env
    data = central(200)
    serve_central(net, signed, data, sig=signed.sign(central(201)))
    with pytest.raises(ValueError, match="signature"):
        mod.download_central()
    assert not (tmp / "state" / "assessments.json").exists()


def test_download_central_refuses_an_older_signed_list(mod, env, signed):
    # A correctly signed but old copy must not bring back outdated assessments (replay)
    tmp, net = env
    new = central(300, **{"CVE-1": {"status": "affected"}})
    serve_central(net, signed, new)
    mod.download_central()
    old = central(200, **{"CVE-1": {"status": "not_affected"}})
    serve_central(net, signed, old)
    with pytest.raises(ValueError, match="older"):
        mod.download_central()
    assert (tmp / "state" / "assessments.json").read_bytes() == new


def test_download_central_same_time_is_not_rewritten(mod, env, signed):
    tmp, net = env
    first = central(300)
    serve_central(net, signed, first)
    mod.download_central()
    serve_central(net, signed, central(300, **{"CVE-9": {"status": "fixed"}}))
    mod.download_central()
    assert (tmp / "state" / "assessments.json").read_bytes() == first


@pytest.mark.parametrize("payload", [b'{"assessments": {}}', b'{"updated": "300"}', b"[1, 2]",
                                     b'{"updated": 3.5}'])
def test_download_central_needs_an_integer_publication_time(mod, env, signed, payload):
    tmp, net = env
    serve_central(net, signed, payload)
    with pytest.raises(ValueError):
        mod.download_central()
    assert not (tmp / "state" / "assessments.json").exists()


def test_download_central_refuses_signed_non_json(mod, env, signed):
    tmp, net = env
    serve_central(net, signed, b"\xff not json")
    with pytest.raises(ValueError):
        mod.download_central()
    assert not (tmp / "state" / "assessments.json").exists()


def test_fetch_cuts_off_oversized_answers(mod, env, monkeypatch):
    _tmp, net = env
    monkeypatch.setattr(mod, "CENTRAL_LIMIT", 10)
    net.answers["https://x/a"] = b"x" * 11
    with pytest.raises(ValueError, match="larger"):
        mod.fetch("https://x/a", 10)
    net.answers["https://x/b"] = b"x" * 10
    assert mod.fetch("https://x/b", 10) == b"x" * 10


def test_kept_central_copy_is_checked_again_when_read(mod, env, signed):
    tmp, net = env
    data = central(300, **{"CVE-1": {"status": "not_affected"}})
    serve_central(net, signed, data)
    mod.download_central()
    assert mod.load_central() is not None
    # Someone with write access to the state directory changes the kept copy
    (tmp / "state" / "assessments.json").write_bytes(data.replace(b"300", b"999"))
    assert mod.load_central() is None
    (tmp / "state" / "assessments.json.sig").unlink()
    assert mod.load_central() is None


def test_a_tampered_kept_copy_does_not_block_a_valid_download(mod, env, signed):
    tmp, net = env
    (tmp / "state" / "assessments.json").write_bytes(central(10 ** 12))
    (tmp / "state" / "assessments.json.sig").write_bytes(b"junk")
    data = central(300)
    serve_central(net, signed, data)
    mod.download_central()
    assert (tmp / "state" / "assessments.json").read_bytes() == data


# --- Assessments: parsing and merging --------------------------------------------------------

def test_parse_assessments_keeps_only_valid_entries(mod):
    data = {"assessments": {"CVE-1": {"status": "fixed"}, "CVE-2": {"status": "bogus"},
                            "CVE-3": "fixed", "AVG-4": {"status": "mitigated"}},
            "extra": [{"cve": "CVE-5", "status": "affected"}, {"status": "affected"},
                      {"cve": "CVE-6", "status": "nope"}, "junk"]}
    assessments, extra = mod.parse_assessments(data)
    assert set(assessments) == {"CVE-1", "AVG-4"}
    assert set(extra) == {"CVE-5"}
    assert mod.parse_assessments([1]) == ({}, {})
    assert mod.parse_assessments({"assessments": [], "extra": {}}) == ({}, {})


def test_merge_later_date_wins_central_on_tie(mod):
    packaged = {"assessments": {
        "CVE-1": {"status": "affected", "date": "2026-11-05"},
        "CVE-2": {"status": "affected", "date": "2026-11-01"},
        "CVE-3": {"status": "affected", "date": "2026-11-01"},
        "CVE-4": {"status": "affected", "date": "2026-11-01"}}}
    central_ = {"assessments": {
        "CVE-1": {"status": "fixed", "date": "2026-11-01"},
        "CVE-2": {"status": "fixed", "date": "2026-11-02"},
        "CVE-3": {"status": "fixed", "date": "2026-11-01"},
        "CVE-5": {"status": "mitigated"}},
        "extra": [{"cve": "CVE-9", "status": "affected"}]}
    assessments, extra = mod.merge_assessments(packaged, central_)
    assert {k: v["status"] for k, v in assessments.items()} == {
        "CVE-1": "affected", "CVE-2": "fixed", "CVE-3": "fixed", "CVE-4": "affected",
        "CVE-5": "mitigated"}
    assert [e["cve"] for e in extra] == ["CVE-9"]
    assert mod.merge_assessments(None, None) == ({}, [])


# --- Matching the tracker against installed packages -----------------------------------------

def write_desc(local, name, version, provides=(), replaces=()):
    d = local / f"{name}-{version}"
    d.mkdir()
    text = f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n"
    if provides:
        text += "%PROVIDES%\n" + "\n".join(provides) + "\n\n"
    if replaces:
        text += "%REPLACES%\n" + "\n".join(replaces) + "\n\n"
    (d / "desc").write_text(text)


def test_installed_packages_reads_versions_and_provides(mod, env):
    tmp, _net = env
    local = tmp / "local"
    write_desc(local, "openssl", "3.5.0-1")
    write_desc(local, "pocketarch-phosh", "0.57.0-98", provides=["phosh=0.57.0", "libphosh.so=0-64"])
    write_desc(local, "foo-git", "1.0-1", provides=["foo"], replaces=["oldfoo"])
    (local / "ALPM_DB_VERSION").write_text("9\n")  # a file, not a package directory
    (local / "broken").mkdir()                       # no desc
    versions, provides = mod.installed_packages()
    assert versions == {"openssl": "3.5.0-1", "pocketarch-phosh": "0.57.0-98", "foo-git": "1.0-1"}
    assert provides["phosh"] == ("pocketarch-phosh", "0.57.0")
    assert provides["foo"] == ("foo-git", "1.0-1")
    assert provides["oldfoo"] == ("foo-git", "1.0-1")


TRACKER = [
    {"name": "AVG-1", "packages": ["openssl"], "status": "Vulnerable", "fixed": "3.5.1-1",
     "affected": "3.5.0-1", "issues": ["CVE-A", "CVE-B"], "severity": "High", "type": "dos"},
    {"name": "AVG-2", "packages": ["openssl"], "status": "Fixed", "fixed": "3.4.0-1",
     "issues": ["CVE-OLD"]},
    {"name": "AVG-3", "packages": ["phosh"], "status": "Vulnerable", "fixed": "0.58.0-1",
     "issues": ["CVE-P"]},
    {"name": "AVG-4", "packages": ["vim"], "status": "Vulnerable", "fixed": None,
     "issues": ["CVE-V"]},
    {"name": "AVG-5", "packages": ["openssl"], "status": "Not affected", "issues": ["CVE-N"]},
    {"name": "AVG-6", "packages": ["openssl"], "status": "Vulnerable", "fixed": None,
     "issues": ["CVE-G1", "CVE-G2"]},
]


@needs_vercmp
def test_match_lists_unfixed_issues_of_installed_and_provided_packages(mod):
    versions = {"openssl": "3.5.0-1", "pocketarch-phosh": "0.57.0-98"}
    provides = {"phosh": ("pocketarch-phosh", "0.57.0")}
    assessments = {"CVE-B": {"status": "not_affected"}, "AVG-6": {"status": "fixed"},
                   "CVE-A": {"status": "mitigated", "note": "n"}}
    issues = mod.match(TRACKER, versions, provides, assessments)
    by_cve = {i["cve"]: i for i in issues}
    # CVE-OLD fixed by the installed version, CVE-B and AVG-6 assessed harmless, vim missing,
    # AVG-5 not affected
    assert set(by_cve) == {"CVE-A", "CVE-P"}
    assert by_cve["CVE-A"]["assessment"]["status"] == "mitigated"
    assert by_cve["CVE-P"]["package"] == "pocketarch-phosh"
    assert by_cve["CVE-P"]["installed"] == "0.57.0"


@needs_vercmp
def test_match_uses_pacman_version_order(mod):
    group = [{"name": "AVG-1", "packages": ["p"], "status": "Vulnerable", "fixed": "1:1.0-1",
              "issues": ["CVE-E"]}]
    # An epoch beats any version without one; 1.10 is newer than 1.9
    assert [i["cve"] for i in mod.match(group, {"p": "9.9-1"}, {}, {})] == ["CVE-E"]
    assert mod.match(group, {"p": "1:1.0-1"}, {}, {}) == []
    group[0]["fixed"] = "1.10-1"
    assert len(mod.match(group, {"p": "1.9-1"}, {}, {})) == 1
    assert mod.match(group, {"p": "1.10-2"}, {}, {}) == []


# --- Kernel list ------------------------------------------------------------------------------

def test_version_numbers_and_fixed_by_version(mod):
    assert mod.version_numbers("6.1.192-plinius4") == (6, 1, 192)
    assert mod.version_numbers("6.1.rc1") == (6, 1)
    assert mod.version_numbers(None) == ()
    assert mod.fixed_by_version("6.1.192", "6.1.190") is True
    assert mod.fixed_by_version("6.1.192", "6.1.192") is True
    assert mod.fixed_by_version("6.1.192", "6.1.193") is False
    # Another branch says nothing about this one
    assert mod.fixed_by_version("6.1.192", "6.6.10") is False
    assert mod.fixed_by_version("6.1.192", "5.15.200") is False
    assert mod.fixed_by_version("6.1.192", "6.1") is False
    assert mod.fixed_by_version("6.1.192", None) is False


def test_plinius_release(mod):
    assert mod.plinius_release("6.1.194-plinius2") == ((6, 1, 194), 2)
    assert mod.plinius_release("6.1.194-plinius112") == ((6, 1, 194), 112)
    # Not one of ours, or not a whole release
    assert mod.plinius_release("6.1.145-android14-11") is None
    assert mod.plinius_release("6.1.194") is None
    assert mod.plinius_release("6.1-plinius2") is None
    assert mod.plinius_release("6.1.194-plinius2-extra") is None
    assert mod.plinius_release(None) is None


@pytest.mark.parametrize("release, fixed_release, fixed", [
    ("6.1.194-plinius2", "6.1.194-plinius2", True),
    ("6.1.194-plinius3", "6.1.194-plinius2", True),
    ("6.1.195-plinius1", "6.1.194-plinius2", True),     # a later version of ours keeps it
    ("6.1.194-plinius1", "6.1.194-plinius2", False),
    ("6.1.193-plinius111", "6.1.194-plinius2", False),
    ("6.6.10-plinius9", "6.1.194-plinius2", False),     # another branch
    ("6.1.200-android14", "6.1.194-plinius2", False),   # not our kernel
    ("6.1.194-plinius2", "6.1.194", False),             # no release of ours named
    ("6.1.194-plinius2", None, False),
    (None, "6.1.194-plinius2", False),
])
def test_fixed_in_release(mod, release, fixed_release, fixed):
    assert mod.fixed_in_release(release, fixed_release) is fixed


def test_kernel_issues_fixed_release(mod):
    data = kernel_list([{"cve": "CVE-1", "score": 8.0}, {"cve": "CVE-2", "score": 8.0}])
    assessments = {"CVE-1": {"status": "affected", "fixed_release": "6.1.194-plinius2"},
                   "CVE-2": {"status": "mitigated"}}
    listed, summary = mod.kernel_issues(data, "6.1.194", assessments, set(), "6.1.194-plinius2")
    assert [i["cve"] for i in listed] == ["CVE-2"] and summary["assessed_harmless"] == 1
    # The revision before the fix, and a caller that names no release, still list it
    listed, _ = mod.kernel_issues(data, "6.1.194", assessments, set(), "6.1.194-plinius1")
    assert [i["cve"] for i in listed] == ["CVE-1", "CVE-2"]
    listed, _ = mod.kernel_issues(data, "6.1.194", assessments, set())
    assert [i["cve"] for i in listed] == ["CVE-1", "CVE-2"]


def kernel_list(issues, release="6.1.192-plinius4", generated=1000, **extra):
    return {"version": 1, "release": release, "generated": generated, "issues": issues, **extra}


def test_kernel_issues_scoring_and_assessments(mod):
    data = kernel_list([
        {"cve": "CVE-HIGH", "score": 7.8, "cvss": "CVSS:3.1/AV:L/AC:L", "title": "t",
         "branch_fixed": True, "fixed": "6.1.200"},
        {"cve": "CVE-CRIT", "score": 9.8, "cvss": "CVSS:3.1/AV:N/AC:L"},
        {"cve": "CVE-LOW", "score": 5.5},
        {"cve": "CVE-NOSCORE", "score": "high"},
        {"cve": "CVE-HIDDEN", "score": 9.0},
        {"cve": "CVE-SKIP", "score": 9.0},
        {"cve": "CVE-NEWER", "score": 9.0, "fixed": "6.6.5"},
        {"cve": "CVE-NEWER-ASSESSED", "score": 8.0, "fixed": "6.6.5"},
        "junk", {"score": 9.0}, {"cve": 5},
    ], counts={"affected": 900, "built": 300})
    assessments = {"CVE-HIDDEN": {"status": "not_affected"},
                   "CVE-NEWER-ASSESSED": {"status": "affected"}}
    listed, summary = mod.kernel_issues(data, "6.1.192", assessments, {"CVE-SKIP"})
    by_cve = {i["cve"]: i for i in listed}
    assert set(by_cve) == {"CVE-HIGH", "CVE-CRIT", "CVE-NEWER-ASSESSED"}
    assert by_cve["CVE-CRIT"]["severity"] == "Critical"
    assert by_cve["CVE-CRIT"]["type"] == "remote"
    assert by_cve["CVE-HIGH"]["severity"] == "High"
    assert by_cve["CVE-HIGH"]["type"] == "local"
    assert by_cve["CVE-HIGH"]["fixed"] == "6.1.200"
    assert by_cve["CVE-NEWER-ASSESSED"]["fixed"] == "6.6.5 (not in the 6.1 branch)"
    assert summary == {"generated": 1000, "affected": 900, "built": 300, "listed": 3,
                       "other": 2, "assessed_harmless": 1, "not_in_branch": 1}


def test_valid_kernel_cves(mod):
    good = kernel_list([])
    assert mod.valid_kernel_cves(good, "6.1.192-plinius4")
    assert not mod.valid_kernel_cves(good, "6.1.193-plinius4")
    assert not mod.valid_kernel_cves({**good, "version": 2}, "6.1.192-plinius4")
    assert not mod.valid_kernel_cves({**good, "generated": "1000"}, "6.1.192-plinius4")
    assert not mod.valid_kernel_cves({**good, "issues": {}}, "6.1.192-plinius4")
    assert not mod.valid_kernel_cves([good], "6.1.192-plinius4")


def test_kernel_list_from_the_future_is_refused(mod):
    # Every real list after it would be "older than the kept one"
    soon = int(mod.time.time()) + 3600
    assert mod.valid_kernel_cves(kernel_list([], generated=soon), "6.1.192-plinius4")
    assert not mod.valid_kernel_cves(kernel_list([], generated=soon + 2 * 86400), "6.1.192-plinius4")
    assert not mod.valid_kernel_cves(kernel_list([], generated=True), "6.1.192-plinius4")


@pytest.mark.parametrize("issue, ok", [
    ({"cve": "CVE-2026-1", "score": 7.8, "title": "t", "fixed": "6.1.200", "branch_fixed": True, "cvss": "CVSS:3.1/AV:L"}, True),
    ({"cve": "CVE-2026-1", "score": None, "title": "", "fixed": None, "branch_fixed": False, "cvss": None}, True),
    ({"cve": "CVE-2026-1", "score": 11}, False),
    ({"cve": "CVE-2026-1", "score": float("nan")}, False),
    ({"cve": "CVE-2026-1", "score": True}, False),
    ({"cve": "CVE-2026-1", "score": "9"}, False),
    ({"cve": "CVE-2026-1", "title": "x" * 1001}, False),
    ({"cve": "CVE-2026-1", "fixed": ["6.1.1"]}, False),
    ({"cve": "CVE-2026-1", "branch_fixed": "no"}, False),
    ({"cve": "<b>CVE-2026-1</b>"}, False),
    ({"score": 9.0}, False),
    ("junk", False),
])
def test_valid_kernel_issue(mod, issue, ok):
    assert mod.valid_kernel_issue(issue) is ok


def kernel_url(release):
    return "https://repo.pocketarch.eu/security/kernel/" + release + ".json"


def test_download_kernel_cves_quotes_the_release_and_refuses_older_lists(mod, env):
    tmp, net = env
    release = "6.1.192+/x"
    url = kernel_url("6.1.192%2B%2Fx")
    net.answers[url] = json.dumps(kernel_list([{"cve": "CVE-W"}], release=release, generated=2000)).encode()
    mod.download_kernel_cves(release)
    assert net.calls == [url]
    assert mod.load_kernel_cves(release)["generated"] == 2000
    net.answers[url] = json.dumps(kernel_list([{"cve": "CVE-X"}], release=release,
                                              generated=1999)).encode()
    with pytest.raises(ValueError, match="older"):
        mod.download_kernel_cves(release)
    assert mod.load_kernel_cves(release)["issues"] == [{"cve": "CVE-W"}]
    # A list for another release is not taken
    net.answers[url] = json.dumps(kernel_list([], release="other", generated=3000)).encode()
    with pytest.raises(ValueError, match="unexpected"):
        mod.download_kernel_cves(release)


def test_a_new_kernel_list_does_not_hide_what_the_kept_one_listed(mod, env):
    tmp, net = env
    url = kernel_url("6.1.192-plinius4")

    def serve(generated, *issues):
        net.answers[url] = json.dumps(kernel_list(list(issues), generated=generated)).encode()
    a = {"cve": "CVE-A", "score": 7.8, "fixed": "6.1.200", "branch_fixed": True}
    b = {"cve": "CVE-B", "score": 9.8, "fixed": None}
    c = {"cve": "CVE-C", "score": 7.1}
    serve(1000, a, b, c)
    mod.download_kernel_cves("6.1.192-plinius4")
    # Left out, a lower score, "only fixed in a newer branch"; a new issue comes in
    d = {"cve": "CVE-D", "score": 8.0}
    serve(2000, dict(b, score=1.0), dict(c, fixed="6.6.5", branch_fixed=False), d)
    mod.download_kernel_cves("6.1.192-plinius4")
    kept = mod.load_kernel_cves("6.1.192-plinius4")
    assert kept["generated"] == 2000
    listed, _summary = mod.kernel_issues(kept, "6.1.192", {}, set())
    assert {i["cve"] for i in listed} == {"CVE-A", "CVE-B", "CVE-C", "CVE-D"}
    # Corrections that leave it listed are taken; a signed assessment still ends it
    serve(3000, dict(a, score=8.8, fixed="6.1.201"))
    mod.download_kernel_cves("6.1.192-plinius4")
    kept = mod.load_kernel_cves("6.1.192-plinius4")
    listed, _summary = mod.kernel_issues(kept, "6.1.192", {"CVE-B": {"status": "not_affected"}}, set())
    by_cve = {i["cve"]: i for i in listed}
    assert set(by_cve) == {"CVE-A", "CVE-C", "CVE-D"} and by_cve["CVE-A"]["fixed"] == "6.1.201"


@pytest.mark.parametrize("issues, message", [([], "without issues"), (["junk", {"cve": 1}], "without issues"),
                                             ([{"cve": f"CVE-{n}"} for n in range(6)], "more than 5")])
def test_an_empty_or_endless_kernel_list_is_refused(mod, env, monkeypatch, issues, message):
    monkeypatch.setattr(mod, "KERNEL_MAX_ISSUES", 5)
    _tmp, net = env
    release = "6.1.192-plinius4"
    net.answers[kernel_url(release)] = json.dumps(kernel_list(issues)).encode()
    with pytest.raises(ValueError, match=message):
        mod.download_kernel_cves(release)
    assert mod.load_kernel_cves(release) is None


# --- The tracker list -----------------------------------------------------------------------------

GROUP = {"name": "AVG-1", "packages": ["openssl"], "status": "Vulnerable", "severity": "High", "type": "dos",
         "affected": "3.5.0-1", "fixed": None, "ticket": None, "issues": ["CVE-2026-1"], "advisories": []}


@pytest.mark.parametrize("change, ok", [
    ({}, True), ({"fixed": "1:3.5.1+r2.g12ab-1"}, True), ({"severity": None}, True),
    ({"name": "x"}, False), ({"name": None}, False), ({"packages": []}, False), ({"packages": "openssl"}, False),
    ({"packages": ["-S"]}, False), ({"packages": [["openssl"]]}, False), ({"issues": ["<a href=x>"]}, False),
    ({"issues": None}, False), ({"fixed": "--help"}, False), ({"fixed": 3}, False), ({"affected": "1 2"}, False),
    ({"status": "x" * 65}, False), ({"type": {}}, False), ({"packages": ["p"] * 501}, False),
])
def test_valid_group(mod, change, ok):
    assert bool(mod.valid_group({**GROUP, **change})) is ok


def test_valid_groups_drops_what_is_malformed(mod):
    assert mod.valid_groups([GROUP, "junk", None, {**GROUP, "name": "AVG-2", "issues": [1]}]) == [GROUP]


@needs_vercmp
def test_merge_tracker_takes_additions_and_keeps_the_rest(mod):
    gone = {**GROUP, "name": "AVG-2"}
    fixed = {**GROUP, "name": "AVG-3", "fixed": "3.6.0-1"}
    harmless = {**GROUP, "name": "AVG-4", "status": "Not affected"}
    new = [{**GROUP, "status": "Not affected", "packages": ["vim"], "issues": ["CVE-2026-2"]},
           {**fixed, "fixed": "3.4.0-1"}, {**harmless, "severity": "Low"}, {**GROUP, "name": "AVG-5"}]
    merged = {g["name"]: g for g in mod.merge_tracker([GROUP, gone, fixed, harmless], new)}
    assert set(merged) == {"AVG-1", "AVG-2", "AVG-3", "AVG-4", "AVG-5"}
    assert merged["AVG-1"]["status"] == "Vulnerable"
    assert merged["AVG-1"]["packages"] == ["vim", "openssl"]
    assert merged["AVG-1"]["issues"] == ["CVE-2026-2", "CVE-2026-1"]
    assert merged["AVG-2"] == gone and merged["AVG-3"]["fixed"] == "3.6.0-1"
    assert merged["AVG-4"] == {**harmless, "severity": "Low"}
    # Upwards, and from "no fix known" to one, is a correction
    assert mod.merge_tracker([fixed], [{**fixed, "fixed": "3.6.1-1"}])[0]["fixed"] == "3.6.1-1"
    assert mod.merge_tracker([GROUP], [{**GROUP, "fixed": "3.6.1-1"}])[0]["fixed"] == "3.6.1-1"


def test_tracker_list_sizes(mod, env, monkeypatch):
    _tmp, net = env
    net.answers[TRACKER_URL] = json.dumps([{**GROUP, "name": f"AVG-{n}"} for n in range(20)]).encode()
    monkeypatch.setattr(mod, "MIN_GROUPS", 21)
    with pytest.raises(ValueError, match="only 20 usable groups"):
        mod.download()
    monkeypatch.setattr(mod, "MIN_GROUPS", 1)
    monkeypatch.setattr(mod, "MAX_GROUPS", 19)
    with pytest.raises(ValueError, match="more than 19 groups"):
        mod.download()
    monkeypatch.setattr(mod, "TRACKER_LIMIT", 500)
    with pytest.raises(ValueError, match="larger than 500 bytes"):
        mod.download()
    assert mod.load_tracker() == (None, None)


def test_the_tracker_s_real_size_passes(mod):
    # 2444 groups in December 2026
    fresh = load_script(SCRIPT, "cve_update_sizes")
    assert fresh.MIN_GROUPS < 2444 < fresh.MAX_GROUPS


def test_network_error_classification(mod):
    assert mod.network_error(urllib.error.URLError("x"))
    assert mod.network_error(TimeoutError())
    assert mod.network_error(ConnectionResetError())
    assert not mod.network_error(http_error("u", 404))
    assert not mod.network_error(ValueError("bad json"))


# --- main: the whole run ---------------------------------------------------------------------

TRACKER_URL = "https://repo.pocketarch.eu/security/arch/issues.json"
RELEASE = "6.1.192-plinius4"


@pytest.fixture
def run(mod, env, monkeypatch):
    tmp, net = env
    monkeypatch.setattr(mod, "kernel_info", lambda: {"release": RELEASE, "security_patch": None,
                                                     "vendor_security_patch": None})
    monkeypatch.setattr(mod, "boot_id", lambda: "boot-1")
    write_desc(tmp / "local", "openssl", "3.5.0-1")

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["plinius-cve-update", *args])
        assert mod.main() == 0
        return json.loads((tmp / "state" / "cve.json").read_text())
    return run


@needs_vercmp
def test_main_full_run(mod, env, signed, run):
    tmp, net = env
    net.answers[TRACKER_URL] = json.dumps(TRACKER).encode()
    serve_central(net, signed, json.dumps({
        "updated": 500,
        "assessments": {"CVE-B": {"status": "not_affected", "date": "2026-11-10"},
                        "CVE-K7": {"status": "affected", "fixed_release": "6.1.190-plinius9"},
                        "CVE-K8": {"status": "affected", "fixed_release": "6.1.192-plinius5"}},
        "extra": [
            {"cve": "CVE-K1", "package": "kernel", "status": "affected", "fixed": "6.1.190"},
            {"cve": "CVE-K2", "package": "kernel", "status": "mitigated", "fixed": "6.1.199",
             "severity": "High"},
            {"cve": "CVE-K3", "package": "kernel", "status": "fixed"},
            {"cve": "CVE-K5", "package": "kernel", "status": "affected",
             "fixed_release": "6.1.192-plinius4"},
            {"cve": "CVE-K6", "package": "kernel", "status": "affected",
             "fixed_release": "6.1.192-plinius5"},
            {"cve": "CVE-F1", "package": "Mali GPU driver", "installed": "r44p1",
             "status": "affected", "fixed": "r56p1"}]}).encode())
    net.answers[kernel_url(RELEASE)] = json.dumps(kernel_list([
        {"cve": "CVE-K2", "score": 9.9}, {"cve": "CVE-K4", "score": 7.0},
        {"cve": "CVE-K7", "score": 8.0}, {"cve": "CVE-K8", "score": 8.0}])).encode()
    (tmp / "packaged.json").write_text(json.dumps(
        {"assessments": {"CVE-B": {"status": "affected", "date": "2026-11-01"}}}))
    result = run()
    assert result["error"] is None and result["kernel"]["cves_error"] is None
    assert result["assessments_updated"] == 500
    cves = {i["cve"] for i in result["issues"]}
    # CVE-K1 is fixed by the running version, CVE-K3 assessed fixed, CVE-K5 by the running
    # release of plinius-kernel, CVE-B by the newer central; CVE-K6 needs a later revision
    assert cves == {"CVE-A", "CVE-G1", "CVE-G2", "CVE-K2", "CVE-K6", "CVE-F1"}
    # A part of the firmware, no pacman package: its version comes from the entry
    f1 = next(i for i in result["issues"] if i["cve"] == "CVE-F1")
    assert f1["package"] == "Mali GPU driver" and f1["installed"] == "r44p1"
    k2 = next(i for i in result["issues"] if i["cve"] == "CVE-K2")
    assert k2["installed"] == "6.1.192" and k2["assessment"]["status"] == "mitigated"
    # CVE-K2 is in "issues" through its extra entry, not twice; CVE-K7 is fixed in an earlier
    # release of ours, CVE-K8 only in a later one
    assert [i["cve"] for i in result["kernel"]["cves"]["issues"]] == ["CVE-K4", "CVE-K8"]
    assert result["kernel"]["cves"]["assessed_harmless"] == 1
    assert not (tmp / "state" / "kernel-unlisted").exists()


@needs_vercmp
def test_extra_entry_only_with_the_hardware_it_requires(mod, env, run):
    """A GPU driver's issue is none on a phone with another GPU (Mali on a Qualcomm phone)"""
    tmp, net = env
    net.answers[TRACKER_URL] = json.dumps(TRACKER).encode()
    (tmp / "mali0").mkdir()
    (tmp / "packaged.json").write_text(json.dumps({"extra": [
        {"cve": "CVE-F1", "package": "Mali GPU driver", "installed": "r44p1", "status": "affected",
         "requires": str(tmp / "mali0")},
        {"cve": "CVE-F2", "package": "Mali GPU driver", "installed": "r44p1", "status": "affected",
         "requires": str(tmp / "kgsl-is-here-instead")},
        {"cve": "CVE-F3", "package": "Mali GPU driver", "installed": "r44p1", "status": "affected"}]}))
    cves = {i["cve"] for i in run()["issues"]}
    assert {"CVE-F1", "CVE-F3"} <= cves and "CVE-F2" not in cves


def test_packaged_mali_entry_requires_a_mali_gpu():
    data = json.loads((PKG / "pocketarch-security" / "assessments.json").read_text())
    (mali,) = [e for e in data["extra"] if e["package"] == "Mali GPU driver"]
    assert mali["requires"] == "/sys/class/misc/mali0"


def shown(result):
    return {i["cve"] for i in result["issues"]}


@needs_vercmp
@pytest.mark.parametrize("change", [
    None,                                       # the group is left out
    {"status": "Not affected"},
    {"fixed": "3.0.0-1", "status": "Fixed"},    # "fixed" before the installed version
    {"fixed": "3.5.0-1", "status": "Fixed"},
    {"packages": ["vim"]},
    {"issues": ["CVE-OTHER"]},
])
def test_main_a_cleaned_tracker_list_hides_nothing_known(mod, env, run, change):
    tmp, net = env
    net.answers[TRACKER_URL] = json.dumps(TRACKER).encode()
    before = run()
    assert {"CVE-A", "CVE-B", "CVE-G1", "CVE-G2"} == shown(before)
    cleaned = [{**g, **change} if g["name"] in ("AVG-1", "AVG-6") else g for g in TRACKER
               if change is not None or g["name"] not in ("AVG-1", "AVG-6")]
    net.answers[TRACKER_URL] = json.dumps(cleaned).encode()
    for _ in range(2):  # not only in the first run after it
        assert shown(before) <= shown(run())
    assert shown(before) <= shown(run("--offline"))


@needs_vercmp
def test_main_an_empty_tracker_list_is_an_error_and_keeps_the_old_one(mod, env, run):
    _tmp, net = env
    net.answers[TRACKER_URL] = json.dumps(TRACKER).encode()
    before = run()
    net.answers[TRACKER_URL] = b"[]"
    after = run()
    assert "only 0 usable groups" in after["error"] and shown(after) == shown(before)


@needs_vercmp
def test_main_an_update_or_an_assessment_ends_an_issue(mod, env, run):
    tmp, net = env
    net.answers[TRACKER_URL] = json.dumps(TRACKER).encode()
    assert {"CVE-G1", "CVE-G2", "CVE-A"} <= shown(run())

    def install(version):
        shutil.rmtree(tmp / "local")
        (tmp / "local").mkdir()
        write_desc(tmp / "local", "openssl", version)
    # The update brought the fix before the tracker knew: still listed
    install("3.5.1-1")
    result = run()
    assert shown(result) == {"CVE-G1", "CVE-G2"}
    assert {i["installed"] for i in result["issues"]} == {"3.5.1-1"}
    assert {i["listed_at"] for i in result["issues"]} == {"3.5.0-1"}
    # Now it does: gone, the package has changed since the issue was listed
    net.answers[TRACKER_URL] = json.dumps(
        [{**g, "fixed": "3.5.1-1", "status": "Fixed"} if g["name"] == "AVG-6" else g for g in TRACKER]).encode()
    assert shown(run()) == set()


@needs_vercmp
def test_still_open_ends_with_the_package_or_a_signed_word(mod):
    last = {("CVE-1", "phosh-x"): {"cve": "CVE-1", "package": "phosh-x", "group": "AVG-1", "installed": "1.0",
                                   "fixed": None, "assessment": None}}
    provides = {"phosh": ("phosh-x", "1.0")}
    kept = mod.still_open([], last, {"phosh-x": "1.0-3"}, provides, {})
    assert [i["cve"] for i in kept] == ["CVE-1"]
    assert mod.still_open([], last, {"phosh-x": "1.0-3"}, provides, {"AVG-1": {"status": "mitigated"}})[0][
        "assessment"] == {"status": "mitigated"}
    for name in ("CVE-1", "AVG-1"):
        assert mod.still_open([], last, {"phosh-x": "1.0-3"}, provides, {name: {"status": "not_affected"}}) == []
    assert mod.still_open([], last, {"phosh-x": "1.1-1"}, {"phosh": ("phosh-x", "1.1")}, {}) == []
    assert mod.still_open([], last, {}, {}, {}) == []


def test_last_issues_of_an_unusable_result(mod, env):
    tmp, _net = env
    assert mod.last_issues() == {}
    for text in ("x", "[]", '{"issues": [1]}', '{"issues": [{"group": "AVG-1"}]}'):
        (tmp / "state" / "cve.json").write_text(text)
        assert mod.last_issues() == {}


@needs_vercmp
def test_main_offline_uses_kept_data_and_never_downloads(mod, env, run):
    tmp, net = env
    result = run("--offline")
    assert net.calls == []
    assert result["error"] == "no tracker data yet" and result["issues"] == []
    (tmp / "state" / "arch-issues.json").write_text(json.dumps({"downloaded": 42, "issues": TRACKER}))
    result = run("--offline")
    assert net.calls == []
    assert result["downloaded"] == 42 and result["error"] is None
    assert "CVE-A" in {i["cve"] for i in result["issues"]}


@needs_vercmp
@pytest.mark.parametrize("age, downloads", [
    (60, False),                      # downloaded a minute ago: kept
    (24 * 3600 - 1, False),
    (24 * 3600, True),                # a day: again
    (-3600, True),                    # stamp from the future (clock was wrong): again
    (None, True),                     # nothing kept yet
])
def test_main_on_a_metered_connection_downloads_once_a_day(mod, env, run, monkeypatch, capsys, age, downloads):
    tmp, net = env
    monkeypatch.setattr(mod, "metered", lambda: True)
    now = mod.time.time()
    if age is not None:
        (tmp / "state" / "arch-issues.json").write_text(
            json.dumps({"downloaded": int(now - age), "issues": TRACKER}))
    net.answers[TRACKER_URL] = json.dumps(TRACKER).encode()
    result = run()
    assert (TRACKER_URL in net.calls) == downloads
    assert (MOD_URL in net.calls) == downloads
    assert (kernel_url(RELEASE) in net.calls) == downloads
    assert ("metered connection" in capsys.readouterr().out) != downloads
    assert "CVE-A" in {i["cve"] for i in result["issues"]}


@needs_vercmp
def test_main_not_metered_downloads_every_run(mod, env, run):
    tmp, net = env
    (tmp / "state" / "arch-issues.json").write_text(
        json.dumps({"downloaded": int(mod.time.time()) - 60, "issues": TRACKER}))
    run()
    assert TRACKER_URL in net.calls


class Busctl:
    def __init__(self, stdout="", returncode=0, error=None):
        self.stdout, self.returncode, self.error, self.args = stdout, returncode, error, None

    def __call__(self, args, **kwargs):
        self.args = args
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(args, self.returncode, self.stdout, "")


@pytest.mark.parametrize("stdout, code, error, expected", [
    ("u 1\n", 0, None, True),
    ("u 3\n", 0, None, True),         # guessed yes: mobile data
    ("u 2\n", 0, None, False),
    ("u 4\n", 0, None, False),        # guessed no: Wi-Fi
    ("u 0\n", 0, None, False),
    ("", 1, None, False),             # NetworkManager not running
    ("", 0, FileNotFoundError(), False),
    ("", 0, subprocess.TimeoutExpired("busctl", 10), False),
])
def test_metered_asks_networkmanager(mod, monkeypatch, stdout, code, error, expected):
    fake = Busctl(stdout, code, error)
    monkeypatch.setattr(mod.subprocess, "run", fake)
    assert mod.metered() is expected
    assert fake.args[:2] == ["busctl", "get-property"]
    assert fake.args[-1] == "Metered" and "org.freedesktop.NetworkManager" in fake.args


@needs_vercmp
def test_main_retries_only_network_errors(mod, env, run):
    tmp, net = env
    (tmp / "state" / "arch-issues.json").write_text(json.dumps({"downloaded": 42, "issues": TRACKER}))
    # Tracker: no network at all; central: the server answers 500 (no retry); kernel: 404
    net.answers[MOD_URL] = http_error(MOD_URL, 500)
    net.answers[kernel_url(RELEASE)] = http_error(kernel_url(RELEASE), 404)
    result = run()
    assert net.calls.count(TRACKER_URL) == mod.NETWORK_TRIES
    assert net.calls.count(MOD_URL) == 1
    assert net.calls.count(kernel_url(RELEASE)) == 1
    assert "no route to host" in result["error"]
    assert result["downloaded"] == 42  # the kept list is used
    assert "404" in result["kernel"]["cves_error"]
    # The server answered: noted for the dispatcher, with the boot it was asked in
    assert (tmp / "state" / "kernel-unlisted").read_text() == f"{RELEASE} boot-1\n"


@needs_vercmp
def test_main_kernel_list_unreachable_leaves_no_unlisted_mark(mod, env, run):
    tmp, net = env
    net.answers[TRACKER_URL] = json.dumps(TRACKER).encode()
    result = run()
    assert result["error"] is None
    assert net.calls.count(kernel_url(RELEASE)) == mod.NETWORK_TRIES
    assert not (tmp / "state" / "kernel-unlisted").exists()


@needs_vercmp
def test_main_unexpected_tracker_data_is_an_error_and_keeps_the_old_list(mod, env, run):
    tmp, net = env
    (tmp / "state" / "arch-issues.json").write_text(json.dumps({"downloaded": 42, "issues": TRACKER}))
    net.answers[TRACKER_URL] = b'{"not": "a list"}'
    result = run()
    assert net.calls.count(TRACKER_URL) == 1
    assert result["error"] == "unexpected tracker data"
    assert json.loads((tmp / "state" / "arch-issues.json").read_text())["downloaded"] == 42


def test_main_kernel_info_mode_writes_only_kernel_json(mod, env, monkeypatch):
    tmp, net = env
    monkeypatch.setattr(mod, "read_kernel_info", lambda: {"release": "r", "security_patch": "2026-01-05",
                                                          "vendor_security_patch": None})
    monkeypatch.setattr(sys, "argv", ["plinius-cve-update", "--kernel-info"])
    assert mod.main() == 0
    assert json.loads((tmp / "state" / "kernel.json").read_text())["security_patch"] == "2026-01-05"
    assert sorted(p.name for p in (tmp / "state").iterdir()) == ["kernel.json"]
    assert net.calls == []


def test_kernel_info_falls_back_to_the_saved_file_of_the_same_release(mod, env, monkeypatch):
    tmp, _net = env
    monkeypatch.setattr(mod, "read_kernel_info", lambda: {"release": "r1", "security_patch": None,
                                                          "vendor_security_patch": None})
    saved = {"release": "r1", "security_patch": "2026-01-05", "vendor_security_patch": "x"}
    (tmp / "state" / "kernel.json").write_text(json.dumps(saved))
    assert mod.kernel_info() == saved
    saved["release"] = "r0"  # from an older kernel: not used
    (tmp / "state" / "kernel.json").write_text(json.dumps(saved))
    assert mod.kernel_info()["security_patch"] is None


def test_read_prop(mod, tmp_path):
    f = tmp_path / "build.prop"
    f.write_text("ro.a=1\nro.build.version.security_patch=2026-10-05\nro.empty=\n")
    assert mod.read_prop(str(f), "ro.build.version.security_patch") == "2026-10-05"
    assert mod.read_prop(str(f), "ro.empty") is None
    assert mod.read_prop(str(f), "ro.missing") is None
    assert mod.read_prop(str(tmp_path / "none"), "ro.a") is None


# --- Smaller paths: odd package entries, the kernel's own data, kept copies, the program -------

def test_installed_packages_skips_entries_without_name_or_version(mod, env):
    tmp, _net = env
    local = tmp / "local"
    write_desc(local, "openssl", "3.5.0-1")
    (local / "half-1").mkdir()
    (local / "half-1" / "desc").write_text("%NAME%\nhalf\n\n%DESC%\nno version\n")
    (local / "nameless-1").mkdir()
    (local / "nameless-1" / "desc").write_text("%VERSION%\n1-1\n")
    versions, provides = mod.installed_packages()
    assert versions == {"openssl": "3.5.0-1"} and provides == {}


def test_kernel_info_read_as_root_wins(mod, env, monkeypatch):
    tmp, _net = env
    direct = {"release": "r1", "security_patch": None, "vendor_security_patch": "2026-09-05"}
    monkeypatch.setattr(mod, "read_kernel_info", lambda: dict(direct))
    (tmp / "state" / "kernel.json").write_text(json.dumps(
        {"release": "r1", "security_patch": "2020-01-01", "vendor_security_patch": "old"}))
    assert mod.kernel_info() == direct


@pytest.mark.parametrize("saved", [None, "{broken"])
def test_kernel_info_without_a_usable_saved_file(mod, env, monkeypatch, saved):
    tmp, _net = env
    direct = {"release": "r1", "security_patch": None, "vendor_security_patch": None}
    monkeypatch.setattr(mod, "read_kernel_info", lambda: dict(direct))
    if saved is not None:
        (tmp / "state" / "kernel.json").write_text(saved)
    assert mod.kernel_info() == direct


def test_read_kernel_info_falls_back_to_the_system_as_root_layout(mod, monkeypatch):
    props = {("/system/system/build.prop", "ro.build.version.security_patch"): "2026-10-05",
             ("/vendor/build.prop", "ro.vendor.build.security_patch"): "2026-08-01"}
    asked = []
    monkeypatch.setattr(mod, "read_prop", lambda path, key: asked.append(path) or
                        props.get((path, key)))
    info = mod.read_kernel_info()
    assert info == {"release": mod.platform.release(), "security_patch": "2026-10-05",
                    "vendor_security_patch": "2026-08-01"}
    assert asked == ["/system/build.prop", "/system/system/build.prop", "/vendor/build.prop"]


def test_merge_keeps_a_newer_packaged_extra_entry(mod):
    packaged = {"extra": [{"cve": "CVE-K", "status": "affected", "date": "2026-11-05"}]}
    central_ = {"extra": [{"cve": "CVE-K", "status": "fixed", "date": "2026-11-01"}]}
    _assessments, extra = mod.merge_assessments(packaged, central_)
    assert extra == [{"cve": "CVE-K", "status": "affected", "date": "2026-11-05"}]


def test_dearmor_without_armor_headers(mod):
    armored = ("-----BEGIN PGP PUBLIC KEY BLOCK-----\naGVsbG8g\nd29ybGQ=\n=abcd\n"
               "-----END PGP PUBLIC KEY BLOCK-----\n")
    assert mod.dearmor(armored) == b"hello world"


def keep_central(tmp, signed, data):
    (tmp / "state" / "assessments.json").write_bytes(data)
    (tmp / "state" / "assessments.json.sig").write_bytes(signed.sign(data))


def test_kept_central_copy_signed_but_not_json_is_ignored(mod, env, signed):
    tmp, _net = env
    keep_central(tmp, signed, b"\xff signed, but no JSON")
    assert mod.load_central() is None
    keep_central(tmp, signed, b"[1, 2]")
    assert mod.load_central() is None


def test_kept_central_copy_without_publication_time_is_replaced(mod, env, signed):
    tmp, net = env
    keep_central(tmp, signed, b'{"assessments": {}}')
    data = central(5)
    serve_central(net, signed, data)
    mod.download_central()
    assert (tmp / "state" / "assessments.json").read_bytes() == data


def test_boot_id(mod, monkeypatch):
    real = mod.boot_id()
    with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
        assert real == f.read().strip() and len(real) == 36

    def no_proc(path, *args, **kwargs):
        raise FileNotFoundError(path)
    monkeypatch.setattr(mod, "open", no_proc, raising=False)
    assert mod.boot_id() == ""


def test_match_lists_an_issue_whose_versions_cannot_be_compared(mod, monkeypatch):
    def vercmp(a, b):
        raise ValueError("odd version")
    monkeypatch.setattr(mod, "vercmp", vercmp)
    tracker = [{"name": "AVG-1", "packages": ["openssl"], "status": "Vulnerable",
                "fixed": "3.5.1-1", "issues": ["CVE-A"]}]
    issues = mod.match(tracker, {"openssl": "weird"}, {}, {})
    # Not knowing whether the fix is installed: listed, not hidden
    assert [(i["cve"], i["installed"], i["fixed"]) for i in issues] == [
        ("CVE-A", "weird", "3.5.1-1")]


def test_as_a_program_kernel_info(tmp_path, monkeypatch):
    import runpy
    state = tmp_path / "state"
    monkeypatch.setenv("STATE_DIRECTORY", str(state))
    monkeypatch.setattr(sys, "argv", ["plinius-cve-update", "--kernel-info"])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert exit_.value.code == 0
    import platform
    saved = json.loads((state / "kernel.json").read_text())
    assert saved["release"] == platform.release()
    assert sorted(saved) == ["release", "security_patch", "vendor_security_patch"]


def test_newer_central_list_replaces_the_kept_one(mod, env, signed):
    tmp, net = env
    keep_central(tmp, signed, central(100, **{"CVE-1": {"status": "affected"}}))
    newer = central(200, **{"CVE-1": {"status": "fixed"}})
    serve_central(net, signed, newer)
    mod.download_central()
    assert (tmp / "state" / "assessments.json").read_bytes() == newer
    assert mod.load_central()["assessments"]["CVE-1"]["status"] == "fixed"


# --- Large pages in tmpfs ---------------------------------------------------------------------

def test_tmpfs_gets_no_large_pages():
    """CVE-2026-143557/-143558/-143559 need large pages in tmpfs: plinius-security denies them
    for every mount, also one asking for huge= in a user namespace of its own."""
    pkg = PKG / "pocketarch-security"
    lines = [line.split() for line in (pkg / "plinius-security.tmpfiles").read_text().splitlines()
             if line.strip() and not line.startswith("#")]
    assert lines == [["w-", "/sys/kernel/mm/transparent_hugepage/shmem_enabled",
                      "-", "-", "-", "-", "deny"]]
    pkgbuild = (pkg / "PKGBUILD").read_text()
    assert ('install -Dm644 plinius-security.tmpfiles '
            '"$pkgdir/usr/lib/tmpfiles.d/plinius-security.conf"') in pkgbuild
