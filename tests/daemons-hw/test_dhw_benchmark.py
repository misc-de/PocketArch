# pocketarch-benchmark: the measuring programs. The parts run for real on the host, only briefly and
# with small blocks: every announced value comes out once, in order and above zero, and what cannot
# be measured ends with an error line instead of a number (a file system that lives in the page
# cache, no memory, no space, no driver). The small programs of the CPU part are checked for right
# results (the coder against its input, SHA-256 against hashlib, the sort and the matrices against
# simple versions). plinius-tflite with the NPU is a stand-in.

import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

from conftest import REPO, compile_c
from dhw_harness import PKG, build_harness, run

DIR = PKG / "pocketarch-benchmark"
PARTS = ["bench-cpu.c", "bench-memory.c", "bench-storage.c", "bench-gpu.c"]


def lines(out, kind):
    return [line.split(" ", 2)[1:] for line in out.splitlines() if line.startswith(kind + " ")]


def results(out):
    return {key: float(value) for key, value in lines(out, "result")}


def error(out):
    found = [line[6:] for line in out.splitlines() if line.startswith("error ")]
    assert len(found) == 1, out
    return found[0]


@pytest.fixture(scope="module")
def areas():
    """The keys the app expects of each part, in its order."""
    # GTK 4 in a process of its own, this one may have GTK 3
    code = ("import json, runpy, sys; app = runpy.run_path(sys.argv[1], run_name='benchmark'); "
            "print(json.dumps({a.key: [t.key for t in a.tests] for a in app['make_areas']()}))")
    r = subprocess.run([sys.executable, "-c", code, str(DIR / "pocketarch-benchmark.py")], capture_output=True, text=True)
    if "Namespace" in r.stderr and r.returncode:
        pytest.skip("no GTK 4 or libadwaita on the host")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture(scope="module")
def runner(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench") / "pocketarch-benchmark-run"
    return compile_c(out, [DIR / "pocketarch-benchmark-run.c", *(DIR / p for p in PARTS)],
                     flags=["-lm"], pkgs=["egl", "glesv2"])


@pytest.fixture
def disk():
    """A directory on a real disk: /tmp is memory here, which the storage part refuses."""
    path = REPO / "build" / f"test-benchmark-{os.getpid()}"
    path.mkdir(parents=True)
    kind = subprocess.run(["stat", "-f", "-c", "%T", str(path)], capture_output=True, text=True).stdout.strip()
    try:
        if kind == "tmpfs":
            pytest.skip("build/ is in memory")
        yield path
    finally:
        shutil.rmtree(path)


# --- the parts ----------------------------------------------------------------------------------

@pytest.mark.parametrize("part", ["cpu", "memory"])
def test_part_prints_every_value_the_app_expects(runner, areas, part):
    r = run(runner, "-s", "0.01", "-m", "4", part, timeout=60)
    assert [key for key, _v in lines(r.stdout, "result")] == areas[part]
    assert all(v > 0 for v in results(r.stdout).values())


def test_memory_too_large(runner):
    r = run(runner, "-s", "0.01", "-m", str(1 << 30), "memory", check=False)
    assert r.returncode == 1 and error(r.stdout) == "Not enough memory"


def test_storage(runner, areas, disk):
    r = run(runner, "-s", "0.05", "-m", "16", "storage", disk, check=False, timeout=60)
    if r.returncode and error(r.stdout) == "The storage cannot be read past the cache":
        pytest.skip("this file system keeps its pages")
    assert r.returncode == 0, r.stdout
    assert [key for key, _v in lines(r.stdout, "result")] == areas["storage"]
    assert all(v > 0 for v in results(r.stdout).values())
    assert list(disk.iterdir()) == []


def test_storage_never_reports_the_page_cache(runner, tmp_path):
    kind = subprocess.run(["stat", "-f", "-c", "%T", str(tmp_path)], capture_output=True, text=True).stdout.strip()
    if kind != "tmpfs":
        pytest.skip("/tmp is on a disk")
    r = run(runner, "-s", "0.01", "-m", "4", "storage", tmp_path, check=False)
    assert r.returncode == 1 and error(r.stdout) == "The storage cannot be read past the cache"
    assert list(results(r.stdout)) == ["storage-write"]
    assert list(tmp_path.iterdir()) == []


def test_storage_without_space_or_directory(runner, tmp_path):
    r = run(runner, "-m", str(1 << 40), "storage", tmp_path, check=False)
    assert r.returncode == 1 and error(r.stdout) == "Not enough free storage"
    r = run(runner, "-m", "1", "storage", tmp_path / "none", check=False)
    assert r.returncode == 1 and "No such file" in error(r.stdout)


def test_storage_directory_without_write_permission(runner, tmp_path):
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o500)
    r = run(runner, "-m", "1", "storage", closed, check=False)
    assert r.returncode == 1 and "Permission denied" in error(r.stdout)


