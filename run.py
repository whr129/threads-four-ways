#!/usr/bin/env python3
"""Build every benchmark, run them in shuffled order and save the raw timings.

    python3 run.py --label my-machine --threads 1,2,4,8,12

Results go to results/<label>/raw.csv, with versions in results/<label>/env.json.
Every answer is checked, and a wrong one stops the run.
"""

import argparse
import csv
import json
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import memory

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / "build"


def output(*cmd, cwd=ROOT, env=None):
    env = os.environ | (env or {})
    done = subprocess.run(cmd, cwd=cwd, env=env, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def has_openmp(compiler):
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "t.cpp"
        src.write_text("#include <omp.h>\nint main() { return omp_get_max_threads() < 1; }\n")
        cmd = [compiler, "-fopenmp", str(src), "-o", f"{tmp}/t"]
        return subprocess.run(cmd, capture_output=True).returncode == 0


def build():
    BUILD.mkdir(exist_ok=True)
    flags = ["-std=c++20", "-O3", "-pthread", "cpp/bench.cpp", "-o"]
    output("clang++", *flags, "build/bench-cpp")
    output("go", "build", "-o", "../build/bench-go", ".", cwd=ROOT / "go")
    if platform.machine() == "arm64":  # without the run-time check for newer atomics
        cmd = ["go", "build", "-o", "../build/bench-go-v8.1", "."]
        output(*cmd, cwd=ROOT / "go", env={"GOARM64": "v8.1"})
    output("cargo", "build", "--release", "--locked", cwd=ROOT / "rust")
    commands = {
        "cpp": ["build/bench-cpp"],
        "go": ["build/bench-go"],
        "rust": ["rust/target/release/bench"],
        "python": [output("uv", "python", "find", "3.15"), "python/bench.py"],
        "python-ft": [output("uv", "python", "find", "3.15t"), "python/bench.py"],
    }
    if platform.machine() == "arm64":
        commands["go-v8.1"] = ["build/bench-go-v8.1"]
    env = {
        "system": f"{platform.system()} {platform.release()} {platform.machine()}",
        "cores": os.cpu_count(),
        "cpp": output("clang++", "--version").splitlines()[0],
        "go": output("go", "version", cwd=ROOT / "go"),
        "rust": output("rustc", "--version"),
    }
    for lang in ("python", "python-ft"):
        code = "import sys; print(sys.version.split()[0], 'GIL on' if sys._is_gil_enabled() else 'GIL off')"
        env[lang] = output(commands[lang][0], "-c", code)
    assert env["python"].endswith("GIL on") and env["python-ft"].endswith("GIL off"), env
    for compiler in ("clang++", "g++"):
        if shutil.which(compiler) and has_openmp(compiler):
            output(compiler, "-fopenmp", *flags, "build/bench-openmp")
            commands["openmp"] = ["build/bench-openmp"]
            env["openmp"] = output(compiler, "--version").splitlines()[0]
            break
    return commands, env


def plan(threads, commands):
    """Yield (language, benchmark, variant, threads)."""
    top = max(threads)
    collatz = {
        "cpp": ["split", "index", "async", "pool"],
        "go": ["split", "index", "goroutine", "channel"],
        "rust": ["split", "index", "channel", "rayon"],
        "python": ["thread", "threadpool", "interpreters", "processes"],
    }
    tasks = {
        "cpp": ["thread", "async", "pool"],
        "go": ["goroutine", "channel"],
        "rust": ["thread", "rayon", "tokio"],
        "python": ["thread", "threadpool", "interpreters", "processes"],
    }
    collatz["python-ft"], tasks["python-ft"] = collatz["python"], tasks["python"]
    for lang in collatz:
        for t in threads:
            for v in collatz[lang]:
                yield lang, "collatz", v, t
            for v in ("mutex", "packed", "padded") + (() if "python" in lang else ("atomic",)):
                yield lang, "counter", v, t
            if lang == "cpp":
                yield lang, "counter", "atomic-seqcst", t
            for v in ("small", "large"):
                yield lang, "sum", v, t
        for t in {min(4, top), min(8, top)}:
            for v in tasks[lang]:
                yield lang, "tasks", v, t
            if "python" in lang:
                for v in ("threadpool", "interpreters", "processes"):
                    yield lang, "startup", v, t
        for v in ("1", "64", "1024"):
            yield lang, "queue", v, 2
    for t in {2, min(4, top), min(8, top)}:
        for lang in ("cpp", "go", "rust"):
            yield lang, "handoff", "mutex", t
        for v in ("8", "16", "32", "64", "128", "256"):
            yield "cpp", "spacing", v, t
    for lang in ("cpp", "rust"):
        for v in ("mp-relaxed", "mp-acqrel", "sb-acqrel", "sb-seqcst"):
            yield lang, "order", v, 2
    if "go-v8.1" in commands:
        for t in threads:
            for v in ("atomic", "padded"):
                yield "go-v8.1", "counter", v, t
    if "openmp" in commands:
        for t in threads:
            yield "openmp", "collatz", "openmp", t
        for t in {min(4, top), min(8, top)}:
            yield "openmp", "tasks", "openmp", t


# Idle workers to hold for the memory test. Zero gives the cost of the program itself.
HELD = [
    ("cpp", "thread", 1000),
    ("go", "goroutine", 100_000),
    ("rust", "thread", 1000),
    ("rust", "tokio", 100_000),
    *((lang, "thread", 1000) for lang in ("python", "python-ft")),
    *((lang, "interpreters", 8) for lang in ("python", "python-ft")),
    *((lang, "processes", 8) for lang in ("python", "python-ft")),
]


def run_once(cmd):
    """Run a program and return its output lines and peak memory in bytes."""
    lines, peak = [], 0
    with tempfile.TemporaryFile("w+") as errors:
        with subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=errors, text=True) as p:
            for line in p.stdout:
                peak = max(peak, memory.peak(p.pid))
                lines.append(line.strip())
        if p.returncode:
            errors.seek(0)
            sys.exit(f"Failed: {' '.join(cmd)}\n{errors.read()}")
    return lines, peak


