// Broken on purpose: two goroutines add to one plain counter.
package main

import (
	"fmt"
	"sync"
)

func main() {
	counter := 0
	var wg sync.WaitGroup
	for range 2 {
		wg.Go(func() {
			for range 100_000 {
				counter++
			}
		})
	}
	wg.Wait()
	fmt.Println("expected 200000, got", counter)
}