def test_storage_write_error(runner, tmp_path):
    # No file may grow beyond 2 MiB: the third block fails
    code = ("import os, resource, signal, sys; signal.signal(signal.SIGXFSZ, signal.SIG_IGN); "
            "resource.setrlimit(resource.RLIMIT_FSIZE, (2 << 20, 2 << 20)); os.execv(sys.argv[1], sys.argv[1:])")
    r = run(sys.executable, "-c", code, runner, "-m", "4", "storage", tmp_path, check=False)
    assert r.returncode == 1 and error(r.stdout) == "File too large" and not results(r.stdout)
    assert list(tmp_path.iterdir()) == []


def gpu_env():
    return {"PATH": "/usr/bin", "EGL_PLATFORM": "surfaceless", "LIBGL_ALWAYS_SOFTWARE": "1",
            "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json"}


def test_gpu(runner, areas):
    r = run(runner, "-s", "0.01", "gpu", env=gpu_env(), check=False, timeout=90)
    if r.returncode and error(r.stdout) in ("No GPU driver", "No OpenGL ES 3", "No OpenGL ES 3.1"):
        pytest.skip("no software renderer on the host")
    assert r.returncode == 0, r.stdout + r.stderr
    assert [key for key, _v in lines(r.stdout, "result")] == areas["gpu"]
    assert all(v > 0 for v in results(r.stdout).values())
    assert dict(lines(r.stdout, "info"))["gpu-name"]


def test_gpu_without_a_driver(runner, tmp_path):
    env = dict(gpu_env(), __EGL_VENDOR_LIBRARY_FILENAMES=str(tmp_path / "none.json"))
    r = run(runner, "gpu", env=env, check=False)
    assert r.returncode == 1 and error(r.stdout) == "No GPU driver"


@pytest.mark.parametrize("args", [[], ["sound"], ["storage"], ["-x", "cpu"]])
def test_usage(runner, args):
    r = run(runner, *args, check=False)
    assert r.returncode == 2 and r.stdout == ""


# --- the programs of the CPU part ------------------------------------------------------------------

