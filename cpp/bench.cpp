// Usage: bench BENCH VARIANT THREADS REPS
// Prints one line per timed repetition: seconds,operations,check
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <future>
#include <latch>
#include <memory>
#include <mutex>
#include <queue>
#include <string>
#include <thread>
#include <vector>

using u64 = uint64_t;
using Clock = std::chrono::steady_clock;

struct Result {
    u64 ops;    // work done, used to turn time into a rate
    u64 check;  // must match across languages and variants
};

template <class F>
void on_threads(int n, F body) {
    std::vector<std::thread> threads;
    for (int i = 0; i < n; i++) threads.emplace_back(body, i);
    for (auto& t : threads) t.join();
}

// Fixed threads taking tasks from one locked queue.
class Pool {
public:
    explicit Pool(int n) {
        for (int i = 0; i < n; i++) threads_.emplace_back([this] { run(); });
    }
    ~Pool() {
        {
            std::lock_guard lock(mutex_);
            stop_ = true;
        }
        ready_.notify_all();
        for (auto& t : threads_) t.join();
    }
    void add(std::function<void()> task) {
        {
            std::lock_guard lock(mutex_);
            tasks_.push(std::move(task));
            pending_++;
        }
        ready_.notify_one();
    }
    void wait() {
        std::unique_lock lock(mutex_);
        idle_.wait(lock, [this] { return pending_ == 0; });
    }

private:
    void run() {
        for (;;) {
            std::function<void()> task;
            {
                std::unique_lock lock(mutex_);
                ready_.wait(lock, [this] { return stop_ || !tasks_.empty(); });
                if (tasks_.empty()) return;
                task = std::move(tasks_.front());
                tasks_.pop();
            }
            task();
            std::lock_guard lock(mutex_);
            if (--pending_ == 0) idle_.notify_all();
        }
    }
    std::vector<std::thread> threads_;
    std::queue<std::function<void()>> tasks_;
    std::mutex mutex_;
    std::condition_variable ready_, idle_;
    int pending_ = 0;
    bool stop_ = false;
};

// ---- 1. collatz: CPU-bound work ----

constexpr u64 LIMIT = 3'000'000, CHUNK = 5'000, CHUNKS = LIMIT / CHUNK;

struct Collatz {
    u64 steps = 0, longest = 0, start = 0;
    void merge(const Collatz& o) {
        steps += o.steps;
        if (o.longest > longest || (o.longest == longest && o.start < start)) {
            longest = o.longest;
            start = o.start;
        }
    }
};

Collatz collatz(u64 lo, u64 hi) {
    Collatz r;
    for (u64 s = std::max<u64>(lo, 1); s < hi; s++) {
        u64 n = s, steps = 0;
        while (n != 1) {
            n = (n & 1) ? 3 * n + 1 : n >> 1;
            steps++;
        }
        r.merge({steps, steps, s});
    }
    return r;
}

Collatz collatz_chunk(u64 i) { return collatz(i * CHUNK, (i + 1) * CHUNK); }

Result bench_collatz(const std::string& variant, int threads, Pool* pool) {
    std::vector<Collatz> parts;
    if (variant == "split") {
        parts.resize(threads);
        on_threads(threads, [&](int i) {
            parts[i] = collatz(LIMIT * i / threads, LIMIT * (i + 1) / threads);
        });
    } else if (variant == "index") {
        parts.resize(threads);
        std::atomic<u64> next{0};
        on_threads(threads, [&](int i) {
            Collatz local;
            for (u64 c; (c = next.fetch_add(1, std::memory_order_relaxed)) < CHUNKS;)
                local.merge(collatz_chunk(c));
            parts[i] = local;
        });
    } else if (variant == "async") {
        std::vector<std::future<Collatz>> futures;
        for (int i = 0; i < threads; i++)
            futures.push_back(std::async(std::launch::async, collatz, LIMIT * i / threads,
                                         LIMIT * (i + 1) / threads));
        for (auto& f : futures) parts.push_back(f.get());
    } else if (variant == "pool") {
        parts.resize(CHUNKS);
        for (u64 c = 0; c < CHUNKS; c++) pool->add([&parts, c] { parts[c] = collatz_chunk(c); });
        pool->wait();
#ifdef _OPENMP
    } else if (variant == "openmp") {
        parts.resize(CHUNKS);
#pragma omp parallel for schedule(dynamic) num_threads(threads)
        for (u64 c = 0; c < CHUNKS; c++) parts[c] = collatz_chunk(c);
#endif
    } else {
        std::exit(2);
    }
    Collatz total;
    for (auto& p : parts) total.merge(p);
    return {total.steps, total.start};
}

