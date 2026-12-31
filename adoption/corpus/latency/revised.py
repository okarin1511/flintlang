#!/usr/bin/env python3
"""Print p50/p90/p99/max and a text histogram for a file of latencies (ms, one per line).

Usage: python3 latency_stats.py [path] [--buckets N] [--width W]
"""
import argparse
import math
import sys


def percentile(sorted_vals, p):
    """Nearest-rank percentile."""
    k = max(0, math.ceil(p / 100 * len(sorted_vals)) - 1)
    return sorted_vals[k]


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default="latency.txt")
    ap.add_argument("--buckets", type=int, default=20)
    ap.add_argument("--width", type=int, default=50)
    return ap.parse_args()


def bucket_counts(vals, lo, step, nb):
    counts = [0] * nb
    for v in vals:
        counts[min(int((v - lo) / step), nb - 1)] += 1
    return counts


def main():
    args = parse_args()

    vals = []
    with open(args.path) as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                vals.append(float(line))
            except ValueError:
                print(f"skipping line {n}: {line!r}", file=sys.stderr)
    if not vals:
        sys.exit("no data")
    vals.sort()

    print(f"count: {len(vals)}")
    for p in (50, 90, 99):
        print(f"p{p}:   {percentile(vals, p):10.2f} ms")
    print(f"max:   {vals[-1]:10.2f} ms\n")

    lo, hi = vals[0], vals[-1]
    nb = args.buckets
    step = (hi - lo) / nb or 1.0
    counts = bucket_counts(vals, lo, step, nb)
    peak = max(counts)
    for i, c in enumerate(counts):
        bar = "#" * round(c / peak * args.width)
        print(f"{lo + i * step:9.1f} - {lo + (i + 1) * step:9.1f} | {bar} {c}")


if __name__ == "__main__":
    main()
