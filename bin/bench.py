#!/usr/bin/env python3
"""Compare median Go benchmark times and allocations on the same host."""
import argparse
import json
import re
import statistics
import subprocess
from collections import defaultdict
from pathlib import Path

BASELINE = Path("var/cache/bench/baseline.json")
BENCHMARKS = "PerfStore|Audit08UpsertMessages5000|FusionLargeChat|PerfWarmPut|Search|HybridSearch"
RUNS = 5


def measure():
    command = [
        "go", "test", "-p=1", "-run=^$", f"-bench=^Benchmark({BENCHMARKS})$",
        "-benchmem", "-benchtime=250ms", f"-count={RUNS}",
        "./internal/store", "./internal/daemon", "./internal/vectors",
    ]
    samples = defaultdict(list)
    host = {}
    result = subprocess.run(command, stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode:
        raise SystemExit(result.stdout or result.returncode)
    for line in result.stdout.splitlines():
        if line.startswith(("goos:", "goarch:", "cpu:")):
            key, value = line.split(":", 1)
            host[key] = value.strip()
        if line.startswith("Benchmark"):
            fields = line.split()
            # Go omits the CPU suffix for a single logical processor.
            name, threads = re.fullmatch(r"(.+?)(?:-(\d+))?", fields[0]).groups()
            host["threads"] = threads or "1"
            samples[name].append([float(fields[fields.index(unit) - 1]) for unit in ("ns/op", "B/op")])
    if not samples or any(len(values) != RUNS for values in samples.values()):
        raise SystemExit("Incomplete benchmark output. No baseline written.")
    medians = {k: list(map(statistics.median, zip(*v))) for k, v in samples.items()}
    return {"host": host, "medians": medians}


def compare(current, baseline):
    if current["host"] != baseline["host"]:
        raise SystemExit("Host or CPU count changed. Record a new baseline.")
    old = baseline["medians"]
    if current["medians"].keys() != old.keys():
        raise SystemExit("Benchmark set changed. Review it before replacing the baseline.")
    slower = False
    for name, (ns, size) in current["medians"].items():
        prev_ns, prev_size = old[name]
        regression = ns > prev_ns * 1.30 or size > prev_size * 1.20 + 1024
        slower |= regression
        flag = " REGRESSION" if regression else ""
        print(
            f"{name:44} {ns / 1e6:9.3f} ms {ns / prev_ns - 1:+7.1%} "
            f"{size:10,.0f} B {size - prev_size:+10,.0f} B{flag}"
        )
    return int(slower)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    if not args.save and not BASELINE.exists():
        raise SystemExit("Run just bench-baseline on the reference revision first.")
    print("Running five samples per benchmark...", flush=True)
    current = measure()
    if not args.save:
        return compare(current, json.loads(BASELINE.read_text()))
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    temp = BASELINE.with_suffix(".tmp")
    temp.write_text(json.dumps(current, indent=2) + "\n")
    temp.replace(BASELINE)
    print(f"Saved {BASELINE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
