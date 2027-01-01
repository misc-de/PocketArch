# New phone: what to check and connect

Every area below needed work on the Volla Phone Plinius or the Motorola Edge 50 Ultra. Go through
all of them for a new phone instead of finding them one by one. Each item says what to look at
(read only), where it gets connected, and what went wrong before (**Seen**). The steps of
[README.md](README.md#adding-a-phone) say in which order the files of a phone come.

A phone is done when `tools/phone-check.py` passes (a missing SIM card aside), every `Has…`
property below is true where the hardware exists, `image/test-image.sh` passes its image, and
its data partition can be encrypted and unlocked ([Encryption](#encryption-required)). No phone
becomes `supported` without encryption.

## Probing safely

- Read, never write, while taking stock; never write the phone's partitions without the owner's
  consent.
- Do not read every sysfs file of a driver blindly: on the Ultra one file of the Goodix touch
  controller sends configuration to the chip when read. Read the files named here.
- Commands that ask the container can hang: run them with `timeout` (`service list`, `dumpsys`).
- Measure before concluding: a value that looks wrong is read again, not explained.

## Quick inventory

| What | Command (on the phone) |
|---|---|
| HALs and services the vendor runs | `timeout 10 lxc-attach -n android -- /system/bin/service list` |
| sysfs files the vendor hands to Android users | `grep -hE '^\s*(chown\|chmod) .*/sys/' /android/vendor/etc/init/*.rc` (and the odm's rc files, if it has any) |
| Input devices (touch, keys, gesture and CapSense devices) | `cat /proc/bus/input/devices` |
| Classes with hardware behind them | `ls /sys/class/{power_supply,backlight,leds,touchscreen,input,drm,video4linux,thermal}` |
| Kernel modules loaded and not loaded | `lsmod`, `ls /android/vendor_dlkm/lib/modules/` |
| What our services found | `Has…` properties of `org.plinius.Wake`, `org.plinius.Charge`, `org.plinius.SensorProxyBridge` (`busctl --system get-property …`) |
| Everyday functions | `tools/phone-check.py --host ADDRESS` (from the PC) |
| Units that fail or restart | `systemctl --failed`, `journalctl -b -p warning` |

## Encryption (required)

The password prompt runs in the Halium ramdisk, before Android and the system
([doc/encryption.md](../doc/encryption.md)). An image offers to encrypt at its first start; on a
phone where the prompt cannot show, type and unlock, that offer must not be made, so this comes
before everything else a phone gets.

- **Display:** the DRM driver must load in the first stage, from vendor_boot's module list
  (`tools/firmware-boot-files.sh`, `DEVICE_FIRST_STAGE`). Check the load order: the modules of the
  first stage come first in `/proc/modules`. **Seen:** Ultra: `msm_drm` is in the recovery list,
  which the first stage loads.
- **Output:** the prompt draws on the first connected connector that drives a display, passing
  over writeback and virtual ones (`lvgl-0001` of `pkgbuilds/buffybox`). Compare `modetest -c` in
  the system: the panel must be connected and have modes. **Seen:** Ultra: Qualcomm's SDE lists two
  writeback connectors (`Virtual-1`, `Virtual-2`) before `DSI-1`, always connected; without that
  patch the prompt drew into one of them, the kernel logged `sde_encoder_phys_wb_atomic_check … no
  out fb`, and the boot logo stayed.
- **Boot logo:** the prompt's first frame must replace the logo the boot loader left on the panel.
  It makes a blocking modeset with the plane unrotated (`lvgl-0002`), as compositors do. Check
  `/sys/kernel/debug/dri/0/state` while the prompt shows: the primary plane holds its framebuffer.
  **Seen:** Ultra (continuous splash): after a nonblocking first modeset the driver's state named
  the prompt's framebuffer on the primary plane, but the panel kept showing "hello moto".
- **Touch:** the touch driver usually comes later, from vendor_dlkm through the container. Name
  its modules and the firmware it asks for in the device package's `crypt-files`, and load them in
  `crypt-prepare` in the order of their dependencies (installed as
  `/usr/lib/pocketarch-crypt/device/files` and `prepare`). Only the panel's firmware the vendor ships
  is needed (`ls /vendor/firmware`; the chip's `config_id` names the file). The driver must log
  no touch with its coordinates: the password would be in the kernel log. **Seen:** the Plinius's
  FocalTech logs every touch at its default level (set to 0); the Ultra's Goodix logs none.
- **Backlight and vibration:** the panel may come up dark (`POCKETARCH_CRYPT_BACKLIGHT` in
  `crypt-prepare`, half brightness); keys vibrate through an FF input device (`FF_RUMBLE` or
  `FF_CONSTANT`). **Seen:** the Plinius's motor needs its waveform RAM in the ramdisk; the Ultra's
  `qcom-hv-haptics` refuses the sine wave the kernel makes of `FF_RUMBLE` ("Only support custom
  waveforms"); unl0kr then takes `FF_CONSTANT`, which it lists.
- **Room and AVB:** `vendor_boot` takes some 8 MB more (the programs), `init_boot` the scripts. The
  vbmeta block of vendor_boot's AVB footer moves behind the larger image
  (`plinius-kernel-avb`, `keep_vbmeta` of `halium-rebuild`).
- **Pins:** the partition images the device files come from (`vendor_a.img`,
  `vendor_dlkm_a.img`) in `firmware.sha256`; `tools/crypt-ramdisk.sh` takes them from there.
- **On the phone:** encrypt from the first start, restart, unlock by touch; a wrong password; the
  power menu of the prompt; the system starts after it. Keep the stock `vendor_boot` and
  `init_boot` at hand to write back over fastboot before the first try.

## 1. From the firmware, before the phone runs PocketArch

- **Kernel interface:** the symbol CRCs the vendor modules import, against our kernel
  (`ctwo-kernel` checks all of them in `build()`). **Seen:** the Edge 50 Neo's modules match
  `plinius-kernel`; the Ultra needed its own kernel.
- **nf_tables:** built with `plinius-kernel`'s patches 0001 and 0002 (no `struct netns_nftables`
  in `struct net`, only root reaches it). The firmware's kernel must have
  `NETFILTER_XT_TARGET_TRACE`, or `struct sk_buff` gains the `nf_trace` bit; `NF_FLOW_TABLE`
  stays off ([security.md](../doc/security.md#nf_tables)). **Seen:** UT's 6.1.145 and GKI both have
  the target.
- **Ways to the modem:** the kernel keeps programs of the session away from HALs that run as
  `radio` and from the modem's node on QRTR (patches 0003 and 0004,
  [confinement.md](../doc/confinement.md#the-modem-past-ofono)): node 0 is the modem on the SM8635,
  check it with `qrtr-lookup`.
  Check in the vendor's `*.rc` that the radio and IMS daemons are `user radio`, which services under
  other ids pass requests on to the modem, and whether the audio HAL needs an interface of the
  radio HAL. A `disabled` service with an `interface aidl` line starts for whoever asks for that
  name. **Seen:** the Ultra's audio HAL needs qcril's `IQcRilAudio` and QRTR to the audio DSP;
  MediaTek's AT daemon `atcid` is such a service, as `system` (`mt6878-device` replaces its file).
- **Halium generation:** vendor API level and VNDK version (`ro.vndk.version`) → `halium/*.conf`,
  `ApiLevel` of the gbinder configuration.
- **Linking:** the vendor libraries against libhybris. **Seen:** Hexagon DSP libraries and parts
  that need Android's tethering APEX do not link; nothing on our side uses them.
- **Device nodes:** `ueventd.rc` of vendor and odm → udev rules and users
  (`tools/ueventd2udev.py`, `--sysusers`, `--group` for OEM groups such as Motorola's).
- **Boot chain:** the partitions bootcheck compares (`bootcheck.list`).
- **Boot images:** the first stage must load the USB modules (`DEVICE_FIRST_STAGE`), the ramdisk
  must stay readable behind the vendor's. **Seen:** Halium's gzip ramdisk had to become lz4 legacy.
- **A/B slots:** the started slot must be marked successful, or the bootloader falls back after a
  few starts (Ultra: `ctwo-boot-successful.service`).
- **Panel:** resolution, size in mm, camera cutout, corner radius (`dumpsys display`, the vendor's
  overlay) → `display-panel.json`; scale in `phoc.ini`; the scale steps of Settings want whole
  logical pixels (1220x2712 allows only 2 and 4).
- **Names:** chip name and scale steps for Settings (`device.conf` of the device package).

## 2. System start

- **Console:** the kernel switches the virtual terminal before every suspend; logind then sees
  the session inactive and phoc turns the screen on again. Plinius: `plinius-novt`; Ultra:
  `CONFIG_VT_CONSOLE` off.
- **Consoles that cannot open:** a hypervisor console (`hvc0`) gets a failing getty: mask it.
- **Partitions:** file systems our kernel lacks (Ultra: metadata on f2fs → `ctwo-metadata`),
  persist and modem firmware for `mount-android-partitions`.
- **Clock:** time from the container or the network, not 1970.
- **Charger mode:** a phone started by plugging it in while off starts hardly any HAL; restart once
  (Plinius: `plinius-charger-boot`).
- **Network names:** Wi-Fi on PCIe comes up as `wlp1s0`; saved connections expect `wlan0` (link
  file in `pocketarch-base`).
- **Memory:** zram name, free memory kept at hand; a vendor zram module that hooks into memory cgroups
  (`moto_swap` on `vienna`) stays unloaded.

## 3. Android container

- **Services that abort:** `vndservicemanager` stops at `selinux_status_open` → Halium overlay rc
  (`halium-vndservicemanager.rc`).
- **Services without a client on Linux:** off through `halium-android-off.rc`. **Seen:** Qualcomm's
  `cnss_diag` used CPU and wrote about 9 GB a day to flash.
- **Files Android 16 libraries expect:** a missing `netbpfload.rc` made libmeminfo abort, and the
  camera bridge with it.
- **sysfs files the vendor gives away:** vendor init `chown`s them to `system`; our services run as
  root without `CAP_DAC_OVERRIDE` and cannot write them. An rc on
  `property:sys.boot_completed=1` gives them back to root (`halium-sysfs-perms.rc`,
  `halium-powershare.rc`).
- **Sockets of the container:** programs outside reach only those `pocketarch-android-sockets`
  shares, and set only the Android properties it names. A HAL library that runs outside the
  container (audio, camera) and needs another one: `strings` for `/dev/socket`, and the refused
  properties in the journal of that service. **Seen:** MediaTek's audio HAL keeps its state in
  properties; Motorola's radio HAL waits for `cutback`.
- **Vendor HALs that compete with our services:** their rc replaced by one without the service
  (Plinius and Ultra: powershare).
- **Directories and lists vendor daemons wait for:** Ultra: `/data/vendor/qcc` for XTRA, the
  camera list with all cameras, the media profiles of the hardware variant.

## 4. Graphics

- **GBM backend:** a link named after the DRM driver (`mediatek_gbm.so`, `msm_gbm.so`).
- **Output path:** DRM or hwcomposer; connector names; writeback connectors must stay out of the
  layout (phoc 0064). **Seen:** windows floated beside a virtual connector.
- **GL:** extensions the driver lacks (Adreno: `GL_EXT_unpack_subimage` → wlroots patch) and
  buffer import (Adreno imports dma-bufs only as YUV → `android_wlegl`).
- **Toolkits:** GTK on GL or Cairo, not Vulkan (`60-*-render.conf`); Vulkan driver paths.
- **GPU clock:** a floor while rendering where no frame hints come (Plinius: GED).
- **Refresh rates:** the rate picked in Settings must reach the panel; measure the frame interval.
  **Seen:** the Plinius stayed at 60 Hz until phoc set MediaTek's `DISP_MODE_IDX` (0033). The
  Ultra offers 144, 120, 90 and 60 Hz.

## 5. Brightness

- **Backlight device:** Phosh looks only for a device of the backlight class, when it starts.
  **Seen:** the Plinius has only an LED class device (`lcd-backlight`), so the `plinius-backlight`
  module registers a backlight device in front of it before `sysinit.target`; the Ultra has
  `panel0-backlight` (0 to 16248).
- **Range:** the lowest step must still be visible, never off (Plinius: LED values from 4 up).
- **After the display was off:** a panel driver that leaves the backlight dark
  (`pocketarch-backlight-wake`, with a drop-in naming the device per phone).
- **Automatic brightness:** `HasAmbientLight` of `sensor-proxy-bridge`, and whether its values
  follow the room, not the picture. **Seen:** the Plinius's sensor sits behind the OLED and sees
  its light; its firmware takes that off only when told the colour shown over it: phoc reads that
  part of the screen back (0034, `light-sensor`, `-weights` and `-gain` in `phoc.ini`) and writes
  `$XDG_RUNTIME_DIR/plinius-als-color`. Without it a white page counted as a brighter room.
  The Ultra's sensor under the OLED reported no light at all: Motorola's light sensor service
  takes the panel's light off with the help of the display composer (`display.qservice` and the
  writeback of `IDisplayConfig`), which is off there; `ctwo-display-config` stands in for both and
  fills the window with phoc's colour. Look in the vendor's log for what such a service waits for.
- **A service that is off may leave another one asking for it** every second, each try a line of
  Android's init in the log (`Could not find 'aidl/…' for ctl.interface_start`). On the Ultra cnd
  looked for dpmd's `INwMgr`; `ctwo-display-config` holds that name on `/dev/vndbinder`.
- **Bright sunlight and darkness:** the panel's high brightness mode; DC dimming against
  flicker at low brightness (Ultra: `panelDC`).
- **Picked up:** a dimmed screen brightens again (`PickUpBrighten` of `pocketarch-wake`).

## 6. Always-on display

- **Panel low-power mode:** the always-on display needs the panel to doze, not to go off. **Seen:**
  the Plinius's MediaTek driver has the CRTC property `DOZE_ACTIVE`; with the CRTC off and
  `DOZE_ACTIVE` set, its command-mode panel keeps showing the last picture, and the phone can
  suspend (`pocketarch-phoc` 0015, 0016, 0022, 0023). Another chip needs its own way in
  (Qualcomm: still to find). Without one the switch in Settings shows the clock for ten seconds
  at a pick-up or a notification ([standby.md](../doc/standby.md#on-a-panel-that-cannot-doze)):
  needs `HasPickUp` and the proximity sensor.
- **Refresh rate while dozing:** a command-mode panel refreshes itself at the rate of its mode, also
  with the CRTC off. Look for slow modes in the panel's driver (Neo: 1 and 10 Hz, listed as 119.913
  and 119.956 Hz) and name one with `doze-refresh` in the phone's `phoc.ini` (MediaTek only).
  Measure the sleeping phone with and without the clock.
- **Minute wake-ups:** an RTC alarm (`CLOCK_REALTIME_ALARM`) as a wake-up source, for
  `plinius-suspend` to draw the next minute.
- **The CRTC off while dozing:** the driver's wakelock shows it (Plinius: `mtk_drm_crtc_suspend`);
  `dpms` says nothing about doze.
- **Brightness while dozing:** a panel driver without a doze function of its own (Neo) keeps the
  screen's brightness: give `plinius-backlight-wake` a level (its third argument). Dimmer in the
  dark, brighter by day; the right level again after waking (`pocketarch-backlight-wake` sees
  `$XDG_RUNTIME_DIR/plinius-aod`).
- **Waking from it:** power key, double tap, picking up; not during calls (proximity).
- **Cost:** measured on the phone (Plinius: about 40 mA, 0.85 % an hour).

## 7. Touch and waking

- **Touch:** libinput sees it; ghost pen devices hidden; touch coordinates never logged (also
  in the ramdisk's prompt: [Encryption](#encryption-required)).
- **Hangs:** the controller after the display was off or after suspend. **Seen:** the Ultra's
  Goodix stuck in gesture mode (`ctwo-touch-guard` resets it); a hang the guard does not catch.
- **Double tap:** `HasDoubleTap` of `pocketarch-wake`. Plinius: FocalTech's `fts_gesture_mode` and
  `double_tap_pressed`; Ultra and Neo: Motorola's `/sys/class/touchscreen/primary/gesture`, which
  must belong to root, and the input device `double-tap`. **Seen:** the Neo's sensors HAL grabs that
  device (`EVIOCGRAB` gives `EBUSY`), and no double tap arrives. A udev rule does not help: the
  container has its own `/dev`.
- **Glove mode and other touch modes:** `HasGloveMode`; edge, pocket and liquid modes of the
  touch class.
- **Tilt and pick-up:** `HasTilt`, `HasPickUp` (sensor hub); vendor gestures in the sensor HAL
  (Motorola's chop and camera gestures). Without Android's pick-up type look for the vendor's own
  (Ultra: `com.motorola.sensor.ltv`, taken by `sensor-proxy-bridge`).
- **First touch after waking:** must not be lost (phoc `touch_cancel`).

## 8. Power, charging and standby

- **Suspend:** does the phone suspend at all, what wakes it, does the screen stay off. **Seen:**
  Wi-Fi woke the Ultra several times a second for mDNS (hardware filter `ctwo-wlan-filter`); an
  open SSH connection with keepalives wakes it as well.
- **UPower:** a battery gauge taken for a power adapter (Plinius: `OnBattery` always false).
- **Battery HAL:** `health-hal-bridge` for Android in Waydroid.
- **Charging:** `HasLimit`, `HasFastCharge`, `HasReverseCharge` of `pocketarch-charge`; its
  `chargers[]` and the unit's `ReadWritePaths`. **Seen:** the Ultra's
  `force_charging_disable` can only be written; its `tx_mode` is carried out by the charger
  firmware, which can end it by itself; Motorola's own limit cuts the charger off.
- **Heat:** the vendor's thermal engine and its thresholds (Motorola throttles from about 40 °C);
  power profiles (`pocketarch-powerhint`, `*-power-profiles.conf`).
- **Wireless charging:** Qi in and Battery Share out.

## 9. Mobile network and calls

Calls today run over IMS: VoLTE, VoNR and VoWiFi are what a phone is judged by, and each needs the
vendor's own extension of the radio HAL, not only the AOSP one. Check all three on the new phone;
the call screen of GNOME Calls names the network every call runs on (VoWiFi, VoNR, VoLTE or GSM,
from `wifi-calling-bridge`), which is the proof.

- **Modem:** `ofono-binder-plugin` (`/etc/ofono/binder.conf`, the radio HAL's version); the modem
  processor started once its firmware is mounted (Ultra: `ctwo-modem.service`).
- **SIM:** both slots, an empty slot, eSIM (`lpac`).
- **VoLTE:** IMS on LTE. On MediaTek `extPlugin=mtk` loads `ofono-binder-plugin-ext-mtk`, which
  registers the IMS callbacks with `vendor.mediatek.hardware.mtkradioex`; without them an incoming
  VoLTE call waits for an approval that never comes. Check IMS registration, calls in both
  directions, call audio, and that the mobile firewall leaves the IMS interface open
  ([mediatek-radio-extension.md](../doc/mediatek-radio-extension.md)).
- **VoNR:** voice over 5G standalone, the same IMS path on NR. The voice domains per slot (GSM,
  LTE, 5G, Wi-Fi; `ofono-binder-plugin-ext-mtk` 0001) must offer 5G, and the modem is asked what it
  allows before it is told what to use. Needs a SIM and an operator with 5G standalone.
- **VoWiFi:** on MediaTek the modem builds the tunnel to the operator's ePDG itself, through the
  Wi-Fi chip; `wifi-calling-bridge` only reports the Wi-Fi's state, and one wrong field of that
  report was refused with cause 2015. The switch in Settings writes the `WifiCalling` key of the
  voice domains ([wifi-calling.md](../doc/wifi-calling.md)).
- **Order towards the modem:** never "off" before "on": a modem drops a hand-over it is in the
  middle of on the first of two messages.
- **Per operator:** IMS works only for operators the modem's own configuration knows (MediaTek:
  the modem database; Qualcomm: its MBN files). Test with the SIM the phone will be used with.
- **Qualcomm:** mobile data and IMS both go through Qualcomm's data service `nicmd`: without it
  every data call fails at once with cause 4100 and IMS waits for it forever. Outside Android it
  misses two things: a library of the tethering APEX (`connectivity-native.c` stands in) and
  netd's interface for OEM networks, `android.system.net.netd.INetd/default` (`ctwo-netd`).
  Its network handles end in 0xcafed00d: `libandroid_net` refuses any other with EINVAL, and
  `ims_rtp_daemon` then restarts without end.
  `extPlugin=qti` loads `ofono-binder-plugin-ext-qti` for IMS (`vendor.qti.hardware.radio.ims`).
  **Seen:** on the Ultra the radio HAL's IMS interface went from version 12 to 15 with Android 17.
  VoWiFi runs through cnd and the IWLAN data service: `wifi-calling-bridge` reports the Wi-Fi to
  cnd, answers its network requests and registers with `IIWlan` of each slot; without the last the
  modem hands nothing over ([wifi-calling.md](../doc/wifi-calling.md#how-qualcomm-does-it)).
  Restart oFono once IMS runs over the Wi-Fi: the `nicmd` from boot then brings up no new
  connection over it, and IMS stays away on LTE as well, until `nicmd` starts anew
  (`ctwo-nicmd-renew`, [wifi-calling.md](../doc/wifi-calling.md#nicmd-and-a-new-start-of-ofono)).
  Call audio: Qualcomm's AudioReach HAL opens the voice path of a call only when it is told the
  call's state (`vsid`, `call_state`), which qcril sends to whoever registers with
  `vendor.qti.hardware.radio.am.IQcRilAudio/slotN`; `audio-hal-bridge` does (`qcril-audio.c`).
  It starts that path only when the primary output is routed in call mode, and it routes only
  through audio patches (`create_audio_patch`), not by `routing=`: the bridge patches on the "QTI
  Audio HAL". Check in logcat (`AHAL: AudioVoice`) that `UpdateCallState` reports `in_call:1`.
  **Seen:** on the Ultra a call connected without either, silent both ways.
- **Emergency calls:** over IMS and over the circuit-switched network, also without a SIM, and
  Advanced Mobile Location ([emergency-calls.md](../doc/emergency-calls.md)).
- **Other calls and messages:** call audio on the earpiece (`callaudiod`), busy tone, call
  waiting; SMS (also over IMS), MMS, mobile data and its limit.
- **SAR:** proximity or CapSense lowering transmit power, and who decides it. Plinius: we do
  (`plinius-sar`). Ultra: the RIL itself (`libmdmcutback`), once it gets Android's sensor manager
  and hears of the earpiece ([hardware.md](../doc/hardware.md#sensors)). **Seen:** Halium's
  `minimediaservice` answers for the sensor manager with an empty list, and the RIL then runs
  without SAR sensors and says so only in its log. The Wi-Fi has limits of its own: look for the
  manufacturer's stages next to its firmware (MediaTek: `txpowerctrl*.cfg`, lines `MySAR`) and for
  who selects them. Neo: we do (`mt6878-wlan-sar`); the modem's own tables are still open there.

## 10. Wireless and location

- **Wi-Fi:** driver from `vendor_dlkm`, MAC address from NVRAM, power on; hotspot.
- **Wi-Fi Direct** (Miracast in Schwupp): which P2P roles the driver offers (`iw phy`: a
  P2P-device role, or P2P only on `wlan0` or the vendor's `p2p0`). NetworkManager searches on the
  P2P device it makes for `wlan0`; free it per phone (`60-<phone>-wifi-direct.conf`) and try a
  search with a reboot at hand: a search can hang the driver. If it does on `wlan0`, run P2P where
  Android does (its `p2p_supplicant_overlay.conf`): `-n wlan0:p2p0` of wpa_supplicant (patch 0011
  of `pocketarch-wpa_supplicant`) makes the vendor's netdev the P2P device of `wlan0`, and
  NetworkManager stays on `wlan0`. **Seen:** the Ultra searches on `wlan0`; on the Plinius a search
  there left the driver scanning on channel 6 only, until a reboot, so it searches on `p2p0`.
- **Bluetooth:** `bluebinder`, its address; LE audio and Auracast (kernel patch for the broadcast
  code). Before every suspend the Bluetooth core disconnects every link on vhci unless its
  suspend notifier is kept away (Plinius: `plinius-btsuspend`, Ultra: `ctwo-kernel` 0008); btmon
  shows the reason "terminated by local host for suspend". **Seen:** the Ultra's headset dropped
  and came back every ten seconds while the display was off.
- **NFC:** `nfcd` and its power; FIDO keys over NFC.
- **GNSS:** the HAL, an engine lock to lift (Ultra: `ctwo-gps-unlock`), orbit predictions for a fast
  first fix (`mt6878-epo`, `sm8635-xtra`).
- **UWB:** a chip without a Linux stack is noted, not connected.

## 11. Audio, cameras and media

- **Audio:** speaker, earpiece and microphones through `audio-hal-bridge`; the raw ALSA card
  hidden from WirePlumber; the HAL loaded only once its heap is open.
- **Headsets:** Bluetooth HFP and A2DP, wired headsets, the headset's buttons. Find out where SCO
  voice goes: over HCI to PipeWire, to the HAL as an ALSA device (MediaTek: BTCVSD), or through
  the audio DSP (Qualcomm: offload, `bluez5.hw-offload-sco`, the kernel's codec offload, the HAL's
  SCO devices connected). Answer a ringing call with the headset's button. **Seen:** on the Ultra
  PipeWire sent SCO over HCI, which Qualcomm's HAL never answers: bluebinder hung at full load and
  all of Bluetooth stopped; and the button hung up while a dummy call was announced.
- **Cameras:** every camera in the bridge, flash, HDR. **Seen:** udev's `v4l_id` opening the
  Plinius's imgsys node panicked the kernel (rules masked).
- **Torch:** the flash LEDs for `pocketarch-torch` (drop-in per phone).
- **Video:** hardware decoding and encoding (Plinius: `mt6878-vdec`; Ultra:
  `sm8635-vidc`). Try GStreamer's own `v4l2` codecs first. **Seen:** on the Ultra they register for
  `msm_vidc` above the software codecs, but the driver takes only dma-bufs the program brings
  along, and videos did not play.
- **Vibration:** the force-feedback device for `vibrator-ff-bridge` (its name in
  `kernel_ff_names`; the journal names the backend in use). A HAL that reports success proves
  nothing: feel a key press.

## 12. Sensors, keys and biometrics

- **Sensors:** `HasAccelerometer`, `HasAmbientLight`, `HasProximity`, `HasCompass`, `HasSteps`,
  `HasOrientation`, `HasGravity`, `HasMotion` of `sensor-proxy-bridge`.
- **Keys:** power, volume, extra keys (an assistant key); a hall sensor for a cover as a key no app
  sees.
- **Fingerprint:** `biomd`; the reader's position under the display for `pocketarch-udfps`.
- **Face unlock:** `pocketarch-face` with the cameras and the NPU.

## 13. Voice assistant and on-device AI

- **Language models:** the phone's memory class (below 10, 10 to 14, 14 GB and more) orders the
  catalog of Settings > Language Model; the speeds it shows come from a table per processor in
  `cc-ai-panel.c` (`speeds[]`, keyed by the start of `Processor=` in `device.conf`). Measure the
  new processor with `pocketarch-benchmark` (llama-bench, 4 threads, and the time of one request)
  and add its rows; without them the page shows no speed.
- **Memory next to the apps:** a model must leave the session enough memory. **Seen:** an 8B
  model next to the assistant filled the Plinius's memory and the phone restarted.
- **Heat:** long answers under the vendor's thermal limits (the Ultra throttles early).
- **NPU:** `pocketarch-tflite` reaches it through the vendor's libraries and libhybris (MediaTek:
  NNAPI support library; Qualcomm: QNN HTP, the runtime version the vendor ships, QNN 2.20 on the
  Ultra). Face unlock runs on the Plinius's NPU and elsewhere on the CPU; check which way the new
  phone takes (`plinius-tflite-bench`).
- **Dictation and speech:** speed of `pocketarch-dictate` (sherpa-onnx) and of the voices of
  `pocketarch-speech` (onnxruntime) on the new CPU; the microphones they record from, also a
  Bluetooth headset's.
- **Starting the assistant:** the assistant key (`pocketarch-assist`; Plinius: `KEY_ASSISTANT`),
  or another key or gesture on a phone without one; a headset's voice command (BVRA).

## 14. USB

- **Gadget:** network for SSH, file sharing (`pocketarch-usb`). **Seen:** the Ultra reports
  `USB_PD` where the Plinius reports SDP or CDP.
- **Host:** OTG devices, webcams, a pogo port.

## 15. Settings and identification

- **Hardware page:** chip and firmware versions (`plinius-hardware-info` on the Plinius).
- **Pages that hide rows:** Settings shows a switch only when the service's `Has…` is true;
  a missing row on the new phone usually means an item above is not connected yet.
