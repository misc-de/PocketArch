# Boot chain

What happens from power-on to the desktop on the Volla Phone Plinius (Halium 14, MediaTek MT6878),
and how new kernels and ramdisks get there without leaving the phone unable to start.
[TECHNICAL.md](../TECHNICAL.md#boot-flow) has the short version.

## Stages

| Stage | What | Where | Notes |
|---|---|---|---|
| 1 | Preloader | boot LUs of the UFS storage | On a PC it shows up for about 2.6 s as USB device `0e8d:2000` (MT65xx Preloader). A second preloader right after it means the crash dump path ran (AEE). |
| 2 | Bootloader `lk` | `lk` of the active slot (with `tee`, `gz`, `sspm`, `mcupm`, `scp`, `dtbo`) | Reads the boot menu only from a memory card (first partition, `abm_settings`). Without a card it starts the active slot directly. Fastboot (`0e8d:201c`): Volume down + Power. |
| 3 | AVB check of `boot` | footer in the last 64 bytes of `boot`, vbmeta block behind the image | Runs at **every** start, card entries included. With the bootloader unlocked a wrong hash does not matter, but a missing or broken vbmeta block stops the start (`ASSERT g_boot_info.hdr_loaded`, reset). `plinius-kernel-avb` moves the block behind every new image and updates its hash descriptor. |
| 4 | Kernel and ramdisk loaded | internal: `boot`, `vendor_boot`, `init_boot` of the active slot; card: `db/entries/<name>.conf` (`linux`, `initrd`, `dtb`, `options`) | `lk` maps for the ramdisk of every start, one from the card too, only as much room as `vendor_boot` and `init_boot` hold. The whole ramdisk is therefore one zstd archive in `vendor_boot`, filled up with zeros to 19,998,720 bytes, and `init_boot` holds an empty one. |
| 5 | Kernel | `plinius-kernel` (UT's Halium kernel merged with Google's ACK `android14-6.1` and linux-6.1.y) | The prebuilt MediaTek modules load unchanged: the build checks their 2560 symbol CRCs. |
| 6 | Halium ramdisk | UT's ramdisk with the step of `pocketarch-crypt` | Loads the modules, brings up display and touch, asks for the password (LUKS2) and opens `userdata` as `/dev/mapper/plinius-data`. Before the password it compares the boot chain with the reference of `pocketarch-bootcheck` (see TECHNICAL.md). |
| 7 | Data partition | `plinius-data` (ext4) | `super` is resolved with `parse-android-dynparts` for the Android images. |
| 8 | Root file system | `rootfs.img` on the data partition (40 GiB, loop) | `/.writable_image` in it keeps the Halium ramdisk from mounting `/` read-only. The command line of `vendor_boot` has no `systempart=` (removed by `tools/boot-files.sh`), so the ramdisk takes `rootfs.img`. |
| 9 | systemd | Arch Linux ARM | `mount-android-partitions` (slot from `/proc/bootconfig`), the Android container in LXC (needs `androidboot.slot_suffix`), `plinius-kernel-boot` and `plinius-crypt-halium` confirm what is new, `pocketarch-bootcheck` reports changed boot partitions. |

An installation on the memory card starts from its own entry in the boot menu: kernel and ramdisk
come from the card, and the entry names only its data partition (`datapart=`), where `rootfs.img`
lies as on the internal storage.

A phone that was switched off and gets power over USB is started by the bootloader in charger mode;
the system then restarts once into the normal mode (`plinius-charger-boot`).

## New kernels and ramdisks

The slot never changes: `lk` would then start the other system (Volla OS of the delivery). A start
from another slot than the accepted one therefore raises an alarm of the start check
([security.md](security.md)).

- **Kernel** (`plinius-kernel-install`): a new kernel becomes the default at once and is written to
  `boot` of the active slot; the kernel that was there stays as the fallback. With a memory card,
  the fallback is the menu entry "Arch Linux (previous kernel …)", and the menu's autostart points
  to "Arch Linux" again. Without a card, `plinius-kernel-install restore` writes the fallback back.
  On a card installation the new kernel goes into the system's own entry, and the old one becomes
  `<entry>-kernel-previous`.
- **Ramdisk** (`halium-rebuild`): new parts of `pocketarch-crypt-ramdisk` first start from the
  memory card as a trial (entry `plinius-crypt-trial`: the installed kernel with the new ramdisk).
  Once the system is up, `plinius-crypt-halium.service` writes the same images into `vendor_boot`
  and `init_boot`. If the trial does not come up, choosing "Arch Linux" in the menu starts the old
  ramdisk, and the next start drops the trial. Without a card the new parts are written at once.
  Before writing, the old image is kept and written back should the partition not read back as
  written.

## Boot menu on the memory card

The first partition of the card (`abm_settings`, ext4) holds the menu of Volla's Android Boot
Manager: `db/db.conf` (default entry, timeout), `db/last_index` (the autostart, written by the
bootloader) and one file per entry in `db/entries/`. `real.conf` (`xtype droid`) starts the system
in the phone's own storage. The menu lists the entries in the order of their files.

The card is not encrypted, so what is on it counts as foreign: `plinius-kernel-install` and
`halium-rebuild` use it only through a mount that follows no symlink (`nosymfollow`), and refuse a
menu whose directories or files are links or no plain files. Nothing is written there then: a new
ramdisk stays unwritten, and every start tries again until the card is out or in order.

## When a start fails

Start the rescue system from the boot menu (it comes with PocketArch Installer), and read before writing
anything:

- `expdb`: a partition with the bootloader's logs of every start (a ring buffer at its end).
- `/sys/fs/pstore`: the kernel log of the previous start.

A broken vbmeta block in `boot`, or a ramdisk larger than the room `lk` maps, makes the start fail
before the kernel prints anything; both show up only in `expdb`.
