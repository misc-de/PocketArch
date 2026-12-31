# Encrypted calls

Two PocketArch phones can turn a mobile call into a call that is encrypted end to end. The call
starts as usual on the mobile network. One phone offers encryption with a binary SMS. The other
phone then calls back over Jami, and the encrypted call replaces the mobile one. Nobody needs an
account, and there is no server of ours: Jami's DHT and its relay (`turn.jami.net`) carry the
connection. The audio is protected with TLS and SRTP between the two phones' keys.

State: the service `pocketarch-securecall`, oFono's part and Calls' button (below) are in beta and
start on the phone. Encrypted calls between two phones on Wi-Fi work, tried with a mobile network
played by a test program; with SMS between two real SIMs they have not been tried yet. Settings has the switch of
each SIM and the general settings (below). A phone takes offers only once a SIM's switch is on or a
key is known (see the port below), so between two phones that have not called each other
encrypted, the called phone needs its SIM's switch on, and its person taps "Encrypt" once. Contacts does not show the feature yet.

## Course of a call

1. The phone that offers sends one binary SMS (77 bytes) to port 16180 of the number called. It
   holds a fresh nonce, the time, and its Jami account and device. A phone sends the offer by
   itself only if the SIM's switch is on and the number qualifies: a mobile number, not silent
   after an offer that went unanswered in the last 30 days, and a contact if the SIM is set to
   contacts only. A person can also send the offer by tapping "Encrypt" during a call, with the
   switch off. The tap works only for a mobile number. One call sends three offers at most, however
   often "Encrypt" is switched off and on.
2. On the other phone, oFono hands the SMS to the service and to nothing else: no message, no
   notification. The service checks the SMS before it does anything (format, time window, nonce
   not seen before, limits per number and in all). It then waits for a mobile call from that
   number, and starts libjami while the call still rings.
