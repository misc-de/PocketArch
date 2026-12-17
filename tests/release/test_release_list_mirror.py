# The list mirror: tools/list-mirror/pocketarch-list-mirror keeps copies of the lists the phones
# would otherwise fetch from third parties (HaGeZi's DNS blocklists from GitHub, the Arch
# security tracker's issues) on the project server; tools/publish-list-mirror.sh installs it
# there. The packages that fetch the lists name the copies' addresses. No test reaches a
# network: fetch and urlopen are stand-ins.

import email.message
import io
import json
import os
import re
import subprocess
import urllib.error

import pytest

from conftest import PKG, TOOLS, load_script

MIRROR = TOOLS / "list-mirror" / "pocketarch-list-mirror"
REPO = "https://repo.pocketarch.eu/"
RULES = "".join(f"||ads{i}.example.com^\n" for i in range(150)).encode()
GROUP = {"name": "AVG-1", "packages": ["openssl"], "issues": ["CVE-2026-0001"],
         "status": "Fixed"}
ISSUES = json.dumps([GROUP] * 120).encode()


@pytest.fixture(scope="module")
def lm():
    return load_script(MIRROR, name="pocketarch_list_mirror")


def answers(lm, table):
    """A fetch with one answer per URL: bytes, None (not changed) or an exception. Records what
    was known about each URL when it was asked."""
    asked = {}

    def fetch(url, known):
        asked[url] = known
        body = table[url]
        if isinstance(body, Exception):
            raise body
        return body, ({"etag": f'"{len(body)}"'} if body is not None else known)
    fetch.asked = asked
    return fetch


def full(lm):
    return {url: ISSUES if check is lm.issue_list else RULES for _, url, check in lm.SOURCES}


# --- what the packages fetch is what the mirror keeps ---

def test_the_dns_filter_s_hagezi_lists_are_the_ones_mirrored(lm):
    source = (PKG / "pocketarch-dnsfilter" / "plinius-dnsfilter.c").read_text()
    mirror = re.search(r'#define HAGEZI_MIRROR "([^"]+)"', source).group(1)
    github = re.search(r'#define HAGEZI_GITHUB "([^"]+)"', source).group(1)
    assert github == lm.HAGEZI
    names = re.findall(r'HAGEZI_MIRROR "([^"]+)\.txt"', source)
    assert sorted(names) == sorted(lm.HAGEZI_LISTS)
    # each one moved from GitHub
    assert sorted(re.findall(r'HAGEZI_GITHUB "([^"]+)\.txt"', source)) == sorted(names)
    paths = {name for name, _, _ in lm.SOURCES}
    for name in names:
        assert f"{mirror}{name}.txt" == f"{REPO}dnsfilter/hagezi/{name}.txt"
        assert f"dnsfilter/hagezi/{name}.txt" in paths


def test_the_security_issues_are_fetched_from_the_copy(lm):
    cve = load_script(PKG / "pocketarch-security" / "plinius-cve-update", name="cve_update_lm")
    assert cve.TRACKER_URL == REPO + "security/arch/issues.json"
    assert ("security/arch/issues.json", lm.ARCH_ISSUES, lm.issue_list) in lm.SOURCES


