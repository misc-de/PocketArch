# pocketarch-phosh 0057 + 0154: a white ring around the front camera while a camera is on. It runs
# around the hole once when the camera goes on; while it is closed a soft round wave leaves it on
# a steady beat and runs outward (unlike the voice assistant's wobbling rim, 0142); when the
# camera goes off the waves fade and the ring runs back. The drawing and the step from frame to
# frame of src/camera-glow.c are taken from the prepared tree as it would be built and compiled
# into c/phosh_camera_glow_harness.c, which paints into a cairo image and reads pixels back.

import math
import re
import subprocess
from pathlib import Path

import pytest

from conftest import compile_c
from prepare_helper import Unavailable, run_prepare

HARNESS = Path(__file__).parent / "c/phosh_camera_glow_harness.c"

# The hole as on the phone: 15 logical px radius, the centre on a pixel corner, room all around
# for the ring and the waves
W = H = 80
CX = CY = 40
INNER = 15
FRAME = 16667


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    work = tmp_path_factory.mktemp("phosh-camera-glow")
    try:
        r = run_prepare("pocketarch-phosh", work)
    except Unavailable as e:
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return (work / "src/phosh/src/camera-glow.c").read_text()


@pytest.fixture(scope="module")
def harness(source, tmp_path_factory):
    d = tmp_path_factory.mktemp("camera-glow")

    def block(start, end):
        a = source.index(start)
        return source[a:source.index(end, a)]

    (d / "defines.c").write_text(block("#define GLOW_SPREAD", "\n\nstruct _PhoshCameraGlow") + "\n")
    (d / "paint.c").write_text(block("/*\n * Part of a cone", "static gboolean\non_draw"))
    (d / "step.c").write_text(block("/*\n * One frame @frame_us", "/* Runs as long"))
    return compile_c(d / "harness", [HARNESS],
                     flags=[f'-DGLOW_DEFINES="{d / "defines.c"}"', f'-DGLOW_PAINT="{d / "paint.c"}"',
                            f'-DGLOW_STEP="{d / "step.c"}"', "-lm"],
                     pkgs=["cairo", "glib-2.0"])


def run(harness, *args, check=True):
    return subprocess.run([str(harness), *map(str, args)], capture_output=True, text=True,
                          check=check)


@pytest.fixture(scope="module")
def defines(harness):
    return {k: int(v) for k, v in (line.split() for line in run(harness, "defines").stdout.splitlines())}


def alphas(harness, points, level=1, pulse=1, beat=0):
    out = run(harness, "paint", W, H, CX, CY, INNER, level, pulse, beat,
              *(f"{x},{y}" for x, y in points)).stdout
    return [int(line.split()[2]) for line in out.splitlines()]


def at(radius, degrees):
    a = math.radians(degrees)
    return (math.floor(CX + radius * math.sin(a)), math.floor(CY - radius * math.cos(a)))


def profile(harness, beat, pulse=1, degrees=90):
    """Alpha along a ray from the hole's edge outward, one value per logical px"""
    radii = range(INNER, INNER + 25)
    return dict(zip(radii, alphas(harness, [at(r + 0.5, degrees) for r in radii], pulse=pulse,
                                  beat=beat)))


def wave(harness, defines, beat):
    """(radius, alpha) of the brightest point beyond the ring's own light"""
    p = profile(harness, beat)
    still = profile(harness, beat, pulse=0)
    beyond = {r: a - still[r] for r, a in p.items() if r > INNER + defines["GLOW_SPREAD"]}
    r = max(beyond, key=beyond.get)
    return r, beyond[r]


def steps(harness, level, on, pulse, beat, n, frame=FRAME):
    out = run(harness, "step", level, int(on), pulse, beat, frame, n).stdout
    return [(float(a), float(b), int(c)) for a, b, c in (line.split() for line in out.splitlines())]


def test_the_closed_ring_without_waves_is_the_ring_as_before(harness, defines):
    p = profile(harness, 0, pulse=0)
    # Full light up to the hole's edge (the hole itself has no pixels), then the soft falloff
    assert alphas(harness, [at(INNER - 0.5, d) for d in (0, 90, 180, 270)], pulse=0) == [255] * 4
    assert 255 > p[INNER] > p[INNER + 2] > 0
    assert p[INNER + defines["GLOW_SPREAD"] + 1] == 0
    assert all(a == 0 for r, a in p.items() if r > INNER + defines["GLOW_SPREAD"])


def test_a_wave_runs_outward_and_fades_as_it_goes(harness, defines):
    seen = [wave(harness, defines, beat) for beat in (400000, 700000, 1000000, 1300000)]
    radii = [r for r, _ in seen]
    lights = [a for _, a in seen]
    assert radii == sorted(radii) and radii[0] < radii[-1], seen
    assert lights == sorted(lights, reverse=True) and lights[-1] < lights[0], seen
    # Visible but soft: well below the ring itself
    assert 20 < lights[0] < 160, seen


def test_the_wave_slows_down_as_it_goes(harness, defines):
    early = wave(harness, defines, 600000)[0] - wave(harness, defines, 300000)[0]
    late = wave(harness, defines, 1500000)[0] - wave(harness, defines, 1200000)[0]
    assert early > late


