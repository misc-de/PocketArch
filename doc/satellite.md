# Satellite connection

What the Volla Phone Plinius can do with satellites that reach ordinary phones, and what
`pocketarch-satellite` does about it: it tells when the phone is connected through a satellite,
treats that connection with care, and rates the networks a scan finds.

> **Not tried on a real satellite network.** The detection, the policy and the display are built
> and tested against stand-ins, and on the phone with a test entry that makes the own network
> count as a satellite ([Testing](#testing)).

## What the hardware can do

| Point | Finding | Consequence |
|---|---|---|
| Modem | MediaTek MT6878, a 3GPP Release 16 modem | no 3GPP non-terrestrial network (NTN, Release 17): neither NB-NTN nor NR-NTN |
| Vendor HALs | no satellite HAL; `android.hardware.radio.network` V2 | no vendor satellite mode to take over |
| LTE bands | FDD 1, 2, 3, 5, 7, 8, 9, 18, 19, 20, 28; TDD 34, 38, 40, 41, 42, 43 | no band 4, 25, 26, 66 or 71 |

What remains are services that send plain LTE from space (such as Starlink Direct to Cell). To the
phone such a satellite is a cell of a partner network, often seen as roaming; the modem reports
nothing special. It can only work in one of the bands above, and the provider decides whether it
lets the phone in.

The bands come from the modem: `AT+EPBSE?` answers with two masks, bands 1 to 32 and bands 33 to
64. [`tools/modem-at.py`](../tools/modem-at.py) sends AT commands as root on the phone through the
socket of MediaTek's AT daemon (atcid) in the Android container, which must be running for it. It
is off, and only root starts it: `lxc-attach -n android -- /system/bin/setprop ctl.start
atcid-daemon-u` (`ctl.stop` when done; why: [confinement.md](confinement.md#the-modem-past-ofono)).

## Detection

Android recognises a satellite network only by comparison: the network the phone is registered on
against the carrier's list of satellite networks. `plinius-satellite` (system service, C and GLib)
does the same with oFono:

1. It follows every modem in oFono: `NetworkRegistration` (status, MCC, MNC, name) and
   `ConnectionManager` (`RoamingAllowed`). Changes that come together are taken as one after
   half a second.
2. A modem that is registered (home or roaming) is compared with the provider list: first the PLMN
   (MCC + MNC) with `Plmn=`, then the network's name with the patterns in `NetworkName=` (globs,
   case does not matter). With two SIMs the first match in slot order counts.
3. The result goes onto the system bus as `org.plinius.Satellite` on `/org/plinius/Satellite`.

### Provider list

`/usr/share/plinius-satellite/providers.conf` has one group per service; `Services=` says what
works there (`sms`, `mms`, `data`, `voice`, `emergency`; `sms` when missing). A group without
`Plmn=` and without `NetworkName=` is ignored.

| Group | Matches | Services |
|---|---|---|
| T-Mobile US | PLMN 310830, names `T-Mobile SpaceX*`, `T-Sat*` | sms, mms, data |
| O2 UK | names `O2 Satellite*`, `O2 - Satellite*` | sms, data |
| Kyivstar | name `Kyivstar*SpaceX*` | sms, data |
| Starlink | names `*SpaceX*`, `*Starlink*` (other Direct to Cell partners) | sms |

T-Mobile's service uses band 25, which the Plinius does not have; the entry stays for phones that
do. Local additions and corrections go to `/etc/plinius-satellite/providers.d/*.conf`, read in
name order after the shipped file: a group of the same name replaces an entry, `Disabled=true`
switches it off. The service reads the files at start.

### State on the bus

| Property | Content |
|---|---|
| `Active` | the phone is connected through a satellite |
| `Modem` | oFono's modem path, `/` when none |
| `Network` | the name the network broadcasts |
| `Plmn` | MCC + MNC of the network |
| `Provider` | the `Name=` of the matching group |
| `Services` | its `Services=` |

## While on a satellite

The policy is in `/etc/plinius-satellite/satellite.conf`, section `[Policy]`:

| Key | Default | Effect |
|---|---|---|
| `Metered` | `true` | The mobile connection counts as metered, so apps that care hold back updates, sync and backups. Only the active connection changes (NetworkManager `Device.Reapply`); the saved profile stays as it is. Afterwards the value from before comes back. A connection that comes up while on the satellite is made metered then. |
| `DataRoaming` | `true` | If the provider offers `data` and the modem reports `roaming`, oFono's `RoamingAllowed` is switched on for as long as the satellite lasts, as Android does (`KEY_SATELLITE_IGNORE_DATA_ROAMING_SETTING_BOOL`). It is switched off again afterwards. If the user turns roaming off meanwhile, it stays off. |
| `Hysteresis` | `60` | Seconds the state stays active after the registration is lost (satellites pass). Back on a cell tower with the same SIM it ends at once. 0 to 600; 0 ends it at once. |

Before roaming is switched on, the modem is written to `/var/lib/plinius-satellite/roaming`; if
that fails, roaming stays off. After a crash, a reboot or a restart of oFono the service reads the
file once oFono is there and switches roaming off again unless the modem is still on the
satellite. If the user already allowed roaming, it is left alone. When the service stops, it
undoes both changes.

The service runs as root, because oFono's and NetworkManager's bus policies require it for
`SetProperty` and `Reapply`, but without any capability, with only Unix sockets and without
network access ([service-sandboxes.md](service-sandboxes.md)).

## What the user sees

- **Phosh** (`pocketarch-phosh` 0073): while `Active` is true, the cellular icon shows a satellite
  (`plinius-satellite-symbolic`, from the package) instead of the signal bars, and "SAT" instead
  of the access technology: in the top bar, on the lock screen and in the quick settings. Without
  the service nothing changes.
- **Notification** (`plinius-satellite-notify`, user service of the graphical session): on the
  switch to a satellite, from *Satellite*, titled *Connected via satellite (provider)*. The text
  says what works, from `Services` (for example *Only text messages work.* or *Text messages and
  some apps work, slower than usual.*), and adds *Stay outdoors with a clear view of the sky.
  Sending can take a few minutes.* It stays in the list while the satellite lasts and goes with it.
  Dismissed, it comes back only with the next satellite connection. Translated into de, es, fr,
  it, nl, pl, pt and ru.

## Network scan with a forecast

`plinius-satellite` also rates the networks around: could the phone register there? A forecast; the
network decides.

- **`Scan()`** asks oFono's `NetworkRegistration.Scan` on the modem on the satellite, else on the
  first modem with a registration, and answers `aa{sv}`. A scan takes about a minute (at most
  240 s); callers during a scan get the same result. It can pause mobile data for a moment, so only
  root and the user of the active session on seat0 with the screen unlocked may scan.
- **`Assess(a(ss))`** rates networks someone else found, as (PLMN, name) pairs.

Each network gets `Plmn`, `Name`, `Technologies` (from a scan), `Kind`, `Verdict`, `Provider` and,
for a satellite, `Services`:

| `Kind` | Meaning | `Verdict` |
|---|---|---|
| `satellite` | in the provider list | `maybe`: the provider's device list decides |
| `home` | the network of the SIM (MCC + MNC from oFono's `SimManager`) | `yes` |
| `national` | another network of the SIM's country | `unlikely`: as a rule no national roaming |
| `roaming` | a network abroad | `maybe`: the contract decides |

The network the modem is registered on gets `registered` instead.

oFono finds the networks around only with `useNetworkScan=true` for each slot in
`/etc/ofono/binder.conf` (set by `plinius-device`): the RIL's old `getAvailableNetworks` finds
only the network in use. See [hardware.md](hardware.md#telephony-and-the-modem).

**In a terminal**, `plinius-satellite --scan` prints a table (columns `PLMN`, `NAME`, `TECH`,
`KIND`, `REGISTER?`, `NOTE`), for example with a SIM of the test network 001 01:

```
PLMN    NAME                       TECH         KIND       REGISTER?   NOTE
00101   Test Network               lte,nr       home       registered  on it now
00102   Other Test Network         gsm,lte,nr   national   unlikely    other network of the SIM's country, usually no national roaming
```

**In Settings** (`pocketarch-gnome-control-center` 0063): Settings > Mobile Network > *SIM 1* or
*SIM 2* > *Network*, with *Automatic* off, lists the networks found under *Choose Network*. Settings
scans through ModemManager and hands the list to `Assess`; each network gets a line below its name:

| Case | Line |
|---|---|
| registered there | *Connected now* |
| `home` | *Network of your SIM, registration possible* |
| `satellite` | *Satellite (provider): works if the provider accepts this phone* |
| `national` | *Other network in your country, usually refuses your SIM* |
| `roaming` | *Network abroad, works if roaming is part of your contract* |
| forbidden for the SIM (from ModemManager) | *Your SIM must not use this network* |

Without the service only the forbidden networks get a line.

## Testing

**Without a partner SIM**, a local entry makes the phone's own network count as a satellite. As
root, with the PLMN of the network the SIM is registered on (oFono's `NetworkRegistration`:
`MobileCountryCode` + `MobileNetworkCode`; 00101 stands for it here):

```ini
# /etc/plinius-satellite/providers.d/test.conf
[Test]
Name=Test satellite
Plmn=00101
Services=sms;data
```

Then `systemctl restart plinius-satellite`. Once the service is up, the top bar shows the
satellite and "SAT", the notification *Connected via satellite (Test satellite)* appears, and the
mobile connection becomes metered (its saved profile stays unchanged). The journal of the service says
`On the satellite: Test satellite (…)`; the state is on the bus:

```
busctl get-property org.plinius.Satellite /org/plinius/Satellite org.plinius.Satellite Active
```

Remove the file and restart the service: the bars, the access technology and the metered value
from before come back, and the notification goes. Data roaming cannot be tried this way, since the
own network is never roaming.

**Host tests**: `tests/daemons-hw/test_dhw_satellite.py` (provider list and local overrides, the
forecast, entering and leaving a satellite with roaming, its state file and the hysteresis) and
`tests/daemons-hw/test_dhw_satellite_bus.py` (the daemon and the notification helper on a
scripted bus: the calls to oFono and NetworkManager, what is published, who may scan).
