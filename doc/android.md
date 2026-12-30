# Android apps

Android 16 runs in a Waydroid container next to the phone's Linux. Its apps open in windows of
their own in Phosh, start from the app grid and use the GPU, the cameras, the sensors, GPS,
vibration, the battery and NFC through the same bridges as Linux. Android is optional: nothing of
it is on the phone until someone installs it and sets it up in Settings. What works and what does
not is in [TECHNICAL.md](../TECHNICAL.md#partly-working); the bridges are in
[hardware.md](hardware.md#android-apps).

## The parts

| Part | Package | What it does |
|---|---|---|
| Waydroid | `pocketarch-waydroid` | Waydroid 1.6.3 with 15 patches, the container service, the helpers below (`/usr/lib/waydroid-plinius/`) |
| Set-up of the container | `waydroid-plinius-setup` (`ExecStartPre` of `waydroid-container.service`) | binder protocol, VINTF entries of the bridges, graphics, cameras, display, devices, containment |
| Android follows the phone | `waydroid-plinius-screen.service` | lock, status bar, time zone, language, keyboard and more (below) |
| The image | `plinius-android-image` | download, check and installation of Android's image from the update channel |
| Settings' Android page | `cc-android-panel.c` in `pocketarch-gnome-control-center` | set up, stop, start with the phone, update, reset, remove, storage, app stores, Google's services |
| An Android app's page in Settings | `cc-plinius-appaccess.c` with `waydroid-plinius-app` | Android's permissions of the app, removing it |
| Battery and NFC for Android | `health-hal-bridge`, `nfc-hal-bridge` | dependencies of `pocketarch-waydroid`; they serve only Android |
| Sensors, GPS, vibration for Android | `sensor-proxy-bridge`, `gnss-nmea-bridge`, `vibrator-ff-bridge` | the Linux bridges, which serve Android as well |
| The Android image | LineageOS 23.2 (Android 16) for Waydroid on arm64, built by the project | published next to the packages (`android.json`, `android/`) |

`pocketarch-waydroid` is a recommended app that is not preinstalled: Software lists it under
Recommended (`pocketarch-apps/recommended.list`, below "# Not preinstalled"). Without the package
Android costs nothing: the battery and NFC bridges come only with it, and the Android side of the
other bridges waits for `/dev/anbox-binder` through inotify.

## Setting up

The Android page sits in the Apps section of Settings. It shows only while `pocketarch-waydroid`
is installed (its polkit file) and comes and goes without a restart of Settings.

Before Android is set up, the page shows what the update channel has
(`plinius-android-image available --json`): Android and LineageOS version, security update, the
size of the download and on the phone. "Set Up Android" runs
`pkexec waydroid-plinius-manage setup` (an administrator's PIN):

1. `plinius-android-image install` downloads `system.img` and `vendor.img` of the channel, checks
   them (below) and puts them into `/etc/waydroid-extra/images`;
2. `waydroid init` takes them from there;
3. `waydroid-container.service` starts;
4. the app stores marked as default go into Android (`waydroid-plinius-stores defaults`).

The page lists the steps, done and to come; a bar shows the current step, rate and time left only
while the image downloads.

Once set up, the page shows whether Android runs (`id.waydro.Container`, `GetSession`, every few
seconds while it shows) with "Stop", the image's versions, whether the channel has a newer one,
the storage Android takes (`pkexec waydroid-plinius-usage`, no PIN: Android's files belong to its
own user IDs), and "Reset Android" and "Remove Android", each on a page that asks first:

| Action | What goes | What stays |
|---|---|---|
| Reset | the user's Android: apps, accounts, settings (`~/.local/share/waydroid`, the apps' launchers) | `~/Android`, unless "Also Delete Android's Files" is on; the image |
| Remove | the same, and the image and Waydroid's set-up of the phone; the container service stops | other users' Android data, for a new set-up |

Both need an administrator's PIN. Deleting in a home goes through directory descriptors opened
without following symbolic links, so a link in the home leads it nowhere else.

## The image

The image is LineageOS 23.2 for Waydroid on arm64, Android 16, built by the project. A channel can
have two builds of it:

| Build (LineageOS' product) | For | In `android.json` |
|---|---|---|
| with 32-bit programs too (`waydroid_arm64`) | CPUs that run them (Plinius) | at the top |
| with 64-bit programs alone (`waydroid_arm64_only`) | CPUs without AArch32 (Edge 50 Ultra), where Android's 32-bit self-test would fail and shut the other build down | entry `arm64_only` |

`plinius-android-image` asks the kernel whether the CPU runs 32-bit programs, as `waydroid init`
does, and takes the build for it. A channel without that build has no image for the phone, and the
Android page says so.

The changes to LineageOS are the same in both, made for a phone where Android runs in windows
under Phosh:

| Part | Change |
|---|---|
| hwcomposer | without `android_wlegl` (phoc offers it only on the Edge 50 Ultra, [graphics.md](graphics.md#phoc-and-the-display)) the frame goes as shared memory with EGL readback; it works with every buffer the GPU can sample, compressed ones included |
| WayDroidService | "full UI" wakes Android and has SurfaceFlinger compose the screen, so Waydroid's window comes also when Android sleeps |
| Audio | every stream starts at its maximum; Phosh's volume applies on top. A volume chosen in Android stays |
| Display | brightness starts at 100 % (Phosh sets the backlight); a brightness chosen in Android stays |
| Power | no charging sound, vibration or animation: the phone around Android charges |
| Input | no notifications about the keyboard layout, which follows the phone's |
| SystemUI | no clock, date and system icons in the shade header (Phosh's top bar shows them) |
| Launcher3 | the home screen starts empty; the hotseat holds Settings, Contacts, Music, Gallery and Camera |
| Updater | the page shows which Android runs (LineageOS and Android version, security update, build dates of system and vendor) and that updates come with the phone; it asks no server and downloads nothing |

The image's build is not part of this repository. `tools/publish-android.sh IMAGES` publishes a
build to beta ([packaging.md](packaging.md#channels)).

### Updates

The image comes with the system updates, never from Android itself: Android's root would then choose
what the phone mounts.

- `tools/publish-android.sh` writes `android/system-VERSION.img.zst`, `android/vendor-VERSION.img.zst`
  (for the 64-bit build `system-arm64_only-VERSION.img.zst` and so on) and `android.json` (per
  build the version, Android version, security update, build time, and per image the size
  and SHA-256 of the file and of the unpacked image), then signs beta's stamp anew, which names
  `android.json` by its SHA-256 ([packaging.md](packaging.md#the-stamp)). `tools/release.sh` takes
  the image to stable with the packages.
- On the phone `plinius-repo-stamp android` checks the stamp (signature, channel, no step back) and
  `android.json` against it. `plinius-android-image` checks each download and each unpacked image
  against `android.json`. A stamp older than 30 days blocks the image (exit 1, `stale_stamp`): a
  server that keeps handing out an old genuine stamp would hold the phone on an old image.
- `plinius-software --updates-json` lists a new image on the Updates page. `plinius-pkg upgrade`
  installs it after the packages (`::plinius:: android`; exit 13 when only the image changed); a
  failure there does not undo the system update.
- Which image Waydroid has is known by the SHA-256 of its images
  (`/var/lib/waydroid/plinius-android.json`). A new image replaces the old one by rename; a running
  Android keeps the old one until it stops.
- The first start with a new image takes longer: Android prepares its apps anew.
  `plinius-android-image` leaves a note (`/var/lib/waydroid/plinius-first-start`), Phosh's splash
  says so and waits up to 300 s, and `waydroid-plinius-screen` removes the note once the image has
  booted.

## Starting, sleeping and stopping

`waydroid-container.service` runs from boot (enabled by the install script), but only on a phone
where Android is set up (`ConditionPathExists=/var/lib/waydroid/waydroid.cfg`). Android itself
starts with the first Android app, or with the session where the user chose that.

- **Start.** Every launcher has `StartupNotify`, so Phosh shows the app's icon with a spinner until
  its window comes. While Android boots, the splash says "Starting the Android environment…"
  (`X-Plinius-StartsAndroid`); the launcher allows 90 s (`X-Plinius-StartupTimeout`).
- **Start with the phone.** "Start Automatically" on the Android page, off by default and per user,
  enables the user unit `pocketarch-android-autostart.service`: it waits for the container service,
  which comes up after Phosh, and starts Android's session. Apps then open without Android's boot,
  for the memory Android takes all the time. The switch counts from the next start of the session;
  after "Stop" Android stays off until the next Android app or session.
- **Lock.** `waydroid-plinius-screen` follows logind's `LockedHint` of the active session. Locked,
  Android goes to sleep (`KEYCODE_SLEEP`), its NFC stops polling, and Waydroid freezes the
  container once Android asks to suspend. Unlocked, the container is thawed and Android wakes
  (`KEYCODE_WAKEUP`). An Android that boots while the phone is locked goes to sleep once it has
  booted.
- **Freeze.** When Android asks to suspend, Waydroid freezes the container after two seconds
  (patch 0012), so that SurfaceFlinger finishes its last frame; frozen in the middle of it, the GPU
  driver reset the whole GPU. An unfreeze in those two seconds cancels the freeze.
- **Stop.** "Stop" on the Android page or the launcher's "Stop Waydroid" ends Android and its apps
  until the next Android app.
- **Closing a window.** Swiping an Android app's card away ends the app, music included
  (`waydroid-plinius-stop-app --closed`, `am stop-app`); its alarms and jobs stay, so an alarm clock
  still rings. "Back" and the lock screen end nothing. Waydroid's own window is Android as a whole:
  closing it leaves Android running, with what plays in it.
- **One app.** GNOME Usage and Phosh's overview (hold a card halfway away for a second) stop an
  Android app with `am force-stop` through `pkexec waydroid-plinius-stop-app` (no PIN for the
  active session). GNOME Usage counts the processes of the container and below it as Waydroid,
  and Android's cached processes too.

## Windows and the app grid

- `waydroid-plinius-setup` sets `persist.waydroid.multi_windows=true`: each Android app is a
  window of its own. `display_settings.xml` in the vendor overlay makes it a full-screen window,
  without the caption bar Android draws in free-form mode.
- The display is the phone's screen between Phosh's top bar and home bar, in logical pixels:
  476 × 1012 (1059 − 32 − 15). A size set in `waydroid.cfg` stays.
- Waydroid writes a launcher `waydroid.PACKAGE.desktop` for each Android app into
  `~/.local/share/applications`; the window carries the same app id. Software lists these apps
  with the source "Android".
- Waydroid's own launcher opens Android's full UI. Its actions "Stop Waydroid" and "Initialize
  Waydroid" come in the eight languages of the phone (patch 0013).

## What Android plays

An Android app's media session is a player of the phone: `org.mpris.MediaPlayer2.android` with
title, artist, album, the app's name and pause, play, next and previous. The lock screen, a
headset's or a car's keys, calls and the voice assistant use it like any other player. Of several
sessions it is the one that plays, or else the one Android gives the keys to; it goes when the app
ends.

`waydroid-plinius-mpris` (a user service, started with Android's first sound) reads it from
`pkexec waydroid-plinius-media-key watch` (no PIN for the active session, only the caller's own
Android): one shell in the container that prints Android's media sessions every two seconds and
takes the four keys. A frozen container freezes it too; a key then thaws Android first. A title
changed in Android shows after two seconds at most. Android's list has no cover, no length and no
way to seek. It joins title, artist and album with commas, so a title with a comma of its own is
cut there.

## Hardware

| Part | How Android gets it |
|---|---|
| GPU | the vendor's AIDL graphics allocator through the phone's binder (`/dev/host_binder`, patch 0004), the vendor's mapper and EGL (Mali, Adreno) from `/vendor_extra` |
| Cameras | the vendor's AIDL camera provider through the same binder, declared in VINTF (`plinius-camera.xml`); Halium's `libcamera_metadata` where Halium's Android is newer than the image's. The provider takes a callback per client: Linux keeps its cameras, a camera is used by one side at a time |
| Sensors, GPS, vibration, battery, NFC | the HAL bridges on `/dev/anbox-binder` ([hardware.md](hardware.md#android-apps)) |
| Sound | PipeWire through a PulseAudio server of Android's own (`pocketarch-android-pulse`, a user service started by its socket), which loads no modules for its clients; the session's `pipewire-pulse` is not in the container |
| Microphone | as sound; `plinius-appaccess` knows the clients of that server as Android's and leaves the microphone to Android, which asks per app. The server cannot tell Android's apps apart, so its socket is in a directory only Android's audio HAL enters. What the phone's own apps play it does not give to Android |
| Video | decoded on the CPU by the image's FFmpeg decoders where the vendor's Codec2 store is a HIDL one (Plinius, Edge 50 Ultra): the container does not reach it |
| Network | Waydroid's bridge `waydroid0` (below) |

Before each start, `waydroid-plinius-setup`:

- writes `/etc/gbinder.d/60-waydroid-anbox.conf`, the binder protocol of the image's Android
  version, as Waydroid picks it; the bridges read it as they start and restart when it changes;
- puts a VINTF entry into the vendor overlay for each bridge that runs, and only for those:
  Android waits forever at boot for a declared service that never registers;
- hides what Waydroid's vendor image declares and starts for a HAL a bridge serves (whiteouts);
  two declarations of one instance leave Android without a device manifest;
- sets the EGL properties of the vendor (`ro.vendor.arm.*`), places the mapper and the libraries
  the vendor's libraries need from Halium's VNDK APEX, and sends only the mapper to the host
  (`hosthals.xml`). A vendor with a HIDL mapper 4.0 next to its AIDL allocator (Qualcomm) gets
  that mapper into Android's `/vendor`, and the image's manifest loses its HIDL allocator, which
  nobody would serve;
- puts a codec list of its own into the overlay (`media_codecs_pocketarch.xml`, named by
  `ro.media.xml_variant.codecs`) where the vendor's list would hide the image's decoders without
  having any Android reaches;
- gives Android's display the size between Phosh's bars, from the panel's mode and its scale in
  `phoc.ini`;
- gives `/dev/ashmem` and the system DMA heaps the modes of Android's `ueventd.rc`; it only adds
  permissions, never takes them. Waydroid's own `chmod 777` on every media, graphics and DMA heap
  node is off on Halium (patch 0001).

Location: `gnss-nmea-bridge` gives Android positions only while location is on for the phone's
user (Phosh's quick setting). While the receiver runs for Android, `AndroidInUse` of
`org.plinius.Gnss` is true and Phosh shows the location icon.

NFC: the controller has one user at a time. Android may open it only while NFC is off for Linux;
switched on there, Linux takes it back. Waydroid's own stopping of the host's `nfcd` is off on
Halium (patch 0002).

Not there: Bluetooth devices in Android apps (their sound plays through PipeWire, also on Bluetooth
headphones). Photos and videos in Android apps are not tested yet. Where the vendor has no 32-bit
EGL driver, the zygotes preload no graphics.

## Android follows the phone

Once Android has booted, `waydroid-plinius-screen` sets what differs, and again when the phone's
setting changes:

| Setting | Value in Android |
|---|---|
| status bar | no clock, battery or radio icons (Phosh's top bar has them); notifications stay |
| time zone | the phone's, as a manual zone (Android in Waydroid stays at GMT otherwise) |
| set up | marked as done; LineageOS' setup wizard is hidden in the overlay, its question about usage statistics answered with no |
| display size | once, on the first start: 432 dpi (9/10 of the phone's 480, the third of Android's five steps); a size chosen in Android stays |
| Bluetooth | off: the controller is Linux's, and the simulated one of the image crashes on the Edge 50 Ultra |
| time server | the phone's bridge address; Android's clock is the phone's anyway |
| connection check | the phone's NetworkManager check server where it answers HTTP 204, else none |
| keyboard | the layout of Phosh's first input source |
| clock | 12 or 24 hours, as Phosh |
| style | dark or light, as Phosh |
| language | the user's (AccountsService), else the system's; taken as Android starts |

Also off: LineageOS' Trust (`plinius-no-trust.xml`), which judges the container rather than the
phone, and Android's notices about the phone's USB (`persist.charging.notify`,
`persist.adb.notify`).

## Storage

`~/Android` is a symbolic link to Android's internal storage (DCIM, Download, Pictures, …), which
stays in the user's Waydroid data (`~/.local/share/waydroid/data/media/0`, patch 0008). The files
keep Android's owners (`media_rw`, MediaProvider); the user gets read and write access through an
ACL, set before each start and again once Android has booted (vold resets the directory).
`~/Android/Android`, the apps' own data, is excluded and hidden with `.hidden`.

Nothing is linked with the user's folders, and nothing of Linux is scanned into Android's media.
`waydroid-plinius-setup --android-dir` opens every directory below the home without following a
link and sets the ACL through the descriptor.

## Network

Android's network is Waydroid's bridge `waydroid0`, set up with iptables like the phone's other
rules (patch 0006, which has the same rules for nftables; the package leaves Waydroid's nftables
switch off, as forwarding's policy is in iptables-legacy,
[security.md](security.md#forwarding-between-networks)):

- into the container only packets of connections it made itself;
- from the container to the phone only DNS and DHCP, none of the phone's services;
- no adb into the container from the phone's programs.

Mobile data use per app (`plinius-datausage`) counts what `waydroid0` carried as "android" while
mobile data is the primary connection. New
connections from the hotspot or the USB network into Android are dropped
([security.md](security.md#forwarding-between-networks)).

## App stores

Stores are per user and switched on the Android page (`waydroid-plinius-stores`, as the user, no
PIN). Each APK is fixed by SHA-256 and size in `/usr/share/waydroid-plinius/stores.json` and comes
only over https; once installed, a store updates itself. Removing a store keeps the apps it
installed. Android starts for this if it does not run.

| Store | Default | Source |
|---|---|---|
| F-Droid | on | f-droid.org |
| Aurora Store (apps from Google Play without a Google account) | on | f-droid.org |
| Droid-ify | off | f-droid.org |
| Obtainium | off | f-droid.org |
| Accrescent | off | GitHub releases |

With F-Droid in Android, the page offers the IzzyOnDroid catalog; F-Droid asks the user itself
before it adds it (`waydroid-plinius-stores repo izzy`).

## Google's services

Android comes without Google's services. One variant applies to the whole phone
(`waydroid-plinius-google`; changing it needs an administrator's PIN):

| Variant | What goes into Android's system |
|---|---|
| None (default) | nothing |
| microG | GmsCore and its Companion from microG's own repository, with their privileged permissions (`privapp-permissions-microg.xml`, `sysconfig-microg.xml`) |
| Google | GmsCore, Google Services Framework, Play Store, calendar and contacts sync and their permission files: listed members of the MindTheGapps zip for Android 16, read by HTTP range |

The apps go into Waydroid's overlay (`/var/lib/waydroid/overlay/system`) as privileged system apps,
with no second image. Every file is fixed by SHA-256 and size in `google.json`. Android enforces its
list of privileged permissions (`ro.control_privapp_permissions=enforce`), so the permission files
go in before the apps and out after them.

A change asks first on a page of its own (what is downloaded, whose data goes), then downloads,
stops Android, takes the old variant out and puts the new one in. Between microG and Google the
data of their apps goes in every user's Android, accounts included, and so do updates of the old
variant's apps that Android installed itself. Android then starts; if it does not come up, the
services are taken out again. With Google, the page shows the Android ID Google asks for to register
a phone it does not certify, with a button to copy it.

A newer microG comes with the package: `google.json` then names it, and
`waydroid-plinius-google update` (`waydroid-plinius-google.timer`: two minutes after a start, every
six hours, and with the package's own update) downloads it and puts it in place of the old one,
its data kept. It downloads over no metered connection and changes nothing while Android runs or is
frozen; what it has downloaded waits for the next start of the phone. Google's own services update
themselves.

## An Android app in Settings

The page of an Android app (Settings › Apps) shows Android's permission groups (camera,
microphone, location, …) with a switch each, and Remove for an app the user installed.
`pkexec waydroid-plinius-app` (no PIN for the active session) runs `pm grant`, `pm revoke` or
`pm uninstall` in the caller's own Android only, and while it does not run the page offers to
start it. Switched on, a group gets its foreground permissions; background location and body
sensors stay a step in Android.

## Containment

Android's root stays in its container. Before every start `waydroid-plinius-setup --containment`
(patch 0005) gives the container:

- a device filter: only the nodes Waydroid binds in and a few Android makes itself, never a block
  device, the device-mapper or the memory devices; loop devices only from the lowest free ones,
  never one of the phone's own;
- the AppArmor profile `plinius.waydroid` ([confinement.md](confinement.md#confinements-of-services));
- a filter that answers `open_tree`, `move_mount` and `mount_setattr` with "not implemented", on top
  of Waydroid's own (kernel modules, kexec, the clock): the AppArmor of a 6.1 kernel sees `mount()`
  only;
- no debugfs, no vibrator in sysfs, no capability to set the clock;
- an empty writable layer over system and vendor (`overlay_rw`), which every user shares.

If the configuration or the filter is missing or the profile is not loaded, the container does not
start.

Two groups of system calls stay with Android's root, because Android 16 does not run without them:

- `fsopen`, `fsconfig`, `fsmount` and `fspick`: Android's `init` and `apexd` open a sysfs of their own
  with them. A file system made this way cannot be mounted, and the AppArmor profile refuses every
  write in it.
- `bpf`: Android's network needs it (`bpfloader`, `netd`). Apps in Android are not root.

Waydroid's services on the container's binder (suspend and shutdown, notifications, launchers,
clipboard) run as root or as the user on the phone. They answer Android's system server and its
root only; an app's call is refused and logged once (patch 0015). None of them replaces Android's
images: these come only from `plinius-android-image`.

The paths a session hands the container (the Wayland socket, Android's PulseAudio socket, the user's data,
`/metadata`) are checked by `waydroid-plinius-setup --bind`, opened from `/` without following a
link and bound through their descriptors as root's own mounts under `/run/waydroid-plinius`
(patches 0007, 0011). Android's `/metadata` holds its feature flags, which Android 16 needs. The
container service's log is writable for root only (patch 0014).

## Several users

There is one container and one Android session at a time. The image, Waydroid's set-up, the
bridges and Google's services are shared; each user has an Android of their own (apps, accounts,
`~/Android`, stores). Reset, Remove and an app's permissions touch only the caller's Android.

## Tests

`tests/apps/test_apps_waydroid_*.py` (set-up, screen, image, manage, stores, Google, app page,
freeze, full UI, splash, units, stop, sound, media keys, the player, the callers of Waydroid's services) and `tests/gcc/test_gcc_android.py` run on the host
([tests/README.md](../tests/README.md)).
