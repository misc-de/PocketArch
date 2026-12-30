# Components between Arch and Android

What lies between the Arch Linux ARM userspace and the Android vendor side, where each part comes
from, and the rule for its version. Which hardware each bridge reaches is on
[hardware.md](hardware.md); the graphics stack on [graphics.md](graphics.md); how packages are built
and approved on [packaging.md](packaging.md).

## Newest upstream versions

- Whatever ALARM has comes from ALARM, unchanged and in its current version: the base system,
  `lxc`, `libgbinder`, `libglibutil`, `mesa`, `libglvnd`, `wlroots0.20`, PipeWire, WirePlumber,
  BlueZ, NetworkManager and the GNOME apps.
- A package of ours exists only where the phone needs it: the hybris stack, the Android container,
  the bridges to the vendor HALs, device configuration, and patched builds of a few upstream
  projects.
- A patched upstream package follows the version in ALARM and is rebased on each new upstream
  release; an old version is never pinned. It carries its own name and `provides=` the upstream one
  ([packaging.md](packaging.md#rules-for-our-packages)).
- Where ALARM is late with security fixes of a base package, the same build from a newer commit of
  its release branch stands in for it under ALARM's name until ALARM has them (`glibc`). `yt-dlp`,
  which finds the streams of web videos, stands in the same way: it has to be current to work. `opendht` is ALARM's
  version, rebuilt to fit ALARM's `jami-daemon`.
- Projects ALARM does not have are built from their newest release, or from a pinned commit of
  their main branch where there is no recent release (`libhybris`, `gl4es`).
- Other Halium distributions (Ubuntu Touch, FuriLabs, Droidian, Sailfish OS) are sources of code
  and ideas, not of versions. phoc, for example, runs in its current release with wlroots 0.20 on
  real KMS, not on a fork of an old wlroots with a hardware composer backend.
- ALARM versions that our patches depend on reach the phone only after a check
  (`pocketarch-freigabe`, [packaging.md](packaging.md#the-approval-pocketarch-freigabe)).

## The layers

| Layer | Packages | Source | Role |
|---|---|---|---|
| Android container | `lxc` (ALARM), `lxc-android-halium` | UT's `lxc-android-config`, the part the phone runs under Ubuntu Touch | mounts the Android images and starts Android's init in a container |
| Device side of the container | `mt6878-device`, `plinius-device` | our own, with UT's Plinius overlay as reference | Halium overlays, udev rules for the vendor's device nodes, NVRAM copies ([hardware.md](hardware.md#the-android-container)) |
| Vendor libraries in Linux processes | `libhybris`, `android-headers` | libhybris master, Halium's `android-headers` for Android 14 | loads bionic libraries (EGL, Vulkan, audio, camera, NNAPI) into glibc programs |
| Binder | `libgbinder` (ALARM), `libgbinder-radio`, `libgbinder-tools` | mer-hybris | talks to the AIDL HALs in the container on `/dev/binder`, API level 34 (`/etc/gbinder.d/50-plinius.conf`) |
| Graphics | `hybris-gbm`, `hybris-vulkan`, `hybris-tls-relocate`, `gl4es`, `pocketarch-phoc` | partly our own, partly upstream with patches | [graphics.md](graphics.md) |
| Bridges | `audio-hal-bridge`, `camera-hal-bridge`, `sensor-proxy-bridge`, `gnss-nmea-bridge`, `vibrator-ff-bridge`, `nfc-hal-bridge`, `health-hal-bridge`, `wifi-calling-bridge`, `pocketarch-powerhint` | our own | turn a vendor HAL into the Linux interface Phosh and the apps expect |
| Bridges from other projects | `ofono-sailfish` with `ofono-binder-plugin`, `ofono-binder-plugin-ext-mtk` and `-ext-qti`, `ofono2mm`, `bluebinder`, `nfcd` with `nfcd-binder-plugin`, `biomd` | Sailfish OS, mer-hybris, UBports, Droidian, FuriLabs | telephony, Bluetooth, NFC, fingerprint |

Each package's upstream project, license and patches are listed in
[TECHNICAL.md](../TECHNICAL.md#third-party-projects-and-licenses).

## The Android container: lxc-android-halium

`lxc-android-halium` is the subset of UT's `lxc-android-config` (a pinned commit) that the phone
runs under Ubuntu Touch. It does not overwrite files of other packages.

| Taken over | What |
|---|---|
| Mount units | `mount-android-system`, `mount-android-partitions`, `mount-halium-overlay`, `lxc-android-config-mount-apexes` (with `mount-apexes.py`) |
| Container | `start-android-container`, `lxc-android-ready`, `/var/lib/lxc/android/{config,mount.sh,pre-start.sh,pre-start.d,post-stop.sh}` |
| System settings | `apply-sysctls`, sysctl, logind and `systemd-modules-load` drop-ins, the `systemd-udevd` drop-in, `99-android.rules` |
| Boot completion | `android-set-boot-completion-property.service` sets `sys.boot_completed` once the display manager runs; until then the vendor's init files keep CPU and memory clocks at their maximum |

Changed for Arch:

- **Container unit.** `lxc-android-config.service` starts after systemd's own
  `systemd-udev-trigger.service`; UT replaces that unit, which on Arch belongs to systemd.
  Android's ueventd triggers once more. It is started from `sysinit.target`; to switch the
  container off, mask the unit.
- **Android's `/data`.** `/userdata/android-data` (made by the Halium ramdisk) is bound to
  `/var/lib/android-data` by a mount unit; UT does this with its writable paths.
- **Paths at the root.** `/system`, `/vendor`, `/apex`, `/odm`, `/product`, `/linkerconfig`,
  `/persist`, `/metadata`, `/firmware` and `/cache` are links into `/android`, as in UT's rootfs:
  libhybris loads the Android libraries from there, the kernel its firmware.
- **Shell.** The scripts run with `/bin/sh` instead of `dash`.
- **`/dev/socket`.** Android lets every program connect to its services' sockets and leaves the
  rest to SELinux, which the kernel runs without. The
  container's sockets therefore lie in `/dev/halium/socket`, below a directory only root enters.
  `pocketarch-android-sockets` puts three of them into the host's `/dev/socket`:
  `property_service`, which it answers itself (root sets every property, everyone else only the 43
  in which MediaTek's audio HAL keeps its state, as it runs in the session), and Android's log
  (`logdw`) and Motorola's `cutback` as they are. A refused property is in the service's journal.
- **`/mnt`.** The container's `/mnt` is mounted as Android mounts it (mode 0755, group system),
  not with tmpfs's default 1777 (patch 0001).
- **`/apex`.** The same for the tmpfs of `/android/apex` (patch 0002): libraries are loaded from
  below it, and the profiles of trusted programs allow them as root's
  ([confinement.md](confinement.md#labels)).

Left out: Lomiri, Click, APT, system-image, AppArmor easyprof, rsyslog, UT's oFono and RIL
wrappers, and the rules of older devices.

What the phone changes inside the container (services switched off, the graphics allocator
started early, the sysfs permissions) is on [hardware.md](hardware.md#the-android-container).

## Halium generations

A phone names its Halium generation in `devices/<codename>/device.conf`; `halium/14.conf` and
`halium/16.conf` say what a generation means for every phone of it (Android version, the binder
API level). See [devices/README.md](../devices/README.md).

## Where Arch's userspace adapts

Current Arch userspace runs on a 6.1 kernel and next to bionic libraries. Where that clashes, our
packages work around it instead of rebuilding the upstream packages:

- **polkit's password helper** (kernel 6.1). polkit runs its agent helper through
  `polkit-agent-helper.socket`, which needs `SO_PEERPIDFD` (Linux 6.5). `pocketarch-base` masks
  the socket, so the agents start the helper directly, and a pacman hook (`plinius-polkit-helper`)
  makes the helper setuid root again after every install or upgrade of polkit.
- **Thread-local storage** (bionic). bionic code reads its TLS slots straight from the thread
  pointer; `libhybris-tls-padding.so` and `hybris-tls-relocate` keep glibc off them
  ([graphics.md](graphics.md#tls-slots)).
