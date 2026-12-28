# DNS filter

A small DNS server on the phone answers the name lookups of the phone, of its hotspot and of
devices on its USB network. It blocks what subscribed blocklists and the user's own rules name,
passes the rest to the network's DNS servers or to servers of the user's choice (plain, DNS over
TLS, DNS over HTTPS), and keeps statistics and a query log. It is on from the start; Settings ›
Network & VPN › DNS Filter shows and changes everything. [security.md](security.md#dns-filter)
has the short version.

Like every DNS filter it sees names, not connections: an app or device that resolves names its
own way, through DNS over HTTPS for instance, is not filtered.

## The parts

| Part | Role |
|---|---|
| `plinius-dnsfilter` (`/usr/bin`) | the DNS server: listening sockets, decisions, upstream servers, cache, lists, statistics, log, firewall rules, the D-Bus interface |
| `plinius-dnsfilter.service` | runs it as root in a sandbox, enabled by the package; `ExecStopPost=plinius-dnsfilter --cleanup` |
| `org.plinius.DnsFilter` | its interface on the system bus; D-Bus activation through the unit, so Settings can start it |
| `plinius-dnsfilter.conf` (tmpfiles) | `/run/plinius-dns` and the link `/run/plinius-dns/resolv.conf`, `/run/xtables.lock` |
| install script | `/etc/resolv.conf` → `/run/plinius-dns/resolv.conf`; the first settings and rules on a fresh install |
| `cc-plinius-dnsfilter.c` (`pocketarch-gnome-control-center`) | the DNS Filter group at the top of Network & VPN and its pages |
| profile `plinius.dnsfilter` (`pocketarch-apparmor`) | AppArmor, enforced ([confinement.md](confinement.md)) |

The package is `pocketarch-dnsfilter`. The service needs NetworkManager (the network's servers),
iptables-legacy (the firewall of the phone's own rules, [security.md](security.md#nf_tables)), libsoup (DNS over HTTPS and list downloads) and
glib-networking (TLS).

## How DNS reaches the filter

### The phone itself

`/etc/resolv.conf` is a link to `/run/plinius-dns/resolv.conf`, which is a link again:

| State | `/run/plinius-dns/resolv.conf` leads to |
|---|---|
| filter on and listening | `/run/plinius-dns/stub-resolv.conf`: `nameserver 127.0.0.1`, `options edns0 trust-ad`, and the `search` and `domain` lines of NetworkManager's file, so short names still work |
| filter off, service stopped or not started yet | `/run/NetworkManager/resolv.conf` |

tmpfiles creates the second form at boot, so DNS works before the service runs and without it.
The service switches the link to its stub only once its sockets are bound, and back when it
stops, also after a crash (`ExecStopPost=… --cleanup`); `Restart=on-failure` starts it again
after 2 s. NetworkManager runs with `rc-manager=symlink`: it leaves a link it did not make alone
and keeps writing its own file, which the filter reads. Removing the package restores
NetworkManager's own link.

The filter listens on `127.0.0.1` and `::1`, port 53, over UDP and TCP.

### Apps with a fixed DNS server

A rule in the `nat` table (chain `PLINIUS_DNS_OUT`) redirects port 53, UDP and TCP, of every user
with a logind session (uid 1000 and above, not `nobody`) to the filter. The rules follow logins and
logouts (`UserNew`, `UserRemoved`). System services and the Android vendor container (IMS for
VoLTE among others) run under other users and are not redirected. Switch: "Apps with a Fixed DNS
Server", on by default.

### Hotspot and USB devices

Port 53 arriving on `ap+` (the hotspot) and `usb+` (the USB network) is redirected to port 5300
(chain `PLINIUS_DNS_PRE`), also for devices that use a server of their own. The dnsmasq of the
hotspot and of the USB network stays as it is. The filter sees each device's real address; a
hotspot device is named after its DHCP lease (`/var/lib/NetworkManager/dnsmasq-*.leases`).

Port 5300 is only for these devices: it answers only packets that arrived on `ap*` or `usb*`
(`IP_PKTINFO` for UDP; for TCP the device must be on that interface's subnet), and the firewall
drops port 5300 on every other interface, loopback included. Switch: "Hotspot and USB Devices", on
by default.

### Encrypted DNS of apps and devices

"Refuse DNS over TLS" (on by default) rejects port 853, UDP and TCP (DNS over TLS and over QUIC),
of the session users and of hotspot and USB devices, with a TCP reset or an ICMP error. Clients
then fall back to plain DNS, which the filter sees. Firefox asks for `use-application-dns.net`
before it turns on its own DNS over HTTPS; the filter answers that name with NXDOMAIN, and Firefox
stays with the system's DNS.

### Firewall rules

All rules live in chains of their own (`PLINIUS_DNS_PRE`, `PLINIUS_DNS_OUT` in `nat`;
`PLINIUS_DNS_IN`, `PLINIUS_DNS_OUT`, `PLINIUS_DNS_FWD` in `filter`), for IPv4 and IPv6. Each table
is written in one `iptables-legacy-restore --noflush` call, so no packet sees half of them, the
`filter` table first. The jumps from the built-in chains are inserted once at the top; other
chains are never touched. Switching the filter off or stopping the service removes the chains.

## Deciding

For each name, in this order:

1. Filter off or paused: the name passes unfiltered.
2. `use-application-dns.net`: NXDOMAIN (above).
3. Names the phone needs: NetworkManager's connectivity check, time servers, beaconDB and the hosts
   of the suggested blocklists. No rule blocks them.
4. Own rules for the app that asked (`$app=…`, below); an allowing one wins over a blocking one.
5. Own rules for all apps: allowing before blocking.
6. Allowlist mode: everything else is blocked, except names of the local network and MMS (below).
7. Blocklist mode: a list rule with `$important`, then an exception (`@@`) of any list, then a
   block rule of any list.

Within a set of rules the most specific matching domain counts. A name that passes is also checked
by its CNAMEs in the answer, so a tracker behind a CNAME of the site's own domain is blocked as
well; an allowed name is not checked that way.

A blocked name gets the answer chosen in Settings › Answer for Blocked Names:

| Choice | Answer |
|---|---|
| 0.0.0.0 (default) | A `0.0.0.0`, AAAA `::`, other types an empty answer; TTL 10 s |
| Does Not Exist | NXDOMAIN |
| Refused | REFUSED |

### Allowlist mode

The mode row of the main page switches between Blocklist (the lists and own rules decide) and
Allowlist. In allowlist mode the lists are out of use, exceptions included, and only names that an
own rule allows pass, besides the names of step 3. Names of the local network (below) pass without
a rule as well, and so do the carrier's MMS servers when the MMS service (`user/mmsd.service`)
asks: the hosts of MessageCenter and MessageProxy of each MMS context in oFono, and other hosts of
the MMSC's domain, which mmsd fetches from too. The filter asks oFono again when a modem, an MMS
context or its servers change. Other names of that unit need a rule like any app's: the unit's name
proves nothing, any user can start a unit called mmsd.service. An own rule still blocks all of
these. Login pages of public Wi-Fi networks need a rule or a pause.

A fresh install writes allowing rules for what the phone's own services ask: the package
repositories (ours, Arch Linux ARM and its mirrors), Flathub, pacman's key servers, Arch's security
notices and MediaTek's GPS assistance servers ([hardware.md](hardware.md)). They are ordinary own
rules: they show in Settings, hold in both modes and stay away once removed. A name for which the
user already has a rule, for itself or a domain above it, gets none. Android apps in Waydroid
reach the filter through Waydroid's DNS forwarder and count as one app,
`system/waydroid-container.service`, so a rule for that app holds for all of Android.

## Rules and lists

### Syntax

The same parser reads lists and own rules (`filter.c`):

| Line | Meaning |
|---|---|
| `\|\|example.com^` | example.com and its subdomains (also without `^`, and `.example.com^`) |
| `\|example.com^` | example.com only |
| `@@\|\|example.com^` | an exception |
| `…$important` | beats exceptions of the lists |
| `…$badfilter` | switches the same rule without `$badfilter` off |
| `0.0.0.0 example.com` | hosts format (also `127.0.0.1`, `::`, `::1`): this name only |
| `example.com` | plain domain list: this name only |
| `*.example.com` | example.com and its subdomains |
| `!`, `#`, `[Adblock Plus]` | comments, headers |

Wildcards inside names, regular expressions, element hiding and other modifiers are not supported;
a list's unsupported lines are counted and shown. An own rule may also be a bare domain (it blocks
the domain with its subdomains), an international name (stored as punycode) or a pasted web
address (its host counts). A rule that ends in `$app=<key>` holds for that app only, with the key
as the filter names apps ([below](#which-app-asked)), for example `||example.com^$app=app/firefox`.

### Blocklists

On the first start the list HaGeZi Multi Normal is subscribed and on; nothing is downloaded while
the filter is off. Suggested lists:

| List | What it blocks |
|---|---|
| HaGeZi Multi Normal | ads, tracking, metrics, telemetry, phishing, malware; rarely breaks anything |
| HaGeZi Multi Light | the basics |
| HaGeZi Multi Pro | stricter; now and then a site needs an exception |
| HaGeZi Multi Pro++ | aggressive |
| HaGeZi Threat Intelligence Feeds | malware, phishing, scams, command and control servers |
| HaGeZi DoH/VPN/TOR/Proxy Bypass | encrypted DNS and VPN services |
| OISD Small, OISD Big | ads and tracking; Big also malware |
| AdGuard DNS filter | ads and tracking |
| StevenBlack Unified Hosts | ads and malware, hosts format |

The HaGeZi lists come from the project server's hourly copy
(`repo.pocketarch.eu/dnsfilter/hagezi/`, kept by `tools/list-mirror`), so GitHub does not see
every phone ask. A subscription still on the GitHub address moves to the copy when the filter
loads its lists.

Any other list can be added by its address; lists come only over `https://`. A download may have
at most 32 MB and 2 million rules. It is compiled into a sorted array of 64-bit hashes of the
names with a string table behind it (`compiled/<id>`), read through mmap, so a lookup is a binary
search per label of the name and the rules take no heap. Updates use `If-None-Match` and
`If-Modified-Since`. They come every 24 hours by default (choices from every 6 hours to weekly,
or never), the first check 30 s after the start and at once when the filter is switched on, and
again when the phone comes back online. On a metered connection only lists not yet downloaded are
fetched, unless "Also on Mobile Data" is on; "Update Now" fetches all. After a failed download the
list waits 30 minutes.

A fresh install also adds the own rule `||firebaselogging-pa.googleapis.com^` (telemetry of
Android apps that the default list lets pass); it can be removed like any own rule.

## Upstream servers

### The network's servers

NetworkManager's `DnsManager.Configuration` gives, per interface, its servers, domains, priority
and whether it is a VPN. VPN interfaces come first, then by priority. A name inside a routing or
search domain of an interface goes to that interface's servers (the longest matching domain wins);
every other name goes to all servers in this order. Each server is asked through its own
interface (`SO_BINDTODEVICE`). A domain counts only with at least two labels and not as a public
suffix like `co.uk`, except `lan`, `local`, `internal`, `home` and `localdomain`, so a network that
hands out a search domain such as `com` gets no names through it. Servers that would reach the
filter itself (loopback, any address, the phone's own addresses) are skipped. Without
NetworkManager on the bus the servers come from `/run/NetworkManager/resolv.conf`. The journal
names the servers in use each time they change ("Network DNS servers: …").

### Own servers

Under DNS Servers the user picks "From the Network" or "Your Servers":

| Form | Protocol |
|---|---|
| `192.0.2.53`, `192.0.2.53:5353` | plain DNS over UDP, TCP when the answer is truncated; an address, not a name |
| `tls://dns.example` | DNS over TLS, port 853 unless given; one connection per server with pipelined questions, closed after 20 s without questions |
| `https://dns.example/dns-query` | DNS over HTTPS through libsoup (POST, `application/dns-message`) |

Suggestions are Quad9, Cloudflare, Mullvad, DNS4EU, Digitalcourage and Google, each with DNS over
TLS or HTTPS. "Test" asks a server for `example.com` and shows the time.

The host names of encrypted servers and of list downloads are looked up by a resolver of the
service's own, never through the filter, and those answers do not enter the cache. It asks the
user's servers first, then the network's: also when a server does not know the name, since an
encrypted server at home or at work may be known to its network only. An encrypted server with a
name is never asked for the name of an encrypted server, as it needs such a lookup itself; one
written as an address (`tls://9.9.9.9`) is. For the suggested servers the service knows the
addresses and uses them when no server has answered within a second, so they work on a network
without a working DNS; the certificate has to match the name in any case.

With own servers, some names still go to the network:

- **Local names** ("Local Names from the Network", on by default): single labels, `.local`, `.lan`,
  `.internal`, `home.arpa`, reverse zones of private and link-local addresses, and the routing and
  search domains of the networks (a router's name, a VPN's company domain).
- **Login pages:** while NetworkManager reports a captive portal, all names go to the network's
  servers until the user has signed in; the rules still apply.

### Order, failures, answers

The servers of a question are tried in order, 1.5 s each over UDP and 3 s over TCP, TLS or HTTPS, 8 s for
the whole question; a server with three failures in the last minute goes to the end. SERVFAIL,
REFUSED and NOTIMP count as a failure, unless no other server is left. An answer that does not
match the question is ignored. The "DNSSEC validated" bit (AD) is passed on only from DNS over TLS
or HTTPS; from plain servers it is removed, since anyone on the path could set it, and glibc trusts
it through `trust-ad` in the stub file.

The cache holds 4096 answers for their TTL (at most a day, negative answers at most 300 s). It is
flushed when the network, the servers, the mode or the pause change.

## Which app asked

For a question of the phone itself `appid.c` finds the asking socket through `sock_diag` (UDP or
TCP, by the question's source address and port) and reads its cgroup id
(`INET_DIAG_CGROUP_ID`), the inode of the cgroup's directory. A scan of `/sys/fs/cgroup`, at most
once a second for an unknown id, maps it to a path, and `cgroup-unit.h`, shared with
`plinius-energy` and `plinius-datausage`, turns the path into a key:

| Key | Who |
|---|---|
| `app/<desktop id>` | an app started by the shell, Flatpak, autostart or D-Bus |
| `user/<unit>` | another unit of the user |
| `system/<unit>` | a system service |
| `android/uid_<N>` | a process in an Android container, by its uid |
| `kernel` | the root cgroup |

Settings shows the app's name and icon for a key. Questions of hotspot and USB devices have no
app; rules per app do not apply to them.

## Query log and statistics

The **query log** is a ring buffer of 5000 questions by default (1000, 5000 or 20 000 in
Settings): time, name, type, client, app, decision with its reason, the answer, the server and the
response time. It is kept in memory only, unless "Keep after Restart" is on (`querylog`, saved
hourly and when the service stops). The **statistics** count per hour (questions, blocked, from
the cache, failed, response time, the most blocked names) and per day (names, clients, apps,
servers, and pairs of asker and name), for 7 days by default (1 to 90 days). They are saved hourly
and when the service stops (`stats`).

The statistics stay bounded: per day the 300 most asked names of each table and 1000 asker-name
pairs, per hour 50 blocked names; names longer than 253 characters or with characters other than
letters, digits, `-` and `_` count only in the totals; beyond 8 MiB the oldest days lose their
names and keep their counts; a file over 16 MiB is not read.

New entries go out live as the signal `Logged`, in batches every 500 ms, only to clients that
called `Watch()`.

## Access

The bus policy lets anyone call `org.plinius.DnsFilter`; the service itself answers only root and
the user of the active session on seat0, and that user only as an administrator (group `wheel`):
the servers, lists and rules act for every account, and the log and statistics hold the names
every account looked up. The properties `Servers` and `Lists` (a DoH address can carry a personal
profile, a list address a token) are readable only under the same condition, and their changes
are sent only to watchers. No PIN is asked.

## The service

- **Sandbox** ([service-sandboxes.md](service-sandboxes.md)): root with `CAP_NET_BIND_SERVICE`
  (port 53), `CAP_NET_ADMIN` and `CAP_NET_RAW` (iptables-legacy, `SO_BINDTODEVICE`);
  `ProtectSystem=strict` with `/run/plinius-dns` and `/run/xtables.lock` writable, its state in
  `/var/lib/plinius-dnsfilter` (0700); secrets of other services made inaccessible (shadow, SSH,
  Wi-Fi connections, Bluetooth, biometrics, PIN guard, encryption); `MemoryHigh=192M`,
  `MemoryMax=256M`. No GSettings and no proxy (`GSETTINGS_BACKEND=memory`,
  `GIO_USE_PROXY_RESOLVER=dummy`).
- **Load:** at most 1024 questions in flight, 256 of them for one app or device; beyond that
  SERVFAIL at once. TCP: 64 connections of the phone, 32 of hotspot and USB devices (8 per device),
  10 s between questions, 120 s at most per connection; when all places are taken a new connection
  ends the oldest of its kind.
- **Off:** without a settings file the filter is off. While it is off the service leaves after
  120 s unless a client watches; D-Bus starts it again when Settings asks.
- **Pause:** 1 minute to 8 hours in Settings (the service takes up to 7 days); it survives a
  restart (`paused-until`).

Options for tests: `--session` (session bus), `--no-system` (leaves `resolv.conf` and iptables
alone), `--port`, `--state-dir`, `--link-dir`, `--ignore-portal`.

## In Settings

Network & VPN › DNS Filter (row subtitle "Filter ads, trackers and malware"):

| Page | Content |
|---|---|
| main | "Block Ads and Trackers" switch, status (On, Paused, No Network, Not Working, Off), Mode (Blocklist, Allowlist), Pause (1 minute, 10 minutes, 1 hour, 8 hours) and Resume, the last 24 hours: queries, blocked, average response time, a chart per hour |
| Query Log | each name once, the one asked last on top, live; search and a filter (All, Blocked, Allowed); "Partially blocked" where only some queries were |
| a name | its decision and its queries grouped by app; Block Globally, Unblock, Remove Exception, and per app Block for App or Unblock for App |
| Statistics | 24 hours, 7 or 30 days: totals, answered from the cache, rules of the lists, Most Asked, Most Blocked, Apps, Devices, DNS Servers; a tap on an app or device lists its names; Clear Statistics |
| Blocklists | subscribed lists with switch, rules, last update or error; Add List (suggestions or a web address); Updates interval, Also on Mobile Data, Update Now |
| Own Rules | block or allow a domain, with or without subdomains; rules for one app show "· only <app>" |
| DNS Servers | From the Network (with the servers in use) or Your Servers, Test, Suggestions, Local Names from the Network |
| Settings | Answer for Blocked Names; Hotspot and USB Devices, Apps with a Fixed DNS Server, Refuse DNS over TLS; Keep after Restart, Keep the Last, Clear Query Log; statistics Keep For |

`gnome-control-center network plinius-dnsfilter-log` (also `-stats`, `-lists`, `-rules`,
`-servers`, `-settings`) opens a page directly. Without the package the group is missing.

## Files

| Path | Content |
|---|---|
| `/var/lib/plinius-dnsfilter/settings` | key file, group `[filter]`: `enabled`, `allowed-only`, `block-mode`, `custom-servers`, `servers`, `local-via-network`, `shared-clients`, `redirect-dns`, `block-encrypted-dns`, `keep-log`, `log-size`, `stats-days`, `update-hours`, `update-on-mobile`, `paused-until` |
| `/var/lib/plinius-dnsfilter/lists` | subscribed lists with address, ETag and state |
| `/var/lib/plinius-dnsfilter/compiled/` | the compiled lists |
| `/var/lib/plinius-dnsfilter/rules` | own rules, one per line |
| `/var/lib/plinius-dnsfilter/stats`, `querylog` | statistics, the saved query log |
| `/run/plinius-dns/resolv.conf`, `stub-resolv.conf` | the link and the stub (0644) |

## Tests

`check()` of the package (`test-dnsfilter.c`: parser, sets, DNS messages);
`tests/daemons-security/test_dsec_dnsfilter_*.py` with the harnesses in
`tests/daemons-security/c/` (rules, sets, wire format, app keys, the running daemon with its
resolv.conf link, firewall rules and D-Bus API); `tests/gcc/test_gcc_dnsfilter.py`.
