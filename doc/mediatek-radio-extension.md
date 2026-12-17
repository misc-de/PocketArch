# MediaTek radio extension (mtkradioex)

VoLTE, Wi-Fi calling and SAR depend on MediaTek's extension of the radio HAL,
`vendor.mediatek.hardware.mtkradioex`. No public `.aidl` files exist for it. Everything here
comes from the device itself: from the NDK libraries of the vendor image that the Halium
container uses (Volla OS, Android 16).

## Transaction codes

- [mtkradioex-aidl-codes.txt](mtkradioex-aidl-codes.txt): all 673 methods of the 17 libraries
  with transaction code and signature (requests, responses, indications).
- [`tools/aidl-codes.py`](../tools/aidl-codes.py) makes the table. For every exported proxy method
  (`Bp<Interface>::method`) it searches the disassembly for the call of `AIBinder_transact()` and
  takes the value in `w1`. Nothing is inferred from the order of methods: the value is the one the
  vendor code sends.

To make it anew (libraries from the phone; needs binutils, llvm, python):

```sh
ssh root@PHONE 'cd /android/vendor && tar cf - lib64/vendor.mediatek.hardware.mtkradioex.*-ndk.so' | tar xf -
tools/aidl-codes.py lib64/*.so > doc/mtkradioex-aidl-codes.txt   # then add the header by hand
```

The codes include `FIRST_CALL_TRANSACTION` (= 1): they are the values for
`gbinder_client_transact()` and the codes that arrive in the handler of a `GBinderLocalObject`.
`Bp<Iface>` are our requests to the service, `Bp<Iface>Response` and `…Indication` the vendor's
callbacks to our binder objects.

## Services on the device

From `/vendor/etc/vintf/manifest.xml`, all AIDL, each as `slot1` and `slot2`. The HIDL
`IMtkRadioEx` no longer exists; the vendor splits it by area:

| Package `vendor.mediatek.hardware.mtkradioex.` | Interface | Version |
|---|---|---|
| `ims` | `IMtkRadioExIms` | 1 |
| `voice` | `IMtkRadioExVoice` | 1 |
| `modem` | `IMtkRadioExModem` | 2 |
| `network` | `IMtkRadioExNetwork` | 1 |
| `data` | `IMtkRadioExData` | 2 |
| `sim` | `IMtkRadioExSim` | 1 |
| `messaging` | `IMtkRadioExMessaging` | 1 |
| `rcs` | `IMtkRadioExRcs` | 1 |
| `dch` | `IMtkRadioExDc` | 1 |

Libraries without a service of their own (callback interfaces set through other services):
`assist`, `atci`, `cap`, `em`, `mwi`, `rsu`, `se`, `smartratswitch`. Each library carries the
hashes of its interfaces (40 hex characters, visible with `strings`): after a firmware update
they tell whether an interface changed.

## The UBports plugin

`ofono-binder-plugin-ext-mtk` keeps the codes as offsets in `src/mtk_radio_ext_aidl_types.h`
(code = offset + 1). All of them match the Plinius vendor:

| Plugin | Offset | Code on the device | Method |
|---|---|---|---|
| Ims | 4 | 5 | `sendImsSmsEx` |
| Ims | 38 | 39 | `setImsCfgFeatureValue` |
| Ims | 40 | 41 | `setImscfg` |
| Ims | 52 | 53 | `setWifiEnabled` |
| Ims | 53 | 54 | `setWifiIpAddress` |
| Ims | 57 | 58 | `setResponseFunctionsMtk` |
| Voice | 0 | 1 | `hangupAll` |
| Voice | 11 | 12 | `setCallIndication` |
| Voice | 25/26 | 26/27 | `setResponseFunctionsMtk` / `…MtkIms` |
| VoiceIndication | 7 | 8 | `incomingCallIndication` |

What the plugin does not cover is in the table with its codes, for example on
`IMtkRadioExIms`: `setImsRegistrationReport`, `getImsCfgFeatureValue`,
`setVoiceDomainPreference`, `conferenceDial`, `imsEctCommand` and the indications
(`imsRegistrationInfo`, `imsRegStatusReport`, `callInfoIndication`, …).

The field order of MediaTek's parcelables (`ImsBarringCall`, `ImsConfParticipant`,
`ImsRegStatusInfo`, `ConferenceDial`, `IncomingCallNotification`, `IpDescriptors`) cannot be read
from the proxies; it is in the `writeToParcel`/`readFromParcel` methods of the same libraries.

