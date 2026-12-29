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
