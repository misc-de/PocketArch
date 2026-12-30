# Builds dial_page_harness.c with the dial page of GNOME Calls and libcall-ui's dial pad from a
# prepared tree, for test_calls_dial_page.py.

import shutil
import subprocess
from pathlib import Path

import call_screen

RESOURCES = """<?xml version="1.0" encoding="UTF-8"?>
<gresources>
  <gresource prefix="/org/gnome/Calls/ui"><file>new-call-box.ui</file></gresource>
</gresources>
"""


def build(compile_c, src, out):
    """(program, environment it needs); None without the tools"""
    if shutil.which("glib-compile-resources") is None or shutil.which("glib-compile-schemas") is None:
        return None
    calls, out = Path(src) / "calls", Path(out)
    (out / "page.gresource.xml").write_text(RESOURCES)
    subprocess.run(["glib-compile-resources", "--generate-source", "--c-name", "page", "--target",
                    str(out / "page-resources.c"), "--sourcedir", str(calls / "src/ui"),
                    str(out / "page.gresource.xml")], check=True)
    shutil.copy(calls / "data/org.gnome.Calls.gschema.xml", out)
    subprocess.run(["glib-compile-schemas", str(out)], check=True, capture_output=True)
    # Contacts are none of the page's business; their header needs folks
    (out / "calls-contacts-provider.h").write_text(
        "#pragma once\n#include <glib-object.h>\ntypedef struct _CallsContactsProvider "
        "CallsContactsProvider;\n")
    # Quoted includes look next to the including file first: the page's headers go along
    for header in (calls / "src").glob("calls-*.h"):
        if header.name != "calls-contacts-provider.h":
            shutil.copy(header, out)
    # Its log domain is its own, not the one the harness is built with
    code = (calls / "src/calls-new-call-box.c").read_text()
    (out / "calls-new-call-box.c").write_text("#undef G_LOG_DOMAIN\n#line 1\n" + code)
    program = call_screen.build(compile_c, Path(src) / "libcall-ui", out, 4,
                                (out / "calls-new-call-box.c", out / "page-resources.c"),
                                "dial_page_harness.c")
    return program, {"GSETTINGS_SCHEMA_DIR": str(out),
                     "DIAL_CSS": str(calls / "src/style.css")}
