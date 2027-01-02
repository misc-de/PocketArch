# Hardware

How each part of the Volla Phone Plinius (Halium 14, MediaTek MT6878) is reached from Arch Linux:
which Android HAL or kernel interface sits underneath, which package and service of ours bridges
it, and what a contributor needs to know before touching it. What works and what does not is in
[TECHNICAL.md](../TECHNICAL.md#state); the code and its comments have the details.

## Three ways down

The drivers of the phone are Android drivers. Linux reaches them in one of three ways:

| Way | Used for | How |
|---|---|---|
| Binder to a HAL in the Android container | telephony, Bluetooth, GPS, NFC, fingerprint, sensors, power hints | libgbinder talks to the vendor HAL on `/dev/binder`; a bridge of ours turns it into a Linux interface (D-Bus, a socket, vhci) |
| libhybris in our own process | audio, camera, face unlock and NPU, the MDP of the video decoder, the GPU | the vendor libraries are loaded into a glibc process |
| Kernel interfaces directly | Wi-Fi, vibration, flashlight, brightness, charging, double tap, video codecs | sysfs, V4L2, input and LED devices of the vendor modules |

Most vendor HALs are AIDL. Where no existing bridge of another Halium distribution speaks AIDL
(GPS, sensors, vibration), or none exists at all (audio to PipeWire, cameras to PipeWire), the
project has one of its own.

| Part | Interface underneath | Our package (service) |
|---|---|---|
| Modem, SMS, data | AIDL radio HAL `slot1`/`slot2`, MediaTek's `mtkradioex` | `ofono-sailfish`, `ofono-binder-plugin`, `ofono-binder-plugin-ext-mtk`, `ofono2mm` |
| eSIM | the eUICC behind the radio HAL | `lpac`, patch 0001 of `ofono-sailfish` |
| NFC | AIDL `INfc` | `nfcd`, `nfcd-binder-plugin`, `libncicore` |
| Bluetooth | AIDL Bluetooth HAL | `bluebinder` (to BlueZ through vhci) |
| GPS | AIDL `IGnss` v3, MediaTek's `mnld` | `gnss-nmea-bridge`, `mt6878-epo`, `pocketarch-geoclue` |
| Fingerprint | AIDL `IFingerprint` (Goodix, on the Edge 50 Neo Jiiov; optical, under the display) | `biomd`, `pocketarch-udfps` |
| Sensors | AIDL `ISensors` (sensor hub) | `sensor-proxy-bridge` |
| Audio | legacy HAL `audio.primary.mediatek.so` | `audio-hal-bridge` |
| Cameras | Camera2 NDK, `media.camera` in the container | `camera-hal-bridge` |
| NPU | NNAPI support library of the vendor | `pocketarch-tflite`, `pocketarch-face` |
| Vibration | Awinic force-feedback device `aw-haptic-hv` | `vibrator-ff-bridge` |
| Flashlight | V4L2 flash subdevices `ocp81378-led0/1` | `pocketarch-torch`, uleds from `plinius-kmod` |
| Brightness | LED class device `lcd-backlight` | `plinius-backlight` module, `pocketarch-backlight-wake` |
| Double tap, glove mode | sysfs of the FocalTech touch driver | `pocketarch-wake` |
| Wi-Fi, hotspot | `wlan_drv_gen4m_6878`, `/dev/wmtWifi` | `mt6878-device` (`plinius-wlan.service`), `pocketarch-wpa_supplicant` |
| USB functions | configfs gadget on `mtu3`, Type-C class | `pocketarch-usb` |
| Charging | sysfs of MediaTek's charger and the Qi chip | `pocketarch-charge` (`plinius-charge`) |
| Video | V4L2 `mtk-vcodec-dec`/`-enc`, the MDP; Ultra: `msm_vidc` | `mt6878-vdec`; `sm8635-vidc` |
| Power hints | AIDL `IPower` v4 | `pocketarch-powerhint` |
| Power profiles | Android system properties per device | `pocketarch-powerhint` (`pocketarch-power-profiles`) |

## The Android container

`lxc-android-config.service` (`lxc-android-halium`) starts Android's init with the vendor
partitions in a container. Every bridge to a HAL is ordered after it in a drop-in of
`pocketarch-base`, of `mt6878-device` for bluebinder and nfcd (`After=`/`Requires=`, `BindsTo=` for biomd, which does not notice a restart of the
container otherwise). `mt6878-device` holds what every phone with this chip gets, `plinius-device` what is
the Plinius's own.

- **Binder.** `/etc/gbinder.d/50-plinius.conf` sets `ApiLevel=34`, so libgbinder speaks Android 14's
  protocol. Transaction codes of the AIDL interfaces follow their frozen definitions (the n-th
  method has code n); each bridge names the version it uses.
- **Sockets.** Only root reaches those of Android's services; programs outside get the property
  service (filtered) and Android's log in `/dev/socket`
  ([components.md](components.md#the-android-container-lxc-android-halium)).
- **Device nodes.** The container's ueventd cannot set owners under Halium. `tools/ueventd2udev.py`
  turns the vendor's `ueventd.rc` into `70-plinius-android.rules`, with the Android IDs as host
  users `aid_<name>` (`plinius-android.sysusers`). Nodes that Android sets up in an init script
  instead have rules of their own (`71-plinius-audio.rules`, for example `/dev/usip`).
- **NVRAM.** Wi-Fi and the modem get their calibration, MAC addresses and IMEI from the
  container's NVRAM services. The container works on copies of `nvcfg`, `nvdata`, `persist`,
  `protect1` and `protect2` in `/userdata`, made once (drop-in of `mount-android-partitions`).
- **Overlays.** `mt6878-device` and `plinius-device` bind their own init scripts over some of the
  Android image's:
  - off: the hardware composer (phoc drives the display through KMS), the USB gadget HAL, the
    HIDL Bluetooth HAL, LineageOS' LiveDisplay and powershare HALs, the NNAPI HAL service, the codec
    HAL, `camera_service` (`media.camera` comes from `minimediaservice`) and services without a
    client on the Linux side (`halium-android-off.rc`). With Halium 16 (`vienna-device`) the software
    codecs stay on and the codec HAL is taken out of the vendor's service list: `minimediaservice`
    waits for every codec service that is declared before it lists a camera;
  - changed: the graphics allocator starts early, `vndservicemanager` gets the SELinux stubs, and
    `halium-sysfs-perms.rc` gives the sysfs files that the vendor makes writable for everyone (charger,
    battery data, vibration motor, touch, Qi chip) back to root and the group system.
- **Firmware.** Drivers load firmware from `/vendor/firmware` (`firmware_class.path` on the
  command line); `/vendor` and the other Android paths at the root are links into `/android`. The
  ramdisk carries `haptic_ram.bin` in `/lib/firmware` itself, so that the keys of the password
  prompt vibrate.
- **libhybris.** The environment for processes that load vendor libraries comes from
  `/etc/profile.d/plinius-hybris.sh` and `environment.d`. Services set their own
  `HYBRIS_LD_LIBRARY_PATH`; libraries in `/vendor/lib64/mt6878` load for a user other than root only
  with that directory in the path.
- **Charger mode.** Switched off and on USB power, the bootloader starts the phone in charger
  mode, in which the container starts hardly any HAL. `plinius-charger-boot` restarts once into
  the normal mode.

Settings > System > Hardware shows the chips and their firmware versions, collected at boot by
`plinius-hardware-info`.

## Telephony and the modem

- **oFono** is the Sailfish OS fork (`ofono-sailfish`): `ofono-binder-plugin` needs its headers,
  and Arch has no oFono. The plugin talks to the AIDL radio HAL as `aid_radio`
  (`/etc/ofono/binder.conf`: `InterfaceType=aidl`, slots `/ril_0` and `/ril_1`). The network list
  uses `startNetworkScan` (`useNetworkScan=true`): the old `getAvailableNetworks` finds only the
  network in use.
- **oFono2MM** offers ModemManager's D-Bus API on top of oFono and starts in its place. GNOME Calls,
  Chatty, NetworkManager and GNOME Settings use it unchanged. Its 28 patches cover modems that come
  later, SIM PIN states, cell broadcast, call waiting, emergency calls, polkit and the consent
  before an app sends an SMS or dials ([confinement.md](confinement.md)).
- **VoLTE** needs MediaTek's radio extension: `extPlugin=mtk` loads `ofono-binder-plugin-ext-mtk`,
  which registers the IMS callbacks with `vendor.mediatek.hardware.mtkradioex`. Without them the RIL
  waits in vain for the approval of an incoming VoLTE call. The interface, its transaction codes and
  SAR: [mediatek-radio-extension.md](mediatek-radio-extension.md). Wi-Fi calling:
  [wifi-calling.md](wifi-calling.md). Emergency calls: [emergency-calls.md](emergency-calls.md).
- **Call progress.** Patches report a busy or refused call as such (`ofono-sailfish` 0003,
  `ofono-binder-plugin` 0008 and 0009, `ofono-binder-plugin-ext-qti` 0002, `ofono2mm` 0027);
  `audio-hal-bridge` plays the busy tone. With VoLTE and Wi-Fi calls the network often sends no
  ringback tone while the other side's phone rings. The modem says so (MediaTek: the third string of
  `callInfoIndication` is 0, `ofono-binder-plugin-ext-mtk` 0004; Qualcomm: `onRingbackTone`), oFono
  passes it on as the signal `RingbackTone` of `org.ofono.VoiceCallManager` (`ofono-sailfish` 0007),
  and `audio-hal-bridge` plays the tone (425 Hz, 1 s on, 4 s off).
- **Hands-free in cars.** oFono's HFP gateway plugin is off (`--noplugin=hfp_ag_bluez5`); PipeWire's
  native backend holds the hands-free link (`pocketarch-pipewire-audio`, whose hands-free gateway
  takes the calls from the modem).
- **Standby.** With the display off and no charger, the modem reports only registration failures
  (`ofono-binder-plugin` 0003), see [standby.md](standby.md#the-modem).

### Mobile data

- With two slots oFono picks no SIM for data unless one is chosen. `/etc/ofono/main.conf` sets
  `AutoSelectDataSim=on`; it still waits for an IMSI on every card, and an eUICC without a profile
  has none, so `ofono2mm` 0017 picks the SIM of the modem that connects.
- One SIM at a time carries mobile data (dual SIM, dual standby). Settings > Mobile Network >
  *Data Connection* moves it ([sim.md](sim.md#slots)): Settings disconnects the other SIM and
  connects the chosen one, and `ofono2mm` 0030 moves oFono's data SIM to the SIM being connected
  once the other has given it up, after up to ten seconds. While the other SIM keeps it, the
  connection fails at once with `WrongState`, so two SIMs with mobile data on do not take it from
  each other in turn.
- `plinius-mobile-data` creates the NetworkManager connection of a new SIM once, from the internet
  context oFono provisioned for it, with roaming off, and with mobile data off while another SIM
  has it on. A stamp per SIM (a hash of its ICCID) keeps it from coming back after the user changed
  or deleted it.
- `pocketarch-datawatch` reconnects mobile data that is up but carries nothing.
  `plinius-mobile-firewall` drops new connections from outside on the data interfaces
  (`ccmni*` brought up by NetworkManager); the IMS interface for VoLTE stays open.
- On the Edge 50 Ultra the IPv6 routes a network announces on the modem's own connections, such as
  IMS, are in a routing table of their own, which only Android's services use
  (`ctwo-modem-routes` in `ctwo-device`). They need the default route in it to register with IMS;
  for the phone's own programs it leads nowhere.
- On the Edge 50 Ultra `ctwo-modem-watch` (`ctwo-device`) watches the first half hour after a start:
  a modem that searches for three minutes without finding a network is switched off and on once, as
  airplane mode does, unless a call is up.

### MMS

`mmsd4ofono` speaks to oFono directly: it is the `PushNotificationAgent` for WAP push SMS, uses the
MMS context and offers Chatty mmsd-tng's session bus API (`org.ofono.mms`). `routectld` (root, socket
activated) routes the MMSC's addresses over the MMS context for each transfer, host routes only.
`mmsd-sim-gate` runs mmsd only while the data SIM has MMS switched on in Settings > Mobile Network;
MMS goes over the data SIM. It is of use only with a SIM from a country whose networks still carry
MMS. `tools/mms-standin.py` runs the installed mmsd against a stand-in oFono and MMSC.

## eSIM

The phone has an eUICC in the second slot. An active profile is a normal SIM for the modem. Profiles are managed
with `lpac`, whose oFono backend (patch 0001) sends APDUs through `org.plinius.ofono.EuiccChannel`,
an interface `ofono-sailfish` adds (patch 0001). It opens logical channels only to the ISD-R, one
client at a time, and gives up on a request after 30 s (the card restarts after a profile switch). A
card without applications counts as inserted without errors (`ofono-binder-plugin` 0007).

GNOME Settings > Mobile Network shows eSIM management for a modem whose card is an eUICC
(`pocketarch-gnome-control-center` 0003, `cc-esim-dialog.c`). It runs lpac through pkexec as the system
user `plinius-esim`, the only one besides root that may use the channel; a change to the profiles
asks for the user's PIN. lpac gets the GSMA CI roots and the system's CAs, so it checks the SM-DP+. More on PIN, PUK and profiles: [sim.md](sim.md).

## NFC

- Chip: STMicroelectronics ST54L (kernel driver `st21nfc`), NCI 2.0, AIDL HAL `INfc/default`.
- `nfcd` from Sailfish OS with `nfcd-binder-plugin`. nfcd also offers neard's D-Bus API
  (`org.neard`), so apps written for neard work.
- `libncicore` 0001 polls only passively in reader mode: the controller rejects `RF_DISCOVER_CMD`
  with the active modes, and no tag was ever found.
- The adapter polls only while the display is on, as on Sailfish OS: `plinius-nfc-power` at the start
  of nfcd and the display hook `/usr/lib/plinius/display.d/50-nfc` set `Powered`. Both are in
  `pocketarch-base`, for every phone.
- Tags and cards are read; `pocketarch-nfc-lab` shows their NDEF, memory and APDUs.
- Every program may read what nfcd found on a tag, and read and write a memory tag (NFC Type 2).
  Its lock, raw frames and APDUs are for root and the group `nfc-tags` (nfcd's D-Bus policy, patch
  0001), so no app can speak with a FIDO key or a payment card held to the phone. Two users have
  the group: `pocketarch-fido-nfc`, and `pocketarch-nfc-lab`, as which NFC Lab sends its commands
  after an administrator's PIN, asked once per window. No person's account is in it.
- Card emulation (NFC Type 4) is used by `pocketarch-cardshare` to hand out a contact card.
- The controller has one user at a time. `nfc-hal-bridge` serves `INfc` to Android in the Waydroid
  container while NFC is off for Linux.

## Bluetooth

- `bluebinder` waits for the Bluetooth HAL (AIDL, on the Edge 50 Ultra HIDL 1.1) and passes it to
  BlueZ through `/dev/vhci`. Its patches retry the power-on, initialize the HAL before the vhci
  device exists (the HAL needs up to 10 s at boot) and drop a stray Command Status: the controller answers some failing commands twice,
  and the extra event could abort the kernel's setup of `hci0`.
- **Address.** The HAL cannot read the NVRAM file itself and would make up an address at every
  start. `droid-get-bt-address.sh` sets `persist.service.bdroid.bdaddr` from
  `nvdata/APCFG/APRDEB/BT_Addr` before bluebinder starts.
- The upstream unit allows only `AF_BLUETOOTH`; the package adds `AF_UNIX` for `sd_notify` and
  `CAP_NET_ADMIN` for the power-on retry.
- **Standby.** The Bluetooth core's suspend notifier is skipped by the `plinius-btsuspend` module
  on the Plinius and never registered for vhci on the Edge 50 Ultra (patch 0009 of `ctwo-kernel`;
  [standby.md](standby.md#what-else-has-to-be-in-place)).
- **Voice over SCO** never crosses HCI on this chip: it reaches the application processor as the ALSA
  device BTCVSD, and only the audio HAL codes it. Headset microphones and calls therefore go through
  `audio-hal-bridge` (see [Audio](#bluetooth-headsets)).
- On the Motorola Edge 50 Ultra SCO voice runs through the audio DSP, which reaches the Bluetooth
  chip over SLIMbus. Qualcomm's HAL never answers SCO data sent over HCI: bluebinder then waited
  for the reply at full load until the controller's link timed out, and all of Bluetooth stopped.
  So PipeWire moves no SCO data there (`bluez5.hw-offload-sco`); it opens the link with the vendor
  data path (`bluez5.hw-offload-datapath = 1`), which needs the kernel's codec offload, switched
  on by bluetoothd (`--kernel=a6695ace-…`, `ctwo-device`).
- **The chip's supply on the Edge 50 Ultra** is no rfkill switch (patch 0010 of `ctwo-kernel`).
  Qualcomm's `btpower` driver offers it as a second Bluetooth switch, `bt_power`. Turning Bluetooth
  off in the quick settings blocks every switch of the type and would cut the chip's power under
  the open HAL; Bluetooth then stays off although the quick settings show it on. The HAL turns the
  supply on and off itself, through `/dev/btpower`.
- `mpris-proxy` runs in the session, so play, pause and next from a car or headset reach the players.

### LE Audio and Auracast

The controller takes ISO data over HCI, on the Edge 50 Ultra through version 1.1 of the HIDL HAL
(`bluebinder`'s patch 0004). While audio is shared, and only then, bluetoothd runs with
`-E` and the kernel's experimental ISO socket (`pocketarch-le-audio`), with every experimental
plugin but `bap` left out; starting it ends the Bluetooth connections for a moment. The kernel sets
the ISO broadcaster and sync receiver settings from the LE features and passes a Broadcast Code to
LE Create BIG. `pocketarch-auracast` (`org.plinius.Auracast`) makes the phone an Auracast
broadcast source through WirePlumber's `bap_bcast_source`: LC3, 24 kHz mono or 48 kHz stereo in one
BIS (6.1 creates one BIS per BIG), a new 8-character password at every start unless set public, the
name "PocketArch" for receivers to list, and an end after five minutes of silence. The controller may
refuse a broadcast after some restarts; the daemon notices and starts bluetoothd anew
([auracast.md](auracast.md#whether-it-goes-out)).

## GPS

- `gnss-nmea-bridge` registers a callback with the AIDL `IGnss` (version 3) and writes NMEA to
  `/run/gnss-nmea-bridge/nmea.sock`. Arch's geoclue reads it through `[network-nmea]`, unchanged.
  The receiver runs only while a client is connected.
- GGA and RMC sentences without a real fix are not passed on, so apps see GPS fixes only. Without
  NMEA from the HAL the bridge makes `$GPRMC` and `$GPGGA` from its location callback.
- `91-gps-only.conf` switches off every other geoclue source (IP, Wi-Fi, cell, static, modem). Apps
  get GPS fixes only; the compass adds the heading.
- **EPO.** `mt6878-epo` downloads MediaTek's orbit predictions for `mnld` in the container, which
  cannot fetch them itself (the container has no DNS). It runs as `aid_gps`, every 6 hours
  (24 on a metered connection), switched in Settings > Privacy > Location > Faster GPS Fix. With
  them a fix takes seconds instead of about a minute.
- **XTRA.** On the Motorola Edge 50 Ultra `sm8635-xtra` does the same with Qualcomm's orbit file
  (`xtra3Mgrbeji.bin`, a week of predictions), under the same switch. xtra-daemon in the container
  cannot fetch it: Motorola's system side downloads it on Android (`qccsyshal`), and the Halium image
  lacks it. So Linux downloads the file once a day (every three days on a metered connection) and
  hands it to the modem's GNSS engine over QMI (the LOC service through QRTR, libqmi), with the
  system clock once NTP has set it. An hourly check gives the file again when the engine lost it (a
  modem restart). `ctwo-device` creates the directories `qcc-vendor` waits for, so xtra-daemon
  finds its service and is no longer started again every minute.
- **Engine lock.** The Edge 50 Ultra's modem comes with its GNSS engine locked. `ctwo-gps-unlock`
  gives the location HAL `GPS_LOCK = 4094`: open for the phone's own fixes, locked for those the
  network asks for (SUPL, control plane), which would run past the location switch and the icon.
- `pocketarch-geoclue` reports every location after the first to `GClueSimple`. The location switch
  is `org.gnome.system.location enabled`.
- `furios-gps-contribute` sends Wi-Fi observations with a GPS fix to beaconDB, only when switched on.
- Android apps get `IGnss` version 2 from the bridge, only while location is on for the user
  (`AndroidInUse` of `org.plinius.Gnss` tells Phosh to show the icon).

## Fingerprint

- `biomd` (FuriLabs) talks to the AIDL fingerprint HAL. `biomd-fprintd` offers
  `net.reactivated.Fprint`, so `fprintd` tools and `pam_fprintd` work; `biomd-session` unlocks Phosh
  through logind's `UnlockSession`.
- The sensor is optical, under the display. The HAL captures only after `onPointerDown` and
  `onUiReady`; patch 0002 reads the sensor location from `getSensorProps` and forwards these calls.
  `pocketarch-udfps` draws the target circle over the sensor while biomd enrolls or identifies,
  veils the rest of the screen and raises the backlight while a finger is on it.
- Other patches: the AIDL parcelables' non-null marker (without it no enrollment), waiting up to
  60 s for the HAL, a rejected finger keeps identifying, the states fprintd clients expect, and no
  biometrics before the first PIN or pattern unlock.
- Calls to the HAL's session are asynchronous, one after the other (patch 0013): the HAL's reports are
  synchronous and answered on `biomd`'s main thread, and the Jiiov HAL holds its lock meanwhile, so
  waiting for a call there could block both for good.
- The reader of the Motorola Edge 50 Neo (Jiiov) works through a trusted app of 11 MB.
  Motorola's TEE daemon (`mcDriverDaemon`) loads the trusted apps from `/vendor/app/mcRegistry`, but
  from the small partition `tzapp` if the system's `ro.build.tags` says `test-keys`, as Halium's does.
  The copies in there are cut off and the TEE refuses them, so `vienna-device` sets `release-keys`
  (`halium-prop.halium`).

## Face unlock and the NPU

The APU (MDLA and MVPU) is reached through the vendor's NNAPI support library
`libneuralnetworks_sl_driver_mtk_prebuilt.so` in `/vendor/lib64/mt6878`, loaded through libhybris into
our own process. The NNAPI HAL service of the container stays off.

- `pocketarch-tflite` is TensorFlow Lite with the NNAPI delegate on that library (patch 0001 allows
  the delegate outside Android), then XNNPACK, then TFLite's own kernels. The support library starts
  ArmNN with OpenCL and aborts without the vendor's EGL directories in `HYBRIS_LD_LIBRARY_PATH`. Its
  exit handlers crash, so programs end through `pltfl_exit()`.
- On the Motorola Edge 50 Ultra (Snapdragon 8s Gen 3) the Hexagon NPU is reached through the
  vendor's QNN HTP backend `libQnnHtp.so` in `/vendor/lib64`, also through libhybris, and FastRPC
  (`/dev/adsprpc-smd`; `/dev/adsprpc-smd-secure` for reading the platform's details). Our own
  delegate in `pocketarch-tflite` (`plinius-tflite-qnn.cc`) builds one QNN graph per partition from
  the TFLite nodes (convolutions, pooling, fully connected, element-wise arithmetic, softmax,
  reshape, concatenation, activations, quantize, transpose, mean and a few more) and asks for the
  highest clocks while a model is open. The QNN headers come from Qualcomm's AI Runtime SDK at
  build time; nothing of the SDK is shipped. The vendor's runtime (2.20) computes no float16 on this
  chip, so only quantized models (int8, uint8) go to the NPU and float models stay on the CPU.
  EfficientNet-Lite0 int8 runs entirely on the NPU, about 2300 pictures per second. The accelerator
  `npu` takes MediaTek's APU first, then the HTP.
- `pocketarch-face` (`plinius-faced`, `org.plinius.Face` on the system bus) finds faces with YuNet and
  compares them with SFace on the NPU, from the front camera through libhybris' camera compatibility
  layer. The NPU's devices, the vendor directories and the wait for `mali0` and `apusys` come from
  `mt6878-device` (`plinius-faced.service.d/mt6878.conf`, `71-mt6878-npu.rules`). Without an APU
  (`apusys-rv` in remoteproc) the models run on the CPU through XNNPACK: on the Motorola Edge 50
  Ultra about 34 ms per frame with two threads (YuNet 13 ms, Face Mesh 6 ms, SFace 15 ms). There the
  camera service of the compatibility layer (`minimediaservice`) reads the media profiles for every
  Camera1 client and stops without them; the vendor's `build.prop` names a file the image lacks, so
  `ctwo-device` points `media.settings.xml` at the file of the hardware variant
  (`halium-media-profiles.rc`).
- Templates (no pictures) are in `/var/lib/plinius-face`, root only. Enrolling and switching face
  unlock on need the user's PIN (polkit). It unlocks only after one unlock without it since boot,
  and not after five failed tries. There is no liveness check: a photo may unlock
  ([TECHNICAL.md](../TECHNICAL.md#partly-working)).

## Cameras

Four cameras, all through `camera-hal-bridge`, a user service next to PipeWire:

| HAL ID | Node name | Sensor | Photo size |
|---|---|---|---|
| 0 | Back Camera 64MP | ov64b40 (autofocus) | 4608×3456 |
| 1 | Front Camera 32MP | gc32e1 | 3264×2448 |
| 2 | Back Camera 8MP | gc08a3 | 3264×2448 |
| 3 | Back Camera 2MP Macro | gc02m1 | 1280×960 |

Every sensor mode reads out less than the largest JPEG the HAL offers, so photos take the largest
size up to the readout; larger ones would only be scaled up. These names and sizes hold only where
the HAL offers the largest JPEG of that sensor (9248×6944, 6528×4896, 3264×2448, 1600×1200 for IDs
0–3); the cameras of another phone are named by facing ("Back Camera", "Front Camera",
"Back Camera 2" …) and shoot at the largest JPEG on offer.

- The bridge runs the Camera2 NDK in its own process through libhybris, with a binder thread pool
  (without it no frames arrive and closing a camera aborts the camera service). Each camera is a
  PipeWire node (`hal_camera_<id>`), opened only while it streams; apps find it through the camera
  portal. Frames go out as NV21, 1280×720 by default; 1920×1080 and 3840×2160 where the HAL offers
  them.
- Metadata over 16 KB comes as ashmem, checked against `/dev/ashmem<boot id>`:
  `73-camera-hal-bridge.rules` creates that link and gives the node to the session.
- **Orientation.** Frames are turned upright for portrait from the HAL's sensor orientation; the
  accelerometer adds the hold of the phone as a video transform, which becomes the EXIF orientation.
- **Photos** come from the HAL's capture pipeline through `TakePicture` on `org.plinius.CameraBridge`
  (session bus), only for a client the camera streams to. JPEG quality 88.
  - Noise reduction is MediaTek's multi-frame noise reduction (MFNR, vendor tag
    `com.mediatek.mfnrfeature.mfbmode`, auto by default); the night scene does the same.
  - The HAL's own HDR changes nothing on this phone. With the scene hdr the bridge takes three stills
    at −2, 0 and +2 EV and fuses them itself (`hdr.c`).
  - Tap to focus (`FocusAt`), exposure compensation, white balance and the location in the EXIF
    (`TakePictureWithOptions`).
- The property `Active` tells whether the front camera runs (also when opened past the bridge,
  from the runtime state of its CSI port); Phosh lights the notch.
- `pocketarch-snapshot` uses all of it: real photos, scene and noise reduction, tap to focus, the
  flash button and H.265 videos.
- `60-persistent-v4l.rules` is masked: udev's `v4l_id` opens every video node, and opening the
  camera's imgsys node while the HAL uses it panics the kernel.

## Flashlight

The flash driver (OCP81378, two LEDs) offers only V4L2 flash subdevices, no LED class device, and
Phosh looks for an LED named `*:torch`. `pocketarch-torch` (`plinius-torch`) creates `white:torch`
through uleds (`uleds.ko`, built by `plinius-kmod`, as the kernel's `CONFIG_LEDS_USER` is off) and
turns its 10 levels into the torch current of both subdevices.

- Torch mode only, never flash mode. At most 98.9 mA per LED, the current Volla OS's camera HAL
  gives its torch.
- Off after 15 minutes and before suspend. The driver keeps the LEDs on when the subdevices close,
  also after a crash: `ExecStopPost=plinius-torch --off`, and off at start.
- After every change the daemon sends a `change` uevent, so Phosh's quick setting follows changes
  made by others (`pocketarch-phosh` 0023).
- Snapshot's flash button lights the same LED through logind's `Session.SetBrightness`: a lamp while
  a back camera is shown, or full light shortly before a photo. No high-current flash pulse.

On the Motorola Edge 50 Ultra Qualcomm's flash driver (`leds-qti-flash`) offers LED class devices,
but none lights the torch alone: each channel takes its torch current in mA (`led:torch_N`), and a
switch (`led:switch_N`) lights the channels of its mask. `ctwo-device` starts `plinius-torch` with
`--switch led:switch_2 --channel led:torch_0 --channel led:torch_1`, the channels the camera driver
uses, at the same 98.9 mA cap. Writing 0 detaches an LED's trigger, and the camera driver flashes
through these triggers, so the daemon sets each one back after switching off. Phosh took the first
of these LEDs (`led:flash_0`); with `pocketarch-phosh` 0172 it takes the LED udev marks with
`PHOSH_TORCH=1` first, which `pocketarch-torch` sets on `white:torch`. uleds is built into the
Ultra's kernel (`CONFIG_LEDS_USER=y` in `ctwo-kernel`).

On the Motorola Edge 50 Neo the flash chip (OCP81373, one LED) hangs on MediaTek's flashlight core:
one device, `/dev/flashlight`, whose ioctls take a step from the chip's table of currents. The first
seven steps (23 to 164 mA) are torch mode, any above it flash mode. `vienna-device` starts
`plinius-torch` with `--flashlight --max-current 164000 --levels 7`: one level per step, up to the
current Motorola's camera HAL gives its torch. The daemon reads the last torch step from the core's
`flashlight_capability` and never goes above it. The LED goes off when the device is closed.

## Video decoding and encoding

`mt6878-vdec` adds GStreamer elements of rank primary + 2, which `playbin` picks by itself:
`pliniush264dec`, `pliniush265dec`, `pliniusvp9dec`, `pliniush264enc` and `pliniush265enc`.

- The decoder `mtk-vcodec-dec` is a stateful V4L2 memory-to-memory device that differs from the
  standard: OUTPUT buffers must be dma-bufs, every CAPTURE buffer carries the fd of a metadata
  dma-buf in `reserved2` (−1 for none), HEVC is called `H265`, and the firmware always writes
  MediaTek's compressed HyFBC (N12H), whatever `S_FMT` asks for.
- The MDP turns HyFBC into NV12, through `libdpframework` in libhybris. Only `plinius-vdec-mdpd`
  (socket activated, its own user) may open `/dev/mtk_mdp` and `/dev/mdp_sync`; it converts between
  two dma-bufs a client sends and checks their sizes itself. No client holds up the others: an
  answer that does not fit into a client's socket at once, or a refused request, ends that
  connection, and with all 16 places taken a new connection replaces the one idle the longest of the
  program that holds the most (the plugin connects again then). The decoder runs in the app (group `video`).
- The result is bit-exact against FFmpeg's software decoder.
- The encoder `mtk-vcodec-enc` takes raw frames from dma-bufs of the `mtk_mm` heap. H.264 High up to
  level 5.1, H.265 Main only; up to 3840×2160. H.264 bit rates follow Android's camcorder profiles
  of this phone, H.265 takes half of them.

On the Motorola Edge 50 Ultra `sm8635-vidc` does this with Qualcomm's `msm_vidc` (`/dev/video32`
decodes, `/dev/video33` encodes): `vidch264dec`, `vidch265dec`, `vidcvp9dec`, `vidcav1dec`,
`vidch264enc` and `vidch265enc`, also of rank primary + 2.

- The driver has no memory of its own: it neither maps nor exports buffers and takes only dma-bufs
  the program brings along, here from the system heap. GStreamer's own `v4l2` codecs register for
  the driver but fail on that, so `60-sm8635-vidc.conf` takes them out of the choice.
- Pictures come as plain NV12, or P010 with 10 bits, and go downstream without a copy when it reads
  their layout from the video meta. H.264, H.265 (8 and 10 bits), VP9 and AV1 are bit-exact against
  FFmpeg's software decoders. Interlaced video is refused and left to the software.
- The encoder makes H.264 in High, or in Main or Baseline and at the level that downstream asks for
  (Schwupp's screen casts), and H.265 in Main, up to 4096×4096.
- Firefox decodes in its own process without GStreamer and does not use either package.

## Audio

The vendor's legacy HAL `audio.primary.mediatek.so` runs inside `audio-hal-bridge`, a user service
next to PipeWire, through libhybris.

- It loads only in the vendor linker namespace (`HYBRIS_USE_VENDOR_NAMESPACE=1`, VNDK first in the
  path; drop-in of `pocketarch-base`). The user needs the groups `aid_audio` and `aid_media`.
- The HAL paces both directions: a thread per direction blocks in its `write()`/`read()` and drives
  the PipeWire graph, one cycle per HAL block. A stream without a client goes to standby, which
  switches its amplifier or microphone path off.
- While the output plays, the bridge keeps the phone from suspending ([standby.md](standby.md#sound)).
- The user sees only the built-in devices: sinks **Speaker** and **Earpiece**, source
  **Microphone**, and **Headphones** while something is plugged in. All sinks feed the HAL's one
  output; it goes to the earpiece only while the earpiece sink plays alone.
- The raw ALSA card is hidden (`50-plinius-audio.conf`); it works only under the HAL's control.
- Amplifiers: Awinic AW87565 (`aw87xxx`), one for the earpiece and one for the speaker; the
  speaker path plays on both.
- WirePlumber: a new Bluetooth or USB device becomes the default (`plinius/new-device-default.lua`);
  ringtones, alarms and notifications never go to the earpiece (`alerts-to-speaker.lua`); volumes per
  role (`55-plinius-media-roles.conf`).
- `pocketarch-callfocus` pauses players while a call rings or runs and resumes them afterwards.

### Sound processing of the speaker

The bridge puts music and videos through a sound processing on their way to the speaker
(`enhance.c`): they get fuller, and quiet passages louder. On the Motorola phones it is the vendor's
Dolby effect with the tuning for these speakers (`soundfx/libswdap.so`, an Android audio effect), on
the Plinius, whose firmware brings none, a filter of our own (`speaker-filter.c`).

- Only media on the speaker: with a ringtone, an alarm, a notification or a call in the mix, on
  headphones, over Bluetooth and on the earpiece the sound stays as it is.
- Dolby's effect gets its tuning over binder from the vendor's service (`vendor.dolby.dms.IDms`), so
  the bridge runs a binder thread pool and waits for that service after its start.
- Our filter is an equalizer, harmonics of the bass the speaker cannot play, two bands evened out in
  level and a limiter. Its values are per phone, by Android's code name (`ro.product.vendor.device`);
  a phone without values there and without Dolby plays as it is.
- Both even out loudness and would undo the volume slider. The bridge therefore takes the volume of
  the output and of the media role off before them and puts it on again behind them.
- Dolby delays the sound by 1216 frames (25 ms), our filter by 96 (2 ms); the node tells PipeWire, so
  videos stay in sync.
- Settings > Sound > Enhanced Sound (`org.pocketarch.sound enhance-speaker`, on by default) switches
  it while the sound plays; off, neither is run at all. The row shows while the bridge keeps
  `$XDG_RUNTIME_DIR/audio-hal-bridge-enhances`, on a phone with a processing.
- If Dolby's effect fails, the sound goes on without it. If the bridge ended in it, it stays off until
  the next login (`$XDG_RUNTIME_DIR/audio-hal-bridge-enhance`).

### Calls

The voice of a mobile call runs inside the device between modem and codec, past PipeWire. The HAL
only has to be in call mode and routed. `audio-hal-bridge` serves callaudiod's D-Bus API
(`org.mobian_project.CallAudio`: `SelectMode`, `EnableSpeaker`, `MuteMic`), which GNOME Calls uses;
`pocketarch-base` makes every activation of that name start the bridge.

- On Qualcomm the HAL (AudioReach) also has to know the call's state: without it a call connects
  but stays silent both ways. qcril sends it as parameters (`vsid=…;call_state=2` when a call
  becomes active, `call_state=1` when it ends) to whoever registers with
  `vendor.qti.hardware.radio.am.IQcRilAudio/slotN`, on Android QtiTelephony. The bridge registers
  there itself (`qcril-audio.c`) and hands them to its HAL; it looks for qcril for two minutes after
  its start, again whenever a call starts to ring or call mode begins, and after qcril went away
  until it is back.
- That HAL also takes no `routing=` parameter on its streams (it answers 0 and does nothing): it
  routes only through audio patches (`create_audio_patch`), as Android's audio policy makes them,
  and the output's patch in call mode is where it starts the call's voice path
  (`AudioVoice::RouteStream`). So on the "QTI Audio HAL" the bridge routes its streams with patches,
  a new one only when the device or call mode changes (in a call each one switches the call's
  devices anew); MediaTek's HAL keeps the parameter.
- The call volume is MediaTek's speech downlink gain (`set_voice_volume`), 7 steps, stored in
  `~/.local/state/audio-hal-bridge/call-volume` (step 6 by default). During a call the volume keys
  change it a whole step at a time.
- After a call the bridge opens its input again: the HAL counts the pauses of `setMode()` unevenly,
  and its input stream stays silent otherwise.
- The sounds of a call (ringback, busy, connected, end) are mixed into the output as loud as the
  call: the volume slider spans 24 dB for them, so they stay audible at its lower end. The ringback
  and the busy tone play with feedbackd's profile "silent", too.

### Bluetooth headsets

Music goes to the headset's A2DP sink in PipeWire, without the HAL. Its microphone and the voice of a
call go over SCO, which reaches the HAL only (BTCVSD). So the bridge offers the headset's microphone
as a source of its own, switches the headset to hands-free while it is used, holds the SCO link with
a silent stream and reopens both HAL streams on the SCO devices (`bt_wbs=on` for mSBC). Ringing is
in-band. WirePlumber's own switch to the headset profile is off, and playback meant for the headset
while it is in hands-free goes to the bridge (`sco-to-hal.lua`).

No dummy call while the modem has one: PipeWire's gateway announces a call (`+CIEV: 2,1`) whenever
the SCO link comes up, so that headsets play the audio. With in-band ringing the link comes up while
the call rings, and the headset's button then hung up (`AT+CHUP`) instead of answering. Patch 0006 of
`pocketarch-pipewire-audio` leaves that dummy out while a call rings, is dialed or runs, and a dummy
already announced gives way to the real call.

On the Motorola Edge 50 Ultra the HAL plays and records the headset's voice through the audio DSP
(see [Bluetooth](#bluetooth)). PipeWire opens the SCO link only while the device's
`bluetoothOffloadActive` is set; WirePlumber's own hook for that never fires (its loopback nodes
keep the Bluetooth nodes' names), so `ctwo/sco-offload.lua` sets it while the headset's hands-free
nodes run. It asks the nodes there are at each change and remembers none: a node that goes away while
it runs reports nothing usable, and PipeWire gives the link back itself with the profile. Qualcomm's HAL also needs the SCO devices connected (`connect=` on the HAL for
`OUT_BLUETOOTH_SCO` and `IN_BLUETOOTH_SCO_HEADSET`, "BT device 7 not connected" without it), which
the bridge sends when hands-free starts and undoes when it ends. WirePlumber's loopback for the
headset's microphone records from the bridge's headset input: the bridge knows it by its link
group in the node's full properties (the registry leaves it out), so it is no recording that keeps
the headset in hands-free after a call.

A headset keeps a volume of its own for hands-free (`AT+VGS`), apart from its music volume. While the
bridge carries its voice, that volume is the call channel ("Calls" among the sliders next to the
volume keys): the headset takes the slider when hands-free starts and with every change of it, and
a change on the headset (its buttons, or the volume keys) moves the slider. The bridge sets it on
the device's output route and saves it, so WirePlumber restores no older one. The modem's voice
then goes to the headset at full level, as Android does for SCO. This covers calls and everything
else in hands-free, such as the assistant's answers.

### Echo cancellation in apps

While the microphone feeds a stream with the role Communication or Phone, or a process that also
plays, the bridge cancels the echo with WebRTC's AEC3 (`aec.cpp`). The reference is the exact mix it
hands to the HAL. On the speaker the earpiece's amplifier is off and the upper microphone is used
during such a conversation. The vendor's VoIP path through the legacy HAL cancels nothing.

### FM radio

The tuner (`/dev/fm`, MediaTek connsys) is switched and tuned by the app that plays it (Emilia). Its
sound reaches the audio front end over I2S, and the bridge offers it as the source "FM Radio" (a HAL
input on `AUDIO_DEVICE_IN_FM_TUNER`). The cable of wired headphones is the antenna.

## Headphones

There is no jack: analog headphones use USB-C. The kernel reports them on the input device
"… Headset Jack" (`SW_HEADPHONE_INSERT`, `SW_MICROPHONE_INSERT`, `SW_LINEOUT_INSERT`), and headset
keys arrive there as normal keys. `audio-hal-bridge` follows the switches, tells the HAL of the plug
(`connect=`, without it the HAL opens no PCM) and adds the Headphones sink. While something is
plugged in, all output goes to it. USB audio devices work through `snd-usb-audio`.

## Vibration

The Awinic haptics driver (aw86927) creates the force-feedback device `aw-haptic-hv`, which
feedbackd cannot use: it plays only `FF_CONSTANT` and waveform ids. `vibrator-ff-bridge` offers
feedbackd a uinput force-feedback device (tagged `FEEDBACKD_TYPE=vibra`) and plays every effect as
`FF_CONSTANT` on the vendor device, the strength through `FF_GAIN`. Pulses under 20 ms become a
20 ms tap at full strength, longer ones start at 40 %. Without the vendor device it falls back to
`/sys/class/leds/vibrator` or the AIDL `IVibrator`. The driver needs `haptic_ram.bin`; without it
nothing vibrates. Android in Waydroid gets `IVibrator` version 2 from the same bridge.

The Edge 50 Neo's motor hangs on a FourSemi driver (fs3001), whose force-feedback device is called
`fshaptic` and is driven the same way. Its AIDL `IVibrator` is no fallback: it reports success, but
finds no motor.

## Sensors

The sensors sit on the sensor hub (SCP) and are reached only through the AIDL `ISensors` HAL;
iio-sensor-proxy finds nothing and is masked. `sensor-proxy-bridge` initializes the HAL with two fast
message queues and offers iio-sensor-proxy's D-Bus API (`net.hadess.SensorProxy`), so Phosh and GNOME
stay unchanged. A sensor runs only while a client claims it.

| Sensor | Use |
|---|---|
| accelerometer | screen rotation (settle time set in Settings > Display), camera orientation |
| light (behind the panel) | automatic brightness (Phosh) |
| proximity (wakeup sensor) | display off in calls, no wake-up in a pocket |
| geomagnetic rotation vector | compass heading (geoclue); follows a turn at once |
| pick-up gesture (wakeup sensor) | `pocketarch-wake` (Tilt, Brighten When Picked Up, Phosh's glance at the clock on a panel that cannot doze) |
| step counter | `pocketarch-steps`, counted on the hub also while the phone sleeps (Settings > Health > Steps) |
| gravity, linear acceleration, rotation vectors | `/net/hadess/SensorProxy/Gravity` for `pocketarch-ambient` and 360° views |
| SAR (Awinic AW963xx, Plinius) | `plinius-sar`, [mediatek-radio-extension.md](mediatek-radio-extension.md#sar) |
| SAR (Semtech SX937x, Edge 50 Neo) | `mt6878-wlan-sar`, [below](#transmit-power-of-the-wi-fi-near-the-body) |

The step counter's signal goes only to those who claimed it. Android in Waydroid gets `ISensors`
version 1 from the same bridge.

On the Motorola Edge 50 Ultra the bridge serves two more users:

- **Transmit power near the body.** Qualcomm's RIL lowers it by itself there: `libmdmcutback` in
  `qcrilNrd` reads the proximity sensors and Motorola's CapSense through Android's sensor manager,
  whose name Halium's `minimediaservice` holds with an empty list (cameras and GNSS need it to be
  there). The bridge offers the same interface as `ISensorManager/modem`
  (`MODEM_SENSOR_MANAGER=modem`), only to the radio's user and only with these sensors, and
  `libpocketarch_modem_sensors.so` of `ctwo-device`, preloaded into the RIL, asks for that name.
  `audio-hal-bridge` tells the RIL over `/dev/socket/cutback` when the earpiece plays, as Motorola's
  audio server does.
- **Pick-up.** The phone has Motorola's gesture `com.motorola.sensor.ltv` in place of Android's
  pick-up type; the bridge offers it as the same `PickUp`.

The light sensor's firmware subtracts the panel's own light and needs the colour shown over it.
`pocketarch-phoc` (patch 0034) reads that part of the screen, and `pocketarch-backlight-wake` writes
the colour to `/sys/kernel/pix_manager/als_color`; the driver forgets it each time the display goes
off.

### Transmit power of the Wi-Fi near the body

On the Motorola Edge 50 Neo `mt6878-wlan-sar` lowers the Wi-Fi's transmit power while somebody holds
or wears the phone. Motorola measured stages for it, which the Wi-Fi driver loads from
`txpowerctrl*.cfg` next to its firmware (lines `MySAR;<stage>;…`, limits per band in steps of
0.5 dB); on Android an app of Motorola selects the stage. The service follows that app's rule
and tells the driver over its private ioctl (`set_pwr_ctrl MySAR <stage>`):

| Situation | Wi-Fi alone | Mobile radio transmits too |
|---|---|---|
| nobody near | 0 (no limit by stages) | 1 |
| hand at the Wi-Fi antennas (`Moto CapSense Ch3`) | 3 | 5 |
| body at the lower end (`Moto CapSense Ch0`) | 13 | 15 |
| call | 9 | 11 |
| hotspot, unless a body is at the lower end | – | 7 |

- In countries with the FCC's limits (`FccCountries`, from the network's country code) the stage is
  50 higher. The mobile radio counts while it carries the phone's connection or a call; a call over
  Wi-Fi does not count. With the phone's connection over mobile data the Wi-Fi is taken for a
  hotspot; outside of the FCC's countries Motorola sets no limit in that stage.
- What the service does not know it takes as the lower power: a call gets the lower of the stages
  for the ear and for the hand, a sensor that is off or missing counts as somebody near. On a
  charger Motorola's app lifts the limit, this service does not.
- The driver reports no error for a stage it does not know and drops the one it had. The service
  therefore ends when one of the stages it uses is missing in the table.
- The power goes down at once, and up after `RaiseDelayMs`. The sensors stay on: switching one on
  calibrates it to what is near at that moment. In standby their driver puts them to sleep.
- Motorola's thresholds (`Semtech,reg-init` in the device tree) are low: a table the phone lies on
  counts as near as well, and the driver's value does not tell it from a hand.
- `mt6878-wlan-sar --stage N` applies a stage once; `/etc/mt6878-wlan-sar.conf` has the settings.

The Plinius has the same Wi-Fi driver, but its firmware has no such table, so there is no stage to
select. It keeps to its SAR values at full power
([mediatek-radio-extension.md](mediatek-radio-extension.md#sar)).

## Touch screen

FocalTech FT3681 on SPI (`focaltech_ft3681_spi`). `pocketarch-wake` (`org.plinius.Wake`, switches in
Settings > Display) uses its sysfs files:

- **Double tap.** With `fts_gesture_mode` = 1 the chip stays in gesture mode while the display is
  off and wakes the SoC. The driver reports a double tap only by setting `double_tap_pressed`
  (`sysfs_notify`), not as an input event. The daemon then sends `KEY_WAKEUP` from a uinput device:
  phoc takes every key as activity, logind and Phosh ignore this one. Not `KEY_POWER`, which Phosh
  toggles.
- **Tilt and Brighten When Picked Up** use the sensor hub's pick-up gesture. Nothing wakes while the
  proximity sensor is covered.
- **Glove mode** (Higher Sensitivity) writes `fts_glove_mode`, again each time the display comes on.
- The driver logs every touch with its coordinates at its default log level; a udev rule (and the
  ramdisk for the password prompt) sets `fts_log_level` to 0.
- The driver registers a pen input (`fts_ts,pen`) on which no pen reports anything; a udev rule
  makes libinput ignore it and keeps it off Graphics Tablets.

On the Motorola Edge 50 Ultra and Edge 50 Neo Motorola's touch driver `touchscreen_mmi` puts the
chip into gesture mode when the display goes off only if a gesture is switched on in
`/sys/class/touchscreen/primary/gesture`; otherwise the chip sleeps. The file takes the gesture
code as a decimal number: 49 (`0x31`) switches double tap on, 48 (`0x30`) off. Read, it gives the
gestures the panel supports in hex (`07`, double tap is `0x04`). The double tap arrives as
`BTN_TRIGGER_HAPPY6` on the input device `double-tap`, which nothing else reads (single tap and zero
tap arrive there as `BTN_TRIGGER_HAPPY3` to `5`). The vendor's `init.mmi.overlay.rc` gives the
switch to the user system at boot; `halium-powershare.rc` of `ctwo-device` and
`halium-touch-gesture.rc` of `vienna-device` hand it back to root at `sys.boot_completed`.
`pocketarch-wake` offers no glove mode there. On the Neo Motorola's sensors HAL in the container opens
`double-tap` too and grabs it (`EVIOCGRAB`), which kept every double tap from `pocketarch-wake`;
`halium-touch-gesture.rc` makes the device root's own in the container, which has a `/dev` of its
own, before the HAL starts, and the HAL goes without that sensor. On the host
`72-vienna-double-tap.rules` keeps it from the session, as udev takes it for a game controller.

## Keys

| Key | Device | Code | Handled by |
|---|---|---|---|
| Power | `mtk-pmic-keys` | `KEY_POWER` | Phosh; logind only for a long press (`HandlePowerKeyLongPress=poweroff`) |
| Volume down / up | `mtk-pmic-keys` / `gpio-keys` | `KEY_VOLUMEDOWN` / `KEY_VOLUMEUP` | Phosh |
| Assistant button | `gpio-keys` | `KEY_ASSISTANT` | `pocketarch-assist`: short, double and long press, actions set in Settings > Assistant Button. Programs of the session may read the node but not write to it (`72-plinius-input-session.rules`): what is written to it counts as a key press for everyone |
| Hall sensor (flip cover) | `gpio-keys` | `KEY_F2` → `KEY_MACRO1` | `61-plinius-keys.hwdb` (no app sees it, phoc does not wake); `pocketarch-assist` blanks or wakes the screen |

There is no notification LED.

## Display and brightness

phoc drives the panel (`card0-DSI-1`) through KMS; Android's composer stays off. The always-on
display and the panel's doze mode: [standby.md](standby.md#always-on-display).

- The panel brightness is only the LED class device `lcd-backlight` (`CONFIG_BACKLIGHT_LED` is off),
  and Phosh looks only for a backlight class device. The `plinius-backlight` module (from
  `plinius-kmod` for UT's kernel, from `plinius-kernel` for ours) registers one of type `platform`
  and forwards its brightness: 0…255 on LED values from 4 up, so 0 is the dimmest visible level and
  never off. It loads before `sysinit.target`, because Phosh looks for the device only when it starts.
- The panel driver leaves the backlight dark when the display comes back from off.
  `pocketarch-backlight-wake` watches the connector's `dpms` and sets the LED again; it also runs the
  display hooks in `/usr/lib/plinius/display.d` with `on` or `off`.
- On the Edge 50 Ultra (`panel0-backlight`, 0…16248) the levels from 14057 up are the panel's mode for
  sunlight. A udev rule of `ctwo-device` tells Phosh the levels of normal use, 647 to 14056
  (`POCKETARCH_BACKLIGHT_MIN` and `_MAX`, `pocketarch-phosh` 0196): the slider covers these, evenly
  for the eye, and only auto brightness goes above, in sunlight (from 2000 lux on, until it falls
  below 1000). Motorola's light sensor service takes the panel's own light off its readings only up
  to 14056. The same rule tells how bright auto brightness is at which light
  (`POCKETARCH_BACKLIGHT_AUTO`, 0199), indoors as in Motorola's own table: Phosh's usual shares of the
  slider gave this panel 12 to 34 nits at 36 lux instead of about 80.
- `plinius-kmod` is built against exactly one kernel release: its symbol CRCs come from the kernel
  image (`tools/kernel-crcs.py`), and the build checks the shared structures against the kernel's
  BTF (`tools/kernel-abi.py`).

## Wi-Fi

- Driver `wlan_drv_gen4m_6878` (CONNAC2) from `/android/vendor_dlkm/lib/modules`, with `cfg80211`
  and `mac80211` from there. The container's `wlan_assistant` hands the NVRAM data to the driver
  through `/dev/wmtWifi`; without it there is no calibration and no fixed MAC address.
- `plinius-wlan.service` waits for `vendor.service.nvram_init=Ready`, loads the modules, waits for
  `vendor.mtk.nvram.ready` (restarting `wlan_assistant` once if needed), then writes `C` and `P` to
  `/dev/wmtWifi`: the concurrent mode with `wlan0` (client), `p2p0` and `ap0`. It also lowers the
  driver's log level and hands `wlan0` to NetworkManager again.
- NetworkManager leaves `p2p*` and `usb0` alone, uses Wake on WLAN on `wlan0`
  (`wifi.wake-on-wlan=2`) and no random MAC per scan on `ap0` (`50-plinius-nm.conf`). The driver's
  suspend mode is switched with the display by `plinius-mce` ([standby.md](standby.md#wi-fi)).
- wpa_supplicant runs in a sandbox (`pocketarch-wpa_supplicant`, [service-sandboxes.md](service-sandboxes.md)).

### Wi-Fi Direct

- Schwupp mirrors to Miracast receivers over Wi-Fi Direct, which NetworkManager runs: the P2P
  device it makes for `wlan0` (`p2p-dev-wlan0`) searches, and a group it forms gets an interface
  of its own. `50-plinius-nm.conf` leaves `p2p*` alone on every phone; each phone frees these two
  (`60-ctwo-wifi-direct.conf` of `ctwo-device`, `60-plinius-wifi-direct.conf` of
  `mt6878-device`). Neither phone's driver offers a P2P-device role (`iw phy`), so wpa_supplicant
  cannot make a P2P device of its own.
- On the Motorola Edge 50 Ultra the search runs on `wlan0` itself. `p2p0`, the P2P interface of
  Qualcomm's driver that Android's wpa_supplicant uses, stays unmanaged. NetworkManager's own
  Wi-Fi scans share `wlan0` with the search; patch 0012 of `pocketarch-wpa_supplicant` keeps one
  that is requested during a P2P scan from blocking the radio for both. P2P sends from the address
  of `wlan0`, which NetworkManager changes when it connects; patch 0013 lets P2P follow. The
  firmware sometimes cuts a scan short; while the phone looks for the group it has agreed on with a
  TV, patch 0014 uses what such a scan found and keeps looking.
- On the Plinius a search on `wlan0` left the driver scanning on channel 6 only, until a reboot.
  Android keeps P2P off on `wlan0` (`p2p_disabled=1`) and runs it on `p2p0`, the P2P interface of
  MediaTek's driver; wpa_supplicant does the same here. `-n wlan0:p2p0` (patch 0011 of
  `pocketarch-wpa_supplicant`) makes `p2p0` the P2P device of `wlan0`, switched to client mode as
  on Android, with the values of Android's `p2p_supplicant_overlay.conf`
  (`/usr/lib/plinius/wpa_supplicant-p2p0.conf`, read by `-m`), and no other interface does P2P
  (`wpa_supplicant.service.d/60-plinius-wifi-direct.conf`). NetworkManager talks to `wlan0`'s object
  as before: wpa_supplicant hands it the peers and groups of `p2p0`. `p2p0` itself and the P2P
  device NetworkManager makes for `ap0` stay unmanaged. A group gets an interface of its own
  (`p2p-p2p0-0`), next to `wlan0`, `ap0` and `p2p0`, as on Android.

## Hotspot

- `wlan0` cannot become an access point (no free P2P role); the hotspot runs on `ap0`, as on
  Android, next to the client connection. `ap0` cannot scan.
- `pocketarch-phosh` 0011 and `pocketarch-gnome-control-center` 0020 start the hotspot on `ap0` and
  never take it for the Wi-Fi device. They pick channel 1, 6 or 11: the driver manages its
  regulatory domain itself and offers 12 and 13, on which many stations do not see the hotspot.
- The driver rejects stations that associate with PSK-SHA256 (status 43). NetworkManager sets
  `wifi-sec.pmf=1` for `ap0`, and `pocketarch-wpa_supplicant` offers no PSK-SHA256 without PMF:
  plain WPA2-PSK.
- NAT and firewall of the hotspot go through `iptables-legacy` (NetworkManager's
  `firewall-backend=iptables`), as all of the phone's own rules
  ([security.md](security.md#nf_tables)), and dnsmasq does DHCP. The uplink is the default route, Wi-Fi or mobile data.

## USB

### Functions for a computer

`pocketarch-usb` (`plinius-usb`, `org.plinius.Usb` on the system bus) builds the configfs gadget
`plinius` on the `mtu3` controller anew for every change; Android's USB gadget HAL stays off. The USB
quick setting and Settings > USB choose:

| Function | How |
|---|---|
| none | charging only, the gadget is unbound |
| File Sharing (`mtp`) | the home folder over MTP, `umtprd` on FunctionFS (`umtp-responder`) |
| Network (`ncm`) | NCM with a fixed address for the phone and DHCP for the computer (`40-plinius-usb.network`); IPv4 only: the phone takes no Router Advertisement from the other end, which could otherwise lead its IPv6 traffic over the cable; no RNDIS |
| Internet (`gateway`) | NCM plus NAT through the phone's connection, dnsmasq as DNS |
| Webcam (`webcam`) | UVC with MJPEG; `plinius-usb-webcam` in the session streams the chosen camera into it |

- A computer counts as attached when the charger detection sees SDP or CDP on a USB supply, or the
  UDC is configured. A USB PD partner that charger detection cannot tell apart (the Edge 50 Ultra
  reports a computer's port as `USB_PD` like a wall charger's) is asked once per plug-in, while the
  phone takes power from it as the USB device: the gadget is bound for 4 s, with NCM when
  `NetworkOnConnect` is on (it then stays) or else a serial port, and only a computer configures it.
  Functions are switched on only by the user of the unlocked session on seat0 or
  by root; switching off always works. Unplugging resets everything; `NetworkOnConnect` brings NCM
  up at every plug-in.
- File sharing and the webcam do not run together. `f_uvc` keeps the whole gadget off the bus until
  the webcam's node is opened, so the service removes the webcam again when its helper does not open
  it within 5 s. The kernel's `f_uvc` queues the data stage of a control request at once, as
  `mtu3` needs.
- The gadget directory is never removed, only its functions.

### Devices on the phone

USB host mode needs no HAL: Type-C role switching, xHCI, storage, HID and audio are in the kernel.
"Enabled" off in Settings > USB keeps new devices out (`authorized_default`). Smart cards and the
smart card part of security keys use `ccid` with `pcscd`, started through its socket; FIDO keys use
`hidraw`. Which app may use a security key or a USB camera is set per app
([confinement.md](confinement.md)).

`SetPowerRole` asks a USB Power Delivery partner for a power role swap, so the phone powers it; the
phone stops at 10 % battery.

### Pogo pins (Plinius Plus)

The pogo pins share the one USB controller with USB-C. The driver `mtk_pogo_usb` reports its state
in `/sys/usb/pogo_state` and, with both attached, takes the pogo pins after 10 s unless told
otherwise. When a pogo accessory meets a computer or a powered device on USB-C, `plinius-usb` asks
which port stays active (`PortQuestion`, `ChoosePort`, shown by `plinius-usb-prompt`); a wall charger
is no reason to ask. The decisions are in `pogo-port.h`, tested by `test-pogo-port.c`.

## Charging and battery

- Charger MT6375; Qi chip MT5706, which receives and sends. Power supplies: `primary_chg`,
  `battery`, the fuel gauge `mtk-gauge` and `wpc` for Qi.
- UPower took `mtk-gauge` (type Unknown, `online=1`) for a power adapter that is always connected.
  `plinius-upower-gauge.service` removes the permission bits of its `online` before upowerd starts.
- The kernel has no `charge_control_end_threshold`. `plinius-charge` (`org.plinius.Charge`,
  Settings > Power) does it itself:
  - **Limit:** stops charging at 80 % and starts again at 75 % through
    `/sys/devices/platform/charger/cmd_charge_disable`; the phone runs from USB meanwhile. Allowed
    again when the service stops.
  - **Fast charging:** `user_fast_charge_enabled` of the same driver.
  - **Battery Share:** reverse Qi charging through `enabletx` of the Qi chip, off at every start and
    at 30 %. LineageOS' powershare HAL stays off, so nothing else writes it.
- On the Motorola Edge 50 Ultra `plinius-charge` uses Motorola's switches on Qualcomm's battery
  charger (`soc:qcom,pmic_glink:qcom,battery_charger`). The limit goes through
  `force_charging_disable` of `mmi_charger` (its vote `MMI_USER`); the file can only be written, so
  its state is never read back. Battery Share goes through `tx_mode` of `qti_glink_charger`, which
  the charger firmware carries out and can end by itself; it then notifies `tx_mode`, and the
  service switches off as well. Motorola's own limit (`qpnp_adaptive_charge`) stays unused: in its
  manual mode it cuts the charger off at the limit, so the phone would run from the battery.
  `ctwo-device` keeps Motorola's powershare HAL off and gives `tx_mode` to root
  (`halium-powershare.rc`). There is no fast charging switch. The charger's directory appears only
  seconds after the service starts, so the unit's `ReadWritePaths` names its parent.
- The Motorola Edge 50 Neo has MediaTek's driver without `cmd_charge_disable`. The limit goes through
  `/proc/mtk_battery_cmd/current_cmd` (`0 1` stops charging, `0 0` allows it; the phone runs from USB
  meanwhile). It has no reverse and no fast charging switch.
- Anyone may read the options; changing them needs root or polkit's `org.plinius.charge.set`,
  which only the user of the active session has, without a question. Another account and a system
  service cannot switch them.
- `charge_counter` is derived from the percentage, no real coulomb counter
  ([standby.md](standby.md#battery-readings)).
- Android in Waydroid reads the battery through `health-hal-bridge`, which passes `IHealth` calls to
  the vendor HAL.
- `pocketarch-energy` estimates the battery use per app from processor time and the energy model.

## Power hints

The vendor serves `android.hardware.power.IPower` (AIDL version 4). Its LAUNCH scenario raises the
minimum clock of both CPU clusters, the DRAM operating point and the foreground's uclamp.
`pocketarch-powerhint` sets `Mode::LAUNCH` when an app starts, seen as a new `app-*.scope` or
`app-*.slice` in a user's `app.slice` (inotify), and limits how long starts in a row keep it on.
Loading GTK 4 and libadwaita, as an app does when it starts, takes about a fifth less with it.

## Power profiles

GNOME Settings (Battery › Power Options) offers Power Saver, Balanced and Performance through
power-profiles-daemon's D-Bus interface (`org.freedesktop.UPower.PowerProfiles`), served by
`pocketarch-power-profiles` from `pocketarch-powerhint`. What a profile does comes from the device
package: files in `/usr/share/pocketarch-power-profiles/` name Android system properties per profile,
set through the container's property service; a property one profile names goes back to the
vendor's default (empty) in the others. Power Saver and Balanced are always offered, Performance only
where a device file fills it in. The Plinius has none, so it offers two profiles that switch nothing
on the phone; apps and the automatic power saver of gsd-power still follow them.

While Power Saver is on, by hand or automatically at a low battery, `pocketarch-power-saver` (a
service of the user's session, also in `pocketarch-powerhint`) switches off what the same page
lists under "While Saving Power", and puts it back afterwards:

| Switch | Default | What happens |
|---|---|---|
| Turn Off Always-On Display | on | `org.plinius.display always-on-display` |
| Turn Off Animated Background | on | effect, video and 360° photo of `org.plinius.ambient` |
| Limit Refresh Rate to 60 Hz | off | the built-in display's mode, through Phosh's DisplayConfig; Phosh refuses it while locked, so it follows at the unlock |
| LTE Instead of 5G | off | the modem's allowed modes, through ModemManager; never during a call, mobile data drops out briefly |

A switch shows only where the phone has something to switch. What was set before is kept in
`~/.local/state/pocketarch/power-saver` and survives a restart; what the user changes meanwhile
stays as they set it.

On the Motorola Edge 50 Ultra (`ctwo-device`), Performance sets `vendor.thermal.mode=perf`.
Motorola's thermal-engine then throttles from 45 °C (CPU) and 48 °C (GPU) on the back instead of
38 °C; the shutdown at 68 °C stays. Measured: one core about 31 % faster, the GPU 36 to 50 %.

Apps may hold a profile while they need it, as with power-profiles-daemon: the benchmark app holds
Performance while it measures. A held Power Saver wins over a held Performance; a hold ends when its
app releases it or leaves the bus, or when the user picks a profile. An app has at most four holds
and all apps together at most 32; picking a profile and holding one are allowed to the active
session (polkit), asked without stopping the service. Changes of the holds are announced together,
at most ten times a second. Only the user's pick is kept across restarts. When the service stops,
the properties go back to the vendor's defaults; when the container restarts, they are set again.

The vendor's init scripts pin CPU and memory clocks to their maximum until `sys.boot_completed`;
`lxc-android-halium` sets that property once the display manager runs.

## IR transmitter

The device tree and the vendor module `mtk_irtx_pwm` provide an IR transmitter (`/dev/lirc0`), but
no IR LED is fitted. Nothing uses it.

## TEE

The secure world runs Trustonic Kinibi next to MediaTek's GenieZone hypervisor and its Trusty-based
TEE; the versions are in Settings > System > Hardware. Fingerprint, KeyMint and Gatekeeper reach their
trusted apps through the HALs in the container. During the first minutes after each boot the kernel
logs `Trustonic TEE: ERROR -2 mcp_cmd: open session: res 2` every few seconds: the firmware asks for a
trusted app that the vendor image does not contain. It is harmless and stops by itself.

## Standby and alarms

Suspend, wake-up sources (modem, Wi-Fi, RTC, double tap, charger), the always-on display, alarms
from GNOME Clocks and battery figures: [standby.md](standby.md).

## Android apps

Android in the Waydroid container (`pocketarch-waydroid`) gets the hardware through the same bridges,
served on `/dev/anbox-binder`. Each bridge stays the only client of the vendor HAL and accepts calls
only from Android's system UIDs.

| Bridge | Serves Android |
|---|---|
| `sensor-proxy-bridge` | `ISensors` v1 |
| `gnss-nmea-bridge` | `IGnss` v2, only while location is on |
| `vibrator-ff-bridge` | `IVibrator` v2 |
| `nfc-hal-bridge` | `INfc` v1, only while NFC is off for Linux |
| `health-hal-bridge` | `IHealth` |

## Checking on the phone

- `tools/phone-check.py` reads the everyday functions live over USB or Wi-Fi: SIM, network, calls,
  SMS, data, Wi-Fi, Bluetooth, GPS, sensors, cameras, audio, OpenGL, Vulkan and more. It calls, sends,
  pairs, plays and lights nothing.
- Host tests of the daemons and their hardware logic are under `tests/daemons-hw`, those of
  telephony under `tests/telephony` ([tests/README.md](../tests/README.md)).
- `tools/lpm-night.sh` logs the SoC's low-power state over a night ([standby.md](standby.md#measuring)).
- `tools/power-watch.sh` watches where the battery's power goes, for every boot
  ([standby.md](standby.md#measuring)).
