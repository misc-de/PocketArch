# Resetting an account or the phone (pocketarch-account): request-reset (root, via pkexec) notes it,
# reset-boot does it at the next start, forget-fingerprints deletes the fingerprints once biomd runs.
# The scripts work below POCKETARCH_RESET_ROOT here, their own test switch; the account tools are
# stubs that answer from a passwd file in tmp_path.

import os
import re
import xml.etree.ElementTree as ET

import pytest

from conftest import PKG
from system_helpers import rewritten_copy, run

ACCOUNT = PKG / "pocketarch-account"
LIST = ACCOUNT / "reset-phone.list"

PASSWD = """root:x:0:0::/root:/bin/bash
aid_system:x:1000:1000::/:/usr/bin/nologin
main:x:32011:32011:Main:/home/main:/bin/bash
anna:x:32012:32012:Anna:/home/anna:/bin/bash
admin2:x:32013:32013::/home/admin2:/bin/bash
odd:x:32014:32014::/srv/odd:/bin/bash
off:x:32015:32015::/home/off:/usr/bin/nologin
"""


class Phone:
    def __init__(self, tmp_path, fake_bin):
        self.root = tmp_path / "root"
        self.bin = fake_bin
        for d in ("home", "etc/skel/.config", "var/lib/plinius-account", "var/lib/AccountsService/users",
                  "var/lib/AccountsService/icons", "var/lib/plinius-face", "root", "srv/odd"):
            (self.root / d).mkdir(parents=True)
        (self.root / "etc/skel/.bashrc").write_text("new\n")
        self.request = self.root / "var/lib/plinius-account/reset"
        self.marker = self.root / "var/lib/plinius-account/forget-fingerprints"
        self.passwd = tmp_path / "passwd"
        self.passwd.write_text(PASSWD)
        for name in ("main", "anna", "admin2"):
            (self.root / "home" / name / "Pictures").mkdir(parents=True)
            (self.root / "home" / name / "Pictures/a.jpg").write_text(name)
        fake_bin.stub("getent", f'if [ $# -eq 1 ]; then cat "{self.passwd}"; else '
                      f'grep "^$2:" "{self.passwd}" || exit 2; fi')
        fake_bin.stub("id", f'''case $1 in
-u) echo 0 ;;
-un) grep "^[^:]*:x:$2:" "{self.passwd}" | cut -d: -f1 ;;
-nG) case $2 in 32011|32013) echo "users wheel" ;; *) echo users ;; esac ;;
esac''')
        fake_bin.stub("gettext", 'printf "%s" "$1"')
        fake_bin.stub("userdel", f'sed -i "/^$2:/d" "{self.passwd}"')
        for tool in ("usermod", "chown", "fstrim", "sync"):
            fake_bin.stub(tool)
        fake_bin.stub("mountpoint", "exit ${NOT_MOUNTED:-0}")

    def env(self, **env):
        return self.bin.env(isolated=True, POCKETARCH_RESET_ROOT=self.root, **env)

    def ask(self, *args, uid=32011, **env):
        return run(["bash", ACCOUNT / "request-reset", *args], self.env(PKEXEC_UID=str(uid), **env))

    def boot(self, request=None, **env):
        if request is not None:
            self.request.write_text(request)
        env.setdefault("POCKETARCH_RESET_LIST", LIST)
        return run(["bash", ACCOUNT / "reset-boot"], self.env(**env))

    def home(self, name):
        return self.root / "home" / name

    def put(self, path, text="x"):
        f = self.root / path.lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f


@pytest.fixture
def phone(tmp_path, fake_bin):
    return Phone(tmp_path, fake_bin)


def is_new(home):
    return sorted(p.name for p in home.iterdir()) == [".bashrc", ".config"]


# --- request-reset ---

def test_everybody_can_reset_their_own_account(phone):
    r = phone.ask("own", uid=32012)
    assert r.returncode == 0, r.stderr
    assert phone.request.read_text() == "account 32012\n"
    assert phone.request.stat().st_mode & 0o777 == 0o644
    # Asked again: still one line; another account joins it
    assert phone.ask("own", uid=32012).returncode == 0
    assert phone.ask("account", "admin2").returncode == 0
    assert phone.request.read_text() == "account 32012\naccount 32013\n"
    # Nothing happens before the restart
    assert (phone.home("anna") / "Pictures/a.jpg").exists()


