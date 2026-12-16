# pocketarch-phoc 0058: while plinius-bootcheck reports a change of the start system that nobody
# accepted, the start-up logo and Phosh's backgrounds are red, without plinius-ambient's effect.
#
# src/boot-alert.c runs here as the patch adds it, on files in a directory of the test; how the
# renderer and the logo use it is checked in the prepared tree.

import re
import subprocess

import pytest

from conftest import PKG, compile_c
from prepare_helper import Unavailable, run_prepare

PHOC = PKG / "pocketarch-phoc"
PATCH = next(PHOC.glob("0058-render-*.patch"))
HOOK = (PKG / "pocketarch-crypt" / "hook").read_text()
BOOTCHECK = (PKG / "pocketarch-bootcheck" / "plinius-bootcheck").read_text()


def new_file(path):
    """The file the patch adds at path."""
    part = PATCH.read_text().split(f"--- /dev/null\n+++ b/{path}\n", 1)[1].split("\ndiff --git", 1)[0]
    return "\n".join(l[1:] for l in part.split("\n")[1:] if l.startswith("+")) + "\n"


# Prints the state at the start and, after every line on stdin, once it is as expected or 8 s later
HARNESS = r"""
#include "boot-alert.h"
#include <stdio.h>

static int signals;
static void on_changed (void) { signals++; }
static gboolean on_timeout (gpointer late) { *(gboolean *) late = TRUE; return G_SOURCE_REMOVE; }

int
main (void)
{
  PhocBootAlert *alert = phoc_boot_alert_new ();
  char line[16];

  g_signal_connect (alert, "changed", G_CALLBACK (on_changed), NULL);
  printf ("%d\n", phoc_boot_alert_get_active (alert));
  fflush (stdout);
  while (fgets (line, sizeof line, stdin)) {
    gboolean want = line[0] == '1', settle = line[1] == 's', late = FALSE;
    guint id = g_timeout_add (settle ? 700 : 8000, on_timeout, &late);

    while (!late && (settle || phoc_boot_alert_get_active (alert) != want))
      g_main_context_iteration (NULL, TRUE);
    if (!late)
      g_source_remove (id);
    printf ("%d %d\n", phoc_boot_alert_get_active (alert), signals);
    fflush (stdout);
  }
  g_object_unref (alert);
  return phoc_boot_alert_get_active (NULL);
}
"""


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    d = tmp_path_factory.mktemp("boot-alert")
    source = new_file("src/boot-alert.c")
    for path in ("/run/plinius-bootcheck", "/run/plinius-crypt/prompt-check"):
        assert source.count(f'"{path}"') == 1
        source = source.replace(f'"{path}"', f'"{path.rsplit("/", 1)[1]}"')
    (d / "phoc-config.h").touch()
    (d / "boot-alert.h").write_text(new_file("src/boot-alert.h"))
    (d / "boot-alert.c").write_text(source)
    (d / "main.c").write_text(HARNESS)
    return compile_c(d / "boot-alert", [d / "main.c", d / "boot-alert.c"], flags=[f"-I{d}"],
                     pkgs=["gio-2.0"])


