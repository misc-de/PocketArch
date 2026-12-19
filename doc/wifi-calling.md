# Wi-Fi calling (VoWiFi)

**Calls do run over Wi-Fi.** The hand-over was refused for a long time with cause 2015, and the
reason is known: one field of the Wi-Fi report carried the wrong value. With the right value the
modem resolves the operator's ePDG, completes IKE and IPsec and registers IMS over Wi-Fi; two calls
were made that way, and the SIP header `P-Access-Network-Info` named `IEEE-802.11n` in both.
That proof came from the probe below. `wifi-calling-bridge` sends the same report in the finished
system, as the phone joins and leaves a network, and the call screen names the network each call
runs on: a call made with nothing but the daemon running showed VoWiFi, and the call before it,
with the tunnel down, showed VoLTE. Open: the switch in Settings, which also has to write the
`WifiCalling` key of the voice domains and ask the modem to prefer Wi-Fi, an answer to the modem's
request for a location, and a restart of the daemon that brings the tunnel back (the modem wants to
see the Wi-Fi go and come, and a stop followed by a start is not that). A modem that has refused
too often holds that against the operator for hours, over restarts and a power-off, and goes on
refusing: do not toggle the radio to reproduce a state. This page describes
MediaTek's way of doing it on the Volla Phone Plinius, what the modem requires, and what the
daemon sends.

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

Only then does TCPIP create the network interface, give it an identifier of the form `n*100+99`,
apply address, gateway and DNS and report to the Wi-Fi service task. That task answers, and TCPIP
then reports the path as ready to WLC. WLC passes "IPv4 ready" to the IKE part (N3SAM), which
hands the device state to the ePDG part (N3EPC), and the modem starts IKE. With any other
connection state the chain stops at the first step: the device stays down, the path is never
ready, N3SAM logs `IPv4 ready:0`, N3EPC keeps the device state at 0, and that is cause 2015.

The error codes come from the modem's own database (`md1_mddb` in the modem image, LZMA from
offset 0x5e), which lists the IKEv2 setup errors: 1040 DNS timeout, 1041 no DNS address,
1010/1011 certificate, 1081/1082 tunnel timeout or failure, 2006 hand-over protocol not matched,
2013 blocked, 2014 unknown, **2015 Wi-Fi not ready**, 2016 request in wrong state. Sub-cause 0
means no IKE error, which is why nothing in the IKE configuration was ever at fault.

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
`setWifiAssociated` the modem asks for a location (`onLocationRequest`); a real location has not
been tried yet (only none, 0/0 and the country alone).

None of the modem's policy settings, and none of WPFA, the packet filter chains, the ePDG name,
the DNS format, the IPv6 address or the location answer, ever had a part in cause 2015. They were
all ruled out before the connection state was found.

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
  text is refused.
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
`SetEnabled`) and sends `setImsCfgFeatureValue` (VoWiFi, IWLAN) when it is on. It offers the switch
only where `/etc/ofono/plinius-voice.conf` has `[Settings] WifiCalling=true`, which was how it was
kept out of reach while the data path did not work; with the key there the modem answers that it
has the capability. Two things are still nobody's: that key, and the modem's own preference
(`setWfcProfile`, 43, 1 for Wi-Fi) — the switch in Settings has to bring both.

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

## Tools

- MediaTek's MIPC message definitions (all WFC messages, their fields and enums) are public in
  the Quectel MIPC headers (`mipc_msg_tlv_const.h`).
- The modem writes a log of its own. MediaTek's `emdlogger` drives it over the abstract socket
  `@com.mediatek.mdlogger.socket1` (`deep_start,2`, `deep_pause`, `get_run_folder`,
  `set_plainText_flag,1`); the modem accepts only the scenario filters it ships with. Its frames
  start with `0x15`, a length, and a type: 0 is a message between two modem tasks, 1 an indexed
  trace, 3 a text trace, 5 a timestamp.
- `md1_dbginfo` in the modem image holds the modem's symbol table as records of start address, end
  address and name, which names every function of the log. The modem's code is nanoMIPS and loads
  at 0x90000000; Ghidra reads it with nccgroup's nanoMIPS extension.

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
