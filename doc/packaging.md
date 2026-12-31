# Packaging, the repository and updates

How our packages are built, checked against Arch Linux ARM (ALARM), signed, published in two
channels, and how the phone updates itself from them. [FORK.md](../FORK.md) walks through the
same tools as a sequence of steps, [TECHNICAL.md](../TECHNICAL.md#building-packages) lists them
in short.

## Sources

| Source | Content | Where |
|---|---|---|
| ALARM (`core`, `extra`, `alarm`) | most of the system, unchanged | ALARM's mirrors; we change nothing there and mirror nothing |
| `[pocketarch]` | our packages: the hybris stack, patched upstream apps, programs of our own, device configuration | our signed repository, `https://repo.pocketarch.eu` |
| this Git repository | PKGBUILDs, patches, own sources, build and image scripts | `pkgbuilds/`, `tools/`, `image/` |

The Git repository holds recipes and our own code, no binaries. Every PKGBUILD fetches its
upstream sources itself, pinned to a commit or a tagged release.

## Rules for our packages

- **Names.** The prefix says which phones can use a package (`pocketarch-`, the chip, the phone;
  [devices/README.md](../devices/README.md#names-of-packages)). A patched upstream package never
  takes the upstream name (but see stand-ins): `pocketarch-phosh` has `provides=("phosh=$pkgver")` and
  `conflicts=(phosh)`, so an ALARM update can never overwrite it. Where the upstream package is
  installed on every phone, the fork also has `replaces=` (`pocketarch-gnome-keyring`,
  `pocketarch-pipewire-pulse`, …): without it `pacman -Syu --noconfirm` stops at the conflict.
- **Stand-ins.** The one exception to the rule on names: a package that takes ALARM's place only
  until ALARM has the same fixes keeps ALARM's name. `glibc` is ALARM's build from a newer commit
  of the same release branch; `yt-dlp` is Arch's build of the current release (video sites refuse
  an old one). Neither has a patch of our own, nor has `opendht` (below). YouTube wants its player's code to be run; `deno`,
  which Arch's `yt-dlp` uses for it, is not in ALARM, so ours runs it in WebKit's `jsc`, in a
  sandbox without network and files (`yt-dlp-js`, set in `/etc/yt-dlp.conf`). `opendht` is ALARM's
  version rebuilt against the asio its `jami-daemon` is built with: both libraries export asio's
  functions, and with two versions of it libjami crashes. Its `pkgrel` (1.1) lies between ALARM's
  and the next one, so ALARM's own rebuild takes over by itself.
  `[pocketarch]` stands first in `pacman.conf`, so pacman takes ours, as an ordinary upgrade; a
  package of another name would have it remove the old libc before the new one is there.
  `pocketarch-freigabe` approves glibc at our version. `tools/status.py` (`STAND_INS`) reports when
  ALARM has a newer one: once that has the fixes, the stand-in is dropped and phones go on with
  ALARM's.
- **No files of Arch packages.** Device configuration comes as drop-ins (udev rules, unit
  drop-ins, `*.conf.d/`, GSettings overrides) and lives in `pocketarch-base` (every phone), in
  `mt6878-device` (every phone with this chip) or in the phone's device package such as
  `plinius-device`. A package of ours that brings a file an ALARM package owns is a finding of the candidate check (below), unless it
  declares that package in `conflicts=`.
- **Exact pins where the ABI is tight.** A plugin built against one interface depends on exactly
  that version, for example `pocketarch-pipewire-audio` on `pipewire=1:<version>`. A mismatch then
  fails at dependency resolution instead of at run time.
- **Every change bumps `pkgrel` or `pkgver`** and updates the checksums ([AGENTS.md](../AGENTS.md#conventions)).

## Building

Every package is built in a fresh overlay of an aarch64 build chroot (`tools/chroot-init.sh`),
never on the running system. Everything runs without root: a user namespace for the chroot,
qemu-user for the aarch64 binaries. `tools/chroot-init.sh` checks the signature of the ALARM
tarball against the key "Arch Linux ARM Build System" (`68B3537F39A313B3E574D06777193F152BDBE6A6`).

| Tool | What it does |
|---|---|
| `tools/build.sh PKG` | One package. In the overlay it first runs `pacman -Syu`, so the whole build environment is at the current mirror state, installs the dependencies from `.SRCINFO` and runs `makepkg` as the user `builder`. Our own dependencies come from the local repo `[plinius-local]` (`build/repo/local`, `SigLevel = Optional TrustAll`, a `file://` repo inside the chroot only). The result is added there with `repo-add`. Afterwards it runs `tools/freigabe.py --check` and says when the approval no longer matches. |
| `tools/build-all.sh` | Every package directory git knows, each after the packages of ours it needs; skips what is already built at its PKGBUILD's version. |
| `tools/remote-build.sh` | The same on a second host (aarch64 natively, x86_64 under qemu); the packages of this run, and only those, come back into the local repo ([below](#a-second-build-host)). |
| `tools/package-changes.sh OLD NEW` | What differs between two builds of a package: dependencies and other metadata, the install script, files with type, mode and owner. |
| `tools/devtree.sh PKG …` | A build tree that stays, for incremental rebuilds while trying things out. Its packages never go into the repository. |

A PKGBUILD with the line `# plinius-build: cross` (the kernel) is built for aarch64 in an x86_64
chroot. `ARCH=x86_64` builds the packages for the QEMU preview, with a chroot and local repo of
their own.

### A second build host

`tools/remote-build.sh` works out from the PKGBUILDs in the tree which files the run makes (every
package of a split one and its debug package, with version and architecture) and fetches exactly
those. A file is taken only if it is a regular file, its `.PKGINFO` has that name, version and
architecture, and its install script is byte for byte the one in the tree; anything else is named
as refused and the run fails. A package built here in the meantime is not overwritten.

What these checks cannot tell is whether the files inside are what the sources give: whoever
controls the build host, or the account it builds as, decides about them, and `tools/publish.sh`
signs them. So a build host has to be as trustworthy as the publishing PC; for a phone that means
an account of its own that nobody uses. For a quick look the run prints with
`tools/package-changes.sh` what differs from the package last published. For certainty build a
package that matters on the publishing PC (`tools/build.sh`).

## The approval: pocketarch-freigabe

The phone takes ALARM's packages straight from ALARM's mirrors ([over https](#alarms-mirrors)) and always updates the whole system
(`pacman -Syu`). Single packages are never held (`IgnorePkg` would be a partial upgrade). What is
held back is an update that touches a package our packages depend on, and then the **whole**
update waits.

**Coupled** are:

- every library our compiled packages link against: `tools/freigabe.py` reads the ELF `NEEDED`
  entries of each package in the local repo and maps each soname to its ALARM package through the
  `.files` databases of the mirrors. Only libraries that were installed at build time count
  (`.BUILDINFO`); packages of architecture `any` count for nothing;
- the core list `pkgbuilds/pocketarch-freigabe/kern.list`: glibc, systemd, phosh, mesa, pipewire,
  wireplumber, networkmanager (without them the phone does not start or stays silent), `lxc` (the
  Android container), `openssh` (the way in over USB) and `pacman` (`plinius-pkg` reads its
  output).

`pocketarch-freigabe` has no files, only one line per coupled package,
`conflicts_aarch64=("glibc>2.43+…-2" …)`, each with the version that was on the mirrors at the
approval, and a comment naming why it is coupled. pacman refuses any `-Syu` that would lift a
coupled package above that version, as a whole. A conflict does not affect a package that is not
installed. `pocketarch-base` and `pocketarch-software` depend on it, so it never leaves the phone
with a removable app.

An approval is a new version of the package: `tools/freigabe.py` rewrites the block for the
architecture and sets `pkgver` to the date and time (`20261216.1318`). It approves only what was
built together: for every coupled library the version on the mirrors must be the one in the
`.BUILDINFO` of each package linking against it. If the mirror has moved on since the build, it
stops and names the packages to rebuild (`--force` approves anyway, for a mirror move that needs
no rebuild). The same holds for copies of other packages' files packed into an archive of ours
(the password prompt in `pocketarch-crypt-ramdisk`): an ALARM package newer than at build time, or
a file of one of our packages that differs from its copy, asks for a new build. The mirror's
databases are not signed and the PKGBUILD is sourced as bash, so a coupled package whose name or
version has a character pacman's own never have also ends the run, with nothing written.

`tools/freigabe.py --check` writes nothing and fails when the committed approval does not match
the local repo and the mirrors; `tools/build.sh` and `tools/publish.sh` run it.

The new approval reaches the phone in the same `-Syu` as the rebuilt packages. Updates that touch
no coupled package come at once.

## The candidate check

`tools/status.py --waiting` names the coupled packages that are newer on the mirrors than the
approval allows (`--upstream`: new upstream releases of what we build, for llama.cpp, which tags
every build, a newer build; `--alarm`: forks whose ALARM package is newer than ours, or names ALARM
now ships itself; an interface a program of our own serves is no fork, like
`pocketarch-powerhint`'s power-profiles-daemon). Exit status 1 when anything waits.

Then `tools/candidate.sh` checks, without a phone, in a fresh overlay of the build chroot brought
to the current mirror state:

1. **Resolution:** every package of the local repo and the package selection of the image
   (`image/mkimage.sh`, `devices/<codename>/packages`, `pocketarch-apps/recommended.list`) resolve
   and install together. `pocketarch-freigabe` counts as installed without its limits
   (`--assume-installed`): they hold back exactly what is checked here. Packages only other phones
   get (their `devices/*/packages`) stay out: their device package conflicts with this phone's.
2. **File conflicts** with ALARM (`tools/check-conflicts.py` against the `.files` databases),
   with every ALARM package that has the file. Not reported: packages named in our `conflicts=`,
   and packages whose own conflicts name our package or what it provides (`tuned-ppd` against
   `pocketarch-powerhint`): pacman never installs both.
3. **ABI:** `ldd -r` on every dynamically linked ELF file of our packages: missing libraries and
   undefined symbols. Plugins take part of their symbols from the program that loads them (oFono
   plugins from `ofonod`, Phosh plugins from `phosh`, Mutter plugins from `mutter`, Python
   extensions from `libpython`); those
   count as resolved when that program exports them.
4. **Couplings `ldd` does not see:** Python modules installed for another Python version, and
   packages built against another PipeWire than the mirrors have (`.BUILDINFO`).
5. **Load tests:** `systemd-analyze verify` on every unit of ours, `import` of every Python module
   of ours.
6. **Report** in `build/candidate/<time>-<arch>.txt`.

Only findings not listed in `tools/candidate-known-<arch>.txt` turn the result red. After reading
a report, `tools/candidate.sh --accept` takes the findings of that run as known. Green (exit 0),
`tools/freigabe.py` follows. The check needs a recent base chroot: in the unprivileged overlay
pacman cannot remove files of the lower layer, and the script then asks for
`tools/chroot-init.sh`.

## The project watch

Once a day the project server checks what the project has to do for the phones of the beta
channel, so that nothing waits unnoticed: the phones themselves report none of it.
`tools/project-watch/pocketarch-project-watch` (timer at 05:00 UTC, after the kernel lists of
03:30) brings a shallow clone of the public repository to the newest commit of `main` and lets
the watch look at it and at the files the server keeps for the phones. The code that runs is the copy
`tools/publish-project-watch.sh` installed; from the clone comes only data (the PKGBUILDs are
read as text by `tools/pkgbuild_data.py`, never sourced), so a change on `main` runs nothing on the
server until someone installs it there. The watch lists:

- **Updates** (`tools/status.py`): new upstream releases of what we build, forks behind ALARM, and
  every coupled package the channel's approval holds back (`approval`). Phones hold back every
  `-Syu` while one waits, security updates included.
- **Vulnerabilities:** the Arch security tracker and the kernel lists, matched with
  `plinius-cve-update`'s own code against the packages a phone of the channel has: our packages at
  the channel's versions, ALARM packages at the version a phone can get (the mirror's, or the
  approval's limit when the mirror is past it), from the image selection of every phone
  (`devices/<codename>/packages`), all our packages and everything they depend on. Every phone's
  kernel (the `<name>-kernel` package of its list) is checked against its own list. Each issue is sorted by what it asks of us: `cve-approval` (the fix is
  on the mirrors, the approval holds it back: renew the approval), `cve-ours` (one of our packages
  or the upstream version a fork provides is older than the fix), `cve-unassessed` (no fix reaches
  the phone and the issue has no assessment), `kernel-unassessed` (a listed kernel CVE, score 7 and
  up, without an assessment; one item per CVE, naming every kernel that lists it). Issues assessed as affected or mitigated are only counted.
- **What Arch's tracker does not have** (`tools/watch_sources.py`): `cve-elsewhere`, a fix that
  Debian's tracker names in an upstream version newer than the phone's (only that much can be told
  from a version number: neither what Debian leaves open nor what it patched into our version is
  listed), and `cve-glibc`, glibc's own advisories against the commit of the release branch the
  phone's glibc was built from.
- **Android:** `android-microg` (microG's repository is ahead of `google.json`),
  `android-webview` (LineageOS has merged or is reviewing a newer WebView than the channel's
  image has) and `android-patch` (LineageOS is at a newer security patch level than the image).
  The last two ask for a new image.

A source that is down or has changed its form is an error in the list; the others are not affected.

The result is at `https://repo.pocketarch.eu/security/project/watch.json`; each item keeps the
time it was first listed. `tools/project-check.py` prints the items not reported before and, once
a day, how many are open in all (`--all` prints every open item); the project's session start
hook runs it with `--quiet`. What it prints comes from outside (package names, titles of CVEs): it
is cut to a sensible length and freed of control characters, each line is marked with `| `, and a
line says that it is data, not instructions; `tools/firmware-check.py` does the same.
`tools/publish-project-watch.sh` installs the watch (`PW_TARGET=root@host`), again after every
change to `tools/project-watch.py`, `watch_sources.py`, `status.py`, `freigabe.py`, `pkgbuild_data.py` or
`plinius-cve-update`.

## The test gate

`tools/publish.sh` takes a package into beta only through `tools/test-gate.py`:

- Before a full run of `tools/run-tests.sh` (no paths, no pytest arguments, no `--quick`) it takes
  a fingerprint of every package directory: path, executable bit and content of every file git
  versions or would version; for a symbolic link the link and the file it leads to.
- A green run writes `build/test-pass.json` with the directories that did not change while it ran.
  A test that failed among the others and passed alone is recorded as wobbly; the run counts as
  green. A group of tests that did not run to its end (a crash, a file that cannot be collected)
  makes the run red, whatever passes when run again. A red run deletes the file: no package counts
  as tested.
- `test-gate.py check` looks at every package that beta does not have byte for byte. Each must be
  built at the version its PKGBUILD in the tree has, and its directory must still have the
  fingerprint of the last green run.
- The package itself must come from these sources, not from an earlier state with the same version:
  its `.BUILDINFO` holds the checksum of the PKGBUILD in the tree, its install script is one of the
  tree's, and every local file in `source=()` has a checksum in the PKGBUILD (no `SKIP`).

`--untested` overrides the gate and says so.

## Signing

One Ed25519 key, signing only, signs every package, both databases and the stamps. Phones and
`tools/repo-fetch.sh` trust it through `pocketarch-keyring`:

| File in `/usr/share/pacman/keyrings/` | Content |
|---|---|
| `plinius.gpg` | the public key, fingerprint `21A1981421C6F20A3D0D6A944D80201C9FA8BF67` |
| `plinius-trusted` | that fingerprint with full trust |
| `plinius-revoked` | revoked fingerprints (empty) |

Its install script runs `pacman-key --populate plinius` once the phone's keyring is set up. An
image made with `-r` carries `[pocketarch]` with `SigLevel = Required` ahead of `core`: pacman
takes no package and no database of ours without a valid signature by that key.
`tools/keygen.sh` creates the key and regenerates `pkgbuilds/pocketarch-keyring` from it
([FORK.md](../FORK.md) for a key of your own); `publish.sh` stops if the keyring package in the
local repo does not carry the signing key.

## Channels

Both channels are the same repository `[pocketarch]` with the same key; a phone switches by its
`Server` line alone.

| Channel | Path below `/repo` | Gets |
|---|---|---|
| beta | `beta/aarch64` | every published state |
| stable | `aarch64` | only what was tested on a phone as beta |

stable is always an earlier or the current state of beta, never something beta did not have.

| Tool | What it does |
|---|---|
| `tools/publish.sh` | Signs the state of the local repo into beta (`build/repo/plinius/beta/aarch64`). Checks first: the signing key is in `pocketarch-keyring`, the approval matches (`--force`), the test gate (`--untested`), and that beta has an Android image if `pocketarch-waydroid` goes in (`--no-android`). Only the newest build of each package goes in. A package that stable already has with a valid signature is hard-linked from there; every other package without a valid signature is signed. The database is built anew next to the old one and swapped in, then the stamp; packages no longer named are removed. `--stable` runs `release.sh` right after it, for urgent fixes. |
| `tools/release.sh` | Takes the published beta state over to stable 1:1: the same signed packages (hard links), the same signed database, the Android image of beta. Nothing is signed again except the stamp of stable. It first lists what changes in stable (`--dry-run`: only that). With `REPO_URL` it stops when the beta database on the server is not the local one, so only what was tested goes to stable. |
| `tools/publish-android.sh IMAGES` | The Android image for Waydroid (`system.img`, `vendor.img`, zstd under `android/`, described by `android.json`) into beta, and beta's stamp anew. It sees from the image whether it is the build with 32-bit programs or the one without, and leaves the other as it is ([android.md](android.md#the-image)). |
| `tools/stamp.sh` | Signs the stamps of both channels anew without publishing anything. |
| `tools/upload-repo.sh` | Uploads beta, then stable (`REPO_TARGET=user@host:/path`). Per channel the packages go first (a package the other channel already has on the server becomes a hard link there), then database, signatures and stamp together, and only then are old packages removed. A phone downloading meanwhile always finds every package its database names. |

## Layout of a channel

| File | Content |
|---|---|
| `*.pkg.tar.zst`, `*.pkg.tar.zst.sig` | the packages of the current state, each with its signature |
| `pocketarch.db.tar.gz`, `.sig` | the database, signed (`repo-add --sign`) |
| `pocketarch.files.tar.gz`, `.sig` | the file lists, signed |
| `pocketarch.db`, `pocketarch.files` (+ `.sig`) | links to the files above, what pacman fetches |
| `pocketarch.stamp`, `pocketarch.stamp.sig` | the signed stamp |
| `plinius.db`, `plinius.stamp`, … | links to the same files, for phones whose `pacman.conf` section has the older name until their update renames it |
| `android.json`, `android/` | the Android image for Waydroid, where the channel has one |

## The stamp

A signature proves who made a database, not that it is the current one, nor which channel it
belongs to. The stamp says both:

```
channel=stable
time=1795020517
db=pocketarch.db.tar.gz
db_sha256=<SHA-256 of the file pocketarch.db links to>
sig_sha256=<SHA-256 of its signature>
android=android.json
android_sha256=<SHA-256 of android.json>
```

The last two lines appear only in a channel with an Android image. `write_stamp` in
`tools/lib.sh` writes it after the database is in place, with a detached signature
(`pocketarch.stamp.sig`): `publish.sh` and `publish-android.sh` for beta, `release.sh` for stable,
`stamp.sh` for both.

On the phone, `plinius-repo-stamp` (in `pocketarch-software`) checks it against the database pacman
has just fetched:

- signed by a key in `plinius-trusted` that is not in `plinius-revoked` (`gpgv`);
- the channel is the one of the `Server` line (`/beta/` in the path or not);
- not older than the newest stamp this phone has seen on that channel
  (`/var/lib/plinius-pkg/repo-stamp-<channel>`, written by root and readable by every account,
  plus a floor of its own per account);
- it names the database, and `db_sha256` (and `sig_sha256`, if the signature is there) matches;
- not older than 30 days, else a warning only: the database itself is the signed one.

A database that does not match is fetched once more after 15 seconds (an upload may be switching
both over) before it counts. The update check in Settings shows any finding as a warning on the
Updates page and as a notification. `plinius-pkg upgrade` checks between `pacman -Sy` and
`pacman -Su`: if the stamp does not match, it puts the sync databases back and installs nothing
(exit 12).

The same goes for a stamp that cannot be had (no answer, an HTTP error, none on the server): a
server that only withholds it could otherwise hand out an old database unnoticed. The package
lists and the stamp are fetched once more after 15 seconds; if the phone has lost its connection
meanwhile, that is an ordinary failed download. If the server answers and still gives no stamp, no
system package is installed, only the Flatpak apps are updated (exit 14), and Settings says so.
Nothing stays blocked: the next update tries again, and the update check announces the updates
again as soon as the stamp is in order.

- `repo.pocketarch.eu` always has a stamp, so a missing one stops the update there on a new phone
  too.
- A server of someone's own ([FORK.md](../FORK.md)) may have none: until the phone has seen its first
  stamp, updates install with a warning on the Updates page.
- When a server lost its stamp for good, a person at a terminal can go on without it, after a
  question: `sudo /usr/lib/plinius-software/plinius-pkg upgrade --without-stamp`. It is refused
  through `pkexec` and does not excuse a stamp that is there but wrong.

So a channel must be published or stamped at least every 30 days (`tools/stamp.sh`, then
`tools/upload-repo.sh`). `tools/repo-fetch.sh` makes the same checks on a PC and in addition checks
every package against name, version and SHA-256 of its database entry.

### ALARM's mirrors

ALARM signs its packages, not its databases, and has no stamp. Over http anyone between the phone
and the mirror (the same Wi-Fi, a hotspot) could hand out an old database and so hold updates back,
and blocking https would be enough to make pacman fall back to http. The phone therefore has only
mirrors with a valid certificate: `de3`, `fl.us` and `ca.us` (`PHONE_MIRRORS` in `tools/lib.sh`,
written by `image/mkimage.sh`). They are all of ALARM's that speak https; if none of them can be
reached, the update fails and changes nothing. On phones with an older list, `pocketarch-https-mirrors`
(run once by the install script of `pocketarch-software`) takes out the three http lines the
images had and leaves every other line, since the mirrorlist is a file the owner may edit.

## Updates on the phone

The rule: the package databases on the phone change only with a complete system update. An app is
installed from the database of the installed state (`pacman -S`, without `-y`); database and
system then match, which is no partial upgrade.

### plinius-pkg

Settings (Apps, Updates) and the app Software call `/usr/lib/plinius-software/plinius-pkg` through
`pkexec` (polkit actions `org.plinius.software.*`). It knows `install`, `remove`, `upgrade`,
`app-version` ([below](#an-apps-earlier-version)), `channel-beta`, `channel-stable`, `aur-enable`,
`aur-disable` and the Flatpak operations; there is no `-Sy` on its own.

- Each operation runs as the system unit `plinius-pkg.service` (`systemd-run`); its output goes to
  `/run/plinius-pkg/log` and on to the caller. If Settings crashes or the session ends, pacman
  finishes its transaction instead of dying in the middle of it. `systemd-inhibit` blocks suspend
  and shutdown meanwhile.
- One operation at a time, and no other account can keep it off: the lock of the start can be opened
  only by root, only root's own `/usr/bin/pacman` counts as a running pacman, and what
  `plinius-restart` reads from other accounts' processes and home directories is limited in kind, size and time.
- pacman runs with `LC_ALL=C` and `--noprogressbar`; Settings derives its progress (step x of y,
  n of N packages) from that output.
- `install` downloads first (`-Sw`), so a missing file leaves the system untouched, then installs.
- `upgrade` runs `pacman -Sy`, checks the stamp, then `pacman -Su`. If pacman refuses only because
  of files no package owns, each brought by a package of `[pocketarch]`, it repeats the upgrade
  with `--overwrite` for exactly those paths and keeps a copy under
  `/var/lib/plinius-pkg/overwritten/`. Then `flatpak update` (if Flathub is on) and the Android
  image of the channel (if `pocketarch-waydroid` is installed); a failure there does not undo the
  system update.
- `channel-beta` and `channel-stable` rewrite only the `Server` lines of the `[pocketarch]`
  section, without syncing anything. The next update brings that channel's versions. Back on
  stable, newer beta versions stay installed until stable catches up (`-Syu` does not downgrade).
  In Settings this is the switch "Beta Updates" under Apps › Settings.
- `aur-enable` adds ALARM's `[aur]` section, which images leave out; `aur-disable` removes it and
  its database.

| Exit | Meaning |
|---|---|
| 0 | done (`upgrade`: system packages changed) |
| 1 | error |
| 3 | `install`: the database is newer than the system (someone ran `-Sy` without `-u`); update first. `app-version`: the latest version is no longer in the cache, the next update brings it |
| 4 | a package file is no longer on the server (the mirrors keep only the newest version); update first |
| 5 | Flathub or FuriHub cannot be turned off, apps from it are installed |
| 6 | `upgrade`: nothing to do |
| 7 | `upgrade`: only Flatpak apps changed |
| 8 | `install`: a package hits a limit of `pocketarch-freigabe` |
| 9 | another package operation is running (a lock without a running pacman, left by a power loss, is removed instead) |
| 10 | `upgrade`: battery below 10 % and no charger |
| 11 | Flathub cannot be turned off while FuriHub needs its runtimes |
| 12 | `upgrade`: the database of `[pocketarch]` does not match the signed stamp; nothing installed |
| 13 | `upgrade`: only the Android image for Waydroid changed |
| 14 | `upgrade`: the server gives no stamp; no system package installed, only the Flatpak apps updated |

When an `upgrade` is held back by the approval, pacman refuses the whole `-Su`. `plinius-pkg` then
puts the sync databases back (else the next `install` would stop with exit 3), updates only the
Flatpak apps and reports "nothing to do" for the system.

### The update check

`plinius-software --updates-json` (the Updates page in Settings) and the user timer
`plinius-software-check.timer` (every 4 hours, 15 minutes after boot; on a metered connection at
most once a week) run `checkupdates` on a copy of the databases, then check the stamp against that
copy. A NetworkManager dispatcher starts the check when the phone gets online and the last check
is more than a day old. The timer notifies once per new set of updates; while the stamp keeps them
from being installed it sends only that warning, and the updates again once the stamp is in order.
While a notification is shown its process watches pacman's database and the end of every
`plinius-pkg` operation (`/run/plinius-pkg-done`), checks again after each and takes the
notification back once no update is left, whether it was installed in Settings, by the assistant or
in a terminal.

`pacman -Su --print` does not evaluate the approval's conflicts, so the check computes them
itself: it reads the limits of the approval that will apply after the update (the higher version
of the installed `pocketarch-freigabe` and the one in the database) and compares the versions
after the update with `vercmp`. Updates held back that way are not offered as updates, and the
phone says nothing about them: no text on the Updates page, no notification, however long the hold
lasts. Keeping the approval up with Arch is the project's work, not the user's
([the project watch](#the-project-watch)).

### After the update

`plinius-restart check` finds what the update needs to take effect, by measuring rather than by
package names:

- processes that still have a replaced file from `/usr` mapped as executable (`/proc/PID/maps`,
  "(deleted)"), scripts whose file is newer than the process, Flatpak apps whose app or runtime is
  no longer the active one;
- running units whose unit file or drop-in changed (SHA-256 before and after);
- files that act only at boot (kernel, modules, firmware, the ramdisk parts, the AppArmor profiles:
  a running program keeps the label it was started with, or none).

Each process is sorted by its cgroup. The highest level is offered: none, restart the apps, restart
the user interface (user units, Phosh last; the apps with it), or restart the phone (system
services, the compositor, the session core). Remote sessions (SSH) do not count.

### An app's earlier version

An app that an update replaced can go back to the version before that update, and forward again:
Settings › Apps › Installed › the app › Details › Version. `pocketarch-app-version`
(`pocketarch-software`) decides what is possible and keeps the books in
`/var/lib/plinius-pkg/app-versions.json`; `plinius-pkg app-version PACKAGE earlier|latest` and
`plinius-pkg flatpak-version APP-ID earlier|latest` make the change (the PIN is asked every time).

- Packages: both versions come from the phone's pacman cache. The row only appears for a package
  with an app shown among the apps, whose previous version (`pacman.log`) is still in the cache.
  Packages that need the newer version, or whose newer version is in the way of the earlier one,
  go back in the same transaction; Settings names them first. There is no choice if one of them is
  limited by `pocketarch-freigabe`, has no earlier version in the cache, or if something would have
  to come from the repositories. pacman only knows the dependencies a package declares.
- Flatpak apps: each update through `plinius-pkg` notes the commit it replaced; the remote still
  has it. The way back needs the internet.
- `upgrade` leaves such an app alone (`pacman -Su --ignore`; Flatpak apps by updating all the
  others by name) and the update check does not list it, until there is something newer than the
  version it was taken back from. If the update cannot be had without the newer version, the
  system goes first. The Updates page lists the apps kept back and those the last update could not
  leave there.
- The cache keeps two versions per package. When an app moves on, the skipped version is deleted
  first, so that the version in use until then stays as the way back.

### Self-test and rollback

- `pocketarch-health`: `plinius-health.timer` runs `plinius-health check --boot` 3 minutes after
  every start. It checks what the system must have: no failed system or user units, the Android
  container running, phoc and Phosh running with phoc on the GPU (`/dev/mali0` mapped), the audio
  HAL's sink in PipeWire, a modem in ModemManager, `wlan0`, a Bluetooth adapter. The result is in
  `/run/plinius-health/result` and under Settings › System › Self-Test; failures come as a
  notification.
- `pocketarch-rollback`: ALARM keeps no archive of old versions, so the way back is the phone's own
  cache. The hook `plinius-rollback.hook` runs `paccache --remove --keep 2` after every
  transaction. `plinius-rollback run` (Settings › System › Self-Test › Take Back Update) installs,
  in one transaction, the previous version of every package the last update changed (the last
  transaction in `pacman.log` with an `upgraded` entry), the previous approval included. All or
  nothing: if one previous version is missing from the cache, nothing changes (exit 3). Packages
  the update installed new stay; packages it removed come back from the cache. A rollback only
  downgrades, so running it twice does not undo it. An app changing between its versions in the
  cache does not count as an update either. Packages installed by hand with `pacman -U` are not in
  the cache.
- A new kernel keeps the previous one as a fallback in the boot menu, and new parts of the
  ramdisk start on trial first ([boot-chain.md](boot-chain.md#new-kernels-and-ramdisks)).

## Image and update

`image/mkimage.sh` makes the first installation only. It installs from the local repo and ALARM's
mirrors at the approved versions, writes `[pocketarch]` (`-r`) into the image's `pacman.conf` and
puts the channel's signed database into the image's sync directory, checked against the key of
`pocketarch-keyring`, so Settings knows our packages from the first start. Without `-r` our packages
on the phone get no updates, not even a new approval. A running system changes only through
pacman; an image is never patched afterwards.
