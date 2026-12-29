# The image

What `image/mkimage.sh` builds, what it checks on the way, how an image is tested and offered for
download, and what happens at the phone's first start. The commands for an image of your own are
in [AGENTS.md](../AGENTS.md#make-an-image-for-your-own-phone) and
[TECHNICAL.md](../TECHNICAL.md#your-own-image); [FORK.md](../FORK.md) builds every package
yourself first.

## What it is

One ext4 file system (label `plinius-arch`, 8 GiB unless `-s` says otherwise): the root file system
of the phone, with everything a start needs inside it. PocketArch Installer, a separate PC app, writes it
to the data partition of the phone's own storage or of a memory card, where it lies as
`rootfs.img` and grows after writing; kernel and ramdisk come from the same image
([boot-chain.md](boot-chain.md#stages), stage 8). The image holds `/etc/shadow` and is readable
only by whoever built it (0600).

It is built without root, in a user namespace with qemu-user: an overlay of the build chroot
installs the packages into an empty root, from the local repo `[plinius-local]` and ALARM's
mirrors, and `mkfs.ext4 -d` turns that root into the file system.

## Options

```
image/mkimage.sh [-a android-rootfs.img] [-V] [-k ssh-pubkey] [-u name] [-P] [-r repo-url] [-s size] [-o output.img]
```

| Option | Effect | Without it |
|---|---|---|
| `-a FILE` | Android image of the UT build (`build/ut/<build>/android/android-rootfs.img`, as `tools/ut-fetch.sh` lays it out); `vendor.img`, `vendor_dlkm.img`, `system_dlkm.img` next to it and the boot images one directory above come along | no Android container, no boot files; the system starts up to SSH |
| `-V` | `vendor.img` and `vendor_dlkm.img` stay out (they are Volla's and MediaTek's to pass on); the file system keeps room for them. Needs `-a` | both are in the image |
| `-k FILE` | public SSH key for root; Ed25519 only (`ssh-ed25519`, `sk-ssh-ed25519@openssh.com`, `ssh-mldsa44-ed25519`), as sshd on the phone takes no other | nobody logs in over SSH until a key is added on the phone |
| `-u NAME` | name of the phone's user: lower-case letters and digits, a letter first, at most 32, as the greeter takes it | `user` |
| `-P` | asks twice for the PIN of the user: 4 to 12 digits, as the greeter takes it | the account has no password; the phone asks for a PIN and a username at its first start |
| `-r URL` | the server of `[pocketarch]` for updates, `http(s)://…/aarch64` of a channel | our packages get no updates, not even a new approval |
| `-s SIZE` | size of the file system | 8G |
| `-o FILE` | output file | `build/plinius-arch.img` (`DEVICE_IMAGE` of the device) |

`DEVICE=<directory in devices/>` picks the phone (default `ansuz`). `HAPTIC_FW` gives the firmware
of the vibration motor for the password prompt instead of reading it from `vendor.img`.

The PIN never appears on a command line: it is read without echo, hashed with yescrypt at
libxcrypt's default cost (as every password set on the phone), and reaches `chpasswd -e` through a
file only the builder can read. Only the hash is kept.

## Checks before anything is installed

`mkimage.sh` stops early, before the hour of installing, when:

| Check | Against |
|---|---|
| every UT file it takes (Android images, `boot.img`, `vendor_boot.img`, `init_boot.img`) | its SHA-256 in `devices/<codename>/ut-build.sha256` |
| the SSH key | Ed25519 types only |
| the repo URL | a plain `http(s)://` URL |
| the build chroot, the local repo, user namespaces, the qemu-aarch64 binfmt entry with the `F` flag | present and usable |
| every package of ours in the list (a directory in `pkgbuilds/`) | present in `build/repo/local`; a missing one is named, with the hint to fetch beta or build it |
| `pocketarch-keyring` with `-r` | present in the local repo |
| the database of `[pocketarch]` at the `-r` URL | signed by the key of `pkgbuilds/pocketarch-keyring` |
| the kernel of `plinius-kernel` | fits into UT's `boot.img` with valid AVB data (`plinius-kernel-avb`) |
| the fallback kernel | its package has the SHA-256 in `devices/<codename>/fallback-kernel.sha256` |
| kernel and ramdisks of the UT build | `devices/<codename>/boot-files.sha256` (`tools/boot-files.sh`); `plinius-kmod` is built against exactly that kernel |
| the ramdisk with the password prompt | the size the bootloader loads (`tools/crypt-ramdisk.sh`) |

After the install it checks that the PIN's hash reached `/etc/shadow`.

## Packages

| Source | What |
|---|---|
| the list in `image/mkimage.sh` | the packages of every phone: base system, Phosh and phoc, the hardware bridges, telephony, the security packages, the encryption, Settings, and the forks named so that pacman does not take ALARM's package for a dependency |
| `pocketarch-apps` | the fixed apps (calls, messages, contacts) |
| `pkgbuilds/pocketarch-apps/recommended.list` | the recommended apps up to the line `# Not preinstalled`; those below it (game emulators, Waydroid, …) are only offered in Settings › Apps |
| `devices/<codename>/packages` | what only this phone gets: device configuration, kernel and modules, the chip's drivers |
| `pocketarch-keyring` | with `-r`, to check every update |

Every package enables its own services. `mkimage.sh` enables those that are not a package's own
(sshd, the network, Bluetooth, telephony, NFC, the GNSS, sensor and vibration bridges, the wake
gestures, biomd, timesyncd, CUPS and avahi, greetd, `home.mount`, and the audio and camera bridges
as user services) and disables the
two `wait-online` units.

## What the image holds

### The boot files

With `-a`, `/usr/share/plinius-boot/` holds what PocketArch Installer writes:

| File | Made by | Used for |
|---|---|---|
| `boot.img` | `plinius-kernel`'s boot image inside UT's partition content, the AVB data moved behind it | `boot` of the active slot |
| `vendor_boot.img`, `init_boot.img` | `tools/crypt-ramdisk.sh`: UT's ramdisks with the password prompt ([encryption.md](encryption.md#toolscrypt-ramdisksh)); `systempart=` removed from the command line | `vendor_boot` and `init_boot` of the active slot |
| `zImage` | `plinius-kernel`'s `Image.gz` | a boot entry on the memory card |
| `initrd.cpio.gz` | the same ramdisk as one zstd archive (`tools/card-initrd.py`) | a boot entry on the memory card |
| `vendor.sha256` | SHA-256, size and name of `vendor.img` and `vendor_dlkm.img` as pinned | PocketArch Installer's comparison of the copies from the phone |
| `ut/vendor_boot.img`, `ut/init_boot.img` | UT's images (`vendor_boot` without `systempart=`) | `halium-rebuild`, which puts the prompt's ramdisk together from them after an update |
| `device` | the codename of the phone the image is made for (`ansuz`) | PocketArch Installer writes the boot images to no other phone |

A phone without a UT build (`devices/DEVICE/firmware.sha256`, `-f`) gets only `boot.img`,
`vendor_boot.img`, `init_boot.img` and `device`: the firmware's boot images, its `boot.img` with
the phone's own kernel, its `init_boot.img` with Halium's start ramdisk
(`tools/firmware-boot-files.sh`).

`tools/boot-files.sh` makes the card files from a UT build as the multi-boot manager's installer
does (the kernel of `boot.img`; all vendor ramdisks followed by the ramdisk of `init_boot.img`),
checks them against `boot-files.sha256`, and removes `systempart=` from `vendor_boot.img`'s command
line: it would take precedence over `rootfs.img` on the data partition. Only those bytes of the
header change.

### Other paths

| Path | Content |
|---|---|
| `/var/lib/lxc/android/` | `android-rootfs.img`, `system_dlkm.img`, and `vendor.img`, `vendor_dlkm.img` unless `-V` |
| `/var/lib/plinius-crypt/halium/confirmed/` | the parts of the password prompt in those ramdisks, as the confirmed ones |
| `/var/lib/plinius-kernel/kept/<release>`, `previous` | the fallback kernel with its modules; its first start gives it its boot image and boot menu entry |
| `/.writable_image` | keeps the Halium ramdisk from mounting `/` read-only |
| `/etc/pacman.conf` | `[pocketarch]` before ALARM's repos with `SigLevel = Required` (with `-r`), no `[aur]`, `ParallelDownloads = 10`, `DisableSandboxFilesystem` (UT's kernel has no Landlock) |
| `/var/lib/pacman/sync/pocketarch.db` | the channel's database as fetched and verified at build time, so Settings › Apps knows our packages before the first update |
| `/etc/hostname`, `/etc/locale.conf`, `/etc/machine-info` | `plinius`, `en_US.UTF-8`, `CHASSIS=handset` |
| `/etc/greetd/config.toml` | logs the user straight into Phosh, which locks itself |
| `/etc/systemd/system-generators/systemd-gpt-auto-generator` | linked to `/dev/null`: `/home` comes from this system's data partition (`home.mount`), never from a partition of another system on the card |
| `/root/.ssh/authorized_keys` | the key of `-k` |

The user (`-u`, default `user`, shown as "John Doe") has UID 32011, as on Ubuntu Touch: UIDs from 1000 on are
Android's and shared with the container. Without `-P` the greeter asks for a username at the first
start and the account takes it, with its group and home; the UID stays. `plinius-home-init` makes the
home on an empty data partition for whatever name the account has by then.

### Left out for the first start

Each phone makes these itself:

- the pacman keyring (`plinius-pacman-init.service`, after the clock is set): one master key in
  every copy of an image would let whoever has the image certify a key that all of them trust;
- the machine ID: `/etc/machine-id` is empty, not missing, so systemd writes a new one without
  treating the start as a first boot (presets, `systemd-firstboot`);
- the SSH host keys (sshd);
- the package cache (the build uses the chroot's).

## An image for download

Built with `-a`, `-r` and `-V`, without `-k` and `-P`. Two checks must pass before it is offered.

### tools/image-check.sh

Reads the image with `debugfs`, mounts nothing and changes nothing. It fails when:

- **something of the builder is there:** an SSH key for root or the user (UID 32011, whatever its
  name), SSH host keys, a non-empty `machine-id`, a pacman keyring, a package cache, a shell
  history, a password for root or the user;
- **something only Volla and MediaTek may pass on is there:** `vendor.img` or `vendor_dlkm.img`;
- **something a phone needs is missing:** the first-start PIN prompt (`pocketarch-greeter`),
  `vendor.sha256` naming both files as pinned and room for them, `[pocketarch]` signed and over
  https, only https mirrors, no `[aur]`, `pocketarch-keyring`, `android-rootfs.img`, `system_dlkm.img` and UT's
  `init_boot.img` as pinned, UT's `vendor_boot.img`, both boot images with the password prompt,
  exactly one release of `plinius-kernel` whose kernel is `zImage` and is inside `boot.img` with a
  valid AVB hash descriptor, an older `plinius-kernel` kept as the fallback, `initrd.cpio.gz`, and
  every path a service's sandbox needs that neither systemd nor tmpfiles.d makes
  (`tools/unit-paths.py`).

The phone is the one the image names in `/usr/share/plinius-boot/device` (none: the Plinius);
`DEVICE`, when given, must be that one. A phone that starts from its own firmware
(`devices/<codename>/firmware.sha256`, `-f`; the Edge 50 Ultra and Edge 50 Neo) is checked for what it has instead:
`vendor.img` and `vendor_dlkm.img` stay on its partitions (no `vendor.sha256`, no room for them),
`android-rootfs.img` is Halium's generic one as pinned in `halium/<N>.conf`, `vendor_boot.img` is
the firmware's as pinned, `init_boot.img` an Android boot image but not the firmware's (it carries
Halium's start ramdisk), and `boot.img` holds the kernel of the phone's own kernel package; no
`zImage`, no `initrd.cpio.gz`, and a fallback kernel only for a phone with
`devices/<codename>/fallback-kernel.sha256`.

### image/test-image.sh

Boots the image itself in QEMU (aarch64, `snapshot=on`: the image is never written) up to
`graphical.target`. The phone's kernel does not run in QEMU, so ALARM's generic `linux-aarch64`
boots it, its modules on a second disk. A third disk carries `image/test-image-guest.sh`, started
by a unit handed over as a systemd credential; it only reads, reports on the serial console and
powers off. `tools/image-boot-report.py` judges the report against `image/test-image.expected`,
followed by `devices/<codename>/test-image.expected` of the phone the image names, if there is one
(its units added, a setting it names again replacing the common one):

| Rule | Meaning |
|---|---|
| `active UNIT` | must be active: D-Bus, logind, polkit, NetworkManager, the pacman keyring, greetd, sshd |
| `fails UNIT` | may fail, it needs the phone (Android's system image, the container, the boot chain check, the GPU) |
| `restarts UNIT` | may keep restarting, it needs the phone (charger, USB, wake sensors, backlight, SAR, vibration; greetd, whose greeter finds no GPU) |
| `setting SCHEMA KEY VALUE` | the user finds the setting so after the first boot: a feature the image brings that is hidden while off |

Any other failed or restarting unit, a broken dependency (`pacman -Dk`) or a dead system bus fails
the test. About 6 to 10 minutes; result in `build/image-test/<image>/report.txt` and `serial.log`.

### tools/downloads.sh

```
tools/downloads.sh image IMAGE.img [VERSION]   # check, boot test, pack, latest.json
tools/downloads.sh app FILE...                 # PocketArch Installer: Flatpaks and the archive
tools/downloads.sh sign                        # sign every latest.json and app.json anew
DOWNLOAD_TARGET=user@host:/path tools/downloads.sh upload [images|app]
```

- **image:** runs both checks (`IMAGE_BOOT_TEST=off` leaves the boot test out and says so), packs
  with zstd (level 15, no `--long`, so Python's zstd unpacks it) and writes the `latest.json` of
  the phone the image names, with `version` (the date unless given), `url`, `size`, `sha256`,
  `device` (the codename) and `signed` (when it was signed), its signature `latest.json.sig`,
  plus a `.sha256` file: the Plinius's `images/latest.json`, where every PocketArch Installer looks,
  another phone's `images/<codename>/latest.json` with its images beside it (PocketArch Installer
  0.56 on). The name must follow PocketArch Installer's rule (letters, digits, `.`, `_`, `-`, ending
  in `.img.zst`). Per phone the new image and the one before stay, older ones leave.
- **app:** the Flatpaks (x86_64, aarch64) and the archive of PocketArch Installer under the names the web
  page links, each with a `.sha256`; for the archive `app.json` and `app.json.sig`, pointing at a copy named with its
  version that no later release overwrites.
- **sign:** signs every `latest.json` and the `app.json` anew with the time of now. PocketArch
  Installer takes no `latest.json` signed more than 180 days ago: when no new image comes, sign and
  upload at least every 150 days.
- **upload:** phone by phone, images first, `latest.json` after them, so it never names an image
  not there yet; then the images it no longer names leave. A phone not prepared here is left alone
  on the server. It reads every phone's `latest.json` on the server first and stops before sending
  anything when one names a newer image than the local one, and nothing goes up without a good
  signature.

The signatures are made with the repository's key ([packaging.md](packaging.md#signing)), which is not
on the web server: whoever takes the server over can offer neither an image of their own nor another
phone's or an old one as the newest.

To check a downloaded image by hand (`plinius.gpg` is in this repository under
`pkgbuilds/pocketarch-keyring/`; take it from there, not from the download server):

```
gpg --dearmor < plinius.gpg > pocketarch-key.gpg
gpgv --keyring ./pocketarch-key.gpg latest.json.sig latest.json   # "Good signature"
sha256sum plinius-arch-<date>.img.zst                             # the "sha256" in latest.json
```

`latest.json` and its signature are at `https://dl.pocketarch.eu/images/` (the Edge 50 Ultra's at
`images/ctwo/`, the Edge 50 Neo's at `images/vienna/`); `device` in it must be your phone's codename.

`DOWNLOAD_URL` (default `https://dl.pocketarch.eu`, https only) is where `latest.json` points.
Everything is put together in `build/downloads/` first, as the server will have it.

## PocketArch Installer

PocketArch Installer is a separate app with a repository of its own
([github.com/misc-de/pocketarch-installer](https://github.com/misc-de/pocketarch-installer)). What this repository shows of it:

- It finds the newest image through `images/latest.json` on the web server (another phone's
  through `images/<codename>/latest.json`, from 0.56 on), which names its size and SHA-256, and
  takes only an image from that same server. It has the repository's public key built in and stops
  when the signature is missing or wrong, when the file is for another phone, was signed more than
  180 days ago, or names an older image than one it has seen on this PC. An image file chosen by
  hand is not checked against a signature.
- It reads the top level of `/usr/share/plinius-boot/`: the three boot images for the phone's own
  storage, `zImage` and `initrd.cpio.gz` for a boot entry on the memory card. A card installation
  gets an entry that names only its data partition (`datapart=`).
- For an image built with `-V` it copies `vendor.img` and `vendor_dlkm.img` from Volla OS on the
  phone (the active slot in `super`) and says so, without stopping, if they differ from
  `vendor.sha256`.
- On the newly formatted data partition it leaves the request to encrypt, marked `fresh`, and the
  language and keyboard chosen in the app for the password prompt of the first start
  ([encryption.md](encryption.md#encrypting)); it writes the same language and keyboard into the
  system (`/etc/locale.conf`, `00-keyboard.conf`).
- Its rescue system starts from the boot menu ([boot-chain.md](boot-chain.md#when-a-start-fails)).

## The first start

1. **Password prompt** in the ramdisk, in the language chosen in PocketArch Installer: **Set password** or
   **Continue without encryption**. With a password, only the part of the data partition in use is
   encrypted, which takes seconds ([encryption.md](encryption.md#at-the-next-start)).
2. **First boot of the system:** pacman keyring, machine ID, SSH host keys; `plinius-kernel-install`
   gives the fallback kernel its boot image and boot menu entry.
3. **Greeter** (`pocketarch-greeter`): an account without a password gets no automatic login.
   Instead the greeter asks once, in the installation's look:

   | Page | What | Rule |
   |---|---|---|
   | PIN or password | on its own keypad, or a password with Stevia | a PIN of 4 to 12 digits or a password of 6 to 128 characters; never the encryption password |
   | Username | one field, typed on a keyboard with Latin letters | lower-case letters and digits, a letter first, at most 32; no account, group or folder in `/home` of that name |
   | Password Store | opens with that PIN or password, or with a password of its own | 6 to 128 characters |
   | Language | the languages of the phone first (en, de, es, fr, it, nl, pl, pt, ru, uk), "More…" lists every other | the greeter switches to it at once |
   | Keyboard | Stevia's layouts, those of the language first | |
   | Time zone | those of the language's countries first, every city of tzdata by search | |

   Everything goes to root together at the end (`plinius-greeter-password.service`), which checks the
   username first (a taken one sends the greeter back to its page alone, nothing set), sets the password
   with `chpasswd`, language and keyboard through `systemd-localed` and the time zone through
   `systemd-timedated`, as Settings does, renames the account, its group and its home as
   `pocketarch-account` does (`plinius-rename-user`, `plinius-account-rename.service`), then logs the
   account in. A value that cannot be set is noted in the journal and the login goes on; a rename
   that fails leaves the account its old name.
4. **Phosh**, locked with the new PIN. A new language rebuilds the password prompt in that language
   ([encryption.md](encryption.md#look-language-and-keyboard)).

An image built with `-P` already has the PIN: the phone logs in at once and skips the greeter's
questions.

"Reset Phone…" in Settings (Accounts › Local Accounts, on the page of the phone's first user) leads
back to this first setup: at the next start, before any login, `reset-boot` of `pocketarch-account`
deletes the other accounts, all homes and the system's settings and data listed in
`reset-phone.list`, and takes the first user's PIN away. Installed packages, the boot chain and the
encryption with its password stay. "Reset Account…" does the same for one account's home alone and
keeps its name and PIN. The fingerprints, which the phone's hardware stores for all accounts
together, are deleted in both cases as soon as Android's fingerprint driver runs
(`forget-fingerprints`).

## The QEMU preview

A second image for QEMU, to see the interface, apps and package state without the phone: the same
Arch and Phosh, but with a regular kernel, Mesa and an mkinitcpio initramfs with the `pocketarch-crypt`
hook instead of Halium. Its user `user` has the PIN 1234, its interface is German; it is never
meant for a phone.

| Script | What |
|---|---|
| `image/mkpreview.sh [-s size] [-o dir] [-d]` | builds it (12 GiB); `ARCH=x86_64` with Arch's packages for near-native speed under KVM, `aarch64` (default) with ALARM's, emulated; `-d` for a Wayland trace |
| `image/run-preview.sh` | starts it in a phone's portrait format with touch, keyboard and the mouse as a tablet; serves the local repo to the VM over HTTP while it runs; `PREVIEW_SNAPSHOT=on` discards changes |
| `image/test-preview.sh` | boots it headless and takes screenshots at given times |
| `image/test-unlock.sh` | unlocks Phosh with the PIN and takes screenshots of the overview, optionally of an app |
| `image/test-crypt.sh` | the encryption in the preview's initramfs ([encryption.md](encryption.md#the-mkinitcpio-counterpart)) |

## Tests

`tests/release/` checks `mkimage.sh` (`test_release_mkimage.py`), the boot test and its report
(`test_release_image_boot.py`), the settings the image's user must find
(`test_release_image_settings.py`, the same list as `test-image.expected`), `tools/downloads.sh`
(`test_release_downloads.py`) and the sandbox paths (`test_release_unit_paths.py`).