class Phone:
    def __init__(self, program, cwd, prompt=None, changed=None, done=False, directory=True):
        self.dir = cwd / "plinius-bootcheck"
        if directory:
            self.dir.mkdir()
        if prompt is not None:
            (cwd / "prompt-check").write_text(prompt + "\n")
        if changed is not None:
            (self.dir / "changed").write_text(changed)
        if done:
            (self.dir / "done").touch()
        self.p = subprocess.Popen([program], cwd=cwd, stdin=subprocess.PIPE, text=True,
                                  stdout=subprocess.PIPE)
        self.start = self.p.stdout.readline().strip() == "1"

    def ask(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        active, signals = self.p.stdout.readline().split()
        return active == "1", int(signals)

    def becomes(self, active):
        return self.ask("01"[active])

    def stays(self):
        return self.ask("0s")

    def end(self):
        self.p.stdin.close()
        assert self.p.wait(timeout=10) == 0


@pytest.mark.parametrize("state, red", [
    ({}, False),
    ({"prompt": "changed"}, True),
    ({"prompt": "unchanged"}, False),
    ({"prompt": "no reference"}, False),
    ({"prompt": "failed"}, False),
    # Once the check is through, only its result counts: accepted after the prompt
    ({"prompt": "changed", "done": True}, False),
    ({"prompt": "unchanged", "changed": "/dev/x\n", "done": True}, True),
    ({"changed": "", "done": True}, False),
    ({"prompt": "changed", "directory": False}, True),
])
def test_the_state_at_the_start(program, tmp_path, state, red):
    phone = Phone(program, tmp_path, **state)
    assert phone.start is red
    phone.end()


def test_accepting_ends_it_at_once(program, tmp_path):
    phone = Phone(program, tmp_path, prompt="changed")
    (phone.dir / "changed").write_text("/dev/x\n/dev/y\n")
    (phone.dir / "done").touch()
    assert phone.stays() == (True, 0)
    # One of two accepted, as plinius-bootcheck writes it (unreport)
    (phone.dir / "changed.new").write_text("/dev/y\n")
    (phone.dir / "changed.new").rename(phone.dir / "changed")
    assert phone.stays() == (True, 0)
    (phone.dir / "changed").unlink()
    assert phone.becomes(False) == (False, 1)
    phone.end()


def test_a_check_started_anew_does_not_flash(program, tmp_path):
    phone = Phone(program, tmp_path, prompt="changed", done=True)
    assert phone.start is False
    (phone.dir / "done").unlink()
    assert phone.stays() == (False, 0)
    (phone.dir / "changed").write_text("/dev/x\n")
    (phone.dir / "done").touch()
    assert phone.becomes(True) == (True, 1)
    phone.end()


def test_a_check_that_comes_after_phoc(program, tmp_path):
    """Without encryption there is no prompt, and the directory may not be there yet"""
    phone = Phone(program, tmp_path, directory=False)
    assert phone.start is False
    phone.dir.mkdir()
    (phone.dir / "changed").write_text("/dev/x\n")
    (phone.dir / "done").touch()
    assert phone.becomes(True) == (True, 1)
    phone.end()


def test_paths_words_and_color_are_those_of_the_others():
    source, header = new_file("src/boot-alert.c"), new_file("src/boot-alert.h")
    assert "RUN=/run/plinius-bootcheck\n" in BOOTCHECK
    assert '> "$RUN/changed"' in BOOTCHECK and 'touch "$RUN/done"' in BOOTCHECK
    assert "PLINIUS_BOOTCHECK_MARK=/run/plinius-crypt/prompt-check\n" in HOOK
    assert "bootcheck_mark changed\n" in HOOK and '"changed")' in source
    red = "".join(re.findall(r"\(0x([0-9a-f]{2}) / 255", header))
    assert f"accent=#{red}" in HOOK


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-boot-alert")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return work / "src" / "phoc" / "src"


def test_backgrounds_logo_and_effect_follow_it(prepared):
    render = (prepared / "render.c").read_text()
    layer = render[render.index("static void\nrender_layer (enum"):]
    layer = layer[:layer.index("\n}\n")]
    assert "boot_alert && is_background ?" in layer
    assert "if (ambient && !boot_alert && ctx->alpha > 0 && is_background)" in layer
    spinner = (prepared / "spinner.c").read_text()
    assert spinner.index("phoc_server_get_boot_alert (server)") < spinner.index("tint_logo (self->mark")
    server = (prepared / "server.c").read_text()
    changed = server[server.index("on_boot_alert_changed (PhocServer *self)\n{"):]
    assert "phoc_output_damage_whole (output)" in changed[:changed.index("\n}\n")]
