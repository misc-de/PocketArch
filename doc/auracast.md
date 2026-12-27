# Share Audio: Auracast

"Share Audio" makes the phone an Auracast broadcast source: what it plays goes out over Bluetooth
LE Audio, and any number of Auracast receivers nearby (LE Audio earbuds, hearing aids, speakers)
can listen without pairing. The phone only sends; it does not receive a broadcast, nor tell
earbuds which broadcast to play. The broadcast is measured on the phone's controller but has not
been heard on a receiver yet ([TECHNICAL.md](../TECHNICAL.md#works)). The short version is in
[hardware.md](hardware.md#le-audio-and-auracast).

## The parts

| Layer | Package | What it does |
|---|---|---|
| Kernel | `plinius-kernel` (patches 0014, 0015) | reports the controller's ISO broadcaster and sync receiver; takes a Broadcast Code |
| bluetoothd | `pocketarch-auracast` (`pocketarch-le-audio`) | BlueZ's LE Audio profiles and the kernel's ISO socket, while audio is shared |
| Broadcast | `pocketarch-auracast` | `plinius-auracast-daemon`, a user service on the session bus (`org.plinius.Auracast`) |
| Sound | PipeWire, WirePlumber | the role `bap_bcast_source` of WirePlumber's Bluetooth monitor, LC3 |
| Quick setting | `pocketarch-phosh` (patch 0147) | the tile "Share Audio" |
| Settings | `pocketarch-gnome-control-center` (patch 0122, `cc-plinius-auracast.c`) | Settings › Bluetooth › Share Audio |

`plinius-device` depends on `pocketarch-auracast`, so updated phones get it; images install it.

## Kernel

The controller supports the LE features Isochronous Broadcaster and Synchronized Receiver and takes
ISO data over HCI. Linux 6.1 lacks two pieces BlueZ needs:

- **0014:** the management interface reports the ISO Broadcaster and ISO Sync Receiver settings
  (`MGMT_SETTING_ISO_BROADCASTER`, bit 20; `MGMT_SETTING_ISO_SYNC_RECEIVER`, bit 21) from the LE
  features. BlueZ checks them before it offers a broadcast source or sink endpoint.
- **0015:** `BT_ISO_QOS` takes the encryption flag and the Broadcast Code from 6.4's longer layout
  (BlueZ's `struct bt_iso_bcast_qos`) and hands them to LE Create BIG and LE BIG Create Sync. They
  stay out of `struct hci_conn` and `struct bt_iso_qos`, so the interface of the vendor modules does
  not change; the code is wiped after use (`memzero_explicit`, `kfree_sensitive`).

6.1 creates one BIS per BIG, so a stereo broadcast carries both channels in one BIS.
`tests/release/test_release_kernel_patches.py` checks both patches in the kernel tree.

## bluetoothd

BlueZ offers its LE Audio profiles only with its experimental interfaces, and a broadcast source
only with the kernel's ISO socket, an experimental kernel feature. Both are chosen when bluetoothd
starts, and both bring services and parsers any device in range can reach. So bluetoothd runs with
Arch's start line and gets these options only while audio is shared:

```
-E --kernel=6fbaf188-05e0-496a-9885-d6ddfdb4e03e --noplugin=asha,bass,csip,gmap,tmap,hfp,mcp,micp,vcp,fastpair,rap,admin
```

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
   password. Then it restarts WirePlumber and waits up to 10 s for the broadcast's output
   (`bluez_output.00_00_00_00_00_00.*`), unmutes it, and it becomes the default output. What plays
   goes there instead of the speaker or a headset.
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
| `tests/release/test_release_kernel_patches.py` | patches 0014 and 0015 in the kernel tree |
| `tests/system/test_system_bluetooth_le_audio.py` | bluetoothd's options, `pocketarch-le-audio` and its rule |
| `tests/desktop/test_desktop_auracast.py` | the daemon |
| `tests/desktop/test_desktop_phosh_auracast_tile.py` | the quick setting |
| `tests/gcc/test_gcc_auracast.py` | the page in Settings |
