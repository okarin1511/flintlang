#!/usr/bin/env python3
"""Streaming running median: reads numbers one at a time, prints the median
every N numbers. Usage: running_median.py [file] [every]"""
import heapq
import sys


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "stream.txt"
    every = int(sys.argv[2]) if len(sys.argv) > 2 else 20000
    lo, hi = [], []  # lo: max-heap (negated), hi: min-heap
    n = 0
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            x = float(line)
            if lo and x > -lo[0]:
                heapq.heappush(hi, x)
            else:
                heapq.heappush(lo, -x)
            if len(lo) > len(hi) + 1:
                heapq.heappush(hi, -heapq.heappop(lo))
            elif len(hi) > len(lo):
                heapq.heappush(lo, -heapq.heappop(hi))
            n += 1
            if n % every == 0:
                med = -lo[0] if len(lo) > len(hi) else (-lo[0] + hi[0]) / 2
                print(f"after {n} numbers: median = {med:g}")


if __name__ == "__main__":
    main()