def test_only_the_first_user_resets_the_phone_and_their_account(phone):
    for uid in (32012, 32013):
        r = phone.ask("phone", uid=uid)
        assert r.returncode == 1 and "only the first user" in r.stderr
        r = phone.ask("account", "main", uid=uid)
        assert r.returncode == 1 and "only its owner" in r.stderr
    assert not phone.request.exists()
    phone.ask("account", "anna")
    assert phone.ask("phone").returncode == 0
    assert phone.request.read_text() == "phone\n"
    # The phone's reset covers every account
    assert phone.ask("own").returncode == 0
    assert phone.request.read_text() == "phone\n"


@pytest.mark.parametrize("name, message", [
    ("nobody2", "does not exist"), ("root", "not a regular user"), ("aid_system", "not a regular user"),
    ("odd", "not a regular user"), ("off", "not a regular user"), ("", "not"),
])
def test_only_login_accounts_with_a_home_can_be_reset(phone, name, message):
    r = phone.ask("account", name)
    assert r.returncode == 1 and message in r.stderr
    assert not phone.request.exists()


def test_taking_a_reset_back(phone):
    phone.request.write_text("account 32012\naccount 32013\n")
    r = phone.ask("cancel", "admin2", uid=32012)
    assert r.returncode == 1 and "only an administrator" in r.stderr
    assert phone.ask("cancel", uid=32012).returncode == 0
    assert phone.request.read_text() == "account 32013\n"
    assert phone.ask("cancel", "admin2").returncode == 0
    assert not phone.request.exists()
    # Nothing scheduled: nothing to do
    assert phone.ask("cancel").returncode == 0
    # The whole phone's only by its first user
    phone.request.write_text("phone\n")
    assert phone.ask("cancel", uid=32012).returncode == 0
    assert phone.ask("cancel", "main", uid=32013).returncode == 0
    assert phone.request.read_text() == "phone\n"
    assert phone.ask("cancel").returncode == 0
    assert not phone.request.exists()


@pytest.mark.parametrize("args", [[], ["other"], ["own", "x"], ["account"], ["phone", "x"], ["cancel", "a", "b"]])
def test_request_usage(phone, args):
    r = phone.ask(*args)
    assert r.returncode == 1 and "usage" in r.stderr
    assert not phone.request.exists()


def test_request_only_through_pkexec(phone):
    r = run(["bash", ACCOUNT / "request-reset", "phone"], phone.env())
    assert r.returncode == 1 and "pkexec" in r.stderr


def test_each_command_has_its_own_question(phone):
    # One's own PIN for one's own account, an administrator's for everything else, never remembered
    actions = {}
    for action in ET.parse(ACCOUNT / "org.plinius.account.policy").getroot().iter("action"):
        notes = {a.get("key").rsplit(".", 1)[1]: a.text for a in action.iter("annotate")}
        if "argv1" in notes:
            assert notes["path"] == "/usr/lib/pocketarch-account/request-reset"
            assert action.find("defaults/allow_any").text == action.find("defaults/allow_inactive").text == "no"
            actions[notes["argv1"]] = action.find("defaults/allow_active").text
    assert actions == {"own": "auth_self", "account": "auth_admin", "phone": "auth_admin", "cancel": "yes"}


# --- reset-boot: an account ---

def test_an_account_starts_as_new(phone):
    users = phone.root / "var/lib/AccountsService/users"
    (users / "anna").write_text("[User]\nLanguages=de_DE.UTF-8;\nIcon=/var/lib/AccountsService/icons/anna\n"
                                "SystemAccount=false\n\n[com.endlessm.ParentalControls.AppFilter]\n"
                                "AppFilter=(true, ['x'])\n")
    phone.put("var/lib/AccountsService/icons/anna")
    phone.put("var/lib/plinius-face/32012.emb")
    phone.put("var/lib/plinius-face/32012.conf")
    other = phone.put("var/lib/plinius-face/32011.emb")
    wifi = phone.put("etc/NetworkManager/system-connections/home.nmconnection")
    outside = phone.put("srv/shared/keep.txt")
    (phone.home("anna") / "link").symlink_to(outside.parent)
    r = phone.boot("account 32012\n")
    assert r.returncode == 0, r.stderr
    assert is_new(phone.home("anna"))
    assert phone.home("anna").stat().st_mode & 0o777 == 0o700
    assert phone.bin.calls("chown") == [["-R", "32012:32012", str(phone.root / "home/.reset-32012")]]
    # Parental controls are not the account's to drop
    assert (users / "anna").read_text() == ("[User]\nSystemAccount=false\n\n"
                                            "[com.endlessm.ParentalControls.AppFilter]\nAppFilter=(true, ['x'])\n")
    assert not (phone.root / "var/lib/AccountsService/icons/anna").exists()
    assert [p.name for p in other.parent.iterdir()] == ["32011.emb"]
    # Everything else stays: the other accounts, the system, what a link pointed to
    assert (phone.home("main") / "Pictures/a.jpg").read_text() == "main"
    assert wifi.exists() and outside.exists()
    assert not phone.bin.calls("usermod") and not phone.bin.calls("userdel")
    assert phone.marker.exists() and not phone.request.exists()