CPU_HARNESS = r"""
static const char *frequency_files;
#define CPUFREQ_FORMAT frequency_files
#include "SOURCE"

int
main (int argc, char **argv)
{
	static Work w;

	if (strcmp (argv[1], "cpus") == 0) {
		int cpus[MAX_CPUS], fast, n;

		frequency_files = argv[2];
		n = cpus_by_speed (cpus, &fast);
		printf ("%d:", fast);
		for (int i = 0; i < n; i++)
			printf (" %d", cpus[i]);
		return 0;
	}
	work_fill (&w);
	if (strcmp (argv[1], "pack") == 0) {
		/* Text like the benchmark's own, and what argv[2] holds */
		FILE *f = fopen (argv[2], "rb");
		size_t size = fread (w.text, 1, TEXT_SIZE, f), packed;

		fclose (f);
		packed = lz_pack (w.text, size, w.packed, w.table);
		if (packed > sizeof w.packed || lz_unpack (w.packed, packed, w.unpacked) != size
		    || memcmp (w.text, w.unpacked, size) != 0)
			return 1;
		printf ("%zu", packed);
	} else if (strcmp (argv[1], "text") == 0) {
		fwrite (w.text, 1, TEXT_SIZE, stdout);
	} else if (strcmp (argv[1], "sort") == 0) {
		for (int order = 0; order < 4; order++) {
			for (int i = 0; i < SORT_COUNT; i++)
				w.sorted[i] = order == 0 ? w.numbers[i] : order == 1 ? (uint32_t) i
					      : order == 2 ? (uint32_t) (SORT_COUNT - i) : 7u + i % 3;
			quicksort (w.sorted, SORT_COUNT);
			for (int i = 1; i < SORT_COUNT; i++)
				if (w.sorted[i - 1] > w.sorted[i])
					return 1;
		}
		if (round_sort (&w) <= 0)
			return 1;
	} else if (strcmp (argv[1], "hash") == 0) {
		uint32_t h[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
				  0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };
		uint8_t block[128] = "The quick brown fox";

		/* With SHA-256's own padding the blocks give its digest */
		memset (block + 19, 'x', 81);
		block[100] = 0x80;
		block[126] = 800 >> 8;
		block[127] = 800 & 0xff;
		sha256_blocks (h, block, 2);
		for (int i = 0; i < 8; i++)
			printf ("%08x", h[i]);
	} else if (strcmp (argv[1], "matrix") == 0) {
		matrix_multiply (w.a, w.b, w.c);
		for (int i = 0; i < MATRIX_N; i += 13)
			for (int j = 0; j < MATRIX_N; j += 7) {
				double sum = 0;

				for (int k = 0; k < MATRIX_N; k++)
					sum += (double) w.a[i * MATRIX_N + k] * w.b[k * MATRIX_N + j];
				if (fabs (sum - w.c[i * MATRIX_N + j]) > 1e-3 * fabs (sum))
					return 1;
			}
	} else {
		double p[3] = { 0 };

		for (int i = 0; i < 20; i++)
			nbody_step (&w);
		/* What one body gains the other loses: the total momentum stays zero */
		for (int i = 0; i < BODIES; i++)
			for (int k = 0; k < 3; k++)
				p[k] += w.vel[i][k] * w.mass[i];
		return fabs (p[0]) + fabs (p[1]) + fabs (p[2]) < 1e-9 && w.vel[0][0] != 0 ? 0 : 1;
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def cpu(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench-cpu")
    return build_harness(out, "cpu", CPU_HARNESS.replace("SOURCE", str(DIR / "bench-cpu.c")),
                         flags=[f"-I{DIR}", "-lm", "-lpthread"], pkgs=(), fakes=False)


def test_cpus_fastest_first(cpu, tmp_path):
    allowed = sorted(os.sched_getaffinity(0))
    assert len(allowed) >= 2 or pytest.skip("one CPU only")
    fast = allowed[1::2]
    for c in allowed:
        (tmp_path / f"cpu{c}").write_text("2500000\n" if c in fast else "2000000\n")
    count, _sep, order = run(cpu, "cpus", tmp_path / "cpu%d").stdout.partition(":")
    order = [int(c) for c in order.split()]
    assert int(count) == len(fast)
    assert order == sorted(fast, reverse=True) + sorted(set(allowed) - set(fast), reverse=True)


def test_cpus_without_frequencies(cpu, tmp_path):
    (tmp_path / "cpu0").write_text("broken")
    count, _sep, order = run(cpu, "cpus", tmp_path / "cpu%d").stdout.partition(":")
    assert int(count) == len(order.split()) == len(os.sched_getaffinity(0))


@pytest.mark.parametrize("data", [b"", b"abc", b"abcd" * 5000, bytes(200000), os.urandom(100000),
                                  b"x" * 126 + os.urandom(130), os.urandom(127)],
                         ids=["empty", "short", "pattern", "zeros", "noise", "mixed", "full literal run"])
def test_coder_gives_its_input_back(cpu, tmp_path, data):
    (tmp_path / "data").write_bytes(data)
    run(cpu, "pack", tmp_path / "data")


def test_coder_packs_text(cpu, tmp_path):
    text = subprocess.run([cpu, "text"], capture_output=True, check=True).stdout
    assert len(text) == 256 * 1024 and 0 not in text
    (tmp_path / "data").write_bytes(text)
    # It really packs, and there is something left to pack
    assert 0.2 < int(run(cpu, "pack", tmp_path / "data").stdout) / len(text) < 0.9


def test_sort_matrix_and_bodies(cpu):
    for what in ("sort", "matrix", "bodies"):
        run(cpu, what)


def test_hash_is_sha256(cpu):
    message = b"The quick brown fox" + b"x" * 81
    assert run(cpu, "hash").stdout == hashlib.sha256(message).hexdigest()


# --- the NPU ---------------------------------------------------------------------------------------

FAKE_TFLITE = r"""
#include "plinius-tflite.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* The model file says what happens: "ok", "cpu" (nothing on the NPU), "invoke" (a run fails) or
 * "late" (a run fails after some) */
struct PlTfl { char kind[16]; int npu, floats, runs; float f[8]; unsigned char b[8]; };

