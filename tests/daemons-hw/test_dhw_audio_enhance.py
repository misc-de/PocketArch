# audio-hal-bridge: the speaker's sound enhancement. First the bridge with a stand-in effect that
# doubles the sound (c/dhw_audio_harness.c): when it is heard (media alone on the speaker), when
# not (another role, a call, other devices, the switch), how it joins and leaves, that the volume
# sliders work past it, and the delay the node reports. Then enhance.c itself with a stand-in for
# libhybris: the effect's library, its settings, the vendor's service, the mark of a crash, and our
# own filter on a phone that has a tuning instead. The filter itself: test_dhw_audio_speaker_filter.py.

import subprocess

import pytest

from conftest import PKG, compile_c
from dhw_audio_helpers import audio, environment  # noqa: F401 (fixture)
from dhw_harness import FAKES
from test_dhw_hybris_buffer_age import android_headers

ROLE = "input.loopback.sink.role."
READY = ("enhances", "setup", "compact", "enhance-on:1", "enhance-load")
# The sinks of two roles, the media playing at half volume
ROLES = (f"global:50:Node:node.name={ROLE}multimedia;media.class=Audio/Sink",
         f"global:51:Node:node.name={ROLE}ringtone;media.class=Audio/Sink",
         "role-props:50:Props:1.0:0.5,0.5", "node-state:50:running")


def heard(out):
    return [line for line in out.splitlines() if line.startswith(("out-write", "enhance-st", "audio-hal"))]


def play(audio, *cmds, before=READY + ROLES):
    return audio(*before, *cmds, "at:out-standby:1:async:on:hal_output", "run-playback", FAKE_ENHANCE=1)


def test_a_phone_without_one_is_as_before(audio):
    out = audio(*READY[:3], "enhance-setup", *ROLES[:1], "media", "port:hal_output")
    assert "format=S16LE/48000/2/FL,FR" in next(x for x in out.splitlines() if x.startswith("stream-connect hal_output"))
    assert "enhance settings=0 on=0" in out and "enhance-new" not in out and "bind 50" not in out


def test_the_speakers_node_takes_float(audio):
    out = audio("enhances", "open-hal", "connect-port:hal_output", "connect-port:hal_earpiece", FAKE_ENHANCE=1)
    # As many frames per transfer, twice the bytes; the earpiece stays at 16 bit
    assert "chunks out=32768 " in out and "frame-sizes=8,2,4" in out
    formats = [x.rsplit("=", 1)[1] for x in out.splitlines() if x.startswith("stream-connect")]
    assert formats == ["F32LE/48000/2/FL,FR", "S16LE/48000/2/FL,FR"]
    assert "node.latency=4096/48000" in out


def test_media_on_the_speaker_is_enhanced_from_its_start(audio):
    out = play(audio, "at:out-write:9:sync:off:hal_output", "at:out-standby:2:async:quit")
    # No plain transfer first; while the output lingers the effect plays on with silence, and ends
    # with the standby
    assert heard(out) == ["audio-hal-bridge: the speaker's enhancement is ready", "out-write silence x6",
                          "enhance-start", "out-write data 2000..2000 x3", "out-write silence x35", "enhance-stop"]


def test_the_effect_does_not_see_the_volume(audio):
    # The speaker at 0.25, the media at 0.5: 1000 is a sound of 8000, and comes out twice as loud
    out = play(audio, "control:hal_output:volume:0.25", "at:enhance:2:sync:enhance-in", "at:out-write:8:sync:quit")
    assert f"enhance-in {8000 / 32768:.3f}" in out and heard(out).count("out-write data 2000..2000") == 2


def test_without_volume_the_effect_gets_silence(audio):
    out = play(audio, "control:hal_output:volume:0", "stream:hal_output:value:0", "at:enhance:2:sync:enhance-in",
               "at:out-write:8:sync:quit")
    assert "enhance-in 0.000" in out and "out-write data" not in out


def test_loud_sound_is_clipped(audio):
    out = play(audio, "stream:hal_output:value:-30000", "at:out-write:8:sync:quit")
    assert "out-write data -32768..-32768 x2" in out


