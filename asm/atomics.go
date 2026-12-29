package main

import "sync/atomic"

//go:noinline
func add(n *atomic.Uint64) { n.Add(1) }

func main() { add(new(atomic.Uint64)) }
