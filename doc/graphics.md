# Graphics

How the picture gets from an app to the panel: the Mali GPU through libhybris, buffers from
Android's gralloc, and phoc on real KMS. Android's hardware composer stays off; wlroots drives the
display itself. What works is listed in [TECHNICAL.md](../TECHNICAL.md#works); the brightness of
the panel is on [hardware.md](hardware.md#display-and-brightness), the always-on display on
[standby.md](standby.md#always-on-display).

## The parts

| Part | Package | What it does |
|---|---|---|
| EGL and OpenGL ES | `libhybris` | loads Android's EGL and the Mali driver into glibc programs, as a glvnd vendor |
| GBM | `hybris-gbm` | a GBM backend for Mesa's `libgbm` with linear buffers from gralloc |
| Compositor | `pocketarch-phoc` | phoc with wlroots 0.20.2 embedded, on KMS with the GLES2 renderer |
| Vulkan | `hybris-vulkan` | an ICD for the Khronos loader that hands the calls to Android's Vulkan driver, with Wayland WSI of its own |
| Desktop OpenGL | `gl4es` | OpenGL up to 2.1 on GLES 2, for programs started with `gl4es <program>` |
| TLS slots | `libhybris` (`libhybris-tls-padding.so`), `hybris-tls-relocate` | keep glibc's thread-local storage off the slots Android code reads directly |
| Device settings | `pocketarch-base`, `mt6878-device`, `plinius-device` | environment (base); Halium overlays, GPU clock (chip); EGL driver, `phoc.ini` (device) |

## The way of a frame

1. An app draws with OpenGL ES through glvnd and libhybris on the Mali-G615. Its window buffers
   come from gralloc and go to phoc as linear dma-bufs over `zwp_linux_dmabuf_v1`.
2. phoc imports them as EGL images and composes the frame with wlroots' GLES2 renderer into a
   buffer from `hybris-gbm`.
3. KMS shows that buffer on the panel (`card0-DSI-1`). phoc holds DRM master.

Mesa stays installed and is used only where there is no Android driver (the QEMU preview).

## The Android side

Three things are changed in the Android container (Halium overlays), the first two by
`mt6878-device`, the third by `plinius-device`:

- **Composer off.** An empty `android.hardware.graphics.composer@3.2-service.rc` keeps Android's
  hardware composer from starting. It would hold DRM master on `card0`.
- **Allocator early.** The gralloc allocator (`android.hardware.graphics.allocator-V2-service-mediatek`)
  starts as soon as the protected DMA heaps and GED exist, instead of after every vendor module.
  phoc waits for it in `eglInitialize`, so the session comes up sooner. After 10 s the normal start
  takes over.
- **EGL driver.** `prop.halium` sets `persist.graphics.egl=mali`, which Android's EGL loader prefers
  to `ro.hardware.egl`. The default, MediaTek's `libGLES_meow`, loads its helpers in a way the
  libhybris linker cannot resolve; Mali directly works.

## EGL and GLES: libhybris

`libhybris` is built from upstream master (a pinned commit) with `--enable-glvnd`: it adds
`10_libhybris.json` to glvnd's vendors and leaves `libEGL` and `libGLESv2` to `libglvnd`.

The environment comes from three places with the same values: `/usr/lib/environment.d/50-plinius-hybris.conf`
(the session), `/etc/profile.d/plinius-hybris.sh` (shells) and
`/usr/lib/systemd/system.conf.d/50-plinius-hybris.conf` (system services, `DefaultEnvironment`).

| Variable | Value | Why |
|---|---|---|
| `HYBRIS_LD_LIBRARY_PATH` | `/system/lib64:/apex/com.android.vndk.v34/lib64:/vendor/lib64/hw` | where the Android linker looks for what a vendor driver needs |
| `GLIBC_TUNABLES` | `glibc.rtld.optional_static_tls=4096` | static TLS for libraries that libhybris' linker loads |
| `__EGL_VENDOR_LIBRARY_FILENAMES` | `/usr/share/glvnd/egl_vendor.d/10_libhybris.json` | only libhybris as EGL vendor: Mesa's would offer `EGL_EXT_device` for `card0`, and wlroots would take it |
| `WEBKIT_DISABLE_DMABUF_RENDERER` | `1` | session and shells only: WebKitGTK draws pages on the CPU (see [Apps](#apps)) |

Our patches to libhybris:

| Patch | What |
|---|---|
| 0001 | `libcamera` renamed to `libcamera-hybris`; the name belongs to the libcamera project on Arch |
| 0002 | `EGL_PLATFORM_GBM_KHR` (on the "null" window system), `EGL_EXT_platform_base` for glvnd, and the import of `hybris-gbm` buffers as EGL images |
| 0003 | dma-bufs of Wayland clients are imported by the driver; `eglQueryDmaBufFormatsEXT` and `…ModifiersEXT` answer with the linear gralloc formats |
| 0004 | without `android_wlegl` (phoc offers it only where `phoc.ini` asks, below) window buffers go to the compositor through `zwp_linux_dmabuf_v1`, linear; needs `--disable-wayland_serverside_buffers` |
| 0005 | `eglSwapBuffersWithDamageKHR` goes through the window system like the EXT variant; Firefox uses it |
| 0006 | the driver's shader cache on disk, one file per program in `$XDG_CACHE_HOME/hybris/egl/<program>.cache`, as Android's framework sets it up for apps; `HYBRIS_EGL_CACHE=0` turns it off, `HYBRIS_EGL_CACHE=FILE` names the file |
| 0007 | `eglTerminate` releases the windows of the surfaces it ends (SDL3 programs that fall back from one renderer to another) |
| 0008 | no window configs in FP16 or 10-bit formats: their buffers cannot go out as dma-bufs, programs take an 8-bit config |
| 0009 | `android_wlegl` for a compositor that binds its display (phoc with `android-wlegl`): only buffers of `android_wlegl` count as its own (a shm buffer crashed the query), a handle gralloc refuses leaves no resource, and the EGL image of a client buffer holds it until the image goes |
| 0010 | the SDK level comes from `build.prop`, since Android 8 and later answer no `PROP_MSG_GETPROP`; `libcutils` stays loaded until exit (`getprop` aborted at exit under Android 16 libraries) |
| 0011 | destructors of Android libraries run only when the linker unloads a library, not at exit in glibc's order (Adreno's driver called into freed objects of `libllvm-qgl`) |
| 0012 | the Wayland window reports the real age of each buffer (`NATIVE_WINDOW_BUFFER_AGE`, 0 for a buffer that holds no frame yet); it was always 2. Adreno's EGL gives that out as `EGL_BUFFER_AGE_EXT`, and Firefox, which redraws only what changed, flickered while pages loaded; Mali's EGL counts the age itself |
| 0013 | a compositor with `android_wlegl` checks what clients say about their buffers: at most 16 fds and 512 ints, sides up to 16384, and the first fd (the pixels) large enough for them; it refuses to allocate buffers for clients, which allocate their own |

## Buffers: hybris-gbm

wlroots allocates its buffers through GBM. Mesa's `libgbm` looks for a backend named after the DRM
driver first: `mt6878-device` links `/usr/lib/gbm/mediatek_gbm.so` to `hybris_gbm.so`. The backend
is based on FuriLabs' libgbm-hybris and differs from it in these points (`hybris_gbm.c`):

- Every buffer is linear. Gralloc's compressed layout (AFBC on Mali) shows as garbage when KMS or
  another context reads it; CPU access flags keep gralloc from choosing it.
- A buffer's dma-buf is the fd of the gralloc handle that the kernel exports as a dma-buf (the
  second of three on this phone).
- `hybris_gbm_native_buffer()` maps a dma-buf back to its native buffer, so that libhybris' EGL can
  import it (patch 0002).
- gralloc is initialised by the backend; functions without an `EGLDisplay` are called in
  `libhybris-eglplatformcommon` directly, because glvnd has no vendor to send them to.
- `hybris_gbm_buffer_handle()` gives the gralloc handle behind a buffer's dma-buf (its fds and
  ints, width, height, stride, Android format, usage), for a compositor nested in phoc that hands
  its frames over through `android_wlegl` (below).

`HYBRIS_GBM_DEBUG=1` logs what the backend does.

## Synchronisation

Mali attaches no implicit fences to dma-bufs, and MediaTek's DRM driver has no sync objects. KMS
would show frames the GPU has not finished, and the command-mode panel keeps them until the next
flip. `pocketarch-phoc` patch 0001 ends a render pass with `glFinish()` instead of `glFlush()`
when the EGL vendor is Android's. Vulkan's WSI waits in the same way (below).

## TLS slots

Android libraries read the bionic TLS slots 2 to 7 straight from the thread pointer (the current
GL context among them). Under glibc these bytes are the start of the static TLS, the block of the
first module that has one.

- `libhybris-tls-padding.so`, preloaded through `/etc/ld.so.preload` (`pocketarch-base`), reserves
  exactly these slots as the first block. `HYBRIS_TLS_PADDING_DEBUG=1` reports whether it got them.
- An executable with TLS of its own comes first anyway. `hybris-tls-relocate` raises the alignment
  of its `PT_TLS` to 64, so glibc puts the block at `tp+64`, and adds the shift to every
  thread-pointer offset the linker put into the code. glibc fills the gap with the preloaded
  padding. A file it does not fully understand is refused, not patched; running it again changes
  nothing.
- A pacman hook runs it after every install or upgrade of `usr/lib/firefox/firefox` and
  `usr/lib/thunderbird/thunderbird`. `pacman -Qkk` reports these files as changed.

## phoc and the display

`pocketarch-phoc` is phoc 0.59 with wlroots 0.20.2 embedded and patched, as upstream builds it;
the embedded wlroots is not installed, `wlroots0.20` from ALARM stays as it is. It provides and
replaces `phoc`. Its patches beyond graphics (always-on display, second screens, privileged
globals) are listed in [TECHNICAL.md](../TECHNICAL.md#upstream-projects-built-from-source); the
privileged globals are on [confinement.md](confinement.md#privileged-wayland-globals).

- **Output.** `DSI-1`, 1080×2400 on 64×129 mm. Phosh counts outputs named `DSI-` as built in, so
  the phone stays in phone mode.
- **Scale.** `/etc/phosh/phoc.ini` sets 2.265625, which Settings calls 150 %. Settings offers
  100 to 200 % of a base scale of 1.5 (`/usr/share/plinius/device.conf`), in steps that give whole
  logical pixels.
- **Refresh rate.** 60, 90 or 120 Hz in Settings > Displays. Patch 0003 takes a picked mode even
  when it is not the preferred one. Patch 0033 sets MediaTek's CRTC property `DISP_MODE_IDX` to the
  mode's position in the connector's list with every commit; the panel's timing follows that
  property, not `MODE_ID` alone.
- **Kept across sessions.** Mode and scale of the phone's panel applied in Settings are saved to
  `$XDG_CONFIG_HOME/phosh/phoc.ini`, which `phosh-session` starts phoc with
  (`pocketarch-phosh` 0009). A monitor's mode is kept per type of monitor
  ([displays.md](displays.md#a-monitor-at-the-port)).
- **Suspend.** logind pauses the session for a suspend too. Patch 0013 keeps the outputs over the
  pause and sets the mode again on resume, so clients never see their output go away.
- **Client buffers on Adreno.** Qualcomm's Adreno imports dma-bufs only in YUV formats, so the
  linear dma-bufs of 0004 never showed there. With `android-wlegl = true` in the `[core]` section
  of `phoc.ini` (only `ctwo-device`, the Edge 50 Ultra), phoc binds its display to the EGL display
  (patches 0062 for wlroots, 0063 for phoc; libhybris 0009): clients of libhybris then hand their
  gralloc buffers over through `android_wlegl`, and the GLES2 renderer imports them as Android
  native buffers. The Plinius stays on dma-bufs, which Mali imports.
- **Desktops on a monitor.** GNOME's shell, labwc, Sway and Xwayland (XFCE) run nested in a
  window of phoc's and draw on the GPU as well. Their frames are buffers of `hybris-gbm`; phoc on
  Adreno could not import their dma-bufs, so `pocketarch-wlroots0.20` (patch 0005, for labwc and
  Sway) and `pocketarch-xorg-xwayland` (0003) send the gralloc handle behind each one over
  `android_wlegl` when phoc offers it, and the dma-buf otherwise. `pocketarch-desktop` starts
  labwc and Sway with `WLR_RENDERER=gles2` and `WLR_EGL_BIND_WAYLAND_DISPLAY=1`, which binds their
  display to the EGL display (0004), so that their own clients reach them the same way; a renderer
  made after a GPU reset takes their buffers over. Xwayland runs with `-glamor es`: Adreno has no
  desktop OpenGL, and patches 0001 and 0002 let glamor take `GL_EXT_texture_border_clamp` and the
  read type 0 Adreno reports for BGRA framebuffers (which it reads back as `GL_UNSIGNED_BYTE`), so
  depth 24 and 32 are drawn by the GPU. GNOME's shell draws through `pocketarch-mutter`.
- **Outputs turned off in `phoc.ini`.** Qualcomm's display driver lists two writeback connectors,
  `Virtual-1` and `Virtual-2`, besides the Edge 50 Ultra's panel; no picture leaves them, and
  `ctwo-device`'s `phoc.ini` turns them off. Patch 0064 keeps an output turned off at start out of
  the layout, as one turned off later over output management. In it, such an output would count
  as a screen beside the built-in panel (0046), which keeps auto-maximize off: windows on the
  phone would float.
- **GPU clock.** Without SurfaceFlinger's frame hints, MediaTek's GED stays at its lowest step
  (265 MHz) under phoc. `plinius-gpu.service` waits for `/sys/kernel/ged/hal/custom_boost_gpu_freq`,
  which appears with the vendor modules, and writes 10 (820 MHz) as the floor while the GPU renders.
  Idle, the GPU is off.

## Color

The display cannot set a gamma LUT: MediaTek's driver reports a legacy gamma size, but
`drmModeCrtcSetGamma` fails with `ENOSYS`. Color changes therefore happen in the renderer.

- **Night light.** Patch 0005 (wlroots) reports no gamma size when writing the table fails; its
  GLES2 renderer takes a 3×1D LUT as the output color transform and applies it as gain and offset
  per channel in every draw. That is exact for LUTs that are linear per channel, as night light's
  are; other LUTs are approximated by their end points. Patch 0006 (phoc) hands the LUT to the
  renderer. No direct scanout while it is on.
- **Grayscale.** Patches 0054 and 0055: `mobi.phosh.Phoc.Grayscale` on the session bus takes the
  colors off all screens within three seconds, for the daily screen time limit of
  `pocketarch-screentime`. They come back when they are wanted again or when the caller is gone.
  The matrix applies before night light's LUT.
- **Start-up logo.** Instead of the spinner, phoc shows the device's logo from
  `/usr/share/plinius/boot-logo` from the first frame, in the accent color of Settings (patches
  0004, 0007, 0028), and red while a change of the start system is not accepted (patch 0058,
  [security.md](security.md#boot-chain-check)).
- **Light sensor.** The light sensor behind the panel needs the color shown over it; phoc reads
  that part of the screen back (patch 0034, [hardware.md](hardware.md#sensors)).

## Apps

- **GTK** draws with OpenGL (GSK's GL renderer). `/usr/lib/environment.d/60-plinius-render.conf`
  sets `GDK_DISABLE=vulkan`: GTK's Vulkan renderer crashed in its dma-buf path, and the driver
  imports dma-bufs but cannot export them. Phosh passes the environment to the apps it starts.
- **Qt** comes from Arch built for desktop OpenGL, and libhybris offers only OpenGL ES: Qt finds no
  EGL config and its windows stay empty. The same file (`60-ctwo-render.conf` on the Edge 50
  Ultra) sets `QSG_RHI_BACKEND=vulkan`, so Qt Quick draws with Vulkan through the swapchain of
  `hybris-vulkan` (below). It does not cover Qt apps that draw with OpenGL themselves
  (`QOpenGLWidget`), nor Qt 5.
- **WebKitGTK** (Salutations and any other WebKit view) draws pages on the CPU. Its web process runs in a
  bubblewrap sandbox that holds neither `/android` nor the links to it, so libhybris finds none of the
  vendor's libraries there and WebKit aborts at its EGL display; `WEBKIT_DISABLE_DMABUF_RENDERER=1`
  keeps the web process off EGL.
- **Firefox and Thunderbird** run on the GPU like other programs, after `hybris-tls-relocate`.
  WebGL works in Firefox. `mobile-config-firefox` turns hardware video decoding off: Firefox probes
  every `/dev/video*` at start, and the phone has some 170 of them; its V4L2 path cannot drive the
  MediaTek decoder anyway. Video decoding for GStreamer apps:
  [hardware.md](hardware.md#video-decoding-and-encoding).
- **Android apps** in Waydroid draw with the same vendor driver: the container gets the vendor's
  gralloc allocator through the host's binder and the vendor's EGL libraries
  (`waydroid-plinius-setup` in `pocketarch-waydroid`, [hardware.md](hardware.md#android-apps)).

## Vulkan

`hybris-vulkan` registers `/usr/share/vulkan/icd.d/hybris_icd.aarch64.json` with the Khronos
loader. The library loads Android's Vulkan HAL module through libhybris (`vulkan.mali.so` on the
Plinius, `vulkan.adreno.so` on the Edge 50 Ultra); both drivers report Vulkan 1.3.

- Android drivers already keep a slot for the loader's dispatch table in their dispatchable
  objects, so the loader calls the driver's functions directly. Without an Android driver the ICD
  refuses the loader's negotiation and is skipped.
- `VK_ANDROID_native_buffer`, the private interface between Android's loader and the driver, is
  hidden from applications.
- **WSI.** The driver has none. `wsi_wayland.c` adds `VK_KHR_surface`, `VK_KHR_wayland_surface`
  and `VK_KHR_swapchain`, on one of two paths, by what the driver can do:
  - **dma-bufs** (Mali): swapchain images are dma-bufs from MediaTek's DMA heap (the one gralloc
    uses; `HYBRIS_VULKAN_DMA_HEAP` names another to try first), imported with an explicit linear
    layout and sent to the compositor through `zwp_linux_dmabuf_v1`.
  - **gralloc** (Adreno, which imports dma-bufs only in YUV formats and has neither
    `VK_EXT_external_memory_dma_buf` nor `VK_EXT_image_drm_format_modifier`): as on Android, the
    images are gralloc buffers with the usage the driver asks for, bound by the driver itself
    through `VK_ANDROID_native_buffer`, and go to phoc through `android_wlegl` (`android-wlegl`
    in `phoc.ini`) like the windows of GL apps. Formats are `R8G8B8A8` (UNORM and sRGB).
    `HYBRIS_VULKAN_WSI=gralloc` takes this path where a driver could do both.
- A present waits on the CPU until the GPU has finished the image, for the same reason as phoc:
  on the dma-buf path for an empty submission's fence, on the gralloc path for the sync file of
  `vkQueueSignalReleaseImageANDROID`. FIFO waits for the previous frame's callback, at most
  100 ms (a hidden surface gets none); MAILBOX commits at once.
- The library is linked with `-z nodelete`: the loader unloads an ICD after its last instance,
  while the driver's threads still run.
- `HYBRIS_VULKAN_DEBUG=1` logs what the swapchains do.

phoc and GTK stay on OpenGL ES. `pocketarch-vkmark` (not in the image, installed with pacman)
is vkmark as the app "Vulkan Benchmark", full screen with its score on screen.

## Desktop OpenGL

The Mali driver offers OpenGL ES only, and Zink (Mesa's OpenGL on Vulkan) needs Vulkan features
the driver lacks (`VK_KHR_maintenance5`, `nullDescriptor`). `gl4es` translates OpenGL up to 2.1 to
GLES 2 and brings an EGL wrapper, so programs that make their context through EGL (SDL, glmark2)
get one. It is built for libhybris without GLX.

```
gl4es <program> [arguments...]
```

The starter puts `/usr/lib/gl4es` in front of the library path and points gl4es at the real
`libEGL.so.1` and `libGLESv2.so.2`; nothing else changes. `LIBGL_NOBANNER=0` shows gl4es' banner
again. The package is not in the image.

Patches: build with GCC 14 (0001), the EGL wrapper asks for a GLES config when a program asks for
`EGL_OPENGL_BIT` (0002), a deleted program no longer stays the current one (0003).

## Second screens

A screen for the desktop over VNC or on a TV is a virtual output phoc makes on request
(`mobi.phosh.Phoc.VirtualOutput`, `Create` and `Destroy`, patch 0024, used by
`pocketarch-desktop`). It goes away with the bus connection that made it. On the phone windows stay
maximized; on the second screen they float with the size and place they had there last time. How
the desktop over VNC is reached and protected: [security.md](security.md#desktop-over-vnc).
What each second screen shows and how it is set up: [displays.md](displays.md).

## The QEMU preview

The preview ([image.md](image.md#the-qemu-preview)) has no Android driver: Mesa draws, and phoc
renders as upstream does.

- `image/run-preview.sh` gives the VM a `virtio-gpu-gl-pci` with 3D through the host (QEMU's GTK
  display with `gl=on`). `PREVIEW_GL=off` takes a plain `virtio-gpu-pci` for hosts without 3D.
- The output is 720×1440 without EDID; QEMU's window keeps the aspect ratio (`zoom-to-fit`), and
  `GDK_SCALE=1` maps it 1:1 on HiDPI hosts.
- `WLR_NO_HARDWARE_CURSORS=1` (in the preview's `/etc/environment`): with virgl QEMU shows the
  hardware cursor mirrored.
- Phosh takes QEMU's output `Virtual-1` for an external monitor, and the tablet and touch devices
  as pointers, and would switch to docked mode. `image/mkpreview.sh` pins the phone's settings in a
  dconf lockdown: `auto-maximize`, `screen-keyboard-enabled` and the window button layout. On
  x86_64 the machine is q35 without PS/2 and VMware port, which would add a pointer.

## Checking

- `tools/phone-check.py` draws off screen with OpenGL ES, and with gl4es when it is installed, and
  reads the pixels back; it checks the Vulkan driver, that the loader finds the GPU, and that no
  launcher names a missing Vulkan driver.
- Settings > System > Hardware shows the GPU and the version of its driver.
- Host tests: `tests/daemons-hw/test_dhw_hybris_gbm.py`, `test_dhw_hybris_vulkan.py` and
  `test_dhw_hybris_vulkan_wsi.py` (against a fake compositor), `tests/boot/test_boot_tls_padding.py`,
  `tests/boot/test_boot_tls_relocate.py`, `tests/system/test_system_gl4es.py`,
  `tests/desktop/test_desktop_phoc_ini.py`, `tests/desktop/test_desktop_phoc_grayscale.py`.
