# pocketarch-phosh 0193 and 0194 (from upstream): the volume bar of the quick settings follows the
# output without muting it. An output may report 0 % for a moment when it starts, as a broadcast's
# (Share Audio) does; the bar went to 0 with it and took its own change for the person's, who mutes
# with 0. The output stayed silent then.
#
# The bar's and the audio settings' functions of the prepared sources are compiled for the host
# against a stand-in for GTK's adjustment and for libgvc's stream, which tells changes of its volume
# at once and those of its mute state when PulseAudio has confirmed them, as the real one does.

import subprocess

import pytest

from conftest import compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

BAR = ["static void\non_adjustment_value_changed ", "void\nphosh_channel_bar_set_is_muted ",
       "static gboolean\non_scale_button_press_event ", "static gboolean\non_scale_button_release_event "]
SETTINGS = ["static void\nupdate_output_vol_bar ", "static void\noutput_stream_notify_is_muted_cb ",
            "static void\noutput_stream_notify_volume_cb ", "static void\nvol_bar_value_changed_cb "]

HARNESS = r"""
#include <glib-object.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef guint32 pa_volume_t;
typedef struct { double value; } GtkAdjustment;
typedef struct { int unused; } GtkWidget;
typedef struct { int unused; } GdkEventButton;
typedef struct { pa_volume_t volume; gboolean muted, asked; int mutes; } GvcMixerStream;
typedef struct { GtkAdjustment *adjustment; gboolean is_muted, click_lock; } PhoshChannelBar;
typedef struct {
  gboolean setting_volume, allow_volume_above_100_percent;
  PhoshChannelBar *output_vol_bar;
  GvcMixerStream *output_stream;
  void *audio_manager;
} PhoshAudioSettings;

static PhoshAudioSettings settings;

/* What GObject does here: the signals, and properties nobody reads */
enum { VALUE_CHANGED, PROP_IS_MUTED };
static int signals[1], *props[2];
#define PHOSH_IS_CHANNEL_BAR(b) ((b) != NULL)
#define PHOSH_AUDIO_SETTINGS(s) ((PhoshAudioSettings *) (s))
#define g_object_notify_by_pspec(o, p) ((void) props)
#define g_object_ref(o) (o)
#define g_object_get(o, name, out, end) (*(out) = g_strdup ("output"))
static void vol_bar_value_changed_cb (PhoshChannelBar *bar, PhoshAudioSettings *self);
#define g_signal_emit(bar, signal, detail) ((void) signals, vol_bar_value_changed_cb (bar, &settings))

static void on_adjustment_value_changed (GtkAdjustment *adjustment, PhoshChannelBar *self);
void phosh_channel_bar_set_is_muted (PhoshChannelBar *self, gboolean is_muted);
static double gtk_adjustment_get_value (GtkAdjustment *a) { return a->value; }
static void
gtk_adjustment_set_value (GtkAdjustment *a, double value)
{
  if (a->value == value)
    return;
  a->value = value;
  on_adjustment_value_changed (a, settings.output_vol_bar);
}
#define phosh_channel_bar_get_adjustment(b) ((b)->adjustment)
#define phosh_channel_bar_get_volume(b) ((b)->adjustment->value)
#define phosh_channel_bar_set_base_volume(b, v)
#define phosh_channel_bar_set_is_amplified(b, v)

static void output_stream_notify_volume_cb (GvcMixerStream *stream, GParamSpec *pspec, gpointer data);
#define phosh_audio_manager_get_default_sink(m) ((GvcMixerStream *) NULL)
#define gvc_mixer_stream_get_volume(s) ((s)->volume)
#define gvc_mixer_stream_get_is_muted(s) ((s)->muted)
#define gvc_mixer_stream_push_volume(s) ((void) 0)
static gboolean
gvc_mixer_stream_set_volume (GvcMixerStream *s, pa_volume_t volume)
{
  if (s->volume == volume)
    return FALSE;
  s->volume = volume;
  output_stream_notify_volume_cb (s, NULL, &settings);
  return TRUE;
}
static void
gvc_mixer_stream_change_is_muted (GvcMixerStream *s, gboolean muted)
{
  s->asked = muted;
  s->mutes += muted;
}

@CODE@

/* PulseAudio confirms */
static void
settle (void)
{
  GvcMixerStream *s = settings.output_stream;

  if (s->muted == s->asked)
    return;
  s->muted = s->asked;
  output_stream_notify_is_muted_cb (s, NULL, &settings);
}

int
main (int argc, char **argv)
{
  /* output=VOLUME[m]: another output, "m": a muted one; volume=VOLUME, mute=0|1: the output tells
   * it; drag=VOLUME: the person moves the bar there. Prints the output's volume, its mute state,
   * how often it was asked to mute and the bar's value after each. */
  GtkAdjustment adjustment = { 0 };
  PhoshChannelBar bar = { .adjustment = &adjustment };
  GvcMixerStream streams[8] = { 0 };
  GdkEventButton event;
  GtkWidget widget;
  int n = 0;

  settings.output_vol_bar = &bar;
  for (int i = 1; i < argc; i++) {
    const char *value = strchr (argv[i], '=') + 1;
    GvcMixerStream *s = settings.output_stream;

    if (g_str_has_prefix (argv[i], "output=")) {
      s = settings.output_stream = &streams[n++];
      s->volume = atoi (value);
      s->muted = s->asked = strchr (value, 'm') != NULL;
      update_output_vol_bar (&settings);
    } else if (g_str_has_prefix (argv[i], "volume=")) {
      gvc_mixer_stream_set_volume (s, atoi (value));
    } else if (g_str_has_prefix (argv[i], "mute=")) {
      s->asked = atoi (value);
    } else {
      on_scale_button_press_event (&widget, &event, &bar);
      gtk_adjustment_set_value (&adjustment, atoi (value));
      settle ();
      on_scale_button_release_event (&widget, &event, &bar);
    }
    settle ();
    printf ("%d %d %d %d\n", (int) s->volume, s->muted, s->mutes, (int) adjustment.value);
  }
  return 0;
}
"""


