# The daily project watch: tools/project-watch.py lists what the project has to do for the
# phones of a channel (updates from tools/status.py, packages the approval holds back,
# vulnerabilities to fix or to assess, matched as plinius-cve-update matches them on a phone);
# tools/project-watch/pocketarch-project-watch runs it on the project server from a clone of
# the repository; tools/project-check.py reports what is new; tools/publish-project-watch.sh
# installs the watch. No test reaches a network: databases, lists and git are made up here,
# pacman's vercmp is the real one (pure, no state).

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile

import pytest

from conftest import TOOLS, load_script

WATCH = TOOLS / "project-watch.py"
CHECK = TOOLS / "project-check.py"
RUNNER = TOOLS / "project-watch" / "pocketarch-project-watch"


@pytest.fixture(scope="module")
def pw():
    if not shutil.which("vercmp"):
        pytest.skip("pacman's vercmp missing on the host")
    return load_script(WATCH, name="project_watch")


@pytest.fixture(scope="module")
def cve(pw):
    return pw.cve_update()


@pytest.fixture(scope="module")
def check():
    return load_script(CHECK, name="project_check")


def desc(name, version, depends=(), provides=(), conflicts=(), replaces=()):
    fields = {"NAME": [name], "VERSION": [version]}
    for key, values in (("DEPENDS", depends), ("PROVIDES", provides), ("CONFLICTS", conflicts),
                        ("REPLACES", replaces)):
        if values:
            fields[key] = list(values)
    return fields


