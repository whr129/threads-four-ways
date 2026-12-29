#!/bin/sh
# Shows how each language treats the same data race.
cd "$(dirname "$0")" || exit 1
tmp=$(mktemp -d)
echo "== C++, normal build (-O0, so the loop is not collapsed)"
clang++ -std=c++20 -O0 -pthread racy.cpp -o "$tmp/cpp" && "$tmp/cpp"
echo "== C++, ThreadSanitizer"
clang++ -std=c++20 -g -fsanitize=thread racy.cpp -o "$tmp/cpp-tsan" && "$tmp/cpp-tsan" 2>&1 | grep -E 'WARNING|SUMMARY|expected' | sort -u
echo "== Go, normal build"
(cd ../go && go run ../races/racy.go)
echo "== Go, race detector"
(cd ../go && go run -race ../races/racy.go 2>&1 | grep -E 'WARNING|Found|expected' | sort -u)
echo "== Rust"
rustc --edition 2024 racy.rs -o "$tmp/rust" 2>&1 | grep -E '^error'
for v in 3.15 3.15t; do
    echo "== Python $v"
    "$(uv python find $v)" racy.py
done
