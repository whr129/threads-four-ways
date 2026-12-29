// Usage: bench BENCH VARIANT THREADS REPS
// Prints one line per timed repetition: seconds,operations,check
use rayon::prelude::*;
use std::hint::black_box;
use std::process::exit;
use std::sync::atomic::{AtomicU64, Ordering, Ordering::*};
use std::sync::{Arc, Barrier, Mutex, mpsc};
use std::thread;
use std::time::Instant;

struct Outcome {
    ops: u64,   // work done, used to turn time into a rate
    check: u64, // must match across languages and variants
}

fn on_threads<T: Send>(n: usize, body: impl Fn(usize) -> T + Sync) -> Vec<T> {
    thread::scope(|s| {
        let body = &body;
        let handles: Vec<_> = (0..n).map(|i| s.spawn(move || body(i))).collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    })
}

// ---- 1. collatz: CPU-bound work ----

const LIMIT: u64 = 3_000_000;
const CHUNK: u64 = 5_000;
const CHUNKS: u64 = LIMIT / CHUNK;

#[derive(Clone, Copy, Default)]
struct Collatz {
    steps: u64,
    longest: u64,
    start: u64,
}

impl Collatz {
    fn merge(mut self, o: Collatz) -> Collatz {
        self.steps += o.steps;
        if o.longest > self.longest || (o.longest == self.longest && o.start < self.start) {
            self.longest = o.longest;
            self.start = o.start;
        }
        self
    }
}

fn collatz(lo: u64, hi: u64) -> Collatz {
    let mut r = Collatz::default();
    for start in lo.max(1)..hi {
        let (mut n, mut steps) = (start, 0);
        while n != 1 {
            n = if n & 1 == 1 { 3 * n + 1 } else { n >> 1 };
            steps += 1;
        }
        r = r.merge(Collatz { steps, longest: steps, start });
    }
    r
}

fn collatz_chunk(i: u64) -> Collatz {
    collatz(i * CHUNK, (i + 1) * CHUNK)
}

fn bench_collatz(variant: &str, threads: usize) -> Outcome {
    let t = threads as u64;
    let parts = match variant {
        "split" => on_threads(threads, |i| {
            collatz(LIMIT * i as u64 / t, LIMIT * (i as u64 + 1) / t)
        }),
        "index" => {
            let next = AtomicU64::new(0);
            on_threads(threads, |_| {
                let mut local = Collatz::default();
                loop {
                    let c = next.fetch_add(1, Relaxed);
                    if c >= CHUNKS {
                        return local;
                    }
                    local = local.merge(collatz_chunk(c));
                }
            })
        }
        "channel" => {
            let (tx, rx) = mpsc::sync_channel(64);
            let rx = Mutex::new(rx);
            thread::scope(|s| {
                s.spawn(move || (0..CHUNKS).for_each(|c| tx.send(c).unwrap()));
                on_threads(threads, |_| {
                    let mut local = Collatz::default();
                    loop {
                        let task = rx.lock().unwrap().recv();
                        match task {
                            Ok(c) => local = local.merge(collatz_chunk(c)),
                            Err(_) => return local,
                        }
                    }
                })
            })
        }
        "rayon" => vec![
            (0..CHUNKS)
                .into_par_iter()
                .map(collatz_chunk)
                .reduce(Collatz::default, Collatz::merge),
        ],
        _ => exit(2),
    };
    let total = parts.into_iter().fold(Collatz::default(), Collatz::merge);
    Outcome { ops: total.steps, check: total.start }
}

// ---- 2 and 3. counter: contention and false sharing ----

#[derive(Default)]
struct Packed(AtomicU64);

#[derive(Default)]
#[repr(align(128))]
struct Padded(AtomicU64);

fn count_slots<S: Default + Sync>(
    threads: usize,
    each: u64,
    counter: impl Fn(&S) -> &AtomicU64 + Sync,
) -> u64 {
    let slots: Vec<S> = (0..threads).map(|_| S::default()).collect();
    on_threads(threads, |i| {
        for _ in 0..each {
            counter(&slots[i]).fetch_add(1, Relaxed);
        }
    });
    slots.iter().map(|s| counter(s).load(Relaxed)).sum()
}

