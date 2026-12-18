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

### The modem's own path through the Wi-Fi chip

The modem reaches the Wi-Fi chip through MediaTek's modem direct path (MCIF Wi-Fi, kernel module
`mddp`; the Wi-Fi driver `gen4m` is the other end, its source for this chip is published by
Nothing in `android_kernel_modules_nothing_mt6878`). The Wi-Fi driver tells the modem when Wi-Fi
is on (`WSVC_DRVINFO_WIFI_ONOFF`) and gives it a transmit template for each station
(`WSVC_DRVINFO_TXD_TEMPLATE`, with the interface name `wlan0`). Both work on this system:

- `/sys/devices/virtual/misc/mddp/state` (readable without root) shows `feature(2)`
  (`MDDP_FEATURE_MCIF_WIFI`), `wfc_feat(1)` and no abnormal flags after the modem's handshake;
  `/proc/net/wlan/cfg` shows `MddpSupport|0x1`.
- With the driver's info level on (`0x00:0x2f` and `0x1f:0x2f` in `/proc/net/wlan/dbgLevel`) a
  Wi-Fi power cycle logs `power: 0`, `power: 4` and `md on end`, and every association
  `mddpNotifyDrvTxd … name:wlan0,act:1,ret:0`.

## Where it stops

With both conditions met, the modem starts the hand-over and abandons it in the same millisecond:
`WFC_WIFI_PDN_ERR_IND` (`+EWOPDNERR`) with cause **2015** and sub-cause 0, `onPdnHandover` −1,
retries after 2/2/4/4/8/8/16 s, no IKE packets. The modem's own database (`md1_mddb` in the
modem image, LZMA from offset 0x5e) lists the IKEv2 setup errors: 1040 DNS timeout,
1041 no DNS address, 1010/1011 certificate, 1081/1082 tunnel timeout or failure, 2006 hand-over
protocol not matched, 2013 blocked, 2014 unknown, **2015 Wi-Fi not ready**, 2016 request in wrong
state. Sub-cause 0 means no IKE error. So the modem's IKE part (N3SAM) finds no Wi-Fi device it
considers ready. Its strings name two sources for that state: the Wi-Fi information the
application processor sends (`WLC_WIFI_INFO_CONN_READY`, TLV 0x114 of `WFC_WIFI_INFO_NTF`,
`set wlan_ready`) and the modem's Wi-Fi proxy (`nwadpt_wifiproxy_cb_ind`, `/dev/ccci_wifi_proxy`,
held by rild).

Under Volla OS the modem sends `WFC_WFC_IND` with `wlan0` at this point. That is not a "Wi-Fi
ready" report but the modem's request to lock (keep awake) `wlan0`, which follows a hand-over
that has started; it is a consequence, not the missing condition.

Without effect so far: binding the modem's IMS connection as Volla OS does (`setupDataCall` with
the IMS profile, IPv6, DNN `ims`), every Wi-Fi preference (`WFC_PREFER` 0 cellular only,
1 Wi-Fi preferred, 2 cellular preferred, 3 Wi-Fi only), a stronger signal report.

### The modem's policy

The modem decides with its own configuration (MCF, "ipol" settings), readable with
`AT+EIWLCFGGET="<name>"`. The field descriptions in the modem image's database
(`md1_mddbmetaodb`) name the settings that refuse IMS over Wi-Fi outright, for example
`ipol_ims_wlan_no_location_barring_enable` (no location), `ipol_ims_wlan_roaming_barring_enable`
(roaming Wi-Fi), `ipol_ims_vodm_pref_barring_enable` (voice domain preference other than 3) and
`ipol_ims_wlan_block_in_no_cellular_service_enable`. Read on this phone, none of them is set;
`ipol_ims_cs_pref_enable` is 1, `iwlan_op_id` is −1 and the ePDG list (`AT+EWOCFGGET`
`epdg_fqdn`, `select_info`) is empty, so the modem builds the ePDG name from the IMSI. Right after
`setWifiAssociated` the modem asks for a location (`onLocationRequest`); a real location has not
been tried yet (only none, 0/0 and the country alone).

Compared with Volla OS and found equal or without effect: WPFA's start and version handshake,
modem firmware, vendor image, the modules of `vendor_dlkm`, the kernel configuration (Volla's GKI
lacks the AH matches too), fresh modem data (`nvdata`, `nvcfg`, `protect`), the Wi-Fi reports byte
for byte (apart from the RSSI), DNS format, IPv6 address, prefix and gateway, sending a location
or not.

## Tools

- MediaTek's MIPC message definitions (all WFC messages, their fields and enums) are public in
  the Quectel MIPC headers (`mipc_msg_tlv_const.h`).

- [`tools/mwi-probe.py`](../tools/mwi-probe.py): registers the Mwi channel through libgbinder,
  sends requests and prints every response and indication.
- [`tools/dexcalls.py`](../tools/dexcalls.py) and [`tools/dexconsts.py`](../tools/dexconsts.py):
  read calls, strings and constants (such as the WFC error codes) from the dex files of
  `ImsService.apk`, without other tools.
