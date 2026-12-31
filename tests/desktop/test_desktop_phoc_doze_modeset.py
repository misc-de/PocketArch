# pocketarch-phoc as built (pinned phoc + wlroots, our patches, from the source cache): the doze
# preparation of wlroots' DRM backend (patches 0015 and 0039). MediaTek's driver skips the planes
# and the page-flip event of a modeset that reaches it with DOZE_ACTIVE set; wlroots then waited
# for that event forever and the always-on display froze. A modeset must therefore leave doze
# first and never enter it, and fail when the panel cannot leave it.
#
# drm_connector_doze_prepare() and drm_connector_doze_stop_idle() are taken from the patched
# drm.c and built with stand-ins for the connector, the timer and the doze commit, which prints
# every commit it is asked for. drm_crtc_end_left_doze() (patch 0057) likewise: the kernel keeps
# DOZE_ACTIVE over the end of the compositor that set it, the next one has to take it off.
#
# Patches 0070 and 0071: the panel timing of a dozing panel ("doze-refresh" of an output in phoc.ini).

import re
import shutil
import subprocess

import pytest

from conftest import compile_c
from prepare_helper import SRCDEST, Unavailable, run_prepare

pytestmark = pytest.mark.skipif(not SRCDEST.is_dir(), reason="no source cache")

FUNCTIONS = ("drm_connector_doze_stop_idle", "drm_connector_doze_prepare")

HARNESS = r"""
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

enum { WLR_ERROR = 1, WLR_INFO = 2, WLR_DEBUG = 3 };
struct wl_event_source { int unused; };
struct wlr_drm_crtc { struct { uint32_t doze_active; } props; };
struct wlr_drm_connector {
	struct wlr_drm_crtc *crtc;
	struct { bool enabled; } output;
	bool doze_pending, doze, doze_suspended;
	struct wl_event_source *doze_idle_timer;
};
struct wlr_drm_connector_state { bool active; bool doze; };

#define wlr_drm_conn_log(conn, level, fmt, ...) \
	printf("log %d " fmt "\n", level, ##__VA_ARGS__)

static unsigned commits, fail_mask;

static bool drm_atomic_doze_commit(struct wlr_drm_connector *conn, bool active, bool doze) {
	bool ok = !(fail_mask & (1u << commits++));
	printf("commit active=%d doze=%d %s\n", active, doze, ok ? "ok" : "failed");
	return ok;
}

static void wl_event_source_timer_update(struct wl_event_source *source, int ms) {
	printf("timer %d\n", ms);
}

@FUNCTIONS@

/* argv: doze suspended state.active state.doze enabled modeset test_only fail_mask has_prop */
int main(int argc, char **argv) {
	if (argc != 10) {
		return 2;
	}
	static struct wl_event_source timer;
	struct wlr_drm_crtc crtc = { .props = { .doze_active = atoi(argv[9]) ? 42 : 0 } };
	struct wlr_drm_connector conn = {
		.crtc = &crtc,
		.output = { .enabled = atoi(argv[5]) },
		.doze = atoi(argv[1]),
		.doze_suspended = atoi(argv[2]),
		.doze_idle_timer = &timer,
	};
	struct wlr_drm_connector_state state = { .active = atoi(argv[3]), .doze = atoi(argv[4]) };
	fail_mask = (unsigned)atoi(argv[8]);
	bool ok = drm_connector_doze_prepare(&conn, &state, atoi(argv[6]), atoi(argv[7]));
	printf("ret=%d doze=%d suspended=%d\n", ok, conn.doze, conn.doze_suspended);
	return 0;
}
"""


def extract(source, name):
    """The definition of the function NAME, from its signature to its closing brace."""
    m = re.search(r"^(?:static )?\w+ " + name + r"\(", source, re.M)
    assert m, f"{name} not in the source"
    depth, i = 0, source.index("{", m.end())
    for j in range(i, len(source)):
        depth += {"{": 1, "}": -1}.get(source[j], 0)
        if depth == 0:
            return source[m.start():j + 1]
    raise AssertionError(f"{name}: no closing brace")


@pytest.fixture(scope="module")
def phoc(tmp_path_factory):
    work = tmp_path_factory.mktemp("phoc-doze")
    try:
        r = run_prepare("pocketarch-phoc", work)
    except Unavailable as e:
        shutil.rmtree(work, ignore_errors=True)
        pytest.skip(str(e))
    assert r.returncode == 0, r.stdout + r.stderr
    yield work / "src/phoc"
    shutil.rmtree(work, ignore_errors=True)


