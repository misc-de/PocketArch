# doc/

One page per topic, in more depth than [TECHNICAL.md](../TECHNICAL.md). They describe the
current state.

| Page | Topic |
|---|---|
| [android.md](android.md) | Android apps in Waydroid: the container, the image, windows, hardware, app stores, the Settings panel, containment |
| [app-permissions.md](app-permissions.md) | Ask, Allow or Don't Allow per app for cameras, microphone, FIDO keys, network, SMS and calls, and how it is enforced |
| [assistant.md](assistant.md) | dictation, speech output and the voice assistant: models, services, what the assistant can do, its settings |
| [auracast.md](auracast.md) | Share Audio: the phone as an Auracast broadcast source over Bluetooth LE Audio |
| [boot-chain.md](boot-chain.md) | from power-on to systemd, new kernels and ramdisks on trial, the boot menu, failed starts |
| [components.md](components.md) | the parts between Arch Linux ARM and the Android vendor side, where each comes from, the rule for its version |
| [confinement.md](confinement.md) | how apps and the session are kept apart: AppArmor labels, the kernel rule, consent for SMS and calls, phoc's privileged globals |
| [displays.md](displays.md) | the phone's display and second screens: a monitor at the port with Phosh, GNOME, labwc, Sway, XFCE or another X session, the desktop over VNC and on a TV |
| [dns-filter.md](dns-filter.md) | the DNS filter: how lookups reach it, rules and blocklists, upstream servers, the query log, the Settings pages |
| [emergency-calls.md](emergency-calls.md) | the way of an emergency call, retries, Advanced Mobile Location |
| [encryption.md](encryption.md) | LUKS2 on the data partition, the password prompt in the Halium ramdisk, encrypting, recovery |
| [graphics.md](graphics.md) | from an app to the panel: Mali through libhybris, gralloc buffers, phoc on real KMS |
| [hardware.md](hardware.md) | every part of the phone: which Android HAL or kernel interface reaches it, and which package of ours |
| [image.md](image.md) | what `image/mkimage.sh` builds and checks, images for download, PocketArch Installer, the first start, the QEMU preview |
| [mediatek-radio-extension.md](mediatek-radio-extension.md) | MediaTek's radio HAL extension, its transaction codes ([table](mtkradioex-aidl-codes.txt)), SAR |
| [memory.md](memory.md) | zram and the swap file, the threshold, moving swap back to RAM, Settings › System › Memory and Swap |
| [packaging.md](packaging.md) | building, the approval of ALARM versions, signing, the channels beta and stable, updates and rollback on the phone |
| [satellite.md](satellite.md) | what the phone can do with satellite networks for ordinary phones, and how `pocketarch-satellite` detects and treats them |
| [security.md](security.md) | what protects the phone: boot chain check, waits after wrong PINs, SSH, network, known vulnerabilities, the Security panel |
| [service-sandboxes.md](service-sandboxes.md) | the systemd sandbox of each service, how to narrow one down, pitfalls on this phone |
| [sim.md](sim.md) | SIM PIN and PUK, eSIM profiles through lpac and oFono, the Settings pages |
| [sources.md](sources.md) | public sources for the device, the hybris stack, and projects for comparison |
| [standby.md](standby.md) | suspend with the display off, what wakes the phone, the always-on display, battery |
| [wifi-calling.md](wifi-calling.md) | Wi-Fi calling: MediaTek's interface, the Wi-Fi report the modem needs, what the daemon sends; Qualcomm's cnd and IWLAN data service |

## Older references

Comments in some packages still name the maintainer's working notes as `docs/NAME.md`, which are
not part of the repository. They are replaced when a package changes next. Until then:

| Comment names | Page |
|---|---|
| `docs/BOOTKETTE.md` | [boot-chain.md](boot-chain.md) |
| `docs/NOTRUF.md` | [emergency-calls.md](emergency-calls.md) |
| `docs/MTKRADIOEX.md`, `docs/mtkradioex-aidl-codes.txt` | [mediatek-radio-extension.md](mediatek-radio-extension.md), [mtkradioex-aidl-codes.txt](mtkradioex-aidl-codes.txt) |
| `docs/DIENSTE-HAERTEN.md` | [service-sandboxes.md](service-sandboxes.md) |
| `docs/VOWIFI.md` | [wifi-calling.md](wifi-calling.md) |
| `docs/STANDBY.md` | [standby.md](standby.md) |
| `docs/PAKETIERUNG.md` | [packaging.md](packaging.md) |
| `docs/PLAN-SANDBOX.md` | [confinement.md](confinement.md) (what is built of it) |
| `docs/HARDWARE.md` | [hardware.md](hardware.md) |
| `docs/SICHERHEIT.md` | [security.md](security.md) |
| `docs/PLAN-VERSCHLUESSELUNG.md` | [encryption.md](encryption.md) (what is built of it) |
| `docs/PLAN-IMAGE.md` | [image.md](image.md) (what is built of it) |
| `docs/GRAFIK.md` | [graphics.md](graphics.md) |
| `docs/KOMPONENTEN.md` | [components.md](components.md) |
| `docs/PLAN-FREIGABE.md` | [app-permissions.md](app-permissions.md) (what is built of it) |
| `docs/PLAN-KI.md` | [assistant.md](assistant.md) (what is built of it) |
| `docs/PLAN-ANDROID.md` | [android.md](android.md) (what is built of it) |
| `docs/PLAN-AURACAST.md` | [auracast.md](auracast.md) (what is built of it) |

Other `docs/` names have no public page yet; the code and its comments are the reference there.
