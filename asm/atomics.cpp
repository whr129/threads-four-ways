#include <atomic>
#include <cstdint>

void add_relaxed(std::atomic<uint64_t>& n) { n.fetch_add(1, std::memory_order_relaxed); }
void add_seqcst(std::atomic<uint64_t>& n) { n.fetch_add(1, std::memory_order_seq_cst); }