def function(text, start):
    assert text.count(start) == 1, start
    i = text.index(start)
    return text[i:text.index("\n}\n", i) + 3]


@pytest.fixture(scope="module")
def bar(tmp_path_factory):
    if not SRCDEST.is_dir():
        pytest.skip("no source cache (build/cache/sources)")
    work = tmp_path_factory.mktemp("prepared")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    src = work / "src/phosh/src/settings"
    code = [function((src / f).read_text(), start) for f, starts in
            (("channel-bar.c", BAR), ("audio-settings.c", SETTINGS)) for start in starts]
    harness = work / "harness.c"
    harness.write_text(HARNESS.replace("@CODE@", "\n".join(code)))
    program = compile_c(work / "harness", [harness], pkgs=["gobject-2.0"], flags=["-lm"])

    def run(*steps):
        r = subprocess.run([str(program), *steps], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return [tuple(map(int, line.split())) for line in r.stdout.splitlines()]
    return run


# Each step's (volume, muted, times asked to mute, bar)

def test_an_output_that_starts_at_zero_is_not_muted(bar):
    assert bar("output=300", "output=0", "volume=400") == [
        (300, 0, 0, 300), (0, 0, 0, 0), (400, 0, 0, 400)]


def test_an_output_whose_volume_falls_to_zero_elsewhere_is_not_muted(bar):
    # Volume keys and other programs mute on their own if they mean it
    assert bar("output=300", "volume=0", "volume=200")[1:] == [(0, 0, 0, 0), (200, 0, 0, 200)]


def test_the_bar_takes_the_mute_state_of_another_output(bar):
    assert bar("output=300m", "output=400", "output=500m", "volume=600") == [
        (300, 1, 0, 0), (400, 0, 0, 400), (500, 1, 0, 0), (600, 1, 0, 0)]


def test_muted_and_unmuted_elsewhere(bar):
    assert bar("output=300", "mute=1", "mute=0")[1:] == [(300, 1, 0, 0), (300, 0, 0, 300)]


def test_the_person_mutes_with_zero_and_unmutes_again(bar):
    down, up = bar("output=300", "drag=0", "drag=250")[1:]
    assert down == (0, 1, 1, 0)
    assert up == (250, 0, 1, 250)
