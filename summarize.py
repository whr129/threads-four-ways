#!/usr/bin/env python3
"""Turn results/<label>/raw.csv into summary.csv: median and spread per configuration.

    python3 summarize.py my-machine
"""

import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path

folder = Path(__file__).resolve().parent / "results" / sys.argv[1]
groups, peaks = defaultdict(list), defaultdict(list)
with open(folder / "raw.csv") as f:
    for row in csv.DictReader(f):
        key = row["bench"], row["lang"], row["variant"], int(row["threads"])
        groups[key].append((float(row["seconds"]), int(row["ops"]), int(row["check"])))
        # A process pool's children are not counted, so its peak would mislead.
        single_process = row["bench"] in ("collatz", "tasks") and row["variant"] != "processes"
        if single_process and row.get("peak_bytes"):
            peaks["peak-" + row["bench"], *key[1:]].append(int(row["peak_bytes"]) / 1e6)

rows = []
for (bench, lang, variant, threads), runs in sorted(groups.items()):
    if bench == "order":  # forbidden-looking results per million tries
        value, unit = statistics.mean(c / o * 1e6 for _, o, c in runs), "per million"
        low, high = min(c / o * 1e6 for _, o, c in runs), max(c / o * 1e6 for _, o, c in runs)
    else:
        if bench == "sum":
            values, unit = [o / s / 1e9 for s, o, _ in runs], "GB/s"
        elif bench == "handoff":
            values, unit = [c / o * 100 for _, o, c in runs], "% handoffs"
        elif bench in ("tasks", "startup"):
            values, unit = [s / o * 1e6 for s, o, _ in runs], "us/task"
        else:
            values, unit = [s / o * 1e9 for s, o, _ in runs], "ns/op"
        if bench == "startup":
            values, unit = [s * 1e3 for s, _, _ in runs], "ms"
        quarters = statistics.quantiles(values, n=4) if len(values) > 1 else values * 3
        value, low, high = statistics.median(values), quarters[0], quarters[2]
    rows.append([bench, lang, variant, threads, f"{value:.4g}", f"{low:.4g}", f"{high:.4g}", unit, len(runs)])


def add(key, values, unit):
    quarters = statistics.quantiles(values, n=4) if len(values) > 1 else values * 3
    figures = [f"{v:.4g}" for v in (statistics.median(values), quarters[0], quarters[2])]
    rows.append([*key, *figures, unit, len(values)])


for key, values in sorted(peaks.items()):
    add(key, values, "MB")

# Memory: the program with no workers, then the extra cost of each idle worker.
held = defaultdict(list)
if (folder / "memory.csv").exists():
    with open(folder / "memory.csv") as f:
        for row in csv.DictReader(f):
            held[row["lang"], row["variant"], int(row["count"])].append(int(row["bytes"]))
for (lang, variant, count), sizes in sorted(held.items()):
    if count == 0:
        add(("memory-program", lang, variant, 0), [b / 1e6 for b in sizes], "MB")
    else:
        empty = statistics.median(held[lang, variant, 0])
        each = [(b - empty) / count / 1e3 for b in sizes]
        add(("memory-each", lang, variant, count), each, "KB")

with open(folder / "summary.csv", "w", newline="") as f:
    writer = csv.writer(f, lineterminator="\n")
    writer.writerow(["bench", "lang", "variant", "threads", "value", "low", "high", "unit", "samples"])
    writer.writerows(rows)

# One line per variant, one column per thread count.
counts = sorted({r[3] for r in rows})
print(f"{'':42}" + "".join(f"{t:>10}" for t in counts))
seen = {}
rows.sort(key=lambda r: (r[0], r[1], int(r[2]) if r[2].isdigit() else 0, r[2], r[3]))
for r in rows:
    seen.setdefault((r[0], r[1], r[2], r[7]), {})[r[3]] = r[4]
for (bench, lang, variant, unit), by in seen.items():
    print(f"{bench + ' ' + lang + ' ' + variant + ' (' + unit + ')':42}" + "".join(f"{by.get(t, ''):>10}" for t in counts))
