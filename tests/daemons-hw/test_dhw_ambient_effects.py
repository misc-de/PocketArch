# plinius-ambient, the particle effects (effects.c): every effect is created, stepped through a
# few seconds of tilting and shaking, a screen rotation and a pause, and built into quads; all
# vertices must stay finite (a NaN would blank the background) and the balls and the water must
# stay on the screen. The balls hop a little when the phone is moved up or down. Runs under ASan/UBSan; no GL context is made.

import functools

import pytest

from dhw_harness import PKG, build_harness, kv, run, sandboxed_source

DIR = PKG / "pocketarch-ambient"
EFFECTS = ["snow", "dust", "fireflies", "rain", "balls", "water"]
CONTAINED = {"balls", "water"}

HARNESS = r"""
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "effects.h"

/* Steps the effect for <seconds> at <dt>, gravity turning once round and shaking in between */
static int simulate(const struct effect *e, void *st, struct scene *sc, float seconds, float dt, double *t)
{
	int moving = 0;
	for (float s = 0; s < seconds; s += dt, *t += dt) {
		float a = (float)(*t * 0.4);
		sc->gravity[0] = 9.81f * sinf(a);
		sc->gravity[1] = 9.81f * cosf(a);
		sc->shake = fmodf((float)*t, 7) < 1 ? 40 : 0;
		sc->impulse[0] = fmodf((float)*t, 5) < 0.05f ? 1.5f : 0;
		sc->impulse[1] = 0;
		sc->impulse_out = fmodf((float)*t, 3) < 0.05f ? -0.2f : 0;
		moving = e->step(st, sc, dt);
	}
	return moving;
}

static void check(const char *label, const struct effect *e, void *st, const struct scene *sc, float margin)
{
	struct vertex_buffer vb = {0};
	e->build(st, sc, &vb);
	size_t bad = 0, outside = 0;
	for (size_t i = 0; i < vb.len; i++) {
		struct vertex *v = &vb.data[i];
		if (!isfinite(v->x) || !isfinite(v->y) || !isfinite(v->r) || !isfinite(v->a) || !isfinite(v->p))
			bad++;
		else if (v->x < -margin || v->x > sc->width + margin || v->y < -margin || v->y > sc->height + margin)
			outside++;
	}
	printf("%s=vertices %zu nonfinite %zu outside %zu\n", label, vb.len, bad, outside);
	free(vb.data);
}

/* The balls lying still (settled for 10 s at most), then the phone moved: <accel> m/s² for <time> s and as much back, along the
 * screen's normal ("out") or up the screen ("up"). Prints how much larger a ball
 * got (a hop towards the viewer) and how far one rose off its place (px). */
static int hop(const char *axis, float tilt, float accel, float time)
{
	const float dt = 1 / 60.0f;
	const struct effect *e = effect_find("balls");
	struct scene sc = {.width = 360, .height = 800, .scale = 3, .density = 0};
	sc.gravity[1] = 9.81f * sinf(tilt * (float)M_PI / 180);
	sc.gravity_into = 9.81f * cosf(tilt * (float)M_PI / 180);
	void *st = e->create(&sc);
	int moving = 1;
	for (int i = 0; i < 10 * 60 && moving; i++)
		moving = e->step(st, &sc, dt);
	struct vertex_buffer first = {0}, vb = {0};
	e->build(st, &sc, &first);
	sc.shake = 1;
	e->wake(st, &sc);
	float zoom = 1, rise = 0;
	for (float t = 0; t < 10 && (moving = e->step(st, &sc, dt)); t += dt) {
		float a = t < time ? accel : t < 2 * time ? -accel : 0;
		sc.impulse[1] = strcmp(axis, "up") ? 0 : -a * dt; /* y down */
		sc.impulse_out = strcmp(axis, "out") ? 0 : a * dt;
		vb.len = 0;
		e->build(st, &sc, &vb);
		/* The second half of the quads are the balls, the first their shadows; corners 0 and 2
		 * lie across from each other */
		for (size_t i = vb.len / 2; i < vb.len; i += 6) {
			struct vertex *v = &vb.data[i], *w = &first.data[i];
			zoom = fmaxf(zoom, (v[2].x - v[0].x) / (w[2].x - w[0].x));
			rise = fmaxf(rise, (w[0].y + w[2].y - v[0].y - v[2].y) / 2);
		}
	}
	printf("zoom=%.4f\nrise=%.2f\nrests=%d\n", zoom, rise, !moving);
	e->destroy(st);
	free(first.data);
	free(vb.data);
	return 0;
}

int main(int argc, char **argv)
{
	if (!strcmp(argv[1], "hop"))
		return hop(argv[2], strtof(argv[3], NULL), strtof(argv[4], NULL), strtof(argv[5], NULL));
	const struct effect *e = effect_find(argv[1]);
	int density = atoi(argv[2]);
	float margin = strtof(argv[3], NULL);
	if (!e) {
		printf("missing\n");
		return 0;
	}
	struct scene sc = {.width = 360, .height = 800, .scale = 3, .density = density,
			   .gravity = {0, 9.81f}};
	double t = 0;
	void *st = e->create(&sc);
	simulate(e, st, &sc, 6, 1 / 60.0f, &t);
	check("portrait", e, st, &sc, margin);
	/* Turned to landscape */
	sc.width = 800;
	sc.height = 360;
	e->update(st, &sc, 800 / 360.0f, 360 / 800.0f);
	simulate(e, st, &sc, 6, 1 / 40.0f, &t);
	check("landscape", e, st, &sc, margin);
	/* The longest frame the client passes (it clamps dt to 0..0.1 s); with "zero" also an empty
	 * one, which the clamp allows (a draw in the same microsecond as the last step) */
	e->step(st, &sc, 0.1f);
	if (argc > 4 && !strcmp(argv[4], "zero"))
		e->step(st, &sc, 0.0f);
	check("long-frame", e, st, &sc, margin);
	/* Lying flat and still: things come to rest (or keep falling, for snow and rain) */
	sc.gravity[0] = sc.gravity[1] = 0;
	sc.shake = sc.impulse[0] = sc.impulse_out = 0;
	int moving = 1, flat_steps = argc > 5 ? atoi(argv[5]) : 120;
	for (int i = 0; i < flat_steps && moving; i++)
		moving = e->step(st, &sc, 1 / 60.0f);
	check("flat", e, st, &sc, margin);
	/* At rest: nothing changed keeps it resting; a shake wakes it, or the tilt given */
	int still = e->wake ? e->wake(st, &sc) : -1;
	if (argc > 6)
		sc.gravity[0] = strtof(argv[6], NULL);
	else
		sc.shake = 100;
	printf("rest=%d still=%d woken=%d\n", !moving, still, e->wake ? e->wake(st, &sc) : -1);
	e->destroy(st);
	return 0;
}
"""


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    d = tmp_path_factory.mktemp("effects")
    effects = sandboxed_source(DIR / "effects.c", d, [])
    panorama = sandboxed_source(DIR / "panorama.c", d, [])
    exe = build_harness(d, "effects", HARNESS, flags=["-O2", f"-I{DIR}", str(effects), str(panorama)],
                        pkgs=("gdk-pixbuf-2.0", "glesv2"))
    return functools.partial(run, exe)


