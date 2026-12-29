#!/bin/sh
# Prints the machine code each compiler produces for one atomic increment on this machine.
# Go's disassembler prints LDADDAL (word f8e10002) as "?".
cd "$(dirname "$0")" || exit 1
tmp=$(mktemp -d)
tidy() { grep -vE '^[[:space:]]*([.;#]|//|$)|^(L|\.L)[A-Za-z_]*[0-9]*:'; }
echo "== C++"
clang++ -std=c++20 -O3 -S -o - atomics.cpp | tidy
echo "== Rust"
rustc --edition 2024 --crate-type lib -O --emit asm="$tmp/rust.s" atomics.rs && tidy < "$tmp/rust.s"
echo "== Go"
go build -o "$tmp/go" atomics.go && go tool objdump -s 'main\.add$' "$tmp/go"
if [ "$(go env GOARCH)" = arm64 ]; then
    echo "== Go, built for ARMv8.1 or later"
    GOARM64=v8.1 go build -o "$tmp/go81" atomics.go && go tool objdump -s 'main\.add$' "$tmp/go81"
fi