3. That phone's person agrees to the offer. If the offer names the key stored for the number,
   answering the call is enough, in Calls, on the lock screen or with a headset's button. If no key is
   stored for it, answering only answers the mobile call; Calls shows the offer once the call is up,
   and a tap on "Encrypt" takes it ([why](#the-first-call)). The phone then sends the nonce to the offering account as a
   Jami message and calls it over Jami. Once TLS stands with the device the offer named, the
   encrypted call replaces the mobile one. The offering phone accepts only a Jami call that
   carries its nonce, then hangs up the mobile call.
4. An encrypted call can take over ten seconds to come up. After 5 s the phone called answers the
   mobile call, if it still rings; the two talk there, and the encrypted call replaces it once it
   stands. After 20 s that phone gives the Jami call up, so that it cannot come up later: the
   offering phone would take it and hang up the mobile call.
5. If no encrypted call comes within a minute of answering, the mobile call goes on unencrypted.
   Calls says so only if the person asked for encryption or the other phone was already known.

If both phones offer at the same time, the one with the lower device id waits and the other one calls
it: by itself with the stored key, otherwise after the tap. Until then its own offer stays open, so
the phone really called can still take it.

"Hide My IP Address" and "contacts only" depend on the address book. It is asked once as the call
comes or goes out, and nothing waits for it but an automatic offer, 3 s at most; a number it has not
answered for by then counts as no contact.

After the first call, the phone keeps the peer's account and device in its own store
(`peers.db`), never in the address book. A key can also be stored before any call, from the other
phone's QR code (below).

### The first call

An SMS can be sent in anyone's name, so an offer from a number without a stored key says nothing
about who sent it. The phone therefore calls the account in such an offer only if its person taps
"Encrypt" in the call. Answering does not count: a call answered on the lock screen or with a headset
shows no offer, and everyone answers calls. While the call rings, Calls hears nothing of the offer (its
line would say that answering accepts it); libjami starts, which talks to the DHT and not to the
account of the offer. If nobody taps, no account is called and no key is stored.

A tap cannot tell a true offer from a forged one either. What it settles is that the person knows of
it, talks to someone at that moment, and hears who carries on the call. The key is stored as unverified
once the encrypted call stands, and Calls says "Key not verified" until the symbols were compared. If
the wrong person is on the line, "Forget" in Settings takes the key away again. Without the tap, two phones
that never talked before would need a QR code first.

On the calling phone the dialed call is the agreement: it takes the call that brings its nonce, and
stores a first key as unverified too.

## Trusting the other phone's key

A key is in one of four states: **unverified** (taken on the first call or added by hand),
**verified** (the symbols matched, or the code was scanned on the other phone), **changed** and
**untrusted**.

- **A changed key waits for the person.** If a known number offers or calls back with another
  key, the phone does not take it: the encrypted call is not set up, the mobile call goes on, and
  Calls says the key changed. Only tapping "Encrypt" and then "Use New Key" in the dialog
  takes it (`AcceptKey`). The offering side then offers once more and accepts exactly that key
  when it calls back. Before that its first offer stays open for the phone with the stored key: whoever
  read the SMS cannot keep that one out. Until then any earlier verification no longer counts.
- **An untrusted key is blocked.** A number whose symbols differed gets no encrypted call: offers from
  it are dropped, a Jami call from it is refused, and "Encrypt" stays greyed with a warning. Forgetting
  the number in Settings, or adding its key anew, ends that. The service can also block a key on request
  (`Distrust`), but Settings has no button for it.
- **Comparing symbols** settles whether anyone sits between the two phones. During an encrypted
  call either person taps "Compare Symbols"; both phones then show the same 7 symbols (emoji with
  their names, from a list of 64) if nobody is in the middle. The two people read them to each
  other on the call and tap "They Match" or "They Differ" on both phones.
  - Underneath: an X25519 exchange with a commitment over the Jami link (`commit`, `key`,
    `reveal`, `mac`, `cancel` as Jami messages of the type `application/x-pocketarch-sas`). The
    side that starts commits to its public key before it sees the other one, so neither side can
    choose its key to hit given symbols. HKDF-SHA256 over the shared secret and both phones'
    account and device gives 42 bits for the symbols and a key for the closing MAC over each
    side's own account and device.
  - Match on both sides: the key is stored as verified, and Calls shows "Key verified". Differ on
    either side: the key becomes untrusted on both phones, since neither can tell where the man in
    the middle sits. Each message has 30 s, reading the symbols 5 minutes; a timeout or a broken
    message ends the comparison with "did not work out", and the key keeps its state.
- **Adding a key by hand:** Settings shows the phone's own key as a QR code (the text
  `pocketarch-key:1/<account>/<device>`). On the other phone, "Add Phone…" takes the number and
  that key, typed in, or scanned with Camera: Camera's "Open" hands a `pocketarch-key:` link to
  Settings, which opens "Add Phone" with the key filled in. "Scanned on the Other Phone" stores
  the key as verified, since the code came from the phone itself and not over the network;
  otherwise it is stored as unverified. A key added for a number replaces the one known before.

## Parts

| Part | Package | What |
|---|---|---|
| Datagram agent | `ofono-sailfish` 0004 | hands SMS for a port to one agent on the bus (`org.pocketarch.ofono.DatagramManager`) |
| Caller policy | `ofono-sailfish` 0005 | only the label `plinius.securecall` may send these SMS and take the port ([confinement.md](confinement.md#ofono-itself)) |
| Service | `pocketarch-securecall` | user unit; watches the mobile calls in ModemManager, holds the port while the feature is in use, offers `org.pocketarch.SecureCall1` on the session bus |
| libjami | `pocketarch-securecall` | the helper `pocketarch-securecall-jami`, started by the service for a call and ended about 30 s after it: libjami cannot start again in a process it stopped in, and a crash of it ends the helper, not the service |
| Label | `pocketarch-apparmor` | `plinius.securecall`, attached to the service's path, enforced |

Without a Jami identity (libjami could not make an account: a full disk, a broken data folder) the
service ends and stays off until the next login, or until Settings opens the Privacy page, which starts
it over the bus. No failure starts it more than five times in 15 minutes: each start may run libjami for a
minute.

The port stays closed until the feature is in use: until a SIM's switch is on or a key is known,
the service registers no agent, and oFono drops SMS on that port. "Receive encrypted calls" off
closes the port in any case.

## In Calls

`pocketarch-gnome-calls` 0009 to 0013. The mobile call stays the call Calls shows from start to
end; there is no second call in the list and no second window.

<p align="center">
<img src="../assets/call-incoming.webp" width="230" alt="Incoming call: the contact's picture, name and number, a red line saying the call is not encrypted, a red and a green button">
<img src="../assets/call-active.webp" width="230" alt="In a call: the same with the time, and the buttons for mute, speaker, hold, dial pad and encrypt">
<img src="../assets/call-encrypted.webp" width="230" alt="In an encrypted call: a green line saying so, below it Key not verified in orange and the button Compare Symbols">
</p>
<p align="center"><sub>An incoming call, a call, and an encrypted one whose key is not verified yet.
Photo of the cat: gnome-control-center, GPL-2.0-or-later.</sub></p>

- **The line on the encryption** is red for a call that is not encrypted end to end, which is
  nearly every call on the mobile network, and green for one that is. The lock screen shows the
  same line, without the button and the lines below (`pocketarch-phosh` 0191).
- **The button:** "Encrypt" sits in the free cell of the call's button grid, right of Hold and
  Dial Pad. It is there only for mobile calls while the service runs, greyed out for a landline,
  short or service number, and never there for an emergency call or a SIP call.
- **Its look follows the call:** pressed while the phone asks for encryption, with a spinner
  while the encrypted call is set up, pressed and greyed once it stands. An offer from the other
  phone makes it pulse in the accent color.
- **A line under "This call is encrypted"** says what is going on: the offer (while ringing,
  "answering accepts it", for a stored key only), "Trying to encrypt…", "Setting up an encrypted connection…", a changed
  key (in the warning color), "not possible", "did not come about". The last two go after 8 s.
- **A changed key** leaves the button tappable with a warning; tapping it asks "Use the New Key?"
  first. **An untrusted key** greys the button out and says the call is not encrypted.
- **Once encrypted**, the line says "Key verified" (green) or "Key not verified" (orange), and
  "Compare Symbols" sits below the latter. The dialog shows a spinner while the phones agree, then
  the 7 symbols with "They Match" and "They Differ". If the other phone starts, the dialog opens by
  itself. Differing symbols leave a warning that someone may be listening in.
- **Answering** a call that shows an offer goes to the service (`Answer`): Calls shows the call as
  active at once while the Jami call comes up; if it fails, the service answers the mobile call. If the
  service refuses or goes away while the mobile call still rings, Calls answers that one itself.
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

`pocketarch-gnome-control-center` 0130 and 0131, with `cc-plinius-securecall-sim.c` and
`cc-plinius-securecall.c`. Nothing shows without the service.

- **On each SIM card's page** (Mobile Network, below Data Usage): "Try Encrypted Calls
  Automatically", with the subtitle that it sends one SMS to each new number, and below it while it
  is on "For": all mobile numbers or contacts only. `GetSim`/`SetSim` with ModemManager's path of
  the modem; off by default.
- **On the Privacy page**, "Encrypted Calls" is the first row of System, above Location. Its page
  has "Receive Encrypted Calls" (`ReceiveOff`, inverted; its subtitle follows `Listening`: ready, ready once a
  SIM tries encrypted calls or another phone is known, or offers ignored), "Hide My IP Address"
  (`HideIp`, with the limit of libjami in its subtitle), "My Public Key" (`MyKey`,
  selectable, with a copy button), "Show My Public Key as QR Code", "Known Phones" (`GetPeers`, each number with the state of its
  key, and `Forget`) and "Add Phone…" (`AddKey`; with "Scan Code" when Camera is installed).
- **The link handler** `pocketarch-key-handler.desktop` takes `pocketarch-key:` links and opens
  that page with them (`gnome-control-center privacy <link>`): the key goes into "Add
  Phone", nothing is stored before the person taps "Add".

## `org.pocketarch.SecureCall1`

| Member | |
|---|---|
| `Answer(o call)` | take the offer of a ringing call: the Jami call is set up while it still rings. Without a stored key it answers the mobile call |
| `Encrypt(o call, b on) → b` | ask for encryption during a call, or give it up |
| `Hangup(o call) → b` | end the encrypted call that replaced this call |
| `GetCall(o call) → (s kind, s note)` | for Calls, which may meet a call after its first note: `mobile`, `other` (a landline, short or service number) or `none` (a call the service does not know), and the latest note about the call |
| `GetSim(s modem) → (b automatic, b contacts_only)`, `SetSim(…)` | the switch of the SIM in that modem (oFono or ModemManager path). Kept by a hash of the IMSI: another SIM starts with the switch off |
| `AcceptKey(o call) → b` | take the changed key of the call's number, after the person agreed |
| `Compare(o call) → b` | start comparing symbols during an encrypted call |
| `GetSymbols(o call) → ay` | the 7 symbols (0 to 63) once they are there (note `symbols`) |
| `Confirm(o call, b match) → b` | the person's answer: the symbols match or differ |
| `AddKey(s number, s key, b verified)` | store a key by hand; errors `…Error.BadKey`, `…Error.OwnKey` (this phone's key), `…Error.NotMobile` |
| `GetPeers() → aa{sv}`, `Verify(s)`, `Distrust(s)`, `Forget(s)` | the known phones and their state (`unverified`, `verified`, `changed`, `untrusted`) |
| signal `Note(s what, o call)` | `offer-for-call`, `trying`, `connecting`, `replaced`, `unencrypted`, `not-possible`, `failed`, `key-changed`, `key-offer`, `ended`, `untrusted`, `verified`, `compare-request`, `symbols`, `mismatch`, `compare-failed` |
| `MyKey`, `Listening`, `ReceiveOff`, `HideIp` | properties |

### Who may call it

The session bus is open to every program of the person. The service asks the bus who is behind each
call (`GetConnectionCredentials`) before it does or says anything; anyone else gets
`…Error.NotAllowed`.

| Caller | Known by | May |
|---|---|---|
| Phone (GNOME Calls) | the label `plinius.calls`, enforced | `Answer`, `Encrypt`, `Hangup`, `GetCall`, `AcceptKey`, `Compare`, `Confirm`, `GetSymbols` |
| Phone with its profile on Learning or Off | its program file, `/usr/bin/gnome-calls` | `Hangup`, so that no encrypted call goes on after Phone ended it |
| GNOME Settings, also with a scanned key | its program file, `/usr/bin/gnome-control-center`, as it has no label | everything else: `AddKey`, `GetPeers`, `Verify`, `Distrust`, `Forget`, `GetSim`, `SetSim` and the properties |

So no program accepts a changed key, sends offers or says that symbols match in the person's place.
With the profile of Phone on Learning or Off,
Calls starts no encrypted call: its button is missing, or shows once a note of the service comes in, and
then a tap says "not possible". Calls answers a call that shows an offer as a mobile call once the
service has refused; with a stored key the service then sets up the encrypted call, as after answering
with a headset's button.

Calls are named by their ModemManager path. The signal carries no number: any program on the
session bus can listen, and the number of a call belongs to the programs allowed to see the
call (ofono2mm 0022).

## Limits

- **IP address:** libjami 17 cannot keep a call on the relay. "Hide my IP address" sends the
  phone's DHT traffic through Jami's proxy, but the peer may still learn the address through ICE.
- **The first call trusts the network:** the SMS's sender proves nothing, and the first key is
  taken as it comes once the person took part ([above](#the-first-call)), unless a key was added
  from the other phone's QR code before. Comparing symbols on both phones settles
  who is on the other side; until then Calls says "Key not verified".
- **Comparing needs the people:** 42 bits stop an attacker who must guess the symbols, but not
  two people who tap "They Match" without reading them.
- **Data of the service:** the Jami account's keys, the store and the settings live under
  `~/.local/share/pocketarch-securecall/`. Other programs of the person can read and change them; only
  the phone's encryption protects them at rest.
- **No post-quantum key exchange:** libjami asks GnuTLS for X25519 and NIST curves only.

## Tests

- `tests/telephony/test_securecall_offer.py`: the SMS format and the gate, with libFuzzer.
- `tests/telephony/test_securecall_engine.py`: both sides of a call as a state machine, the
  store, every row of "when it does not work out", forged offers, the number of offers, changed and
  untrusted keys, a slow address book, and comparing symbols (asked by either side, both starting at once, broken messages, timeouts).
- `tests/telephony/test_securecall_service.py`: the service on a bus of the test's own, with
  oFono and ModemManager played by the test and libjami as a stand-in, called as Calls, as Settings
  and as a stranger. It also checks the
  package, the unit, the label and oFono's grants against each other.
- `tests/telephony/test_securecall_callers.py`: how a caller is known, from its label, its program file
  and a real bus daemon.
- `tests/telephony/test_securecall_contacts.py`: the address book, with a stand-in for libebook
  whose address books are slow, broken or never answer.
- `tests/telephony/test_securecall_jami.py`: the service's side of the helper, with a stand-in
  helper (start, calls, a crash, a helper that stops reading).
- `tests/telephony/test_ofono_datagram_agent.py`, `test_ofono_caller_policy.py`: oFono's two
  patches.
- `tests/gcc/test_gcc_securecall.py`: both parts in Settings against a stand-in service on a bus
  of the test's own, with the interface taken from `service.cpp`: the QR code, "Add Phone" with
  its refusals, a scanned link and the link handler.
- `tests/telephony/test_calls_encrypt.py`: Calls' part. The button's place and looks and their
  translations, the call's course from the service's notes (taken from the patched source, the
  rest of Calls played by the test), and Calls' client of the service on a bus of the test's
  own, with a stand-in service and a program that claims to be it.