## SAR

### Sensor

A capacitive SAR sensor, Awinic AW963xx, on the SCP sensor hub (`sensorhub.ko`, not on the
application processor's I²C). The kernel's sensor hub manager (`/dev/hf_manager`) registers it as
type 72 `aw963xx_sar`; the Android sensors HAL passes it on as `android.sensor.sar`. It has three
channels; 0 means nothing near. Events come only on a change, with no initial value. Channel 0
reacts to a hand laid on the phone, channel 1 to holding it (and flickers while a hand comes near
or goes), channel 2 stayed at 0.

### Modem

- `IMtkRadioExModem` (V2): `sendSarIndicator(serial, cmdType, parameter, 0)` = code 12, response
  code 8; `sendRequestStrings(serial, [AT command, prefix], 0)` = code 11 (the OEM hook, response
  code 7 with the response lines); `setTxPower` = 16 (`AT+EGMC=1,"max_pwr_limit",<n>`).
- The Plinius RIL speaks MIPC, not AT (`mtkfusionrild` loads `libmtkmipc-ril.so`). Its
  `sendSarIndicator` ignores the parameter and sends `SYS_SEND_SAR_IND_REQ` with one byte; the
  modem rejects it (result 2), radio on or off.
- What works is EngineerMode's way: the OEM hook with `AT+ERFIDX=1,<scene>`, carried through the
  RIL's AT tunnel. `AT+ERFIDX=1,<scene>` selects one of MediaTek's SAR scenes, `AT+ERFIDX=1,-1` is
  normal power. The modem accepts scenes 0–16 and reads them back (`AT+ERFIDX?`).
- **The modem lowers nothing.** In the modem's NVRAM the SAR tables are empty and switched off:
  `NVRAM_EF_MML1_SAR_TXPOWEROFFSET_LID` has `SAR_enable` = 0, `NVRAM_EF_MML1_TXPOWEROFFSET_LID`
  has `SWTP_enable` = 0, the LTE table `NVRAM_EF_EL1_SAR_TX_POWER_OFFSET_LID` holds 0 for every
  band, and the NR, UMTS, CDMA and GSM tables are empty as well. The structures come from the modem
  database in the modem image (`md1_mddbmetaodb`). Measured on LTE and NR at the power limit: under
  every scene 0–16, under `AT+ERFIDX=3,0` and under `max_pwr_limit` 0–15, the time the modem
  transmits above 20 dBm stays the same (`getModemActivityInfo`), and so does the current.
- Volla OS has no caller of `sendSarIndicator` either: it is only in `MtkRIL`, the AIDL stubs and
  EngineerMode; `android.sensor.sar` is read only by the factory test. `ccci_rpcd` answers the
  modem's table query with a stub. The phone therefore keeps to its SAR values at full power, as
  it does under Volla OS.

### plinius-sar

`plinius-sar` reads the sensor directly from `/dev/hf_manager` (the single client the Android
sensors HAL allows, `sensor-proxy-bridge`, is left alone) and tells both modem slots the scene:
`NearScene` (0) while a body is near, `FarScene` (-1) otherwise, back to far only after
`FarDelayMs` (1000) without a report. `Method=at` uses the OEM hook, `Method=indicator`
`sendSarIndicator` for modems that take it. Rejections (radio off, no SIM) are tried again every
`RetrySeconds` (30); the scene is sent again every `RefreshSeconds` (600) and after the RIL
restarts; normal power on exit. Configuration in `/etc/plinius-sar.conf`.

With the empty tables on the Plinius this changes nothing at the antenna; the service is ready
for a modem whose tables are filled.

- `plinius-sar --monitor` prints the raw sensor events and sends nothing.
- `plinius-sar --scene N` sends scene N once to every slot. Whoever calls
  `setResponseFunctionsMtk` last gets the responses: next to the running service, its next
  response is lost, and it registers again after 5 s.
- `SIGUSR1` makes the service send its scene again.

Tools for measuring: [`tools/modem-at.py`](../tools/modem-at.py) (AT commands through the
container), [`tools/sar-current.sh`](../tools/sar-current.sh) (scenes in turn with current,
upload and modem activity per phase) and [`tools/sar-analyse.py`](../tools/sar-analyse.py).
