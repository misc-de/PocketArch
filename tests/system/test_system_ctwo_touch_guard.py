# ctwo-touch-guard (ctwo-device): the Ultra's touch controller reset when Motorola's driver sent it
# into its gesture mode at a display off. The kernel log lines are the phone's own (2026-12-22),
# with the record header /dev/kmsg puts before each.

import configparser
import os
import threading
import time

import pytest

from conftest import PKG, load_script

CTWO = PKG / "ctwo-device"
guard_mod = load_script(CTWO / "ctwo-touch-guard")

SUSPEND_START = "[GTP-INF][goodix_ts_mmi_pre_suspend:1558] Suspend start"
NOTIFY_OFF = "[GTP-INF][goodix_generic_noti_callback:2256] notify event type 0x3"
DEEPSLEEP = "touchscreen primary: ts_mmi_panel_off: try to enter Deepsleep mode"
GESTURE_MODE = "touchscreen primary: ts_mmi_panel_off: try to enter Gesture mode"
INVALID = "[GTP-ERR][gsx_gesture_ist:399] invalid event type: 0x1"
GESTURE_ACK = "[GTP-INF][brl_send_cmd:400] cmd ack data 00 80 00 a6 00 00 ac 00 00 00 00 00 00 00 00 00"
SUSPEND_END = "[GTP-INF][goodix_ts_mmi_post_suspend:1626] Suspend end"
OFF_DONE = "touchscreen primary: ts_mmi_panel_off: done"
RESUME_START = "[GTP-INF][goodix_ts_mmi_pre_resume:1384] Resume start"
RESUME_ACKS = ["[GTP-INF][brl_send_cmd:400] cmd ack data 00 80 00 17 00 00 1d 00 00 00 00 00 00 00 00 00",
               "[GTP-INF][goodix_ts_mmi_post_resume:1477] Success to set edge area = 00, rotation = 00",
               "[GTP-INF][brl_send_cmd:400] cmd ack data 00 80 00 af 00 b4 00 00 00 00 00 00 00 00 00 00",
               "[GTP-ERR][goodix_ts_mmi_charger_mode:1252] Success to Disable charger mode"]
RESUME_DONE = "touchscreen primary: ts_mmi_queued_resume: done"

# The display off of 10:55:49: an interrupt in the driver's suspend, the gesture command after it
RACE_OFF = [SUSPEND_START, NOTIFY_OFF, DEEPSLEEP, INVALID, GESTURE_ACK, SUSPEND_END, OFF_DONE]
CLEAN_OFF = [SUSPEND_START, NOTIFY_OFF, DEEPSLEEP, SUSPEND_END, OFF_DONE]
WAKE = [RESUME_START, *RESUME_ACKS, RESUME_DONE]


class World:
    def __init__(self, tmp_path, settle=0.5):
        self.reset_file = tmp_path / "reset"
        self.reset_file.write_text("")
        self.writes = []
        self.guard = guard_mod.Guard(str(self.reset_file), settle=settle)
        self.now = 100.0

    def feed(self, lines, step=0.01):
        for line in lines:
            self.now += step
            self.guard.feed(line, self.now)
            self.tick()

    def wait(self, seconds):
        self.now += seconds
        self.tick()

    def tick(self):
        before = self.guard.resets
        self.guard.tick(self.now)
        if self.guard.resets != before:
            self.writes.append(("tick", self.reset_file.read_text()))


def test_controller_reset_while_the_display_sleeps(tmp_path, capfd):
    w = World(tmp_path)
    w.feed(RACE_OFF)
    assert w.guard.resets == 0, "not before the driver's suspend has settled"
    assert w.guard.timeout(w.now) is not None
    w.wait(0.5)
    assert w.guard.resets == 1 and w.reset_file.read_text() == "1"
    assert "reset while the display sleeps" in capfd.readouterr().err
    # Nothing more to do: the wake-up sets the fresh controller up
    assert w.guard.timeout(w.now) is None
    w.wait(5)
    w.feed(WAKE)
    assert w.guard.resets == 1


