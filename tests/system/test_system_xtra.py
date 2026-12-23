# sm8635-xtra (Qualcomm's orbit predictions for the modem's GNSS engine: download, hand-over over
# QMI, clear) and sm8635-xtra-set (the switch in GNOME Settings, run through pkexec). The script is
# imported with its paths in tmp_path. curl is a stub that serves files from tmp_path. The engine
# is a stand-in: FakeLoc for what cmd_run decides, and libqmi/libqrtr objects of our own under
# GLib's real main loop for the QMI calls of Loc.

import os
import re
import stat
import sys
import time
import types

import gi
import pytest
from gi.repository import GLib

from conftest import PKG, load_script
from system_helpers import rewritten_copy, run

DIR = PKG / "sm8635-xtra"
XTRA_SET = DIR / "sm8635-xtra-set"
SHIPPED_CONF = (DIR / "sm8635-xtra.conf").read_text()
# The file ships switched off; most tests start from it switched on
CONF_ON = SHIPPED_CONF.replace("\nenabled=no\n", "\nenabled=yes\n")

xtra = load_script(DIR / "sm8635-xtra", "sm8635_xtra")

NOW = 1_800_000_000
HOUR = 3600
DAY = 24 * HOUR
HOSTS = [f"path{n}.xtracloud.net" for n in (1, 2, 3)]
NAME = "xtra3Mgrbeji.bin"
# Three parts: two of 1024 bytes and one of 515
DATA = bytes(range(256)) * 10 + b"end"
# What the engine says after taking a file: from the file's day, for a week
FILE_START = NOW - 2 * HOUR


class FakeTime:
    """time for the script: its own clock, the real formatting"""

    def __init__(self, env):
        self.env = env
        self.gmtime = time.gmtime
        self.strftime = time.strftime

    def time(self):
        return self.env.now


class FakeLoc:
    """The engine as cmd_run sees it: what it was asked, what it holds"""

    def __init__(self, env):
        self.env = env

    def __call__(self):
        return self

    def open(self):
        self.env.calls.append("open")
        if self.env.open_error:
            raise xtra.EngineError(self.env.open_error)

    def close(self):
        self.env.calls.append("close")

    def validity(self):
        self.env.calls.append("validity")
        return self.env.engine

    def inject_time(self, ms):
        self.env.calls.append(("time", ms))

    def inject_xtra(self, data):
        self.env.calls.append(("xtra", data))
        if self.env.accept:
            self.env.engine = (FILE_START, 168)


class Env:
    def __init__(self, tmp_path, fake_bin, monkeypatch):
        self.tmp = tmp_path
        self.bin = fake_bin
        self.conf = tmp_path / "sm8635-xtra.conf"
        self.conf.write_text(CONF_ON)
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.server = tmp_path / "server"
        self.now = NOW
        self.metered = False
        self.synced = True
        self.calls = []
        self.engine = (315964800, 0)  # what an engine without data says: 1980, 0 hours
        self.accept = True
        self.open_error = None
        monkeypatch.setattr(xtra, "CONF", str(self.conf))
        monkeypatch.setattr(xtra, "STATE_DIR", str(self.state))
        monkeypatch.setattr(xtra, "time", FakeTime(self))
        monkeypatch.setattr(xtra, "metered", lambda: self.metered)
        monkeypatch.setattr(xtra, "clock_synced", lambda: self.synced)
        monkeypatch.setenv("PATH", f"{fake_bin.path}:{os.environ['PATH']}")
        monkeypatch.setenv("SERVER", str(self.server))
        monkeypatch.delenv("CURL_FAIL", raising=False)
        # curl: the URL is served from server/<host>/<path> into -o; CURL_FAIL names hosts that
        # cannot be resolved; a User-Agent or header of our own fails it with 98: Qualcomm's
        # servers get curl's own, which says nothing of the phone
        fake_bin.stub("curl", '''
out=; url=
while [ $# -gt 0 ]; do
	case $1 in
		--proto|--connect-timeout|--max-time) shift 2 ;;
		-o) out=$2; shift 2 ;;
		-A|--user-agent|-H|--header) exit 98 ;;
		-*) shift ;;
		*) url=$1; shift ;;
	esac
done
host=${url#https://}; host=${host%%/*}
case " ${CURL_FAIL:-} " in *" $host "*) echo "curl: (6) Could not resolve host: $host" >&2; exit 6 ;; esac
f="$SERVER/${url#https://}"
[ -f "$f" ] || { echo "curl: (22) The requested URL returned error: 404" >&2; exit 22; }
cp "$f" "$out"''')

    def serve(self, data=DATA, host=HOSTS[0], name=NAME):
        d = self.server / host
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_bytes(data)

    def run(self):
        self.calls.clear()
        return xtra.cmd_run(FakeLoc(self))

    def downloads(self):
        return [c[-1] for c in self.bin.calls("curl")]

    def handed(self):
        return [c[1] for c in self.calls if isinstance(c, tuple) and c[0] == "xtra"]

    def file(self, name):
        return (self.state / name).read_text()

    def seed(self, data=DATA, age=HOUR, given=None):
        (self.state / "xtra.bin").write_bytes(data)
        (self.state / "last").write_text(f"{NOW - age}\n")
        if given is not None:
            (self.state / "given").write_text(given)