def test_a_ringtone_gets_the_plain_speaker(audio):
    out = play(audio, "at:out-write:8:sync:node-state:51:running", "at:out-write:11:sync:node-state:51:idle",
               "at:out-write:14:sync:quit")
    # Faded within one transfer each way, in one run of the effect each
    assert heard(out)[1:] == ["out-write silence x6", "enhance-start", "out-write data 2000..2000 x2",
                              "enhance-stop", "out-write data 2000..1000", "out-write data 1000..1000 x2",
                              "enhance-start", "out-write data 1000..1000", "out-write data 1000..2000",
                              "out-write data 2000..2000"]


@pytest.mark.parametrize("cmd", ["enhance-on:0", "node-state:51:running", "aec:1"])
def test_plain_from_the_start(audio, cmd):
    out = play(audio, cmd, "at:out-write:8:sync:quit")
    assert "enhance-start" not in out and "out-write data 1000..1000" in out


def test_another_sink_beside_it(audio):
    out = play(audio, "at:out-write:8:sync:on:hal_earpiece", "at:out-write:10:sync:quit")
    assert "enhance-stop" in out and "out-write data 2000..2000" in heard(out)[-1]  # both plain, mixed


def test_a_headset_changing_its_profile_keeps_the_speaker_silent(audio):
    out = play(audio, "at:out-write:7:sync:quiet:200", "at:out-write:11:sync:quit")
    lines = heard(out)
    assert lines[3:] == ["out-write data 2000..2000", "out-write silence x3", "out-write data 2000..2000"]


def test_a_call_and_headphones_get_no_enhancement(audio):
    # sco, headphones, headset mic, call, speaker in the call, playing, aec
    for route in ("0:0:0:1:1:1:0", "0:1:0:0:0:1:0", "1:0:0:0:0:1:0"):
        out = audio(*READY, *ROLES, "route:" + route, "at:out-standby:1:async:on:hal_output",
                    "at:out-write:8:sync:quit", "run-playback", FAKE_ENHANCE=1)
        assert "enhance-start" not in out, route


def test_the_node_tells_the_delay(audio):
    out = play(audio, "at:out-write:8:sync:idle", "at:out-write:9:sync:off:hal_output", "at:out-standby:2:async:quit",
               before=READY + ROLES) + audio("enhances", "setup", FAKE_ENHANCE=1)
    assert "latency hal_output 1216" in out
    # The apps read it at the ports, which get only this one
    assert "port-latency hal_output input 1216..1216" in out


def test_the_effect_fails_while_it_plays(audio):
    out = play(audio, "at:out-write:8:sync:fail:enhance_process", "at:out-write:11:sync:quit")
    assert heard(out)[1:] == ["out-write silence x6", "enhance-start", "out-write data 2000..2000 x2",
                              "audio-hal-bridge: the speaker's enhancement failed: off until the bridge restarts",
                              "out-write data 1000..1000 x3"]


def test_the_effect_does_not_start(audio):
    out = play(audio, "fail:enhance_start", "at:out-write:9:sync:quit")
    assert out.count("enhance-start") == 1 and "out-write data 1000..1000 x3" in out


def test_what_plays(audio):
    out = audio("enhances", "setup", *ROLES, "media", "node-state:51:running", "media", "node-state:50:idle", "media",
                "node-state:51:idle", "media", "node-state:50:running", "media", "node-state:50:idle", "media",
                "node-info:51", "role-props:51:Props:0.1:0.1", "media", "remove:51", "remove:50", "media",
                FAKE_ENHANCE=1)
    assert [x for x in out.splitlines() if x.startswith("media-only")] == [
        "media-only=1 gain=0.500", "media-only=0 gain=0.500", "media-only=0 gain=0.500",
        "media-only=0 gain=0.500",  # nothing plays: as before
        "media-only=1 gain=0.500", "media-only=1 gain=0.500", "media-only=1 gain=0.500",
        "media-only=0 gain=1.000"]
    assert "subscribe 50 Props" in out and "proxy-destroy 50 Node" in out


def test_more_role_sinks_than_expected_and_one_that_cannot_be_bound(audio):
    out = audio("enhances", "setup", "fail:bind:60", f"globals:60:10:Node:node.name={ROLE}x;media.class=Audio/Sink",
                "remove:61", FAKE_ENHANCE=1)
    assert out.count("subscribe") == 8 and "subscribe 69" not in out


