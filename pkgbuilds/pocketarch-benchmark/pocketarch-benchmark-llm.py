#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""pocketarch-benchmark-llm: how fast the phone runs the language models of the assistant.

Gemma 4 E2B and E4B as GNOME Settings loads them (Assistant > Voice Assistant) into
~/.local/share/plinius-ai/models, measured by llama-bench of llama.cpp with the settings of the
assistant's plinius-ai-llm.service (4 threads, the file mapped, the weights repacked for the
processor): how fast a question is read (prompt tokens per second) and an answer written
(generated tokens per second). Prints the lines of bench-util.h. A model that is not there, or
without llama-bench, is "info unsupported" for both its values: the app shows it as not installed.

Usage: pocketarch-benchmark-llm [MODEL_DIRECTORY]
"""

import json
import os
import shutil
import subprocess
import sys

# key, file, size in bytes: as the catalog of the Voice Assistant page has them (cc-ai-panel.c). The
# size tells the file is whole; its SHA-256 was checked when it was loaded.
MODELS = (("e2b", "gemma-4-E2B_q4_0-it.gguf", 3349516256),
          ("e4b", "gemma-4-E4B_q4_0-it.gguf", 5154941280))
LLAMA_BENCH = "llama-bench"
THREADS = 4
# A question with its instructions as the assistant sends it, and a short spoken answer
PROMPT_TOKENS = 256
ANSWER_TOKENS = 64
REPETITIONS = 2
# Free memory a model needs besides its file: the repacked weights stay in the file's place, the
# context of 512 tokens and llama-bench itself take less than this
SPARE = 512 << 20


def out(*words):
    print(*words, flush=True)


def models_dir():
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(data, "plinius-ai", "models")


def available(meminfo="/proc/meminfo"):
    """MemAvailable in bytes, None when it cannot be read."""
    try:
        with open(meminfo, encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def present(path, size):
    try:
        return os.stat(path).st_size == size
    except OSError:
        return False


def command(bench, path):
    return [bench, "-m", path, "-t", str(THREADS), "-p", str(PROMPT_TOKENS), "-n", str(ANSWER_TOKENS),
            "-r", str(REPETITIONS), "--load-mode", "mmap", "--repack", "1", "-o", "jsonl"]


def parse(line):
    """(test, tokens per second) of one jsonl line of llama-bench, test "prompt" or "answer"."""
    try:
        row = json.loads(line)
        speed = float(row["avg_ts"])
        prompt, gen = int(row.get("n_prompt", 0)), int(row.get("n_gen", 0))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if speed <= 0 or speed != speed:
        return None
    if gen > 0 and prompt == 0:
        return "answer", speed
    if prompt > 0 and gen == 0:
        return "prompt", speed
    return None


def measure(bench, key, path):
    """Runs llama-bench on one model and prints its values as they come; True when both came."""
    try:
        process = subprocess.Popen(command(bench, path), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True)
    except OSError:
        return False
    seen = set()
    for line in process.stdout:
        parsed = parse(line)
        if parsed and parsed[0] not in seen:
            seen.add(parsed[0])
            out("result", f"llm-{key}-{parsed[0]}", f"{parsed[1]:.6g}")
    process.wait()
    return seen == {"prompt", "answer"}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    directory = argv[0] if argv else models_dir()
    bench = shutil.which(LLAMA_BENCH)
    found = [(key, os.path.join(directory, name), size) for key, name, size in MODELS
             if bench and present(os.path.join(directory, name), size)]
    for key, _name, _size in MODELS:
        if key not in [k for k, _p, _s in found]:
            out("info unsupported", f"llm-{key}-prompt")
            out("info unsupported", f"llm-{key}-answer")
    failed = False
    for key, path, size in found:
        free = available()
        if free is not None and free < size + SPARE:
            out("error Not enough memory")
            return 1
        if not measure(bench, key, path):
            failed = True
    if failed:
        out("error The language model failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