def database(*packages):
    """Bytes of a pacman database (a tar of <name>-<version>/desc) with these desc fields."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for fields in packages:
            text = "".join(f"%{k}%\n" + "".join(v + "\n" for v in values) + "\n"
                           for k, values in fields.items()).encode()
            info = tarfile.TarInfo(f"{fields['NAME'][0]}-{fields.get('VERSION', ['0'])[0]}/desc")
            info.size = len(text)
            t.addfile(info, io.BytesIO(text))
    return out.getvalue()


# --- Pieces ----------------------------------------------------------------------------------

def test_dependency_name(pw):
    assert pw.dependency_name("glibc>=2.40") == "glibc"
    assert pw.dependency_name("libfoo.so=1-64") == "libfoo.so"
    assert pw.dependency_name("sh") == "sh"


def test_channel_packages_leaves_out_debug_packages(pw):
    ours = pw.channel_packages(database(desc("pocketarch-phosh", "0.59.0-87"),
                                        desc("pocketarch-phosh-debug", "0.59.0-87"),
                                        {"NAME": ["broken"]}))
    assert list(ours) == ["pocketarch-phosh"]
    assert ours["pocketarch-phosh"]["VERSION"] == ["0.59.0-87"]


def test_mirror_packages_first_repository_wins(pw, tmp_path, monkeypatch):
    dbs = {"core": database(desc("glibc", "2.44-1")),
           "extra": database(desc("glibc", "9-1"), desc("mesa", "26.0-1"), {"NAME": ["x"]}),
           "alarm": database()}
    for repo, data in dbs.items():
        (tmp_path / repo).write_bytes(data)
    monkeypatch.setattr(pw.freigabe, "REPOS", ("core", "extra", "alarm"))
    monkeypatch.setattr(pw.freigabe, "fetch", lambda repo, kind, max_age: str(tmp_path / repo))
    mirror = pw.mirror_packages()
    assert {n: f["VERSION"][0] for n, f in mirror.items()} == {"glibc": "2.44-1", "mesa": "26.0-1"}


def test_approval_limits_of_the_channel(pw):
    ours = {"pocketarch-freigabe": desc("pocketarch-freigabe", "20261219.1630-2",
                                        conflicts=["polkit>128-2", "glibc>2.44-1", "odd<1", "plain"])}
    assert pw.approval_limits(ours) == {"polkit": "128-2", "glibc": "2.44-1"}
    assert pw.approval_limits({}) == {}


def test_phone_version_is_held_at_the_limit(pw, cve):
    mirror = {"polkit": desc("polkit", "128-3"), "zlib": desc("zlib", "1-2")}
    limits = {"polkit": "128-2", "zlib": "1-2"}
    assert pw.phone_version("polkit", mirror, limits, cve.vercmp) == "128-2"
    assert pw.phone_version("zlib", mirror, limits, cve.vercmp) == "1-2"
    assert pw.phone_version("zlib", mirror, {}, cve.vercmp) == "1-2"


def test_image_selection_of_the_tree(pw):
    selection = pw.image_selection()
    # image/mkimage.sh, every phone's devices/<codename>/packages and the recommended apps
    assert "pocketarch-phosh" in selection and "base" in selection
    assert "plinius-device" in selection and "plinius-kernel" in selection
    assert "ctwo-device" in selection and "ctwo-kernel" in selection
    assert not any(name.startswith("#") or not name for name in selection)


def test_image_selection_without_lists(pw, tmp_path, monkeypatch):
    mkimage = tmp_path / "mkimage.sh"
    mkimage.write_text("x=1\n")
    monkeypatch.setattr(pw, "MKIMAGE", str(mkimage))
    monkeypatch.setattr(pw, "DEVICES", str(tmp_path / "none"))
    monkeypatch.setattr(pw, "RECOMMENDED", str(tmp_path / "none"))
    assert pw.image_selection() == []
    assert pw.device_lists() == [] and pw.kernel_packages() == []


def test_kernel_packages_of_every_phone(pw, tmp_path, monkeypatch):
    for codename, text in (("b", "b-device\nb-kernel  # its kernel\n"), ("a", "# comment\n\na-kernel\nb-kernel\n"),
                           ("c", None)):
        (tmp_path / codename).mkdir()
        if text is not None:
            (tmp_path / codename / "packages").write_text(text)
    (tmp_path / "README.md").write_text("not a phone\n")
    monkeypatch.setattr(pw, "DEVICES", str(tmp_path))
    assert pw.device_lists() == [str(tmp_path / "a" / "packages"), str(tmp_path / "b" / "packages")]
    # In codename order, each once; a phone without a list has none
    assert pw.kernel_packages() == ["a-kernel", "b-kernel"]


def test_kernel_packages_of_the_tree(pw):
    assert pw.kernel_packages()[:2] == ["plinius-kernel", "ctwo-kernel"]


def test_resolve_takes_ours_first_and_follows_dependencies(pw):
    ours = {"pocketarch-phosh": desc("pocketarch-phosh", "0.59.0-87", depends=["gtk4>=4.24", "sh"],
                                     provides=["phosh=0.59.0"]),
            "pocketarch-gtk4": desc("pocketarch-gtk4", "1:4.24.2-2", provides=["gtk4=1:4.24.2"])}
    mirror = {"phosh": desc("phosh", "0.59.0-1"), "gtk4": desc("gtk4", "1:4.24.2-1", depends=["glib2"]),
              "glib2": desc("glib2", "2.86-1", depends=["libffi.so=8-64"]),
              "libffi": desc("libffi", "3.5-1", provides=["libffi.so=8-64"]),
              "bash": desc("bash", "5.3-1", provides=["sh"])}
    found = pw.resolve(["pocketarch-phosh", "nowhere"], ours, mirror)
    # gtk4 is on the mirror under its own name: the mirror's (pacman, too, takes the name first)
    assert found == {"pocketarch-phosh": "ours", "gtk4": "alarm", "glib2": "alarm",
                     "libffi": "alarm", "bash": "alarm"}
    # A name only one of ours provides
    assert pw.resolve(["phosh-only"], {"p": desc("p", "1-1", provides=["phosh-only"])}, {}) == {"p": "ours"}


def test_phone_state_like_installed_packages(pw, cve):
    ours = {"pocketarch-phosh": desc("pocketarch-phosh", "0.59.0-87", depends=["polkit"],
                                     provides=["phosh=0.59.0"], replaces=["phosh-plinius"])}
    mirror = {"polkit": desc("polkit", "128-3", provides=["libpolkit"])}
    versions, provides = pw.phone_state(["pocketarch-phosh"], ours, mirror, {"polkit": "128-2"}, cve.vercmp)
    assert versions == {"pocketarch-phosh": "0.59.0-87", "polkit": "128-2"}
    assert provides == {"phosh": ("pocketarch-phosh", "0.59.0"),
                        "phosh-plinius": ("pocketarch-phosh", "0.59.0-87"),
                        "libpolkit": ("polkit", "128-2")}


def test_kernel_release(pw):
    ours = {"plinius-kernel": desc("plinius-kernel", "6.1.195-1"), "ctwo-kernel": desc("ctwo-kernel", "6.1.157-2")}
    assert pw.kernel_release(ours, "plinius-kernel") == "6.1.195-plinius1"
    assert pw.kernel_release(ours, "ctwo-kernel") == "6.1.157-ctwo2"
    assert pw.kernel_release({"plinius-kernel": desc("plinius-kernel", "1:6.1.196-3")}, "plinius-kernel") == "6.1.196-plinius3"
    assert pw.kernel_release({}, "plinius-kernel") is None


def issue(package, installed, fixed, assessment=None, cve="CVE-1", group="AVG-1"):
    return {"cve": cve, "group": group, "package": package, "installed": installed, "affected": None,
            "fixed": fixed, "status": "Vulnerable" if fixed is None else "Fixed",
            "severity": "High", "type": "arbitrary code execution", "assessment": assessment}


def test_cve_items_by_what_they_ask_of_us(pw, cve):
    ours = {"pocketarch-phosh": desc("pocketarch-phosh", "0.59.0-87")}
    mirror = {"polkit": desc("polkit", "128-3"), "zlib": desc("zlib", "1-1"),
              "vim": desc("vim", "9-1")}
    issues = [
        # The fix is on the mirror, the approval holds the phone at 128-2
        issue("polkit", "128-2", "128-3", cve="CVE-2", group="AVG-2"),
        issue("polkit", "128-2", "128-3", cve="CVE-3", group="AVG-2"),
        # Our fork is older than the fix
        issue("pocketarch-phosh", "0.59.0", "0.59.1", group="AVG-3"),
        # No fix anywhere, nobody assessed it
        issue("zlib", "1-1", None, group="AVG-4"),
        # A fix not on the mirror yet
        issue("zlib", "1-1", "1-2", group="AVG-5"),
        # Assessed as affected: known, only counted
        issue("vim", "9-1", None, {"status": "affected"}, group="AVG-6"),
        issue("pocketarch-phosh", "0.59.0", None, {"status": "mitigated"}, group="AVG-7"),
    ]
    items, known = pw.cve_items(issues, ours, mirror, cve.vercmp)
    assert known == 2
    by_id = {i["id"]: i for i in items}
    assert sorted(by_id) == ["cve-approval:AVG-2:polkit", "cve-ours:AVG-3:pocketarch-phosh",
                             "cve-unassessed:AVG-4:zlib", "cve-unassessed:AVG-5:zlib"]
    assert by_id["cve-approval:AVG-2:polkit"]["text"] == (
        "polkit 128-2: AVG-2 (CVE-2, CVE-3), High arbitrary code execution: "
        "fixed in 128-3 on the mirrors, held back by the approval")
    assert by_id["cve-ours:AVG-3:pocketarch-phosh"]["text"].endswith("fixed in 0.59.1, our package is older")
    assert by_id["cve-unassessed:AVG-4:zlib"]["text"].endswith(": no fix; not assessed")
    assert by_id["cve-unassessed:AVG-5:zlib"]["text"].endswith(
        ": fixed in 1-2, not on the mirrors yet; not assessed")


def test_kernel_items(pw):
    listed = [{"cve": "CVE-9", "installed": "6.1.195", "score": 7.8, "type": "local", "title": "net: fix",
               "fixed": "6.1.196", "assessment": None},
              {"cve": "CVE-8", "installed": "6.1.195", "score": 9.1, "type": "remote", "title": None,
               "fixed": None, "assessment": None},
              {"cve": "CVE-7", "assessment": {"status": "mitigated"}}]
    items, known = pw.kernel_items([("plinius-kernel", listed)])
    assert known == 1
    assert [i["id"] for i in items] == ["kernel-unassessed:CVE-9", "kernel-unassessed:CVE-8"]
    assert items[0]["text"] == "plinius-kernel 6.1.195: CVE-9 (7.8, local): net: fix; fixed in 6.1.196; not assessed"
    assert items[1]["text"] == "plinius-kernel 6.1.195: CVE-8 (9.1, remote): ; fixed in no release; not assessed"
    assert pw.kernel_items([]) == ([], 0)


def test_kernel_items_of_two_kernels_one_per_cve(pw):
    plinius = [{"cve": "CVE-9", "installed": "6.1.196", "score": 7.8, "type": "local", "title": "net: fix",
                "fixed": "6.1.197", "assessment": None}]
    ctwo = [dict(plinius[0], installed="6.1.157"),
            {"cve": "CVE-6", "installed": "6.1.157", "score": 7.0, "type": "local", "title": "mm",
             "fixed": "6.1.170", "assessment": None},
            {"cve": "CVE-5", "assessment": {"status": "affected"}}]
    items, known = pw.kernel_items([("plinius-kernel", plinius), ("ctwo-kernel", ctwo)])
    assert known == 1
    # The same id as with one kernel: an item seen before stays the same item
    assert [i["id"] for i in items] == ["kernel-unassessed:CVE-9", "kernel-unassessed:CVE-6"]
    assert items[0]["text"] == ("plinius-kernel 6.1.196, ctwo-kernel 6.1.157: CVE-9 (7.8, local): net: fix; "
                                "fixed in 6.1.197; not assessed")
    assert items[1]["text"] == "ctwo-kernel 6.1.157: CVE-6 (7.0, local): mm; fixed in 6.1.170; not assessed"


def test_update_items(pw, cve, monkeypatch):
    mirror = {"polkit": desc("polkit", "128-3"), "zlib": desc("zlib", "1-1")}
    limits = {"polkit": "128-2", "zlib": "1-1", "gone": "1-1"}
    items = pw.update_items({}, mirror, limits, False, cve.vercmp)
    assert items == [{"id": "approval:polkit:128-3", "kind": "approval",
                      "text": "polkit: approved 128-2, mirror 128-3"}]
    # With status.py's checks: one item per line, commit ids left out of the id
    monkeypatch.setattr(pw.status, "srcinfo", lambda path: {"pkgname": [os.path.basename(path)]})
    monkeypatch.setattr(pw.status, "check_upstream",
                        lambda p, info, infos: [f"{p}: HEAD 1a2b3c4d5e past pin 0f0f0f0f0f"]
                        if p == "pocketarch-gtk4" else [])
    monkeypatch.setattr(pw.status, "check_alarm",
                        lambda p, info, versions: [f"{p}: ALARM has phoc {versions['polkit']}"]
                        if p == "pocketarch-phoc" else [])
    items = pw.update_items({}, mirror, {}, True, cve.vercmp)
    assert items == [
        {"id": "upstream:pocketarch-gtk4: HEAD * past pin *", "kind": "upstream",
         "text": "pocketarch-gtk4: HEAD 1a2b3c4d5e past pin 0f0f0f0f0f"},
        {"id": "alarm:pocketarch-phoc: ALARM has phoc 128-3", "kind": "alarm",
         "text": "pocketarch-phoc: ALARM has phoc 128-3"}]


def test_update_id_leaves_out_commits_and_build_numbers(pw):
    # llama.cpp tags several builds a day: one item while we are behind, not a new one each day
    assert pw.update_id("upstream", "llama.cpp: build b13710 past b13023") == \
        "upstream:llama.cpp: build * past *"
    assert pw.update_id("upstream", "llama.cpp: build b13711 past b13100") == \
        pw.update_id("upstream", "llama.cpp: build b13710 past b13023")
    # A release stays in the id: a newer one is news
    assert pw.update_id("upstream", "ptts: release v0.10.2 (we have 0.10.0)") == \
        "upstream:ptts: release v0.10.2 (we have 0.10.0)"
    assert pw.update_id("upstream", "biomd: HEAD 5a9b5b6f7a past pin 84055a18c8") == \
        "upstream:biomd: HEAD * past pin *"


def test_read_file_url_and_limit(pw, tmp_path, monkeypatch):
    f = tmp_path / "x"
    f.write_bytes(b"12345")
    assert pw.read(str(f)) == b"12345"
    with pytest.raises(ValueError):
        pw.read(str(f), limit=4)
    asked = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(request, timeout):
        asked.append((request.full_url, request.get_header("User-agent"), timeout))
        return Answer(b'{"a": 1}')
    monkeypatch.setattr(pw.urllib.request, "urlopen", urlopen)
    assert pw.read_json("https://repo.example/x.json") == {"a": 1}
    assert asked == [("https://repo.example/x.json", pw.freigabe.USER_AGENT, pw.TIMEOUT)]


def test_write_is_atomic_and_readable(pw, tmp_path, capsys):
    out = tmp_path / "watch.json"
    pw.write(str(out), {"b": 1, "a": [2]})
    assert json.loads(out.read_text()) == {"a": [2], "b": 1}
    assert oct(out.stat().st_mode & 0o777) == "0o644"
    assert [p.name for p in tmp_path.iterdir()] == ["watch.json"]
    pw.write("-", {"a": 1})
    assert json.loads(capsys.readouterr().out) == {"a": 1}


# --- The whole watch ---------------------------------------------------------------------------

@pytest.fixture
def channel(pw, tmp_path, monkeypatch):
    """A channel with our phosh fork, the approval and the kernel; mirror, tracker, assessments and
    kernel list as files; the tree's image selection replaced by one package."""
    ours = database(
        desc("pocketarch-phosh", "0.59.0-87", depends=["polkit", "zlib"], provides=["phosh=0.59.0"]),
        desc("pocketarch-freigabe", "20261219.1630-2", conflicts=["polkit>128-2"]),
        desc("plinius-kernel", "6.1.195-1"))
    (tmp_path / "pocketarch.db").write_bytes(ours)
    mirror = {"polkit": desc("polkit", "128-3"), "zlib": desc("zlib", "1-1"), "phosh": desc("phosh", "0.59.0-1")}
    monkeypatch.setattr(pw, "mirror_packages", lambda: mirror)
    monkeypatch.setattr(pw, "image_selection", lambda: ["pocketarch-phosh"])
    monkeypatch.setattr(pw, "kernel_packages", lambda: ["plinius-kernel"])
    tracker = [
        {"name": "AVG-2", "packages": ["polkit"], "status": "Fixed", "severity": "High", "type": "privilege escalation",
         "affected": "128-2", "fixed": "128-3", "issues": ["CVE-2026-2"]},
        {"name": "AVG-3", "packages": ["phosh"], "status": "Vulnerable", "severity": "Medium", "type": "denial of service",
         "affected": "0.59.0-1", "fixed": None, "issues": ["CVE-2026-3"]},
        {"name": "AVG-4", "packages": ["zlib"], "status": "Vulnerable", "severity": "Low", "type": "unknown",
         "affected": "1-1", "fixed": None, "issues": ["CVE-2026-4"]},
        {"name": "AVG-5", "packages": ["zlib"], "status": "Not affected", "severity": "Low", "type": "unknown",
         "affected": "1-1", "fixed": None, "issues": ["CVE-2026-5"]}]
    (tmp_path / "issues.json").write_text(json.dumps(tracker))
    (tmp_path / "assessments.json").write_text(json.dumps(
        {"updated": 1, "assessments": {"CVE-2026-4": {"status": "not_affected", "date": "2026-12-01"}}}))
    (tmp_path / "6.1.195-plinius1.json").write_text(json.dumps({"issues": [
        {"cve": "CVE-2026-9", "title": "net: fix", "fixed": "6.1.196", "branch_fixed": True,
         "cvss": "CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H", "score": 7.8},
        {"cve": "CVE-2026-8", "title": "low", "fixed": "6.1.196", "branch_fixed": True, "score": 5.0}]}))
    packaged = tmp_path / "packaged.json"
    packaged.write_text(json.dumps({"assessments": {"CVE-2026-3": {"status": "affected", "date": "2026-12-02"}}}))
    monkeypatch.setattr(pw, "PACKAGED_ASSESSMENTS", str(packaged))
    return tmp_path


