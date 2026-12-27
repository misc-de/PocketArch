# Confinement of apps and the session

Native apps run as the person's own user, like the shell, the keyboard and the terminal. What
keeps one app from acting for another is therefore not the user account but the AppArmor label a
process carries: services that do something costly or private (send an SMS, place a call, hand
out the screen or the clipboard) look at the label of the caller and trust only a few. The kernel
makes sure a program cannot take a label it was not started with, and for an SMS or a call through
ModemManager's API any other program has to ask the person first.

This page covers the user session and the apps. The systemd sandboxes of the system services are
on [service-sandboxes.md](service-sandboxes.md); emergency calls, which never wait for any of the
checks below, on [emergency-calls.md](emergency-calls.md).

## The parts

| Part | Package | What it does |
|---|---|---|
| `change_profile` only for system accounts | `plinius-kernel` | an unconfined process of a person cannot choose an AppArmor profile |
| No label in a user namespace | `plinius-kernel`, `ctwo-kernel` | where a program can mount its own file over a trusted one, a path gives no label |
| `kernel.yama.ptrace_scope = 2` | `pocketarch-base` | only root may trace a process |
| AppArmor profiles | `pocketarch-apparmor`, `pocketarch-waydroid` | confinements of services, and labels for the programs services trust |
| Consent for SMS, calls and USSD | `ofono2mm`, `pocketarch-appaccess` | a program without a trusted label that uses ModemManager's API gets a question on the phone |
| Who may change oFono | `ofono-sailfish` | only root and named labels change anything through oFono directly; reading stays open |
| The modem past oFono | `plinius-kernel`, `ctwo-kernel` | no program of a person reaches the radio HALs over binder or sends to a Qualcomm modem over QRTR |
| Requests from outside | `pocketarch-chatty`, `pocketarch-gnome-calls` | other programs cannot make Messages send or Phone dial |
| Privileged Wayland globals | `pocketarch-phoc` | a list of the clients that may get them |
| Virtual mouse and keyboard | `pocketarch-remote` | no program may open `/dev/uinput`; Remote Input gets its device from a helper, by its label |
| Who opens the microphone through a service | `pocketarch-dictate`, `pocketarch-ai` | speech to text and the voice assistant know their callers by label |
| Watching | `tools/aa-denials.sh`, `tools/bus-audit.sh` | what profiles logged, who uses the modem and the privileged globals |

## Kernel

The kernel is built with AppArmor as the default security module, with Yama and with Landlock
(`CONFIG_SECURITY_YAMA`, `CONFIG_SECURITY_LANDLOCK`, set in `prepare()` of `plinius-kernel`).

### Who may choose a profile

Plain AppArmor lets every unconfined process switch itself into any loaded profile
(`change_profile`, or `change_onexec` for the next `exec`). A label would then say nothing about
the program behind it. In this kernel `aa_change_profile()` in `security/apparmor/domain.c`
refuses that to an unconfined task of a regular user, uid 1000 to 60000 (systemd's range for
people), unless it holds `CAP_MAC_ADMIN`. With patch 0006 of the kernels the ids above count as the
person's too, except those of `DynamicUser=` services (61184 to 65519): `/etc/subuid` gives each user
65536 ids from 100000, which `newuidmap` maps into a user namespace, and a setuid file made there
brings them out again. The refusal is `EPERM` and is audited as
"unconfined regular user". Queries (`AA_CHANGE_TEST`) stay allowed, and confined tasks follow the
`change_profile` rules of their profile. Package comments call this change "plinius-kernel 0013";
except for patches 0006 and 0007 it is part of the kernel source commit, not a patch file.

With patch 0007 those rules hold for a person's program in complain mode as well, where AppArmor
would only log. A profile that logs keeps no code out: `plinius.obexd` and `plinius.mmsd` are
attached to their paths, `LD_PRELOAD` runs anybody's code under them, and from there every label was
one write to `/proc/self/attr/current` away. The log names it "regular user, refused in complain
mode too" (behind AppArmor's `ALLOWED`, its word for a profile in complain mode), with `EACCES`. An
SSH session whose profile is set to log only can still drop its label: a rule allows that. System
accounts and root get through in complain mode as before.

System accounts keep the choice on purpose: systemd enters `AppArmorProfile=` of a service after
it has switched to the service's `User=`, without capabilities, so a check on `CAP_MAC_ADMIN`
alone would start every such service without its profile. For the same reason a person's service
manager (`systemd --user`) cannot put a user unit into a profile. Programs of the person get their
profile by attachment to their path instead.

