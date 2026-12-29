// Usage: bench BENCH VARIANT THREADS REPS
// Prints one line per timed repetition: seconds,operations,check
package main

import (
	"fmt"
	"io"
	"os"
	"runtime"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
)

type result struct {
	ops   uint64 // work done, used to turn time into a rate
	check uint64 // must match across languages and variants
}

func onGoroutines(n int, body func(i int)) {
	var wg sync.WaitGroup
	for i := range n {
		wg.Go(func() { body(i) })
	}
	wg.Wait()
}

// ---- 1. collatz: CPU-bound work ----

const (
	limit  = 3_000_000
	chunk  = 5_000
	chunks = limit / chunk
)

type collatzResult struct{ steps, longest, start uint64 }

func (r *collatzResult) merge(o collatzResult) {
	r.steps += o.steps
	if o.longest > r.longest || (o.longest == r.longest && o.start < r.start) {
		r.longest, r.start = o.longest, o.start
	}
}

func collatz(lo, hi uint64) collatzResult {
	var r collatzResult
	for s := max(lo, 1); s < hi; s++ {
		n, steps := s, uint64(0)
		for n != 1 {
			if n&1 == 1 {
				n = 3*n + 1
			} else {
				n >>= 1
			}
			steps++
		}
		r.merge(collatzResult{steps, steps, s})
	}
	return r
}

func collatzChunk(i uint64) collatzResult { return collatz(i*chunk, (i+1)*chunk) }

func benchCollatz(variant string, threads int) result {
	var parts []collatzResult
	switch variant {
	case "split":
		parts = make([]collatzResult, threads)
		onGoroutines(threads, func(i int) {
			parts[i] = collatz(uint64(limit*i/threads), uint64(limit*(i+1)/threads))
		})
	case "index":
		parts = make([]collatzResult, threads)
		var next atomic.Uint64
		onGoroutines(threads, func(i int) {
			var local collatzResult
			for c := next.Add(1) - 1; c < chunks; c = next.Add(1) - 1 {
				local.merge(collatzChunk(c))
			}
			parts[i] = local
		})
	case "goroutine":
		parts = make([]collatzResult, chunks)
		onGoroutines(chunks, func(i int) { parts[i] = collatzChunk(uint64(i)) })
	case "channel":
		parts = make([]collatzResult, chunks)
		tasks := make(chan uint64, 64)
		go func() {
			for c := range uint64(chunks) {
				tasks <- c
			}
			close(tasks)
		}()
		onGoroutines(threads, func(int) {
			for c := range tasks {
				parts[c] = collatzChunk(c)
			}
		})
	default:
		os.Exit(2)
	}
	var total collatzResult
	for _, p := range parts {
		total.merge(p)
	}
	return result{total.steps, total.start}
}

// ---- 2 and 3. counter: contention and false sharing ----

type padded struct {
	n atomic.Uint64
	_ [120]byte
}

func benchCounter(variant string, threads int) result {
	each := uint64(12_000_000 / threads)
	var total uint64
	switch variant {
	case "mutex":
		each = uint64(1_200_000 / threads)
		var mu sync.Mutex
		onGoroutines(threads, func(int) {
			for range each {
				mu.Lock()
				total++
				mu.Unlock()
			}
		})
	case "atomic":
		var shared atomic.Uint64
		onGoroutines(threads, func(int) {
			for range each {
				shared.Add(1)
			}
		})
		total = shared.Load()
	case "packed":
		slots := make([]atomic.Uint64, threads)
		onGoroutines(threads, func(i int) {
			for range each {
				slots[i].Add(1)
			}
		})
		for i := range slots {
			total += slots[i].Load()
		}
	case "padded":
		slots := make([]padded, threads)
		onGoroutines(threads, func(i int) {
			for range each {
				slots[i].n.Add(1)
			}
		})
		for i := range slots {
			total += slots[i].n.Load()
		}
	default:
		os.Exit(2)
	}
	return result{each * uint64(threads), total}
}

// Counts how often the lock passes to a different goroutine. The check is that count.
func benchHandoff(variant string, threads int) result {
	if variant != "mutex" {
		os.Exit(2)
	}
	each := uint64(1_200_000 / threads)
	var mu sync.Mutex
	last, handoffs := -1, uint64(0)
	onGoroutines(threads, func(i int) {
		for range each {
			mu.Lock()
			if last != i {
				handoffs++
			}
			last = i
			mu.Unlock()
		}
	})
	return result{each * uint64(threads), handoffs}
}