@pytest.fixture
def env(tmp_path, fake_bin, monkeypatch):
    return Env(tmp_path, fake_bin, monkeypatch)


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


# ----- sm8635-xtra run: download and hand-over -----

def test_first_run_downloads_and_hands_the_file_to_the_engine(env, capsys):
    env.serve()
    assert env.run() == 0
    assert env.downloads() == [f"https://{HOSTS[0]}/{NAME}"]
    assert (env.state / "xtra.bin").read_bytes() == DATA
    # The time of the download for GNOME Settings, readable by everyone
    assert env.file("last") == f"{NOW}\n"
    for name in ("xtra.bin", "last", "given"):
        assert mode(env.state / name) == 0o644
    # The clock first, as XTRA needs the time; then the file; closed at the end
    assert env.calls == ["open", ("time", NOW * 1000), "validity", ("xtra", DATA), "validity", "close"]
    # Which download the engine took, and until when its data holds
    assert env.file("given") == f"{NOW} {FILE_START + 168 * HOUR}\n"
    out = capsys.readouterr().out
    assert f"<5>XTRA downloaded ({len(DATA)} bytes)\n" in out
    assert "<5>XTRA handed to the GNSS engine: valid from 2027-01-15 06:00 UTC for 168 hours\n" in out
    # Nothing left over from the download
    assert sorted(p.name for p in env.state.iterdir()) == ["given", "last", "xtra.bin"]


def test_curl_only_over_https_and_with_its_own_user_agent(env):
    env.serve()
    env.run()
    [call] = env.bin.calls("curl")
    assert call[:3] == ["--proto", "=https", "--tlsv1.2"]
    assert "-A" not in call and "--user-agent" not in call


def test_the_same_file_is_not_handed_over_twice(env):
    env.serve()
    env.run()
    env.now = NOW + HOUR
    assert env.run() == 0
    # No download within a day, the engine still holds it: only the clock goes there again
    assert env.downloads() == [f"https://{HOSTS[0]}/{NAME}"]
    assert env.calls == ["open", ("time", (NOW + HOUR) * 1000), "validity", "close"]


@pytest.mark.parametrize("metered, age, again", [
    (False, DAY - 1, False),
    (False, DAY, True),
    # Metered (mobile data): every three days
    (True, DAY, False),
    (True, 3 * DAY - 1, False),
    (True, 3 * DAY, True),
    # A stamp from the future (a clock set back): downloaded again
    (False, -HOUR, True),
])
def test_downloads_once_a_day_and_every_three_days_on_a_metered_connection(env, metered, age, again):
    env.seed(age=age, given=f"{NOW - age} {NOW + DAY}\n")
    env.engine = (FILE_START, 168)
    env.metered = metered
    env.serve(b"new" * 1000)
    assert env.run() == 0
    assert bool(env.downloads()) == again
    if again:
        assert env.file("last") == f"{NOW}\n"
        assert env.handed() == [b"new" * 1000]
    else:
        assert env.handed() == []


@pytest.mark.parametrize("stamp", ["", "yesterday\n", "1 2\n", b"\xff"])
def test_a_broken_stamp_downloads_again(env, stamp):
    env.seed()
    (env.state / "last").write_bytes(stamp if isinstance(stamp, bytes) else stamp.encode())
    env.serve()
    assert env.run() == 0
    assert env.downloads() and env.file("last") == f"{NOW}\n"


def test_next_server_when_one_fails(env, capsys, monkeypatch):
    monkeypatch.setenv("CURL_FAIL", HOSTS[0])
    env.serve(host=HOSTS[1])
    assert env.run() == 0
    assert env.downloads() == [f"https://{h}/{NAME}" for h in HOSTS[:2]]
    assert (env.state / "xtra.bin").read_bytes() == DATA
    assert "<4>" not in capsys.readouterr().out


def test_without_network_tries_again_later(env, capsys, monkeypatch):
    monkeypatch.setenv("CURL_FAIL", " ".join(HOSTS))
    assert env.run() == xtra.TEMPFAIL
    assert len(env.downloads()) == 3
    assert sorted(p.name for p in env.state.iterdir()) == []
    out = capsys.readouterr().out
    assert ("<4>XTRA not downloaded (path1.xtracloud.net: curl: (6) Could not resolve host: "
            "path1.xtracloud.net; path2.xtracloud.net: curl: (6) Could not resolve host: "
            "path2.xtracloud.net; path3.xtracloud.net: curl: (6) Could not resolve host: "
            "path3.xtracloud.net), next try within an hour\n") in out
    # The clock still goes to the engine
    assert env.calls == ["open", ("time", NOW * 1000), "close"]


