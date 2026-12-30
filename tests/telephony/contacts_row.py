# Builds contacts_row_harness.c with the contacts' rows of GNOME Calls from a prepared tree, for
# test_calls_contact_numbers.py.

import shutil
import subprocess
from pathlib import Path

C = Path(__file__).parent / "c"

RESOURCES = """<?xml version="1.0" encoding="UTF-8"?>
<gresources>
  <gresource prefix="/org/gnome/Calls/ui"><file>contacts-row.ui</file></gresource>
</gresources>
"""

# The real one needs Evolution Data Server too; the row takes only these from it
PROVIDER = """#pragma once
#include <folks/folks.h>
G_DEFINE_AUTOPTR_CLEANUP_FUNC (GeeSet, g_object_unref)
G_DEFINE_AUTOPTR_CLEANUP_FUNC (GeeCollection, g_object_unref)
"""


def build(compile_c, calls, out):
    """The program in the directory out, from the sources in calls; None without the tools"""
    if shutil.which("glib-compile-resources") is None:
        return None
    calls, out = Path(calls), Path(out)
    (out / "row.gresource.xml").write_text(RESOURCES)
    subprocess.run(["glib-compile-resources", "--generate-source", "--c-name", "row", "--target",
                    str(out / "row-resources.c"), "--sourcedir", str(calls / "src/ui"),
                    str(out / "row.gresource.xml")], check=True)
    (out / "folks").mkdir(exist_ok=True)
    shutil.copy(C / "folks_stand_in.h", out / "folks/folks.h")
    # Quoted includes look next to the including file first
    (out / "calls-contacts-provider.h").write_text(PROVIDER)
    for name in ("calls-contacts-row.c", "calls-contacts-row.h"):
        shutil.copy(calls / "src" / name, out)
    return compile_c(out / "contacts-row",
                     [C / "contacts_row_harness.c", out / "calls-contacts-row.c",
                      out / "row-resources.c"],
                     flags=[f"-I{out}", "-Wno-deprecated-declarations"],
                     pkgs=["libadwaita-1", "gee-0.8"])
