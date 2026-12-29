use std::sync::atomic::{AtomicU64, Ordering};

#[unsafe(no_mangle)]
pub fn add_relaxed(n: &AtomicU64) {
    n.fetch_add(1, Ordering::Relaxed);
}

#[unsafe(no_mangle)]
pub fn add_seqcst(n: &AtomicU64) {
    n.fetch_add(1, Ordering::SeqCst);
}
