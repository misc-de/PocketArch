# Security

What protects the phone and its data, how changes to the start system are noticed, how wrong PINs
are slowed down, what the phone lets in from its networks, and how known vulnerabilities are
assessed and shown. Pages of their own cover the encryption ([encryption.md](encryption.md)), the
confinement of apps ([confinement.md](confinement.md)), the sandboxes of the system services
([service-sandboxes.md](service-sandboxes.md)) and signed updates ([packaging.md](packaging.md)).

## What it guards against

| Situation | What protects |
|---|---|
| The phone is lost or stolen, switched off | encryption of the data partition with a password of its own, asked before the system starts ([encryption.md](encryption.md)) |
| The phone is found locked but switched on | the lock screen; a growing wait after wrong PINs or patterns (`pocketarch-pinguard`); biometrics only after the first PIN of a start |
| Someone had the phone in hand for a while | `pocketarch-bootcheck` notices a changed bootloader, kernel, ramdisk or boot menu entry, before the password prompt and again in the system |
| Someone in the same network, or on the internet | SSH and the desktop over VNC answer only on the networks chosen in Settings; no new connections from outside over mobile data; no forwarding between the phone's networks unless switched on |
| Someone between the phone and the package server | every package, database and channel stamp is signed; the phone takes nothing else ([packaging.md](packaging.md#signing)) |
| A program that misbehaves or is taken over | AppArmor labels and consent for SMS and calls ([confinement.md](confinement.md)), systemd sandboxes for services ([service-sandboxes.md](service-sandboxes.md)), kernel settings ([confinement.md](confinement.md#kernel-settings)) |
| Known flaws in installed software or the kernel | the Known Vulnerabilities page, with our own signed assessments; fixes come as package updates |

The bootloader stays unlocked by design: this system could not start otherwise. Whoever has the
phone in hand can therefore start another system. The encryption keeps the data safe, and the boot
chain check notices changes; neither stops someone from changing the start system.

## The parts

| Part | Package | What it does |
|---|---|---|
| Encryption | `pocketarch-crypt`, `pocketarch-crypt-ramdisk` | LUKS2 on the data partition, password prompt in the Halium ramdisk ([encryption.md](encryption.md)) |
| Boot chain check | `pocketarch-bootcheck`, list in `plinius-device` | hashes of the start system against the last accepted state |
| Wait after wrong PINs | `pocketarch-pinguard` | a root daemon that checks the PIN and keeps the count; PAM module for the lock screen, the text consoles, sudo, su, polkit, SSH and VNC |
| Unlock pattern | `pocketarch-pattern` | a pattern instead of the PIN on the lock screen, counted like a PIN |
| Password Store | `pocketarch-login-keyring`, `pocketarch-gnome-keyring` | the login keyring opens with the PIN or a password of its own |
| SSH | `pocketarch-ssh` | allowed networks, keys and algorithms of the SSH server |
| Firewall for mobile data | `pocketarch-base` | no new connections from outside over mobile data |
| Forwarding | `pocketarch-forward` | no routing between the phone's networks unless switched on |
| DNS filter | `pocketarch-dnsfilter` | blocklists and own rules for the phone, its hotspot and USB clients |
| Connections | `pocketarch-netlog` | which app connected where, recorded on the phone |
| Ratings and vulnerabilities | `pocketarch-security` | PIN and password ratings, known vulnerabilities of packages and kernel, post-quantum key exchange first in GnuTLS |
| Settings | `pocketarch-gnome-control-center` | the Security panel and the pages below |

## Boot chain check

At every start `plinius-bootcheck.service` hashes (SHA-256) what starts this installation and
compares it with the reference in `/var/lib/plinius-bootcheck/reference`, the state last accepted.

What it judges comes from `/usr/lib/plinius-bootcheck.d/*.list` of the device package. On the
Plinius:

- the partitions `lk`, `boot`, `vendor_boot`, `init_boot`, `dtbo`, `vbmeta`, `vbmeta_system` and
  `vbmeta_vendor` of the slot that was accepted. The other slot holds Volla OS as delivered; its
  updates raise no alarm, but a start from it does (`boot:slot`, below). A start without the slot in `/proc/bootconfig` uses the slot of the last normal
  start; if none is known, the check stops rather than drop entries silently;
- on a boot menu card, read with `debugfs` without mounting it: the entries that start this system
  (`real.conf`, the trial and fallback entries of `plinius-kernel-install` and `halium-rebuild`,
  and for an installation on the card its own entries), each `.conf` with the files it names
  (`linux`, `initrd`, `dtb`, `logo`). Entries of other systems on the card are left alone. Taking
  the card out is no change: its entries keep their reference.

New entries of the lists are recorded without an alarm, dropped ones leave the reference. A new
entry of this system on a known card raises the alarm: it would start this system with a kernel and
ramdisk of its own.

### When something changed

A change stays reported until it is accepted, in Settings › Security › Boot Chain ("Accept
Changes", with the PIN; `pkexec plinius-bootcheck accept`, polkit `org.plinius.bootcheck.accept`).
Until then:

- the session shows a notification, also on the lock screen; tapping it opens the Boot Chain page;
- phoc draws the start-up logo red, and the backgrounds of the desktop, the app grid and the lock
  screen plain red (`pocketarch-phoc` patch 0058). Accepting brings everything back at once;
- the Security page rates the phone "At Risk".

Packages that write the start system themselves accept only their own paths, with
`plinius-bootcheck accept --written PATH…` (`abm-entry:NAME` for a card entry with its files):
`plinius-kernel-install` for a new kernel, `halium-rebuild` of `pocketarch-crypt` for a new
ramdisk. A path this start already reported as changed is left for the user: the changed content
has run.

### Before the password

On an encrypted phone the check also runs before the password is typed. `plinius-bootcheck` keeps
a copy of its reference in the LUKS2 header (token 31: partitions and card files with their
hashes, plain characters only). While display and touch come up, the ramdisk
(`hook` of `pocketarch-crypt`) hashes what the token names. It reads only partitions by their
label and the card's files (mounted `ro,noload`), nothing else a token could name.

| Result | What the prompt does |
|---|---|
| unchanged | nothing: no all-clear, a swapped ramdisk could show one too |
| changed | a full-screen warning naming the changed parts, "Enter password anyway" or "Switch off"; after 5 minutes without an answer the prompt comes. Prompt and boot logo turn red for this start. |

The prompt leaves its result in `/run/plinius-crypt/prompt-check`. The copy in the header can be
written without the password, so the system checks it after the start:

| Finding | Meaning |
|---|---|
| `boot:slot` | the phone started from the other slot than the reference's, also where none of the partitions named in it changed; on a phone without encryption too |
| `luks:token` | the copy in the LUKS2 header differs from the encrypted reference, or is gone after it was written once |
| `ramdisk:prompt` | this start ran without the prompt's check, after one had run before |

They stay until the user accepts them; a package cannot accept them with `--written`. Settings
names the last two "Check data of the password prompt" and "Password prompt". Until `boot:slot` is
accepted, the reference stays that of its slot, and going back to that slot does not clear the
finding; with it, the partitions of the active slot become the reference. The prompt compares the
slot too and warns before the password ("Active Slot"). The first start of an installation has no
reference yet and takes the slot it runs from.

The check detects, it does not prevent. A check in the ramdisk cannot vouch for that ramdisk
itself, which is why the system compares again after the start, against a reference that lies
encrypted. The check is meant for an encrypted phone.

`tests/release/test_release_bootcheck.py`, `tests/boot/test_boot_crypt_hook.py` and
`tests/desktop/test_desktop_phoc_boot_alert.py` cover it.

## Unlocking

### PIN and password

The account's password is the PIN of the lock screen, also for sudo, polkit and the login. The
greeter takes a PIN of 4 to 12 digits or a password of at least 6 characters;
`/etc/security/pwquality.conf.d/50-plinius-pin.conf` sets `minlen = 6` without a dictionary
check for GNOME Settings, which still refuses palindromes and sequences like 123456. A PIN or
password is never the encryption password: `pam_plinius_crypt.so` in `/etc/pam.d/passwd` refuses a
new PIN that opens the LUKS header, and `plinius-encrypt --change-password` refuses an encryption
password that is the PIN of an account (`login-password-check`, which logs nothing).

`pam_plinius_secstate.so` at the end of the password stack of `passwd` and `chpasswd` rates a new
password once `/etc/shadow` holds it and writes only the rating and the kind (PIN or password) to
`/var/lib/plinius-security/lock/<user>`, neither length nor hash.

### Wait after wrong PINs

The lock screen checks the PIN as the user, so a counter the user can write would protect nothing.
`plinius-pinguard` runs as root (socket-activated, in a sandbox of its own), checks the password
against `/etc/shadow` itself and keeps the count in `/var/lib/plinius-pinguard`:

- after a few free tries, every wrong PIN makes the next try wait longer, up to an hour. While a
  wait runs, nothing is checked at all, so trying cannot go on unseen. Trying out a six-digit PIN
  at the phone would take far longer than a phone lasts;
- every wrong try costs at least 2 seconds, also with the wait switched off;
- a wrong pattern counts on the same counter as a wrong PIN;
- the count is written before the answer goes out;
- waits run on the time since boot (`CLOCK_BOOTTIME`), not on the clock: setting the clock
  forward does not end them, and after a restart a running wait begins again in full;
- logins over a network (SSH with password, VNC) and tries from another local account (`su`, a
  polkit dialog in another user's session) have counters of their own that always count, also
  with the wait switched off, and never lock the phone's own lock screen;
- only root and the user may ask for a user (`SO_PEERCRED`).

The module stands in `/etc/pam.d/phosh` (`pocketarch-phosh`), `/etc/pam.d/polkit-1` (this
package), and through the install script in `/etc/pam.d/sudo`, `/etc/pam.d/login`, `/etc/pam.d/su`
and `/etc/pam.d/su-l`. `login` is the prompt of the text consoles, which a keyboard at the locked
phone reaches with Ctrl+Alt+F2 to F6: wrong PINs there count with those of the lock screen. In `su`
and `su-l` it comes with `pam_wheel.so use_uid`: only members of `wheel` may use `su` at all. Phosh
shows the module's messages ("Next try in …").

The wait is on from the start: a fresh install writes `/etc/plinius-pinguard/enabled`, an update
never changes it. The switch is "Wait After Wrong PINs" in Settings › Lock & Unlock
(`pkexec plinius-pinguard-set on|off`): switching on needs nothing and starts from a clean count,
switching off needs an administrator's PIN (`org.plinius.pinguard.disable`, `auth_admin_keep`), as
it applies to every account.

### A keyboard at the locked phone

A USB or paired Bluetooth keyboard works on the lock screen, so that a PIN can be typed when the
touchscreen is broken. Beyond that Phosh takes only the phone's own keys there: power, volume,
brightness and media keys, with any modifier. It drops every other shortcut while locked,
those of `gnome-settings-daemon` and custom commands included, and shows no "Run command" dialog
(Alt+F2); an open one goes away when the phone locks (`pocketarch-phosh` 0181). phoc's own shortcuts
stay: those for windows (closing one, moving to another) and Ctrl+Alt+F2 to F6 to a text console,
which asks for the PIN and is the way in when Phosh does not start.

What else depends on the lock (the voice assistant, the desktop's menus, the contact card, USB,
satellite, app permissions) asks logind for the `LockedHint` of the session in front, which Phosh
sets with its lock screen. `org.gnome.ScreenSaver.GetActive` does not say it: in Phosh it is only
whether the display is off, false on a lit lock screen.

### Power off at the locked phone

Power Off and Restart work without a PIN; holding the keys would do the same. The dialog says only
that apps are busy or have unsaved work, not which ones or why, also when the phone locks while it
is open, and no other question of the session (such as Log Out) can be confirmed in it while locked
(`pocketarch-phosh` 0185). A busy app does not keep a locked phone on. Installing software does:
its block inhibitor makes logind refuse to power off or restart until it is done, locked or not.
Holding the keys until the hardware switches off cannot be prevented.

### Pattern

`pocketarch-pattern`: a pattern of at least 6 points on a grid of 3×3 to 6×6. With a pattern set,
the lock screen takes the pattern or the fingerprint, not the PIN; the PIN stays the password for
sudo, polkit and the login, which know no pattern. The file `~/.config/plinius/unlock-pattern`
holds the grid size and a yescrypt hash of the pattern (0600, owned by the user, else refused).
Phosh hands the pattern to PAM with a marker no keyboard types (`\x01plinius-pattern:`), so a PIN
can never pass for a pattern.

### Biometrics

Fingerprint and face unlock only the lock screen, never sudo, polkit or the encryption. Both stay
off after a start until the session was unlocked once without them (PIN or pattern; `biomd` patch
0010, `plinius-faced`). Face unlock is off until the user switches it on; adding a face needs the
user's own PIN.

## Password Store

greetd logs the user in without a password, so gnome-keyring gets none at login. The login
keyring opens in one of two ways, chosen at the first start and changed in Settings › Lock &
Unlock › Password Store:

- **with the PIN** (default): the first right PIN on the lock screen opens it (`pam_exec` of
  `lock-screen-hook` after `pam_plinius_pinguard`, `optional`, never deciding the unlock). A new
  PIN is handed on to the keyring by `pam_gnome_keyring` in `/etc/pam.d/passwd`;
- **with a password of its own** (6 to 128 characters): gnome-keyring asks for it when an app first
  needs the keyring. A forgotten one cannot be reset; the apps' accounts are then set up anew.

The password is stored nowhere on the phone. `pocketarch-gnome-keyring` derives the keyring file's
key with scrypt (patch 0003, 128 MiB per attempt) instead of a few thousand rounds of SHA-256, and
holds every unlock prompt back until the lock screen was unlocked once (patch 0002), so no keyring
prompt comes up over the lock screen.

## Accounts and administration

- Members of `wheel` use sudo (`/etc/sudoers.d/wheel`, 0440) and polkit's administrator actions;
  both count wrong PINs with `plinius-pinguard`.
- `plinius-drop-setuid` (`pocketarch-base`, pacman hook) takes the setuid bit from programs Arch
  installs with it that nothing on the phone uses: `ksu`, `mount.cifs`, `lxc-user-nic`, `chfn`,
  `chsh`, `suexec`, `libgtop_server2`.
- Kernel settings (`kernel.yama.ptrace_scope = 2`, `kernel.dmesg_restrict`, BPF and others):
  [confinement.md](confinement.md#kernel-settings).

## SSH

`pocketarch-ssh`, switched on and off in Settings › Remote Access › Secure Shell:

| Setting | Default | Choices |
|---|---|---|
| Networks | the USB network to a computer | local networks (Wi-Fi, hotspot, Ethernet, from local addresses only), all networks |
| Login | key only | the PIN besides a key, counted by `plinius-pinguard` as a network login |

The networks are enforced twice: a firewall chain `plinius-ssh` per interface (iptables-legacy;
mobile data has a private address too, so only interfaces tell it apart) and sshd's `Match`
blocks per address (`40-plinius-ssh.conf`), so neither alone opens anything. Allowing a network or
the PIN needs an administrator's PIN, taking it back nothing (`org.plinius.ssh.policy`). The
journal names the key of every login (`LogLevel VERBOSE`). The local sshd socket of
`systemd-ssh-generator` is masked.

Algorithms (`20-plinius-crypto.conf`, read first and replaced by every update, so no later file
can weaken it):

| What | Algorithms |
|---|---|
| Host keys | `ssh-ed25519`, `ssh-mldsa44-ed25519` |
| Login keys | `ssh-ed25519`, `sk-ssh-ed25519@openssh.com` (FIDO stick), `ssh-mldsa44-ed25519` |
| Key exchange | `mlkem768x25519-sha256`, `sntrup761x25519-sha512` (and its `@openssh.com` name); none without a post-quantum part |

Host keys are made on the phone, and `plinius-ssh-userkey` makes every user an Ed25519 key at the
first login. An image carries root's SSH key only when it was built with `mkimage.sh -k`, and the
PIN only with `-P`; without `-P` the password stays locked.

## Network

### Mobile data

`plinius-mobile-firewall` (a NetworkManager dispatcher script, also in `pre-up.d`, so the rules
are in place before traffic flows) keeps a chain `plinius-mobile` first in `INPUT`, for IPv4 and
IPv6: on the interface of each mobile data connection only answers to the phone's own connections
and ICMP come in. It covers whatever listens on all addresses, now or later.

### Forwarding between networks

`pocketarch-forward`, off by default: `FORWARD` drops what nothing allowed. The hotspot, the USB
network and Android let their own traffic through with rules of their own. In addition the chain
`plinius-forward` in the mangle table drops what crosses from the hotspot or the USB network into a
VPN tunnel, between the hotspot and the USB network, and new connections from either into Android.
The switch is "Forward Between Networks" in Settings › Security; switching it on needs an
administrator's PIN.

### nf_tables

The phone's own rules are in `iptables-legacy`: the mobile data chain, SSH, forwarding, the
desktop over VNC, the DNS filter, the hotspot (NetworkManager's `firewall-backend=iptables`) and
Android (Waydroid without its nftables switch). The kernels also build nf_tables, for programs
that bring an nftables firewall of their own, such as the kill switch of a VPN app. Both work side
by side: a packet gets through only where both let it.

Only root reaches nf_tables. Its messages need `CAP_NET_ADMIN` in the initial user namespace
(kernel patch 0002), so a program cannot build rulesets from an unprivileged user namespace of
its own, the way most local privilege escalations through netfilter went. The vendor modules
were built against a kernel without nf_tables: its generation cursor lives in nf_tables' own data
per network namespace instead of `struct net` (patch 0001), which keeps every CRC and offset they
use.

### Desktop over VNC

`pocketarch-desktop` with `pocketarch-wayvnc`, off until switched on in Settings › Remote Access,
and off again after a restart. The login is the PIN, counted as a network login by
`plinius-pinguard` (wayvnc's PAM file of this package); encryption and login cannot be switched
off. It answers on the USB network by default, on local networks if allowed, never on mobile data
or the internet, enforced by a firewall chain `plinius-desktop`. The port only listens once that
chain is in place.

### DNS filter

`pocketarch-dnsfilter`, on from the start, in Settings › Network & VPN › DNS Filter. A small DNS
server on the phone answers for the phone itself, for hotspot and USB clients (their port 53 is
redirected to it, also with a fixed DNS server) and for apps with a fixed DNS server. Names are
checked against the user's own rules per app, then for all apps, then against the subscribed
blocklists; CNAMEs in answers are checked too. "Allowed only" turns the own rules into an
allowlist. Allowed names go to the network's servers or to servers the user set (plain, DNS over
TLS, DNS over HTTPS). Optionally DNS over TLS/QUIC of apps and clients is refused, so they fall
back to DNS the filter sees. Its settings, statistics and query log on `org.plinius.DnsFilter`
are open only to root and to an administrator in the active session. More: [dns-filter.md](dns-filter.md).

### Connections

`pocketarch-netlog` records which app connected where: BPF programs on the cgroup tree tell the app
by its cgroup, the host name comes from the DNS answer. Internet and local network are kept apart,
localhost is never recorded, everything stays on the phone for a week. The service never blocks
anything. Settings › Security › Connections shows it.

## Known vulnerabilities

`plinius-cve-update` (`pocketarch-security`) runs four times a day (on a metered connection it
downloads at most once a day), at the first connection after a start, and after every package
transaction without a download. Its result, `/var/lib/plinius-cve/cve.json`, is shown in Settings
› Security › Known Vulnerabilities.

### Packages

The issue list of the Arch Linux security tracker, which the phone fetches from the project server's
hourly copy (`repo.pocketarch.eu/security/arch/issues.json`), is compared with the installed versions
(`PROVIDES` counts: `pocketarch-phosh` is phosh). Our own assessments say per issue whether and
how it affects the phone:

| Status | Shown |
|---|---|
| `affected` | yes, "Affects this system" |
| `mitigated` | yes, with the reason |
| `not_affected`, `fixed` | no |
| no assessment | yes, "Not assessed" |

Each entry has a note, a date and links to the CVE record and the tracker. `extra` entries add
issues the tracker cannot know, of the kernel or the phone maker's firmware.

The tracker's list and the kernel list are not signed: the project server makes them, and it has no
key. The phone therefore lets them add issues and correct them, but not take one away it already
knows. It limits their size, checks every field, refuses a list that is far too short, and keeps
what the last good list had when a new one leaves it out, calls it "Not affected" or names a lower
fixed version. An issue listed as not fixed stays listed, even if a new list calls the installed
version fixed, until the package changes; a kernel issue stays until the kernel does. Only a signed
assessment ends it earlier. The price is an entry that lingers now and then after the tracker
withdrew it. The first list a phone gets is taken as it is.

The assessments live in `pkgbuilds/pocketarch-security/assessments.json`.
`tools/publish-assessments.sh` stamps the file with its publication time, signs it with the
repository key and uploads it to the project server; phones fetch it with the tracker list. The
phone uses it only if `gpgv` confirms the signature with a key of `pocketarch-keyring`
(`plinius-trusted`, not in `plinius-revoked`), refuses a list older than the one it keeps, and
checks the kept copy again whenever it reads it. The copy in the package is the fallback; per
issue the later date wins. A new assessment therefore reaches every phone within hours, without a
package update.

### Kernel

The kernel is no pacman package of Arch, so the tracker does not know it. `plinius-kernel` merges
UT's Halium kernel with Google's `android14-6.1` and linux-6.1.y; fixes arrive as kernel package
updates ([boot-chain.md](boot-chain.md#new-kernels-and-ramdisks)).

Its vulnerabilities come from the Linux kernel CNA (`vulns.git`: affected and fixed versions per
branch, CVSS where the CNA gives one, the files a fix touches):

1. `tools/kernel-files.py` lists the source files the kernel's configuration builds (Kbuild
   makefiles with the config).
2. `tools/publish-kernel-cves.sh package` runs after every build of `plinius-kernel` (every
   `pkgrel` is a release of its own) and uploads that list for the new release, with the commit
   ids of the tree and the upstream ids its backports name, and
   `pkgbuilds/plinius-kernel/not-taken.txt`, merged commits whose changes the kernel did not take.
3. On the project server `tools/kernel-cves/plinius-kernel-cves` builds a list per kernel release
   four times a day: a CVE counts when the version is in an affected range and one of its files is
   built. A fix already in the tree takes it out; a fix in `not-taken.txt` keeps it in.
4. The phone fetches the list of its running release over HTTPS.

The list can only add issues. Only a signed assessment hides one: `fixed`, `not_affected`, or a
`fixed_release` that names the first own kernel release carrying a backport (`6.1.194-plinius2`);
every other kernel still shows the issue. The phone lists issues from a CVSS score of 7, among those
of the packages: under "Affect This System", or "Not Assessed" without an assessment. Lower ones and
those fixed only in newer branches are not shown, unless an assessment names the latter.

The page also shows the running kernel (with "own build" for one of ours) and the security patch
level of the phone maker's firmware and drivers, which only Volla's firmware updates change.

### On the project's side

The project does not wait for a phone to show an issue: once a day the project server matches the
tracker and the kernel list with the same code against the packages of the beta channel and lists
what to do: fixes the approval holds back, fixes missing in our packages, issues and kernel CVEs
without an assessment ([packaging.md](packaging.md#the-project-watch)).

## Updates and images

Packages, databases and the channel stamps are signed with one Ed25519 key; the phone takes only
what that key signed, refuses a stamp older than one it has seen, and checks the database against
the stamp before it installs anything; without a stamp it installs nothing
([packaging.md](packaging.md#the-stamp)). Arch Linux ARM's own databases carry no signature: they come
only over https ([packaging.md](packaging.md#alarms-mirrors)). The index that names the newest image
is signed with the same key, and PocketArch Installer checks it
([image.md](image.md#toolsdownloadssh)). After an update
a self-test runs, and the last update can be taken back
([packaging.md](packaging.md#self-test-and-rollback)).

An image carries nothing that has to be unique per phone: the pacman keyring is made on the first
start (`plinius-pacman-init.service`), `/etc/machine-id` comes empty and systemd fills it, SSH host
keys and user keys are made on the phone. The image file is readable only by whoever built it
(0600).

## In Settings

The Security panel (`cc-plinius-security.c`) rates the phone from its checks; the worst check
gives the overall rating, "Protected", "Needs Attention" or "At Risk":

| Check | Rated from |
|---|---|
| Screen Lock | the rating of PIN, password or pattern; at most "Needs Attention" while wrong PINs make nobody wait. Leads to Lock & Unlock. |
| Encryption | state, and the strength of the encryption password with a dictionary check: its header can be attacked away from the phone, without any wait ([encryption.md](encryption.md)) |
| Boot Chain | the result of `plinius-bootcheck`; after a change, the Boot Chain page with the changed parts, what to do and "Accept Changes" |
| Bootloader | information only, not rated: unlocked by design |
| Software Sources | red if `/etc/pacman.conf` accepts unsigned packages (`SigLevel` with `Never` or `Optional`) |
| Access Control | which mandatory access control runs; the Access Control page lists each AppArmor profile with its mode and switches all of them on or off ([confinement.md](confinement.md#all-profiles-off)) |

Below them: Connections, Known Vulnerabilities and the switch Forward Between Networks.

Elsewhere in Settings:

| Where | What |
|---|---|
| Lock & Unlock | PIN, pattern, fingerprint, face, Password Store, Wait After Wrong PINs |
| Remote Access | Secure Shell, Desktop over VNC, File Sharing, each with its networks |
| Network & VPN › DNS Filter | lists, own rules per app, servers, statistics, query log |
| USB | the first switch turns USB data off: only charging, and no new device is taken |
| Privacy | per app: cameras, FIDO keys, network, microphone, SMS and calls (`pocketarch-appaccess`) |
