# Devices

PocketArch is made for several phones: one directory per phone, named after its codename, all side
by side. A phone names its Halium generation in `device.conf`; what is the same for every phone of
a generation is in `halium/`.

```
devices/ansuz/        Volla Phone Plinius       Halium 14
devices/ctwo/         Motorola Edge 50 Ultra    Halium 16, planned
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

| Variable of `device.conf` | Meaning |
|---|---|
| `DEVICE_NAME`, `DEVICE_SOC` | the phone and its chip, as people know them |
| `DEVICE_HALIUM` | the Halium generation, a file in `halium/` |
| `DEVICE_STATUS` | `supported`: images can be made; `planned`: the tools refuse to make one |
| `DEVICE_HOSTNAME` | host name of a new system |
| `DEVICE_IMAGE` | file name of the image in `build/` |
| `DEVICE_UT_URL` | where the Ubuntu Touch builds are |

A planned phone has only `device.conf`, with the first four variables.

## Adding a phone

1. `devices/<codename>/device.conf` with `DEVICE_STATUS=planned`.
2. A device package `device-<maker>-<codename>` in `pkgbuilds/` (udev rules, systemd units, firmware
   paths, binder configuration), its kernel, and the drivers' extensions its chip needs.
3. `packages` with these, and the pin files.
4. `DEVICE_STATUS=supported` once an image starts on the phone and passes `tools/phone-check.py`.

All phones share one package repository: a phone installs its own device package, the others stay
out of its image.

## What still ties shared packages to the Plinius

These have to be solved before a second phone can become `supported`:

- `health-hal-bridge`, `plinius-games` and `plinius-dos-installer` depend on `device-volla-ansuz` by name.
- `plinius-suspend` depends on `plinius-kmod`, `plinius-auracast` on `plinius-kernel`.
- `image/mkimage.sh` puts the kernel into the boot images the way the Plinius needs it
  (`image_kernel`, `tools/boot-files.sh`, `tools/crypt-ramdisk.sh`), and `tools/ut-fetch.sh` knows only
  Ubuntu Touch builds as source of the Android images.
