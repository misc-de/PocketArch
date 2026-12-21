# pocketarch-benchmark-llm: the language model part of the benchmark. llama-bench is a stand-in
# that prints jsonl as llama.cpp's does and notes how it was called; the models are small files of
# the sizes the program expects. Which models are measured and with which settings (those of the
# assistant), what comes out, and what happens without a model, without llama.cpp, without memory
# and when llama-bench fails.

import importlib.util
import json
import os
import subprocess
import sys

import pytest

from dhw_harness import PKG

SCRIPT = PKG / "pocketarch-benchmark" / "pocketarch-benchmark-llm.py"
KEYS = ["llm-e2b-prompt", "llm-e2b-answer", "llm-e4b-prompt", "llm-e4b-answer"]


@pytest.fixture
def mod(monkeypatch):
    spec = importlib.util.spec_from_file_location("benchmark_llm_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Small files stand for the models
    monkeypatch.setattr(module, "MODELS", (("e2b", "gemma-4-E2B_q4_0-it.gguf", 30),
                                           ("e4b", "gemma-4-E4B_q4_0-it.gguf", 50)))
    monkeypatch.setattr(module, "available", lambda: 16 << 30)
    return module


def jsonl(prompt, gen, speed):
    return json.dumps({"model_filename": "x", "n_prompt": prompt, "n_gen": gen, "avg_ts": speed, "stddev_ts": 0.1})


BENCH = """#!/bin/sh
echo "$@" >> {calls}
case "$2" in
*E2B*) printf '%s\\n' 'build: b13023' '{e2b_prompt}' '{e2b_answer}' ;;
*E4B*) {e4b} ;;
esac
"""


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A models folder, a stand-in llama-bench in PATH; returns (folder, calls file, make bench)."""
    models, tools = tmp_path / "models", tmp_path / "bin"
    models.mkdir()
    tools.mkdir()
    calls = tmp_path / "calls"

    def bench(e4b=None):
        e4b = e4b or "printf '%s\\n' '{}' '{}'".format(jsonl(256, 0, 61.5), jsonl(0, 64, 5.25))
        (tools / "llama-bench").write_text(BENCH.format(calls=calls, e2b_prompt=jsonl(256, 0, 236.98),
                                                        e2b_answer=jsonl(0, 64, 19.91), e4b=e4b))
        (tools / "llama-bench").chmod(0o755)

    # Only the stand-in: the host may have llama.cpp itself
    monkeypatch.setenv("PATH", str(tools))
    return models, calls, bench


def model(folder, name, size):
    (folder / name).write_bytes(b"\0" * size)


def output(capsys):
    return capsys.readouterr().out.splitlines()


def test_both_models_measured_as_the_assistant_runs_them(mod, setup, capsys):
    models, calls, bench = setup
    bench()
    model(models, "gemma-4-E2B_q4_0-it.gguf", 30)
    model(models, "gemma-4-E4B_q4_0-it.gguf", 50)
    assert mod.main([str(models)]) == 0
    assert output(capsys) == ["result llm-e2b-prompt 236.98", "result llm-e2b-answer 19.91",
                              "result llm-e4b-prompt 61.5", "result llm-e4b-answer 5.25"]
    called = calls.read_text().splitlines()
    assert called == [f"-m {models}/gemma-4-E2B_q4_0-it.gguf -t 4 -p 256 -n 64 -r 2 --load-mode mmap --repack 1 -o jsonl",
                      f"-m {models}/gemma-4-E4B_q4_0-it.gguf -t 4 -p 256 -n 64 -r 2 --load-mode mmap --repack 1 -o jsonl"]


def test_a_model_not_loaded_is_not_installed(mod, setup, capsys):
    models, calls, bench = setup
    bench()
    model(models, "gemma-4-E2B_q4_0-it.gguf", 30)
    # Still loading: the file is not whole yet
    model(models, "gemma-4-E4B_q4_0-it.gguf", 20)
    assert mod.main([str(models)]) == 0
    assert output(capsys) == ["info unsupported llm-e4b-prompt", "info unsupported llm-e4b-answer",
                              "result llm-e2b-prompt 236.98", "result llm-e2b-answer 19.91"]
    assert len(calls.read_text().splitlines()) == 1


def test_no_model(mod, setup, capsys):
    models, calls, bench = setup
    bench()
    assert mod.main([str(models / "none")]) == 0
    assert output(capsys) == [f"info unsupported {key}" for key in KEYS]
    assert not calls.exists()


def test_without_llama_cpp(mod, setup, capsys):
    models, calls, _bench = setup
    model(models, "gemma-4-E2B_q4_0-it.gguf", 30)
    assert mod.main([str(models)]) == 0
    assert output(capsys) == [f"info unsupported {key}" for key in KEYS]


def test_not_enough_memory(mod, setup, capsys, monkeypatch):
    models, calls, bench = setup
    bench()
    model(models, "gemma-4-E2B_q4_0-it.gguf", 30)
    model(models, "gemma-4-E4B_q4_0-it.gguf", 50)
    # Room for the small model, not for the large one
    monkeypatch.setattr(mod, "available", lambda: 40 + mod.SPARE)
    assert mod.main([str(models)]) == 1
    assert output(capsys) == ["result llm-e2b-prompt 236.98", "result llm-e2b-answer 19.91", "error Not enough memory"]
    assert len(calls.read_text().splitlines()) == 1
    # Memory that cannot be read does not stop it
    monkeypatch.setattr(mod, "available", lambda: None)
    assert mod.main([str(models)]) == 0


@pytest.mark.parametrize("e4b", ["exit 1", "echo '{\"avg_ts\": 3}'; echo nonsense",
                                 "printf '%s\\n' '" + jsonl(256, 0, 61.5) + "'"])
def test_llama_bench_fails(mod, setup, capsys, e4b):
    """A crash, lines without the values, only one of the two: the other model's values stay."""
    models, _calls, bench = setup
    bench(e4b)
    model(models, "gemma-4-E2B_q4_0-it.gguf", 30)
    model(models, "gemma-4-E4B_q4_0-it.gguf", 50)
    assert mod.main([str(models)]) == 1
    lines = output(capsys)
    assert lines[:2] == ["result llm-e2b-prompt 236.98", "result llm-e2b-answer 19.91"]
    assert lines[-1] == "error The language model failed"


def test_llama_bench_that_cannot_start(mod, setup, capsys, tmp_path):
    models, _calls, _bench = setup
    tool = tmp_path / "bin" / "llama-bench"
    tool.write_text("#!/nonexistent/interpreter\n")
    tool.chmod(0o755)
    model(models, "gemma-4-E2B_q4_0-it.gguf", 30)
    assert mod.main([str(models)]) == 1
    assert output(capsys)[-1] == "error The language model failed"


@pytest.mark.parametrize("line, parsed", [
    (jsonl(512, 0, 56.0), ("prompt", 56.0)),
    (jsonl(0, 128, 7.8), ("answer", 7.8)),
    # Prompt and answer in one test (-pg), no speed, nonsense
    (jsonl(512, 128, 9.0), None),
    (jsonl(512, 0, 0), None),
    (jsonl(512, 0, float("nan")), None),
    ('{"n_prompt": 512, "n_gen": 0}', None),
    ('{"n_prompt": "x", "n_gen": 0, "avg_ts": 3}', None),
    ("[1]", None),
    ("build: b13023", None),
])
def test_parse(mod, line, parsed):
    assert mod.parse(line) == parsed


def test_available(mod, tmp_path):
    spec = importlib.util.spec_from_file_location("benchmark_llm_plain", SCRIPT)
    plain = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plain)
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       15728640 kB\nMemAvailable:   11534336 kB\n")
    assert plain.available(str(meminfo)) == 11534336 * 1024
    meminfo.write_text("MemTotal:       15728640 kB\nMemAvailable:   lots\n")
    assert plain.available(str(meminfo)) is None
    meminfo.write_text("MemTotal:       15728640 kB\n")
    assert plain.available(str(meminfo)) is None
    assert plain.available(str(tmp_path / "none")) is None
    assert plain.available() > 0


def test_models_dir(mod, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert mod.models_dir() == f"{tmp_path}/data/plinius-ai/models"
    monkeypatch.delenv("XDG_DATA_HOME")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert mod.models_dir() == f"{tmp_path}/home/.local/share/plinius-ai/models"


def test_as_a_program(tmp_path):
    """As the app starts it: the models of the user, here none, and no llama.cpp."""
    env = {"PATH": str(tmp_path), "HOME": str(tmp_path), "LC_ALL": "C.UTF-8"}
    r = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stderr == ""
    assert r.stdout.splitlines() == [f"info unsupported {key}" for key in KEYS]
    assert os.access(SCRIPT, os.X_OK)