answers = {}


def verify(lang, bench, variant, ops, check):
    if bench in ("counter", "spacing", "tasks", "startup"):
        ok = ops == check
    elif bench == "queue":
        ok = check == ops * (ops - 1) // 2
    elif bench in ("collatz", "sum"):
        # Python uses smaller inputs, so it is compared with itself.
        # Small sums are split by whole passes, so their operation count can vary.
        size = "python" if "python" in lang else "compiled"
        key = (size, bench, variant if bench == "sum" else "")
        answer = check if key[2] == "small" else (ops, check)
        ok = answers.setdefault(key, answer) == answer
    else:
        ok = True
    if not ok:
        sys.exit(f"Wrong answer: {lang} {bench} {variant}: ops={ops} check={check}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--label", required=True)
    parser.add_argument("--threads", required=True, help="comma-separated, such as 1,2,4,8")
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--reps", type=int, default=3, help="timed repetitions per round")
    parser.add_argument("--only", default="", help="comma-separated benchmark names")
    args = parser.parse_args()
    threads = [int(t) for t in args.threads.split(",")]

    commands, env = build()
    env |= {"threads": threads, "rounds": args.rounds, "reps": args.reps}
    only = set(args.only.split(",")) if args.only else None
    jobs = [j for j in plan(threads, commands) if not only or j[1] in only]
    out = ROOT / "results" / args.label
    out.mkdir(parents=True, exist_ok=True)
    (out / "env.json").write_text(json.dumps(env, indent=2) + "\n")
    print(json.dumps(env, indent=2), f"\n{len(jobs)} configurations x {args.rounds} rounds", flush=True)

    began = time.time()
    if not only or "memory" in only:
        with open(out / "memory.csv", "w", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(["round", "lang", "variant", "count", "bytes", "processes"])
            for round_ in range(args.rounds):
                for lang, variant, most in HELD:
                    for count in (0, most):
                        cmd = [*commands[lang], "memory", variant, str(count), "0"]
                        writer.writerow([round_, lang, variant, count, *memory.measure(cmd, ROOT)])
        print(f"memory done after {time.time() - began:.0f} s", flush=True)
    with open(out / "raw.csv", "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["round", "lang", "bench", "variant", "threads", "seconds", "ops", "check", "peak_bytes"])
        for round_ in range(args.rounds):
            random.Random(round_).shuffle(jobs)
            for lang, bench, variant, t in jobs:
                cmd = [*commands[lang], bench, variant, str(t), str(args.reps)]
                lines, peak = run_once(cmd)
                for line in lines:
                    seconds, ops, check = line.split(",")
                    verify(lang, bench, variant, int(ops), int(check))
                    writer.writerow([round_, lang, bench, variant, t, seconds, ops, check, peak])
            f.flush()
            print(f"round {round_ + 1}/{args.rounds} done after {time.time() - began:.0f} s", flush=True)


if __name__ == "__main__":
    main()
