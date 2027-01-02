# audio-hal-bridge: our own sound processing for a phone's speaker (speaker-filter.c). Tones go
# through the filter with the tuning of the Plinius; what comes out is measured: levels evened
# out, never clipped, harmonics for the bass, silence and hiss left alone.

import array
import cmath
import math
import random
import subprocess

import pytest

from conftest import PKG, compile_c

RATE, DELAY = 48000, 96
PROGRAM = r"""
#include "speaker-filter.h"
#include <stdio.h>
#include <stdlib.h>

/* filter PHONE FRAMES [again]: stdin to stdout in transfers of FRAMES; again: a run before it, then reset */
int main(int argc, char **argv)
{
	static float in[2 * 48000 * 8], out[2 * 48000 * 8];
	const struct speaker_tuning *tuning = speaker_filter_tuning(argv[1]);
	if (!tuning)
		return 3;
	struct speaker_filter *s = speaker_filter_new(tuning);
	size_t n = fread(in, 2 * sizeof(float), 48000 * 8, stdin), step = atoi(argv[2]);
	if (argc > 3) {
		speaker_filter_process(s, in, out, n / 2 + 7);
		speaker_filter_reset(s);
	}
	for (size_t i = 0; i < n; i += step) /* in place, as the header allows */
		speaker_filter_process(s, in + 2 * i, in + 2 * i, n - i < step ? n - i : step);
	fwrite(in, 2 * sizeof(float), n, stdout);
	speaker_filter_free(s);
	return 0;
}
"""


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    d = tmp_path_factory.mktemp("filter")
    (d / "filter.c").write_text(PROGRAM)
    src = PKG / "audio-hal-bridge"
    return compile_c(d / "filter", [d / "filter.c", src / "speaker-filter.c"],
                     flags=[f"-I{src}", "-O2", "-Wall", "-Wextra", "-Werror", "-lm", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=undefined"], pkgs=())


@pytest.fixture
def through(program):
    def run(left, right=None, frames=1024, *more):
        data = array.array("f", (v for pair in zip(left, left if right is None else right) for v in pair))
        r = subprocess.run([program, "ansuz", str(frames), *more], input=data.tobytes(), capture_output=True, timeout=60)
        assert r.returncode == 0, r.stderr.decode()
        out = array.array("f", r.stdout)
        assert len(out) == len(data)
        return out[0::2], out[1::2]
    return run


def tone(hz, level, seconds=2.0):
    """level: RMS in dBFS"""
    a = math.sqrt(2) * 10 ** (level / 20)
    return [a * math.sin(2 * math.pi * hz * i / RATE) for i in range(int(RATE * seconds))]


def noise(peak, seconds=2.0):
    r = random.Random(1)
    return [r.uniform(-peak, peak) for _ in range(int(RATE * seconds))]


def db(samples):
    return 10 * math.log10(sum(v * v for v in samples) / len(samples) + 1e-20)


def at(samples, hz):
    """The level of one frequency (whole periods in the last second)"""
    s = samples[-RATE:]
    return 20 * math.log10(abs(sum(v * cmath.exp(-2j * math.pi * hz * i / RATE) for i, v in enumerate(s))) *
                           math.sqrt(2) / len(s) + 1e-12)


def test_only_a_phone_with_a_tuning(program):
    for phone in ("vienna", "ctwo", "", "ansuz2"):
        assert subprocess.run([program, phone, "64"], stdin=subprocess.DEVNULL).returncode == 3


def test_it_delays_by_what_it_says(through):
    click = [0.0] * 1000 + [0.2] + [0.0] * 1000
    out = through(click)[0]
    assert all(v == 0 for v in out[:1000 + DELAY]) and abs(out[1000 + DELAY]) > 0.05


def test_silence_stays_silence(through):
    assert set(through([0.0] * 5000)[0]) == {0.0}


def test_the_transfers_length_changes_nothing(through):
    sound = noise(0.3, 0.5)
    whole = through(sound, None, 1024)
    assert through(sound, None, 7) == whole and through(sound, None, 24000) == whole


def test_reset_leaves_nothing_of_the_sound_before(through):
    sound = noise(0.3, 0.5)
    assert through(sound, None, 1024, "again") == through(sound)


@pytest.mark.parametrize("hz", [600, 2000])
def test_quiet_comes_up_and_loud_stays(through, hz):
    gains = [db(through(tone(hz, level))[0][-RATE:]) - level for level in (-46, -26, -6)]
    assert gains[0] > gains[1] + 2 > gains[2] + 4
    assert gains[0] > 8 and abs(gains[2]) < 4.5


def test_hiss_is_not_raised(through):
    gain = db(through(tone(1500, -72))[0][-RATE:]) + 72
    assert -2 < gain < 3  # the equalizer only


@pytest.mark.parametrize("sound", [noise(1.0), tone(450, 0), tone(8000, -1),
                                   [0.0] * 9000 + tone(700, 0, 0.3) + [0.0] * 9000,
                                   [0.01 * v for v in tone(500, -3, 1)] + tone(500, -3, 1)])
def test_it_never_clips(through, sound):
    # Also a loud sound that starts while the levels are still raised
    left, right = through(sound)
    assert max(map(abs, left)) <= 0.8901 and left == right


def test_bass_comes_as_harmonics(through):
    plain = tone(80, -20)
    out = through(plain)[0]
    assert at(plain, 400) < -80
    assert max(at(out, 320), at(out, 400), at(out, 480)) > -45
    # Opposite in both channels, as no bass is mixed: nothing to make harmonics of
    out = through(plain, [-v for v in plain])[0]
    assert max(at(out, 320), at(out, 400), at(out, 480)) < -70


def test_what_the_speaker_cannot_play_goes(through):
    assert db(through(tone(40, -12))[0][-RATE:]) < -25


def test_both_sides_get_the_same_gain(through):
    # Far above the bass, whose harmonics go to both sides
    left, right = through(tone(3000, -20), tone(3000, -32))
    assert db(left[-RATE:]) - db(right[-RATE:]) == pytest.approx(12, abs=0.1)