def args_for(channel, *extra):
    return ["--channel-db", str(channel / "pocketarch.db"), "--tracker", str(channel / "issues.json"),
            "--assessments", str(channel / "assessments.json"),
            "--kernel", str(channel / "{release}.json"), "--no-upstream", *extra]


def test_watch_lists_what_the_project_has_to_do(pw, channel, monkeypatch):
    out = channel / "watch.json"
    monkeypatch.setattr(pw.time, "time", lambda: 1_800_000_000)
    assert pw.main(args_for(channel, str(out))) == 0
    result = json.loads(out.read_text())
    assert result["errors"] == [] and result["channel"] == "beta" and result["checked"] == 1_800_000_000
    assert sorted(i["id"] for i in result["items"]) == [
        "approval:polkit:128-3", "cve-approval:AVG-2:polkit", "kernel-unassessed:CVE-2026-9"]
    # AVG-3 is assessed as affected (in the package's copy), AVG-4 as not affected, AVG-5 not affected
    assert result["counts"] == {"approval": 1, "cve-approval": 1, "kernel-unassessed": 1, "known": 1}
    assert all(i["first_seen"] == 1_800_000_000 for i in result["items"])
    # The next day: the same items keep when they were first seen
    monkeypatch.setattr(pw.time, "time", lambda: 1_800_086_400)
    pw.main(args_for(channel, str(out)))
    again = json.loads(out.read_text())
    assert again["checked"] == 1_800_086_400
    assert all(i["first_seen"] == 1_800_000_000 for i in again["items"])


