# Permissions per app

Each app has a choice of Ask, Allow or Don't Allow for the cameras, the microphone, FIDO keys,
the network, SMS and calls. The choices are on the app's page in Settings > Apps, in the group
"Access", together with how often the app used each one or was blocked. An app that is set to Ask
gets a question on the phone when it tries.

These choices are a privacy control for the apps installed on the phone, as on other phone
systems; they are no sandbox for hostile code. What the kernel itself enforces between programs is
on [confinement.md](confinement.md).

SMS and calls are decided by ofono2mm before it sends or dials; how that works, and why only
programs the kernel can name have a lasting choice there, is on
[confinement.md](confinement.md#sms-calls-and-ussd). This page covers the rest.

## The parts

| Part | Package | What it does |
|---|---|---|
| `plinius-appaccessd` (system service) | `pocketarch-appaccess` | keeps the policy and the counts of each app, attaches cgroup BPF programs for cameras on USB, FIDO keys and the network, publishes the microphone's verdicts, answers ofono2mm |
| `plinius-appaccess-agent` (user service) | `pocketarch-appaccess` | asks the person in the session, counts what it sees refused by the camera portal and the microphone hook |
| Microphone hook | `pocketarch-appaccess` | WirePlumber script `find-plinius-microphone-access.lua` and a silent stand-in source |
| Camera hook | `camera-hal-bridge` | WirePlumber script `find-plinius-camera-access.lua`: the phone's cameras only through the camera portal |
| Camera portal | `pocketarch-xdg-desktop-portal`, `pocketarch-phosh` | asks about the phone's cameras and keeps the answer in the permission store |
| Device nodes | `mt6878-device`, `ctwo-device` | `72-plinius-camera-no-uaccess.rules`, `72-ctwo-camera-no-uaccess.rules`: the camera's kernel nodes stay with Android's camera HAL |
| Settings | `pocketarch-gnome-control-center` | the group "Access" on an app's page (`cc-plinius-appaccess.c`) |

## Choices and defaults

| Row | Default | Decided by | A refused app |
|---|---|---|---|
| Camera | Ask | the camera portal and WirePlumber (the phone's cameras); `plinius-appaccessd`'s BPF program (cameras on USB) | gets no camera node in PipeWire; opening a USB camera fails with `EPERM` |
| Microphone | Ask | WirePlumber, by `plinius-appaccessd`'s verdict | sees no microphone, or only the silent stand-in while it is asked |
| FIDO Key | Ask | `plinius-appaccessd`'s BPF program | opening the key fails with `EPERM` |
| Network | Allow | `plinius-appaccessd`'s BPF program | creating an IPv4 or IPv6 socket fails with `EPERM` |
| SMS, Calls | Ask | ofono2mm, through `plinius-appaccessd` | [confinement.md](confinement.md#sms-calls-and-ussd) |

The phone's own parts that run as apps and record have the microphone unless it is set otherwise:
GNOME Settings (the levels of the inputs), the keyboard's speech to text and `plinius-callfocus`.

An app is known by its application id: the name of its desktop file, for a Flatpak app its
Flatpak id. Its page in Settings, its policy and its counts use that id. A policy holds for the
app in every account on the phone and takes effect at once, also for instances already running.

## The question

The question is Phosh's access dialog with three buttons, the same for every resource and for the
portals' own questions (`pocketarch-phosh` 0109): **Allow Once**, **Always Allow**, **Don't Allow**.
The app's name and icon come from its desktop file in `/usr/share/applications`.

- For a camera on USB, a FIDO key, the network and the microphone, the attempt that brings the
  question stays refused. The dialog says so: once allowed, the app has to try again.
- One dialog at a time; the same question (app and resource) comes at most every 20 s. Without an
  answer nothing changes, and the next attempt asks again.
- When Phosh's dialog cannot be shown (Phosh not running, or busy with a portal's question), the
  question comes as a notification with the same three buttons; it brings the app up again.
- **Allow Once** holds until every running instance of the app has ended, or until a policy is set
  for it.
- **Always Allow** and **Don't Allow** set the app's policy. Since that holds for every account,
  only an administrator (group `wheel`) can set it. In another account the question offers Allow
  Once and Don't Allow, and Don't Allow only closes it.

## Cameras

The phone's four cameras reach the apps as PipeWire nodes of `camera-hal-bridge`
([hardware.md](hardware.md#cameras)).

- **Only through the portal.** `find-plinius-camera-access.lua` gives a native client that
  connects to PipeWire itself no permissions on the camera nodes. Apps get a camera through the
  camera portal of xdg-desktop-portal, as Snapshot, Firefox and Flatpak apps do; the parts of the
  phone that make or pass on the nodes (the bridge, the USB webcam, the portal, PipeWire and
  WirePlumber) keep their access.
- **The portal's answer** is kept in the permission store (table `devices`, id `camera`: `yes` or
  `no`; none means it asks). The Camera row in Settings sets that answer and the policy for
  cameras on USB together, and takes over an answer the portal already had. For a Flatpak app,
  GNOME's own camera switch is hidden; it is the same answer.
- **Allow Once for the camera** keeps the portal's entry while the app has a window and deletes it
  once it has none (`pocketarch-phosh` 0138). Locking the phone ends it at once. The apps kept this
  way are listed in `$XDG_STATE_HOME/phosh/access-once-kept`, so the rule holds over a restart of
  Phosh.
- **App ids of activated apps.** An app that Phosh starts over D-Bus activation runs in a unit
  named after the bus name; `pocketarch-xdg-desktop-portal` 0001 reads its app id from there, so
  its answers are its own.
- **Device nodes.** systemd would give the active session read and write access to every
  video4linux and media node, some 50 nodes of MediaTek's ISP and sensors. `72-plinius-camera-no-uaccess.rules`
  takes that away; only the node of the USB webcam function and the hardware video decoder and
  encoder keep it. On the Edge 50 Ultra `72-ctwo-camera-no-uaccess.rules` does the same for
  Qualcomm's camera stack, with the same exceptions (its decoder and encoder are `/dev/video32` and
  `/dev/video33`).
- **Photos** through `TakePicture` of the bridge are taken only for a client the camera streams to.
- **The lock screen's camera button** opens Snapshot without unlocking only while Snapshot's
  camera is allowed for good; otherwise it asks for the PIN first. Phosh starts the packaged
  `/usr/bin/snapshot` with an environment made for it, without search paths or preloaded libraries
  from the session, and phoc shows only the windows of that process above the lock screen
  ([confinement.md](confinement.md#privileged-wayland-globals)).

Cameras on USB are V4L2 and media nodes under a USB device; for them `plinius-appaccessd`'s BPF
program decides.

## Microphone

The microphone is decided in WirePlumber, by the verdicts `plinius-appaccessd` publishes for each
account in `/run/plinius-appaccess/microphone-<uid>.conf` (readable by that account's group only).

- An app that may not record gets no permissions on the audio sources (the phone's microphones
  from `audio-hal-bridge`, a headset's microphone): it does not see them, and PipeWire links none
  of its streams to them.
- An app that is asked sees a silent stand-in named "Microphone" (`plinius-microphone-ask`, made by
  PipeWire, `60-plinius-microphone-ask.conf`). Apps look for a microphone before they record; only
  a recording brings the question. The stream waits unlinked, without an error. Once allowed, the
  app sees the real sources and its waiting stream is linked to the default source.
- When the permission is taken away, a running recording of the app is ended.
- The FM radio's source carries a broadcast, not the room: every app sees it, and its recordings
  are not counted.
- Flatpak apps are decided the same way. GNOME's own microphone switch of a Flatpak app is hidden
  while the row shows.
- Everything that runs outside the apps' scopes (the session's services, a login shell) records
  without a question. Which one a process is, its cgroup says; the rule decides for apps, not for
  programs of the person's own.
- Each new recording is reported through `~/.local/state/wireplumber/plinius-appaccess-microphone`
  to the agent, which counts it. Level meters and recordings of what plays are not counted.

## FIDO keys

A FIDO key is a `hidraw` node whose report descriptor declares the FIDO Alliance usage page
(`0xF1D0`). Keys on USB count, and keys held to the phone: `pocketarch-fido-nfc` makes a HID device
for them through `/dev/uhid`, which udev, this check and the programs treat like a key on USB. An
app that may not use keys cannot open the node, so Firefox, `ssh` or `pam_u2f` in it cannot use
the key. Nor can it speak with a key held to the phone through nfcd: raw frames and APDUs are for the
group `nfc-tags` alone ([hardware.md](hardware.md#nfc)).

## Network

The BPF program refuses the creation of IPv4 and IPv6 sockets to an app set to Don't Allow (or
Ask, with the question). Every app may use the network by default. The app's page shows the
attempts that were blocked and the app's connections of the last 24 hours from `plinius-netlogd`
(`pocketarch-netlog`). Rules per app for names are a separate matter of the DNS filter
([security.md](security.md#dns-filter)).

## How it is enforced

- **cgroup BPF.** `plinius-appaccessd` attaches a `cgroup/dev` and a `cgroup/sock_create` program
  for the apps of each session. It writes a verdict per resource for each app's cgroup and keeps
  it current as apps start and end. Which character devices are cameras on USB and FIDO keys, it
  finds in sysfs. On arm64 the 6.1 kernel cannot attach BPF to kernel functions, so these are
  cgroup programs, not BPF LSM.
- **Counting.** The programs count every refused attempt (and the allowed ones for cameras and
  keys); the daemon adds them to the app. Uses of the phone's cameras are counted by
  `camera-hal-bridge` when a stream starts. Refusals by the camera portal and the microphone's
  attempts come from the agent. Policies and counts are kept in
  `/var/lib/plinius-appaccess/apps.ini`.
- **D-Bus.** `org.plinius.AppAccess1` on the system bus: `Get` and `List` for root and users with a
  session; `SetPolicy` and `Forget` for root, or an administrator from GNOME Settings or the agent;
  `AllowOnce` for root or the agent, only for apps of its own account; `Ask` for root only (ofono2mm). The signals
  `Changed` and `AccessDenied` keep Settings and the agent up to date. The agent is known by its
  AppArmor label ([confinement.md](confinement.md#the-question)), GNOME Settings and `camera-hal-bridge`
  by their program file.

## Android apps

Android apps run in the Waydroid container and keep Android's own permissions. Their page in
Settings says so and shows Android's permission groups (camera, microphone, location, contacts …)
with a switch each, set through `waydroid-plinius-app` while the person's Android runs; a button
starts it when it does not.

Android's sound comes through a PulseAudio server of its own (`pocketarch-android-pulse`), and by that
service the microphone rule knows its clients: they record from the microphones without a question
here, as Android asks its apps itself, and from nothing else. A stream of theirs is never linked to
the monitor of an output or to another app's sound.

## Tests

`tests/daemons-security/test_dsec_appaccess.py` (daemon and agent),
`tests/daemons-security/test_dsec_appaccess_microphone.py`, `tests/daemons-security/test_dsec_bpf_objects.py`,
`tests/system/test_system_wireplumber_lua.py` (the camera hook), `tests/gcc/test_gcc_appaccess.py`,
`tests/desktop/test_desktop_phosh_access_once.py`, `tests/desktop/test_desktop_phosh_access_request.py`,
`tests/daemons-hw/test_dhw_fido_nfc.py`.
