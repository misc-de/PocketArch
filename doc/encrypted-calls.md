# Encrypted calls

Two PocketArch phones can turn a mobile call into a call that is encrypted end to end. The call
starts as usual on the mobile network. One phone offers encryption with a binary SMS. The other
phone then calls back over Jami, and the encrypted call replaces the mobile one. Nobody needs an
account, and there is no server of ours: Jami's DHT and its relay (`turn.jami.net`) carry the
connection. The audio is protected with TLS and SRTP between the two phones' keys.

State: the service `pocketarch-securecall`, oFono's part and Calls' button (below) are in beta and
start on the phone; a call between two phones has not been tried yet. Settings has the switch of
each SIM and the general settings (below). A phone takes offers only once a SIM's switch is on or a
key is known (see the port below), so between two phones that have not called each other
encrypted, the called phone needs its SIM's switch on. Contacts does not show the feature yet.

## Course of a call

1. The phone that offers sends one binary SMS (77 bytes) to port 16180 of the number called. It
   holds a fresh nonce, the time, and its Jami account and device. A phone sends the offer by
   itself only if the SIM's switch is on and the number qualifies: a mobile number, not silent
   after an offer that went unanswered in the last 30 days, and a contact if the SIM is set to
   contacts only. A person can also send the offer by tapping "Encrypt" during a call, with the
   switch off. The tap works only for a mobile number.
2. On the other phone, oFono hands the SMS to the service and to nothing else: no message, no
   notification. The service checks the SMS before it does anything (format, time window, nonce
   not seen before, limits per number and in all). It then waits for a mobile call from that
   number, and starts libjami while the call still rings.
3. That phone's person agrees to the offer by answering the call, in Calls, with a headset's
   button, or through the service. The phone then sends the nonce to the offering account as a
   Jami message and calls it over Jami. Once TLS stands with the device the offer named, the
   encrypted call replaces the mobile one. The offering phone accepts only a Jami call that
   carries its nonce, then hangs up the mobile call.
4. If no encrypted call comes, the mobile call goes on unencrypted. Calls says so only if the
   person asked for encryption or the other phone was already known.

After the first call, the phone keeps the peer's account and device in its own store
(`peers.db`), never in the address book. If a known number comes back with another key, the
phone warns ("key changed") and any earlier verification no longer counts.

## Parts

