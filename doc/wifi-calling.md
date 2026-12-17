# Wi-Fi calling (VoWiFi)

**Wi-Fi calling does not work yet.** This page describes what is known about MediaTek's way of
doing it on the Volla Phone Plinius, what the code already does, and where the hand-over to Wi-Fi
stops. Calls and SMS over VoLTE are not affected.

## How MediaTek does it

- The vendor side has Wi-Fi calling switched on (`persist.vendor.mtk_wfc_support=1`,
  `persist.vendor.wfc.cnop_vowifi=1`, `ro.telephony.iwlan_operation_mode=AP-assisted`): Android
  reports the state of the Wi-Fi, the modem decides.
- There is no IKE/IPsec daemon on the application processor (no `epdg_wod`, `wfca` or `charon`
  in `/vendor/bin`). The modem sets up the tunnel to the operator's ePDG itself and sends through
  the Wi-Fi chip directly (layer 2): at the start of a hand-over Volla OS's RIL hands it the MAC
  address of the Wi-Fi router (`WFC_GET_MAC_CMD`), and no IKE or ESP packets ever pass the
  application processor's IP stack.
- The commands go through `IMtkRadioExIms/slotN`, the same service oFono already uses; the replies
  come on a channel of their own, registered with `setResponseFunctionsMwi` (code 59) with response
  and indication binders `IMwiRadioResponse`/`IMwiRadioIndication`. It works next to oFono's
  registration. Codes: [mtkradioex-aidl-codes.txt](mtkradioex-aidl-codes.txt).
- In Volla OS the logic is in `ImsService.apk` (`com.mediatek.wfo.impl.WfoApp`, `MwiRIL`), which
  Halium does not run.

### Requests

Parameters after the serial number; every request ends with clientId 1. The order Volla OS uses
when Wi-Fi connects (`WifiPdnHandler.updateWifiConnectedInfo`): `setWifiEnabled` →
`setWifiAssociated` → `setWifiIpAddress` → `setWifiSignalLevel`, together with `setLocationInfo`
and `setWfcConfig`.

| Request | Code | Content |
|---|---|---|
| `setWifiEnabled` | 53 | interface, on (0/1), flight mode (0/1) |
| `setWifiAssociated` | 52 | String[7]: interface, connected, SSID (as hex text), BSSID, MTU, own MAC, state (0 disconnected, 1 validated, 2 validated and default network) |
| `setWifiIpAddress` | 54 | String[9]: interface, IPv4, IPv6, prefix v4, prefix v6, gateway v4, gateway v6, number of DNS servers, DNS |
| `setWifiSignalLevel` | 56 | RSSI, SNR |
| `setLocationInfo` | 49 | String[16]: accountId (from `onLocationRequest`), broadcast, latitude, longitude, accuracy, method, city, region, postcode, country code, … |
| `setWfcConfig` | 51 | type (0 UE MAC, 1 location, 2 connection state, 3 tethering, 4 flight mode), name, value |
| `setWfcProfile` | 43 | 1 prefer Wi-Fi, 2 prefer mobile network, 3 Wi-Fi only |
| `setImsCfgFeatureValue` | 39 | feature (0 VoLTE, 2 VoWiFi), network (13 LTE, 18 IWLAN), value, isLast |

The modem registers signal thresholds (`WFC_REGISTER_WIFI_SIGNAL_NTF`, around −75/−85/−88 dBm).
Switching the VoWiFi feature on becomes `AT+EIMSCFG=1,0,1,0,1,1`; with Wi-Fi data up the modem puts
IWLAN first for IMS (`DATA_IWLAN_PRIORITY_LIST_IND`: `[1]` → `[2, 1]`).

### The hand-over

The modem makes the hand-over itself (`+EPDNHANDOVER` → `RmmDcUrcHandler::onPdnHandover`, NetAgent
follows). The RIL's `setupDataCall` with `accessNetwork` IWLAN does not reach the modem: when a
connection with the same `profileId` is active, the RIL answers at once with the existing one.

Conditions found so far:

- **The IMS connection must come up with a data profile that allows IWLAN** (APN `ims`, IPv6
  only, all network types including IWLAN, DNN `ims`). Without it the modem never starts a
  hand-over. `ofono-binder-plugin` sends such a profile (patch 0004).
- MediaTek's packet filter in the RIL (WPFA, `libwpfa.so`) sets up its rules with
  `-m ah --ahspi` and fails to start without the AH matches, which the kernel configuration lacks.
  The AH matches come as modules (`ipt_ah.ko`, `ip6t_ah.ko`: `plinius-kmod` for UT's kernel,
  built with `plinius-kernel` for ours); WPFA then starts cleanly.

## Where it stops

With both conditions met, the modem starts the hand-over and abandons it within a millisecond:
`WFC_WIFI_PDN_ERR_IND` with error **2015**, `onPdnHandover` −1, retries after 2/2/4/4/8/8 s, no
IKE packets. Under Volla OS the modem reports `WFC_WFC_IND` with `wlan0` (Wi-Fi ready) at the same
point; here that report never comes. Error 2015 is not in `com.mediatek.ims.WfcReasonInfo`, but
belongs to the 20xx group, the modem's radio selection (2001 Wi-Fi signal lost, 2004 no suitable
mobile network, 2006 radio path refused, …): a refusal before any tunnel, DNS or certificate step.

Compared with Volla OS and found equal or without effect: WPFA's start and version handshake,
modem firmware, vendor image, the modules of `vendor_dlkm`, the kernel configuration (Volla's GKI
lacks the AH matches too), fresh modem data (`nvdata`, `nvcfg`, `protect`), the Wi-Fi reports byte
for byte (apart from the RSSI), DNS format, IPv6 address, prefix and gateway, sending a location
or not.

## Tools

- [`tools/mwi-probe.py`](../tools/mwi-probe.py): registers the Mwi channel through libgbinder,
  sends requests and prints every response and indication.
- [`tools/dexcalls.py`](../tools/dexcalls.py) and [`tools/dexconsts.py`](../tools/dexconsts.py):
  read calls, strings and constants (such as the WFC error codes) from the dex files of
  `ImsService.apk`, without other tools.