def test_display_on_before_the_reset_resets_after_the_wake_up(tmp_path, capfd):
    w = World(tmp_path)
    w.feed(RACE_OFF)
    w.feed(WAKE)
    assert w.guard.resets == 1 and w.reset_file.read_text() == "1"
    assert "reset after the display woke up" in capfd.readouterr().err
    # The next display off starts anew
    w.feed(CLEAN_OFF)
    w.wait(1)
    w.feed(WAKE)
    assert w.guard.resets == 1


def test_gesture_command_after_the_wake_up_counts_for_the_next_display_off_only(tmp_path):
    w = World(tmp_path)
    w.feed(RACE_OFF[:4])
    # The display woke while the driver was still suspending: the command came in the wake-up
    w.feed([RESUME_START, GESTURE_ACK, *RESUME_ACKS, RESUME_DONE])
    w.wait(1)
    assert w.guard.resets == 0


def test_display_off_without_the_race_left_alone(tmp_path):
    w = World(tmp_path)
    for _ in range(3):
        w.feed(CLEAN_OFF)
        assert w.guard.timeout(w.now) is None
        w.wait(10)
        w.feed(WAKE)
    assert w.guard.resets == 0 and w.reset_file.read_text() == ""


def test_gestures_the_driver_asked_for_left_alone(tmp_path):
    w = World(tmp_path)
    # Double tap to wake on: the gesture command is the driver's own
    w.feed([SUSPEND_START, NOTIFY_OFF, GESTURE_MODE, GESTURE_ACK, SUSPEND_END, OFF_DONE])
    w.wait(10)
    w.feed(WAKE)
    assert w.guard.resets == 0


def test_gesture_command_while_awake_left_alone(tmp_path):
    w = World(tmp_path)
    w.feed([GESTURE_ACK, "[GTP-INF][brl_send_cmd:400] cmd ack data 80 80 00 a6 00 00 2c"])
    w.wait(10)
    w.feed(WAKE)
    assert w.guard.resets == 0


def test_other_commands_are_no_gesture_command(tmp_path):
    w = World(tmp_path)
    w.feed([SUSPEND_START, *RESUME_ACKS, "[GTP-INF][brl_send_cmd:400] cmd ack data 00 80 00 a60",
            SUSPEND_END])
    w.wait(10)
    w.feed(WAKE)
    assert w.guard.resets == 0


def test_one_reset_asleep_and_one_awake_at_most(tmp_path):
    w = World(tmp_path)
    w.feed(RACE_OFF)
    w.wait(0.6)
    # The reset raised the race again: not a second reset in the dark ...
    w.feed([INVALID, GESTURE_ACK])
    w.wait(5)
    assert w.guard.resets == 1
    # ... but one after the wake-up, and no more
    w.feed(WAKE)
    assert w.guard.resets == 2
    w.feed([RESUME_DONE])
    assert w.guard.resets == 2


def test_failed_reset_is_logged_and_the_guard_goes_on(tmp_path, capfd):
    w = World(tmp_path)
    w.reset_file.unlink()
    w.guard.reset_path = str(tmp_path / "gone" / "reset")
    w.feed(RACE_OFF)
    w.wait(1)
    assert w.guard.resets == 0
    assert "reset failed" in capfd.readouterr().err
    # Tried once in the dark; after the wake-up once more
    w.feed(WAKE)
    assert "reset failed" in capfd.readouterr().err
    w.feed(CLEAN_OFF)
    assert w.guard.timeout(w.now) is None


def kmsg(lines, start=1000):
    return "".join(f"6,{start + i},{(start + i) * 1000},-;{line}\n" for i, line in enumerate(lines))


def test_records_without_continuation_lines():
    data = (kmsg([SUSPEND_START]) + " SUBSYSTEM=platform\n DEVICE=+platform:goodix_ts.0\n"
            + "no header line\n\n" + kmsg([DEEPSLEEP])).encode()
    assert list(guard_mod.records(data)) == [SUSPEND_START, DEEPSLEEP]


def test_records_survive_broken_utf8():
    assert list(guard_mod.records(b"6,1,1,-;caf\xe9\n")) == ["caf\ufffd"]