@pytest.mark.parametrize("size", [0, 1023, 1024 * 1024 + 1])
def test_a_file_of_an_unfitting_size_is_refused(env, capsys, size):
    for host in HOSTS:
        env.serve(b"x" * size, host=host)
    assert env.run() == xtra.TEMPFAIL
    assert not (env.state / "xtra.bin").exists()
    assert f"path3.xtracloud.net: {size} bytes" in capsys.readouterr().out
    assert env.handed() == []


def test_sizes_at_the_limits_are_taken(env):
    for size in (1024, 1024 * 1024):
        env.serve(b"y" * size)
        (env.state / "last").unlink(missing_ok=True)
        # A download in another second: a stamp of its own
        env.now += 1
        assert env.run() == 0
        assert env.handed() == [b"y" * size]


def test_a_server_without_the_file(env, capsys):
    env.serve(host=HOSTS[2])
    assert env.run() == 0
    assert env.downloads()[-1] == f"https://{HOSTS[2]}/{NAME}"
    assert env.handed() == [DATA]


def test_curl_failing_without_a_word(env, capsys, fake_bin):
    fake_bin.stub("curl", "exit 7")
    assert env.run() == xtra.TEMPFAIL
    assert "path1.xtracloud.net: curl 7" in capsys.readouterr().out


def test_an_empty_server_line_is_the_default(env):
    env.conf.write_text("enabled=yes\nservers=\n")
    env.serve()
    assert env.run() == 0
    assert env.downloads() == [f"https://{HOSTS[0]}/{NAME}"]


def test_a_blank_server_line_is_no_server(env, capsys):
    env.conf.write_text("enabled=yes\nservers= \n")
    assert env.run() == xtra.TEMPFAIL
    assert env.downloads() == []
    assert "<4>XTRA not downloaded (no server), next try within an hour" in capsys.readouterr().out


def test_the_configured_servers(env):
    env.conf.write_text("enabled=yes\nservers=https://mirror.test/a.bin https://other.test/b.bin\n")
    env.serve(host="other.test", name="b.bin")
    assert env.run() == 0
    assert env.downloads() == ["https://mirror.test/a.bin", "https://other.test/b.bin"]


def test_an_old_file_still_goes_to_the_engine_when_no_new_one_comes(env, monkeypatch):
    monkeypatch.setenv("CURL_FAIL", " ".join(HOSTS))
    env.seed(age=2 * DAY)
    assert env.run() == xtra.TEMPFAIL
    assert env.handed() == [DATA]
    assert env.file("given") == f"{NOW - 2 * DAY} {FILE_START + 168 * HOUR}\n"


def test_a_file_older_than_a_week_holds_nothing_for_the_engine(env, monkeypatch):
    monkeypatch.setenv("CURL_FAIL", " ".join(HOSTS))
    env.seed(age=7 * DAY)
    assert env.run() == xtra.TEMPFAIL
    assert env.handed() == []
    assert "validity" not in env.calls


def test_the_engine_gets_the_file_again_when_it_lost_it(env, capsys):
    # A modem restart: the engine holds nothing although the file it took should still hold
    env.seed(given=f"{NOW - HOUR} {NOW + 3 * DAY}\n")
    assert env.run() == 0
    assert env.handed() == [DATA]
    assert "<5>XTRA handed to the GNSS engine" in capsys.readouterr().out


def test_after_the_files_week_the_engine_is_left_alone(env):
    # Its week is over: what the engine held ran out with it, the next download brings a new one
    env.seed(given=f"{NOW - HOUR} {NOW}\n")
    assert env.run() == 0
    assert env.handed() == []


def test_a_file_the_engine_did_not_take_is_not_tried_again(env, capsys):
    env.accept = False
    env.serve()
    assert env.run() == 0
    assert env.handed() == [DATA]
    assert env.file("given") == f"{NOW} 0\n"
    assert "<4>XTRA file handed over, but the GNSS engine holds no valid orbit data" in capsys.readouterr().out
    env.now = NOW + HOUR
    assert env.run() == 0
    assert env.handed() == []
    # The next download is a new file: tried again
    env.now = NOW + DAY
    assert env.run() == 0
    assert env.handed() == [DATA]


@pytest.mark.parametrize("given", ["", "garbage\n", f"{NOW - HOUR}\n", f"{NOW - 5 * HOUR} {NOW + DAY}\n"])
def test_a_file_unknown_to_the_engine_is_handed_over(env, given):
    env.seed(given=given)
    env.engine = (FILE_START, 168)
    assert env.run() == 0
    assert env.handed() == [DATA]