fn bench_counter(variant: &str, threads: usize) -> Outcome {
    let each = if variant == "mutex" { 1_200_000 } else { 12_000_000 } / threads as u64;
    let check = match variant {
        "mutex" => {
            let shared = Mutex::new(0);
            on_threads(threads, |_| {
                for _ in 0..each {
                    *shared.lock().unwrap() += 1;
                }
            });
            shared.into_inner().unwrap()
        }
        "atomic" => {
            let shared = AtomicU64::new(0);
            on_threads(threads, |_| {
                for _ in 0..each {
                    shared.fetch_add(1, Relaxed);
                }
            });
            shared.into_inner()
        }
        "packed" => count_slots::<Packed>(threads, each, |s| &s.0),
        "padded" => count_slots::<Padded>(threads, each, |s| &s.0),
        _ => exit(2),
    };
    Outcome { ops: each * threads as u64, check }
}

// Counts how often the lock passes to a different thread. The check is that count.
fn bench_handoff(variant: &str, threads: usize) -> Outcome {
    if variant != "mutex" {
        exit(2);
    }
    let each = 1_200_000 / threads as u64;
    let shared = Mutex::new((usize::MAX, 0u64)); // last thread, handoffs
    on_threads(threads, |i| {
        for _ in 0..each {
            let mut state = shared.lock().unwrap();
            if state.0 != i {
                state.1 += 1;
            }
            state.0 = i;
        }
    });
    Outcome { ops: each * threads as u64, check: shared.into_inner().unwrap().1 }
}

// ---- 4. tasks: cost of handing over a tiny task ----

fn bench_tasks(variant: &str, runtime: Option<&tokio::runtime::Runtime>) -> Outcome {
    const BATCH: usize = 100;
    let tasks = if variant == "thread" { 5_000 } else { 100_000 };
    let done = Arc::new(AtomicU64::new(0));
    for _ in 0..tasks / BATCH {
        match variant {
            "thread" => {
                on_threads(BATCH, |_| done.fetch_add(1, Relaxed));
            }
            "rayon" => rayon::scope(|s| {
                for _ in 0..BATCH {
                    s.spawn(|_| {
                        done.fetch_add(1, Relaxed);
                    });
                }
            }),
            "tokio" => runtime.unwrap().block_on(async {
                let handles: Vec<_> = (0..BATCH)
                    .map(|_| {
                        let done = done.clone();
                        tokio::spawn(async move { done.fetch_add(1, Relaxed) })
                    })
                    .collect();
                for h in handles {
                    h.await.unwrap();
                }
            }),
            _ => exit(2),
        }
    }
    Outcome { ops: tasks as u64, check: done.load(Relaxed) }
}

// ---- 5. queue: one producer, one consumer, bounded buffer ----

fn bench_queue(variant: &str) -> Outcome {
    let capacity: usize = variant.parse().unwrap_or_else(|_| exit(2));
    let items: u64 = if capacity == 1 { 50_000 } else { 500_000 };
    let (tx, rx) = mpsc::sync_channel(capacity);
    let check = thread::scope(|s| {
        s.spawn(move || (0..items).for_each(|i| tx.send(i).unwrap()));
        rx.iter().sum()
    });
    Outcome { ops: items, check }
}

// ---- 6. sum: memory bandwidth. Operations are bytes read. ----

const SMALL: usize = 16 * 1024; // u64 values: 128 KiB
const LARGE: usize = 64 * 1024 * 1024; // 512 MiB

fn bench_sum(variant: &str, threads: usize, data: &[u64]) -> Outcome {
    match variant {
        "large" => {
            let check = on_threads(threads, |i| {
                data[LARGE * i / threads..LARGE * (i + 1) / threads].iter().sum::<u64>()
            })
            .into_iter()
            .sum();
            Outcome { ops: LARGE as u64 * 8, check }
        }
        "small" => {
            let passes = 48_000 / threads;
            let total: u64 = on_threads(threads, |_| {
                let own = data[..SMALL].to_vec();
                (0..passes).map(|_| black_box(&own[..]).iter().sum::<u64>()).sum::<u64>()
            })
            .into_iter()
            .sum();
            let all = (passes * threads) as u64;
            Outcome { ops: all * SMALL as u64 * 8, check: total / all }
        }
        _ => exit(2),
    }
}

// ---- 7. order: count results that a stricter memory ordering forbids ----
// mp (message passing): write data then flag; the reader sees the flag but old data.
// sb (store buffering): each thread writes its own flag and reads the other's; both read 0.

