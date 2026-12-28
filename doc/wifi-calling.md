# Wi-Fi calling (VoWiFi)

**Calls do run over Wi-Fi.** The hand-over was refused for a long time with cause 2015, and the
reason is known: one field of the Wi-Fi report carried the wrong value. With the right value the
modem resolves the operator's ePDG, completes IKE and IPsec and registers IMS over Wi-Fi; two calls
were made that way, and the SIP header `P-Access-Network-Info` named `IEEE-802.11n` in both.
That proof came from the probe below. `wifi-calling-bridge` sends the same report in the finished
system, as the phone joins and leaves a network, and the call screen names the network each call
runs on: a call made with nothing but the daemon running showed VoWiFi, and the call before it,
with the tunnel down, showed VoLTE. Open: the switch in Settings, which also has to write the
`WifiCalling` key of the voice domains, a restart of the daemon that brings the tunnel back (the
modem wants to see the Wi-Fi go and come, and a stop followed by a start is not that), and the
state one phone's modem has been in since its radio was switched off and on again (last section). This page describes
MediaTek's way of doing it on the Volla Phone Plinius, what the modem requires, what the daemon
sends, how the modem's own log is read, and what was ruled out on the way — so that none of it has
to be found twice. Qualcomm's way, on the Motorola Edge 50 Ultra, has a section of its own
([How Qualcomm does it](#how-qualcomm-does-it)): there IMS registered over the Wi-Fi with a probe
that sends what the daemon now sends.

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
| `setWifiAssociated` | 52 | String[7]: interface, connected, SSID (the plain name), BSSID, MTU, own MAC, connection state (must be 1, see below) |
| `setWifiIpAddress` | 54 | String[9]: interface, IPv4, IPv6, prefix v4, prefix v6, gateway v4, gateway v6, number of DNS servers, DNS |
| `setWifiSignalLevel` | 56 | RSSI, SNR |
| `setLocationInfo` | 49 | String[16]: accountId (from `onLocationRequest`), broadcast, latitude, longitude, accuracy, method, city, region, postcode, country code, … |
| `setWfcConfig` | 51 | type (0 UE MAC, 1 location, 2 connection state, 3 tethering, 4 flight mode), name, value |
| `setWfcProfile` | 43 | 1 prefer Wi-Fi, 2 prefer mobile network, 3 Wi-Fi only |
| `setImsCfgFeatureValue` | 39 | feature (0 VoLTE, 2 VoWiFi), network (13 LTE, 18 IWLAN), value, isLast |

The modem registers signal thresholds (`WFC_REGISTER_WIFI_SIGNAL_NTF`, around −75/−85/−88 dBm).
Switching the VoWiFi feature on becomes `AT+EIMSCFG=1,0,1,0,1,1`; with Wi-Fi data up the modem puts
IWLAN first for IMS (`DATA_IWLAN_PRIORITY_LIST_IND`: `[1]` → `[2, 1]`).

`setWifiAssociated` packs its strings into TLVs of the MIPC message: 0x103 `ASSOCIATED` and 0x114
`CONN_READY` both carry the association flag, 0x113 `CONN_STATE` the connection state, and the
modem only looks at `CONN_STATE` once it reports `EWIFIASC_CONN_STATE` of 1 or more, which it does.
Inside the MIPC message the SSID travels as hex text (field 0x104; Volla OS sends the same name
that way), which is what the RIL makes of the plain string it is given, so nothing has to be
encoded by the caller. Of `setWfcConfig`, type 1 sets the location policy, type 3 calls
`setPktForward` out of `libwpfa.so` (looked up with `dlsym`; the symbol is missing in this library,
so the call answers with an error, under Volla OS as well), type 4 carries the flight-mode state,
and **type 2 is ignored outright** — the connection state cannot be set that way.

### Replies and indications

Both arrive on the channel registered with `setResponseFunctionsMwi`, each with the serial number
of the request it belongs to and an error code.

| Reply | Code | | Indication | Code |
|---|---|---|---|---|
| `getWfcConfigResponse` | 1 | | `onLocationRequest` | 1 |
| `notifyEPDGScreenStateResponse` | 2 | | `onNattKeepAliveChanged` | 2 |
| `setEmergencyAddressIdResponse` | 3 | | `onPdnHandover` | 3 |
| `setLocationInfoResponse` | 4 | | `onWfcPdnError` | 4 |
| `setNattKeepAliveStatusResponse` | 5 | | `onWfcPdnStateChanged` | 5 |
| `setWfcConfigResponse` | 6 | | `onWifiLock` | 6 |
| `setWifiAssociatedResponse` | 7 | | `onWifiMonitoringThreshouldChanged` | 7 |
| `setWifiEnabledResponse` | 8 | | `onWifiPdnActivate` | 8 |
| `setWifiIpAddressResponse` | 9 | | `onWifiPdnOOS` | 9 |
| `setWifiPingResultResponse` | 10 | | `onWifiPingRequest` | 10 |
| `setWifiSignalLevelResponse` | 11 | | `onWifiRoveout` | 11 |

`onWifiLock` is the modem asking for the Wi-Fi interface to be kept awake while it uses it, which
is a consequence of a hand-over that has started, not a sign that the Wi-Fi is usable: the message
carries the interface name and a lock flag, and reading it the other way around cost weeks.

### The hand-over

The modem makes the hand-over itself (`+EPDNHANDOVER` → `RmmDcUrcHandler::onPdnHandover`, NetAgent
follows). The RIL's `setupDataCall` with `accessNetwork` IWLAN does not reach the modem: when a
connection with the same `profileId` is active, the RIL answers at once with the existing one.

Under Volla OS, where this works, switching Wi-Fi calling on sends the IMS configuration (VoWiFi
on) together with the Wi-Fi preference, and within ten milliseconds the modem answers with
`DATA_IWLAN_PRIORITY_LIST_IND` for IMS as `[2, 1]`, the hand-over notification, the request to
lock `wlan0`, `+EWFC:1` and a Wi-Fi registration state of 1. Two things it does differently are
worth keeping in mind: it repeats the Wi-Fi report when the switch goes on, in its long form, and
after a Wi-Fi restart a short report alone started no hand-over until the switch was set again; and
it sets `persist.dbg.wfc_avail_ovr=1`. `INTERNAL_EIPSPI_CMD` and `WFC_GET_MAC_CMD` are answered by
the RIL itself in both systems.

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

## What the modem requires: the connection state

The Wi-Fi report (`setWifiAssociated`, `WFC_WIFI_INFO_NTF`) carries a connection state. **It must
be 1.** Any other value leaves the modem's Wi-Fi device down, and the hand-over is refused with
cause 2015.

This is visible in the modem's own code. Its WLC task passes the report on as message `0xccaf`.
The TCPIP task handles it in `tcpip_wifi_proxy_device_wifi_info_update_ntf_handle` and brings its
Wi-Fi proxy device up only when all of this holds:

- the connection state is exactly 1,
- the phone's Wi-Fi MAC address is not all zero,
- there is a valid IPv4 address with a prefix length other than 0, or a valid IPv6 address.

Only then does TCPIP create the network interface, give it an identifier of the form `n*100+99`
(hence WLC's own check for `% 100 == 99`), apply address, gateway and DNS and send 0xcdff to the
Wi-Fi service task. That task answers with 0xce00, TCPIP reports the path as ready to WLC with
0xcca7, WLC passes 0xccaf with "IPv4 ready" to the IKE part (N3SAM), which hands the device state
to the ePDG part (N3EPC), and the modem starts IKE. With any other connection state the chain stops
at the first step: the device stays down, the path is never ready, N3SAM logs `IPv4 ready:0`,
N3EPC keeps the device state at 0, and that is cause 2015. The decision itself is in
`tcpip_wifi_proxy_device_wifi_info_update_ntf_handle`, part of `tcpip_stack_bridge_entry`, at
0x904d53a2 in this modem image; the branch that brings the device up follows at 0x904d5696.

The error codes come from the modem's own database (`md1_mddb` in the modem image, LZMA from
offset 0x5e), which lists the IKEv2 setup errors: 1040 DNS timeout, 1041 no DNS address,
1010/1011 certificate, 1081/1082 tunnel timeout or failure, 1999 hand-over IP discontinuity,
2006 hand-over protocol not matched, 2008 abort, 2013 blocked, 2014 unknown,
**2015 Wi-Fi not ready**, 2016 request in wrong state. Sub-cause 0 means no IKE error, which is
why nothing in the IKE configuration was ever at fault. Android's own table
(`com.mediatek.ims.WfcReasonInfo`, read with `dexconsts.py`) groups them the same way and is the
quicker read for the rest: 10xx DNS and ePDG, 11xx and 15xx certificates, 16xx SIP 403, 17xx 503,
606 and 911, and **20xx the modem's own choice of access** (2001 Wi-Fi signal lost, 2003 and 2005
call not possible, 2004 no suitable cellular network, 2006 access refused, 2007 no access allowed).
2015 is missing from that table but belongs to the group: a refusal by the modem's access
selection, not a tunnel, DNS or certificate error.

A refusal arrives as `WFC_WIFI_PDN_ERR_IND` (`+EWOPDNERR: <count>,<cause>,<sub_cause>`) in the same
millisecond as the hand-over notification itself: the modem decides before a single packet leaves.
The RIL's `copyHOIpAddressToCmdObj: invalid address type` that follows is an effect of that
decision, not its reason.

The modem also keeps per-operator backoff rules in its ePDG APN monitor (rule 1 with 24, 30, 30 and
43200 seconds, rule 2 for causes 1040–1041, rule 3 for 1081–1111, rule 4 for 8192–11011). None of
our refusals ever matched one, and `AT+EWOCFGGET="epdg_backoff_start_time"` reads back the
configured 300 rather than a timer that is running.

With the connection state set to 1, a Wi-Fi report followed by address and signal level gives
`onWifiPdnActivate` without an error, `onWfcPdnStateChanged` to 1 and `onPdnHandover` to the Wi-Fi
side; the modem's log shows `IPv4 ready:1`, `IKE_SA_INIT`, `IKE_AUTH`, `CHILD_SA`, the ESP path
notification and `REGISTER_WIFI`, and oFono reports IMS as registered.

Calls then run over Wi-Fi. Their SIP signalling carries
`P-Access-Network-Info: IEEE-802.11n` and no cellular access at all, the modem keeps the tunnel
alive with `nwadpt_path_send_keepalive_pkt`, and hanging up the Wi-Fi report hands the IMS
connection back to the cellular network (`onPdnHandover`, `onWifiPdnOOS`). The modem does this
whether Wi-Fi or cellular is the preferred access, so a working tunnel is used as soon as it is
there.

The state is kept by the modem, not by whoever sends the report, so the report has to follow the
Wi-Fi: when the phone leaves the network, the modem has to be told, or it keeps offering an
access that is gone.

### The modem's policy

The modem decides with its own configuration (MCF, "ipol" settings), readable with
`AT+EIWLCFGGET="<name>"`. The field descriptions in the modem image's database
(`md1_mddbmetaodb`) name the settings that refuse IMS over Wi-Fi outright, for example
`ipol_ims_wlan_no_location_barring_enable` (no location), `ipol_ims_wlan_roaming_barring_enable`
(roaming Wi-Fi), `ipol_ims_vodm_pref_barring_enable` (voice domain preference other than 3) and
`ipol_ims_wlan_block_in_no_cellular_service_enable`. Read on this phone, none of them is set;
`ipol_ims_cs_pref_enable` is 1, `iwlan_op_id` is −1 and the ePDG list (`AT+EWOCFGGET`
`epdg_fqdn`, `select_info`) is empty, so the modem builds the ePDG name from the IMSI. Right after
`setWifiAssociated` the modem asks for a location (`onLocationRequest`); the daemon answers with
the country alone (below), and coordinates have not been tried (only none, 0/0 and the country).

What this phone's modem answers, read over ATCI:

| Setting | Value |
|---|---|
| `ipol_location_enable` | 1 |
| `ipol_ims_wlan_no_location_barring_enable` | 0 |
| `ipol_ims_wlan_roaming_barring_enable` | 0 |
| `ipol_ims_wlan_no_location_no_cell_no_last_cell_as_home_enable` | 0 |
| `ipol_ims_vodm_pref_barring_enable` | 0 |
| `ipol_ims_cs_pref_enable` | 1 |
| `ipol_ims_wlan_block_in_no_cellular_service_enable` | 0 |
| `roaming_ho` | 1 |
| `md_supporting_rat` | 65 (NR and LTE) |
| `voice_cap_pref` | 1 |
| `nr_idle_ho_mode` | 1 |
| `ipol_ims_last_md_srv_state` | 255 |
| `wans_ims_pref_setting`, `wans_default` | 255 |
| `iwlan_op_id` | −1 |
| LTE RSRP thresholds | −116 / −106 / −1 |
| `epdg_fqdn`, `select_info`, `epdg_identifier` (`AT+EWOCFGGET`) | empty |
| `epdg_select_policy`, `try_epdg_policy`, `visited_epdg` | 0 |

A value written with `AT+EWOCFGSET` stays written: setting `epdg_fqdn` to a test name worked,
clearing it with `""` answers `ERROR`, and the modem keeps the value. Write to this configuration
only when the value can be written back, and prefer reading. The same settings are reachable over
binder as well (`setModemImsCfg`, areas 0 IMS, 1 WO for the Wi-Fi offload and the ePDG, 2 IWLAN),
which under Volla OS is open to operator apps only and is not part of its everyday path.

### What was ruled out

None of the modem's policy settings, and none of WPFA, the packet filter chains, the ePDG name,
the DNS format, the IPv6 address or the location answer, ever had a part in cause 2015. They were
all ruled out before the connection state was found, most of them by recording the same phone under
Volla OS, where Wi-Fi calling works, and comparing:

| Checked against Volla OS | Result |
|---|---|
| WPFA start and its version handshake (`md ver:0`) | identical, and `md ver:0` is the normal case |
| Modem firmware (`AT+EMDVER?`), the loader's modem image | identical |
| Vendor image fingerprint | identical |
| `vendor_dlkm` modules (wlan, mddp, ccci, conninfra) | byte for byte identical |
| Kernel configuration | alike; Volla OS has no AH match either |
| Modem data (`nvdata`, `nvcfg`, `protect`) taken from Volla OS | cause 2015 unchanged |
| Wi-Fi reports byte for byte | identical but for the signal level |
| DNS in Volla OS's own format, IPv6 address, prefix and gateway | cause 2015 unchanged |
| A different Wi-Fi network (IPv4 and link-local IPv6 only, −45 dBm) | cause 2015 unchanged |
| netd's `oem_in` chain, created by hand for IPv4 and IPv6 | cause 2015 unchanged |
| `/data/vendor_de/md/cacerts` | does not exist under Volla OS at all |

MediaTek's `netdagent` creates an IPv4 `oem_in` at start but never jumps to it from `INPUT`, so
WPFA's own chain hangs nowhere on either system. That difference is real and has no effect.

## The daemon

[`wifi-calling-bridge`](../pkgbuilds/wifi-calling-bridge) is what Android's `ImsService` would be:
it tells the modem about the Wi-Fi, and nothing else. It is a system service, enabled from the
start, because the modem has to know about the Wi-Fi before anyone logs in and while the screen is
off.

It takes the Wi-Fi from NetworkManager over the system bus (not libnm: plain GDBus, so the tests
can run it against a scripted bus) and sends it on over the Mwi channel:

- The device is a wireless one in station mode (`Mode` 2), and of those the activated one: `ap0`
  carries the hotspot next to `wlan0`, NetworkManager may list it first, and while the hotspot is
  down `ap0` is in station mode too, so the mode alone does not tell them apart. With none
  activated the first is kept and watched, because the Wi-Fi may come up on it.
- Everything is read afresh each time, never cached: NetworkManager randomises the MAC address
  while scanning, and it replaces the `Ip4Config` object on a lease renewal instead of changing
  it, so the daemon follows the new object as well.
- Without an SSID, a MAC address, an IPv4 address or a prefix length the report would leave the
  modem's device down anyway, so nothing is sent until all four are there. An SSID that is not
  text is refused. The name comes from outside and reaches the modem
  only in a plain form: a double quote, comma,
  semicolon, backslash or control character in the name goes to the modem as `_`, every other
  character as it is, and a BSSID or MAC that is not of the form `02:00:00:00:00:01` goes empty.
  The Wi-Fi counts all the same. Qualcomm's cnd gets the name in the same form.
- The signal level in dBm comes from wpa_supplicant (`SignalPoll`), the only one that has it:
  NetworkManager turns it into a percent on the way in and there is no way back. It is polled
  every 20 seconds, because the driver only pushes a change when `bgscan` sets thresholds, and a
  change under 3 dB is not passed on: the modem's own thresholds are about 3 dB apart. A level
  that cannot be read is not reported at all — 0 dBm sits far above every threshold the modem has
  — and a poll that fails has the interface looked up again, since wpa_supplicant gives it a new
  path when it restarts. **The modem starts no hand-over before it knows the level**: with
  everything else reported and no level, it answers every request with ok, registers its
  thresholds, asks for a location and then does nothing at all. wpa_supplicant answers `SignalPoll`
  on this phone with the dictionary packed into a variant, where its own interface promises the
  dictionary itself, so the reply type must not be demanded or there is no level to send.
- Each slot is told only what changed since it was last told, in the order the modem wants
  (switch, association, address, level); an address that arrives before the association is
  dropped by the modem.
- The modem asks for a location after every association (`onLocationRequest`, the account id
  first) and is answered with `setLocationInfo`: that account id, no broadcast, the country of the
  mobile network the slot is registered on (oFono's `MobileCountryCode`, turned into an ISO code
  with a table from mobile-broadband-provider-info) and no coordinates. geoclue has nothing but the
  GPS receiver on this phone, and a position for every network the phone joins would start it
  each time; Volla OS sent no location at all. Without a registration the country stays empty.
- When the Wi-Fi goes away, or the daemon stops, the association is taken back with a connection
  state of 0. A modem that still has a Wi-Fi reported offers an access that is gone. Every report
  is a oneway transaction, but sent synchronously: queued on libgbinder's own thread, the last one
  would not leave before the process does.

The service needs nothing but `/dev/binder` and the system bus: no capabilities, a read-only
system, no home, and a network namespace of its own, since nothing is read from `/proc/net` or
`/sys/class/net` ([service-sandboxes.md](service-sandboxes.md)).

`wifi-calling-bridge --monitor` is its only option: it prints what the Wi-Fi looks like on every
change and opens no binder connection at all, so it can run next to the running service while a
call is tested, and on a host that has no modem.

### Switching it on

The daemon reports the Wi-Fi; whether the modem may use it at all is the voice domains' business.
The radio extension ([`ofono-binder-plugin-ext-mtk`](../pkgbuilds/ofono-binder-plugin-ext-mtk),
patch 0001) carries one switch per slot on `org.plinius.Voice1` (`Wifi`, `WifiAvailable`,
`SetEnabled`) and sends `setImsCfgFeatureValue` (VoWiFi, IWLAN) when it is on. The group `radio`
reads the switches; only root may change them (bus policy and a uid check in the plugin), since
LTE and 5G switched off stay off across restarts and leave GSM alone, which many networks no
longer have. It offers the switch
only where `/etc/ofono/plinius-voice.conf` has `[Settings] WifiCalling=true`, which was how it was
kept out of reach while the data path did not work; with the key there the modem answers that it
has the capability. With Wi-Fi calling on, the same round asks the modem to prefer Wi-Fi first
(`setWfcProfile`, 43, value 1), as Volla OS does when its switch goes on: the modem keeps a
preference of its own, and with the mobile network preferred and a good LTE signal it takes every
Wi-Fi report and starts no hand-over, without an error. With Wi-Fi calling off the preference is
left as it is. The key is still nobody's: the switch in Settings has to write it.

The modem is asked first (`getImsCfgResourceCapValue` per feature) and told afterwards. Nothing is
sent while that answer is missing, because an unanswered domain would go out as a zero and a zero
for Wi-Fi tears down a hand-over the modem may be in the middle of; the journal showed it as
`VoWiFi 0` followed by `VoWiFi 1` a moment later at every start. The question is put again every
ten seconds while the modem keeps quiet, and after twelve tries the configuration goes out with
VoLTE on and the domains the modem never spoke about off — waiting longer would leave a phone that
only has GSM. The capability call exists on AIDL alone, so a HIDL modem takes that same way out.

### The network a call runs on

The daemon is the one component that sees the tunnel come and go, so it publishes what carries
calls as `org.plinius.WifiCalling1`, property `Access` on `/org/plinius/WifiCalling`: `wifi` while
the modem reports its Wi-Fi connection as active (`onWfcPdnStateChanged`, `onWifiPdnActivate`),
otherwise `nr` or `lte` for an IMS registration on the cellular network, `gsm` without one, and
empty when nothing carries calls.

Both indications carry a `RadioIndicationType`, the length of a vector of ints and then the vector;
the state is its first element. The modem log of the first call over Wi-Fi shows it plainly:
`onWifiPdnActivate` arrived as type 1, count 2, then 1 and 0, and on the way back as the same with
0 and 0. `onWifiPdnOOS` is the one of them that carries strings instead, and says enough by
arriving at all.

The cellular half comes from oFono, which answers no `org.freedesktop.DBus.Properties.Get` at all:
it registers its interfaces without a property table, so every property comes as one dictionary
from `GetProperties`. It is read again whenever oFono announces that `Technology` or `Registered`
changed, and when oFono itself comes or goes — the signal strength arrives the same way several
times a minute, and is not worth a new look.

Calls shows it in the call screen, under the line about encryption, as VoWiFi, VoNR, VoLTE or GSM
(patch 0008 of `pocketarch-gnome-calls`, in the libcall-ui subproject).

## How Qualcomm does it

On the Motorola Edge 50 Ultra the modem builds the tunnel to the ePDG itself as well, but sends it
through the application processor: IKE and ESP on UDP 4500 pass between the modem's reverse data
interface (`r_rmnet_data*`) and `wlan0`, in both directions, with nothing on the phone's side
doing more than forwarding. Whether IMS goes over the Wi-Fi at all is decided in the vendor
partition, by cnd, Qualcomm's Connectivity Engine:

1. The modem's IMS stack asks imsd for its connection (`QMI_IMS_DCM_PDP_ACTIVATE_REQ`, APN
   `ims`). imsd asks cnd whether the network may be brought up and starts a data call on the
   Wi-Fi RAT (DSI, RAT 12).
