# Share Audio: Auracast

"Share Audio" makes the phone an Auracast broadcast source: what it plays goes out over Bluetooth
LE Audio, and any number of Auracast receivers nearby (LE Audio earbuds, hearing aids, speakers)
can listen without pairing. The phone only sends; it does not receive a broadcast, nor tell
earbuds which broadcast to play. A second phone has received and decoded it without a loss, with and
without a password sent by the Plinius, with one sent by the Edge 50 Ultra; earbuds or another
Auracast receiver have not played it yet ([TECHNICAL.md](../TECHNICAL.md#works)). The short version is in
[hardware.md](hardware.md#le-audio-and-auracast).

## The parts

| Layer | Package | What it does |
|---|---|---|
| HCI | `bluebinder` | passes the audio to Android's Bluetooth HAL |
| Kernel | `plinius-kernel`, `ctwo-kernel` | reports the controller's ISO broadcaster and sync receiver; takes a Broadcast Code; broadcasts in an advertising set BlueZ made |
| bluetoothd | `pocketarch-auracast` (`pocketarch-le-audio`) | BlueZ's LE Audio profiles and the kernel's ISO socket, while audio is shared |
| Broadcast | `pocketarch-auracast` | `plinius-auracast-daemon`, a user service on the session bus (`org.plinius.Auracast`) |
| Sound | PipeWire, WirePlumber | the role `bap_bcast_source` of WirePlumber's Bluetooth monitor, LC3 |
| Quick setting | `pocketarch-phosh` (patch 0147) | the tile "Share Audio" |
| Settings | `pocketarch-gnome-control-center` (patch 0122, `cc-plinius-auracast.c`) | Settings › Bluetooth › Share Audio |

`plinius-device` and `ctwo-device` depend on `pocketarch-auracast`, so updated phones get it; images
install it. The Edge 50 Neo does not have it. The package names no kernel as its dependency, since
each phone has its own; it rules out kernels of ours without the changes below.

## bluebinder

The audio goes to the controller as ISO data over HCI, through Android's Bluetooth HAL. The AIDL HAL
(Plinius, Neo) has a method for it, the HIDL HAL (Edge 50 Ultra) only since version 1.1.
`bluebinder`'s patch 0004 asks for 1.1 before 1.0 and sends ISO data by its interface. A HAL
without the method gets none: the packets are dropped, and Bluetooth goes on.
`tests/daemons-hw/test_dhw_bluebinder.py` runs it against each of the three. On the Ultra the
controller takes every packet of a broadcast, with music on a headset at the same time.

## Kernel

The controllers support the LE features Isochronous Broadcaster and Synchronized Receiver and take
ISO data over HCI. Linux 6.1 lacks three pieces:

- **Settings** (in the source commit): the management interface reports the ISO Broadcaster and
  ISO Sync Receiver settings (`MGMT_SETTING_ISO_BROADCASTER`, bit 20;
  `MGMT_SETTING_ISO_SYNC_RECEIVER`, bit 21) from the LE features. BlueZ checks them before it
  offers a broadcast source or sink endpoint.
- **Password** (in the source commit): `BT_ISO_QOS` takes the encryption flag and the Broadcast
  Code from 6.4's longer layout (BlueZ's `struct bt_iso_bcast_qos`) and hands them to LE Create
  BIG and LE BIG Create Sync. They stay out of `struct hci_conn` and `struct bt_iso_qos`, so the
  interface of the vendor modules does not change; the code is wiped after use
  (`memzero_explicit`, `kfree_sensitive`).
- **A set of BlueZ's** (patch 0008): the announcement below is an advertising set BlueZ makes, and
  the kernel sends the broadcast in it. BlueZ's set is connectable while the phone can be paired, and a
  controller refuses periodic advertising on such a set. `hci_start_per_adv_sync()` therefore sets up
  a set that was not periodic again, as non-connectable, and keeps its data. The set then has a random
  address, new for each broadcast, instead of the phone's own. BlueZ adds its set again whenever the
  phone becomes discoverable or stops being it (Settings › Bluetooth opens or closes) and when the
  announcement's data changes. The controller refuses new parameters while the broadcast runs, so the
  kernel keeps the set as it is then and only changes its data.

6.1 creates one BIS per BIG, so a stereo broadcast carries both channels in one BIS.
`tests/release/test_release_kernel_patches.py` checks the first two in the kernel tree,
`tests/release/test_release_kernel_per_adv.py` runs the third.

## bluetoothd

BlueZ offers its LE Audio profiles only with its experimental interfaces, and a broadcast source
only with the kernel's ISO socket, an experimental kernel feature. Both are chosen when bluetoothd
starts, and both bring services and parsers any device in range can reach. So bluetoothd runs with
Arch's start line and gets these options only while audio is shared:

```
-E --kernel=6fbaf188-05e0-496a-9885-d6ddfdb4e03e --noplugin=asha,bass,csip,gmap,tmap,hfp,mcp,micp,vcp,fastpair,rap,admin
```

On the Edge 50 Ultra bluetoothd always has the kernel's codec offload, for the voice of a headset
(`ctwo-bluetooth-offload.conf`). bluetoothd takes only its first `--kernel`, so there the ISO socket is
appended to that one.

The UUID is the ISO socket, the same feature `btmgmt exp-iso on` switches, and the only kernel
experiment switched on. A broadcast source needs BlueZ's `bap` plugin alone; `-E` would load every
other experimental plugin as well (BlueZ 5.88), so `--noplugin` keeps them out: the broadcast
assistant (BASS), volume, microphone and media control (VCS, VOCS, AICS, MICS, GMCS), coordinated
sets, the gaming and telephony roles, ASHA, BlueZ's own hands-free unit, Fast Pair, ranging and the
admin policy. The phone's GATT database then adds PACS and ASCS (from `bap`).

- The options are in `/usr/lib/pocketarch-auracast/bluetoothd-le-audio.env`. The drop-in
  `bluetooth.service.d/55-pocketarch-le-audio.conf` reads them through the link
  `/run/pocketarch-le-audio/bluetoothd.env`, which exists only while `pocketarch-le-audio.service`
  runs. The person at the phone may start and stop that unit without a question
  (`60-pocketarch-le-audio.rules`), and with it any program of theirs; the unit takes no options.
- **Starting** restarts bluetoothd, which ends every Bluetooth connection. Settings says so. The
  daemon connects the devices again: a keyboard or watch at once, a headset after the broadcast,
  whose output would otherwise go to it.
- **Ending** cuts nothing off: bluetoothd starts anew without the options at once if no device is
  connected, otherwise `pocketarch-le-audio-off.service` looks every 30 s and does it when the last
  one has left. Until then the experimental interfaces stay on.
- **Reloading** `pocketarch-le-audio.service` starts bluetoothd anew with the options in any case
  ([Whether it goes out](#whether-it-goes-out)).
- Bluetooth that is off stays off across the restart.

`main.conf` stays as Arch ships it. A classic headset still connects with A2DP.

WirePlumber's Bluetooth roles stay `a2dp_source hfp_ag hsp_ag` (`50-plinius-audio.conf`) until a
broadcast starts. LE Audio unicast (the roles `bap_sink` and `bap_source`) is not switched on.

## The broadcast

`plinius-auracast-daemon` starts on demand with the first call (D-Bus activation of
`plinius-auracast.service`). PipeWire's broadcast source is configured only as WirePlumber starts,
so:

1. **Start** has bluetoothd start with its LE Audio options (above) and writes a WirePlumber fragment,
   `~/.config/wireplumber/wireplumber.conf.d/90-plinius-auracast.conf` (mode 0600): the roles
   with `bap_bcast_source` added, and `bluez5.bcast_source.config` with the quality and the
   password. Then it stops WirePlumber, registers the announcement, starts WirePlumber and waits up
   to 10 s for the broadcast's output
   (`bluez_output.00_00_00_00_00_00.*`), unmutes it, and it becomes the default output. What plays
   goes there instead of the speaker or a headset. A headset or USB sound card that connects while
   audio is shared does not take the sound from it (`plinius-new-device-default.lua` in
   `pocketarch-base`); it can still be chosen as the output.
2. **Stop** removes the fragment, restarts WirePlumber, takes the options from bluetoothd,
   connects a headset that was connected before and sets the output chosen before as the default
   again.

| Setting (`org.plinius.auracast`) | Values | Default |
|---|---|---|
| `quality` | `standard`: 24 kHz mono (LC3 preset 24_2_1), which every receiver plays; `high`: 48 kHz stereo (48_4_1) | `standard` |
| `public` | without a password | off |

- **Password.** A broadcast has a Broadcast Code by default: 8 characters from a set without
  ambiguous ones (no 0/O, 1/I/L), new at every start, never stored outside the fragment while the
  broadcast runs. "New Password" restarts the broadcast with a new one. With `public` on, anyone in
  range hears along.
- **Changes.** A changed quality or `public` applies to a running broadcast at once (it restarts).
- **End.** The broadcast ends with Stop, after five minutes in which nothing played (checked every
  30 s), when Bluetooth goes off (airplane mode included), and when WirePlumber loses the output.
  Locking the phone does not end it.
- **Never by itself.** The fragment is removed when the daemon starts and, before WirePlumber
  starts at login, by `plinius-auracast-clean.service`, which also takes LE Audio options left
  behind from bluetoothd, so a broadcast never comes back after a crash or a new login.

### What receivers list

The daemon registers an advertisement with BlueZ (`LEAdvertisingManager1`) before each start of the
broadcast:

| Data | Content |
|---|---|
| Broadcast Audio Announcement (0x1852) | a random Broadcast ID, new at every start |
| Public Broadcast Announcement (0x1856) | whether it has a password, standard or high quality |
| Broadcast Name (0x30) | "PocketArch", once the broadcast runs |

The name is never the phone's or the person's: everyone in range can read it. It follows when BlueZ's
transport of the broadcast becomes active: until then the set may have the phone's own address, and
BlueZ on a paired device would take the broadcast's name for the phone's. The kernel sends the
first broadcast in advertising set 1, so the announcement has to be there first and in that set. If
BlueZ refuses it or another program holds the set, the broadcast goes without the name and the kernel
announces a bare Broadcast ID.

The kernel drops the set with the broadcast. So the output is not suspended while nothing plays
(`session.suspend-timeout-seconds = 0`, `node.pause-on-idle = false` for this output only): pauses are
broadcast as silence, and receivers stay on it until the five minutes are over.

### Whether it goes out

The MT6878's Bluetooth controller may refuse a new broadcast after several restarts of it, and PipeWire's
output plays on into nothing. The daemon therefore checks 5 s after each start, and then every 30 s,
whether BlueZ's transport of the broadcast is active while something plays (5 s at most to get there).
If it is not:

1. WirePlumber stops, bluetoothd starts anew (a reload of `pocketarch-le-audio.service`), which resets
   the controller, and the broadcast starts again with the same password, without the name in case the
   announcement was the reason. Devices are connected again as after a start.
2. If it still does not go out, the broadcast ends, and the quick setting and Settings show it as off.

On the session bus, `org.plinius.Auracast` at `/org/plinius/Auracast`:

| Member | |
|---|---|
| `Start()`, `Stop()` | start or end the broadcast; `Start` fails with `…Error.Unavailable` while Bluetooth is off and `…Error.Failed` when the output does not come |
| `NewCode()` | a new password; only for a running broadcast with one |
| `Available` | Bluetooth is on |
| `Active`, `Code`, `Quality` | the broadcast's state, its password (empty when public), the quality |

## Quick setting and Settings

- **Quick setting "Share Audio"** (`auracast-quick-setting`, in Phosh's default list). A tap starts
  or stops the broadcast. While it runs with a password, the tile shows it, so it can be told to
  those who listen. Starting works only while the phone is unlocked; stopping always works. A long
  press opens Settings › Bluetooth › Share Audio. Without `pocketarch-auracast` the tile is hidden.
- **Settings › Bluetooth › Share Audio**, a row at the top of the Bluetooth panel below Contacts. The
  page has the switch, the password with "New Password", "Without Password" and the quality
  ("Standard (Mono)", "High (Stereo)"). Without `pocketarch-auracast` nothing of it shows.

Both are translated into de, es, fr, it, nl, pl, pt and ru.

## Tests

| Test | What |
|---|---|
| `tests/release/test_release_kernel_patches.py` | the settings and the password in the kernel tree |
| `tests/release/test_release_kernel_per_adv.py` | patch 0008, run in front of a stand-in controller |
| `tests/system/test_system_bluetooth_le_audio.py` | bluetoothd's options, `pocketarch-le-audio` and its rule |
| `tests/desktop/test_desktop_auracast.py` | the daemon |
| `tests/desktop/test_desktop_phosh_auracast_tile.py` | the quick setting |
| `tests/desktop/test_desktop_phosh_volume_mute.py` | the volume bar does not mute an output that starts at 0 % |
| `tests/system/test_system_wireplumber_lua.py` | a device that connects leaves the broadcast alone |
| `tests/gcc/test_gcc_auracast.py` | the page in Settings |
