# Service sandboxes

Someone who takes over a system service through a flaw should not get the whole phone with it.
Every service that parses input from outside, holds secrets or drives hardware therefore runs in a
systemd sandbox that gives it only what it was measured to need. Services of our own carry the
options in their `.service` file; upstream services get a drop-in
(`<service>.service.d/10-plinius-sandbox.conf`, sources `<service>-sandbox.conf` in
`pocketarch-base` and `pocketarch-wpa_supplicant`), and the upstream unit stays as it is.

## The services

"Caps" is the capability bounding set ("none": empty). Unless named otherwise the service runs as
root, because its D-Bus name or its files belong to root; without capabilities, root reaches only
files that root owns.

| Service | Package | Runs as, caps | Network | Devices |
|---|---|---|---|---|
| wpa_supplicant | `pocketarch-wpa_supplicant` | root, NET_ADMIN NET_RAW | Unix, Netlink, Packet, Inet | `/dev/rfkill` |
| ofono | `pocketarch-base` (drop-in) | starts as root with SETUID SETGID CHOWN FOWNER DAC_READ_SEARCH NET_ADMIN NET_RAW, then `aid_radio` with NET_ADMIN NET_RAW | Unix, Netlink, Inet | binder |
| nfcd | `pocketarch-base` (drop-in) | `nfc`, none | none | binder, hwbinder |
| bluebinder | `pocketarch-base` (drop-in) | upstream's capabilities, plus a read-only system | – | – |
| cups | `pocketarch-base` (drop-in) | root, 9 caps (files, spool, port 631) | Unix, Netlink, Inet | USB printers |
| geoclue | `pocketarch-base` (drop-in) | none, besides its AppArmor profile | Unix, Netlink, Inet | – |
| biomd | `pocketarch-base` (drop-in) | none | none | binder, hwbinder |
| plinius-pinguard | `pocketarch-pinguard` | none | none | none |
| plinius-faced | `pocketarch-face` | DAC_READ_SEARCH | none | binder, hwbinder, vndbinder, ashmem, dma-heap, pmsg; NPU and GPU through `mt6878-device` |
| gnss-nmea-bridge | `gnss-nmea-bridge` | own user, group `geoclue`, none | none | binder |
| plinius-fido-nfc | `pocketarch-fido-nfc` | own user, group `nfc-tags`, none | none | uhid (opened by systemd) |
| nfc-hal-bridge | `nfc-hal-bridge` | own user, none | none | binder |
| health-hal-bridge | `health-hal-bridge` | `aid_system`, none | none | binder |
| sensor-proxy-bridge | `sensor-proxy-bridge` | none | none | binder |
| vibrator-ff-bridge | `vibrator-ff-bridge` | none | none | uinput, input, binder |
| plinius-sar | `plinius-sar` | none | none | binder, sensor hub |
| mt6878-wlan-sar | `mt6878-wlan-sar` | none | Unix, Netlink, Inet (`IPAddressDeny=any`) | input (read) |
| wifi-calling-bridge | `wifi-calling-bridge` | none | none | binder |
| plinius-charge | `plinius-charge` | none | none | none (writes only the charger's sysfs nodes) |
| plinius-suspend | `plinius-suspend` | DAC_OVERRIDE WAKE_ALARM | none | none |
| plinius-backlight-wake | `pocketarch-backlight-wake` | DAC_READ_SEARCH, group `aid_system` | none | none |
| plinius-torch | `pocketarch-torch` | none, group `aid_system` | none | uleds, the flash's V4L2 devices (Edge 50 Neo: character devices, as its flash driver loads too late for a rule of its own) |
| plinius-wake | `pocketarch-wake` | DAC_READ_SEARCH | none | uinput, input (read) |
| plinius-remote-input | `pocketarch-remote` | none | none (its connection) | uinput |
| plinius-mce | `pocketarch-mce` | none, group `aid_wifi` | Unix, Netlink | none |
| plinius-usb | `pocketarch-usb` | 13 caps (FunctionFS, NAT, dnsmasq, MTP) | Unix, Netlink, Inet | none |
| plinius-dnsfilter | `pocketarch-dnsfilter` | NET_BIND_SERVICE NET_ADMIN NET_RAW | Unix, Netlink, Inet | – |
| plinius-datausage | `pocketarch-datausage` | BPF NET_ADMIN | Unix | – |
| plinius-datawatch, plinius-satellite, plinius-aml | own packages | none | none | – |
| plinius-powerhint | `pocketarch-powerhint` | dynamic user, none | none | binder |
| pocketarch-android-sockets | `lxc-android-halium` | FOWNER | Unix | none (Android's sockets in `/dev/halium`) |
| pocketarch-power-profiles | `pocketarch-powerhint` | none | Unix | none (Android's property socket) |
| pocketarch-le-audio, pocketarch-le-audio-off | `pocketarch-auracast` | none | none | none |
| plinius-energy | `pocketarch-energy` | CHOWN | none | – |
| plinius-swap | `pocketarch-swap` | SYS_ADMIN | none (`IPAddressDeny=any`) | – |
| plinius-preload | `plinius-device` | none, nothing writable | none | – |
| routectld | `mmsd4ofono` (drop-in) | NET_ADMIN | Unix, Netlink | – |

"–" means the option is not set. Most of them also have `ProtectSystem=strict`, `ProtectHome`,
`ProtectProc=invisible`, `MemoryDenyWriteExecute` and `SystemCallFilter=@system-service`.

### Left out on purpose

- **udisks2:** every option with a mount namespace of its own (`ProtectSystem`, `PrivateTmp`,
  `ReadWritePaths`, `ProtectKernel*`, …) locks its mounts into that namespace, and the Files app
  would no longer see a USB stick. What is left without a namespace changes little; access over
  D-Bus is governed by polkit anyway.
- **sshd:** every SSH session inherits its sandbox; with `ProtectSystem=strict` not even root over
  SSH could install anything. It is secured by `pocketarch-ssh` instead: keys only by
  default (a password, the PIN on the phone, only when switched on in Settings, and then checked by
  plinius-pinguard with its counter), logins only from the networks chosen in Settings (USB by
  default, local networks, all), enforced twice: by a firewall chain `plinius-ssh` per interface
  and by sshd per address.
- **Not touched at all:** greetd, `user@*`, the Android container (it needs everything),
  dbus-broker, systemd-udevd.

## How a service is narrowed down

1. Measure on the phone what the service needs: `/proc/<pid>/fd`, `/proc/<pid>/status` (CapEff),
   if needed `strace -f -e trace=%file,%network` across a restart.
2. Try it at run time: `systemctl edit --runtime <unit>` puts the drop-in under
   `/run/systemd/system/<unit>.d/`. A reboot removes it, so nothing can break for good;
   `systemctl revert <unit>` goes back. Restarting some services interrupts something
   (wpa_supplicant drops the Wi-Fi, ofono a call).
3. Narrow down step by step; after each step check the function and read `journalctl -u <unit>`
   for `EPERM`, `EACCES` and `SIGSYS`.
4. Put it into the package, restart once and measure with `systemd-analyze security <unit>`.

The usual base (example: `plinius-netlogd.service`):

```ini
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
CapabilityBoundingSet=      # only what CapEff showed
RestrictAddressFamilies=AF_UNIX …
```

## Pitfalls on this phone

- **Binder:** `PrivateDevices=yes` hides `/dev/binderfs/*`. Use `DevicePolicy=closed` with
  `DeviceAllow=/dev/binderfs/binder rw` (and `hwbinder`, `vndbinder` as needed). `/dev/binder` is
  only a link; `DeviceAllow` goes by its target.
- **Binder and users:** binder does not ask for the caller's UID on this device (`/dev/binderfs/binder`
  is 0666, SELinux is permissive), so a service that needs only binder and a socket can run as a
  user of its own. The Android service itself may still check: measure, do not assume. The kernel
  keeps accounts and apps, not services, away from the radio HALs
  ([confinement.md](confinement.md#the-modem-past-ofono)).
- **Writing to sysfs** (charge, wake, torch, backlight): `ProtectKernelTunables=yes` makes `/sys`
  read-only. Use `ReadWritePaths=` for the exact nodes, or leave tunables out.
- **`/proc/sys` and wpa_supplicant:** nl80211 writes frame filters per interface
  (`drop_unicast_in_l2_multicast`, …). With `ProtectKernelTunables=yes` it fails with "Read-only
  file system"; `ReadWritePaths=/proc/sys/net/ipv4/conf /proc/sys/net/ipv6/conf` keeps the rest
  read-only.
- **libhybris** (anything that loads Android libraries): test `MemoryDenyWriteExecute=yes` and
  `SystemCallFilter` one at a time; the bionic linker and vendor libraries do things systemd does
  not expect.
- **Not available:** `RestrictFileSystems=` needs the BPF LSM, which the kernel does not have (on
  arm64, 6.1 cannot attach BPF to LSM hooks). `IPAddressDeny=` works (cgroup BPF), and so does
  Landlock for programs that restrict themselves (`plinius-kernel`; UT's kernel lacks it).
- **D-Bus names:** a service that owns a system bus name needs a matching policy in
  `/usr/share/dbus-1/system.d/` for any user other than root.
- **`ProtectProc=invisible` and libdbusaccess** (nfcd, ofono): the Sailfish services check every
  D-Bus caller through `/proc/<pid>`. If the service cannot see other processes, the answer is
  "D-Bus access denied". geoclue reads `/proc/<pid>/cgroup` of its callers to recognize Flatpak
  apps. Leave `ProtectProc=` out for these.
- **`User=root` with a smaller bounding set:** systemd then drops `CAP_SETUID` from the permitted
  set. A service that switches its user itself (ofono → `aid_radio`) fails at `setuid()` and
  silently keeps running as root. Set `User=` empty in the drop-in, and check `ps -o user=` after
  every test.
- **udev monitor needs Netlink:** with `RestrictAddressFamilies=AF_UNIX`, GUdev aborts
  ("udev monitor … failed", SIGABRT). Add `AF_NETLINK`.
- **`PrivateNetwork=yes` and `/proc/net`:** `/proc/net` shows the process's network namespace, so
  the Wi-Fi driver's command file `/proc/net/wlan/driver` is missing there.
- **`UMask=0077` applies to children:** files a service creates for users (MTP uploads through
  umtprd) would get 0600. Keep the old umask there (plinius-usb: 0022).
- **`ProtectHome=read-only` for wpa_supplicant**, not `yes`: NetworkManager may pass certificates
  for 802.1X networks from a home directory.
- **Swap files and mount namespaces:** the kernel records a swap file's path as the process that
  switched it on sees it. A service with a mount namespace of its own (also through
  `PrivateNetwork=`, which brings its own `/sys`, or `PrivateIPC=`) leaves a path in `/proc/swaps`
  that nobody else finds. plinius-swap therefore has none, and no `DevicePolicy=closed` either:
  `lsblk` then reads no TYPE for a dm-crypt device.
- **Silent failures:** some services pass over a failed `open()` without a message. An empty
  journal then proves nothing; reproduce in the namespace with
  `nsenter -t <pid> -m [-n] setpriv --bounding-set=-all …`.
- **Face recognition without a face:** `plinius-face-probe -n 5` through `systemd-run --pipe` with
  the unit's options checks camera, NPU and libhybris in the same sandbox.

## What to check after a change

| Service | Check |
|---|---|
| wpa_supplicant | connect to Wi-Fi, change networks, hotspot (`ap0`), suspend and wake with Wi-Fi |
| gnss-nmea-bridge | a GPS fix in a map app, geoclue reports a position |
| wifi-calling-bridge | a call over Wi-Fi: the call screen names VoWiFi under the encryption line, `journalctl -u wifi-calling-bridge` names what it reported |
| ofono | call in and out, SMS in and out, mobile data, VoLTE, cell broadcast, the emergency path ([emergency-calls.md](emergency-calls.md)) |
| nfcd | NFC switch, reading a tag |
| cups | printing to the PDF printer, list of printers |
| bluebinder | Bluetooth on and off, headset, car (HFP/AVRCP) |
| biomd | enrolling a fingerprint and unlocking with it |
| plinius-faced | unlocking by face, locked and after a restart |
| plinius-pinguard | wrong PIN → waiting time, right PIN, sudo, polkit |
| bridges | rotation and brightness (sensors), vibration, charge limit, display on/off (mce), lift to wake, USB modes |