def run_pipe(tmp_path, chunks, pause=0.0, settle=0.05):
    """run() on a pipe that gets @chunks, then stays open @pause seconds before it closes."""
    reset_file = tmp_path / "reset"
    reset_file.write_text("")
    guard = guard_mod.Guard(str(reset_file), settle=settle)
    r, wfd = os.pipe()
    os.set_blocking(r, False)

    def writer():
        for chunk in chunks:
            os.write(wfd, chunk)
            time.sleep(0.01)
        time.sleep(pause)
        os.close(wfd)

    t = threading.Thread(target=writer)
    t.start()
    guard_mod.run(r, guard)
    t.join()
    os.close(r)
    return guard, reset_file.read_text()


def test_run_resets_after_the_settle_time_with_nothing_more_in_the_log(tmp_path):
    data = kmsg(RACE_OFF).encode()
    # Cut in the middle of a record: the rest waits for the next read
    cut = len(data) // 2
    guard, written = run_pipe(tmp_path, [data[:cut], data[cut:]], pause=0.5)
    assert guard.resets == 1 and written == "1"


def test_run_ends_with_its_stream_and_leaves_a_clean_display_off_alone(tmp_path):
    guard, written = run_pipe(tmp_path, [kmsg(CLEAN_OFF + WAKE).encode()])
    assert guard.resets == 0 and written == ""


def test_run_goes_on_after_overwritten_records(tmp_path, monkeypatch):
    real_read = os.read
    calls = []

    def read(fd, n):
        calls.append(fd)
        if len(calls) == 1:
            raise BrokenPipeError
        return real_read(fd, n)

    monkeypatch.setattr(guard_mod.os, "read", read)
    guard, written = run_pipe(tmp_path, [kmsg(RACE_OFF + WAKE).encode()])
    assert len(calls) >= 2
    assert guard.resets == 1 and written == "1"


def test_main_starts_at_the_end_of_the_kernel_log(tmp_path, monkeypatch):
    log = tmp_path / "kmsg"
    # An old display off with the race: over, not acted on
    log.write_text(kmsg(RACE_OFF + WAKE))
    reset_file = tmp_path / "reset"
    reset_file.write_text("")
    monkeypatch.setattr(guard_mod, "KMSG", str(log))
    monkeypatch.setattr(guard_mod, "RESET", str(reset_file))
    guard_mod.main()
    assert reset_file.read_text() == ""


def unit():
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read_string((CTWO / "ctwo-touch-guard.service").read_text())
    return parser


def test_service_reads_the_kernel_log_and_may_write_sysfs():
    service = unit()["Service"]
    assert service["ExecStart"] == "/usr/lib/ctwo/ctwo-touch-guard"
    assert guard_mod.KMSG == "/dev/kmsg"
    assert guard_mod.RESET == "/sys/devices/platform/goodix_ts.0/reset"
    assert service["CapabilityBoundingSet"] == service["AmbientCapabilities"] == "CAP_SYSLOG"
    assert service["DeviceAllow"] == "/dev/kmsg r" and service["DevicePolicy"] == "closed"
    assert service["ProtectSystem"] == "strict"
    # ProtectKernelTunables= would make /sys read-only, and with it the reset file
    assert "ProtectKernelTunables" not in service
    assert service["Restart"] == "always"


def test_service_installed_and_enabled():
    pkgbuild = (CTWO / "PKGBUILD").read_text()
    assert 'install -Dm755 ctwo-touch-guard -t "$pkgdir/usr/lib/ctwo"' in pkgbuild
    assert 'install -Dm644 ctwo-touch-guard.service -t "$pkgdir/usr/lib/systemd/system"' in pkgbuild
    assert ('ln -s ../ctwo-touch-guard.service "$pkgdir/usr/lib/systemd/system/'
            'multi-user.target.wants/"') in pkgbuild
    assert unit()["Install"]["WantedBy"] == "multi-user.target"


@pytest.mark.parametrize("line", [SUSPEND_START, SUSPEND_END, RESUME_START, GESTURE_ACK])
def test_patterns_match_the_drivers_lines(line):
    patterns = [guard_mod.SUSPEND_START, guard_mod.SUSPEND_END, guard_mod.RESUME_START,
                guard_mod.GESTURE_ACK]
    assert sum(bool(p.search(line)) for p in patterns) == 1