2. cnd knows a Wi-Fi only when someone reports it. On Android that is CneApp, over
   `ICneService`, which cnd hands out from `vendor.qti.data.factoryservice.IFactory/default`
   (`createCneIService`).
3. cnd asks back with `requestNetwork(enable, {type, slot})`: on Android the framework brings up a
   network of that type on that SIM, and CneApp answers with `sendNetRequestResult`. Without the
   answer imsd waits 120 seconds, tears the connection down ("PDN Disconnected: Couldn't be
   retried") and starts over six seconds later; in the netd stand-in `ctwo-netd` that shows as
   `r_rmnet_data*` taken out of and put back into an OEM network every two minutes.
4. The modem moves nothing to the Wi-Fi until someone has registered with the IWLAN data service of
   the slot (`vendor.qti.hardware.data.iwlandata.IIWlan/slot1`, `setResponseFunctions`), as
   Android's IWLAN data service does. With the Wi-Fi reported to cnd and its request answered,
   the hand-over from LTE followed that registration at once: IWLAN registered, IMS's preferred
   access network IWLAN before EUTRAN, and the IMS registration with radio technology IWLAN.

The modem's IMS configuration had VoWiFi on already when it was first read (`getConfig` items 28
and 29: 1, item 30, the mode: 2, Wi-Fi preferred).