// ---- 2 and 3. counter: contention and false sharing ----

struct Packed { std::atomic<u64> n{0}; };
struct alignas(128) Padded { std::atomic<u64> n{0}; };

template <class Slot>
u64 count_slots(int threads, u64 each) {
    std::vector<Slot> slots(threads);
    on_threads(threads, [&](int i) {
        for (u64 k = 0; k < each; k++) slots[i].n.fetch_add(1, std::memory_order_relaxed);
    });
    u64 sum = 0;
    for (auto& s : slots) sum += s.n;
    return sum;
}

Result bench_counter(const std::string& variant, int threads) {
    const u64 each = (variant == "mutex" ? 1'200'000 : 12'000'000) / threads;
    u64 total = 0;
    if (variant == "mutex") {
        std::mutex mutex;
        on_threads(threads, [&](int) {
            for (u64 k = 0; k < each; k++) {
                std::lock_guard lock(mutex);
                total++;
            }
        });
    } else if (variant == "atomic") {
        std::atomic<u64> shared{0};
        on_threads(threads, [&](int) {
            for (u64 k = 0; k < each; k++) shared.fetch_add(1, std::memory_order_relaxed);
        });
        total = shared;
    } else if (variant == "atomic-seqcst") {  // the ordering Go always uses
        std::atomic<u64> shared{0};
        on_threads(threads, [&](int) {
            for (u64 k = 0; k < each; k++) shared.fetch_add(1, std::memory_order_seq_cst);
        });
        total = shared;
    } else if (variant == "packed") {
        total = count_slots<Packed>(threads, each);
    } else if (variant == "padded") {
        total = count_slots<Padded>(threads, each);
    } else {
        std::exit(2);
    }
    return {each * threads, total};
}

// Counters placed a chosen number of bytes apart, to find the cache line size.
Result bench_spacing(const std::string& variant, int threads) {
    const size_t bytes = std::stoul(variant);
    const u64 each = 12'000'000 / threads;
    std::vector<u64> memory(bytes / 8 * threads + 64);
    u64* first = memory.data();
    while (reinterpret_cast<uintptr_t>(first) % 256 != 0) first++;
    on_threads(threads, [&](int i) {
        std::atomic_ref<u64> counter(first[i * bytes / 8]);
        for (u64 k = 0; k < each; k++) counter.fetch_add(1, std::memory_order_relaxed);
    });
    u64 sum = 0;
    for (int i = 0; i < threads; i++) sum += first[i * bytes / 8];
    return {each * threads, sum};
}

// Counts how often the lock passes to a different thread. The check is that count.
Result bench_handoff(const std::string& variant, int threads) {
    if (variant != "mutex") std::exit(2);
    const u64 each = 1'200'000 / threads;
    std::mutex mutex;
    int last = -1;
    u64 handoffs = 0;
    on_threads(threads, [&](int i) {
        for (u64 k = 0; k < each; k++) {
            std::lock_guard lock(mutex);
            if (last != i) handoffs++;
            last = i;
        }
    });
    return {each * threads, handoffs};
}

// ---- 4. tasks: cost of handing over a tiny task ----

