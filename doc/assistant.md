# Voice assistant, dictation and speech output

The phone has three speech services of its own: dictation behind the on-screen keyboard's
microphone key, a speech output that every part of the system speaks through, and a voice
assistant on the assistant button that uses both. Speech recognition, the language model and the
voices run on the phone's CPU. The assistant has no account and no server of its own; what goes
out to the internet is listed under [What leaves the phone](#what-leaves-the-phone).

The assistant is optional: it is not in the image, Software offers it under Recommended, and it
is off until it is switched on in Settings.
Dictation and speech output are in the image.

## The parts

| Part | Package | What it does |
|---|---|---|
| Voice assistant | `pocketarch-ai` | `plinius-ai-assistant` (user unit `plinius-ai-assistant.service`), D-Bus `org.plinius.Assistant1`; the app Assistant (`plinius-ai-conversations`) |
| Language model server | `pocketarch-ai`, `llama.cpp` | `llama-server` as user unit `plinius-ai-llm.service`, part of the assistant's unit; `plinius-ai-dictation.service` for dictation with a model of its own, `plinius-ai-image.service` for questions about pictures |
| Speech recognition | `pocketarch-dictate`, `pocketarch-dictate-models`, `pocketarch-dictate-canary`, `sherpa-onnx` | `plinius-dictated`, D-Bus `org.plinius.Dictate1`, started on demand |
| Speech output | `pocketarch-speech`, `pocketarch-speech-voice-*`, `ptts` | `plinius-speechd`, D-Bus `org.plinius.Speech1`, started on demand |
| Assistant button | `pocketarch-assist` | short, double and long press; one of the actions is the voice assistant |
| Settings | `pocketarch-gnome-control-center` | the panels Assistant and Speech Output, Speech to Text on the Keyboard page |
| Light at the notch, notification list | `pocketarch-phosh` (0142, 0143) | shows what the assistant does; hands it the notifications for "Anything new?" |
| Headset button | `pocketarch-pipewire-audio` (0004) | a Bluetooth headset's long press starts a request |
| Sending SMS, dialling | `pocketarch-chatty` (0003), `pocketarch-gnome-calls` (0006), `pocketarch-apparmor` (`plinius.ai`) | Messages and Phone take these requests only from the assistant's AppArmor label ([confinement.md](confinement.md#sms-calls-and-ussd)) |

## What leaves the phone

| What | Where it runs or goes |
|---|---|
| Speech recognition, voice activity detection | on the phone (sherpa-onnx, ONNX models) |
| Understanding a request, writing an SMS or mail, translating, free answers | on the phone (`llama-server`) |
| Speech output | on the phone (ONNX Runtime with espeak-ng, or ptts) |
| Contacts, calendar, messages, call history, files | read on the phone, as evolution-data-server, Messages and Phone hold them; the assistant never waits for a CardDAV or CalDAV server |
| Weather | Open-Meteo (`api.open-meteo.com`, its geocoding for a named place), only when switched on under Online Sources; the phone's location is rounded to two decimal places, about a kilometer |
| Mail | the user's own account in GNOME Online Accounts: SMTP to send, IMAP to read and to file a copy in the Sent folder |
| Language model download | Hugging Face, once, when the user downloads a model in Settings |
| Update check and installation | the project's package server, as in the Software app |
| Music, radio, podcasts, YouTube, maps | the apps the assistant hands the request to (Emilia, the maps app) use the network as they always do |

The language model server has no network at all (see [below](#the-language-model)). Audio is never
written anywhere.

## Switching it on

1. Install `pocketarch-ai`; it brings `llama.cpp`, the recognition models and the speech output.
2. Settings › Assistant › Voice Assistant. The switch on top of the page enables
   and starts `plinius-ai-assistant.service` (`systemctl --user enable --now`); the model server
   goes with it. Only while it is on does the page list the models. It can be switched on before
   there is a language model: the assistant then waits for one (`ConditionPathExists`, the button
   does what is set for it) and starts as soon as a model is chosen, downloaded or added below the
   switch.
3. At its first start the assistant puts itself on a short press of the assistant button, unless a
   press has it already. From then on only Settings › Assistant Button changes the presses.
   Without the button the microphone in the app Assistant starts a request the same way.

The first row of the Assistant panel leads to the button's page. Without `pocketarch-ai` that page
sits on the Keyboard page and the Assistant panel is not listed.

## A request

```
button ─► plinius-assist ─► Assistant1.Press
            music paused, a click, the notch lights up
            Dictate1.StartWith(language, hotwords, microphone)
            utterance (Silero VAD) ─► text (Parakeet)
            rules of the service; stage 1: category, form of address, language (model, grammar)
            stage 2: the details of the category (model, grammar of its own)
            action ─► reply from a template ─► Speech1.Speak(voice of the language)
            microphone open a few seconds for the next request
```

- **Listening.** The request ends three seconds after the button if no word comes. A pause of
  half a second ends an utterance, not the request: whoever speaks on within five seconds is heard
  to the end, and the utterances are one request.
- **Stage 1** asks the model for four short words: one of 13 categories (time, date, battery,
  timer, setting, contact, call, email, message, calendar, music, question, other), how formal the
  request was, and its language. A grammar in llama.cpp allows nothing else.
- **Rules of the service** correct the model where it is known to slip: a question ("Is Wi-Fi
  on?") never switches, sends or calls; "wake me" is an alarm, not a timer; dates, weekdays,
  week numbers (ISO 8601, as GNOME's calendars count) and the time at other places (the time zone
  database) come from the clock, never from the model. Some kinds of request are recognized by rules alone: news, updates,
  apps, photos, maps, the phone's figures, mail and SMS to read, translation, files, weather.
- **Stage 2** runs only for the categories that need details: which setting and value, which
  person and field, whom to call on which line, recipient and text of an SMS or mail, the calendar
  action with the time words as said, the music action and its name.
- **Answers.** Times, dates, percentages and names are put into templates by the service, per
  language and form of address; the model never rewrites a number. Time words ("next Friday at
  three") are worked out by the service too. Only open questions get a free answer from the model,
  in one or two sentences, told to say when it is unsure.
- **Commands** that just happen (torch on, volume down) are carried out without a word; answers,
  questions and failures are spoken.
- **Ending.** Thanks or a goodbye end the conversation; thanks get a short reply.

### The button during a request

| When | The assistant button |
|---|---|
| it listens | ends the request |
| it thinks or speaks | stops it, drops what it heard or worked on, and listens anew |
| it asked a question | counts as "no", then listens anew |
| a voice memo it started records | ends and saves the memo |
| long press set to "Nothing" | only stops, starts nothing |

Music is paused from the button until the request is done and all is said, then it plays on; only
what the assistant paused itself, and not after "Pause", after a request that plays something else,
or without the headset it came from. After a call or a voice memo begun by the request it plays on
once that is over. Players of the phone are paused through MPRIS, an Android app's among them
([android.md](android.md#what-android-plays)). As a key takes a moment to reach Android, the
assistant also mutes Android's running stream in PipeWire at once and sends the pause key of a
headset itself (`pkexec waydroid-plinius-media-key`, no PIN for the active session; it pauses only
an app that plays). The mute ends as soon as the key is answered; a file notes it, so a restart
after a crash lifts it. A game's sound plays on. "Pause", "weiter", "nächstes" and "zurück" and what
plays work with Android's player as with the phone's, shuffle, repeat and winding do not; without a
player on the phone the first four reach Android as keys.

## The language model

`llama.cpp` is built from the release tag for the phone's Cortex-A78/A55
(`armv8.2-a+dotprod+fp16`), as shared libraries, without OpenMP, web UI or OpenSSL. It runs on the
CPU only.

`plinius-ai-llm.service` starts `llama-server` with the model at
`~/.local/share/plinius-ai/models/assistant.gguf`:

- 4 threads on the four big cores (`CPUAffinity=4-7`), context 2048, one slot;
- it listens on a Unix socket in its runtime directory (mode 0700), so no other account and
  nothing from the network can ask it; `RestrictAddressFamilies=AF_UNIX`;
- the home directory is read-only to it, `ProtectSystem=strict`, `MemoryDenyWriteExecute`, a
  system call filter;
- the model is mapped, not locked in memory: when memory runs short the kernel may drop its pages,
  and the next request reads them again (about 14 s once). `OOMScoreAdjust=500` makes the model
  server the first to go when memory runs out; it restarts by itself;
- without a model file the unit does not start (`ConditionPathExists`).

Dictation can have a model of its own, the link `dictation.gguf` in the same folder. A second server
answers with it, `plinius-ai-dictation.service`, confined the same way and independent of the
assistant. Nothing enables it: `plinius-dictated` starts it as one begins to dictate with spoken
corrections on, and stops it when it exits, a minute after the last dictation (`keep-model`). The
first correction waits up to six seconds for the model to be read, then the sentence is typed as
heard. While the assistant runs with the same file, dictation asks its server instead of loading
the model twice.

Questions about pictures, asked in the Assistant app, have a model that sees them, of two files: the
language model and the part that reads pictures (mmproj), the links `image.gguf` and
`image-mmproj.gguf`. Their server is `plinius-ai-image.service`, confined the same way; the first to
go when memory runs out (`OOMScoreAdjust=600`). The app starts it with a question and stops it a
minute after the last answer; should the app end without that, the server gives the model's memory
back after two minutes (`--sleep-idle-seconds`). The app reads the picture, turns it upright, makes
it at most 1024 pixels long and writes it anew as JPEG: that is all the server gets to see.

Right after a start the assistant has the model read its fixed prompts once, so the first request
is as quick as the next.

### Models

Settings › Assistant lists under AI Models what language models are used for, each task with its
model: the voice assistant, dictation (its spoken corrections) and image description. Each opens a page with the choice
of its model. The Voice Assistant page offers it while the assistant is on; the Dictation page always,
its first choice being "Same as Voice Assistant", the default there. The Image Description page has
a list of its own, the models that see pictures, and no switch: without a model the task is off.
The other two list the models of the
catalog, any GGUF file in `~/.local/share/plinius-ai/models` and those llama.cpp
downloaded itself (`llama-server -hf …`, in `~/.cache/huggingface/hub`). Left out are GGUF files
that write no text, told by their header: the picture part of a model (`mmproj`), adapters and
decision models. The catalog comes in the order that serves the phone, told by its memory
(`MemTotal`): below 10 GB, 10 to 14 GB (the 12 GB phones with the Dimensity 7300), 14 GB and more
(the 16 GB Snapdragon 8s Gen 3). A model whose memory (below) would be more than 80 % of `MemTotal`
comes last and cannot be downloaded. A row has the model's name, and Default for Gemma 4 E2B; on
its right, in one column, the choice of an installed model or the download of one not there. The
chosen one is where the task's link leads (`assistant.gguf`, `dictation.gguf`, for pictures
`image.gguf` with `image-mmproj.gguf`); choosing another sets the link. The assistant, while it is on, is restarted with its model server; dictation's server is
stopped and takes the new model the next time one dictates, that for pictures with the next question. A download or an added file is chosen for
the task on whose page it was started. The 80 % count one model: two different ones in use at once
need the memory of both.

The list follows the folders while it is open. If the chosen file is gone, Settings chooses the
default model where that is installed; otherwise the assistant waits for a model and image description
is off. Dictation goes back to the assistant's.

A tap on a row shows what we know of the model: how many of our test's requests it understood,
in how many it recognized the language, how many details it got right, what was measured on the
phone's processor (System › About, `device.conf`), its memory, size and license; and Remove for a
model in the models folder that is chosen for no task (what llama.cpp downloaded is not removed here), or
Download. A catalog model is downloaded with curl from
Hugging Face at a fixed revision, resumed where a download stopped, checked against its SHA-256
and only then put in place. The download is Settings', not the page's: it goes on when the page
is left, the page opened again shows it and starts no second one, and it ends with Settings.

Add in the header bar takes a GGUF file from anywhere (the file chooser portal). It must start as
a GGUF file does; a name the folder has already is refused. On the same file system it gets a
second name in the folder (at once, no storage more); otherwise it is copied there, shown like a
download and one at a time with one. It then becomes the chosen model.

A model that sees pictures is downloaded, added and removed with both its files; a file another task
uses stays, and one that is there already is not downloaded again (with Gemma 4 E2B as the
assistant's model only the part that reads pictures, 1 GB, is missing). One of the user's own is
listed with that part beside it: `mmproj-<name of the model file>` in the models folder, the only
such file in the folder of a llama.cpp download. Add takes it along from the folder of the model.

| Model that sees pictures | Files | License | Memory | In our test |
|---|---|---|---|---|
| Gemma 4 E2B (Q4_0), default | 4.3 GB | Apache-2.0 | 5.6 GB | right about every picture |
| LFM3-VL-2B (Q4_0) | 1.3 GB | LFM Open License 1.0 | 2.6 GB | reads text right, mistakes objects now and then |
| LFM2.5-VL-450M (Q4_0) | 0.3 GB | LFM Open License 1.0 | 0.8 GB | reads text right, invents details |

That test (27.12.2026, on a PC) asked each about three photos, a receipt and a sign.

| Model | File | License | 16 GB phone | 12 GB phone | Below 10 GB |
|---|---|---|---|---|---|
| Gemma 4 E2B (Q4_0) | 3.3 GB | Apache-2.0 | 1, default | 1, default | 1, default |
| Nemotron 3.5 Bolt E4B (Q4_K_M) | 6.2 GB | OpenMDW-1.1 | 2, more exact, slower | 4, slow | 5 |
| Gemma 4 E4B (Q4_0) | 5.2 GB | Apache-2.0 | 3, a little more exact, slower | 2, clearly slower | 4 |
| Qwen3.5 9B (Q4_0) | 5.4 GB | Apache-2.0 | 4, most exact, slow | 5, too slow | 6 |
| Qwen3.5 4B (Q4_0) | 2.6 GB | Apache-2.0 | 5, for dictation | 3, for dictation | 3 |
| Qwen3.5 2B (Q4_K_M) | 1.3 GB | Apache-2.0 | 6, misunderstands more often | 6 | 2 |

Our test (22.12.2026) gave each model the requests of the assistant's own stage 1 and stage 2
prompts, 116 in nine languages, 76 of them with details to check (names, numbers, times, texts),
at temperature 0, without the assistant's rules after the model:

| Model | Understood | Language recognized | Details right | Stage 1 on the Edge 50 Ultra |
|---|---|---|---|---|
| Gemma 4 E2B | 111 | 103 | 69 | 0.47 s |
| Gemma 4 E4B | 112 | 107 | 72 | 1.01 s |
| Nemotron 3.5 Bolt E4B | 109 | 109 | 75 | 1.15 s |
| Qwen3.5 9B | 113 | 115 | 75 | 2.14 s |
| Qwen3.5 4B | 109 | 111 | 70 | |
| Qwen3.5 2B | 103 | 106 | 63 | |

The two Qwen3.5 models were tested on a PC (x86_64); Gemma 4 E2B gave the same there as on the
phone, but for one request's language. On the PC Qwen3.5 4B took about as long against Gemma 4 E2B
as Gemma 4 E4B does on the phone.
Other small models of the time fell short: LFM3 1.7B and K2 Horizon took almost every request for
the time (54 and 56 understood), MiniCPM5 2B (101) and Granite 4.2 3B (103) were weaker and
slower than Gemma 4 E2B.

The prompts, grammars and rules are made and measured for Gemma 4 E2B: on the phone it found the
category and form of address most reliably, in about a second per stage. Settings shows each
model's memory as its file size plus about 2.7 GB for context, speech recognition and the voice.

The Benchmark app measures how fast a phone runs the two Gemma models where Settings has loaded
them: `llama-bench` with the settings of `plinius-ai-llm.service` (4 threads, the file mapped, the
weights repacked), a question of 256 tokens read and an answer of 64 tokens written. Its points
stand apart from the phone's total, which stays comparable on a phone without a model. In tokens
per second, the Plinius next to the running assistant (the median of four runs, 21.12.2026) and
the Edge 50 Ultra:

| | Plinius, reading | Plinius, writing | Edge 50 Ultra, reading | Edge 50 Ultra, writing |
|---|---|---|---|---|
| Gemma 4 E2B | 165 | 9.9 | 230–237 | 19.9–21.8 |
| Gemma 4 E4B | 47 | 4.2 | 60–65 | 10.4–10.7 |

More threads do not help: with all 8 cores the fast ones wait for the slow ones (Edge 50 Ultra,
E2B: 13 instead of 237 tokens per second read).

## Speech recognition

`plinius-dictated` records the microphone through PipeWire, cuts the audio into utterances with
Silero VAD v5 and recognizes each with NVIDIA's Parakeet TDT 0.6B v3 (int8, 25 European languages,
with punctuation), through sherpa-onnx. Each utterance goes to the caller as the signal `Text`;
`Activity` and `Level` tell what it does and how loud the microphone is. Signals go to the caller
only.

- **Memory.** The recognizer needs about 1 GB. It loads on the first `Start()` while the user
  already speaks (the audio is buffered) and the process exits `keep-model` seconds (default 60)
  after the last dictation.
- **A set language.** A caller that knows the language (the assistant, with a language set) starts
  with `StartWith({"language": …})`. An utterance Parakeet took for another language is recognized
  once more with NeMo Canary 180M Flash (de, en, es, fr; about 0.5 GB while loaded); such a text
  comes with the signal `Unsure`.
- **Hotwords.** The assistant passes the words it expects: its command words, the names of the
  contacts, of Emilia's stations, podcasts and artists, and of the apps, each only with its data
  area open (at most 600, read anew after a request when older than ten minutes). Parakeet's beam
  search prefers them a little. Measured on the phone with 20 spoken requests: 11 heard right
  instead of 4.
- **Headset.** `StartWith({"microphone": "headset"})` records from audio-hal-bridge's
  `hal_headset_input` ([hardware.md](hardware.md)); without a voice link after a few seconds the
  phone's microphone takes over.
- **Who may dictate.** The service holds the microphone itself, so only the keyboard and the voice
  assistant may use it, by their enforced AppArmor labels `plinius.stevia` and `plinius.ai`
  ([confinement.md](confinement.md#labels)). Anyone else gets `Error.NotAllowed`.
- **Whom the assistant hears.** Only the service itself, by its label `plinius.dictated`: a "yes"
  from another program that took the name on the bus confirms nothing
  ([confinement.md](confinement.md#the-assistants-ears-and-its-voice)).

**On the keyboard.** Settings › Keyboard › Speech to Text shows a microphone key left of the space
bar in Stevia; tapping it types what one says until it is tapped again. The image brings the model;
without it, switching dictation on installs `pocketarch-dictate-models` first.
**Spoken corrections** ("two cucumbers, no, two peppers" types "two peppers") are a second switch there,
which also stands on top of Settings › Speech Output:
only an utterance with a word of correction goes to a language model, and its answer is taken only if
it consists of the utterance's own words with a few left out. The model is the assistant's, while the
assistant runs, or one chosen for dictation, which needs no assistant.

## Speech output

`plinius-speechd` speaks for the whole system: the assistant, the caller announcement in a
Bluetooth headset, the preview in Settings, and apps through speech-dispatcher (module `plinius`).
`Speak(text, options)` takes `voice`, `rate`, `role` and `target`; `Stop(id)` ends one utterance at
once; `Prepare()` loads the voice ahead. Requests queue in order; text is never logged.

- **Piper** voices run on ONNX Runtime, with espeak-ng turning each clause into phonemes. One
  package per voice (`pocketarch-speech-voice-*`, about 63 MB each, medium quality), 16 voices in
  de, en (US and GB), es, fr, it, nl (NL and BE), pl, pt (PT and BR) and ru, all trained on freely
  usable data. The image has the US English voice; Settings › Speech Output installs others.
- **Phonon** voices (Gradium, through `ptts`) are downloaded by Settings into
  `~/.local/share/plinius-speech/voices` after saying that they are free for personal use only.
- The voice stays loaded `keep-voice` seconds (default 600). The rate (default 1.2) applies to
  every speech output.
- The system speaks in the system language. The assistant asks for the voice of the language it
  answers in, the one chosen in Settings for that language, else its default voice.
- The assistant sends what is to be read out only to the service itself, by its label
  `plinius.speechd` ([confinement.md](confinement.md#the-assistants-ears-and-its-voice)).
- **When it is over.** `Finished(id, completed)` says whether all of the text was said: not when it was
  stopped, when the voice or the player failed, or without a voice for it.

**The microphone after an answer.** The assistant opens it only after `Finished` with
`completed`, never after a time worked out from the text: digits take many times longer than
letters, and a microphone opened during a mail read aloud would hear the mail. If more is said
meanwhile (a timer ran out), it waits for that too. If the text was not said to its end, or the service
went away, the microphone stays closed, nothing that was asked about is done, and the request is
over. Speech that has not ended after 15 minutes is stopped the same way. A voice memo whose
announcement was not said does not record.

**Mail and messages in HTML** come from strangers. Their text is taken out in one pass, from at most
512 KB of the source and at most 16 KB of text, so none of them can keep the assistant busy.

## What the assistant can do

**Locked** says whether it works on the locked phone (with "On the Lock Screen" on); **Asks** marks
what waits for a spoken yes.

| Area | Requests (examples) | Locked | Asks |
|---|---|---|---|
| Time, date, battery | "What time is it?", "And in New York?", "What day is tomorrow?", "What date is next Saturday?", "Which calendar week is it?", "What day is Easter?" | yes | |
| Timer | "Timer ten minutes", "How long is left?", "Cancel the timer" | yes | |
| Alarms (Clocks) | set once or on days, list, switch off, delete, snooze or stop while one rings | yes | switching off, deleting |
| Settings | torch, silent, volume, brightness, Wi-Fi, Bluetooth, mobile data, mobile network, airplane mode, location, hotspot, do not disturb, dark style, night light, rotation, NFC, USB functions, file sharing, VNC desktop, streaming, business card, VPN, keeping the screen on, screenshot | torch, silent, volume, brightness | Wi-Fi off, mobile network off, airplane mode on, hotspot on, file sharing on, VNC on, USB file, network or internet sharing on |
| State | "Is Bluetooth on?", "How bright is the screen?": answered from the phone | yes | |
| Screen off | "Turn the screen off", as the power button does | yes | |
| The phone's figures | mobile data used, screen time, battery use per app | no | |
| Updates | "Are there updates?", "Which?", "Install them", "Restart the phone" | checking only | installing takes the PIN; restarts ask |
| Apps | "Open the camera", "Start Firefox", Android apps too | no | |
| Photo | "Take a photo", "Take a photo in five seconds" (Snapshot) | no | |
| Contacts | number, mail address, address, birthday | no | |
| Calls | by name or digits, a line if named ("at work"); missed calls, "call back" | no | yes |
| Ringing phone | answer, decline, silence, "Who is calling?" | yes | |
| Emergency call | "Emergency call", "Call the police", "Dial 112" | yes | yes |
| SMS | write and send; read unread ones, "Who wrote?", "Reply: …" | no | sending, replying |
| Mail | write and send; "Any new mail?", read the newest three (they stay unread) | no | sending |
| Calendar | a day, a week, a month, "the next three days", "until Friday", the next event, "Am I free tomorrow at ten?"; add, move, delete | no | moving, deleting |
| News | "Anything new?": missed calls, unread messages, other notifications, the rest of today | no | |
| Music | Emilia: by name, genre, station, podcast episode, YouTube, new in subscriptions, voice memo; any player: pause, resume, next, previous, seek, shuffle, repeat, sleep timer, what is playing | player, memo; playing only while Emilia runs | |
| Maps | "Navigate to the station", to a contact's address, "Where am I?" (the maps app) | no | |
| Files and photos | a file by name in Documents, Downloads, Pictures, Music, Videos and Desktop; the photos of a day | no | opening a file found |
| Weather | today and the next six days, here or at a named place | yes | |
| Translation | "How do you say thank you in Polish?", spoken by a voice of that language if installed | yes | |
| Free questions | anything else, answered by the model | yes | |

Notes on some of them:

- **Calendar.** Events are read from every calendar evolution-data-server holds. A new event goes
  into the local calendar at once and is said back ("Added … on Friday at 3 pm"); what is missing
  of title, day and time is asked for one at a time, and "delete it again" takes it back. Moving or
  deleting an event of a series changes only that one. A span the assistant does not understand is
  asked for, never taken for today. Weeks start as Settings › Region › Formats says.
- **Alarms** are those of the Clocks app (`pocketarch-gnome-clocks`, which wakes the phone from
  suspend for them). Without it the assistant says to install Clocks.
- **Nicknames.** Who is said by exactly a contact's nickname is that contact, without a question:
  of two Daniels, the one nicknamed "Daniel" is called, the other by the full name or a nickname of
  their own. It is entered in Contacts (Edit › Show More › Nickname), several separated by commas, and
  goes along with CardDAV. Contacts (`pocketarch-gnome-contacts`) does not save a nickname another
  contact has already; one that comes twice from a server is asked about like any other name.
- **Contacts by sound.** A name heard only roughly alike is asked about ("Did you mean …?"). A
  name confirmed there, or by the yes before a call or message, is learned and found at once the
  next time (at most 200).
- **Music.** Emilia is reached through her MCP interface on the loopback address, with her token
  from the keyring, and only when the MCP interface is switched on in Emilia; the assistant starts
  her if she is closed. Pause, resume and skip go to any player through `playerctl`.
- **Updates** are checked and installed the way Settings does it: `pocketarch-software` checks,
  `plinius-pkg upgrade` installs through pkexec, and Phosh asks for the PIN. While the PIN is asked
  for, "cancel" closes the dialog. The restart an update needs (apps, Phosh or the phone) follows a
  spoken yes.

### Follow-up questions

What the last answer named (events, contacts, numbers, files, alarms, missed calls and chats,
updates, the time or the date) stays in memory for two minutes and is dropped when the phone locks
(updates and the time are nobody's: they stay). "And in Tokyo?" after the time or the date, "And
tomorrow?" or "And the calendar week?" after the date. "Where is the second
one?", "And tomorrow?", "And after that?", "The second one" refer to it, resolved by rules without
the model. After a spoken answer the microphone stays open five seconds for the next request, seven
after a question the assistant asked ("Which one do you mean?"); never on the locked phone. A short
"Sorry?" answers what was heard as letters alone or as a few unsure words, and the context stays.

## Settings › Assistant

| Row | Setting (`org.plinius.ai`) | Default |
|---|---|---|
| Assistant Button | the button's page; there only on a phone with such a button | |
| Voice Assistant | the page: the user unit, enabled or not (off by default), and the link `assistant.gguf` (none) | |
| Dictation | the page: `apply-corrections` of `org.plinius.dictate` (off), and the link `dictation.gguf` | the assistant's model |
| Image Description | the page: the links `image.gguf` and `image-mmproj.gguf` | off |
| Access to Your Data | the page: `data-access`, one switch per area; the row names what is allowed | nothing allowed |
| Wait for Follow-up Questions | `follow-up-listening` | on |
| Form of Address | `address`: Automatic, Formal, Informal | Automatic |
| Language | `language`: Automatic, Deutsch, English, Français, Español | Automatic |
| Read Out New Messages | `read-messages`: Off, Only with a Headset, Always | Only with a Headset |
| On the Lock Screen | `lock-screen` | on |
| Online Sources | `online-sources`: Weather | off |

`history-days` (default 30) sets how long the Assistant app keeps conversations. The assistant
reads all of these at every press of the button.

### Access to your data

Nothing is allowed until it is switched on here. A request into an area that is off is answered with
that, and nothing of it is read.

| Area | What it covers |
|---|---|
| Contacts | numbers, addresses and birthdays; names for calls and messages |
| Calls | calling, missed calls, who is calling |
| Messages | unread SMS, reading them out, sending SMS |
| Email | reading and sending mail, notifications of mail apps |
| Calendar | reading, adding, moving and deleting events |
| Notifications | what other apps report, for "Anything new?" |
| Music and Podcasts | library, stations, podcasts, YouTube and voice memos in Emilia |
| Files and Photos | finding files and showing photos in the user's folders |

An area switched off is neither read nor used, and a request into it gets "No access to … allowed."
Without Contacts, callers and senders are not looked up in the address book. A follow-up into an area switched off
since is dropped. Pausing and skipping music always work.

## Languages

The assistant speaks German, English, French and Spanish: its templates, rules and examples cover
these four. With Language at Automatic it answers in the language of the request, as stage 1 names
it, when the request has three words or more; a shorter one, or one in another language, is
answered in the system language if it is one of the four, else in English. A language set in
Settings wins; dictation then recognizes again in that language an utterance Parakeet took for
another one.

The form of address follows the request (Sie, vous, usted, "please", "could you" are formal),
unless Settings sets it; without any cue the last one stays. Parakeet recognizes 25 European
languages for dictation, the voices cover nine, and the Assistant app, the speech output and
Settings are translated into de, es, fr, it, nl, pl, pt and ru.

## On the lock screen and in confirmations

- **Locked.** Whether the phone is locked is asked of logind at every request (the `LockedHint` of
  the session in front, which Phosh sets with its lock screen); a screen that is off counts as
  locked too, and so does a missing answer. Requests outside the "Locked" column above get "Please
  unlock the phone first." With On the Lock Screen off, every request gets that answer, except an
  emergency call and answering a ringing phone.
- **Emergency calls** come before the lock and the data areas: "Call the emergency number 1 1 2?";
  after a yes, Phone dials it through `org.gnome.Calls.EmergencyCalls`, with the number Phone
  offers for the country the phone is in. If Phone does not take it as an emergency number, an
  ordinary call goes out. The way of the call itself is on
  [emergency-calls.md](emergency-calls.md).
- **A yes** is an answer of its own: at most four words, a yes word ("yes", "ja", "oui", "sí",
  "okay" …) among them and nothing else. A "sure" inside a longer sentence (someone talking nearby,
  a song) confirms nothing. Silence or anything else counts as no, and so does the button.
- **What is read back.** Before a call it names the person and the line; before an SMS or mail the
  recipient and the whole text the model wrote; before a calendar change the event and its old and
  new time.
- **SMS and calls** go through Messages and Phone, which take `SendSms` and `Dial` only from the
  assistant's AppArmor label; the assistant never talks to ModemManager itself
  ([confinement.md](confinement.md#sms-calls-and-ussd)).
- **New SMS read aloud** (Read Out New Messages): not during a call or a conversation with the
  assistant, only with the Messages area allowed, and on the locked phone only with On the Lock
  Screen on. Through the loudspeaker of the locked phone only who wrote is said, never the text.

## Headset

With a Bluetooth headset or car kit as the input, the assistant listens through its microphone.
A long press on the headset sends `AT+BVRA`; `pocketarch-pipewire-audio` 0004 turns it into the
signal `org.plinius.HandsFree1.VoiceRecognition`, and the assistant starts a request as the button
does; pressed again, it ends it. The conversation stays in hands-free until it is over, two rising
notes in the headset say "speak now", two falling ones "nothing heard". A request started from the
phone's button that hears nothing through the headset is listened for once more through the
phone's microphone and answered through the loudspeaker. Music the headset played goes on
afterwards. In hands-free the answers are as loud as the "Calls" slider next to the volume keys
(the headset's hands-free volume, see [hardware](hardware.md#bluetooth-headsets)), not as loud as
the music.

## What shows

- **The notch.** The property `State` of `org.plinius.Assistant1` (`idle`, `listening`, `working`)
  and the signal `Level` drive Phosh's light at the camera (0142): a rim that wobbles with the
  voice while it listens, pulsing waves while it works.
- **The app Assistant** shows the conversations as speech bubbles, the current one live: what was
  heard, what was said, a command carried out without a word as a small mark. It is laid out as
  Chats: the list shows each conversation with an avatar, its title, the time of the last
  turn and that turn below it, the current one with the badge Chats gives unread messages. The title
  is what the conversation is about in two to five words: twenty seconds after a round with nothing
  more to do, the assistant has the language model sum the conversation up (in a thread of its own,
  cut short by a new request) and stores it with the history; without a model, or until then, the
  title is what the user said first. A search finds conversations by their title and anything said
  in them; the chat has Chats' bubbles with their time below and a microphone where Chats has its
  message bar. A turn more than ten minutes after the last starts a new conversation. Conversations can be deleted one by one, all
  at once, or several marked after a long press on one in the list. The assistant sends each turn
  (signal `Turn`) to this app alone, recognized by its AppArmor label, not by its bus name. Its microphone button starts a request as the assistant button
  does (`Press`) and becomes a stop button while the assistant listens, thinks or speaks
  (`Stop`). The assistant takes both only from the button's and this app's AppArmor labels
  (`plinius.assist`, `plinius.ai-conversations`), and a headset's long press only from WirePlumber's
  (`plinius.wireplumber`; [confinement.md](confinement.md#labels)); no other program may open the
  microphone through it.
- **A question about a picture**: the button beside the microphone chooses a picture, which opens a
  conversation of its own with a line to type in (sent empty, it asks what is in the picture); further
  questions about it go in the same line. The answer grows as the model writes it and can be stopped.
  The assistant itself is not needed, only a model under Settings › Assistant › Image Description.
  The picture is deleted with its conversation; with `history-days` 0 both are gone once the app is
  closed.

## Files

| Path | Content |
|---|---|
| `~/.local/share/plinius-ai/models/` | language models; `assistant.gguf` is the link to the chosen one |
| `~/.local/share/plinius-ai/conversations.sqlite` | the conversation history (table `turns`), the conversations' titles (table `titles`) and the pictures asked about, at most 1024 pixels long (table `pictures`), kept `history-days` days, nothing at 0 |
| `~/.local/share/plinius-ai/learned.json` | contact names learned by sound |
| `~/.local/state/plinius-ai/assistant.log` | the log |
| `/usr/share/plinius-dictate/` | Parakeet, Silero VAD, Canary |
| `/usr/share/plinius-speech/voices/`, `~/.local/share/plinius-speech/voices/` | voices from packages, voices downloaded in Settings |

The log holds categories and timings. What was heard and said is written there only for requests
to the phone itself (time, date, battery, timer, alarm, settings, updates) on the unlocked phone;
never for contacts, calls, messages, mail, calendar, files, music or free questions, and never on
the locked phone. The log is the file alone, not the journal. The history, unlike the log, holds
what was said, personal data included; it stays in the home directory.

## Tests

`tests/desktop/test_desktop_plinius_ai*.py` (requests, data areas, news, SMS, Emilia, updates,
hotwords, Spanish, the Assistant app), `tests/desktop/test_desktop_phosh_assistant_glow.py`,
`tests/gcc/test_gcc_ai.py`, `tests/gcc/test_gcc_dictate.py`, `tests/gcc/test_gcc_speech.py`,
`tests/daemons-hw/test_dhw_dictate.py`, `tests/daemons-hw/test_dhw_speech.py`,
`tests/desktop/test_desktop_stevia_dictation.py`. The assistant also has a dry run,
`plinius-ai-assistant --dry "TEXT" …`, which reads contacts and calendar but switches, calls, writes
and sends nothing.
