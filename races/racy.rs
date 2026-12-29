// Broken on purpose: two threads add to one plain counter. Safe Rust refuses to compile this.
use std::thread;

fn main() {
    let mut counter = 0;
    thread::scope(|s| {
        s.spawn(|| for _ in 0..100_000 { counter += 1 });
        s.spawn(|| for _ in 0..100_000 { counter += 1 });
    });
    println!("expected 200000, got {counter}");
}