@pytest.fixture(scope="module")
def drm_c(phoc):
    return (phoc / "subprojects/wlroots-0.20.x/backend/drm/drm.c").read_text()


@pytest.fixture(scope="module")
def prepare(drm_c, tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-doze-bin")
    src = out / "doze_harness.c"
    src.write_text(HARNESS.replace("@FUNCTIONS@", "\n\n".join(extract(drm_c, f)
                                                              for f in FUNCTIONS)))
    exe = compile_c(out / "doze_harness", [src])

    def run(*, doze=0, suspended=0, active=1, want=1, enabled=1, modeset=0, test_only=0,
            fail=0, prop=1):
        args = [doze, suspended, active, want, enabled, modeset, test_only, fail, prop]
        r = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True,
                           check=True)
        lines = r.stdout.splitlines()
        return [l for l in lines if l.startswith("commit")], lines[-1], r.stdout
    return run


def test_a_modeset_right_after_doze_on_does_not_enter_doze(prepare):
    # The freeze of 18.11.: a new refresh rate 0.1 s after "Doze on with the next commit"
    commits, result, _ = prepare(doze=0, want=1, modeset=1)
    assert commits == []
    assert result == "ret=1 doze=0 suspended=0"


def test_the_next_ordinary_frame_enters_doze(prepare):
    commits, result, _ = prepare(doze=0, want=1, modeset=0)
    assert commits == ["commit active=1 doze=1 ok"]
    assert result == "ret=1 doze=1 suspended=0"


def test_a_dozing_panel_leaves_doze_before_a_modeset(prepare):
    commits, result, out = prepare(doze=1, want=1, modeset=1)
    assert commits == ["commit active=1 doze=0 ok"]
    assert result == "ret=1 doze=0 suspended=0"
    assert "leaves its low-power mode for a modeset" in out
    assert "timer 0" in out  # no doze suspend after the modeset


def test_a_suspended_dozing_panel_comes_on_then_leaves_doze_for_a_modeset(prepare):
    commits, result, _ = prepare(doze=1, suspended=1, want=1, modeset=1)
    assert commits == ["commit active=1 doze=1 ok", "commit active=1 doze=0 ok"]
    assert result == "ret=1 doze=0 suspended=0"


def test_the_modeset_fails_when_the_panel_cannot_leave_doze(prepare):
    commits, result, out = prepare(doze=1, want=1, modeset=1, fail=0b1)
    assert commits == ["commit active=1 doze=0 failed"]
    assert result == "ret=0 doze=1 suspended=0"
    assert "cannot leave its low-power mode for a modeset" in out


def test_the_modeset_fails_when_the_crtc_does_not_come_on_again(prepare):
    commits, result, _ = prepare(doze=1, suspended=1, modeset=1, fail=0b1)
    assert commits == ["commit active=1 doze=1 failed"]
    assert result == "ret=0 doze=1 suspended=1"


def test_an_output_going_off_takes_doze_off_with_its_own_commit(prepare):
    # atomic_connector_add() clears DOZE_ACTIVE in the commit that switches the CRTC off
    commits, result, _ = prepare(doze=1, active=0, want=0, modeset=1)
    assert commits == []
    assert result == "ret=1 doze=1 suspended=0"


def test_a_frame_leaves_doze_as_before(prepare):
    commits, result, _ = prepare(doze=1, want=0, modeset=0)
    assert commits == ["commit active=1 doze=0 ok"]
    assert result == "ret=1 doze=0 suspended=0"


@pytest.mark.parametrize("case", [dict(test_only=1), dict(prop=0)])
def test_nothing_without_a_doze_property_or_for_a_test_commit(prepare, case):
    commits, result, _ = prepare(doze=1, want=1, modeset=1, **case)
    assert commits == []
    assert result == "ret=1 doze=1 suspended=0"


def test_both_commit_paths_pass_the_modeset_and_fail_with_the_preparation(drm_c):
    assert re.search(r"if \(!drm_connector_doze_prepare\(conn, &pending, pending_dev\.modeset, "
                     r"test_only\)\) \{\s*goto out;", drm_c)
    assert re.search(r"if \(!drm_connector_doze_prepare\(conn, conn_state,\s*"
                     r"output_state->base\.allow_reconfiguration, test_only\)\) \{\s*goto out;",
                     drm_c)
    assert drm_c.count("drm_connector_doze_prepare(") == 3  # definition and the two calls


