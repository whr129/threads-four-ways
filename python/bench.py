"""Usage: bench.py BENCH VARIANT THREADS REPS

Prints one line per timed repetition: seconds,operations,check
Inputs are smaller than in the other languages, so compare time per operation.
"""

import queue
import sys
import threading
import time
from array import array
from concurrent.futures import (
    InterpreterPoolExecutor,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
)

POOLS = {
    "threadpool": ThreadPoolExecutor,
    "interpreters": InterpreterPoolExecutor,
    "processes": ProcessPoolExecutor,
}


def on_threads(n, body):
    results = [None] * n

    def run(i):
        results[i] = body(i)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


# ---- 1. collatz: CPU-bound work ----

LIMIT, CHUNK = 60_000, 500


def merge(a, b):
    steps = a[0] + b[0]
    if b[1] > a[1] or (b[1] == a[1] and b[2] < a[2]):
        return steps, b[1], b[2]
    return steps, a[1], a[2]


def collatz(bounds):
    lo, hi = bounds
    total = longest = start = 0
    for s in range(max(lo, 1), hi):
        n, steps = s, 0
        while n != 1:
            n = 3 * n + 1 if n & 1 else n >> 1
            steps += 1
        total += steps
        if steps > longest:
            longest, start = steps, s
    return total, longest, start


def bench_collatz(variant, threads, pool):
    chunks = [(i, i + CHUNK) for i in range(0, LIMIT, CHUNK)]
    if variant == "thread":
        remaining = iter(chunks)
        lock = threading.Lock()

        def worker(_):
            local = (0, 0, 0)
            while True:
                with lock:
                    chunk = next(remaining, None)
                if chunk is None:
                    return local
                local = merge(local, collatz(chunk))

        parts = on_threads(threads, worker)
    else:
        parts = pool.map(collatz, chunks)
    total = (0, 0, 0)
    for p in parts:
        total = merge(total, p)
    return total[0], total[2]


# ---- 2 and 3. counter: contention and false sharing ----


def bench_counter(variant, threads, _):
    each = (3_000_000 if variant == "padded" else 600_000) // threads
    if variant == "mutex":
        lock = threading.Lock()
        total = 0

        def body(_):
            nonlocal total
            for _ in range(each):
                with lock:
                    total += 1

        on_threads(threads, body)
        return each * threads, total
    if variant == "packed":  # one slot per thread in a shared list
        slots = [0] * threads

        def body(i):
            for _ in range(each):
                slots[i] += 1

        on_threads(threads, body)
        return each * threads, sum(slots)

    def body(_):  # padded: a plain local variable
        n = 0
        for _ in range(each):
            n += 1
        return n

    return each * threads, sum(on_threads(threads, body))


# ---- 4. tasks: cost of handing over a tiny task ----


def tiny(_):
    return 1


def bench_tasks(variant, threads, pool):
    batch, count = 100, 3_000
    done = 0
    for _ in range(count // batch):
        if variant == "thread":
            done += sum(on_threads(batch, tiny))
        else:
            done += sum(pool.map(tiny, range(batch)))
    return count, done


# Time to create a pool and get one answer from each worker.
def bench_startup(variant, threads, _):
    with POOLS[variant](threads) as pool:
        return threads, sum(pool.map(tiny, range(threads)))


# ---- 5. queue: one producer, one consumer, bounded buffer ----


def bench_queue(variant, threads, _):
    items = 10_000 if variant == "1" else 50_000
    q = queue.Queue(int(variant))

    def body(i):
        if i == 0:
            for v in range(items):
                q.put(v)
            return 0
        total = 0
        for _ in range(items):
            total += q.get()
        return total

    return items, sum(on_threads(2, body))


# ---- 6. sum: memory bandwidth. Operations are bytes read. ----

SMALL, LARGE = 16 * 1024, 8 * 1024 * 1024  # 128 KiB, 64 MiB
data = None


def sum_range(values, lo, hi):
    total = 0
    for i in range(lo, hi):
        total += values[i]
    return total


def bench_sum(variant, threads, _):
    if variant == "large":
        parts = on_threads(
            threads,
            lambda i: sum_range(data, LARGE * i // threads, LARGE * (i + 1) // threads),
        )
        return LARGE * 8, sum(parts)
    passes = 480 // threads

    def body(_):
        own = data[:SMALL]
        return sum(sum_range(own, 0, SMALL) for _ in range(passes))

    total = sum(on_threads(threads, body))
    return passes * threads * SMALL * 8, total // (passes * threads)


# ---- 8. memory: hold COUNT idle workers until stdin closes, so the runner can measure ----


def pause(_):
    time.sleep(1)


def hold(variant, count):
    if variant == "thread":
        started, finish = threading.Barrier(count + 1), threading.Event()

        def idle():
            started.wait()
            finish.wait()

        for _ in range(count):
            threading.Thread(target=idle).start()
        started.wait()
        print("ready", flush=True)
        sys.stdin.read()
        finish.set()
        return
    pool = POOLS[variant](count) if count else None
    if pool:
        list(pool.map(pause, range(count)))  # long enough to start every worker
        workers = pool._processes if variant == "processes" else pool._threads
        assert len(workers) == count
    print("ready", flush=True)
    sys.stdin.read()
    if pool:
        pool.shutdown()


def main():
    global data
    bench, variant, threads, reps = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    if bench == "memory":
        return hold(variant, threads)
    run = globals()[f"bench_{bench}"]
    if bench == "sum":
        size = LARGE if variant == "large" else SMALL
        data = array("Q", (i & 1023 for i in range(size)))
    pool = None
    if variant in POOLS and bench != "startup":
        pool = POOLS[variant](threads)
        list(pool.map(tiny, range(threads * 4)))
    for rep in range(reps + 1):  # repetition 0 is the warm-up
        start = time.perf_counter()
        ops, check = run(variant, threads, pool)
        seconds = time.perf_counter() - start
        if rep > 0:
            print(f"{seconds:.9f},{ops},{check}", flush=True)
    if pool:
        pool.shutdown()


if __name__ == "__main__":
    main()
