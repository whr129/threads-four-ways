# threads-four-ways

Multithreading benchmarks in C++, Go, Rust and Python.

Every language runs the same core experiments. Python runs in both its normal build (with the global interpreter lock) and its free-threaded build.

| Benchmark | What it measures |
| --- | --- |
| `collatz` | CPU-heavy work, once per threading method |
| `counter` | Contention (`mutex`, `atomic`) and false sharing (`packed`, `padded`) |
| `spacing` | C++ only: counters placed 8 to 256 bytes apart, to show the cache line size |
| `handoff` | How often a contended lock passes to a different thread |
| `tasks` | Cost of handing over a tiny task |
| `startup` | Python only: time to start a pool |
| `queue` | One producer and one consumer with a buffer of 1, 64 or 1,024 |
| `sum` | Memory bandwidth with data that fits in cache (`small`) and does not (`large`) |
| `memory` | Memory of an idle program, and of each idle thread, goroutine, interpreter or process |
| `order` | C++ and Rust only: results that a stricter memory ordering forbids |

## Main results

On an Apple M2 Pro (8 fast and 4 slow cores), for CPU-heavy work:

| Language and method | Nanoseconds per step, 1 thread | 12 threads | Speedup |
| --- | --- | --- | --- |
| C++, threads | 0.95 | 0.095 | 10.0x |
| Rust, threads | 0.95 | 0.095 | 9.9x |
| Go, goroutines | 1.13 | 0.112 | 10.0x |
| Python normal, interpreters | 42.7 | 4.7 | 9.1x |
| Python free-threaded, threads | 43.8 | 7.7 | 5.7x |
| Python normal, threads | 41.5 | 42.2 | none |

- **Tiny tasks:** a goroutine costs about 0.24 µs, against 7 to 10 µs for a new C++ or Rust thread.
- **Shared counters:** more threads make them slower. Counters on separate cache lines were about 73 times faster than counters side by side (C++, 8 threads).
- **Locks:** with 8 threads, Go's lock cost 145 ns and the C++ and Rust locks cost 14 ns. Go's lock changed hands on 63% of uses, and the others on 1% or less.
- **Memory per idle worker:** 0.14 KB for a Tokio task, 2.8 KB for a goroutine, 17 to 18 KB for a C++ or Rust thread, and 14 MB for a normal Python interpreter.

CPU-heavy results repeat closely. Contended counters vary more between samples, so check the percentiles in `summary.csv` before comparing close results. The Linux machine has 4 shared virtual cores, so its timings are rough.

## Run it

You need `clang++`, Go, Rust and [`uv`](https://docs.astral.sh/uv/). OpenMP runs only if a compiler supports it.

```sh
uv python install 3.15 3.15t
python3 run.py --label my-machine --threads 1,2,4,8
python3 summarize.py my-machine
sh races/check.sh   # how each language treats a data race
sh asm/show.sh      # machine code for one atomic increment
```

Set `--threads` to suit your machine, and close other apps first. Each round runs all configurations in a new shuffled order, and each program does one untimed warm-up.

## Read the results

`results/<label>/` holds `env.json` (versions), `raw.csv` (every timing) and `summary.csv` (median with the 25th and 75th percentiles).

- Python uses smaller inputs, so compare time per operation and not total time.
- Python has no atomic counter. Its `packed` variant updates one list from all threads, and `padded` uses a local variable.
- Go's atomics are always sequentially consistent. The C++ and Rust counters use relaxed ordering.
- `atomic-seqcst` is a C++ counter with Go's ordering. On ARM, `go-v8.1` is Go built without its run-time check for newer atomic instructions.
- `memory.csv` counts a program and its child processes. `memory-each` in the summary is the extra memory per idle worker. macOS and Linux count memory differently, so compare languages on one machine.
- `peak-collatz` and `peak-tasks` are the most memory a program held during that benchmark. Process pools are left out, because their child processes are not counted.
- `tasks` and `collatz` start their pools before timing. `startup` measures that cost.