# ----- a doze left by the compositor before (0057) -----

LEFT_HARNESS = r"""
#include <inttypes.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

enum { WLR_ERROR = 1, WLR_INFO = 2 };
struct wlr_drm_backend { int fd; };
struct wlr_drm_crtc { uint32_t id; struct { uint32_t active, doze_active; } props; };

#define wlr_log(level, fmt, ...) printf("log %d " fmt "\n", level, ##__VA_ARGS__)

static uint64_t active, doze;
static unsigned commits, fail_mask;

static bool get_drm_prop(int fd, uint32_t obj, uint32_t prop, uint64_t *ret) {
	*ret = prop == 42 ? doze : active;
	return true;
}

static bool drm_atomic_crtc_doze_commit(struct wlr_drm_backend *drm, struct wlr_drm_crtc *crtc,
		bool active, bool doze) {
	bool ok = !(fail_mask & (1u << commits++));
	printf("commit active=%d doze=%d %s\n", active, doze, ok ? "ok" : "failed");
	return ok;
}

@FUNCTIONS@

/* argv: active doze fail_mask has_prop */
int main(int argc, char **argv) {
	if (argc != 5) {
		return 2;
	}
	active = atoi(argv[1]);
	doze = atoi(argv[2]);
	fail_mask = (unsigned)atoi(argv[3]);
	struct wlr_drm_backend drm = { .fd = 3 };
	struct wlr_drm_crtc crtc = { .id = 113, .props = { 22, atoi(argv[4]) ? 42 : 0 } };
	drm_crtc_end_left_doze(&drm, &crtc);
	return 0;
}
"""


@pytest.fixture(scope="module")
def left(drm_c, tmp_path_factory):
    out = tmp_path_factory.mktemp("phoc-left-doze-bin")
    src = out / "left_harness.c"
    src.write_text(LEFT_HARNESS.replace("@FUNCTIONS@", extract(drm_c, "drm_crtc_end_left_doze")))
    exe = compile_c(out / "left_harness", [src])

    def run(*, active=1, doze=1, fail=0, prop=1):
        r = subprocess.run([str(exe), *map(str, (active, doze, fail, prop))],
                           capture_output=True, text=True, check=True)
        return r.stdout.splitlines()
    return run


def test_a_left_doze_is_taken_off(left):
    commit, log = left()
    assert commit == "commit active=1 doze=0 ok"
    assert log.startswith("log 2 ") and "taken off" in log


def test_a_crtc_that_went_off_dozing_comes_on_first(left):
    assert left(active=0)[:2] == ["commit active=1 doze=1 ok", "commit active=1 doze=0 ok"]


def test_a_crtc_without_a_mode_only_loses_the_property(left):
    first, second, log = left(active=0, fail=0b1)
    assert (first, second) == ("commit active=1 doze=1 failed", "commit active=0 doze=0 ok")
    assert "(off)" in log and "taken off" in log


def test_a_doze_that_stays_is_an_error(left):
    assert left(fail=0b1)[-1].startswith("log 1 ") and "cannot be taken off" in left(fail=0b1)[-1]


@pytest.mark.parametrize("case", [dict(doze=0), dict(prop=0)])
def test_without_a_left_doze_nothing_is_committed(left, case):
    assert left(**case) == []


def test_the_left_doze_goes_before_any_connector_is_set_up(drm_c):
    init = extract(drm_c.replace("\nbool init_drm_resources(", "\nstatic bool init_drm_resources("),
                   "init_drm_resources")
    assert init.index("iface->init(drm)") < init.index("drm_crtc_end_left_doze(drm, &drm->crtcs[i])")


# ----- the panel timing of a dozing panel (0070, 0071) -----