Result bench_tasks(const std::string& variant, int threads, Pool* pool) {
    constexpr int BATCH = 100;
    const int tasks = (variant == "thread" || variant == "async") ? 5'000 : 100'000;
    std::atomic<u64> done{0};
    auto tiny = [&done] { done.fetch_add(1, std::memory_order_relaxed); };
    for (int b = 0; b < tasks / BATCH; b++) {
        if (variant == "thread") {
            on_threads(BATCH, [&](int) { tiny(); });
        } else if (variant == "async") {
            std::vector<std::future<void>> futures;
            for (int i = 0; i < BATCH; i++) futures.push_back(std::async(std::launch::async, tiny));
            for (auto& f : futures) f.get();
        } else if (variant == "pool") {
            for (int i = 0; i < BATCH; i++) pool->add(tiny);
            pool->wait();
#ifdef _OPENMP
        } else if (variant == "openmp") {
#pragma omp parallel num_threads(threads)
#pragma omp single
            for (int i = 0; i < BATCH; i++) {
#pragma omp task
                tiny();
            }
#endif
        } else {
            std::exit(2);
        }
    }
    return {u64(tasks), done};
}

// ---- 5. queue: one producer, one consumer, bounded buffer ----

Result bench_queue(const std::string& variant) {
    const size_t capacity = std::stoul(variant);
    const u64 items = capacity == 1 ? 50'000 : 500'000;
    std::queue<u64> queue;
    std::mutex mutex;
    std::condition_variable not_full, not_empty;
    u64 sum = 0;
    std::thread consumer([&] {
        for (u64 i = 0; i < items; i++) {
            u64 value;
            {
                std::unique_lock lock(mutex);
                not_empty.wait(lock, [&] { return !queue.empty(); });
                value = queue.front();
                queue.pop();
            }
            not_full.notify_one();
            sum += value;
        }
    });
    for (u64 i = 0; i < items; i++) {
        {
            std::unique_lock lock(mutex);
            not_full.wait(lock, [&] { return queue.size() < capacity; });
            queue.push(i);
        }
        not_empty.notify_one();
    }
    consumer.join();
    return {items, sum};
}

// ---- 6. sum: memory bandwidth. Operations are bytes read. ----

constexpr u64 SMALL = 16 * 1024, LARGE = 64 * 1024 * 1024;  // u64 values: 128 KiB, 512 MiB

u64 sum_range(const u64* data, u64 n) {
    u64 sum = 0;
    for (u64 i = 0; i < n; i++) sum += data[i];
    return sum;
}

Result bench_sum(const std::string& variant, int threads, const std::vector<u64>& data) {
    std::vector<u64> sums(threads);
    if (variant == "large") {
        on_threads(threads, [&](int i) {
            u64 lo = LARGE * i / threads, hi = LARGE * (i + 1) / threads;
            sums[i] = sum_range(&data[lo], hi - lo);
        });
        u64 total = 0;
        for (u64 s : sums) total += s;
        return {LARGE * 8, total};
    }
    if (variant != "small") std::exit(2);
    const u64 passes = 48'000 / threads;
    on_threads(threads, [&](int i) {
        std::vector<u64> own(data.begin(), data.begin() + SMALL);
        u64 total = 0;
        for (u64 p = 0; p < passes; p++) {
            const u64* ptr = own.data();
            asm volatile("" : "+r"(ptr) : : "memory");  // stop passes being merged
            total += sum_range(ptr, SMALL);
        }
        sums[i] = total;
    });
    u64 total = 0;
    for (u64 s : sums) total += s;
    return {passes * threads * SMALL * 8, total / (passes * threads)};
}

// ---- 7. order: count results that a stricter memory ordering forbids ----
// mp (message passing): write data then flag; the reader sees the flag but old data.
// sb (store buffering): each thread writes its own flag and reads the other's; both read 0.

