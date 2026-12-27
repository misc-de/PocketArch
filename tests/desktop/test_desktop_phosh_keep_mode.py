# pocketarch-phosh 0009: a configuration applied for good in GNOME Settings is written to the user's
# copy of phoc.ini, which phoc starts with. Only the built-in panel's: phoc.ini knows a monitor at
# the port by its connector ("DP-1"), and the next one there would get a mode it may not have. A
# monitor's mode is kept per type by plinius-desktop-session.
#
# save_phoc_ini () is compiled for the host as it is in the prepared tree (monitor-manager.c),
# against GLib with small stand-ins for the heads; the system's phoc.ini is one in the test's
# directory.

import configparser
import os
import subprocess

import pytest

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

HARNESS = r"""
#include <errno.h>
#include <glib.h>
#include <glib/gstdio.h>
#include <locale.h>
#include <string.h>

typedef struct { int width, height, refresh; } PhoshHeadMode;
typedef struct {
  const char *name;
  struct { gboolean enabled; PhoshHeadMode *mode; double scale; } pending;
} PhoshHead;
typedef struct { GPtrArray *heads; } PhoshMonitorManager;

static gboolean
phosh_head_is_builtin (PhoshHead *self)
{
  return g_str_has_prefix (self->name, "DSI-");
}

@CODE@

int
main (void)
{
  PhoshHeadMode panel_mode = { 1220, 2712, 120000 }, monitor_mode = { 2560, 1440, 59951 };
  PhoshHead panel = { "DSI-1", { g_getenv ("PANEL_OFF") == NULL,
                                 g_getenv ("NO_MODE") ? NULL : &panel_mode, 2.4 } };
  PhoshHead monitor = { "DP-1", { TRUE, &monitor_mode, 1 } };
  PhoshMonitorManager manager = { g_ptr_array_new () };

  setlocale (LC_ALL, "");
  g_ptr_array_add (manager.heads, &panel);
  g_ptr_array_add (manager.heads, &monitor);
  save_phoc_ini (&manager);
  return 0;
}
"""

SYSTEM = "[core]\nxwayland=immediate\n\n[output:DSI-1]\nscale=2\n"


@pytest.fixture(scope="module")
def save(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-keep-mode")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    text = (work / "src/phosh/src/monitor-manager.c").read_text()
    start = text.index("static void\nsave_phoc_ini (")
    code = text[start:text.index("\n}\n", start) + 3]
    for i, path in enumerate(('"/etc/phosh/phoc.ini"', '"/usr/share/phosh/phoc.ini"')):
        assert path in code
        code = code.replace(path, f'"{work}/system-{i}.ini"')
    (work / "system-1.ini").write_text(SYSTEM)
    src = work / "harness.c"
    src.write_text(HARNESS.replace("@CODE@", code))
    program = compile_c(work / "harness", [src], pkgs=["glib-2.0"])

    def run(config, **env):
        r = subprocess.run([str(program)], env=dict(os.environ, XDG_CONFIG_HOME=str(config), **env),
                           capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        ini = configparser.ConfigParser()
        ini.read(config / "phosh" / "phoc.ini")
        return {s: dict(ini[s]) for s in ini.sections()}, r.stderr

    return run


def test_the_panel_s_mode_and_scale_are_kept_not_a_monitor_s(save, tmp_path):
    ini, err = save(tmp_path)
    assert ini == {"core": {"xwayland": "immediate"},
                   "output:DSI-1": {"scale": "2.400000", "mode": "1220x2712@120.000Hz"}}
    assert err == ""


def test_a_monitor_kept_by_an_earlier_version_goes(save, tmp_path):
    """The copy is made of the system's phoc.ini each time"""
    (tmp_path / "phosh").mkdir()
    (tmp_path / "phosh/phoc.ini").write_text("[output:DP-1]\nmode=2560x1440@59.951Hz\nscale=1\n")
    assert "output:DP-1" not in save(tmp_path)[0]


def test_a_panel_switched_off_or_without_a_mode(save, tmp_path):
    assert save(tmp_path, PANEL_OFF="1")[0]["output:DSI-1"] == {"scale": "2"}
    assert save(tmp_path, NO_MODE="1")[0]["output:DSI-1"] == {"scale": "2.400000"}


def test_a_directory_that_cannot_be_made(save, tmp_path):
    (tmp_path / "file").write_text("")
    ini, err = save(tmp_path / "file")
    assert ini == {} and "Failed to create" in err