TIMING_HARNESS = r"""
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-util.h>

enum { WLR_INFO = 2 };
typedef struct { uint32_t clock; uint16_t hdisplay, vdisplay, vtotal; } drmModeModeInfo;
struct wlr_output_mode { struct wl_list link; };
struct wlr_drm_mode { struct wlr_output_mode wlr_mode; drmModeModeInfo drm_mode; int index; };
struct wlr_output { struct wl_list modes; };
struct wlr_drm_crtc { uint32_t id; struct { uint32_t disp_mode_idx; } props; };
struct wlr_drm_connector {
	struct wlr_output output;
	bool doze;
	struct wlr_drm_mode *doze_mode;
};
struct wlr_drm_connector_state { drmModeModeInfo mode; };
struct atomic { int value; };
static struct wlr_drm_connector connector;

#define wlr_drm_conn_log(conn, level, fmt, ...) ((void)(conn))
static struct wlr_drm_connector *get_drm_connector_from_output(struct wlr_output *output) {
	return &connector;
}
static void atomic_add(struct atomic *atom, uint32_t id, uint32_t prop, uint64_t value) {
	atom->value = (int)value;
}

@FUNCTIONS@

static int timing(struct wlr_drm_connector *conn, struct wlr_drm_connector_state *state,
		bool active, bool modeset) {
	struct wlr_drm_crtc crtc_ = { .id = 1, .props = { 42 } }, *crtc = &crtc_;
	struct atomic atom_ = { -1 }, *atom = &atom_;
@BLOCK@
	return atom->value;
}

/* argv: doze modeset doze_mode (-1: none) mode (-1: a custom one) */
int main(int argc, char **argv) {
	static struct wlr_drm_mode modes[] = {
		{ .drm_mode = { 429235, 1200, 2670, 2760 }, .index = 0 },
		{ .drm_mode = { 429235, 1200, 2670, 2762 }, .index = 1 },
		{ .drm_mode = { 214618, 1200, 2670, 2760 }, .index = 2 },
		{ .drm_mode = { 214618, 600, 1335, 1400 }, .index = 3 },
	};
	wl_list_init(&connector.output.modes);
	for (int i = 0; i < 4; i++) {
		wl_list_insert(connector.output.modes.prev, &modes[i].wlr_mode.link);
	}
	int doze_mode = atoi(argv[3]), mode = atoi(argv[4]);
	wlr_drm_connector_set_doze_mode(&connector.output, &modes[1].wlr_mode);
	wlr_drm_connector_set_doze_mode(&connector.output,
		doze_mode < 0 ? NULL : &modes[doze_mode].wlr_mode);
	connector.doze = atoi(argv[1]);
	struct wlr_drm_connector_state state = { { 1, 1200, 2670, 1 } };
	if (mode >= 0) {
		state.mode = modes[mode].drm_mode;
	}
	printf("%d\n", timing(&connector, &state, true, atoi(argv[2])));
	return 0;
}
"""


@pytest.fixture(scope="module")
def timing(phoc, drm_c, tmp_path_factory):
    atomic_c = (phoc / "subprojects/wlroots-0.20.x/backend/drm/atomic.c").read_text()
    block = re.search(r"^\tif \(active && crtc->props\.disp_mode_idx != 0\) \{\n.*?^\t\}\n",
                      extract(atomic_c, "atomic_connector_add"), re.M | re.S)[0]
    out = tmp_path_factory.mktemp("phoc-timing")
    src = out / "timing.c"
    src.write_text(TIMING_HARNESS.replace("@BLOCK@", block).replace("@FUNCTIONS@", "\n\n".join([
        extract(atomic_c, "connector_mode_index"), extract(atomic_c, "doze_mode_index"),
        extract(drm_c, "wlr_drm_connector_set_doze_mode")])))
    exe = compile_c(out / "timing", [src], pkgs=["wayland-server"])

    def run(*, doze, modeset=0, doze_mode=1, mode=0):
        return int(subprocess.run([str(exe), *map(str, (doze, modeset, doze_mode, mode))],
                                  capture_output=True, text=True, check=True).stdout)
    return run


def test_a_dozing_panel_runs_its_own_timing(timing):
    assert timing(doze=1) == 1
    # The first frame after the doze brings back what the owner picked
    assert timing(doze=0) == 0
    assert timing(doze=0, mode=2) == 2


def test_without_a_doze_mode_the_timing_stays(timing):
    # The Plinius
    assert timing(doze=1, doze_mode=-1) == 0
    assert timing(doze=1, doze_mode=-1, mode=2) == 2


def test_the_doze_timing_fits_the_mode(timing):
    # A modeset brings the timing of its mode; another size or a custom mode has no slow twin
    assert timing(doze=1, modeset=1, mode=2) == 2
    assert timing(doze=1, doze_mode=3) == 0
    assert timing(doze=1, mode=-1) == -1


def test_the_doze_mode_goes_with_the_modes(drm_c):
    destroy = extract(drm_c, "drm_connector_destroy_output")
    assert destroy.index("conn->doze_mode = NULL;") < destroy.index("free(mode);")


