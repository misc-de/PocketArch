# doc/

One page per topic, in more depth than [TECHNICAL.md](../TECHNICAL.md). They describe the
current state.

| Page | Topic |
|---|---|
| [boot-chain.md](boot-chain.md) | from power-on to systemd, new kernels and ramdisks on trial, the boot menu, failed starts |
| [confinement.md](confinement.md) | how apps and the session are kept apart: AppArmor labels, the kernel rule, consent for SMS and calls, phoc's privileged globals |
| [emergency-calls.md](emergency-calls.md) | the way of an emergency call, retries, Advanced Mobile Location |
| [mediatek-radio-extension.md](mediatek-radio-extension.md) | MediaTek's radio HAL extension, its transaction codes ([table](mtkradioex-aidl-codes.txt)), SAR |
| [packaging.md](packaging.md) | building, the approval of ALARM versions, signing, the channels beta and stable, updates and rollback on the phone |
| [service-sandboxes.md](service-sandboxes.md) | the systemd sandbox of each service, how to narrow one down, pitfalls on this phone |
| [standby.md](standby.md) | suspend with the display off, what wakes the phone, the always-on display, battery |
| [wifi-calling.md](wifi-calling.md) | Wi-Fi calling: MediaTek's interface and where the hand-over stops |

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

Other `docs/` names have no public page yet; the code and its comments are the reference there.
