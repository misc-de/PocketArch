# Standby

How the Volla Phone Plinius (Halium 14, MediaTek MT6878) sleeps while its display is off, what
wakes it, what it costs, and which services and kernel modules make it work.
[TECHNICAL.md](../TECHNICAL.md#partly-working) has the short state.

## Overview

The phone suspends whenever the display is off, as Android and Ubuntu Touch do. Logind and
gsd-power play no part in it: `plinius-suspend` writes to `/sys/power` directly, with the
`wakeup_count` handshake of UT's repowerd. Between two wake-ups the SoC is suspended; drivers that
have work to do hold a wakeup source and keep it awake, and the kernel refuses the suspend while
one is active.

| Part | Package | Role |
|---|---|---|
| `plinius-suspend` | `plinius-suspend` | the suspend loop, wake-ups for the always-on clock and for alarms, stops time sync while dark |
| `plinius-backlight-wake` | `pocketarch-backlight-wake` | watches the DRM connector and the always-on display, runs the display hooks in `/usr/lib/plinius/display.d` |
| `plinius-mce` | `pocketarch-mce` | the display, charger and battery state as Sailfish's MCE (`com.nokia.mce`) for ofono; Wi-Fi suspend mode |
| `plinius-novt`, `plinius-btsuspend` | `plinius-kernel` (and `plinius-kmod` for UT's kernel) | kernel modules: no VT switch on suspend, no Bluetooth host suspend |
| `VT_CONSOLE` off | `ctwo-kernel` | no VT switch on suspend on the Edge 50 Ultra |
| patch 0009, vhci without suspend notifier | `ctwo-kernel` | no Bluetooth host suspend on the Edge 50 Ultra |
| patch 0013 of the embedded wlroots | `pocketarch-phoc` | the outputs stay over a session pause |
| patch 0003 | `ofono-binder-plugin` | the modem reports only registration failures while the display is off |
| `plinius-alarm-wake` | `pocketarch-gnome-clocks` | tells `plinius-suspend` when an alarm of GNOME Clocks rings |
| configuration | `pocketarch-base`, `mt6878-device` | Wake on WLAN, gsd-power's suspend off (base); NFC with the display (device) |

## The kernel's side

| | |
|---|---|
| `/sys/power/mem_sleep` | only `s2idle`, no `deep`. Android uses s2idle on this SoC as well; the deep idle states are MediaTek's SPM driver's business |
| `/sys/power/state` | `freeze mem disk` |
| Wakelocks | `CONFIG_PM_WAKELOCKS=y`: `/sys/power/wake_lock` and `wake_unlock` exist |
| Autosleep | `CONFIG_PM_AUTOSLEEP` is off, there is no `/sys/power/autosleep` |
| Wake-up reason | `/sys/kernel/wakeup_reasons/last_resume_reason` |
| Wakeup sources | `/sys/class/wakeup/*/` (`name`, `active_time_ms`) |

**Never suspend with the display on.** The display driver then hangs in its suspend function
(`mtk_drm_sys_suspend`, after a `drm_WARN_ON` in `drm_kms_helper_poll_disable`), with
`disp_crtc0_wakelock` still held. The kernel keeps running, but the phone does not come back; only
a long press of the power key helps. Android likewise suspends only after the composer has
switched the panel off.

## The suspend loop

`plinius-suspend` (enabled by its package, in every image) follows the signal
`display_status_ind` of `plinius-mce`. Once the display has been off for 5 s (`--off-delay`), it
checks, in this order:

| Check | If it fails |
|---|---|
| the connector `/sys/class/drm/card0-DSI-1/dpms` reads `Off` | try again after 1 s |
| no alarm of GNOME Clocks rings or is about to | wait until it ends or changes, look again every 10 s |
| no USB host is connected (no UDC in `/sys/class/udc` is `configured`) | look again every 10 s; the gadget's wakeup source would block anyway |
| logind holds no "sleep" block inhibitor (`BlockInhibited`) | look again every 10 s |

Then a worker thread reads `/sys/power/wakeup_count`, writes the same value back, checks the
connector once more and writes `mem` to `/sys/power/state`. The read blocks while a wakeup event
is in progress, the write of `mem` for the whole suspend. A wakeup event in between makes the
write of the count or of `mem` fail; the next attempt follows after 1, 2, 4 … up to 10 s. After
each wake-up the phone stays awake for 2 s (`--awake-delay`), long enough for whatever woke it to
take a wakeup source or switch the display on (an incoming call), then the next attempt follows.

One wakeup source it does not wait for: Android (Waydroid) is frozen while nobody uses it, and an
alarm of its own that falls due then is read only after the thaw. Until then the epoll that waits
for it keeps its source (`[timerfd]`) active. When the container is frozen and such sources, active
for at least 2 s, are all there is, the attempt leaves out the count and writes `mem` at once; the
journal says so once per dark phase. Taking the capability `block_suspend` from the container does
not work: Android's init does not start the audio services without it, and with it denied in the
AppArmor profile not even Zygote.

The journal gets a line per suspend (`slept 12.3 s, woken by …`) and one when the display comes on
(`display on: N suspends, asleep X of Y s`). Whatever keeps the phone awake for more than 30 s
with the display off is named: the inhibitor with its owner and reason, the USB host, the
connector still on, an alarm, and the active wakeup sources when the kernel refuses six attempts
in a row or the `wakeup_count` read blocks for 30 s.

The service runs in a sandbox with only `CAP_DAC_OVERRIDE` (the files in `/sys/power` belong to
`aid_system`) and `CAP_WAKE_ALARM` ([service-sandboxes.md](service-sandboxes.md)).

### What else has to be in place

- **The session survives the suspend.** Before a suspend the kernel switches to its own console
  (`pm_prepare_console`) unless a driver declares that unnecessary, and none of this kernel does.
  For logind the graphical session then turns inactive: it pauses the seat, and on resume the
  returning session switches the display on, even after a modem interrupt. `plinius-novt`
  registers a placeholder device that declares the switch not required. It only helps while
  consoles are suspended along, so `plinius-kmod` sets `printk.console_suspend=Y` at boot, and the
  udev rule `90-plinius-console-suspend.rules` sets it again once MediaTek's
  `mtk_lpm_dbg_common_v2` has loaded, which turns it off. The Edge 50 Ultra's kernel
  (`ctwo-kernel`) is built without a kernel console on the VTs (`VT_CONSOLE`, the kernel writes to
  `ttynull`), and with it goes the switch (`VT_CONSOLE_SLEEP`); the VTs themselves stay for greetd
  and logind.
- **A session pause keeps the outputs.** wlroots removes every output when the session is paused
  and adds it anew on resume. Phosh then lost its only screen, rebuilt its whole shell (over 2 s),
  and GTK 3 surfaces that committed a scale-1 buffer at scale 3 were disconnected
  (`Buffer size … is not divisible by scale`), which ended the session. Patch 0013 of
  `pocketarch-phoc` keeps the outputs and asks the compositor for a modeset with the current mode
  on resume.
- **Bluetooth does not refuse the suspend.** Bluetooth runs through bluebinder on a vhci device.
  Before every suspend the Bluetooth core (`hci_suspend_notifier`) sends HCI commands to it
  (scanning off and, as vhci has no wakeup support, a disconnect of every link); the MediaTek
  driver holds the wakeup source `bt_drv_io` meanwhile and the freezing of tasks aborts. With
  Bluetooth on, every attempt failed, and a headset would have lost its link at each. Bluetooth is
  built into the kernel and vhci cannot set `HCI_QUIRK_NO_SUSPEND_NOTIFIER`, so `plinius-btsuspend`
  puts a kprobe on the entry of `hci_suspend_notifier` and returns `NOTIFY_DONE` at once, for
  suspend and resume. `/sys/module/plinius_btsuspend/parameters/skipped` counts the skipped
  calls. The links stay up, as on Android. The Edge 50 Ultra's kernel is built from source, so
  patch 0009 of `ctwo-kernel` sets `HCI_QUIRK_NO_SUSPEND_NOTIFIER` on every vhci device and the
  notifier is never registered. Without it a connected headset dropped every ten seconds while
  the display was off: the disconnect kept Qualcomm's Bluetooth UART busy (wakeup sources
  `hal_bluetooth_lock` and `qcom,qup_uart`), the suspend was refused, and the headset connected
  again.
- **gsd-power does not suspend.** Its suspend after inactivity goes through logind, pauses the
  seat and does not look at the display. `pocketarch-base` sets `sleep-inactive-ac-type` and
  `sleep-inactive-battery-type` to `nothing`, and GNOME Settings shows no "Automatic Suspend" rows
  (`pocketarch-gnome-control-center`, patch 0060).

## Display off

`plinius-backlight-wake` reads the connector's `dpms` four times a second and runs the hooks in
`/usr/lib/plinius/display.d` with `on` or `off` on each change. While the always-on display is
shown, the display counts as off. The always-on display's flag and phoc's screen colour lie in the
user's runtime directory: a thread of their own looks at them, only regular files of the
directory's owner count, and the loop never waits for that thread longer than 100 ms. A loop that
stops all the same is restarted by systemd's watchdog (`WatchdogSec=60`). The hooks:

- **`plinius-mce`** passes the state on as `display_status_ind` (and `system_inactivity_ind`), which
  `plinius-suspend` and ofono follow, and switches the Wi-Fi driver's suspend mode
  (`SETSUSPENDMODE 1`/`0` through `/proc/net/wlan/driver`), as Android's framework does: in it,
  the driver drops broadcasts of the network (ARP, mDNS) instead of waking the phone for each.
  The Edge 50 Neo's build of the driver has no such file; there the same command goes through the
  driver's private ioctl on `wlan0`.
- **NFC** polls for tags only while the display is on (`Powered` of neard's adapter), as on
  Sailfish OS.

### The modem

Without being told, the modem reports signal strength and cell changes all the time, and its
interrupt (`CCIF_AP_DATA0`) woke the phone right after nearly every suspend, about every 5 s.
ofono-binder-plugin reads the display and charger state from `com.nokia.mce` through libmce-glib.
Upstream's indication filter for a display that is off does not look at the charger and keeps
more indications on; patch 0003 does as Android's DeviceStateMonitor: with the display off and no
charger connected, the filter asks only for registration failures. With the display on or a
charger connected everything stays on. The filter goes out only when it changes, and again after a
failed request. With it, the modem wakes the phone only a handful of times a night.

### Android

`waydroid-plinius-screen` (`pocketarch-waydroid`) puts Android to sleep while the phone is locked;
Waydroid freezes the container two seconds after Android asks to suspend.

## Always-on display

With the always-on display, the panel does not go off but dozes: MediaTek's CRTC property
`DOZE_ACTIVE` puts the OLED into its low-power mode, and with the CRTC switched off and
`DOZE_ACTIVE` still set, the command-mode panel keeps showing the last picture from its own memory
(Android's DOZE_SUSPEND). The connector then reads `Off`, and the phone can suspend.

- `pocketarch-phoc` (patch 0015) switches the CRTC off once the output has been idle for a second
  after a frame; the next commit switches it on first. While dozing only the always-on display's
  surface gets frame callbacks (patch 0022): other clients drawing on would keep the CRTC and its
  wakelock on.
- `pocketarch-phosh` shows the overlay without animation and creates
  `$XDG_RUNTIME_DIR/plinius-aod` while it is shown. Its clock and date stand where the lock screen
  shows them, in the same sizes, so nothing jumps when the screen wakes; against burn-in the
  content moves each minute by up to 24 pixels sideways and 20 up or down around that place. With that file, `plinius-suspend` sets an alarm
  timer (`CLOCK_REALTIME_ALARM`) 0.3 s after each full minute: the phone wakes, Phosh draws the new
  time with the CRTC on for a moment, and the phone sleeps again.
- Around the full minute (2 s before to 1.5 s after it) `plinius-suspend` makes no attempt while the
  clock is shown. A phone that is awake for another reason draws the new time at that very moment,
  and the CRTC coming on after the last look at the connector hangs the display driver's suspend.
  The `wakeup_count` handshake would end such a suspend, but it is left out past a frozen Android.
- Not during calls: the proximity sensor blanks the screen then.

The always-on display costs about 0.85 % of the battery an hour (about 40 mA) at the same share
of time asleep; its minute wake-ups cap each sleep at 60 s.

Its light follows the light sensor: below 5 lux half of it, from 200 lux on (until it falls below
100) 1.3 times as much (patches 0116 and 0187). The Plinius's panel driver gives a dozing panel one
fixed level, so Phosh changes the greys and the opacity of the content instead.

The Edge 50 Neo has the same chip, and its panel keeps the last picture with the CRTC off too, but
Motorola's panel driver has no low-power mode: the panel stays at the brightness of the screen.
There `plinius-backlight-wake` sets a level while the clock is shown (416 of 4080, about 7 nits;
`vienna-backlight-wake.conf` of `vienna-device`) and gives the screen its own back at the end.

The panel also refreshes itself from its own memory all the while, at the rate of its mode. Its
driver has modes of 1 and 10 Hz for a standing picture, listed as 119.913 and 119.956 Hz, so
`doze-refresh = 119.913` in the Neo's `phoc.ini` has phoc run the first while the clock is shown
(patches 0070 and 0071). It goes to the driver as `DISP_MODE_IDX` with the clock's own frames, and
the first frame of the screen brings the screen's rate back. Asleep with the clock shown, the Neo
takes about 0.49 W at 1 Hz, 0.51 W at 10 Hz and 0.65 to 0.70 W at 120 Hz; without the clock 0.35 W.

### On a panel that cannot doze

The Edge 50 Ultra's display driver offers no low-power mode to the system, and lit all the time the
clock would empty the battery. There the same switch shows it for ten seconds at a time, a glance,
and the panel goes off again:

- **When:** the phone is picked up, or a notification comes in that would show a banner. A further
  notification makes it last longer. Not during calls, and not while the proximity sensor is
  covered (a pocket, the phone lying on its face).
- **`pocketarch-phosh`** (patch 0182) asks for a glance once the panel went off although it was asked to
  doze. It creates `$XDG_RUNTIME_DIR/plinius-aod` before the panel comes on, so that the display
  hooks do not take it for the screen.
- **`pocketarch-phoc`** (patches 0068 and 0069) has the power mode `glance` for it, in version 2 of the
  power protocol: the panel is on for the always-on display alone, black until it is there, and
  reported as dozing. Input is ignored as in doze, except for a tap, which wakes the screen: the
  touchscreen is on with the panel.
- **`pocketarch-wake`** keeps the pick-up sensor running meanwhile (`WatchPickUp`), looks at the
  proximity sensor and then sends `PickedUp`. With "Tilt" on, a pick-up wakes the screen as
  before.
- The connector reads `On` during a glance, so `plinius-suspend` waits for its end.

## Alarms

`plinius-alarm-wake`, a user service of the session, follows the alarms of GNOME Clocks and writes
a line `START END` (seconds since the epoch) per active alarm to `$XDG_RUNTIME_DIR/plinius-alarms`;
it also keeps Clocks running in the background while an alarm is set. Before each suspend
`plinius-suspend` reads that file (only a regular file of the directory's owner, without following
links, at most 4 KiB) and sets its alarm timer 20 s before the next start, the earlier of that and
the always-on display's minute. From then until the end of the ringing, or until the line changes
because the alarm was stopped or snoozed, it does not suspend.

## Time sync

At every resume the kernel fires all `TFD_TIMER_CANCEL_ON_SET` timers (`timekeeping_resume()` →
`timerfd_resume()`). systemd-timesyncd holds such a timer, takes the event for a clock jump and
asks its server at once, regardless of its poll interval: with hundreds of suspends a night, nearly
every wake-up sent an NTP request. chrony behaves alike (it sees a forward time jump and resets its
sources).

So `plinius-suspend` stops `systemd-timesyncd` right before the first suspend of a dark phase and
starts it again with the display, if the unit is enabled ("Automatic Date & Time" enables and
disables it through timedated). At its own start it starts the unit again, in case a previous run
ended in a dark phase. The clock keeps within a few tens of milliseconds over a night without
sync. The image enables `systemd-timesyncd`.

## Wi-Fi

- **Wake on WLAN.** Without it, cfg80211 disconnects on every suspend, and the reconnect wakes the
  phone again. `pocketarch-base` sets `wifi.wake-on-wlan=2` ("any") for `wlan0` in NetworkManager:
  the firmware keeps the link and wakes the host on traffic. The driver offers only `any`,
  `disconnect` and `magic-packet`, no packet patterns.
- **Power save.** Between two beacons of the access point the chip sleeps, and the access point
  keeps what arrives meanwhile. MediaTek's driver starts with this off, and the chip then listens
  all the time; Android switches it on, Qualcomm's driver has it on by itself. `pocketarch-base`
  sets `wifi.powersave=3` for `wlan0`, and NetworkManager applies it with every connection. The
  hotspot (`ap0`) is not touched. `iw dev wlan0 get power_save` shows it.
- **Who wakes.** Over a night, Wi-Fi is the most frequent wake-up reason. The frames are mostly
  broadcasts and multicasts of other devices on the network (IPv6 router advertisements, group key
  renewals, vendor broadcasts), so the number depends on the network.
- **Multicast on the Edge 50 Ultra.** Qualcomm's driver has no `/proc/net/wlan/driver`, so the
  display-off hook's `SETSUSPENDMODE` reaches nothing, and it wakes the phone for every multicast
  frame of a group the phone listens to, mDNS above all: 1.5 to 5 a second on a home network.
  `ctwo-wlan-filter` turns on the driver's hardware filter instead (`gHwFilterMode=3`, in a copy of
  the vendor's `WCNSS_qcom_cfg.ini` bound over it before the container loads the driver): in
  suspend the chip drops broadcasts but ARP and multicasts but ICMPv6, before they wake its
  firmware. As on the Plinius, a sleeping phone answers no mDNS (`.local` names, discovery).
- **Incoming connections.** A packet on an open TCP connection wakes the phone; in a test with
  idle periods up to 60 min, every message was answered within the 2 s awake window, without
  keepalives.
- **`ap0`.** The driver cannot scan on the hotspot interface (`-22`, also with `iw`), and
  NetworkManager tries. Without a new random MAC per scan (`wifi.scan-rand-mac-address=no` for
  `ap0`) the failed attempts drop from 11 to 3 in 5 minutes.

## Sound

- No driver holds a wakeup source while the phone's own output plays (speaker, earpiece, wired
  headphones). An app without an inhibitor of its own, any Android app for one, then played with
  gaps while the display was off: an attempt every two seconds, each ended at once by an interrupt
  or a timer, but only after it had stopped every process for a moment (measured on the Plinius:
  35 attempts in 87 s of music).
- So `audio-hal-bridge` holds logind's "sleep" inhibitor while its output plays, as Android's audio
  server holds a wakelock. It goes about 3 s after the last stream stopped, and after 30 s of
  silence from an app that keeps its stream open while paused.

## Bluetooth

- While audio plays over Bluetooth, the driver holds `bt_drv_io` and the phone does not suspend:
  playback is not interrupted. That costs about 30 mA more than standby in the same setup.
- A connected headset without playback lets the phone sleep, with somewhat more wake-ups from the
  Bluetooth chip (`BGF_SW_IRQ`).

## Wake-up sources

| Reason (`last_resume_reason`) | Source |
|---|---|
| `wlan0` | Wi-Fi traffic (Wake on WLAN) |
| `rcs_irq` | the PMIC: the RTC alarm (always-on minute, alarms) and the power key |
| `CCIF_AP_DATA0`, `DPMAIF_AP_RX0` | the modem (calls, SMS, data) |
| `BGF_SW_IRQ` | the Bluetooth chip |
| `fts_ts` | double tap on the screen (touch chip in gesture mode, `pocketarch-wake`); the display comes on about 0.8 s later |
| `5-0034` | the charger (mt6375): cable plugged in or out |
| `R12_SC_SCP2SPM_WAKEUP_B`, mailbox IRQs of SCP, VCP, GPUEB, ADSP | coprocessors, e.g. the sensor hub; logged as "misconfigured IRQ", the phone goes back to sleep at once |

The sensor hub's pick-up gesture is a wakeup sensor. `plinius-wake` claims it with the display off
only while waking by "Tilt" is on (GNOME Settings > Display), and wakes nothing while the
proximity sensor is covered.

## Battery

Typical values with the display off, Wi-Fi, mobile data and Bluetooth on:

| Situation | Asleep | Battery |
|---|---|---|
| standby, always-on display off | about 93 % | about 2 % an hour (about 100 mA) |
| standby, always-on display on | about 89–93 % | about 3 % an hour (about 140 mA) |
| audio over Bluetooth, no suspend | 0 % | about 3.5–4.5 % an hour (170–180 mA) |
| a whole day of normal use | | 100 to 4 % in 33 h: lying 2–3 % an hour, in use 3–5 % an hour |

**Wi-Fi power save decides how deep the SoC sleeps.** With it off, MediaTek's SPM reports
`26M_off_pct = 0` and `vcore_off_pct = 0` in suspend: the 26 MHz clock and the Vcore supply stay
on, and it names the reason as `System LPM is blocked by conn` (the connectivity subsystem). With
it on, both go off in suspend. On the Edge 50 Neo, lying with the always-on display on and Bluetooth
off, the median current in the awake moments fell from 142 to 58 mA, and the share of time asleep
rose from 88 to 94 %. The modem can hold the SoC back too (`by md`, a tenth of the
sleeps or less with a SIM card); the Neo had none in this measurement. The table's values are from
before, measured on the Plinius with power save off; a night with it on is not measured yet on
either phone.

### Battery readings

- The fuel gauge driver registers `mtk-gauge`, a power supply of type `Unknown` with `online=1`.
  UPower took it for an always connected power adapter, and `OnBattery` stayed false while the
  battery discharged. `plinius-upower-gauge.service` (`mt6878-device`) removes the permission bits
  of its `online` attribute before upowerd starts, so UPower leaves it out.
- `charge_counter` of the Plinius's battery is derived from the percentage and moves only in steps
  of one percent; it is no real coulomb counter, and its scale is wrong: 29.5 mAh a percent, with
  5204 mAh in `charge_full`. `pocketarch-energy` therefore takes percentage and `charge_full` there
  (`battery-charge=percent` under `[Energy]` in `device.conf`). `coulomb_get` of `mtk-gauge` stood
  still as well when read without root. The Edge 50 Neo's `charge_counter` counts in steps of 1 mAh.

### GPS

`furios-gps-contribute`, when "Contribute to beaconDB" is on, waits longer after each failed fix,
up to 6 hours. A move, which starts the pause afresh, is judged against every network seen at the
failed attempts at the current place, so the receiver stays off while the phone lies indoors.

## Measuring

- `journalctl -u plinius-suspend` gives every suspend with its length and wake-up reason, and
  what held it back.
- The journal stores only notice and above, so the SPM's lines (`System LPM is blocked by`,
  `26M_off_pct`) are only in the kernel's buffer, which holds about 25 minutes. `tools/lpm-night.sh
  start [HOURS]` installs a passive logger on the phone (`plinius-lpmlog.service`) that writes
  them down with battery, current and `suspend_stats` once a minute; `fetch` brings the log back
  and sums it up.
- `tools/power-watch.sh install` sets up a watch for every boot (`pocketarch-powerwatch.service`):
  once a minute the power drawn from the battery (current × voltage, sampled every 10 s while
  awake), the screen, CPU load and clock per cluster, GPU load, suspends, the share of time each
  Qualcomm subsystem sleeps (`qcom_stats`, `aosd` is the whole SoC), and the busiest processes,
  wakeup sources, interrupts and network interfaces. It never wakes the phone; the phone keeps 14
  days. `fetch [HOURS]` brings the records back and sums them up with the screen on and off. With
  the screen off the samples only see the awake moments, so the mean over the whole time comes from
  the charge counter, which moves in coarse steps and needs an hour or more.
- Timestamps of `dmesg --time-format iso` do not count the time asleep and fall behind by hours
  over a night; the SPM's lines carry the UTC time of each suspend start and end.
- `/sys/power/suspend_stats` counts successes and failures (`failed_freeze`, `failed_suspend`).
- With a USB cable to a PC the phone never suspends (the gadget's wakeup source, and the
  `plinius-suspend` check). Measure on battery, over Wi-Fi.
- The SD card's bus tuning after each resume logs `dat_crc`/`cmd_crc` for command 19; that is
  by design, not an error (`pocketarch-kmsg` drops those lines).