def test_the_service_comes_up_later(audio):
    out = audio("enhances", "setup", "enhance-on:1", "fail:enhance_service*2", "enhance-load", "timeouts",
                "enhance-load", "enhance-load", "enhance-load", FAKE_ENHANCE=1)
    lines = [x for x in out.splitlines() if x.startswith("enhance")]
    assert lines == ["enhance-new frames=4096 again", "enhance loaded=0 waiting=1", "enhance-new frames=4096 again",
                     "enhance loaded=0 waiting=1", "enhance-new frames=4096 ok", "enhance loaded=1 waiting=0",
                     "enhance loaded=1 waiting=0"]


def test_the_service_never_comes_up(audio):
    out = audio("enhances", "setup", "compact", "enhance-on:1", "fail:enhance_service", *["enhance-load"] * 60,
                FAKE_ENHANCE=1)
    assert "no speaker enhancement, its service does not come up" in out
    assert out.rstrip().endswith("enhance loaded=0 waiting=0")


def test_it_cannot_be_loaded(audio):
    out = audio("enhances", "setup", "enhance-on:1", "fail:enhance_new", "enhance-load", FAKE_ENHANCE=1)
    assert "enhance loaded=0 waiting=0" in out


@pytest.fixture(scope="module")
def schemas(tmp_path_factory):
    d = tmp_path_factory.mktemp("schemas")
    (d / "s.gschema.xml").write_text((PKG / "audio-hal-bridge" / "org.pocketarch.sound.gschema.xml").read_text())
    subprocess.run(["glib-compile-schemas", "--strict", str(d)], check=True)
    return d


def test_the_switch(audio, schemas):
    out = audio("enhances", "setup", "enhance-setup", "enhance-switch:0", "enhance-switch:1", FAKE_ENHANCE=1,
                GSETTINGS_SCHEMA_DIR=schemas)
    assert [x for x in out.splitlines() if x.startswith("enhance")] == [
        "enhance-new frames=4096 ok", "enhance settings=1 on=1", "enhance on=0", "enhance on=1"]  # loaded once


def test_the_switch_while_the_service_is_awaited(audio, schemas):
    out = audio("enhances", "setup", "fail:enhance_service*2", "enhance-setup", "enhance-switch:0", "enhance-switch:1",
                "enhance-switch:0", "enhance-load", "enhance-switch:1", FAKE_ENHANCE=1, GSETTINGS_SCHEMA_DIR=schemas)
    # Off and on again meanwhile: the queued try is the only one; off when it comes: none until on
    assert [x for x in out.splitlines() if x.startswith("enhance-new")] == ["enhance-new frames=4096 again"] * 2


def test_the_bridge_as_a_whole(audio, schemas):
    r = audio.main(["barrier", "sigterm"], FAKE_ENHANCE=1, GSETTINGS_SCHEMA_DIR=schemas)
    lines = r.stdout.splitlines()
    assert r.returncode == 0
    assert lines.index("audio-hal-bridge: the speaker's enhancement is ready") < lines.index("hal-close") < \
        lines.index("enhance-free")


# ---- enhance.c ----

