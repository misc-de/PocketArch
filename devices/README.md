# Devices

PocketArch is made for several phones: one directory per phone, named after its codename, all side
by side. A phone names its Halium generation in `device.conf`; what is the same for every phone of
a generation is in `halium/`.

```
devices/ansuz/        Volla Phone Plinius       Halium 14
devices/ctwo/         Motorola Edge 50 Ultra    Halium 16
devices/vienna/       Motorola Edge 50 Neo      Halium 16
devices/radon/        FuriLabs FLX1s            Halium 16 (planned)
halium/14.conf        what Halium 14 means: Android version, binder API level
halium/16.conf
pkgbuilds/            every package, shared and device packages side by side
image/ tools/ tests/  the same for every phone
```

`tools/devices.sh` lists the phones. `DEVICE=<directory>` selects one; without it the tools take
`ansuz`:

```
DEVICE=ansuz image/mkimage.sh -a ... -P -k ...
```

## Files of a phone

| File | Content |
|---|---|
| `device.conf` | name, chip, Halium generation, status and the few settings below |
| `packages` | the packages only this phone gets, next to those every phone gets (`packages=` in `image/mkimage.sh`) |
| `ut-build.sha256` | the pinned Ubuntu Touch build with the Android and boot images (`tools/ut-fetch.sh`) |
| `boot-files.sha256` | the pinned kernel and ramdisks taken from it (`tools/boot-files.sh`) |
| `fallback-kernel.sha256` | the older kernel package a new system keeps as its fallback |
| `firmware.sha256` | for a phone without an Ubuntu Touch build: the manufacturer's firmware its boot images and its kernel's module interface come from; `tools/halium-fetch.sh` fetches the Android system and Halium's start ramdisk, `tools/firmware-boot-files.sh` makes the boot images from both; `vendor_a.img` and `vendor_dlkm_a.img` give the password prompt the files its device package names (`tools/crypt-ramdisk.sh`) |

| Variable of `device.conf` | Meaning |
|---|---|
| `DEVICE_NAME`, `DEVICE_SOC` | the phone and its chip, as people know them |
| `DEVICE_HALIUM` | the Halium generation, a file in `halium/` |
| `DEVICE_STATUS` | `supported`: images can be made; `planned`: the tools refuse to make one |
| `DEVICE_HOSTNAME` | host name of a new system |
| `DEVICE_IMAGE` | file name of the image in `build/` |
| `DEVICE_UT_URL` | where the Ubuntu Touch builds are |
| `DEVICE_FIRST_STAGE` | for a phone with `firmware.sha256`: which module list of vendor_boot the first stage loads, `recovery` (default: the recovery list, when it adds the USB modules to the first stage list) or `vendor` (the first stage list, when it has them already) |

A planned phone has `device.conf` with the first four variables, and `packages` once its device
package exists.

## Names of packages

The prefix of a package says which phones can use it:

| Prefix | Who gets it | Examples |
|---|---|---|
| `pocketarch-` | every phone | `pocketarch-phosh`, `pocketarch-software` |
| the chip | phones with this chip | `mt6878-device`, `mt6878-vdec`, `sm8635-vidc` |
| the phone's short name | this phone, and another only where its `packages` names it | `plinius-device`, `plinius-kernel` |

Projects of their own and packages that only follow an upstream project keep its name
(`libhybris`, `ofono2mm`, `emilia`). The prefix is the package's alone: programs, services, D-Bus
names, settings and paths in the packages say `plinius` on every phone, since the users' settings
and data hang on them.

`pocketarch-transition` takes installed phones from the names before to these: an empty package
under each old name that depends on the new one. The phone removes them by itself
(`plinius-renamed.service`). A new package never takes an old name again.

## Adding a phone

1. `devices/<codename>/device.conf` with `DEVICE_STATUS=planned`.
2. A device package `<short name>-device` in `pkgbuilds/` (udev rules, systemd units, firmware
   paths, binder configuration), its kernel, and the drivers' extensions its chip needs. It
   depends on `pocketarch-base`, the configuration every phone gets (SSH, session defaults,
   service sandboxes, hardening, the start of the Halium services), and provides
   `pocketarch-android-users`: the users of its `ueventd.rc` (`tools/ueventd2udev.py --sysusers`),
   which services such as `health-hal-bridge` run as. A phone with the MT6878 depends on
   `mt6878-device` besides, the configuration every phone with this chip gets, and holds only what
   is its own.
3. `packages` with these, and the pin files.
4. Every area of [CHECKLIST.md](CHECKLIST.md) checked and connected: what to look at on the phone,
   where it gets connected, and what went wrong on the phones before.
5. `DEVICE_STATUS=supported` once an image starts on the phone and passes `tools/phone-check.py`.

All phones share one package repository: a phone installs its own device package, the others stay
out of its image.

## What still ties shared packages to the Plinius

These have to be solved before a second phone can become `supported`:

- `plinius-suspend` depends on `plinius-kmod`.
- `image/mkimage.sh` puts the kernel into the boot images the way the Plinius needs it
  (`image_kernel`, `tools/boot-files.sh`, `tools/crypt-ramdisk.sh`), and `tools/ut-fetch.sh` knows only
  Ubuntu Touch builds as source of the Android images.