def check_phases(out, name):
    for phase in ("portrait", "landscape", "long-frame", "flat"):
        parts = out[phase].split()
        assert int(parts[1]) > 0, f"{phase}: nothing drawn"
        assert parts[3] == "0", f"{phase}: {out[phase]}"
        if name in CONTAINED:
            assert parts[5] == "0", f"{phase}: left the screen: {out[phase]}"


@pytest.mark.parametrize("density", [0, 2])
@pytest.mark.parametrize("name", EFFECTS)
def test_effect_stays_finite(sim, name, density):
    # Snow, rain and the glow particles are born outside and drift through: only finiteness
    check_phases(kv(sim(name, density, 60 if name in CONTAINED else 1e9).stdout), name)


@pytest.mark.parametrize("name", EFFECTS)
def test_zero_time_step(sim, name):
    check_phases(kv(sim(name, 1, 60 if name in CONTAINED else 1e9, "zero").stdout), name)


@pytest.mark.parametrize("name", sorted(CONTAINED))
def test_contained_effects_rest_and_wake(sim, name):
    out = kv(sim(name, 0, 60, "nozero", 30 * 60).stdout)
    assert out["rest"] == "1 still=0 woken=1"


def test_slight_tilt_wakes_balls(sim):
    # Half a degree of tilt (0.09 m/s²) sets resting balls rolling again
    out = kv(sim("balls", 0, 60, "nozero", 30 * 60, 0.09).stdout)
    assert out["rest"] == "1 still=0 woken=1"


def hop(sim, axis, tilt, accel, time):
    out = kv(sim("hop", axis, tilt, accel, time).stdout)
    if tilt in (0, 180):
        assert out["rests"] == "1"  # lying flat, they come to rest again
    return float(out["zoom"]), float(out["rise"])


@pytest.mark.parametrize("accel", [2, -2])
@pytest.mark.parametrize("tilt", [0, 45])
def test_balls_hop_when_lifted_or_lowered(sim, tilt, accel):
    # The phone lifted (2) or lowered (-2) as by hand: well off the glass (1.3 radii and more)
    zoom, _ = hop(sim, "out", tilt, accel, 0.15)
    assert 1.2 < zoom <= 1.601


def test_balls_hop_off_the_edge(sim):
    # Held upright and lowered quickly: off the lower edge, and not off the glass
    zoom, rise = hop(sim, "up", 90, -5, 0.12)
    assert zoom == 1
    assert 80 < rise < 180


@pytest.mark.parametrize("axis,tilt", [("out", 0), ("up", 90)])
def test_still_hand_lifts_no_ball(sim, axis, tilt):
    zoom, rise = hop(sim, axis, tilt, 0.6, 0.2)
    assert zoom < 1.01 and rise < 1


@pytest.mark.parametrize("axis,tilt", [("out", 0), ("out", 90), ("out", 180), ("up", 90)])
def test_hops_stay_small_however_hard_the_shake(sim, axis, tilt):
    # 4 radii at most, 0.15 of it in size; 160 px off the edge, a push by another ball on top
    zoom, rise = hop(sim, axis, tilt, 12, 0.3)
    assert zoom <= 1.601 and rise < 400


def test_unknown_effect(sim):
    assert sim("fog", 0, 0).stdout.strip() == "missing"