| Part | Package | What |
|---|---|---|
| Datagram agent | `ofono-sailfish` 0004 | hands SMS for a port to one agent on the bus (`org.pocketarch.ofono.DatagramManager`) |
| Caller policy | `ofono-sailfish` 0005 | only the label `plinius.securecall` may send these SMS and take the port ([confinement.md](confinement.md#ofono-itself)) |
| Service | `pocketarch-securecall` | user unit; watches the mobile calls in ModemManager, holds the port while the feature is in use, offers `org.pocketarch.SecureCall1` on the session bus |
| libjami | `pocketarch-securecall` | the helper `pocketarch-securecall-jami`, started by the service for a call and ended about 30 s after it: libjami cannot start again in a process it stopped in, and a crash of it ends the helper, not the service |
| Label | `pocketarch-apparmor` | `plinius.securecall`, attached to the service's path, enforced |

The port stays closed until the feature is in use: until a SIM's switch is on or a key is known,
the service registers no agent, and oFono drops SMS on that port. "Receive encrypted calls" off
closes the port in any case.

## In Calls

`pocketarch-gnome-calls` 0009 and 0010. The mobile call stays the call Calls shows from start to
end; there is no second call in the list and no second window.

- **The button:** "Encrypt" sits in the free cell of the call's button grid, right of Hold and
  Dial Pad. It is there only for mobile calls while the service runs, greyed out for a landline,
  short or service number, and never there for an emergency call or a SIP call.
- **Its look follows the call:** pressed while the phone asks for encryption, with a spinner
  while the encrypted call is set up, pressed and greyed once it stands. An offer from the other
  phone makes it pulse in the accent color.
- **A line under "This call is encrypted"** says what is going on: the offer (while ringing,
  "answering accepts it"), "Trying to encrypt…", "Setting up an encrypted connection…", a changed
  key (in the warning color), "not possible", "did not come about". The last two go after 8 s.
- **Answering** a call with an offer goes to the service (`Answer`): Calls shows the call as
  active at once while the Jami call comes up; if it fails, the service answers the mobile call.
- **Replacing:** the service hangs up the mobile call once the encrypted one stands. Calls ignores
  that end, also for 3 s while the encrypted call is still coming up, keeps the call after
  ModemManager has deleted it and ends it when the service says `ended` or goes away. Hanging up
  then goes to the service (`Hangup`).
- **An emergency call** hangs up encrypted calls before it is dialed, and is never offered.

Calls asks `GetCall` for each mobile call once the service is on the bus, and follows `Note` from
the owner of `org.pocketarch.SecureCall1` only: another program cannot make a call look
encrypted. On the phone Calls depends on the service; without it (the x86_64 preview) Calls shows
no button.

## In Settings

`pocketarch-gnome-control-center` 0130, with `cc-plinius-securecall-sim.c` and
`cc-plinius-securecall.c`. Nothing shows without the service.

- **On each SIM card's page** (Mobile Network, below Data Usage): "Try Encrypted Calls
  Automatically", with the subtitle that it sends one SMS to each new number, and below it while it
  is on "For": all mobile numbers or contacts only. `GetSim`/`SetSim` with ModemManager's path of
  the modem; off by default.
- **On the Privacy page**, the group "Encrypted Calls" after Automatic Connections: "Receive
  Encrypted Calls" (`ReceiveOff`, inverted; its subtitle follows `Listening`: ready, ready once a
  SIM tries encrypted calls or another phone is known, or offers ignored), "Hide My IP Address"
  (`HideIp`, with the limit of libjami in its subtitle), "My Key" (`MyKey`, selectable, with a copy
  button) and "Known Phones" (`GetPeers`, each number with the state of its key, and `Forget`).

## `org.pocketarch.SecureCall1`

| Member | |
|---|---|
| `Answer(o call)` | take the offer of a ringing call: the Jami call is set up while it still rings |
| `Encrypt(o call, b on) → b` | ask for encryption during a call, or give it up |
| `Hangup(o call) → b` | end the encrypted call that replaced this call |
| `GetCall(o call) → (s kind, s note)` | for Calls, which may meet a call after its first note: `mobile`, `other` (a landline, short or service number) or `none` (a call the service does not know), and the latest note about the call |
| `GetSim(s modem) → (b automatic, b contacts_only)`, `SetSim(…)` | the switch of the SIM in that modem (oFono or ModemManager path). Kept by a hash of the IMSI: another SIM starts with the switch off |
| `GetPeers() → aa{sv}`, `Verify(s)`, `Distrust(s)`, `Forget(s)` | the known phones and their state |
| signal `Note(s what, o call)` | `offer-for-call`, `trying`, `connecting`, `replaced`, `unencrypted`, `not-possible`, `failed`, `key-changed`, `key-offer`, `ended` |
| `MyKey`, `Listening`, `ReceiveOff`, `HideIp` | properties |

Calls are named by their ModemManager path. The signal carries no number: any program on the
session bus can listen, and the number of a call belongs to the programs allowed to see the
call (ofono2mm 0022).

## Limits

- **IP address:** libjami 17 cannot keep a call on the relay. "Hide my IP address" sends the
  phone's DHT traffic through Jami's proxy, but the peer may still learn the address through ICE.
- **The first call trusts the network:** the SMS's sender proves nothing, and the first key is
  taken as it comes (trust on first use). Comparing symbols on both phones settles it; Contacts
  does not offer that yet.
- **Data of the service:** the Jami account's keys and the store live under
  `~/.local/share/pocketarch-securecall/`. Other programs of the person can read them; only the
  phone's encryption protects them at rest.
- **No post-quantum key exchange:** libjami asks GnuTLS for X25519 and NIST curves only.

## Tests

- `tests/telephony/test_securecall_offer.py`: the SMS format and the gate, with libFuzzer.
- `tests/telephony/test_securecall_engine.py`: both sides of a call as a state machine, the
  store, every row of "when it does not work out".
- `tests/telephony/test_securecall_service.py`: the service on a bus of the test's own, with
  oFono and ModemManager played by the test and libjami as a stand-in. It also checks the
  package, the unit, the label and oFono's grants against each other.
- `tests/telephony/test_securecall_jami.py`: the service's side of the helper, with a stand-in
  helper (start, calls, a crash, a helper that stops reading).
- `tests/telephony/test_ofono_datagram_agent.py`, `test_ofono_caller_policy.py`: oFono's two
  patches.
- `tests/gcc/test_gcc_securecall.py`: both parts in Settings against a stand-in service on a bus
  of the test's own, with the interface taken from `service.cpp`.
- `tests/telephony/test_calls_encrypt.py`: Calls' part. The button's place and looks and their
  translations, the call's course from the service's notes (taken from the patched source, the
  rest of Calls played by the test), and Calls' client of the service on a bus of the test's
  own, with a stand-in service and a program that claims to be it.