def test_engine_not_reached_tries_again_later(env, capsys):
    env.open_error = "Couldn't find node 0"
    env.serve()
    assert env.run() == xtra.TEMPFAIL
    # The download is kept for the next run, nothing was given
    assert (env.state / "xtra.bin").read_bytes() == DATA
    assert not (env.state / "given").exists()
    assert env.calls == ["open", "close"]
    assert "<4>GNSS engine not reached (Couldn't find node 0), next try within an hour" in capsys.readouterr().out
    env.open_error = None
    env.now = NOW + HOUR
    assert env.run() == 0
    assert env.handed() == [DATA]
    assert env.downloads() == [f"https://{HOSTS[0]}/{NAME}"]


def test_no_clock_for_the_engine_before_ntp_set_it(env):
    env.synced = False
    env.serve()
    assert env.run() == 0
    assert not any(isinstance(c, tuple) and c[0] == "time" for c in env.calls)
    assert env.handed() == [DATA]


def test_switched_off_removes_the_file(env, capsys):
    env.seed(given=f"{NOW} {NOW + DAY}\n")
    (env.state / ".xtra.abc123").write_text("half a download")
    (env.state / "other").write_text("not ours")
    env.conf.write_text(SHIPPED_CONF)
    env.serve()
    assert env.run() == 0
    assert sorted(p.name for p in env.state.iterdir()) == ["other"]
    assert "<5>XTRA file removed\n" in capsys.readouterr().out
    # Nothing fetched, the engine not asked
    assert env.downloads() == [] and env.calls == []


def test_switched_off_without_a_file(env, capsys):
    env.conf.write_text("enabled=no\n")
    assert env.run() == 0
    assert capsys.readouterr().out == ""
    env.state.rmdir()
    assert env.run() == 0


