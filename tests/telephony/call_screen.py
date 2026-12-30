# Builds call_screen_harness.c with the libcall-ui of GNOME Calls (GTK 4) or of Phosh's lock
# screen (GTK 3), from a prepared tree. For test_call_screen.py, and for the pictures of the
# documentation, assets/call-*.webp (the environment variables are in the harness).

import shutil
import subprocess
from pathlib import Path

C = Path(__file__).parent / "c"

ENUMS = """#pragma once
#include <glib-object.h>
#include "cui-call.h"
GType cui_call_state_get_type (void);
#define CUI_TYPE_CALL_STATE (cui_call_state_get_type ())
GType cui_call_type_get_type (void);
#define CUI_TYPE_CALL_TYPE (cui_call_type_get_type ())
"""

# libcallaudio switches the phone's audio over D-Bus: not here
CALLAUDIO = """#pragma once
#include <glib.h>
typedef enum { CALL_AUDIO_MODE_DEFAULT, CALL_AUDIO_MODE_CALL } CallAudioMode;
typedef void (*CallAudioCallback) (gboolean success, GError *error, gpointer data);
static inline gboolean call_audio_init (GError **error) { return TRUE; }
static inline void call_audio_deinit (void) { }
static inline gboolean call_audio_is_inited (void) { return TRUE; }
static inline gboolean call_audio_select_mode_async (CallAudioMode m, CallAudioCallback c,
                                                     gpointer d) { return TRUE; }
static inline gboolean call_audio_enable_speaker_async (gboolean on, CallAudioCallback c,
                                                        gpointer d) { return TRUE; }
static inline gboolean call_audio_mute_mic_async (gboolean on, CallAudioCallback c,
                                                  gpointer d) { return TRUE; }
"""


def build(compile_c, libcallui, out, gtk, extra=()):
    """The harness in the directory out, from the sources in libcallui; None without the tools"""
    if shutil.which("glib-compile-resources") is None:
        return None
    src = Path(libcallui) / "src"
    out = Path(out)
    (out / "cui-enums.h").write_text(ENUMS)
    (out / "libcallaudio.h").write_text(CALLAUDIO)
    (out / "cui-config.h").write_text('#pragma once\n#define GETTEXT_PACKAGE "call-ui"\n'
                                      '#define LOCALEDIR "/nonexistent"\n')
    for kind in ("--generate-source", "--generate-header"):
        name = "cui-resources." + ("c" if kind.endswith("source") else "h")
        subprocess.run(["glib-compile-resources", kind, "--manual-register", "--c-name", "cui",
                        "--sourcedir", str(src), "--target", str(out / name),
                        str(src / "call-ui.gresources.xml")], check=True)
    sources = [s for s in sorted(src.glob("cui-*.c"))]
    pkgs = ["libadwaita-1"] if gtk == 4 else ["gtk+-3.0", "libhandy-1"]
    return compile_c(out / "call-screen",
                     [C / "call_screen_harness.c", *sources, out / "cui-resources.c", *extra],
                     flags=[f"-I{out}", f"-I{src}", '-DG_LOG_DOMAIN="Cui"', "-lm",
                            "-DHANDY_USE_UNSTABLE_API", "-Wno-deprecated-declarations"],
                     pkgs=pkgs)