def test_an_interrupted_reset_begins_again(phone):
    # The home is gone, a half-made new one is there: as an empty battery leaves it
    phone.put("home/.reset-32012/.bashrc", "half")
    phone.bin.stub("rm", '/usr/bin/rm "$@"')
    run(["rm", "-rf", phone.home("anna")], phone.env())
    r = phone.boot("account 32012\naccount 32013\n")
    assert r.returncode == 0, r.stderr
    assert is_new(phone.home("anna")) and is_new(phone.home("admin2"))
    assert (phone.home("anna") / ".bashrc").read_text() == "new\n"
    assert not (phone.root / "home/.reset-32012").exists()


def test_what_cannot_be_deleted_leaves_the_new_home(phone):
    phone.bin.stub("rm", 'case "$*" in *home/anna*) exit 1 ;; esac; exec /usr/bin/rm "$@"')
    r = phone.boot("account 32012\n")
    assert r.returncode == 1 and "could not delete" in r.stderr
    assert is_new(phone.home("anna"))
    aside = phone.root / "home/anna.undeleted"
    assert aside.stat().st_mode & 0o777 == 0o700
    assert ["root:root", str(aside)] in phone.bin.calls("chown")
    # Not again at the next start: that would delete what was made since
    assert not phone.request.exists()


def test_without_home_mounted_it_waits(phone):
    wants = phone.root / "etc/systemd/system/local-fs.target.wants"
    wants.mkdir(parents=True)
    (wants / "home.mount").symlink_to("/usr/lib/systemd/system/home.mount")
    r = phone.boot("phone\n", NOT_MOUNTED=1)
    assert r.returncode == 1 and "not mounted" in r.stderr
    assert phone.request.exists() and (phone.home("main") / "Pictures").exists()
    assert phone.boot().returncode == 0
    assert is_new(phone.home("main"))


@pytest.mark.parametrize("request_text", ["account 99\n", "account ../x\n", "all\n", "account 32014\n"])
def test_broken_requests_delete_nothing(phone, request_text):
    r = phone.boot(request_text)
    assert r.returncode == 1
    for name in ("main", "anna", "admin2"):
        assert (phone.home(name) / "Pictures/a.jpg").exists()
    assert not phone.request.exists()


def test_nothing_scheduled(phone):
    r = phone.boot()
    assert r.returncode == 0 and not phone.marker.exists()


def test_never_without_root_or_a_test_root(phone):
    r = run(["bash", ACCOUNT / "reset-boot"], phone.bin.env(isolated=True))
    assert r.returncode == 1 and "must be run as root" in r.stderr


# --- reset-boot: the phone ---

def test_the_phone_starts_as_new(phone):
    gone = [phone.put(p) for p in (
        "etc/NetworkManager/system-connections/home.nmconnection", "var/lib/NetworkManager/secret_key",
        "var/lib/bluetooth/00:00:5E:00:53:01/settings", "var/lib/ofono/ril", "var/lib/waydroid/waydroid.cfg",
        "etc/waydroid-extra/images/system.img", "var/lib/flatpak/app/org.example.App/x",
        "var/lib/AccountsService/users/main", "root/.ssh/authorized_keys", "root/notes",
        "etc/ssh/ssh_host_ed25519_key", "etc/plinius-widevine/enabled", "var/log/journal/0/system.journal",
        "var/lib/plinius-account/rename", "home/removed-user/old.txt", "home/.hidden/old.txt",
        "var/lib/plinius-greeter/last-user")]
    kept = [phone.put(p) for p in (
        "var/lib/bluetooth/board-address", "etc/ssh/sshd_config", "home/.plinius-swap/swapfile",
        "var/lib/plinius-crypt/look", "var/lib/plinius-kernel/previous", "var/lib/pacman/local/x/desc")]
    (phone.root / "etc/plinius-pinguard").mkdir()
    ssh = phone.put("etc/plinius-ssh.conf",
                    (PKG / "pocketarch-ssh/plinius-ssh.conf").read_text().replace("=no", "=yes"))
    r = phone.boot("phone\n")
    assert r.returncode == 0, r.stderr
    assert [str(p) for p in gone if p.exists()] == []
    assert [str(p) for p in kept if not p.exists()] == []
    # The other accounts are gone with their homes; one with its home elsewhere is no account of ours
    assert phone.bin.calls("userdel") == [["--", "anna"], ["--", "admin2"]]
    assert sorted(p.name for p in (phone.root / "home").iterdir()) == [".plinius-swap", "main"]
    assert is_new(phone.home("main"))
    # Without a PIN: the greeter's first setup (plinius-greeter-config NO_PASSWORD)
    assert phone.bin.calls("usermod") == [["-p", "*", "root"], ["-c", "", "-p", "!*", "main"]]
    assert '"!*"' in (PKG / "pocketarch-greeter/plinius-greeter-config").read_text()
    assert ssh.read_text() == (PKG / "pocketarch-ssh/plinius-ssh.conf").read_text()
    assert (phone.root / "etc/plinius-pinguard/enabled").read_text() == ""
    assert phone.marker.exists() and not phone.request.exists()