void pltfl_options_init (PlTflOptions *o) { memset (o, 0, sizeof *o); }
PlTfl *pltfl_open (const char *path, const PlTflOptions *o, char **error)
{
	PlTfl *m = calloc (1, sizeof *m);
	FILE *f = fopen (path, "r");

	fprintf (stderr, "open %s %s threads %d fp16 %d\n", strrchr (path, '/') + 1,
		 o->accelerator ? o->accelerator : "cpu", o->threads, o->allow_fp16);
	if (!f) {
		*error = strdup ("no such model");
		return NULL;
	}
	if (fscanf (f, "%15s", m->kind) != 1)
		m->kind[0] = 0;
	fclose (f);
	if (!strcmp (m->kind, "silent"))
		return NULL;
	m->npu = o->accelerator && strcmp (m->kind, "cpu") ? 60 : 0;
	m->floats = strstr (path, "float32") != NULL;
	return m;
}
void pltfl_close (PlTfl *m) { free (m); }
int pltfl_npu_nodes (PlTfl *m) { return m->npu; }
int pltfl_input_count (PlTfl *m) { (void) m; return 1; }
void *pltfl_input (PlTfl *m, int i, PlTflTensorInfo *info)
{
	(void) i;
	info->type = m->floats ? PLTFL_FLOAT32 : PLTFL_UINT8;
	info->bytes = m->floats ? sizeof m->f : sizeof m->b;
	return m->floats ? (void *) m->f : (void *) m->b;
}
int pltfl_invoke (PlTfl *m)
{
	for (int i = 0; i < 8 && m->floats; i++)
		if (m->f[i] < 0 || m->f[i] > 1)
			abort ();
	usleep (1000);
	return !strcmp (m->kind, "invoke") || (!strcmp (m->kind, "late") && ++m->runs > 12);
}
void pltfl_exit (int status) { exit (status); }
"""


@pytest.fixture(scope="module")
def npu(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench-npu")
    inc = out / "include"
    inc.mkdir()
    (inc / "plinius-tflite.h").symlink_to(PKG / "pocketarch-tflite" / "plinius-tflite.h")
    (out / "fake.c").write_text(FAKE_TFLITE)
    return compile_c(out / "npu", [DIR / "pocketarch-benchmark-npu.c", out / "fake.c"], flags=[f"-I{inc}"])


def models(path, int8="ok", float32="ok"):
    (path / "efficientnet_lite0_int8.tflite").write_text(int8)
    (path / "efficientnet_lite0_float32.tflite").write_text(float32)
    return path


def test_npu(npu, areas, tmp_path):
    r = run(npu, "-s", "0.02", models(tmp_path))
    assert [key for key, _v in lines(r.stdout, "result")] == areas["npu"]
    # At least a millisecond per picture
    assert all(0 < v <= 1000 for v in results(r.stdout).values())
    assert r.stderr.splitlines() == ["open efficientnet_lite0_int8.tflite npu threads 4 fp16 1",
                                     "open efficientnet_lite0_float32.tflite npu threads 4 fp16 1",
                                     "open efficientnet_lite0_int8.tflite cpu threads 4 fp16 1"]


@pytest.mark.parametrize("int8, float32, message, done", [
    ("cpu", "ok", "The NPU cannot be used", 0), ("ok", "invoke", "The model does not run", 1),
    ("late", "ok", "The model does not run", 0)])
def test_npu_failures(npu, tmp_path, int8, float32, message, done):
    r = run(npu, "-s", "0.04", models(tmp_path, int8, float32), check=False)
    assert r.returncode == 1 and error(r.stdout) == message and len(results(r.stdout)) == done


def test_npu_without_float16(npu, tmp_path):
    """An NPU that takes the 8-bit model but not the float one (the Edge 50 Ultra's HTP): reported, no
    failure, and the processor still measured for comparison."""
    r = run(npu, "-s", "0.02", models(tmp_path, "ok", "cpu"))
    assert [key for key, _v in lines(r.stdout, "result")] == ["npu-int8", "npu-cpu"]
    assert lines(r.stdout, "info") == [["unsupported", "npu-float16"]]


def test_npu_without_models(npu, tmp_path):
    r = run(npu, tmp_path, check=False)
    assert r.returncode == 1 and error(r.stdout) == "no such model"
    r = run(npu, models(tmp_path, "silent"), check=False)
    assert r.returncode == 1 and error(r.stdout).endswith("int8.tflite")
    assert run(npu, "-x", check=False).returncode == 2


def test_npu_service():
    """Root only in its sandbox, one measurement at a time, only for the phone's user."""
    service = (DIR / "pocketarch-benchmark-npu@.service").read_text().splitlines()
    for line in ("CapabilityBoundingSet=", "NoNewPrivileges=yes", "StandardInput=null", "StandardOutput=socket",
                 "DevicePolicy=closed", "PrivateNetwork=yes", "ProtectSystem=strict"):
        assert line in service
    # The NPU of either chip: MediaTek's APU, Qualcomm's FastRPC to the DSP
    for line in ("DeviceAllow=/dev/apusys rw", "DeviceAllow=/dev/adsprpc-smd rw", "DeviceAllow=/dev/adsprpc-smd-secure r"):
        assert line in service
    socket = (DIR / "pocketarch-benchmark-npu.socket").read_text().splitlines()
    for line in ("Accept=yes", "MaxConnections=1", "SocketMode=0660", "SocketGroup=video"):
        assert line in socket
    app = (DIR / "pocketarch-benchmark.py").read_text()
    assert 'NPU_SOCKET = "/run/pocketarch-benchmark-npu.sock"' in app
    assert "ListenStream=/run/pocketarch-benchmark-npu.sock" in socket