def test_watch_names_what_it_could_not_read(pw, channel, monkeypatch, capsys):
    (channel / "6.1.195-plinius1.json").unlink()
    (channel / "issues.json").write_text("{not json")
    monkeypatch.setattr(pw, "PACKAGED_ASSESSMENTS", str(channel / "none.json"))
    (channel / "out.json").write_text("{broken")  # a previous result that does not read: none
    assert pw.main(args_for(channel, "--assessments", str(channel / "none.json"), str(channel / "out.json"))) == 0
    result = json.loads((channel / "out.json").read_text())
    assert [e.split(":")[0] for e in result["errors"]] == [
        "assessments in the tree", f"assessments {channel}/none.json", f"tracker {channel}/issues.json",
        f"kernel list {channel}/6.1.195-plinius1.json"]
    assert [i["kind"] for i in result["items"]] == ["approval"]


def test_watch_without_a_kernel_in_the_channel(pw, channel, capsys):
    (channel / "pocketarch.db").write_bytes(database(desc("pocketarch-phosh", "0.59.0-87")))
    pw.main(args_for(channel, "-"))
    result = json.loads(capsys.readouterr().out)
    assert result["errors"] == ["no plinius-kernel in the channel"]


def test_watch_checks_the_kernel_of_every_phone(pw, channel, monkeypatch, capsys):
    monkeypatch.setattr(pw, "kernel_packages", lambda: ["plinius-kernel", "ctwo-kernel", "vienna-kernel"])
    (channel / "pocketarch.db").write_bytes(database(
        desc("pocketarch-freigabe", "20261219.1630-2"), desc("plinius-kernel", "6.1.195-1"),
        desc("ctwo-kernel", "6.1.157-1")))
    (channel / "6.1.157-ctwo1.json").write_text(json.dumps({"issues": [
        {"cve": "CVE-2026-9", "title": "net: fix", "fixed": "6.1.196", "branch_fixed": True,
         "cvss": "CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H", "score": 7.8},
        {"cve": "CVE-2026-7", "title": "old", "fixed": "6.1.160", "branch_fixed": True,
         "cvss": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", "score": 9.8}]}))
    pw.main(args_for(channel, "-"))
    result = json.loads(capsys.readouterr().out)
    # A phone whose kernel the channel does not have yet is named, the others are checked
    assert result["errors"] == ["no vienna-kernel in the channel"]
    kernel = {i["id"]: i["text"] for i in result["items"] if i["kind"] == "kernel-unassessed"}
    assert kernel == {
        "kernel-unassessed:CVE-2026-9": "plinius-kernel 6.1.195, ctwo-kernel 6.1.157: CVE-2026-9 (7.8, local): "
                                        "net: fix; fixed in 6.1.196; not assessed",
        "kernel-unassessed:CVE-2026-7": "ctwo-kernel 6.1.157: CVE-2026-7 (9.8, remote): old; fixed in 6.1.160; "
                                        "not assessed"}


def test_the_cve_update_of_the_tree_matches_as_on_the_phone(cve):
    assert callable(cve.match) and callable(cve.kernel_issues) and callable(cve.merge_assessments)


# --- tools/project-check.py ----------------------------------------------------------------------

NOW = 1_800_000_000


def listing(*items, checked=NOW - 3600, errors=()):
    return {"version": 1, "checked": checked, "errors": list(errors),
            "items": [{"id": i, "kind": i.split(":")[0], "text": f"text of {i}", "first_seen": 1} for i in items]}


def run_check(check, tmp_path, data, *argv, now=NOW):
    return check.main([*argv, "--state", str(tmp_path / "seen.json")], fetcher=lambda url: data, now=now)


def test_check_reports_new_items_once(check, tmp_path, capsys):
    data = listing("cve-approval:AVG-2:polkit", "upstream:gtk4", "odd:1")
    assert run_check(check, tmp_path, data, "--quiet") == 1
    out = capsys.readouterr().out
    assert "project-check: 3 new from the daily project watch:" in out
    assert "  Fix held back by the approval (renew pocketarch-freigabe):\n    text of cve-approval:AVG-2:polkit" in out
    assert "    text of odd:1" in out
    assert "open in all: 1 cve-approval, 1 odd, 1 upstream" in out
    # The same day again: nothing new, the summary was already given
    assert run_check(check, tmp_path, data, "--quiet") == 0
    assert capsys.readouterr().out == ""
    # The next day: the summary once more, so nothing open is forgotten
    assert run_check(check, tmp_path, data, "--quiet", now=NOW + 86400) == 0
    assert capsys.readouterr().out.startswith("project-check: open in all: 1 cve-approval")
    # One more item: only that one is new
    data = listing("cve-approval:AVG-2:polkit", "upstream:gtk4", "odd:1", "kernel-unassessed:CVE-9")
    assert run_check(check, tmp_path, data, "--quiet", now=NOW + 86400) == 1
    out = capsys.readouterr().out
    assert "1 new" in out and "text of kernel-unassessed:CVE-9" in out and "AVG-2" not in out


def test_check_all_and_nothing_open(check, tmp_path, capsys):
    data = listing("approval:polkit:128-3")
    run_check(check, tmp_path, data, "--quiet")
    capsys.readouterr()
    assert run_check(check, tmp_path, data, "--all") == 0
    assert capsys.readouterr().out == ("project-check: 1 open:\n  Held back by the approval "
                                       "(tools/candidate.sh, tools/freigabe.py):\n    text of approval:polkit:128-3\n")
    assert run_check(check, tmp_path, listing()) == 0
    assert capsys.readouterr().out == "project-check: nothing open\n"
    assert run_check(check, tmp_path, listing(), "--quiet") == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("checked", [NOW - 37 * 3600, None, "yesterday"])
def test_check_says_when_the_watch_stopped(check, tmp_path, capsys, checked):
    run_check(check, tmp_path, listing(checked=checked), "--quiet")
    out = capsys.readouterr().out
    assert "project-check: the project watch has not run since" in out
    assert ("never" in out) is (not isinstance(checked, int))


def test_check_names_the_watch_s_errors(check, tmp_path, capsys):
    run_check(check, tmp_path, listing(errors=["tracker x: broken"]), "--quiet")
    assert capsys.readouterr().out == "project-check: the watch could not check tracker x: broken\n"


@pytest.mark.parametrize("data", [[], {"items": "x"}, {"items": [1, {"id": 2}]}])
def test_check_with_an_odd_list(check, tmp_path, capsys, data):
    assert run_check(check, tmp_path, data, "--quiet") == 0
    assert "has not run since never" in capsys.readouterr().out


def test_check_with_a_broken_state(check, tmp_path, capsys):
    (tmp_path / "seen.json").write_text("[1, 2]")
    assert run_check(check, tmp_path, listing("upstream:x"), "--quiet") == 1


def test_check_without_the_list(check, tmp_path, capsys):
    def fail(url):
        raise OSError("no route")
    assert check.main(["--state", str(tmp_path / "s")], fetcher=fail) == 2
    assert "could not be read: no route" in capsys.readouterr().out


def test_check_fetches_json_from_the_project_server(check, monkeypatch):
    asked = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(request, timeout):
        asked.append((request.full_url, request.get_header("User-agent"), timeout))
        return Answer(b'{"items": []}')
    monkeypatch.setattr(check.urllib.request, "urlopen", urlopen)
    assert check.fetch(check.URL) == {"items": []}
    assert asked == [("https://repo.pocketarch.eu/security/project/watch.json", "pocketarch-project-check", 10)]


# --- On the project server -----------------------------------------------------------------------

@pytest.fixture
def clone(tmp_path):
    """A clone whose tools/project-watch.py writes its arguments."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "tools").mkdir()
    (repo / "tools" / "project-watch.py").write_text(
        "import json, sys\nprint(json.dumps(sys.argv[1:]))\nsys.exit(3)\n")
    return repo


def run_runner(fake_bin, *argv):
    fake_bin.stub("git")
    return subprocess.run([sys.executable, str(RUNNER), *argv], capture_output=True, text=True,
                          env=fake_bin.env(), timeout=60)


def git_calls(fake_bin):
    return [c.split("\0")[:-1] for c in (fake_bin.path / "git.log").read_text().split("\036\0") if c]


def test_runner_updates_the_clone_and_runs_the_watch(fake_bin, clone):
    r = run_runner(fake_bin, str(clone), "--channel", "beta", "/out.json")
    assert r.returncode == 3 and json.loads(r.stdout) == ["--channel", "beta", "/out.json"]
    assert git_calls(fake_bin) == [["fetch", "--quiet", "--depth", "1", "origin", "main"],
                                   ["reset", "--quiet", "--hard", "FETCH_HEAD"]]


def test_runner_clones_the_first_time(fake_bin, tmp_path):
    r = run_runner(fake_bin, str(tmp_path / "new"), "/out.json")
    # The stub clones nothing, so there is no watch to run
    assert r.returncode != 0
    assert git_calls(fake_bin) == [["clone", "--quiet", "--depth", "1", "--branch", "main",
                                    "https://github.com/misc-de/PocketArch.git", str(tmp_path / "new")]]


def test_runner_needs_a_clone_and_arguments(fake_bin):
    r = run_runner(fake_bin, "/clone")
    assert r.returncode != 0 and "Usage" in r.stderr


def test_install_sends_the_files_and_starts_the_timer(tmp_path, fake_bin):
    out = tmp_path / "ssh"
    out.mkdir()
    fake_bin.stub("ssh", f'printf "%s\\n" "$*" > {out}/cmd\ncat > {out}/in\n')
    env = fake_bin.env()
    env.update(PW_TARGET="root@192.0.2.1", PW_SSH_PORT="71")
    r = subprocess.run([str(TOOLS / "publish-project-watch.sh")], capture_output=True, text=True,
                       env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    cmd = (out / "cmd").read_text()
    assert cmd.startswith("-p 71 -o BatchMode=yes root@192.0.2.1 set -e")
    assert "systemctl enable --now pocketarch-project-watch.timer" in cmd
    names = subprocess.run(["tar", "-tvf", str(out / "in")], capture_output=True, text=True,
                           check=True).stdout
    assert "-rwxr-xr-x" in next(line for line in names.splitlines()
                                if line.endswith(" pocketarch-project-watch"))
    assert [line.split()[-1] for line in names.splitlines()] == [
        "pocketarch-project-watch", "pocketarch-project-watch.service", "pocketarch-project-watch.timer",
        "pocketarch-project-watch.sysusers", "pocketarch-project-watch.tmpfiles"]


def test_install_needs_a_target(fake_bin):
    r = subprocess.run([str(TOOLS / "publish-project-watch.sh")], capture_output=True, text=True,
                       env=fake_bin.env(), timeout=60)
    assert r.returncode != 0 and "PW_TARGET" in r.stderr


def test_the_service_writes_where_the_check_reads(check):
    service = (TOOLS / "project-watch" / "pocketarch-project-watch.service").read_text()
    tmpfiles = (TOOLS / "project-watch" / "pocketarch-project-watch.tmpfiles").read_text()
    assert service.rstrip().count("/var/www/plinius/security/project/watch.json") == 1
    assert "d /var/www/plinius/security/project 0755 pocketarch-pw pocketarch-pw" in tmpfiles
    assert check.URL.endswith("/security/project/watch.json")
    # It reads what the server keeps for the phones: the beta channel and the security lists
    for path in ("/var/www/plinius/repo/beta/aarch64/pocketarch.db", "/var/www/plinius/security/arch/issues.json",
                 "/var/www/plinius/security/assessments.json", "/var/www/plinius/security/kernel/{release}.json"):
        assert path in service


def test_the_timer_runs_daily_after_the_kernel_lists():
    timer = (TOOLS / "project-watch" / "pocketarch-project-watch.timer").read_text()
    kernel = (TOOLS / "kernel-cves" / "plinius-kernel-cves.timer").read_text()
    assert "OnCalendar=*-*-* 05:00 UTC" in timer and "Persistent=true" in timer
    assert "03" in kernel.split("OnCalendar=", 1)[1].split("\n", 1)[0]