fn litmus(message_passing: bool, store: Ordering, load: Ordering, rounds: u64) -> u64 {
    let (x, y) = (Padded::default(), Padded::default());
    let gate = [Padded::default(), Padded::default()];
    let seen = [Padded::default(), Padded::default()];
    let meet = |me: usize, ticket: u64| {
        gate[me].0.store(ticket, Release);
        while gate[1 - me].0.load(Acquire) < ticket {
            std::hint::spin_loop();
        }
    };
    on_threads(2, |me| {
        let mut rng = 88172645463325252u64 + me as u64;
        let mut hits = 0;
        for r in 0..rounds {
            meet(me, 3 * r + 1);
            rng ^= rng << 13;
            rng ^= rng >> 7;
            rng ^= rng << 17;
            for d in 0..rng & 31 {
                black_box(d);
            }
            // seen[i] is 1 when that thread saw the surprising half of the result.
            let surprise = match (message_passing, me) {
                (true, 0) => {
                    x.0.store(1, Relaxed);
                    y.0.store(1, store);
                    true
                }
                (true, _) => {
                    let flag = y.0.load(load);
                    let data = x.0.load(Relaxed);
                    flag == 1 && data == 0
                }
                (false, 0) => {
                    x.0.store(1, store);
                    y.0.load(load) == 0
                }
                (false, _) => {
                    y.0.store(1, store);
                    x.0.load(load) == 0
                }
            };
            seen[me].0.store(surprise as u64, Relaxed);
            meet(me, 3 * r + 2);
            if me == 0 {
                hits += seen[0].0.load(Relaxed) & seen[1].0.load(Relaxed);
                x.0.store(0, Relaxed);
                y.0.store(0, Relaxed);
            }
            meet(me, 3 * r + 3);
        }
        hits
    })[0]
}

fn bench_order(variant: &str) -> Outcome {
    const ROUNDS: u64 = 1_000_000;
    let check = match variant {
        "mp-relaxed" => litmus(true, Relaxed, Relaxed, ROUNDS),
        "mp-acqrel" => litmus(true, Release, Acquire, ROUNDS),
        "sb-acqrel" => litmus(false, Release, Acquire, ROUNDS),
        "sb-seqcst" => litmus(false, SeqCst, SeqCst, ROUNDS),
        _ => exit(2),
    };
    Outcome { ops: ROUNDS, check }
}

// ---- 8. memory: hold `count` idle workers until stdin closes, so the runner can measure ----

fn wait_for_runner() {
    println!("ready");
    std::io::copy(&mut std::io::stdin(), &mut std::io::sink()).unwrap();
}

fn hold(variant: &str, count: usize) {
    match variant {
        "thread" => {
            let (started, finish) = (Barrier::new(count + 1), Barrier::new(count + 1));
            thread::scope(|s| {
                for _ in 0..count {
                    s.spawn(|| {
                        started.wait();
                        finish.wait();
                    });
                }
                started.wait();
                wait_for_runner();
                finish.wait();
            });
        }
        "tokio" => {
            let runtime =
                tokio::runtime::Builder::new_multi_thread().worker_threads(8).build().unwrap();
            let started = Arc::new(AtomicU64::new(0));
            for _ in 0..count {
                let started = started.clone();
                runtime.spawn(async move {
                    started.fetch_add(1, Relaxed);
                    std::future::pending::<()>().await
                });
            }
            while started.load(Relaxed) < count as u64 {
                thread::yield_now();
            }
            wait_for_runner();
            runtime.shutdown_background();
        }
        _ => exit(2),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 5 {
        exit(2);
    }
    let (bench, variant) = (args[1].as_str(), args[2].as_str());
    let threads: usize = args[3].parse().unwrap();
    let reps: usize = args[4].parse().unwrap();

    if bench == "memory" {
        return hold(variant, threads);
    }
    rayon::ThreadPoolBuilder::new().num_threads(threads).build_global().unwrap();
    let runtime = (variant == "tokio").then(|| {
        tokio::runtime::Builder::new_multi_thread().worker_threads(threads).build().unwrap()
    });
    let data: Vec<u64> = match (bench, variant) {
        ("sum", "large") => (0..LARGE as u64).map(|i| i & 1023).collect(),
        ("sum", _) => (0..SMALL as u64).map(|i| i & 1023).collect(),
        _ => Vec::new(),
    };
    for rep in 0..=reps {
        // Repetition 0 is the warm-up.
        let start = Instant::now();
        let r = match bench {
            "collatz" => bench_collatz(variant, threads),
            "counter" => bench_counter(variant, threads),
            "handoff" => bench_handoff(variant, threads),
            "tasks" => bench_tasks(variant, runtime.as_ref()),
            "queue" => bench_queue(variant),
            "sum" => bench_sum(variant, threads, &data),
            "order" => bench_order(variant),
            _ => exit(2),
        };
        let seconds = start.elapsed().as_secs_f64();
        if rep > 0 {
            println!("{seconds:.9},{},{}", r.ops, r.check);
        }
    }
}