### What the daemon sends to cnd

`wifi-calling-bridge` looks for MediaTek's radio extension and for Qualcomm's interfaces until one
vendor's answers, and from then on only for what is missing of that vendor's. On Qualcomm:

- It takes `ICneService` from the factory and registers its callback on it as well
  (`regServiceCallback`), as CneApp does. cnd hears nothing until NetworkManager has been read:
  a Wi-Fi reported away, even for the moment before it is reported there, takes IMS off the
  Wi-Fi for two minutes.
- When the Wi-Fi comes, in CneApp's order: `sendDefaultNwMsg` (WLAN 1),
  `notifyWlanConnectivityUp` (the address families, 1 IPv4, 2 IPv6, and that the network is
  validated) and `sendWifiStatus`. The status is a RatInfo (WLAN 1, subtype 101, connected 1, the
  IPv4 address and the first IPv6 address that reaches beyond the network — neither link-local
  nor unique local —, the interface for each, validated, a network handle, slot 0), the band
  (0 for 2.4, 1 for 5, 2 for 6 GHz, from the access point's frequency), the Wi-Fi switch (on, 2),
  the level in dBm, SSID and BSSID, four name servers with `0.0.0.0` for the missing ones, the
  country of the mobile network (the ISO code of oFono's `MobileCountryCode`, kept when the
  network is lost), and a timestamp in milliseconds.
- cnd weighs the Wi-Fi by its level, so it hears of none before wpa_supplicant gave one; a poll
  that fails leaves it the level it was told last. A change of anything goes out as a new status,
  a new address family also as a new `notifyWlanConnectivityUp`. When the Wi-Fi goes the
  default network becomes WWAN (0) and the status says disconnected (4).
- A daemon that stops tells cnd nothing. cnd keeps what a client that is gone told it, and the
  next one is asked for the network again: restarted, the daemon left IMS on the Wi-Fi
  throughout, while the same restart with the Wi-Fi reported away on the way out had IMS on LTE
  for two minutes. A daemon stopped for good leaves cnd with the Wi-Fi it last reported.
- Android has a handle for every network; there is no Android network here, and the status
  carries a fixed one (any handle that is not 0 did).
- `requestCountryCodeRefresh`, which cnd sends after every start of the radio, is answered with
  the status again. `requestNetwork(true, …)` is answered with `sendNetRequestResult(RatInfo{type,
  connected, slot}, SUCCESS)`: the modem brings up its own connection, and the framework has
  nothing to add. `requestNatKeepAlive` (every 20 s to port 4500) is not answered: Android would
  have the Wi-Fi chip keep the NAT mapping alive while the phone sleeps, and here the modem sends
  the 29-byte keepalives itself, through the phone.

### The IWLAN data service and the network of a call

Each slot's `IIWlan` gets the daemon's response and indication objects and is asked for its
registration (`getDataRegistrationState`) and its qualified networks
(`getAllQualifiedNetworks`). Every answer starts with an `IWlanResponseInfo` of its own (serial,
error, without the response type of the radio HAL's); the registration follows as
`IWlanDataRegStateResult` (1 home, 5 roaming), the qualified networks as a list per APN type with
the preferred access network first. The answer on the phone carried MMS (2) on EUTRAN, emergency
(512) on EUTRAN and IWLAN, SUPL (4) on EUTRAN, and IMS (64) on IWLAN before EUTRAN. Indication 2
says only that the registration changed and is answered with the question again; indication 4
carries the APN types whose list changed, nothing else, and no indication type in front.

`Access` says `wifi` while IWLAN is registered on a slot, IMS prefers IWLAN there and oFono says
IMS is registered on that slot: the first two say the tunnel can carry IMS, only the third that
calls can be made.

### How long a hand-over takes

Measured with the daemon started from boot as its service is, on one network and one SIM:

- A Wi-Fi that comes after a while without one takes IMS within a second of being reported to cnd:
  IMS prefers IWLAN, IWLAN registers, and the reverse interface joins an OEM network.
- Once IMS has left the Wi-Fi, the modem brings it back no sooner than 120 seconds later, whatever
  cnd hears in between: a Wi-Fi reported away and back at once keeps IMS on LTE for two minutes.
  The connection moves without being torn down (DSI events 19 and 5), and IMS stays registered.
- After boot IMS is registered only after about two and a half minutes. imsd's first connection
  over the Wi-Fi stops after DSI's "connected" (event 18), is given up after 120 seconds, and the
  second comes up at once; IMS waits for it, on LTE as well. A `nicmd` restarted before the Wi-Fi
  was there did the same. Why the first connection hangs is not known.
- Flight mode, oFono's `Online` off and on, has IMS back over the Wi-Fi within 20 seconds.

### nicmd and a new start of oFono

When oFono starts a second time since boot (an update of it or of its plugins, a crash, a
restart by hand) and connects to the radio again, the `nicmd` that the container's init started
brings up no new connection over the Wi-Fi: DSI connected (event 18), never `NET_IS_CONN`, given up
after 120 seconds, and so on without end, and IMS stays away on LTE too, because the modem keeps
preferring the Wi-Fi for it. A `nicmd` started again after that has IMS back over the Wi-Fi within
20 seconds and keeps doing so through further starts of oFono; so does one restarted while a
connection over the Wi-Fi was up. One restarted before the Wi-Fi was there does not. So
ctwo-device restarts `nicmd` with every start of oFono but the first since boot, two seconds after
it (`ctwo-nicmd-renew`, an `ExecStartPost` of `ofono.service`); mobile data stays up through that.
In five starts of oFono, IMS was back over the Wi-Fi four times within 15 seconds; once imsd had
begun its connection before the restart, and that connection took the 120 seconds above.

The same hang comes after some starts of the phone without a second start of oFono, once in six
measured: 38 rounds of 120 seconds in 80 minutes, IMS on neither network, and back within 15
seconds of a restart of `nicmd`. `ctwo-netd` sees each round, as `nicmd` adds and removes the
interface there: one after boot is normal, after two in a row it writes `/run/ctwo-netd/ims-hangs`,
and `ctwo-nicmd-renew.path` starts `ctwo-nicmd-renew hung`. That restarts `nicmd` while IMS is not
registered and no call is up, at most three times since boot. Why it hangs is not known.

`nicmd` keeps its own log in `/data/vendor/nicmd/`, in a form that cannot be read.

### Open on the Qualcomm phone

- The two and a half minutes without IMS after boot.
- `requestNatKeepAlive` is not answered (above), and the switch in Settings is still to come, as on
  MediaTek. `ims_rtp_daemon` ended and was started again every few seconds, because
  the network handle from `ctwo-netd` had a lower half that Android's `libandroid_net` refuses
  (EINVAL; it takes only 0xcafed00d). Whether the daemon stays up with the right one is still to be
  seen on the phone.
- A Wi-Fi lost for real and joined again came back to IMS over the Wi-Fi by itself, measured with
  a probe that sends what the daemon sends.

## Tools

- MediaTek's MIPC message definitions (all WFC messages, their fields and enums) are public in
  the Quectel MIPC headers (`mipc_msg_tlv_const.h`).
- `md1_dbginfo` in the modem image holds the modem's symbol table as records of start address, end
  address and name — 135 346 of them — which names every function of the log. The modem's code is
  nanoMIPS and loads at 0x90000000; Ghidra reads it with nccgroup's nanoMIPS extension. `md1rom`
  starts at offset 0x200 of the modem partition.

- [`tools/mwi-probe.py`](../tools/mwi-probe.py): registers the Mwi channel through libgbinder,
  sends requests and prints every response and indication.
- [`tools/atci-probe.py`](../tools/atci-probe.py): sends AT commands through the RIL's ATCI
  channel (`IMtkRadioExModem`, `setResponseFunctionsForAtci`) and prints the modem's answer. This
  is how the modem's own policy is read, for example
  `atci-probe.py 'AT+EIWLCFGGET="ipol_ims_cs_pref_enable"'`; a serial console would not reach it,
  since the RIL owns the channel.
- [`tools/dexcalls.py`](../tools/dexcalls.py) and [`tools/dexconsts.py`](../tools/dexconsts.py):
  read calls, strings and constants (such as the WFC error codes) from the dex files of
  `ImsService.apk`, without other tools.

## Reading the modem's own log

The modem writes a log of everything it does, and it is the only place where the reason for a
refusal can be seen. Halium ships nothing that drives it, so the logger comes from the Android
firmware of another phone with the same chip: `system_ext/bin/emdlogger` with
`lib64/libccci_util_sys.so`, `libmdloggerrecycle.so` and `libmemoryDumpEncoder.so`, plus
`system/lib64/libc++.so` from the same firmware — the container's own C++ library lacks symbols
this binary needs (`basic_ofstream`). A super image is taken apart with `simg2img` and
`lpunpack --partition=system_ext_a`, the EROFS with `fsck.erofs --extract`.

It runs in the Android container from a directory of its own:

```
LD_LIBRARY_PATH=/data/local/tmp/emd/lib64 ./bin/emdlogger
```

and is driven over the abstract socket `@com.mediatek.mdlogger.socket1`, one plain command per
connection: `get_running_state`, `set_plainText_flag,1`, `deep_start,2`, `deep_pause`, `deep_stop`,
`get_run_folder`, `get_filter_info`. The modem accepts only the scenario filters it ships with
(`PLS_PS_ONLY`, `LowPowerMonitor`, `Default`, `1_Moderate`, `2_Standard`, `3_Slim`, `4_UltraSlim`);
`full_filter` is accepted and changes nothing. A filter of one's own would need the signature of
the modem's database. Where the files land depends on the run: `get_run_folder` says.

Two kinds of file come out of this, and only one is readable. Files written in the plain mode have
frames of `0x15`, a u32 length covering the whole frame, a u8 type, `0xf8` and `0xf8 + type`, then
the body:

| Type | Body |
|---|---|
| 0 | a message between two modem tasks: u16 source, u16 destination, u16 SAP, u16 message id, u32 local length, u32 peer length, the local parameters from +24 |
| 1 | an indexed trace: u16 trace index, u16 module, then its arguments with strings embedded |
| 3 | a text trace: u16 module, then the text |
| 5 | a timestamp |

The modules that matter: 0x4a WLC, 0x59 the Wi-Fi service task, 0x58 the Wi-Fi driver side (MCIF),
0x4f the one that receives `wlan0 act`, 0x26 the TCPIP Wi-Fi proxy, 0x32f N3SAM (IKE), 0x339 N3EPC
(ePDG), 0x2fd the IWLAN policy, 0x31b and 0x2eb the IMS tasks, 0x1d0 D2RM, 0x193 ATP, 0x32c IMSM.

WLC's `wifi info update` is message 0xccaf, 0x148 bytes, sent to every task that subscribed. Its
fields: +0x04 update bits, +0x0c interface name, +0x2c SSID, +0x4c BSSID, +0x52 connected,
+0x54 MTU, +0x58 Wi-Fi type, +0x59 connection state, +0x5a the phone's MAC, +0x60 number of DNS
servers, +0x64 the servers themselves (17 bytes each), +0x10e IPv4, +0x112 IPv6, +0x122 prefix v4,
+0x124 gateway v4, +0x138 Wi-Fi enabled, +0x13c RSSI, +0x140 SNR. WLC sends it only on a change,
and the modem keeps the state between runs of whoever reports it.

That is how cause 2015 was traced: WLC passes SSID, BSSID, address, gateway, DNS and the enabled
flag on in full, N3SAM still logs `WLC info update: dev_id(0) IPv4 ready:0, IPv6 ready:0`, N3EPC
keeps `_update_n3epc_device_state` at 0, and the data call request D2RM sends it (0xcd41) comes
back as 0xcd42 with 2015 at offset 0x388 — before any IKE packet. The functions to read in Ghidra
when this has to be done again: `nwadpt_wlc_wifi_info_update_ind`, `nwadpt_dev_is_ready`,
`n3sam_nwadpt_is_route_ready`, `nwadpt_intctrl_info_update_ind`, `nwadpt_wifiproxy_cb_ind`,
`__is_path_ready`, `_is_n3gpp_path_ready`, `_update_n3epc_device_state`.

A run in the ordinary compressed mode gives a `.muxz` whose frames are packed differently; the
plain frames above appear in it only in places. The way that always works is to read the modem's
shared memory directly: `md_monitor` with a subscription to the ICD channels, with the calls of
`libccci_util` wrapped by `LD_PRELOAD` so that every buffer passed between the modem and the
application processor is written out. That is more work to set up and the only way to a log that
covers a run from the first packet.

**Restarting the RIL costs the SIM.** `setprop ctl.restart vendor.ril-daemon-mtk` brings WPFA up
cleanly, but afterwards the modem is offline and oFono reports the SIM as absent until the phone is
restarted. Never restart the RIL without restarting the phone after it.

## Open: a modem that stops trying

Switching the radio off and on again (`org.ofono.Modem` `Online`) while looking for a way to
reproduce a state left this phone's modem in a condition it did not come out of: it takes every
report, answers each with ok, registers its thresholds, asks for a location — and starts no
hand-over and reports no error at all. Restarts, a power-off, a fresh Wi-Fi association, the
feature sent again, the preference sent again and the whole set Volla OS sends all change nothing,
and the readable backoff fields show no block. In the time before this, the same code brought the
tunnel up by itself whenever the phone joined a network.

Two things the modem gets now that it did not get then are the Wi-Fi preference with every
configuration round and an answer to its location request. Until then the preference had been
set once, by hand, with the probe; the modem cannot be asked for it (`AT+EWFCP?` and `AT+EWFC?`
answer `ERROR`, `AT+EIMSCFG?` only `OK`), and a preference that went back to the mobile network
with the radio would look exactly like this. Whether it is that is open until a phone with both
has joined a network again.

So the state is in the modem, it survives a restart, and nothing we send reaches it. **Do not
toggle the radio or restart the modem to reproduce a state.** What a refusal looks like is already
written down above; what this is, is not — telling the two apart needs a log from a run where it
works, which means Volla OS on the same phone and the same SIM.