def test_the_phone_without_its_first_user_stays_as_it_is(phone):
    phone.passwd.write_text(PASSWD.replace("32011", "33011"))
    wifi = phone.put("etc/NetworkManager/system-connections/home.nmconnection")
    # Refused by request-reset already
    assert phone.ask("phone").returncode == 1
    r = phone.boot("phone\n")
    assert r.returncode == 1 and "no account with the user ID 32011" in r.stderr
    assert wifi.exists() and not phone.bin.calls("userdel")
    assert (phone.home("anna") / "Pictures/a.jpg").exists()


def test_failing_tools_do_not_stop_the_rest(phone, tmp_path):
    phone.bin.stub("userdel", "exit 1")
    phone.bin.stub("usermod", "exit 1")
    phone.put("etc/a", "x")
    lines = tmp_path / "list"
    lines.write_text("# comment\n\nnonsense /etc/a\ncreate /etc/none/x\nset /etc/none.conf a=b\ndelete /etc/a\n")
    r = phone.boot("phone\n", POCKETARCH_RESET_LIST=lines)
    assert r.returncode == 1
    assert "could not delete the account anna" in r.stderr and "keeps its PIN" in r.stderr
    assert "unknown line" in r.stderr
    assert not (phone.root / "etc/a").exists() and not (phone.root / "etc/none").exists()
    assert is_new(phone.home("main"))


def test_a_missing_list_is_a_problem(phone, tmp_path):
    r = phone.boot("phone\n", POCKETARCH_RESET_LIST=tmp_path / "none")
    assert r.returncode == 1 and "cannot read" in r.stderr
    assert is_new(phone.home("main"))


# --- reset-phone.list against the packages ---

def entries():
    for line in LIST.read_text().splitlines():
        if line and not line.startswith("#"):
            what, path, *rest = line.split(None, 2)
            yield what, path, rest[0] if rest else ""


def test_every_state_directory_of_ours_is_listed():
    listed = {path.split("/")[3] for _w, path, _r in entries() if path.startswith("/var/lib/")}
    ours = set()
    for unit in [*PKG.glob("*/*.service"), *PKG.glob("*/*.conf")]:
        for dirs in re.findall(r"^StateDirectory=(.+)$", unit.read_text(errors="replace"), re.M):
            ours |= {d.split("/")[0] for d in dirs.split()}
    assert len(ours) > 20
    assert ours - listed == set(), "new state: delete or keep it in reset-phone.list"


def test_defaults_are_those_of_the_packages():
    shipped = {}
    for what, path, value in entries():
        assert what in ("delete", "set", "create", "keep") and path.startswith("/")
        # Never a whole directory of the system
        assert path.rstrip("/*").count("/") >= 2 or path in ("/root/*", "/root/.[!.]*"), path
        if what == "set":
            shipped.setdefault(path, []).append(value)
    assert shipped
    for path, values in shipped.items():
        source = list(PKG.glob(f"*/{os.path.basename(path)}"))
        assert len(source) == 1, path
        settings = [line for line in source[0].read_text().splitlines() if re.match(r"[a-z_]+=", line)]
        assert [v for v in values if v not in settings] == [], path
        # All of them, but the addresses of servers, which Settings does not change
        assert [s for s in settings if s not in values and "://" not in s] == [], path


def test_the_reset_runs_before_anything_reads_what_it_deletes():
    unit = (ACCOUNT / "pocketarch-account-reset.service").read_text()
    assert "DefaultDependencies=no" in unit and "After=local-fs.target" in unit
    before = " ".join(re.findall(r"^Before=(.+)$", unit, re.M)).split()
    assert {"sysinit.target", "systemd-journal-flush.service", "systemd-tmpfiles-setup.service"} <= set(before)
    assert "Before=local-fs.target" in (PKG / "pocketarch-home/home.mount").read_text()