`tests/release/test_release_kernel_patches.py` checks the uid range, the condition and its place
in `aa_change_profile()` (after the request is known, before any label is parsed or replaced);
`test_release_kernel_apparmor_complain.py` runs the function, with AppArmor's audit behind it, for
profiles that enforce, only log or are made up by complain mode.

### No label by path in a user namespace

AppArmor finds a profile by the path of the program as the task's own mount namespace shows it. In a
user namespace of its own (`unshare`, `bwrap`) any program can mount its file over `/usr/bin/chatty`
and start it. With patch 0006 (`find_attach_by_path()` in `domain.c`) a path gives no profile outside
the initial user namespace:

| The task in the user namespace | gets for a path that has a profile |
|---|---|
| unconfined | nothing, it stays unconfined |
| confined, rule `pux` (the application labels) | nothing, unconfined |
| confined, rule `pix` (`plinius.ssh`) | the label it has |
| confined, rule `px` (no profile here has one) | a refusal |
| confined, child profile (`cx`) or a profile the rule names | that profile, as outside |

That is in every row what the task gets for any file without a profile. A profile that restricts a
program does not reach it in such a namespace either. It never held a program that wants out: a copy at
another path has no profile, inside or outside. The profiles that do confine are entered through systemd
or LXC (`change_onexec`), which ask no path and stay as they are; the ones attached to a path are labels,
or only log (`plinius.mmsd`, `plinius.obexd`).

There is no way round by leaving. A task cannot return to the parent's user namespace. It enters a mount
namespace only with `CAP_SYS_ADMIN` in its own user namespace as well, so not from the initial one. And
a file of another mount namespace, started through `/proc/PID/root` or a descriptor handed over, has no
path for an unconfined task and one below `/disconnected` for the application labels. Only
`plinius.ssh` sees such a file under its plain path; its session is trusted itself.

Who runs in a user namespace here:

- **Flatpak, WebKit and the sandboxes of Firefox and Chromium:** none of their programs has a profile.
  Links and files they open go through the portal or the browser's main process outside.
- **User units:** systemd gives one a user namespace for `PrivateTmp=`, `ProtectSystem=`,
  `ReadOnlyPaths=` and the like. A labelled program's unit must have none of them, or the program
  loses its label (`pocketarch-securecall` has seccomp filters instead).
- **System services with `PrivateUsers=`:** get their profile from `AppArmorProfile=`.
- **Waydroid and the Halium container:** privileged containers without an id map, in the initial user
  namespace.
- **Messages or Phone started inside a sandbox** (Distrobox, `bwrap`): no label, so every SMS or call
  asks.

### Kernel settings

`pocketarch-base` installs `60-plinius-hardening.conf` to `/usr/lib/sysctl.d`:

| Setting | Value | Why |
|---|---|---|
| `kernel.yama.ptrace_scope` | 2 | ptrace only with `CAP_SYS_PTRACE`. With the kernel's default (1) a program could start Messages or Phone as its own child and take it over, label included. `gdb` and `strace` need root. |
| `kernel.dmesg_restrict` | 1 | the kernel log only for root |
| `kernel.unprivileged_bpf_disabled` | 2 | no `bpf()` without `CAP_BPF`/`CAP_SYS_ADMIN`; root may set it back without a reboot |
| `net.core.bpf_jit_harden` | 2 | constant blinding for every BPF program |
| `dev.tty.ldisc_autoload` | 0 | line disciplines load only with `CAP_SYS_MODULE` |
| `fs.suid_dumpable` | 0 | no core dumps of setuid programs |
| `fs.protected_fifos`, `fs.protected_regular` | 2 | also in group-writable sticky directories |
| `net.ipv4.conf.{all,default}.send_redirects`, `…secure_redirects`; `net.ipv4.conf.default.accept_redirects`, `net.ipv6.conf.default.accept_redirects` | 0 | the phone is no router, ICMP redirects change nothing |

io_uring is off by default in the kernel source itself (`kernel.io_uring_disabled` starts at 2):
the option cannot be left out of the build without changing a structure the vendor modules use.

`tests/system/test_system_sysctl.py` checks that every line parses as `key = value` (systemd-sysctl
would skip a broken line with only a warning), that no key is set twice, and that ptrace, the
kernel log, BPF and `suid_dumpable` keep these values.

## AppArmor profiles