// ---- 4. tasks: cost of handing over a tiny task ----

func benchTasks(variant string, tasks chan func()) result {
	const batch, count = 100, 100_000
	var done atomic.Uint64
	for range count / batch {
		switch variant {
		case "goroutine":
			onGoroutines(batch, func(int) { done.Add(1) })
		case "channel":
			var wg sync.WaitGroup
			wg.Add(batch)
			for range batch {
				tasks <- func() { done.Add(1); wg.Done() }
			}
			wg.Wait()
		default:
			os.Exit(2)
		}
	}
	return result{count, done.Load()}
}

// ---- 5. queue: one producer, one consumer, bounded buffer ----

func benchQueue(variant string) result {
	capacity, err := strconv.Atoi(variant)
	if err != nil {
		os.Exit(2)
	}
	items := uint64(500_000)
	if capacity == 1 {
		items = 50_000
	}
	queue := make(chan uint64, capacity)
	go func() {
		for i := range items {
			queue <- i
		}
		close(queue)
	}()
	var sum uint64
	for v := range queue {
		sum += v
	}
	return result{items, sum}
}

// ---- 6. sum: memory bandwidth. Operations are bytes read. ----

const (
	small = 16 * 1024        // uint64 values: 128 KiB
	large = 64 * 1024 * 1024 // 512 MiB
)

//go:noinline
func sumRange(data []uint64) uint64 {
	var sum uint64
	for _, v := range data {
		sum += v
	}
	return sum
}

func benchSum(variant string, threads int, data []uint64) result {
	sums := make([]uint64, threads)
	var total uint64
	switch variant {
	case "large":
		onGoroutines(threads, func(i int) {
			sums[i] = sumRange(data[large*i/threads : large*(i+1)/threads])
		})
		for _, s := range sums {
			total += s
		}
		return result{large * 8, total}
	case "small":
		passes := 48_000 / threads
		onGoroutines(threads, func(i int) {
			own := append([]uint64(nil), data[:small]...)
			var t uint64
			for range passes {
				t += sumRange(own)
			}
			sums[i] = t
		})
		for _, s := range sums {
			total += s
		}
		all := uint64(passes * threads)
		return result{all * small * 8, total / all}
	}
	os.Exit(2)
	return result{}
}

// ---- 8. memory: hold count idle goroutines until stdin closes, so the runner can measure ----

func holdGoroutines(count int) {
	var started sync.WaitGroup
	finish := make(chan struct{})
	started.Add(count)
	for range count {
		go func() {
			started.Done()
			<-finish
		}()
	}
	started.Wait()
	fmt.Println("ready")
	io.Copy(io.Discard, os.Stdin)
	close(finish)
}

func main() {
	if len(os.Args) != 5 {
		os.Exit(2)
	}
	bench, variant := os.Args[1], os.Args[2]
	threads, _ := strconv.Atoi(os.Args[3])
	reps, _ := strconv.Atoi(os.Args[4])
	if bench == "memory" {
		holdGoroutines(threads)
		return
	}
	// GOMAXPROCS caps the threads running Go code. The queue needs two sides.
	runtime.GOMAXPROCS(threads)

	var tasks chan func()
	if bench == "tasks" && variant == "channel" {
		tasks = make(chan func(), 64)
		for range threads {
			go func() {
				for f := range tasks {
					f()
				}
			}()
		}
	}
	var data []uint64
	if bench == "sum" {
		data = make([]uint64, map[string]int{"small": small, "large": large}[variant])
		for i := range data {
			data[i] = uint64(i) & 1023
		}
	}
	for rep := range reps + 1 { // repetition 0 is the warm-up
		var r result
		start := time.Now()
		switch bench {
		case "collatz":
			r = benchCollatz(variant, threads)
		case "counter":
			r = benchCounter(variant, threads)
		case "handoff":
			r = benchHandoff(variant, threads)
		case "tasks":
			r = benchTasks(variant, tasks)
		case "queue":
			r = benchQueue(variant)
		case "sum":
			r = benchSum(variant, threads, data)
		default:
			os.Exit(2)
		}
		seconds := time.Since(start).Seconds()
		if rep > 0 {
			fmt.Printf("%.9f,%d,%d\n", seconds, r.ops, r.check)
		}
	}
}
