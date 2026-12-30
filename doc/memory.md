# Memory and swap

The phone swaps to two areas: Android's zram, compressed memory in RAM, and a swap file on the
home file system behind it, written only once zram is full. `pocketarch-swap` adds the file and
sets how readily the kernel swaps; Settings › System › Memory and Swap shows what RAM and swap
hold and changes both.

## The parts

| Part | Role |
|---|---|
| `plinius-swap-set` (`/usr/lib/plinius-swap`) | the one tool that changes swap: `apply`, `enable`, `disable`, `size`, `swappiness`, `drain`, `remove` |
| `plinius-swap.service` | runs `plinius-swap-set apply` at boot; enabled by the package |
| `/etc/plinius-swap.conf` | the choices (a `backup` file of the package) |
| `org.plinius.swap.policy` | polkit action `org.plinius.swap.manage` for `pkexec plinius-swap-set` |
| `cc-plinius-swap.c` (`pocketarch-gnome-control-center`) | the Memory and Swap page in System |
| `60-plinius-zram.rules` (`mt6878-device`) | the link `/dev/block/zram0` on the host |
| `vienna-zram` (`vienna-device`) | on the Edge 50 Neo: the kernel's own zram instead of Motorola's |

## Two swap areas

| Area | Size | Started by | Used |
|---|---|---|---|
| zram (compressed in RAM, no flash writes) | as large as the RAM | Android's init in the container (`swapon_all` at `on boot`) | first |
| `/home/.plinius-swap/swapfile` | 8 GiB by default | `plinius-swap.service` | once zram is full |

The file gets no priority of its own, so the kernel gives it a negative one, below zram, which was
switched on before it. The page's switch and size cover only the file; zram always runs.

Android's init names its zram `/dev/block/zram0`, a path of the container's own `/dev`, and the
kernel keeps that name in `/proc/swaps`. A udev rule of `mt6878-device` creates the same link on
the host, so udisks and the tool find the device by that name; udisks still ignores zram.

On the Edge 50 Neo the vendor's `init.mmi.overlay.rc` unloads the kernel's zram and loads Motorola's
`moto_swap` in its place. That module counts references to memory cgroups on the assumption that it
is there before the first of them; here systemd's come first, and as they went the kernel freed them
while still using them, and crashed under memory pressure. `vienna-zram` binds the vendor's file
without these two lines over it before the container starts, so Android's init sets up the same swap
on the kernel's zram. The Edge 50 Ultra's `moto_swap5` has no such hooks and stays.

## At boot

Android's init sets `vm.swappiness` to 100 at `on init`, before it switches zram on at `on boot`.
`plinius-swap-set apply` therefore waits for zram in `/proc/swaps`, up to 90 s, then sets the
threshold from the configuration and switches the file on or off as configured. The unit uses
`Type=exec` and holds up no other unit while it waits; it starts after `lxc-android-config.service`
and needs `/home` mounted.

The file is made at the first boot on the phone, not in the image: `fallocate` reserves it without
writing (fast, no wear, unwritten blocks read back as zeros), then `mkswap`. It is made anew when
its size differs from the configuration or `swapon` refuses it (a broken signature). 2 GiB of the
storage stay free next to it. Exit codes 4 (no room) and 5 (no suitable storage) count as success
for the unit: a state of this phone, not a failed boot.

The service runs as root with only `CAP_SYS_ADMIN` (for `swapon`), no network and a system call
filter, but without a mount namespace: the kernel records a swap file's path as the process that
switched it on sees it, and a path from a namespace of its own would be found by nobody else
([service-sandboxes.md](service-sandboxes.md)).

## Where the file may live

- **Not on the root file system:** root can be an image on a loop device (`rootfs.img`), and
  paging through a loop device can deadlock under memory pressure. The file is on `/home`; if
  `/home` itself is on a loop device, the tool refuses (exit 5).