REFRESH_HARNESS = r"""
#include <glib.h>
#include <math.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <wayland-server-protocol.h>
#include <wayland-util.h>

typedef struct { struct { int width; } box; } PhocLightSensorConfig;
typedef enum { PHOC_OUTPUT_SCALE_FILTER_AUTO } PhocOutputScaleFilter;
typedef struct { int info; } PhocOutputModeConfig;
@TYPES@
static const char *output_prefix = "output:";
static PhocOutputScaleFilter parse_scale_filter (const char *s) { return 0; }
static gboolean parse_adapative_sync (const char *s) { return FALSE; }
static bool parse_modeline (const char *s, int *info) { return false; }
static void phoc_utils_fix_transform (enum wl_output_transform *t) { }
static void phoc_light_sensor_config_init (PhocLightSensorConfig *c) { }
static gboolean phoc_light_sensor_config_parse_box (PhocLightSensorConfig *c, const char *s) { return TRUE; }
static gboolean phoc_light_sensor_config_parse_weights (PhocLightSensorConfig *c, const char *s) { return TRUE; }
static gboolean phoc_light_sensor_config_parse_gain (PhocLightSensorConfig *c, const char *s) { return TRUE; }

struct wlr_output_mode { int refresh; struct wl_list link; };
struct wlr_output { const char *name; struct wl_list modes; };
typedef struct { struct wlr_output *wlr_output; } PhocOutput;
static int picked;
static void
wlr_drm_connector_set_doze_mode (struct wlr_output *output, struct wlr_output_mode *mode)
{
  picked = mode->refresh;
}

@FUNCTIONS@

/* argv: KEY VALUE pairs of the section [output:DSI-1] */
int
main (int argc, char **argv)
{
  /* What the Edge 50 Neo's driver lists, in mHz */
  static struct wlr_output_mode modes[] = {
    { 120000 }, { 119913 }, { 119956 }, { 90000 }, { 60000 }, { 30000 }, { 24000 },
  };
  struct wlr_output wlr_output = { "DSI-1" };
  PhocOutput output = { &wlr_output };
  PhocConfig config = { 0 };

  wl_list_init (&wlr_output.modes);
  for (guint i = 0; i < G_N_ELEMENTS (modes); i++)
    wl_list_insert (wlr_output.modes.prev, &modes[i].link);
  for (int i = 1; i + 1 < argc; i += 2)
    config_ini_handler (&config, "output:DSI-1", argv[i], argv[i + 1]);
  phoc_output_set_doze_refresh (&output,
                                ((PhocOutputConfig *) config.outputs->data)->doze_refresh_rate);
  printf ("%d\n", picked);
  return 0;
}
"""


def gnome_function(source, name):
    m = re.search(r"^(?:static )?[\w ]+\*?\n" + name + r" \(.*?^}\n", source, re.M | re.S)
    assert m, name
    return m[0]


def test_phoc_ini_names_the_mode_by_its_refresh_rate(phoc, tmp_path):
    settings, header, output = ((phoc / "src" / f).read_text()
                                for f in ("settings.c", "settings.h", "output.c"))
    types = "\n".join(re.search(r"^typedef struct " + n + r" \{.*?^\} \w+;\n", header, re.M | re.S)[0]
                      for n in ("_PhocOutputConfig", "_PhocConfig"))
    functions = [gnome_function(settings, f) for f in ("parse_boolean", "phoc_output_config_new",
                                                       "config_ini_handler")]
    functions.append(gnome_function(output, "phoc_output_set_doze_refresh"))
    src = tmp_path / "refresh.c"
    src.write_text(REFRESH_HARNESS.replace("@TYPES@", types).replace("@FUNCTIONS@", "\n".join(functions)))
    exe = compile_c(tmp_path / "refresh", [src], pkgs=["glib-2.0", "wayland-server"], flags=["-lm"])

    def picked(*args):
        r = subprocess.run([str(exe), *args], capture_output=True, text=True, check=True)
        return int(r.stdout.splitlines()[-1]), r.stderr
    assert picked("doze-refresh", "119.913") == (119913, "")
    assert picked("doze-refresh", "119.956") == (119956, "")
    assert picked("scale", "2.5") == (0, "")  # every other phone
    mode, err = picked("doze-refresh", "1")
    assert mode == 0 and "No mode with 1.000 Hz" in err


def test_the_doze_mode_is_set_before_the_first_frame(phoc):
    init = gnome_function((phoc / "src/output.c").read_text(), "phoc_output_initable_init")
    assert init.index("phoc_output_set_doze_refresh (self, output_config->doze_refresh_rate)") \
        < init.index("wlr_output_commit_state (self->wlr_output, &pending)")