HARNESS = r"""
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define fprintf(f, ...) printf(__VA_ARGS__)
#include "enhance.c"
#undef fprintf

/* The phone's name, after as many questions without an answer as PHONE_LATE says */
int property_get(const char *key, char *value, const char *fallback)
{
	static int asked;
	const char *late = getenv("PHONE_LATE"), *phone = getenv("PHONE");
	strcpy(value, fallback);
	if (strcmp(key, "ro.product.vendor.device") || asked++ < (late ? atoi(late) : 0))
		return strlen(value);
	return strlen(strcpy(value, phone ? phone : "other"));
}

static const char *failing;
static int fails(const char *what) { return failing && !strcmp(failing, what); }

static int32_t process(effect_handle_t self, audio_buffer_t *in, audio_buffer_t *out)
{
	out->f32[0] = in->f32[0] + in->frameCount;
	return fails("process") ? -EINVAL : 0;
}
static int32_t effect_command(effect_handle_t self, uint32_t code, uint32_t size, void *data, uint32_t *reply, void *answer)
{
	char name[32];
	snprintf(name, sizeof(name), "cmd%u", code);
	printf("command %u size=%u reply=%u", code, size, reply ? *reply : 0);
	if (code == EFFECT_CMD_SET_CONFIG) {
		effect_config_t *c = data;
		printf(" %u/%#x/%#x/%zu access=%d,%d", c->inputCfg.samplingRate, c->inputCfg.channels, c->outputCfg.format,
		       c->outputCfg.buffer.frameCount, c->inputCfg.accessMode, c->outputCfg.accessMode);
	} else if (code == EFFECT_CMD_SET_DEVICE) {
		printf(" device=%#x", *(uint32_t *)data);
	} else if (code == EFFECT_CMD_SET_PARAM) {
		effect_param_t *p = data;
		int32_t *v = (int32_t *)p->data;
		printf(" psize=%u vsize=%u %d: %#x,%d,%d", p->psize, p->vsize, v[0], v[1], v[2], v[3]);
	}
	printf("\n");
	if (answer)
		*(int32_t *)answer = fails("status") ? -ENODEV : 0;
	return fails(name) ? -EINVAL : 0;
}
static const struct effect_interface_s interface = {process, effect_command, NULL, NULL};
static const struct effect_interface_s *the_effect = &interface;
static int32_t create(const effect_uuid_t *uuid, int32_t session, int32_t io, effect_handle_t *handle)
{
	printf("create %08x session=%d\n", uuid->timeLow, session);
	*handle = fails("handle") ? NULL : (effect_handle_t)&the_effect;
	return fails("create") ? -ENODEV : 0;
}
static int32_t release(effect_handle_t handle)
{
	printf("release\n");
	return 0;
}
static audio_effect_library_t library = {.tag = AUDIO_EFFECT_LIBRARY_TAG, .create_effect = create, .release_effect = release};

static void *check_service(const char *name)
{
	printf("service %s\n", name);
	return fails("service") ? NULL : &library;
}
static void dec_strong(void *binder) { printf("binder released\n"); }
static void start_threads(void) { printf("binder threads\n"); }
void *fake_hybris_dlopen(const char *name, int flags)
{
	return fails(name) ? NULL : (void *)name;
}
void *fake_hybris_dlsym(void *handle, const char *name)
{
	library.tag = fails("tag") ? 0 : AUDIO_EFFECT_LIBRARY_TAG;
	return fails(name)			    ? NULL
	       : !strcmp(name, "AELI")		    ? (void *)&library
	       : !strcmp(name, "AServiceManager_checkService") ? (void *)check_service
	       : !strcmp(name, "AIBinder_decStrong")	    ? (void *)dec_strong
							    : (void *)start_threads;
}
const char *fake_hybris_dlerror(void) { return "not found"; }

int main(int argc, char **argv)
{
	bool again;
	float in[4] = {1}, out[4];
	failing = argc > 1 ? argv[1] : NULL;
	printf("available %d\n", enhance_available());
	struct enhance *e = enhance_new(960, &again);
	printf("new %d again %d mark %d\n", e != NULL, again, access("run/audio-hal-bridge-enhance", F_OK) == 0);
	if (e) {
		failing = argc > 2 ? argv[2] : NULL;
		printf("delay %zu\n", enhance_delay(e));
		printf("start %d\n", enhance_start(e));
		bool ok = enhance_process(e, in, out, 2);
		printf("process %d %.0f\n", ok, out[0]);
		enhance_stop(e);
		if (argc > 3)
			_exit(1); /* as a crash: the mark stays */
	}
	enhance_free(e);
	printf("end mark %d\n", access("run/audio-hal-bridge-enhance", F_OK) == 0);
	return 0;
}
"""