`pocketarch-apparmor` brings the phone's own profiles to `/usr/share/plinius-apparmor/profiles`.
`plinius-apparmor.service` loads them before `sysinit.target` through `plinius-apparmor-load`,
one by one, so a profile the parser rejects does not keep out the others. Arch's
`apparmor.service` with its roughly 150 profiles stays off: they were never tried on this phone
(the Android container, the lock screen's `unix_chkpwd`, the hotspot's `dnsmasq`).

- **System services** enter their profile through a drop-in,
  `<unit>.service.d/80-plinius-apparmor.conf` with `AppArmorProfile=-plinius.<name>`. The `-`
  lets a service start even when its profile is not loaded.
- **Programs of the person** (apps, user units) are attached by their path, the only way left
  after the kernel change above.
- **Updates** load the profiles through `systemctl restart plinius-apparmor.service`: pacman may
  run in an SSH session, whose label may not load policy. Only without systemd (the image build's
  chroot) the loader runs directly. A program already running keeps its old state until it starts
  again.
- **Switches:** `/etc/plinius-apparmor/off` loads nothing; `/etc/plinius-apparmor/complain` loads
  every profile in complain mode, whatever the profile says.
- **Messages:** the package enables `systemd-journald-audit.socket` with `Audit=keep`, so
  AppArmor's records reach the journal whole instead of through the rate-limited kernel log,
  without switching on the kernel's system call auditing.
- **Settings:** the Access Control page of the Security panel in GNOME Settings lists every profile with
  its mode and compares the loaded ones with `/usr/share/plinius-apparmor/expected`.

A new confinement starts in complain mode: it blocks nothing and logs every access beyond its
rules. `tools/aa-denials.sh [SINCE] [PROFILE]` collects those messages from the phone's journal
and sums them up per profile, operation, access and object; once the rules hold everything the
service did, the profile goes to enforce.

### Confinements of services

| Profile | Program | Entered by | Mode |
|---|---|---|---|
| `plinius.avahi-daemon` | mDNS | drop-in | enforce |
| `plinius.dnsfilter` | `plinius-dnsfilter` | drop-in | enforce |
| `plinius.geoclue` | geoclue | drop-in | enforce |
| `plinius.netlogd` | `plinius-netlogd` | drop-in | enforce |
| `plinius.bluetoothd` | bluetoothd | drop-in | complain (logs) |
| `plinius.cupsd` | cupsd | drop-in | complain (logs) |
| `plinius.gnss-nmea-bridge` | `gnss-nmea-bridge` | drop-in | complain (logs) |
| `plinius.nfcd` | nfcd | drop-in | complain (logs) |
| `plinius.ofonod` | ofono | drop-in | complain (logs) |
| `plinius.ofono2mm` | ofono2mm (`ModemManager.service`) | drop-in | complain (logs) |
| `plinius.wpa_supplicant` | wpa_supplicant | drop-in | complain (logs) |
| `plinius.mmsd` | `/usr/lib/mmsd/main.py` (user unit) | path | complain (logs) |
| `plinius.obexd` | `/usr/lib/bluetooth/obexd` (user unit) | path | complain (logs) |
| `plinius.waydroid` | Android in the Waydroid container | `lxc.apparmor.profile` | enforce |

All of them have `attach_disconnected`: the services run in mount namespaces of their own, and
without the flag AppArmor refuses their paths there even in complain mode. ofono and ofono2mm
carry emergency calls, where a missing rule must never block one.

