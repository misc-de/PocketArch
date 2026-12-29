# Encryption

How the data partition of the phone is encrypted, where the password is asked, how the prompt
stays in step with the system, and what happens when something goes wrong.
[TECHNICAL.md](../TECHNICAL.md#boot-flow) has the short version, [boot-chain.md](boot-chain.md)
the stages of a start.

## What is encrypted

The whole data partition: `userdata` in the phone's own storage, or the data partition of an
installation on the memory card (named by `datapart=` in its boot entry). The system itself lies on
it as `rootfs.img`, next to `/home` and Android's data, so one password covers all of it.

| Item | Value |
|---|---|
| Format | LUKS2, with cryptsetup's defaults for cipher and key derivation |
| Opened as | `/dev/mapper/plinius-data` (mapping `plinius-data`) |
| Room for the header | 32 MiB at the start; the file system is shrunk by that much before it is encrypted in place |
| Key slots | one, holding the password; there is no recovery key |
| File system inside | ext4, unchanged; only ext4 can be encrypted |

Encryption is optional. A plain data partition without a request starts as before, with no prompt
and no delay beyond two quick checks.

## Packages and files

| Part | Package | Role |
|---|---|---|
| `hook` | `pocketarch-crypt` | the screens and steps: unlock, encrypt in place, resume, boot chain check; busybox ash |
| `halium-unlock` | `pocketarch-crypt` | the frame of `hook` for the Halium ramdisk (`/plinius/unlock` there) |
| `plinius-encrypt` | `pocketarch-crypt` | request, cancel, status, password change in the running system |
| `halium-rebuild`, `boot-image` | `pocketarch-crypt` | put the phone's ramdisk together and write it to `vendor_boot` and `init_boot` |
| `look-files`, `background-sync`, `rebuild-initramfs` | `pocketarch-crypt` | keep the prompt's look, language and keyboard in step with the session |
| `pam_plinius_crypt.so`, `login-password-check` | `pocketarch-crypt` | PIN and encryption password must differ |
| `programs.zst`, `init.lz4` | `pocketarch-crypt-ramdisk` | the prompt's programs and scripts for the ramdisk, built by its `make-parts` |
| `/usr/lib/pocketarch-crypt/device/files`, `prepare` | the phone's device package (`ctwo-device`) | what the prompt needs of the phone's own in the ramdisk (its touch driver), and the steps before it asks |
| `plinius-bootcheck` | `pocketarch-bootcheck` | the reference of the boot chain, and its copy in the LUKS2 header |
| `tools/crypt-ramdisk.sh` | this repository | the same ramdisk on the PC, for the image |

## The prompt in the Halium ramdisk

The phone starts through UT's Halium ramdisk ([boot-chain.md](boot-chain.md#stages), stage 6),
a phone without a UT build through Halium's own (`tools/firmware-boot-files.sh`).
`boot-image` changes `scripts/halium` in one place: once the script knows the data partition,
it runs `/plinius/unlock` in a subshell, and if that opened the partition, it mounts
`/dev/mapper/plinius-data` instead. The rest of UT's start (mounting `rootfs.img`, the Android
images, handing over to systemd) is unchanged. The same edit waits for the data partition instead
of a fixed second, and loads the fuel gauge's modules in the background.

`halium-unlock` then decides:

| Data partition | What happens |
|---|---|
| plain, no request | nothing; the display does not even come up |
| plain, request at its top level (`.plinius-crypt-request`) | the choice to encrypt, then encryption in place |
| LUKS2 | boot chain check in the background, then the password prompt |

Before a prompt it loads the touch driver, sets the backlight to half and loads the waveform of the
vibration motor (`haptic_ram.bin`, packed into the ramdisk), so keys vibrate from the first tap.
A phone whose device package brings `/usr/lib/pocketarch-crypt/device/prepare` (in the ramdisk
`/pocketarch/device`) runs its `device_prepare` instead, which may also name another backlight
(`POCKETARCH_CRYPT_BACKLIGHT`). On the Motorola Edge 50 Ultra it loads Motorola's touch driver and
the modules it depends on from `/pocketarch/modules` with `insmod`; display and vibration motor
come up with the first stage. Its haptics driver (`qcom-hv-haptics`) counts the length of a tap
from the tap's upload and ignores a stop, so `unl0kr` uploads the tap again before each key press
(buffybox, patch 0020).

