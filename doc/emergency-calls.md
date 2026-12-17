# Emergency calls

How an emergency call goes from the lock screen to the modem, and how the position reaches the
emergency services (Advanced Mobile Location). This describes the Volla Phone Plinius (Halium 14,
MediaTek modem reached through `ofono-binder-plugin`).

> **Not tested on a real network.** Every step below is built and tested against stand-ins
> of the modem and of the services around it. No emergency call has ever been placed through
> this software on a real network. Do not rely on it.

## Rules for testing

- **Never dial an emergency number to try something out.** It reaches the emergency services
  directly and blocks a line they need; in many countries a false call is an offence. A test call
  only after an agreement with the local emergency services.
- **Choose nothing in the emergency menu.** Opening it and typing on its dial pad is harmless.
  The call button with an emergency number and every row under *Emergency Contacts* dial at once,
  without asking.
- **Never test `emergencyDial` with another number.** An emergency setup may reach the emergency
  services whatever number it carries.
- **Do not set `isTesting`.** The radio logs the value; what it does to the modem is unknown.

## The way of a call

Lock screen → *Emergency* button (or hold the power button → power menu → *Emergency*) →
emergency menu (Phosh) → `org.gnome.Calls.EmergencyCalls` → `Modem.Voice.CreateCall`
(ofono2mm) → `VoiceCallManager.Dial` (oFono) → `binder_voicecall_dial` (ofono-binder-plugin).