def test_the_service_writes_where_nginx_serves(lm):
    service = (TOOLS / "list-mirror" / "pocketarch-list-mirror.service").read_text()
    tmpfiles = (TOOLS / "list-mirror" / "pocketarch-list-mirror.tmpfiles").read_text()
    assert ("ExecStart=/usr/local/lib/pocketarch-list-mirror/pocketarch-list-mirror /var/www/plinius \\\n"
            "\t/var/lib/pocketarch-list-mirror/state.json") in service
    assert "StateDirectory=pocketarch-list-mirror\n" in service
    writable = re.search(r"^ReadWritePaths=(.*)$", service, re.M).group(1).split()
    # each source lands below a folder the service may write and tmpfiles makes for its user
    for name, _, _ in lm.SOURCES:
        folder = "/var/www/plinius/" + os.path.dirname(name)
        assert any(folder == w or folder.startswith(w + "/") for w in writable), name
        assert f"d {folder} 0755 pocketarch-mirror pocketarch-mirror -" in tmpfiles
    for w in writable:
        assert f"d {w} 0755 pocketarch-mirror pocketarch-mirror -" in tmpfiles
    assert "User=pocketarch-mirror" in service
    sysusers = (TOOLS / "list-mirror" / "pocketarch-list-mirror.sysusers").read_text()
    assert sysusers.startswith("u pocketarch-mirror ")
    timer = (TOOLS / "list-mirror" / "pocketarch-list-mirror.timer").read_text()
    assert "OnCalendar=hourly" in timer and "Persistent=true" in timer


# --- checks of what comes back ---

def test_a_blocklist_needs_rules(lm):
    assert lm.blocklist(RULES) == RULES
    with pytest.raises(ValueError, match="only 3 rules"):
        lm.blocklist(b"! Title\n||a.example^\n||b.example^\n||c.example^\n")
    with pytest.raises(ValueError):
        lm.blocklist(b"<html>Rate limited</html>")
    with pytest.raises(ValueError):
        lm.blocklist(b"\xff\xfe" + RULES)


@pytest.mark.parametrize("body", [
    b"<html>",
    json.dumps({"issues": []}).encode(),
    json.dumps([GROUP] * 5).encode(),
    json.dumps([GROUP] * 119 + [{"packages": ["x"]}]).encode(),
    json.dumps([GROUP] * 119 + ["AVG-2"]).encode(),
])
def test_an_issue_list_needs_issue_groups(lm, body):
    with pytest.raises(ValueError):
        lm.issue_list(body)


def test_the_issue_list_as_the_tracker_gives_it(lm):
    assert lm.issue_list(ISSUES) == ISSUES


# --- mirror ---

def test_the_first_run_writes_every_copy(lm, tmp_path, capsys):
    root, state = tmp_path / "www", tmp_path / "state.json"
    fetch = answers(lm, full(lm))
    assert lm.mirror(str(root), str(state), fetch=fetch) == 0
    assert (root / "dnsfilter/hagezi/pro.plus.txt").read_bytes() == RULES
    copy = root / "security/arch/issues.json"
    assert copy.read_bytes() == ISSUES
    assert copy.stat().st_mode & 0o777 == 0o644
    # nothing was there, so nothing was asked conditionally
    assert all(known == {} for known in fetch.asked.values())
    saved = json.loads(state.read_text())
    assert saved[lm.ARCH_ISSUES] == {"etag": f'"{len(ISSUES)}"'}
    out = capsys.readouterr().out
    assert f"security/arch/issues.json: updated ({len(ISSUES)} bytes)" in out
    assert out.count("updated") == len(lm.SOURCES)
    # no temporary file stays
    assert sorted(p.name for p in (root / "security/arch").iterdir()) == ["issues.json"]


def test_a_copy_that_did_not_change_is_left_alone(lm, tmp_path, capsys):
    root, state = tmp_path / "www", tmp_path / "state.json"
    lm.mirror(str(root), str(state), fetch=answers(lm, full(lm)))
    copy = root / "dnsfilter/hagezi/multi.txt"
    os.utime(copy, (1000, 1000))
    capsys.readouterr()
    # the same content again (a source without validators) and "not modified"
    table = full(lm)
    table[lm.ARCH_ISSUES] = None
    fetch = answers(lm, table)
    assert lm.mirror(str(root), str(state), fetch=fetch) == 0
    assert copy.stat().st_mtime == 1000
    assert capsys.readouterr().out == ""
    # the copies were there, so the sources were asked with what they said last
    assert fetch.asked[lm.ARCH_ISSUES] == {"etag": f'"{len(ISSUES)}"'}
    assert json.loads(state.read_text())[lm.ARCH_ISSUES] == {"etag": f'"{len(ISSUES)}"'}