def test_between_two_waves_only_the_ring_shows(harness, defines):
    still = profile(harness, 0, pulse=0)
    for beat in (defines["PULSE_RUN_US"], defines["PULSE_RUN_US"] + 300000, defines["PULSE_US"] - 1):
        assert profile(harness, beat) == still


def test_the_waves_come_on_a_steady_beat(harness, defines):
    for beat in (300000, 900000):
        assert profile(harness, beat) == profile(harness, beat + defines["PULSE_US"])
        assert profile(harness, beat) == profile(harness, beat + 3 * defines["PULSE_US"])


def test_the_wave_is_a_perfect_circle(harness, defines):
    r, _ = wave(harness, defines, 800000)
    around = alphas(harness, [at(r + 0.5, d) for d in range(0, 360, 30)], beat=800000)
    assert max(around) - min(around) <= 4, around


def test_the_ring_never_dims(harness, defines):
    still = profile(harness, 0, pulse=0)
    for beat in range(0, defines["PULSE_US"], 100000):
        p = profile(harness, beat)
        assert all(p[r] >= still[r] for r in p), (beat, p)
        assert alphas(harness, [at(INNER - 0.5, d) for d in (0, 90, 180, 270)], beat=beat) == [255] * 4


def test_the_waves_stay_on_the_surface(harness, defines):
    edge = INNER + defines["GLOW_SPREAD"] + defines["PULSE_REACH"]
    for beat in range(0, defines["PULSE_RUN_US"], 50000):
        p = profile(harness, beat)
        assert all(a == 0 for r, a in p.items() if r >= edge), (beat, p)


def test_waves_that_fade_are_weaker(harness, defines):
    strong = wave(harness, defines, 500000)
    r, _ = strong
    weak = alphas(harness, [at(r + 0.5, 90)], beat=500000, pulse=0.3)[0]
    still = profile(harness, 0, pulse=0)[r]
    assert still < weak - still < strong[1] * 0.5 + 2


def test_the_surface_has_room_for_the_waves(source):
    create = source[source.index("create_surface (PhoshCameraGlow *self)"):]
    create = create[:create.index("\n}\n")]
    for side in (".x = hole.x - GLOW_SPREAD - PULSE_REACH",
                 ".y = hole.y - GLOW_SPREAD - PULSE_REACH",
                 ".width = hole.width + 2 * (GLOW_SPREAD + PULSE_REACH)",
                 ".height = hole.height + 2 * (GLOW_SPREAD + PULSE_REACH)"):
        assert side in create


def test_the_first_wave_comes_as_the_ring_closes(harness, defines):
    n = math.ceil(defines["SWEEP_US"] / FRAME)
    seen = steps(harness, 0, True, 0, 0, n + 3)
    closed = next(i for i, (level, _, _) in enumerate(seen) if level >= 1)
    assert closed == n - 1
    # No waves while the ring runs around
    assert all(pulse == 0 and beat == 0 for _, pulse, beat in seen[:closed])
    # Full strength at once, the beat counting from the frame that closed the ring
    assert [s[1:] for s in seen[closed:closed + 3]] == [(1, FRAME), (1, 2 * FRAME), (1, 3 * FRAME)]


def test_the_beat_goes_on_while_the_camera_is_on(harness, defines):
    seen = steps(harness, 1, True, 1, 0, 400)
    assert all(level == 1 and pulse == 1 for level, pulse, _ in seen)
    assert seen[-1][2] == 400 * FRAME


def test_the_waves_fade_while_the_ring_runs_back(harness, defines):
    seen = steps(harness, 1, False, 1, 700000, 60)
    gone = next(i for i, (_, pulse, _) in enumerate(seen) if pulse == 0)
    assert gone == math.ceil(defines["PULSE_FADE_US"] / FRAME) - 1
    # The wave on its way keeps moving while it fades, then the beat starts over
    assert [beat for _, _, beat in seen[:3]] == [700000 + FRAME, 700000 + 2 * FRAME, 700000 + 3 * FRAME]
    assert all(beat == 0 for _, _, beat in seen[gone:])
    # The ring runs back at its own pace, still there when the waves are gone
    assert 0 < seen[gone][0] < 1
    assert seen[29][0] == pytest.approx(1 - 30 * FRAME / defines["SWEEP_US"], abs=1e-5)
    assert seen[-1][0] == 0


def test_a_camera_back_on_while_the_ring_runs_back(harness, defines):
    seen = steps(harness, 0.9, True, 0.4, 300000, 8)
    closed = next(i for i, (level, _, _) in enumerate(seen) if level >= 1)
    # The waves fade on until the ring is closed again, then they are back at full strength
    assert all(pulse < 0.4 for _, pulse, _ in seen[:closed])
    assert seen[closed][1] == 1


def test_the_tick_draws_nothing_new_between_two_waves(source):
    tick = source[source.index("on_tick (GtkWidget *surface"):]
    tick = tick[:tick.index("\n}\n")]
    draw = tick.index("gtk_widget_queue_draw (surface);")
    cond = tick[:draw].rsplit("if (", 1)[1]
    assert re.sub(r"\s+", " ", cond).startswith(
        "self->level < 1 || self->pulse < 1 || self->beat_us % PULSE_US < PULSE_RUN_US + frame_us")
    # The tick only stops once nothing shows anymore
    assert "if (!self->on && self->level <= 0 && self->pulse <= 0) {" in tick