| Part | Behaviour |
|---|---|
| Lock screen (`pocketarch-phosh`) | The emergency button sits on the lock screen itself: beside a fingerprint sensor under the display in the lower left corner, otherwise in the middle of the bottom edge. It only opens the menu and is greyed out while the menu is not available. |
| Emergency menu (`pocketarch-phosh`) | Full screen on the lock screen's background, with its own dial pad (the on-screen keyboard stays closed) and *Emergency Contacts* with the numbers of the country. Calls refuses any other number (`not a known emergency number`) and the menu shows an error. While dialing it says "Calling…" and the dial pad is off; if dialing fails, an error dialog appears and the menu opens again after it. A swipe sideways closes the menu; a swipe never places a call. |
| `pocketarch-gnome-calls` | Lists the emergency numbers of the country the phone is in (of the SIM's country while the network's is unknown); the modem's list only when neither country has numbers of its own. The modem's list still decides what is dialed as an emergency call. Dials on a modem whose SIM is present; an empty slot is skipped. See [Calls](#calls). |
| `ofono2mm` | In flight mode it switches the radio on for an emergency number and leaves it on, as Android does. Emergency requests skip polkit, but only for root, the user of the active session on seat0 and members of the group `radio`. |
| oFono | Raises the modem's emergency mode before dialing; it does not tell the driver why. |
| `ofono-binder-plugin` | Emergency mode and no other call up: the emergency setup below. Every other number is dialed as before. |
| `ofono-binder-plugin-ext-mtk` | Ends an IMS emergency call still being set up when the modem reports `imsRedialEmergencyIndication`, so that it is dialed anew. An established call is left alone, as on Android. |

## Order in the plugin

1. `emergencyDial` on the slot's `IRadioVoice`
2. `emergencyDial` on `imsSlotN` (only while IMS is registered)
3. an ordinary `dial`

If the radio refuses a way or does not answer within 15 s, the next one is tried. If an attempt
never connected, the next attempt starts with the other of the first two ways. Once the call has
appeared, a failure ends it as any other call: no second emergency call is set up.

Parameters: category unspecified, no URNs, routing `UNKNOWN` (the modem decides), `isTesting`
false. Order and transaction code 5 come from `BpRadioVoice::emergencyDial` in
`android.hardware.radio.voice-V2-ndk.so`. Android with IMS registered goes through the IMS slot
first; here the radio's slot comes first. Only the AIDL radio is covered; HIDL radios keep dialing
as before.

## Calls

The behaviour also applies to an emergency number dialed in Calls itself.

- **A call is up:** it is hung up, then the emergency number is dialed; if it has not gone after
  5 s, the number is dialed anyway.
- **Answer:** `CallEmergencyContact` returns only once the number was dialed or dialing failed.
- **Trying again:** up to 3 attempts when dialing fails or the call ends without reaching the
  other side. The plugin then starts with the other way. No new attempt once it rang or was hung
  up here. After the last one the signal `EmergencyCallFailed` reports the failure.
- **An incoming call during an emergency call** is ignored: it neither rings nor is hung up,
  because hanging up ends **all** calls further down (ofono2mm `HangupAll`, MediaTek IMS
  `hangupAll`) and with them the emergency call. A call that came in meanwhile stays invisible
  until it ends by itself.

Over IMS the modem's redial indication is part of this: ext-mtk ends the attempt, Calls dials
again, the plugin takes the other way. Android does the same (`handleRedialEccIndication`).

## Known gaps

- **Without a SIM** Calls offers nothing, as it reads the numbers from the SIM. In Germany
  emergency calls require a working SIM; in other countries (Austria, for example) this is a gap.
- **AML sends nothing** yet: no country has a destination (see below).
- **A second, ordinary call:** Calls hangs up a second call, which becomes `HangupAll` further
  down, so a waiting call may end the first one as well. This follows from the code and has not
  been reproduced.

## Advanced Mobile Location (AML)

Package `pocketarch-aml`, following ETSI TS 103 625 V1.3.1, message version 1 (annex A).
Configuration in `/etc/plinius-aml/aml.conf`.

- **Trigger:** `org.ofono.VoiceCallManager.CallAdded` with `Emergency=true` and a state other than
  `incoming` or `waiting`. oFono decides what is an emergency number (network, SIM, 112, 911).
  Callbacks from the emergency services trigger nothing. The service has no D-Bus interface: only
  a real emergency call triggers it.
- **Country:** the network's MCC selects `[Country <MCC>]`. Without `Enabled=true`, `Number` and
  `Port` nothing happens, and GNSS stays off. As shipped, the file holds only `[Country 262]`
  (Germany) with `Enabled=false`: the destinations are agreed between each country's emergency
  services and the operating system providers and are not public.
- **Position:** GNSS through the socket of the gnss-nmea-bridge (connecting switches the receiver
  on, regardless of the location switch, as the standard requires). Radius from GST (σ of
  latitude and longitude) or from the HDOP, `lc=68`. The message goes out at once with a radius of
  at most `GoodAccuracy` (30 m), at the latest after `T1` (20 s) with the best fix so far or with
  `pm=N`. Below `MinBattery` (3 %), when not charging, GNSS stays off and the message goes at once
  with `pm=N`.
- **Message:** IMSI cut to MCC+MNC (rest zeros), IMEI in full or with `IMEI=partial` only the type
  allocation code, `mcc`/`mnc` of the network, `ml` = total length. Packed as GSM 7-bit (TS
  23.038) or with `Packing=legacy` in the bit order of the first implementations (TS 103 625
  6.3.2, note 1).
- **Sending:** `org.ofono.MessageManager.SendDataMessage` (Sailfish oFono only), 8-bit data with
  16-bit ports in the UDH; on a SIM from another country `RoamingNumber` (for example +<CC>112 as
  in GSMA NG.119). Three attempts 5 s apart. Data messages appear nowhere in the message
  history, and neither position nor IMSI/IMEI go into the journal.
- **Not implemented:** HTTPS transport (6.4), Wi-Fi or cell location, a second message, the
  emergency SMS as a trigger.

## Tests

In this repository: the emergency contacts and the numbers per country
(`tests/telephony/test_calls_emergency_contacts.py`), the emergency button and the power menu
(`tests/desktop/`), ofono2mm's authorization of emergency requests (`tests/telephony/`), and AML
on the host (`tests/daemons-hw/test_dhw_aml.py`: packing against TS 23.038, fields, NMEA,
configuration, the service on a private bus with a stand-in oFono and NMEA socket).

Not tested: whether the modem accepts `emergencyDial` and the call comes up with audio, the
`imsSlot` way, whether the radio registers in time after flight mode, the content of
`imsRedialEmergencyIndication`, and Calls, ofono2mm and oFono together in a real call. AML has
never run with a real emergency call.