template <std::memory_order STORE, std::memory_order LOAD>
u64 litmus(bool message_passing, u64 rounds) {
    Padded x, y, gate[2];
    alignas(128) u64 seen[2][2] = {};
    u64 hits = 0;
    auto meet = [&](int me, u64 ticket) {
        gate[me].n.store(ticket, std::memory_order_release);
        while (gate[1 - me].n.load(std::memory_order_acquire) < ticket) {}
    };
    on_threads(2, [&](int me) {
        u64 rng = 88172645463325252ull + me;
        for (u64 r = 0; r < rounds; r++) {
            meet(me, 3 * r + 1);
            rng ^= rng << 13, rng ^= rng >> 7, rng ^= rng << 17;
            for (u64 d = rng & 31; d > 0; d--) asm volatile("");
            if (message_passing) {
                if (me == 0) {
                    x.n.store(1, std::memory_order_relaxed);
                    y.n.store(1, STORE);
                } else {
                    seen[1][0] = y.n.load(LOAD);
                    seen[1][1] = x.n.load(std::memory_order_relaxed);
                }
            } else {
                auto& mine = me == 0 ? x : y;
                auto& other = me == 0 ? y : x;
                mine.n.store(1, STORE);
                seen[me][0] = other.n.load(LOAD);
            }
            meet(me, 3 * r + 2);
            if (me == 0) {
                if (message_passing ? (seen[1][0] == 1 && seen[1][1] == 0)
                                    : (seen[0][0] == 0 && seen[1][0] == 0))
                    hits++;
                x.n.store(0, std::memory_order_relaxed);
                y.n.store(0, std::memory_order_relaxed);
            }
            meet(me, 3 * r + 3);
        }
    });
    return hits;
}

Result bench_order(const std::string& variant) {
    using enum std::memory_order;
    constexpr u64 ROUNDS = 1'000'000;
    if (variant == "mp-relaxed") return {ROUNDS, litmus<relaxed, relaxed>(true, ROUNDS)};
    if (variant == "mp-acqrel") return {ROUNDS, litmus<release, acquire>(true, ROUNDS)};
    if (variant == "sb-acqrel") return {ROUNDS, litmus<release, acquire>(false, ROUNDS)};
    if (variant == "sb-seqcst") return {ROUNDS, litmus<seq_cst, seq_cst>(false, ROUNDS)};
    std::exit(2);
}

// ---- 8. memory: hold COUNT idle threads until stdin closes, so the runner can measure ----

void hold_threads(int count) {
    std::latch started(count), finish(1);
    std::vector<std::thread> threads;
    for (int i = 0; i < count; i++)
        threads.emplace_back([&] {
            started.count_down();
            finish.wait();
        });
    started.wait();
    std::puts("ready");
    std::fflush(stdout);
    while (std::getchar() != EOF) {}
    finish.count_down();
    for (auto& t : threads) t.join();
}

int main(int argc, char** argv) {
    if (argc != 5) return 2;
    if (std::string(argv[1]) == "memory") {
        hold_threads(std::atoi(argv[3]));
        return 0;
    }
    const std::string bench = argv[1], variant = argv[2];
    const int threads = std::atoi(argv[3]), reps = std::atoi(argv[4]);

    std::unique_ptr<Pool> pool;
    if (variant == "pool") pool = std::make_unique<Pool>(threads);
    std::vector<u64> data;
    if (bench == "sum") {
        data.resize(variant == "large" ? LARGE : SMALL);
        for (u64 i = 0; i < data.size(); i++) data[i] = i & 1023;
    }
    for (int rep = 0; rep <= reps; rep++) {  // repetition 0 is the warm-up
        Result r;
        const auto start = Clock::now();
        if (bench == "collatz") r = bench_collatz(variant, threads, pool.get());
        else if (bench == "counter") r = bench_counter(variant, threads);
        else if (bench == "spacing") r = bench_spacing(variant, threads);
        else if (bench == "handoff") r = bench_handoff(variant, threads);
        else if (bench == "tasks") r = bench_tasks(variant, threads, pool.get());
        else if (bench == "queue") r = bench_queue(variant);
        else if (bench == "sum") r = bench_sum(variant, threads, data);
        else if (bench == "order") r = bench_order(variant);
        else return 2;
        const double seconds = std::chrono::duration<double>(Clock::now() - start).count();
        if (rep > 0) {
            std::printf("%.9f,%llu,%llu\n", seconds, (unsigned long long)r.ops,
                        (unsigned long long)r.check);
            std::fflush(stdout);  // the runner reads peak memory after each line
        }
    }
}