def test_a_missing_copy_is_asked_for_unconditionally(lm, tmp_path):
    root, state = tmp_path / "www", tmp_path / "state.json"
    lm.mirror(str(root), str(state), fetch=answers(lm, full(lm)))
    (root / "security/arch/issues.json").unlink()
    fetch = answers(lm, full(lm))
    lm.mirror(str(root), str(state), fetch=fetch)
    assert fetch.asked[lm.ARCH_ISSUES] == {}
    assert fetch.asked[lm.HAGEZI + "tif.txt"] == {"etag": f'"{len(RULES)}"'}
    assert (root / "security/arch/issues.json").read_bytes() == ISSUES


@pytest.mark.parametrize("failure", [
    b"<html>Too Many Requests</html>",
    urllib.error.URLError("no route"),
    TimeoutError("timed out"),
    ValueError("larger than 134217728 bytes"),
])
def test_a_broken_source_keeps_its_last_copy(lm, tmp_path, capsys, failure):
    root, state = tmp_path / "www", tmp_path / "state.json"
    lm.mirror(str(root), str(state), fetch=answers(lm, full(lm)))
    before = json.loads(state.read_text())
    capsys.readouterr()
    url = lm.HAGEZI + "light.txt"
    table = full(lm)
    table[url] = failure
    table[lm.ARCH_ISSUES] = ISSUES + b" "
    assert lm.mirror(str(root), str(state), fetch=answers(lm, table)) == 1
    assert (root / "dnsfilter/hagezi/light.txt").read_bytes() == RULES
    err = capsys.readouterr().err
    assert err.startswith(f"dnsfilter/hagezi/light.txt: {url}: ")
    assert err.endswith("; the last copy stays\n")
    # what it said last is kept for the next conditional request; the others went on
    after = json.loads(state.read_text())
    assert after[url] == before[url]
    assert (root / "security/arch/issues.json").read_bytes() == ISSUES + b" "


@pytest.mark.parametrize("content", ["not json", "[1, 2]"])
def test_a_broken_state_file_is_started_over(lm, tmp_path, content):
    state = tmp_path / "state.json"
    state.write_text(content)
    assert lm.load_state(str(state)) == {}
    assert lm.load_state(str(tmp_path / "none.json")) == {}