### Programs and libraries

The ramdisk has busybox and an old glibc of its own. `make-parts` copies `cryptsetup`, `unl0kr`
(buffybox), `plinius-progress`, `e2fsck`, `resize2fs`, `blkdiscard` and `plinius-pwrate` from the
Arch packages into `/plinius/libexec`, with every library they need and Arch's loader in
`/plinius/lib`; a small wrapper in `/plinius/bin` starts each of them with that loader. Besides
come the xkb data (only the `evdev` rules, no geometry, no vendor keyboards), libinput's data,
unl0kr's configuration, the default background and the boot logo. Every file of the archives is
owned by root with time 0, so the same packages give the same bytes.

`unl0kr` and `plinius-progress` draw through DRM (LVGL's backend, set in the ramdisk's unl0kr
configuration). Two patches of LVGL, the same in `buffybox` and `pocketarch-progress`, let them
take over a panel from the boot loader. They draw on the first connected connector that drives a
display, passing over writeback and virtual ones (Qualcomm's SDE lists two of those first). Their
first frame is a blocking modeset with the plane unrotated, which replaces the boot logo.

`pocketarch-crypt-ramdisk` holds copies of files of other packages. A new `buffybox`,
`pocketarch-progress`, `cryptsetup`, `pocketarch-security`, or a new `hook` or `halium-unlock`,
needs a new build of it; `tools/freigabe.py --check` reports when one is due
([packaging.md](packaging.md#the-approval-pocketarch-freigabe)).

### How the ramdisk is put together

`halium-rebuild` builds the ramdisk from UT's `vendor_boot` and `init_boot` of the installed system
(`/usr/share/plinius-boot/ut/`), in this order:

1. `programs.zst` (the programs, one zstd frame),
2. UT's platform ramdisk,
3. the firmware of the vibration motor, from `/vendor/firmware`,
4. UT's `init_boot` ramdisk, then the changed `scripts/halium` and `init.lz4` (`hook` and `unlock`),
5. the look of the prompt ([below](#look-language-and-keyboard)).

All of it goes into `vendor_boot` as one zstd archive, filled up with zeros to 19,998,720 bytes;
`init_boot` keeps only an empty archive. The kernel unpacks the archives one after the other, and
a later file replaces an earlier one of the same name. Why the size is fixed:
[boot-chain.md](boot-chain.md#stages), stage 4.

A phone without a UT build has no boot menu on a card, and its bootloader takes larger ramdisks. There the base is the
firmware's `vendor_boot` and the `init_boot` with Halium's start ramdisk, both as
`tools/firmware-boot-files.sh` made them (`/usr/share/pocketarch-crypt/base/`), and the ramdisk keeps
the layout of the image: the programs in front of the firmware's platform ramdisk, then the files
the device package names in `/usr/lib/pocketarch-crypt/device/files` (instead of the vibration
motor's firmware) and the look, all in `vendor_boot`; Halium's ramdisk with the changed
`scripts/halium` and `init.lz4` behind it in `init_boot`. No size is fixed but the partitions'.
Should the longer image reach the vbmeta block the AVB footer names, the block moves behind it
first: the copy is written and read back before the footer names it. A change of those files
(an update of the device package) puts the ramdisk together again.

It writes only over a ramdisk of the same UT build: `vendor_boot` must hold UT's platform ramdisk,
`init_boot` UT's ramdisk or the empty archive. Before writing, the old image is kept as
`<partition>.prev` in `/var/lib/plinius-crypt/halium`; the partition is read back past the page
cache, and the old image goes back if it does not read back as written. `init_boot` is written
first and goes back as well should `vendor_boot` fail. The AVB data behind the image stay.
Afterwards `halium-rebuild` accepts the partitions it wrote with `plinius-bootcheck accept
--written`, so its own changes raise no alarm.

| Call | When |
|---|---|
| `halium-rebuild --update` | pacman hooks of `pocketarch-crypt-ramdisk` (new programs) and `pocketarch-crypt` (new scripts) |
| `halium-rebuild --boot` | `plinius-crypt-halium.service`, at every start while a trial is pending |
| `halium-rebuild` | a change of the look, language or keyboard (`rebuild-initramfs`) |
| `halium-rebuild --status` | what is confirmed, on trial or failed |
| `halium-rebuild --retry` | try parts again whose trial failed |
| `halium-rebuild --output FILE` | build only, write nothing |

New programs or scripts start on trial from the memory card first (entry `plinius-crypt-trial`)
and reach `vendor_boot` and `init_boot` only once the system came up with them; without a card they
are written at once. The parts known to start are kept in
`/var/lib/plinius-crypt/halium/confirmed`, and a change of the look uses those. The trial itself is
described in [boot-chain.md](boot-chain.md#new-kernels-and-ramdisks).

### tools/crypt-ramdisk.sh

The same ramdisk on the PC, for the image:

```
tools/crypt-ramdisk.sh <dir from tools/boot-files.sh or tools/firmware-boot-files.sh> <output dir>
```

It takes the parts from the newest `pocketarch-crypt-ramdisk` in `PKGS` (`image/mkimage.sh` passes
the local repo), or makes them with `make-parts` from the packages when that package is missing or
`UNLOCK_SCRIPT` names a script to try. The firmware of the vibration motor comes from `vendor.img`
of the UT build (`dump.erofs`), or from `HAPTIC_FW`. Output: `vendor_boot.img` and `init_boot.img`
for the phone's own storage, `initrd.cpio.gz` for a boot entry on the card (one zstd archive,
`tools/card-initrd.py`) and `parts/`, which the image keeps as the confirmed parts. It writes to no
device.

For a phone without a UT build (`devices/DEVICE/firmware.sha256`) it takes the device package's
files from the firmware's `vendor_a.img` and `vendor_dlkm_a.img` of slot a (`VENDOR_IMG`,
`VENDOR_DLKM_IMG`; `image/mkimage.sh` looks for them in its `-f` directory), each checked against
its pin. Its `vendor_boot.img` is the whole partition's content with the vbmeta block moved behind
the image and its hash descriptor renewed (`plinius-kernel-avb`); there is no `initrd.cpio.gz`.
On the Ultra the programs make `vendor_boot`'s ramdisk 16.6 MB (the firmware's: 8.5 MB), Halium's
ramdisk with the scripts in `init_boot` 6.3 MB.

## The mkinitcpio counterpart

A system with an initramfs of its own (the QEMU preview, `image/mkpreview.sh`) runs the same `hook`
as an mkinitcpio hook: `HOOKS=(base udev modconf kms keyboard keymap block plinius-crypt filesystems
fsck)` in `/usr/share/plinius-crypt/mkinitcpio.conf`, with busybox init. There the root file system
is encrypted instead of the data partition:

| | Halium ramdisk (phone) | mkinitcpio (preview) |
|---|---|---|
| encrypted | data partition | root file system |
| mapping | `plinius-data` | `plinius-root` |
| request | `.plinius-crypt-request` on the data partition | `/var/lib/plinius-crypt/request` |
| rebuilt by | `halium-rebuild` | `mkinitcpio -P` |

`image/test-crypt.sh` runs the whole way in QEMU on a copy of the preview: decline, a mismatching
repetition, encrypt with the progress view, a wrong and then the right password, and finally checks
that the disk is a LUKS2 container. Every screen is saved as a picture.

## Encrypting

### Requesting it

Settings › Security › Encryption shows the state and offers what fits: **Encrypt…**, **Cancel
Encryption**, or **Change Password…**. It runs `plinius-encrypt` through `pkexec`; passwords travel
on stdin, never on a command line.

```
plinius-encrypt [--request]               # encrypt at the next start (root)
plinius-encrypt --cancel                  # withdraw the request (root)
plinius-encrypt --status                  # encrypted | requested | off | unsupported
plinius-encrypt --change-password [--stdin]
```

`unsupported` means the ramdisk does not carry the prompt (no `/run/plinius-crypt`, which only
`halium-unlock` or the hook make) or the file system is not ext4; a request is then refused, so it
cannot lie around unused.

### At the next start

1. **The choice:** "Encrypt the device?" with **Set password** and **Continue without encryption**.
   The second removes the request.
2. **The password, twice.** An empty password leads back to the choice. After five rounds without
   a matching pair the system starts unencrypted and asks again at the next start.
3. **Encrypting** with a progress view and the time left: `e2fsck`, the file system shrinks by
   32 MiB, then `cryptsetup reencrypt --encrypt` in place.
4. **"Encryption complete"**, the partition is opened and the start goes on.

While encryption is set up, the screens are black, without the background picture.

**A new installation** (the request says `fresh`, as PocketArch Installer leaves it on a newly formatted
data partition) does not go over the whole partition: the file system shrinks to its smallest size
(`resize2fs -M`), the rest of the partition is discarded (`blkdiscard`), only the part in use is
encrypted (`--device-size`), and the file system grows over the whole opened device again. That
takes seconds instead of minutes. A request from `plinius-encrypt` never says `fresh`.

`resize2fs` only changes a file system checked since its last mount. `e2fsck` records its check
only with a clock past 2010, and the Motorola Edge 50 Ultra's ramdisk runs in 1970. There the check
is dated with the latest time in the superblock (last mount or write), which that clock wrote too.

### Changing the password

`plinius-encrypt --change-password` checks the current password first, then the new one, and runs
`cryptsetup luksChangeKey`. The new password must be:

- not empty;
- typeable on the keyboard at startup: every character must be on unl0kr's keys
  (`/usr/share/buffybox/unl0kr-keycaps`), else the phone could no longer be unlocked;
- different from the PIN (login password) of every user (`login-password-check` compares it with
  `/etc/shadow` through libcrypt, and logs nothing).

The exit status tells Settings what went wrong (3 wrong current password, 4 not typeable, 5 a PIN,
6 not encrypted).

### PIN and encryption password

The PIN is short and typed in view of others many times a day, so it never opens the encryption.
Both directions are checked:

| A new … | is refused if it is … | by |
|---|---|---|
| encryption password | the PIN of a user | `plinius-encrypt` (`login-password-check`) |
| PIN or login password (`passwd`, Settings) | the encryption password | `pam_plinius_crypt.so` in `/etc/pam.d/passwd`, tried against the open LUKS header; Settings says why |
| first PIN at the first start | the encryption password | `plinius-greeter-config` (`cryptsetup open --test-passphrase`) |

The encryption password set at the first start comes before any PIN exists; the greeter then
checks the PIN against it.

### Strength

If `pocketarch-security` is installed, `plinius-pwrate` rates a new password, in the ramdisk as well
(there without the dictionary check). Only the rating is kept, never the password:
`plinius-crypt-strength.service` moves it from `/run/plinius-crypt` to
`/var/lib/plinius-crypt/strength`, and the Security page of Settings shows it. A rating made in the
system is never replaced by one from the ramdisk.

## Unlocking

"Password to unlock" with the on-screen keyboard. A wrong password asks again, with "Wrong
password." above the field. The prompt's switch-off button asks "Switch off?" first. Should
unl0kr not start, the hook falls back to a prompt on the console.

After the password the boot logo (the mark and wordmark phoc shows at its start, at the same size
and place) stays with "Starting the system…" below it until the session takes the display. A
drop-in for `user@.service` in `/run` asks the logo to hand over, and it keeps its picture until
phoc's first frame replaces it. Nothing of this stays in the system.

## Look, language and keyboard

The prompt looks like the session's on-screen keyboard over the user's wallpaper.

| What | From | Written as |
|---|---|---|
| keyboard look (original or glass) and accent color | `look-install`, from the session | `60-plinius-look.conf` |
| background | `background-install`, from the session | `glass-background.bin` |
| keyboard layout (on screen and hardware) | the session's first layout, else the system keymap | `40-plinius-keyboard.conf` |
| names of the layouts on the space bar | xkeyboard-config's translations | `45-plinius-layout-names.conf` |
| texts of the prompt | `/etc/locale.conf` | `/etc/plinius-crypt.l10n` |

- **Keyboard:** Stevia's keys (buffybox), in the layouts us, de, es, fr, it, nl, pl, pt and ru. With
  Russian, a hardware keyboard keeps US as well (Alt+Shift switches), so a Latin password can always
  be typed.
- **Background:** `background-sync` runs in the session and, 20 seconds after a change, renders the
  wallpaper at 108 × 240 pixels, blurred; unl0kr scales it up. Wallpapers of the system are blurred
  lightly, the user's own pictures so strongly that only their colors remain, since this copy is
  not encrypted. A 360° photo of `pocketarch-ambient` gives its middle, "No picture" the plain
  color. Until the user picks a wallpaper the background is black.
- **Accent:** until the system knows the user's accent color, Arch blue (`#1793d1`).
- **Texts:** the prompt's texts are translated into de, es, fr, it, nl, pl, pt and ru (a plain
  lookup table, the ramdisk has no gettext); any other language gets English.
- **First start:** the ramdisk of a new installation still speaks English with a US keyboard.
  PocketArch Installer leaves the chosen language and keyboard on the plain data partition
  (`.plinius-crypt-l10n`, `.plinius-crypt-keyboard`), and the prompt of that first start takes them.

Changes reach the ramdisk through `plinius-crypt-initramfs.service` (`rebuild-initramfs`), started
by `background-install`, `look-install` and `plinius-crypt-locale.path` (which watches
`/etc/locale.conf`, `/etc/vconsole.conf` and `00-keyboard.conf`). It waits for the files to settle,
builds at most once in five minutes, and builds again if something changed meanwhile. A change of
the look writes `vendor_boot` and `init_boot` directly, with the confirmed parts; nothing is written when the result
equals what is there.

## The Password Store

The keyring of the apps' passwords (`pocketarch-login-keyring`) has nothing to do with the disk
encryption. At the first start the greeter asks whether it opens with the PIN, handed over by the
lock screen, or with a password of its own (6 to 128 characters); Settings › Lock & Unlock changes
that later. With the PIN, `passwd` keeps it in step when the PIN changes.

## The boot chain before the password

On an encrypted phone, `plinius-bootcheck` keeps a copy of its reference of the boot chain as a
token in the LUKS2 header. Before the password, the prompt compares the partitions of the active
slot (`lk`, `boot`, `vendor_boot`, `init_boot`, `dtbo`, the three `vbmeta`) and the system's own
entries on the boot menu card with that copy, hashing in the background while display and touch
come up. It also compares the slot the phone started from with that of the copy.

- **Unchanged:** nothing is shown. The prompt never shows an all-clear, since a swapped ramdisk
  could show one too.
- **Changed:** a full-screen warning names the changed parts ("Kernel (boot_b)", "Boot menu entry
  …") with **Enter password anyway** and **Switch off**; after five minutes without an answer the
  prompt comes. The prompt and the boot logo after it are red for this start (only in RAM), with
  "Warning: the start system was changed." below the field.
- The prompt leaves its result in `/run/plinius-crypt/prompt-check` (`unchanged`, `changed`, `no
  reference`, `failed`).

After the start `plinius-bootcheck check` compares the partitions with its own reference inside the
encrypted system, and the copy in the header with that reference (`luks:token`); a start of the
encrypted system without the prompt's mark, after starts with one, counts as a change too
(`ramdisk:prompt`), and so does a start from another slot than the reference's (`boot:slot`). Until a change
is accepted in Settings › Security › Boot Chain, phoc's start-up logo stays red and the backgrounds
of the desktop and the lock screen are plain red; a notification leads there. The first start after
encrypting has no copy in the header yet, so the check before the password begins with the next one.

## When something goes wrong

| Situation | What happens |
|---|---|
| Encryption breaks off after the LUKS2 header was written | "Encryption interrupted": the next unlock with the password resumes it (`cryptsetup reencrypt --resume-only`, with progress), then opens the partition |
| Encryption fails before that | "Encryption failed": the data are unchanged, the system starts unencrypted, the request stays and is tried at the next start |
| `e2fsck` reports errors | nothing is encrypted |
| A new ramdisk does not start on trial | choose "Arch Linux" in the boot menu; the next start drops the trial, and the parts are tried again only when new ones come or with `halium-rebuild --retry` |
| A partition does not read back as written | the old image is written back; the last one stays as `<partition>.prev` in `/var/lib/plinius-crypt/halium` |
| The ramdisk lacks the programs | `halium-unlock` writes the kernel's unpacking messages to the kernel log; `plinius-encrypt --status` says `unsupported` |
| The phone does not start at all | the rescue system from the boot menu ([boot-chain.md](boot-chain.md#when-a-start-fails)) |
| The password is forgotten | the data cannot be opened: there is no second key slot |

## Tests

`tests/boot/` covers the hook (with stubs for cryptsetup, the display and the partitions), `halium-rebuild`, `boot-image`, `make-parts`,
`tools/card-initrd.py`, `look-files` and `plinius-encrypt` on the host;
`tests/release/test_release_bootcheck.py` the boot chain check; `image/test-crypt.sh` the whole way
in QEMU.