# --- forget-fingerprints ---

class Fingers:
    def __init__(self, tmp_path, fake_bin):
        self.bin = fake_bin
        self.enrolled = tmp_path / "enrolled"
        self.marker = tmp_path / "marker"
        self.marker.touch()
        fake_bin.stub("sleep")
        fake_bin.stub("busctl", f'''enrolled="{self.enrolled}"
[ "$1" = --quiet ] && shift
case "$1 $5" in
"get-property HardwareAvailable") echo "b ${{HARDWARE:-true}}" ;;
"get-property EnrolledFingers") printf 'as %s' "$(wc -l < "$enrolled")"
    while read -r f; do printf ' "%s"' "$f"; done < "$enrolled"; echo ;;
"call RemoveFinger") [ -n "$STUCK" ] || sed -i "/^$7$/d" "$enrolled"
    [ -z "$NEW" ] || grep -qx "$NEW" "$enrolled" || echo "$NEW" >> "$enrolled" ;;
esac''')
        self.script = rewritten_copy(ACCOUNT / "forget-fingerprints", tmp_path / "forget", {
            "/var/lib/plinius-account/forget-fingerprints": self.marker,
            "ready_tries=180": "ready_tries=2", "gone_tries=60": "gone_tries=2"})

    def run(self, fingers, **env):
        self.enrolled.write_text("".join(f"{f}\n" for f in fingers))
        return run([self.script], self.bin.env(isolated=True, **env))

    def removed(self):
        return [c[-1] for c in self.bin.calls("busctl") if "RemoveFinger" in c]


@pytest.fixture
def fingers(tmp_path, fake_bin):
    return Fingers(tmp_path, fake_bin)


def test_all_fingerprints_go(fingers):
    # finger_12: in the hardware only, biomd names it itself
    r = fingers.run(["right-index-finger", "finger_12"])
    assert r.returncode == 0, r.stderr
    assert sorted(fingers.removed()) == ["finger_12", "right-index-finger"]
    assert fingers.enrolled.read_text() == "" and not fingers.marker.exists()


def test_no_fingerprints(fingers):
    r = fingers.run([])
    assert r.returncode == 0, r.stderr
    assert not fingers.removed() and not fingers.marker.exists()


def test_a_finger_enrolled_meanwhile_stays(fingers):
    r = fingers.run(["finger_12"], NEW="left-thumb")
    assert r.returncode == 0, r.stderr
    assert fingers.enrolled.read_text() == "left-thumb\n" and fingers.removed() == ["finger_12"]


@pytest.mark.parametrize("env, message", [({"HARDWARE": "false"}, "sensor is not there"),
                                          ({"STUCK": "1"}, "Fingerprints left")])
def test_the_next_start_tries_again(fingers, env, message):
    r = fingers.run(["right-index-finger"], **env)
    assert r.returncode == 1 and message in r.stderr
    assert fingers.marker.exists()


# --- plinius-add-user: nothing of a removed account for the new one ---

def test_a_new_account_gets_nothing_of_a_removed_one(tmp_path, fake_bin):
    home, var = tmp_path / "home", tmp_path / "var"
    (home / "removed").mkdir(parents=True)
    old = [var / p for p in ("plinius-face/32013.emb", "plinius-pinguard/32013", "AccountsService/users/bob",
                             "AccountsService/icons/bob")]
    for f in old + [var / "plinius-face/32011.emb"]:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()
    fake_bin.stub("id", "echo 0")
    fake_bin.stub("getent", "exit 2")
    # The kept files of a removed account belong to 32012
    fake_bin.stub("find", "printf '32011 32012 '")
    for tool in ("groupadd", "useradd", "chpasswd", "busctl"):
        fake_bin.stub(tool)
    fake_bin.stub("gettext", 'printf "%s" "$1"')
    script = rewritten_copy(ACCOUNT / "plinius-add-user", tmp_path / "add-user", {
        "/etc/locale.conf": tmp_path / "locale.conf", "/home/$name": f"{home}/$name",
        "find /home": f"find {home}", "/var/lib/": f"{var}/"})
    r = run([script, "bob", "Bob"], fake_bin.env(isolated=True), input="1234\n")
    assert r.returncode == 0, r.stderr
    assert fake_bin.calls("groupadd") == [["-g", "32013", "--", "bob"]]
    assert [str(f) for f in old if f.exists()] == []
    assert (var / "plinius-face/32011.emb").exists()
