"""Broken on purpose: two threads add to one plain counter."""

import sys
import threading

counter = 0


def add():
    global counter
    for _ in range(100_000):
        counter += 1


threads = [threading.Thread(target=add) for _ in range(2)]
for t in threads:
    t.start()
for t in threads:
    t.join()
gil = "on" if sys._is_gil_enabled() else "off"
print(f"GIL {gil}: expected 200000, got {counter}")