def test_a_write_that_fails_leaves_no_temporary_file(lm, tmp_path, monkeypatch):
    target = tmp_path / "copy.txt"
    target.write_bytes(b"old")

    def fail(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(lm.os, "replace", fail)
    with pytest.raises(OSError):
        lm.write(str(target), b"new")
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["copy.txt"]


# --- fetch ---

class Answer(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = email.message.Message()
        for k, v in headers.items():
            self.headers[k] = v

    def __exit__(self, *exc):
        return False


def test_fetch_asks_conditionally_and_keeps_the_validators(lm, monkeypatch):
    sent = []

    def urlopen(request, timeout):
        sent.append((request.full_url, dict(request.header_items()), timeout))
        return Answer(b"body", {"ETag": '"new"', "Last-Modified": "Thu, 17 Dec 2026 10:00:00 GMT"})
    monkeypatch.setattr(lm.urllib.request, "urlopen", urlopen)
    known = {"etag": '"old"', "last_modified": "Wed, 16 Dec 2026 10:00:00 GMT"}
    assert lm.fetch("https://example.org/list.txt", known) == (
        b"body", {"etag": '"new"', "last_modified": "Thu, 17 Dec 2026 10:00:00 GMT"})
    url, headers, timeout = sent[0]
    assert url == "https://example.org/list.txt" and timeout == lm.TIMEOUT
    assert headers == {"If-none-match": '"old"',
                       "If-modified-since": "Wed, 16 Dec 2026 10:00:00 GMT"}


def test_fetch_without_validators_asks_plainly(lm, monkeypatch):
    sent = []

    def urlopen(request, timeout):
        sent.append(dict(request.header_items()))
        return Answer(b"body", {})
    monkeypatch.setattr(lm.urllib.request, "urlopen", urlopen)
    assert lm.fetch("https://example.org/list.txt", {}) == (b"body", {})
    # no User-Agent of ours: urllib's own
    assert sent == [{}]


def test_fetch_takes_not_modified_as_no_change(lm, monkeypatch):
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 304, "Not Modified", {}, None)
    monkeypatch.setattr(lm.urllib.request, "urlopen", urlopen)
    known = {"etag": '"old"'}
    assert lm.fetch("https://example.org/list.txt", known) == (None, known)


def test_fetch_passes_other_errors_and_cuts_endless_answers(lm, monkeypatch):
    def not_found(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
    monkeypatch.setattr(lm.urllib.request, "urlopen", not_found)
    with pytest.raises(urllib.error.HTTPError):
        lm.fetch("https://example.org/list.txt", {})
    monkeypatch.setattr(lm, "LIMIT", 4)
    monkeypatch.setattr(lm.urllib.request, "urlopen", lambda request, timeout: Answer(b"12345", {}))
    with pytest.raises(ValueError, match="larger than 4 bytes"):
        lm.fetch("https://example.org/list.txt", {})


# --- main ---

def test_main_says_how_to_call_it(lm, capsys):
    assert lm.main(["pocketarch-list-mirror"]) == 2
    assert "usage: pocketarch-list-mirror ROOT STATE" in capsys.readouterr().err


@pytest.mark.parametrize("failed, status", [(0, 0), (2, 1)])
def test_main_fails_when_a_source_did(lm, monkeypatch, failed, status):
    calls = []
    monkeypatch.setattr(lm, "mirror", lambda root, state: calls.append((root, state)) or failed)
    assert lm.main(["x", "/srv", "/var/lib/s.json"]) == status
    assert calls == [("/srv", "/var/lib/s.json")]


def test_the_script_runs_isolated():
    assert MIRROR.read_text().startswith("#!/usr/bin/python3 -I\n")
    assert os.access(MIRROR, os.X_OK)


# --- tools/publish-list-mirror.sh ---

def test_install_sends_the_files_and_runs_the_mirror_once(tmp_path, fake_bin):
    out = tmp_path / "ssh"
    out.mkdir()
    fake_bin.stub("ssh", f'printf "%s\\n" "$*" > {out}/cmd\ncat > {out}/in\n')
    env = fake_bin.env()
    env.update(LM_TARGET="root@192.0.2.1", LM_SSH_PORT="71")
    r = subprocess.run([str(TOOLS / "publish-list-mirror.sh")], capture_output=True, text=True,
                       env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    cmd = (out / "cmd").read_text()
    assert cmd.startswith("-p 71 -o BatchMode=yes root@192.0.2.1 set -e")
    assert "systemctl enable --now pocketarch-list-mirror.timer" in cmd
    assert "systemctl start pocketarch-list-mirror.service" in cmd
    names = subprocess.run(["tar", "-tvf", str(out / "in")], capture_output=True, text=True,
                           check=True).stdout
    assert "-rwxr-xr-x" in next(line for line in names.splitlines()
                                if line.endswith(" pocketarch-list-mirror"))
    assert [line.split()[-1] for line in names.splitlines()] == [
        "pocketarch-list-mirror", "pocketarch-list-mirror.service", "pocketarch-list-mirror.timer",
        "pocketarch-list-mirror.sysusers", "pocketarch-list-mirror.tmpfiles"]


def test_install_needs_a_target(fake_bin):
    r = subprocess.run([str(TOOLS / "publish-list-mirror.sh")], capture_output=True, text=True,
                       env=fake_bin.env(), timeout=60)
    assert r.returncode != 0 and "LM_TARGET" in r.stderr