@pytest.fixture(scope="module")
def module(tmp_path_factory):
    d = tmp_path_factory.mktemp("enhance")
    (d / "harness.c").write_text(HARNESS)
    src = PKG / "audio-hal-bridge"
    return compile_c(d / "enhance", [d / "harness.c", src / "speaker-filter.c"],
                     flags=[f"-I{src}", f"-I{android_headers()}", "-idirafter", str(FAKES), "-DFAKE_HYBRIS_HOOKS", "-DPHONE_WAIT_MS=300", "-lm",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=undefined"], pkgs=())


@pytest.fixture
def run_module(module, tmp_path):
    (tmp_path / "run").mkdir()

    def call(*args, **env):
        e = environment(tmp_path, XDG_RUNTIME_DIR=tmp_path / "run", ASAN_OPTIONS="detect_leaks=0")
        e.update(env)
        r = subprocess.run([module, *args], env=e, cwd=tmp_path, capture_output=True, text=True, timeout=20)
        assert r.returncode == (1 if len(args) > 2 else 0), r.stderr
        return r.stdout.splitlines()
    return call


def test_module_sets_the_effect_up(run_module):
    lines = run_module()
    assert lines == [
        "available 0", "service vendor.dolby.dms.IDms/default", "binder released", "binder threads",
        "create 9d4921da session=0", "command 0 size=0 reply=4",
        next(x for x in lines if x.startswith("command 1 ")), "command 9 size=4 reply=0 device=0x2",
        "command 5 size=28 reply=4 psize=4 vsize=12 5: 0,1,1",
        "command 5 size=28 reply=4 psize=4 vsize=12 5: 0xa000000,1,2",
        "new 1 again 0 mark 1", "delay 1216", "command 2 size=0 reply=4", "command 3 size=0 reply=4", "start 1", "process 1 3",
        "command 4 size=0 reply=4", "release", "end mark 0"]
    assert " 48000/0x3/0x5/960 access=1,0" in lines[6]


@pytest.mark.parametrize("what", ["libbinder_ndk.so", "service", "AServiceManager_checkService",
                                  "ABinderProcess_startThreadPool"])
def test_module_waits_for_the_service(run_module, what):
    lines = run_module(what)
    assert lines[-2:] == ["new 0 again 1 mark 0", "end mark 0"] and not any(x.startswith("create") for x in lines)


@pytest.mark.parametrize("what", ["/vendor/lib64/soundfx/libswdap.so", "AELI", "tag", "create", "handle", "status",
                                  "cmd0", "cmd1", "cmd9", "cmd5"])
def test_module_gives_up(run_module, what):
    lines = run_module(what)
    assert lines[-2:] == ["new 0 again 0 mark 0", "end mark 0"]
    assert ("release" in lines) == (what.startswith("cmd") or what == "status")
    assert any(x.startswith("audio-hal-bridge: ") for x in lines)


def test_module_failures_while_it_plays(run_module):
    assert "process 0 3" in run_module("-", "process")
    assert "start 0" in run_module("-", "cmd3")


def test_module_stays_off_after_a_crash(run_module, tmp_path):
    run_module("-", "-", "crash")
    lines = run_module()
    assert "new 0 again 0 mark 1" in lines and lines[-1] == "end mark 1"
    assert any("stays off until the next login" in x for x in lines)
    (tmp_path / "run" / "audio-hal-bridge-enhance").unlink()  # a new login
    assert "new 1 again 0 mark 1" in run_module()


def test_module_without_a_runtime_directory(run_module):
    for directory in ("", "/nowhere/at/all"):
        assert "new 1 again 0 mark 0" in run_module(XDG_RUNTIME_DIR=directory)


def test_module_our_own_filter(run_module):
    # Neither library nor service nor mark; 2 frames in, nothing out yet: the filter looks ahead
    assert run_module(PHONE="ansuz") == ["available 1", "new 1 again 0 mark 0", "delay 96", "start 1", "process 1 0",
                                         "end mark 0"]


@pytest.mark.parametrize("late, available", [(2, 1), (99, 0)])
def test_module_the_phones_name_comes_late(run_module, late, available):
    assert run_module(PHONE="ansuz", PHONE_LATE=str(late))[0] == f"available {available}"


def test_settings_is_told_only_on_a_phone_with_one(audio, schemas, tmp_path):
    told = tmp_path / "audio-hal-bridge-enhances"
    audio("setup", "enhance-setup", GSETTINGS_SCHEMA_DIR=schemas, XDG_RUNTIME_DIR=tmp_path)
    assert not told.exists()
    audio("enhances", "setup", "enhance-setup", FAKE_ENHANCE=1, GSETTINGS_SCHEMA_DIR=schemas, XDG_RUNTIME_DIR=tmp_path)
    assert told.exists()
    # The bridge as a whole takes it away at its end
    assert audio.main(["barrier", "sigterm"], FAKE_ENHANCE=1, GSETTINGS_SCHEMA_DIR=schemas,
                      XDG_RUNTIME_DIR=tmp_path).returncode == 0
    assert not told.exists()


def test_settings_cannot_be_told(audio, schemas):
    out = audio("enhances", "setup", "enhance-setup", FAKE_ENHANCE=1, GSETTINGS_SCHEMA_DIR=schemas,
                XDG_RUNTIME_DIR="/nowhere/at/all")
    assert "Settings shows no switch for the speaker's enhancement: " in out and "enhance settings=1 on=1" in out