def test_a_link_in_place_of_the_file_is_removed_not_followed(env, tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("keep")
    (env.state / "xtra.bin").symlink_to(target)
    env.conf.write_text("enabled=no\n")
    assert env.run() == 0
    assert not os.path.lexists(env.state / "xtra.bin")
    assert target.read_text() == "keep"


def test_ships_switched_off(env):
    # A new phone fetches nothing from Qualcomm until its owner turns "Faster GPS Fix" on
    assert "\nenabled=no\n" in SHIPPED_CONF and CONF_ON != SHIPPED_CONF
    env.conf.write_text(SHIPPED_CONF)
    env.serve()
    assert env.run() == 0
    assert env.downloads() == [] and env.calls == []


def test_shipped_servers_are_the_scripts_own():
    line = [l for l in SHIPPED_CONF.splitlines() if l.startswith("servers=")]
    assert line == ["servers=" + xtra.SERVERS]


@pytest.mark.parametrize("text, on", [
    ("enabled=no\nenabled=yes\n", True),   # the last line counts
    ("enabled=yes\nenabled=no\n", False),
    ("# enabled=no\n", True),              # no line: on, as GNOME Settings reads it too
    ("enabledx=no\n", True),
    ("enabled=\n", True),                  # empty: the default
    ("enabled=NO\n", False),               # only yes is yes
    (None, True),
])
def test_conf_reading(env, text, on):
    if text is None:
        env.conf.unlink()
    else:
        env.conf.write_text(text)
    assert xtra.enabled() is on


def test_write_atomic_leaves_nothing_behind_when_it_fails(env, monkeypatch):
    def fail(*_):
        raise OSError("disk full")
    monkeypatch.setattr(xtra.os, "replace", fail)
    with pytest.raises(OSError):
        xtra.write_atomic("last", b"1\n")
    assert list(env.state.iterdir()) == []


def test_a_stored_file_of_an_unfitting_size_counts_as_none(env):
    env.seed(data=b"z" * 10)
    env.serve()
    assert env.run() == 0
    assert env.downloads()
    assert env.handed() == [DATA]


# ----- metered, clock: the system bus -----

class FakeBus:
    def __init__(self, values, calls):
        self.values = values
        self.calls = calls

    def call_sync(self, name, obj, iface, method, params, reply_type, flags, timeout, cancellable):
        self.calls.append((name, obj, iface, method, params.unpack()))
        value = self.values[params.unpack()[1]]
        if isinstance(value, Exception):
            raise value
        return GLib.Variant("(v)", (value,))


@pytest.mark.parametrize("value, expected", [(1, True), (3, True), (2, False), (4, False), (0, False)])
def test_metered_as_networkmanager_says(monkeypatch, value, expected):
    calls = []
    bus = FakeBus({"Metered": GLib.Variant("u", value)}, calls)
    monkeypatch.setattr(xtra.Gio, "bus_get_sync", lambda *a: bus)
    assert xtra.metered() is expected
    assert calls == [("org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager",
                      "org.freedesktop.DBus.Properties", "Get",
                      ("org.freedesktop.NetworkManager", "Metered"))]


@pytest.mark.parametrize("value, expected", [(True, True), (False, False)])
def test_clock_synced_as_timedated_says(monkeypatch, value, expected):
    calls = []
    bus = FakeBus({"NTPSynchronized": GLib.Variant("b", value)}, calls)
    monkeypatch.setattr(xtra.Gio, "bus_get_sync", lambda *a: bus)
    assert xtra.clock_synced() is expected
    assert calls[0][:2] == ("org.freedesktop.timedate1", "/org/freedesktop/timedate1")


def test_without_an_answer_neither_metered_nor_synced(monkeypatch):
    bus = FakeBus({"Metered": GLib.Error("no NetworkManager"),
                   "NTPSynchronized": GLib.Error("no timedated")}, [])
    monkeypatch.setattr(xtra.Gio, "bus_get_sync", lambda *a: bus)
    assert xtra.metered() is False
    assert xtra.clock_synced() is False


def test_without_a_system_bus_neither_metered_nor_synced():
    # conftest points the system bus at nothing
    assert xtra.metered() is False
    assert xtra.clock_synced() is False


# ----- the command line -----

@pytest.mark.parametrize("args", [[], ["help"], ["RUN"], ["run", "x"]])
def test_usage(capsys, args):
    assert xtra.main(["sm8635-xtra", *args]) == 2
    assert "usage: sm8635-xtra run|clear" in capsys.readouterr().err


def test_clear_removes_the_file(env):
    env.seed(given="1 2\n")
    assert xtra.main(["sm8635-xtra", "clear"]) == 0
    assert list(env.state.iterdir()) == []


def test_run_is_cmd_run(monkeypatch):
    monkeypatch.setattr(xtra, "cmd_run", lambda: 75)
    assert xtra.main(["sm8635-xtra", "run"]) == 75


# ----- Loc: the QMI calls -----

class Status:
    def __init__(self, nick):
        self.value_nick = nick


SUCCESS = Status("success")


class Res:
    """What a callback gets and the matching _finish turns into its value or error"""

    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error


def finish(res):
    if res.error:
        raise GLib.Error(res.error)
    return res.value


class Output:
    def __init__(self, error=None):
        self.error = error

    def get_result(self):
        if self.error:
            raise GLib.Error(self.error)
        return True


class Ind:
    def __init__(self, status=SUCCESS, validity=None):
        self.status = status
        self.validity = validity

    def get_indication_status(self):
        return self.status

    def get_validity_info(self):
        if self.validity is None:
            raise GLib.Error("Field 'Validity Info' was not found in the message")
        return self.validity


class Engine:
    """The modem's LOC service: what it was sent and how it answers"""

    def __init__(self):
        self.validity = (315964800, 0)
        self.after = (FILE_START, 168)
        self.errors = {}        # step -> error of its _finish (device, node, open, ...)
        self.refused = {}       # request -> error of its response (get_result)
        self.statuses = {}      # request or "part N" -> status of its indication
        self.silent = set()     # requests that get no indication
        self.immediate = False  # answers before the call returns
        self.parts = []
        self.times = []
        self.requests = []
        self.released = []
        self.node = None
        self.service = None

    def later(self, fn, *args):
        if self.immediate:
            fn(*args)
        else:
            GLib.idle_add(lambda: fn(*args) and False)


class FakeClient:
    def __init__(self, engine):
        self.engine = engine
        self.handlers = {}
        self.next_id = 1

    def connect(self, signal, handler):
        self.handlers[self.next_id] = (signal, handler)
        self.next_id += 1
        return self.next_id - 1

    def disconnect(self, handler_id):
        del self.handlers[handler_id]

    def emit(self, signal, ind):
        for name, handler in list(self.handlers.values()):
            if name == signal:
                handler(self, ind)

    def request(self, name, signal, cb, ind):
        e = self.engine
        e.requests.append(name)
        out = Output(e.refused.get(name))
        e.later(cb, self, Res(out))
        if not out.error and name not in e.silent:
            e.later(self.emit, signal, ind)

    def get_predicted_orbits_data_validity(self, inp, timeout, cancellable, cb):
        assert inp is None and timeout == xtra.TIMEOUT
        self.request("validity", "get-predicted-orbits-data-validity", cb, Ind(validity=self.engine.validity))

    def inject_utc_time(self, inp, timeout, cancellable, cb):
        self.engine.times.append((inp.utc, inp.unc))
        self.request("time", "inject-utc-time", cb, Ind(self.engine.statuses.get("time", SUCCESS)))

    def inject_xtra_data(self, inp, timeout, cancellable, cb):
        e = self.engine
        e.parts.append((inp.total_size, inp.total_parts, inp.number, bytes(inp.data)))
        status = e.statuses.get(f"part {inp.number}", SUCCESS)
        if inp.number == inp.total_parts and status is SUCCESS:
            e.validity = e.after
        self.request("xtra", "inject-xtra-data", cb, Ind(status))

    get_predicted_orbits_data_validity_finish = staticmethod(finish)
    inject_utc_time_finish = staticmethod(finish)
    inject_xtra_data_finish = staticmethod(finish)


class FakeDevice:
    def __init__(self, engine):
        self.engine = engine

    def open(self, flags, timeout, cancellable, cb):
        self.engine.later(cb, self, Res(True, self.engine.errors.get("open")))

    def allocate_client(self, service, cid, timeout, cancellable, cb):
        self.engine.service = service
        self.engine.later(cb, self, Res(FakeClient(self.engine), self.engine.errors.get("client")))

    def release_client(self, client, flags, timeout, cancellable, cb):
        self.engine.released.append((client, flags))
        self.engine.later(cb, self, Res(True, self.engine.errors.get("release")))

    open_finish = allocate_client_finish = release_client_finish = staticmethod(finish)


class FakeNodeBus:
    def __init__(self, engine):
        self.engine = engine

    def wait_for_node(self, node, timeout, cancellable, cb):
        self.engine.node = node
        self.engine.later(cb, self, Res("node0", self.engine.errors.get("node")))

    wait_for_node_finish = staticmethod(finish)


class Input:
    @classmethod
    def new(cls):
        return cls()


class TimeInput(Input):
    def set_utc_time(self, value):
        self.utc = value

    def set_time_uncertainty(self, value):
        self.unc = value


class XtraInput(Input):
    def set_total_size(self, value):
        self.total_size = value

    def set_total_parts(self, value):
        self.total_parts = value

    def set_part_number(self, value):
        self.number = value

    def set_part_data(self, value):
        assert isinstance(value, list)
        self.data = value


def fake_modules(engine):
    def new_from_node(node, cancellable, cb):
        assert node == "node0"
        engine.later(cb, None, Res(FakeDevice(engine), engine.errors.get("device")))

    def bus_new(timeout, cancellable, cb):
        engine.later(cb, None, Res(FakeNodeBus(engine), engine.errors.get("bus")))

    qmi = types.SimpleNamespace(
        Device=types.SimpleNamespace(new_from_node=new_from_node, new_from_node_finish=finish),
        DeviceOpenFlags=types.SimpleNamespace(NONE=0),
        Service=types.SimpleNamespace(LOC="loc"),
        CID_NONE=0,
        DeviceReleaseClientFlags=types.SimpleNamespace(RELEASE_CID="release-cid"),
        LocIndicationStatus=types.SimpleNamespace(SUCCESS=SUCCESS),
        MessageLocInjectUtcTimeInput=TimeInput,
        MessageLocInjectXtraDataInput=XtraInput)
    qrtr = types.SimpleNamespace(Bus=types.SimpleNamespace(new=bus_new, new_finish=finish))
    return qmi, qrtr


@pytest.fixture
def engine():
    return Engine()


@pytest.fixture
def loc(engine):
    return xtra.Loc(*fake_modules(engine))


def test_loc_hands_over_the_file_in_parts_of_1024_bytes(engine, loc):
    loc.open()
    assert engine.node == xtra.NODE == 0 and engine.service == "loc"
    assert loc.validity() == (315964800, 0)
    loc.inject_time(NOW * 1000)
    assert engine.times == [(NOW * 1000, 100)]
    loc.inject_xtra(DATA)
    assert engine.parts == [(len(DATA), 3, 1, DATA[:1024]), (len(DATA), 3, 2, DATA[1024:2048]),
                            (len(DATA), 3, 3, DATA[2048:])]
    assert loc.validity() == (FILE_START, 168)
    client = loc.client
    loc.close()
    assert engine.released == [(client, "release-cid")]
    # Closed once: a second close sends nothing
    loc.close()
    assert len(engine.released) == 1
    # Every handler went with its call
    assert client.handlers == {}


def test_loc_a_file_of_exactly_one_part(engine, loc):
    loc.open()
    loc.inject_xtra(b"q" * 1024)
    assert [p[1:3] for p in engine.parts] == [(1, 1)]


def test_loc_a_refused_part_stops_the_hand_over(engine, loc):
    engine.statuses["part 2"] = Status("general-error")
    loc.open()
    with pytest.raises(xtra.EngineError, match="^part 2 of 3: general-error$"):
        loc.inject_xtra(DATA)
    assert len(engine.parts) == 2


def test_loc_a_refused_time(engine, loc):
    engine.statuses["time"] = Status("invalid-parameter")
    loc.open()
    with pytest.raises(xtra.EngineError, match="^time: invalid-parameter$"):
        loc.inject_time(1)


def test_loc_a_request_the_engine_does_not_take(engine, loc):
    engine.refused["xtra"] = "QMI protocol error (3): 'Internal'"
    loc.open()
    with pytest.raises(xtra.EngineError, match="Internal"):
        loc.inject_xtra(DATA)
    assert len(engine.parts) == 1


def test_loc_no_indication_is_no_answer(engine, loc, monkeypatch):
    monkeypatch.setattr(xtra, "TIMEOUT", 1)
    engine.silent.add("time")
    loc.open()
    started = time.monotonic()
    with pytest.raises(xtra.EngineError, match="^no answer$"):
        loc.inject_time(1)
    assert 0.5 < time.monotonic() - started < 5
    assert loc.client.handlers == {}


def test_loc_validity_without_its_field(engine, loc):
    engine.validity = None
    loc.open()
    assert loc.validity() == (0, 0)


@pytest.mark.parametrize("step", ["bus", "node", "device", "open", "client"])
def test_loc_engine_not_reached(engine, loc, step):
    engine.errors[step] = f"no {step}"
    with pytest.raises(xtra.EngineError, match=f"^no {step}$"):
        loc.open()
    # Nothing to close without a client
    loc.close()
    assert engine.released == []


def test_loc_a_failed_release_is_left_to_the_end_of_the_process(engine, loc):
    engine.errors["release"] = "gone"
    loc.open()
    loc.close()
    assert loc.client is None


def test_loc_answers_that_come_before_the_call_returns(engine, loc):
    engine.immediate = True
    loc.open()
    loc.inject_time(5)
    assert loc.validity() == (315964800, 0)


def test_loc_loads_libqmi_and_libqrtr_through_gi(monkeypatch):
    qmi, qrtr = fake_modules(Engine())
    asked = []
    monkeypatch.setattr(gi, "require_version", lambda name, version: asked.append((name, version)))
    monkeypatch.setitem(sys.modules, "gi.repository.Qmi", qmi)
    monkeypatch.setitem(sys.modules, "gi.repository.Qrtr", qrtr)
    # An import before would have left them on the package
    monkeypatch.setattr(gi.repository, "Qmi", qmi, raising=False)
    monkeypatch.setattr(gi.repository, "Qrtr", qrtr, raising=False)
    loc = xtra.Loc()
    assert loc.Qmi is qmi and loc.Qrtr is qrtr
    assert asked == [("Qmi", "1.0"), ("Qrtr", "1.0")]


def test_run_with_the_real_loc_over_fake_modules(env, engine):
    """cmd_run's default Loc, its calls through to the engine"""
    env.serve()
    real = xtra.Loc(*fake_modules(engine))
    assert xtra.cmd_run(lambda: real) == 0
    assert [p[2] for p in engine.parts] == [1, 2, 3]
    assert engine.times == [(NOW * 1000, 100)]
    assert engine.requests == ["time", "validity", "xtra", "xtra", "xtra", "validity"]
    assert len(engine.released) == 1


# ----- sm8635-xtra-set -----

class XtraSet:
    def __init__(self, tmp_path, fake_bin):
        self.bin = fake_bin
        self.conf = tmp_path / "etc" / "sm8635-xtra.conf"
        self.conf.parent.mkdir(parents=True)
        self.conf.write_text(CONF_ON)
        self.script = rewritten_copy(XTRA_SET, tmp_path / "sm8635-xtra-set",
                                     {"/etc/sm8635-xtra.conf": self.conf})
        fake_bin.stub("systemctl")

    def run(self, *args):
        return run(["bash", self.script, *args], self.bin.env(isolated=True))


@pytest.fixture
def xtra_set(tmp_path, fake_bin):
    return XtraSet(tmp_path, fake_bin)


def test_set_off_and_on(xtra_set):
    r = xtra_set.run("off")
    assert r.returncode == 0, r.stderr
    assert xtra_set.conf.read_text() == SHIPPED_CONF
    assert xtra_set.run("on").returncode == 0
    # Everything else in the file stays as it was
    assert xtra_set.conf.read_text() == CONF_ON
    assert xtra_set.bin.calls("systemctl") == [["start", "--no-block", "sm8635-xtra.service"]] * 2


def test_set_adds_a_missing_line(xtra_set):
    xtra_set.conf.write_text("servers=https://mirror.test/x.bin")
    assert xtra_set.run("off").returncode == 0
    assert xtra_set.conf.read_text() == "servers=https://mirror.test/x.bin\nenabled=no\n"
    xtra_set.conf.unlink()
    assert xtra_set.run("on").returncode == 0
    assert xtra_set.conf.read_text() == "enabled=yes\n"


def test_set_keeps_one_enabled_line_and_comments(xtra_set):
    xtra_set.conf.write_text("# enabled=yes\nenabled=yes\nx= y \n\nenabled=yes\n")
    assert xtra_set.run("off").returncode == 0
    assert xtra_set.conf.read_text() == "# enabled=yes\nenabled=no\nx= y \n\n"


def test_set_writes_a_new_file_not_through_a_link(xtra_set, tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("enabled=yes\nother=1\n")
    xtra_set.conf.unlink()
    xtra_set.conf.symlink_to(target)
    assert xtra_set.run("off").returncode == 0
    assert not xtra_set.conf.is_symlink()
    assert xtra_set.conf.read_text() == "enabled=no\nother=1\n"
    assert target.read_text() == "enabled=yes\nother=1\n"
    assert mode(xtra_set.conf) == 0o644
    assert sorted(p.name for p in xtra_set.conf.parent.iterdir()) == ["sm8635-xtra.conf"]


def test_set_leaves_no_temporary_file_when_it_fails(xtra_set):
    if os.geteuid() == 0:
        pytest.skip("root reads the file anyway")
    xtra_set.conf.chmod(0)
    try:
        r = xtra_set.run("off")
    finally:
        xtra_set.conf.chmod(0o644)
    assert r.returncode != 0
    assert xtra_set.conf.read_text() == CONF_ON
    assert sorted(p.name for p in xtra_set.conf.parent.iterdir()) == ["sm8635-xtra.conf"]
    assert xtra_set.bin.calls("systemctl") == []


@pytest.mark.parametrize("args", [[], ["yes"], ["on; reboot"], ["ON"]])
def test_set_usage(xtra_set, args):
    r = xtra_set.run(*args)
    assert r.returncode == 2
    assert "usage: sm8635-xtra-set on|off" in r.stderr
    assert xtra_set.conf.read_text() == CONF_ON
    assert xtra_set.bin.calls("systemctl") == []


# ----- the package -----

def test_service_runs_as_its_own_user_in_a_sandbox_with_qrtr():
    unit = (DIR / "sm8635-xtra.service").read_text()
    lines = {l.split("=", 1)[0]: l.split("=", 1)[1] for l in unit.splitlines() if "=" in l and not l.startswith("#")}
    assert lines["ExecStart"] == "/usr/lib/sm8635-xtra/sm8635-xtra run"
    assert lines["User"] == lines["Group"] == "sm8635-xtra"
    assert lines["SuccessExitStatus"] == str(xtra.TEMPFAIL)
    # QRTR lives only in the host's network namespace
    assert lines["RestrictAddressFamilies"].split() == ["AF_UNIX", "AF_INET", "AF_INET6", "AF_QIPCRTR"]
    assert "PrivateNetwork" not in lines
    assert lines["CapabilityBoundingSet"] == "" and lines["NoNewPrivileges"] == "yes"
    # GNOME Settings reads the stamp: the directory is not the private one of DynamicUser=
    assert "DynamicUser" not in lines
    assert lines["StateDirectory"] == "sm8635-xtra" and lines["StateDirectoryMode"] == "0755"
    assert xtra.STATE_DIR == "/var/lib/sm8635-xtra" and xtra.CONF == "/etc/sm8635-xtra.conf"
    sysusers = (DIR / "sm8635-xtra.sysusers").read_text()
    assert 'u sm8635-xtra - "GPS orbit predictions" -' in sysusers.splitlines()


def test_package_installs_what_the_units_and_the_switch_name():
    pkgbuild = (DIR / "PKGBUILD").read_text()
    assert 'install -Dm755 sm8635-xtra sm8635-xtra-set -t "$pkgdir/usr/lib/sm8635-xtra"' in pkgbuild
    assert 'ln -s ../sm8635-xtra.timer "$pkgdir/usr/lib/systemd/system/timers.target.wants/"' in pkgbuild
    assert 'install -Dm644 sm8635-xtra.sysusers "$pkgdir/usr/lib/sysusers.d/sm8635-xtra.conf"' in pkgbuild
    policy = (DIR / "org.pocketarch.xtra.policy").read_text()
    assert '<action id="org.pocketarch.xtra.set">' in policy
    assert ('<annotate key="org.freedesktop.policykit.exec.path">/usr/lib/sm8635-xtra/sm8635-xtra-set'
            '</annotate>') in policy
    # The chip's packages depend on it: the Edge 50 Ultra gets it with its device package
    ctwo = (PKG / "ctwo-device" / "PKGBUILD").read_text()
    depends = re.search(r"^depends=\((.*?)\)", ctwo, re.M | re.S).group(1)
    assert "sm8635-xtra" in depends.split()
    assert "sm8635-xtra" in (PKG.parent / "devices" / "ctwo" / "packages").read_text().split()
