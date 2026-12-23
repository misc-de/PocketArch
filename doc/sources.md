# Sources

Public sources this port draws on: for the device itself, for the parts built from upstream, and
projects that do similar things and served for comparison. Where each package of ours comes from
and under which license is in the tables of [TECHNICAL.md](../TECHNICAL.md#third-party-projects-and-licenses).

## The device

- Ubuntu Touch's device page (features, channels): https://devices.ubuntu-touch.io/device/ansuz
- Ubuntu Touch's port of the Plinius (deviceinfo, ramdisk, overlays):
  https://gitlab.com/ubports/porting/reference-device-ports/halium-14/volla-phone-plinius/volla-ansuz
- The UBports installer's configuration for the device:
  https://github.com/ubports/installer-configs/blob/master/v2/devices/ansuz.yml
- Ubuntu Touch's kernel (branch `android14-6.1-halium`):
  https://gitlab.com/ubports/porting/community-ports/android12/generic/kernel-android-common
- Volla's kernel adaptation: https://github.com/HelloVolla/kernel-adaptation-halium-ansuz
- Volla's device modules: https://github.com/HelloVolla/android_kernel_device_modules_volla_mt6878

## Telephony on MediaTek

- UBports' MediaTek extension of oFono's binder plugin (HIDL 1.x, 2.0, 3.0 and AIDL):
  https://gitlab.com/ubports/development/core/hybris-support/ofono-binder-plugin-ext-mtk
- MediaTek's AIDL interfaces `vendor.mediatek.hardware.mtkradioex.*` have no public `.aidl`
  files; their transaction codes were read from the device's vendor libraries, see
  [mediatek-radio-extension.md](mediatek-radio-extension.md).

## Telephony on Qualcomm

- UBports' Qualcomm extension of oFono's binder plugin (IImsRadio over HIDL and AIDL):
  https://gitlab.com/ubports/development/core/hybris-support/ofono-binder-plugin-ext-qti
- mer-hybris' stand-in for netd's OEM network interface, a comparison for `ctwo-netd`:
  https://github.com/mer-hybris/dummy_netd

## Upstream of the hybris stack

- libhybris: https://github.com/libhybris/libhybris
- Android headers (branch `halium-14.0`): https://github.com/Halium/android-headers
- The LXC configuration of the Android container:
  https://gitlab.com/ubports/development/core/hybris-support/lxc-android-config
- Halium's documentation: https://docs.halium.org

## For comparison

These projects run Linux on Android hardware as well. They served as a source of ideas and for
comparison; versions follow upstream, not them.

- FuriLabs (libgbm-hybris, libdrm-hybris, lxc-android, adaptation-hybris and more):
  https://github.com/FuriLabs
- Audio through Android's HAL on Sailfish OS: https://github.com/mer-hybris/pulseaudio-modules-droid
- Arch on Halium, older ports: https://github.com/dreemurrs-embedded/hybris-pkgbuilds (Android 9),
  https://github.com/vanyasem/Halium-Arch
- Droidian-based ports: https://github.com/cutie-shell/droidian,
  https://github.com/giel-arch/DroidianLinux (a Halium 14 port),
  https://github.com/Sype0/linux-android-xiaomi-tapas (pitfalls of GKI kernels)
- A seat shim for Android's hardware composer: https://github.com/D0gg0Man/libseat-hwcomposer-shim
  (this port drives the display through KMS instead, see [graphics.md](graphics.md))