`plinius.waydroid` comes with `pocketarch-waydroid` and is loaded with the others. Android's root
is the phone's root in a privileged container; the profile allows everything inside the container
and denies the ways out: file systems that reach the kernel or the phone's devices (configfs,
debugfs, tracefs), mounts that would show `/proc` or `/sys` somewhere else, and writes to the
kernel's settings beyond the container's own. The 6.1 kernels' AppArmor checks `mount()` only; what
holds the newer mount calls, and what stays open (`bpf`), is in [android.md](android.md#containment).

### Labels

Some profiles confine almost nothing. They exist so that a service can tell who calls it:

| Label | Program | Entered by | Mode | Trusted by, for |
|---|---|---|---|---|
| `plinius.chatty` | `/usr/bin/chatty` (Messages) | path | enforce | ofono2mm: SMS, calls and USSD without a question |
| `plinius.calls` | `/usr/bin/gnome-calls` (Phone) | path | enforce | ofono2mm: SMS, calls and USSD without a question |
| `plinius.wireplumber` | `/usr/bin/wireplumber` | path | enforce | ofono2mm: `Voice.CreateCall` alone, while enforced (a number dialed on a paired car or headset comes through PipeWire's hands-free gateway); the voice assistant: a headset's long press |
| `plinius.ai` | `/usr/lib/plinius-ai/plinius-ai-assistant` (voice assistant) | path | enforce | Messages: `org.plinius.Chatty1.SendSms`; Phone: `org.plinius.Calls1.Dial`; speech to text: `org.plinius.Dictate1` |
| `plinius.ai-conversations` | `/usr/bin/plinius-ai-conversations` (the app Assistant) | path | enforce | the voice assistant: `org.plinius.Assistant1.Press` and `Stop` (its microphone button), the conversation's turns (signal `Turn`) |
| `plinius.assist` | `/usr/bin/plinius-assist` (the assistant button) | path | enforce | the voice assistant: `org.plinius.Assistant1.Press` and `Stop` |
| `plinius.remote` | `/usr/bin/plinius-remote` (Remote Input) | path | enforce | `plinius-remote-input`: a virtual mouse and keyboard ([below](#virtual-mouse-and-keyboard)) |
| `plinius.dictated` | `/usr/lib/plinius-dictate/plinius-dictated` (speech to text) | path | enforce | the voice assistant: what it hears ([below](#the-assistants-ears-and-its-voice)) |
| `plinius.speechd` | `/usr/lib/plinius-speech/plinius-speechd` (speech output) | path | enforce | the voice assistant: what it has read out, and when that is over |
| `plinius.securecall` | `/usr/lib/pocketarch-securecall/pocketarch-securecall` (encrypted calls, user unit) | path | enforce | oFono: the offer SMS of an encrypted call and its port ([oFono itself](#ofono-itself)) |
| `plinius.ssh` | every SSH session | sshd's drop-in | enforce | ofono2mm: SMS, calls, USSD (PhoneBridge's agent and `mmcli` over SSH) |
| `plinius.phosh` | `/usr/lib/phosh/phosh` | path | complain | phoc: privileged Wayland globals |
| `plinius.stevia` | `/usr/bin/phosh-osk-stevia` | path | enforce | phoc: privileged Wayland globals; speech to text: `org.plinius.Dictate1` |

The application labels (`chatty`, `calls`, `wireplumber`, `ai`, `ai-conversations`, `assist`,
`remote`, `dictated`, `speechd`, `securecall`, `phosh`, `stevia`) allow everything except what would
let another program run its code under them:

- executable mappings (`m`) only from where root alone writes: `/usr`, the directories of Android's
  libraries below `/android` (`system`, `vendor`, `apex`, ...; `/system` and the others are links to
  them) and device nodes. No `LD_PRELOAD` library, plugin or module from anywhere else;
- the places others write to are refused once more by `deny` rules, which hold while a profile only
  logs, too: `/home`, `/root`, `/tmp`, `/var` (`/var/tmp`, and `/var/spool/mail`, which Arch makes
  world-writable), `/run`, `/dev/shm`, mounted sticks (`/run/media`, `/media`, `/mnt`), Android's
  `/data` under each of its names, and `/userdata`, where `/home` is seen a second time;
- none of a file that another mount namespace shows (`/proc/PID/root/…`): it has no path here, and
  `attach_disconnected.path=/disconnected` puts all of these under one name that is denied. The
  library sits in a program's own namespace under a path of its choice, `/opt` for example;
- none of a file without a path, a memfd: denied as `/memfd:`. AppArmor alone does not ask for these;
  the kernel does with patch 0005 of `plinius-kernel` and `ctwo-kernel`;
- programs they start get their own profile or none (`pux`), never the label;
- no `change_profile`.

The voice assistant, the app Assistant and Remote Input are Python programs. What stands at the
labelled path is a small launcher (`plinius-launch.c`), which loads libpython and runs the program's
script itself, with `-I`: `PYTHONPATH` and the person's site-packages are ignored. A script at that
path would not do: the kernel gives the label for its path, and the interpreter opens it by that name
again afterwards. A program that starts it through a symlink of its own can point the link at another
file in between, which then runs under the label.

`plinius.ssh` holds the session from `sshd-session` and PAM to the shell and whatever runs in it,
as root or as the person. Programs with a profile of their own get it when the session starts
them (`pix`), the rest keep the label. A session may only drop the label (`unconfined`) or enter
the Android container's (`plinius.waydroid`, for `lxc-attach`). An app on the phone does not run
under sshd and cannot change its profile, so it cannot get this label. Logging in over SSH takes a
key of the owner and comes only from the networks chosen in Settings (`pocketarch-ssh`, see
[service-sandboxes.md](service-sandboxes.md#left-out-on-purpose)).

Together with the kernel rule and Yama 2, a label names the program that holds it: another program
of the person can neither choose the label, nor start the program as its child and trace it, nor
load its own code into it. Speech to text, the voice assistant and
`plinius-remote-input` take a label only while it is enforced; set to log only, its program no
longer gets through to them. With `plinius.dictated` or `plinius.speechd` set to log only or off the
assistant neither listens nor speaks. (On a kernel without AppArmor it goes by the program file,
which any program of the person can imitate.)

#### The assistant's ears and its voice

Whoever owns `org.plinius.Speech1` on the session bus gets every mail and message that is read out, and
whoever owns `org.plinius.Dictate1` says what the user said, a "yes" to a call for example. Any program
of the person can take such a name while the service does not run. The voice assistant therefore sends
nothing to a name: it starts the service, asks the bus for the process behind it, wants the enforced
label (`plinius.dictated`, `plinius.speechd`), and sends to that process alone; a signal of either
service counts only from there.

A label says which program runs, not who started it, and these two do what their surroundings say. So:

- both take nothing from who starts them. Before anything else they run themselves again with an
  environment of their own (`plinius-own-environment.h`): `PATH`, `HOME` of the account,
  `XDG_RUNTIME_DIR` and PipeWire's configuration in `/usr`, and of the starter's only the address of the
  session bus and the language. The loader's, PipeWire's, PulseAudio's, GSettings' and the other `XDG_*`
  variables are gone, for the recorder and the player too, which are started by their full paths;
- the assistant refuses a process with `no_new_privs` or a seccomp filter (`/proc/PID/status`): under a
  filter with a listener the program that started it would answer its system calls, and say what the
  recorder sent;
- the samples between a service and its recorder or player (`pw-record`, `pw-cat`) go through a socket.
  A pipe, which `GSubprocess` makes by itself, opens for any program of the person as `/proc/PID/fd/N`,
  without tracing: it could write a "yes" of its own into it, or take away what is read out. A socket
  cannot be opened that way (`ENXIO`), and taking the descriptor itself (`pidfd_getfd`) is tracing, which
  Yama refuses.

What stays open: a program of the person that is not in a sandbox can link a stream of its own to the
recorder in PipeWire, write into the memory the recorder and the player share with PipeWire (memfds, which
open as `/proc/PID/fd/N`; the two programs have no label, and none would keep an unconfined program
out), put another PipeWire socket in its place in `/run/user/UID`, or play a voice through the
loudspeaker. So the label says that the words come from speech to text, not that the person said them.
The settings and the voices downloaded in Settings are files in the person's home, which such a program
can change. The other users of the two services (the keyboard, the caller announcement, `plinius-speak`,
GNOME Settings) call them by name and do not look at the label.

What a program knows of another besides its label is no identity: any program of the person moves to
any cgroup of its `systemd --user` (`systemd-run --user --slice=… --unit=…`, or a write to
`cgroup.procs`), and starts any program with its own code in it (`LD_PRELOAD`). So neither a unit's
name nor `/proc/PID/exe` decides who may use a service.

Ways to a label that stay open:

- **A user namespace on a kernel without patch 0006.** A program mounts its own file over a trusted
  one there and gets the label for it. Speech to text, the voice assistant and `plinius-remote-input`
  therefore also refuse a process whose `/proc/PID/uid_map` is not the system's; the other services
  that trust a label do not look.
- **A profile that only logs, on a kernel without patch 0007.** Complain mode then lets
  `change_profile` to a trusted label through ([above](#who-may-choose-a-profile)).
- **A memfd on a kernel without patch 0005.** The rule `/memfd:` then has no effect, and a library
  in a memfd (`LD_PRELOAD=/proc/PID/fd/N`) gets a label with everything it is trusted for: until a
  phone has that kernel, a label holds off a file only.
- **A script with a label.** `plinius.mmsd` (complain, trusted by oFono for the MMS setting) is
  attached to a Python script, so what the launcher avoids is possible there.
- **A display of one's own.** A program can start a trusted app on a Wayland compositor it runs
  itself and press the app's buttons there.

`tests/system/test_system_printer_apparmor.py` checks the loader (each profile on its own, the
switches, an inactive kernel), that `expected` lists exactly the packaged profiles, that every
drop-in names a packaged profile, that the person's programs attach by path and no user unit is
put into a profile, the rules of the trusted labels (enforce, where code may come from, compared
with every world-writable directory of the build chroot, `pux`, no `change_profile`, no inherit) and
the two exits of `plinius.ssh`.
`tests/desktop/test_desktop_label_launcher.py` builds the launcher and runs it,
`tests/daemons-hw/test_dhw_own_environment.py` starts speech to text and speech output with a
stranger's environment and tries to open their samples from another process,
`tests/release/test_release_kernel_apparmor_memfd.py` and `test_release_kernel_apparmor_userns.py` the
kernel's checks from the patched source; the latter also reads the units of the labelled programs.

## SMS, calls and USSD

ofono2mm offers ModemManager's API on top of oFono, and it is what Messages, Phone and other apps
use. Every method call there first goes through polkit (the table in `ofono2mm/authorization.py`
follows ModemManager's own; root needs none). On top of that, three kinds of call need the
consent of the person every time, not covered by polkit's cache:

- `Messaging.Create` (ofono2mm sends on it),
- `Voice.CreateCall`,
- `Ussd.Initiate` and `Ussd.Respond`.

ofono2mm reads the sender's label with `GetConnectionCredentials`. root and the trusted labels
above go through. Any other sender makes ofono2mm call
`org.plinius.AppAccess1.Ask(label, pid, "sms"|"call", number)` on `plinius-appaccessd` (a USSD
request is a call, its detail `USSD <request>`) and wait up to 65 s. No answer, an error or no
daemon: refused, with `Error.Core.Unauthorized` as for a polkit refusal. An emergency call never
waits for consent.

### The question

`plinius-appaccessd` takes `Ask` from root only. It knows an app only by what the kernel vouches
for: a process in an enforced profile cannot run another program than its profile lets it, so its
executable (`/proc/<pid>/exe`) names it, and the desktop file in `/usr/share/applications` whose
`TryExec` (else the first word of `Exec`) is that executable gives its application id. Policy and
counts are kept under that id, as for camera and microphone. Any other process has no id: it is
asked about every time, and "Allow Once" holds only for that process (pid, start time, executable
and label) until it ends.

The question goes only to the agent (`plinius-appaccess-agent`) registered by the account the
process runs as, and appears as Phosh's access dialog with the number:

| Answer | Effect |
|---|---|
| Allow Once | for this process, until it ends |
| Always Allow | the app's policy becomes allow; only for an app with an id, and only an administrator (group `wheel`) may give it |
| Don't Allow | refused; from an administrator it also becomes the app's policy |
| no agent | refused at once |
| no answer within 60 s | refused, the question is taken back |
| phone locked, or the session in front is not this account's | refused at once, with a notification that says what was blocked |

The dialog names an app by its desktop file and a process without an id by the path of its
executable, never by its cgroup or a desktop file it chose itself. The number is shown with digits
and dial characters only ("?" for anything else), so no text of the app reads as the system's.
GNOME Settings shows the rows "SMS" and "Calls" on an app's page once it has a policy or a count
for them.

### Messages and Phone on request of others

Requests from other programs on the session bus:

- **Phone** (`pocketarch-gnome-calls` 0006): a `tel:` or `sip:` URI, `app.dial`, `app.dial-*`
  and `--dial` from outside only fill in the dial pad with the window shown; the person taps Call.
  This holds for emergency numbers too, which stay one tap away. The call buttons inside Phone
  (contacts, history) dial as before. `org.plinius.Calls1.Dial` dials at once, but only for a
  caller with the label `plinius.ai`; anyone else gets `org.plinius.Calls1.Error.NotAllowed`.
- **Messages** (`pocketarch-chatty` 0003): `org.plinius.Chatty1.SendSms(number, text)` sends as if
  typed into the chat with that number, only for `plinius.ai`; anyone else gets
  `org.plinius.Chatty1.Error.NotAllowed`.

The assistant uses both after the person confirmed by voice. It never talks to ModemManager
itself, so `plinius.ai` is not on ofono2mm's list.

Tests: `tests/telephony/test_ofono2mm_authorization.py`, `tests/daemons-security/test_dsec_appaccess.py`
(daemon and agent), `tests/telephony/test_calls_dial_from_outside.py`,
`tests/telephony/test_chatty_send_sms.py`.

### oFono itself

ofono2mm's questions would mean nothing if a program could go to oFono directly. The bus lets
every local user reach `org.ofono` (the `at_console` rule of `ofono.conf`), and Sailfish's access
rules let the group `privileged` do all they know of; the phone's user is in that group, because
nfcd lets only it switch NFC. Many methods have no such rule at all: call forwarding, the SMS
centre, USSD, SIM authentication, push agents.

So oFono asks one filter before any method handler runs (`ofono-sailfish` 0005: a method filter in
oFono's gdbus, set by the built-in plugin `caller_policy`):

| Caller | May |
|---|---|
| everyone | read: every method named `Get…`, `Introspect` |
| root | everything (ofono2mm, NetworkManager, the system services: emergency SMS, satellite, Wi-Fi calling, mobile data) |
| `plinius.mmsd` | `ConnectionContext.SetProperty` (the MMS context's settings and switch), `PushNotification.RegisterAgent` and `UnregisterAgent` (WAP push of MMS) |
| `plinius.securecall` | `MessageManager.SendDataMessage` (the offer SMS of an encrypted call), `DatagramManager.RegisterAgent` and `UnregisterAgent` (its port) |
| the eUICC channels | their own check: root and `plinius-esim` ([sim.md](sim.md)) |
| anyone else | nothing: `org.ofono.Error.AccessDenied`, and a journal line of ofono with the method, the caller's uid and label (no arguments) |

The caller's uid and label come from the bus (`GetConnectionCredentials`) for every method that is
not a reading one. Open: `plinius.mmsd` is still in complain mode and its Python runs without
`-I`, so its label does not yet meet what the [trusted labels](#labels) promise; until it does,
a determined program could reach those three methods through it.

Tests: `tests/telephony/test_ofono_caller_policy.py` (the plugin's code from the patch in a
harness, every row of the table, the bus's odd answers, the gdbus and Makefile hunks).

### The modem past oFono

Below oFono there are two more ways to the modem, and neither asks who calls. The binder devices
are open to every process and the radio HAL sends an SMS for anyone; on the Edge 50 Ultra every
modem service (SMS, voice, USSD, SIM) also answers any QMI client on a QRTR socket. On Android
SELinux closes both. Here the kernel does, for whoever is no service of the phone
(`uid_is_login_or_app()`): uid 10000 and above, except systemd's `DynamicUser=` services and
`nobody` (61184 to 65535). That covers the accounts (32011 to 32999), the subordinate ids of
`/etc/subuid` (from 100000) and Android's apps in Waydroid, which gets the host's binder passed in;
the services of the Android container all have ids below 10000. The real id counts, so a user
namespace changes nothing.

| Patch | Refused | Still open |
|---|---|---|
| 0003, `sock_sendmsg_nosec()` and `__sys_connect_file()` | sending or connecting an `AF_QIPCRTR` socket to the modem's node (0): `EACCES` | the socket itself and every other node, the audio DSP among them: `audio-hal-bridge` runs Qualcomm's audio HAL as the person, and that talks to services over QRTR; the container's daemons, `sm8635-xtra`, the kernel's own sockets |
| 0004, `binder_transaction()` | a transaction to a process that runs as `aid_radio` (1001), where both vendors' radio and IMS HALs run: `BR_FAILED_REPLY` | oFono, ofono2mm, `wifi-calling-bridge`, `plinius-sar` (`aid_radio` and root); every other HAL; Waydroid's own `anbox-*` devices |

One interface of the radio HAL stays open to the session: `audio-hal-bridge` runs as the person and
gets the parameters of a call from qcril's `IQcRilAudio` (`vendor.qti.hardware.radio.am`), without
which a call on the Ultra is silent. The kernel reads the interface name from the data already in
the HAL's buffer, and libbinder in the HAL refuses a call whose name is not the called object's own.
A program could use it to take these parameters: it learns that a call runs and can silence it, no
more.

The limit: the rule knows the HALs by their id. The container's other services all share a few ids
(gatekeeper, KeyMint, the fingerprint and the graphics composer run as `aid_system`), so the session
can still call them, among them services that pass something on to the modem: the secure element
HAL (channels to the SIM's applets), MediaTek's modem monitor `md_monitor` (diagnosis) and Qualcomm's
`dpmQmiMgr` (data policy). What they do for a caller of the session is not known. On QRTR a program
can still announce a service of its own on the phone's node, under the number of a real one.

MediaTek's AT daemon `atcid` passes any AT command on, and the vendor's file has the service manager
start it for whoever asks for its interface. `plinius-device` puts its own file over that one
(`halium-atcid.rc`): only root starts the daemon ([satellite.md](satellite.md)), and it runs as
`radio`, so that patch 0004 covers it too.

Tests: `tests/release/test_release_kernel_modem_access.py` runs the kernel's code from the patched
source for every kind of id, interface and node.

## Privileged Wayland globals

Some Wayland globals of phoc give a client power over others: virtual pointer and keyboard, screen
capture (screencopy, image-copy-capture with its output source, export-dmabuf), the clipboard
(data-control), the input method, layer shell, window lists (foreign toplevel), output management,
power and gamma control, keyboard shortcut inhibition, phosh-private, and the camera over the lock
screen (`plinius_lock_camera_manager_v1`). `pocketarch-phoc` 0052 filters them by a list.

- A client is known by the AppArmor label of its Wayland socket (`SO_PEERSEC`).
- Flatpak apps (with a security context) never get these globals; the session phoc starts itself
  (`-E`) always does.
- The list is `/usr/share/phoc/plinius-privileged.conf`; a copy in `/etc/phoc/` counts instead.
  phoc reads it once at start.

| Mode | Effect |
|---|---|
| `off` | every client gets them, as in upstream phoc |
| `log` | every client gets them; the first bind of each global by a client not on the list is logged with pid, program and label (journal, tag `phoc`) |
| `enforce` | only clients on the list see them; without AppArmor, or when a label cannot be read, a client is only logged |

The file sets the mode. Its list names `plinius.phosh`, `plinius.stevia`,
`plinius.wayvnc` (PhoneBridge's VNC) and `plinius.screenshot`; `pocketarch-apparmor` provides the
first two. Tests: `tests/desktop/test_desktop_phoc_privileged.py`.

## Virtual mouse and keyboard

A program that may open `/dev/uinput` can click and type anywhere, also on the question whether it
may send an SMS. No account may open it (root only, `0600`), and no package of ours gives it away.

`plinius-remote --desktop`, the touchpad and keyboard for the phone's desktop on a TV or over VNC,
needs such a device. It gets it from `plinius-remote-input` (`pocketarch-remote`), a root helper
without capabilities, started per connection by `plinius-remote-input.socket`
(`/run/plinius-remote-input.sock`). The helper makes one fixed device, an absolute pointer with a
wheel and the keys Remote Input has, and passes its open file, if the caller

- has the label `plinius.remote`, enforced,
- runs in the system's user namespace,
- belongs to the account at the phone's screen.

The device ends with Remote Input. Without the label (AppArmor off, the profile off or in complain
mode) Remote Input says that the desktop cannot get a mouse and keyboard; its Bluetooth part works.

This closes uinput, not the Wayland globals: in mode `log` every client outside Flatpak still gets
phoc's virtual pointer and keyboard, and with them the same clicks.

Tests: `tests/desktop/test_desktop_remote_input.py`, `tests/desktop/test_desktop_remote_local.py`.

## Bus audit

`tools/bus-audit.sh` records who uses the modem services and the privileged globals, the inventory
the lists above are drawn from. It runs from the PC:

```
tools/bus-audit.sh start [DAYS]   # logger on the phone, ends by itself after DAYS (1-31, default 7)
tools/bus-audit.sh status         # whether it runs, until when, size of its log
tools/bus-audit.sh fetch          # log to build/bus-audit/; once the logger has ended and the copy checks out, removed from the phone
tools/bus-audit.sh stop           # logger off and gone; the log stays until fetch
```

What needs root runs through `sudo` (one PIN per command), with the script passed inside the
command line, so nothing of it lies in a file the person's account could change first. The logger
(`tools/bus-audit-logger.py`, `plinius-busaudit.service`) runs as root from
`/var/lib/plinius-busaudit` (0700, root's alone); unit and script belong to no package, so updates
leave them alone. It only watches and sends nothing to oFono or ModemManager:

- every caller and method on `org.ofono` and `org.freedesktop.ModemManager1` the first time it is
  seen, with uid, AppArmor label, program path and systemd unit;
- every line of phoc's filter about a client not on its list;
- how often each was seen, once an hour and at the end.

No arguments (numbers, texts), no process ids; a path in a home directory is written with `~`.
`--report FILE…` sums up fetched logs per caller. `tests/system/test_system_bus_audit.py` runs the
logger against a private bus with stand-ins for oFono and ModemManager, and the script against a
fake ssh and sudo.