- **Not outside the encryption:** if the root file system sits on dm-crypt, also through the
  backing file of its loop device, and `/home` does not, the tool refuses (exit 5). Memory contents
  do not belong next to the encryption ([encryption.md](encryption.md)).

`plinius-home-move` copies the user's home directory, not the swap file; the service makes the
file anew on the new `/home` at the next start.

## The threshold

The threshold is `vm.swappiness`, 1 to 200, not a percentage of free memory. The lower, the later
the kernel moves memory to swap: 1 only when memory runs short, 60 is the Linux default, 100
Android's. The default here is 80: memory nobody uses moves to zram early, while zram still has
free pages to compress into, and the file still comes only after zram.

0 is not accepted. With MGLRU, which is on, 0 keeps anonymous memory out of reclaim altogether,
and the kernel would end processes with the swap still empty.

The page shows the value from `/proc/sys/vm/swappiness`, so it tells what applies, also when
something else has changed it.

## Moving swap back to RAM

`plinius-swap-set drain` switches every area off, the file first (`swapoff` brings its pages into
RAM), and then on again: zram with priority 100, so it stays in front of the file, then the file.
An area that cannot be switched off stays on and in use. It runs only when what is in swap fits
into RAM with a twentieth of the RAM left over (available memory minus `MemTotal / 20`), otherwise
it ends with exit 3. The page computes the same and greys out its button before.

Switching the file off and shrinking or growing it are subject to the same check for what is in
the file.

## The tool

```
plinius-swap-set apply            what the configuration says (at boot)
plinius-swap-set enable|disable   the file on, or off and deleted
plinius-swap-set size GIB         1 to 128 GiB; made anew right away if the file is on
plinius-swap-set swappiness N     1 to 200, applied and saved
plinius-swap-set drain            everything from swap back to RAM
plinius-swap-set remove           file off and deleted, swappiness 100 (package removal)
```

| Exit | Meaning |
|---|---|
| 0 | done |
| 1 | other error |
| 2 | usage error |
| 3 | not enough free RAM for what is in swap |
| 4 | not enough free storage for the file |
| 5 | no swap file possible on this storage |

The tool runs only as root and takes a lock (`/run/plinius-swap.lock`), so two calls never
overlap; `apply` takes it after its wait for zram. Settings runs it through `pkexec`. The polkit
action allows the user of the active session without a password or PIN: the tool takes only its
fixed path and checked numbers and shows nothing of the phone.

`/etc/plinius-swap.conf`:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `yes` | the swap file |
| `size_gib` | `8` | its size |
| `swappiness` | `80` | `vm.swappiness` |

The tool rewrites a key and keeps comments and the other keys. A new default of the package
applies at once when the file was never changed: the install script restarts the service after an
update.

## In Settings

System › Memory and Swap ("What RAM and swap hold, swap file and threshold"):

| Group | Rows |
|---|---|
| Settings | Swap File (switch), Size (in GiB, 1 to 64, with the free storage; Apply), Threshold (Swappiness), 1 to 200 |
| Memory | RAM in use of the total, Cache ("given back when needed"), Free |
| Swap | Compressed in RAM (zram): used of its size and the RAM it really takes (`/sys/block/zram0/mm_stat`); Swap File: used of its size; Move Swap to RAM |
| Largest Processes | the six processes with the most RAM and swap together |

The numbers come from `/proc/meminfo`, `/proc/swaps` and the configuration and refresh every 3 s
while the page shows. A stepped threshold goes to the tool 0.8 s after the last step; a size waits
for Apply. Refusals show as a message: not enough free memory, not enough free storage, or no swap
file possible on this storage. A dismissed authentication is no error.

## Tests

`tests/system/test_system_swap.py` (`plinius-swap-set` with stand-ins for `swapon`, `mkswap`,
`fallocate` and the block device tools, and the install script), `tests/gcc/test_gcc_swap.py`.
