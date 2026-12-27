# SIM cards and eSIM

The SIM PIN and PUK, and the eSIM profiles of the Volla Phone Plinius: what Settings offers, and
the way each request takes down to the card. The modem side is in
[hardware.md](hardware.md#telephony-and-the-modem).

## Slots

oFono sees two slots, `/ril_0` and `/ril_1`. The second one holds the eUICC, the chip that stores
eSIM profiles ([hardware.md](hardware.md#esim)). For the modem an active eSIM profile is a SIM like
any other, so everything about the PIN below applies to a card and to an active profile alike.

Settings > Mobile Network has a tab for each slot, *SIM 1* and *SIM 2*. The tab follows the slot,
not the order in which ModemManager lists the modems (`pocketarch-gnome-control-center` 0007).
One SIM at a time carries mobile data. With two SIMs that have an access point, *Data Connection*
chooses it (0132): it switches mobile data off on the other SIM, then on for the chosen one, and
switching mobile data on in a SIM's tab does the same ([hardware.md](hardware.md#mobile-data)).

With two SIMs the top bar shows a signal icon for each, the one with mobile data first
(`pocketarch-phosh` 0179). *Show in Top Bar* on a SIM's *Network* page, below its label, leaves
it out (0133); Settings keeps the SIMs left out by ICCID (`org.plinius.sim` `top-bar-hidden`).

An eUICC without an active profile has no ICCID and counts as no SIM (`ofono2mm` 0024): its tab
shows *No SIM*, with the button *Manage eSIM*.

## PIN and PUK

The counters and the lock live on the card, not in the phone: a card moved to another phone has
the same tries left. Whether the PIN is asked at start is a setting on the card. A PIN has 4 to 8
digits, a PUK 8. The card blocks the PIN after a number of wrong entries (usually three); then only
the PUK from the provider unblocks it, together with a new PIN. After too many wrong PUKs (usually
ten) the card is unusable for good.

### In Settings

Everything is on the tab of the slot, Settings > Mobile Network > *SIM 1* or *SIM 2*.

| Goal | Steps |
|---|---|
| Enter the PIN after a start | The tab shows *SIM Locked* → *Unlock* → PIN |
| Change the PIN | *SIM Lock* → leave *Lock SIM with PIN* on → *Current PIN*, *New PIN*, *Confirm* → *Apply* |
| No PIN at start | *SIM Lock* → turn *Lock SIM with PIN* off → *Current PIN* → *Apply* |
| PIN at start again | *SIM Lock* → turn *Lock SIM with PIN* on → *Current PIN* → *Apply* |
| PIN blocked | The tab shows *SIM Locked* → *Unlock* → PUK → new PIN, entered twice |

- *SIM Lock* (under *Advanced*, subtitle *Lock SIM with PIN*) opens one page in the list style
  (0068): the switch, below it *Current PIN* once the switch is turned, and with the lock on and
  left on the group *Change PIN*. The rows take digits only; *Apply* below the form becomes active
  when the lengths fit and the new PIN matches its confirmation.
- *Unlock* opens a system prompt (*Unlock SIM card*). Phosh is the system prompter, so it appears
  as a Phosh dialog. With the PIN blocked it asks for the PUK first, then for the new PIN with a
  confirmation field. The tries left show in the prompt when the card reports them, and *Wrong
  password entered* after a failure.
- Before Settings passes a SIM PIN or PUK to the card, Phosh asks for the PIN or password of the
  phone's user (*Authentication is required to unlock the SIM card or to change its PIN lock*),
  once in five minutes. No other app can use or change the SIM lock without that question.
- Phosh does not ask for the PIN by itself after a start. While a SIM is locked, the cellular
  icon in the top bar shows a SIM with a lock; the PIN is entered in Settings.

### The way of a request

| Layer | Enter PIN | PUK | PIN on/off | Change PIN | State |
|---|---|---|---|---|---|
| GNOME Settings (libmm-glib) | `mm_sim_send_pin` | `mm_sim_send_puk` | `mm_sim_enable_pin` | `mm_sim_change_pin` | `Modem.UnlockRequired`, `UnlockRetries`, `Modem3gpp.EnabledFacilityLocks` |
| ofono2mm (ModemManager's API) | `Sim.SendPin` | `Sim.SendPuk` | `Sim.EnablePin` | `Sim.ChangePin` | from oFono's `PinRequired`, `Retries`, `LockedPins` |
| oFono (`org.ofono.SimManager`) | `EnterPin("pin", …)` | `ResetPin("pin", puk, new)` | `LockPin` / `UnlockPin("pin", …)` | `ChangePin("pin", old, new)` | `PinRequired`, `LockedPins`, `Retries` |
| ofono-binder-plugin (`IRadioSim`) | `supplyIccPinForApp` | `supplyIccPukForApp` | `setFacilityLockForApp("SC")` | `changeIccPinForApp` | `getIccCardStatus`, `getFacilityLockForApp` |
| Card | VERIFY PIN | UNBLOCK PIN | ENABLE / DISABLE PIN | CHANGE PIN | status words `63 Cx` (x tries left) |

Entering the PIN or PUK and switching or changing the PIN need ofono2mm's own polkit action
`org.plinius.ofono2mm.sim-lock` (`ofono2mm` 0029, `org.plinius.ofono2mm.policy`), not
ModemManager's `Device.Control`, which the session has without a question. polkit asks through
Phosh for the PIN or password of the phone's user and keeps the answer for five minutes, for the
program that asked only. A question left open for 23 s is closed and the request refused, before
Settings gives up waiting. root (`mmcli`) is not asked.

`ofono2mm` 0005 makes the state right for Settings:

- **`UnlockRequired`** carries the lock oFono names: `pin` becomes `SIM_PIN`, `puk` becomes
  `SIM_PUK`, and `phone`, `network` and the other personalisation locks their ModemManager
  counterparts. With the PIN blocked Settings therefore asks for the PUK, not for a PIN the card
  would refuse. PIN2 and PUK2 guard only fixed dialing and do not make the modem "locked", as in
  ModemManager.
- **`EnabledFacilityLocks`** comes from oFono's `LockedPins` (`pin` → SIM, `pin2` → fixed dialing,
  `phone`, `network`, …). The switch *Lock SIM with PIN* shows the card's real setting, which is
  what lets *Change PIN* appear and the PIN be turned off.

oFono reports `PinRequired`, `LockedPins` and `Retries` anew after each PIN request; ofono2mm passes
the changes on.

## eSIM profiles

Profiles are managed with `lpac`, a local profile assistant after GSMA SGP.22. oFono owns the
modem, so lpac cannot open channels to the card itself: its APDU backend `ofono` (`lpac` 0001) sends
them through `org.plinius.ofono.EuiccChannel`, an interface `ofono-sailfish` 0001 adds on each
modem whose driver has logical channels. The interface opens channels only to the ISD-R (the
eUICC's management application, not the USIM), serves one client at a time, closes its channels
when that client leaves the bus, and gives up on a request after 30 s, since the card restarts
after a profile switch and the request can get lost. On an open channel it passes only what a profile
assistant sends: `STORE DATA` (`80 E2`) and `GET RESPONSE` (`80 C0`) with the channel's number in the
class byte. No `SELECT` and no `MANAGE CHANNEL`: the channel stays on the ISD-R, and none of its
commands reaches the SIM's own applications on another one.

Only root and the system user `plinius-esim` may use the interface. oFono checks that itself: it
asks the bus for the caller's user before any method answers, since the `at_console` rule of
`ofono.conf` lets every local user reach `org.ofono` and a bus rule alone cannot keep the phone's
user out (`plinius-esim.conf` of the `lpac` package lets `plinius-esim` through the bus). The
filter in front of all of oFono's methods ([confinement.md](confinement.md#ofono-itself)) leaves
these channels to this check. Settings
runs lpac through `pkexec` and one of two helpers of the `lpac` package, which start it as
`plinius-esim`:

| Helper | Takes | polkit |
|---|---|---|
| `/usr/lib/plinius-esim/plinius-esim-read` | `chip info`, `profile list` | `org.plinius.esim.read`: allowed in the active session |
| `/usr/lib/plinius-esim/plinius-esim-manage` | `profile enable`, `disable`, `delete`, `nickname`, `download`; `notification process` | `org.plinius.esim.manage`: asks for the PIN or password of the phone's user, then keeps the answer for five minutes for Settings |

Both take the oFono modem path first and refuse any other arguments. So reading needs no
question, and no app changes the profiles without the person's PIN.

### In Settings

On a tab whose card is an eUICC, *Advanced* has the row *eSIM* (*Add, switch and delete
profiles*); the *No SIM* page has the button *Manage eSIM*. Settings finds the eUICC by asking oFono
for the modem with the same IMEI that has `EuiccChannel`, then running `chip info` on it through
`plinius-esim-read`; a plain card or an empty slot gets neither.

| Part | Content |
|---|---|
| *Profiles* | the profiles on the chip, with the operator's icon, *Active*, the provider and *Test profile* where it applies. *Only one profile can be active at a time.* |
| *Add Profile…* | *Activation Code* (it starts with `LPA:1$`; the provider's QR code holds the same text, there is no scanner) and *Confirmation Code (if required)*, then *Download Profile*. A new profile is off until switched on. |
| *eSIM Chip* | *EID* (with a copy button), *Free Memory*, *Specification* (the SGP.22 version) |
| A profile's page | *Label*, *Provider*, *Profile Name*, *ICCID*, *Type* (operator, test or provisioning profile), the switch *Active*, *Delete Profile…* |

- **Switching** uses lpac's refresh flag: the eUICC restarts and the modem sees the new profile at
  once. The network may take a moment after that.
- **Deleting** asks first and works only on a profile that is not active (SGP.22). A deleted
  profile is gone for good; using it again needs a new activation code from the provider.
- **Notifications to the operator.** After each download, switch and deletion Settings sends the
  eUICC's pending notifications (`lpac notification process`). Without internet they stay on the
  chip and go out next time.
- **Labels.** *Label* names a profile in Settings and in Phosh's quick settings instead of the
  provider's name, and goes to the eUICC as the profile's nickname. A nickname set on another
  device is taken over as the label. A physical card gets the same through the field *Label* on
  its *Network* page. The labels are kept by ICCID in the key `labels` of `org.plinius.sim`.
- **Errors** show as a short message with lpac's reason, *Not authorized* when the PIN question
  was cancelled. If the chip cannot be read, the dialog shows *eSIM Not Available* with *Try
  Again*.

### Checking the server

Downloads talk to the provider's SM-DP+ server over TLS. Its certificates are issued below the
GSMA's own root certificates, which are not in the system's trust store. The `lpac` package brings
them (`/usr/share/lpac/gsma-ci-bundle.pem`); for each call the helper writes them together with
the system's CAs to a file of its own and hands it to lpac (`LPAC_HTTP_TRUST_STORE`,
`LPAC_HTTP_SSL_VERIFY=1`). If the server's certificate or name does not check out, Settings asks
first (*Server Not Verified*, default *Cancel*) and repeats the call without the check
(`--unverified`) only on *Continue Unverified*. The eUICC checks the profile's own signature
either way.

### lpac in a terminal

```
pkexec /usr/lib/plinius-esim/plinius-esim-read /ril_1 chip info
pkexec /usr/lib/plinius-esim/plinius-esim-read /ril_1 profile list
```

The helpers take the same commands as for Settings. Any other lpac command needs root, for
instance over SSH:

```
LPAC_APDU=ofono LPAC_APDU_OFONO_MODEM=/ril_1 lpac notification list
```

Without `LPAC_APDU_OFONO_MODEM` the backend takes the first modem on which the ISD-R opens. Every
call prints one JSON result line. Only one client can hold the channels at a time, so a call fails
while Settings is busy with the chip. For a download outside the helpers, give lpac the same trust
store (`LPAC_HTTP_TRUST_STORE` with the system's CAs and the GSMA roots), so that it checks the
server.

## Testing

- `tools/phone-check.py` fails its SIM check with `SIM locked` and the lock oFono names while a
  card waits for its PIN.
- On the phone: `mmcli -m 0` (slot 1) shows `unlock required`, the tries left and `enabled locks`;
  as root, `dbus-send --system --print-reply --dest=org.ofono /ril_0 org.ofono.SimManager.GetProperties`
  shows `PinRequired`, `LockedPins` and `Retries`.
- Try the PUK only with a card whose loss is acceptable.
- Host tests: `tests/gcc/test_gcc_esim_dialog.py` runs the eSIM dialog against a stand-in for
  lpac and oFono (probe, profiles, switching, deleting, labels, the trust store and the question
  before an unverified server); `tests/telephony/test_ofono2mm_sim_state.py` checks when a card
  counts as a SIM.
