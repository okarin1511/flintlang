#!/usr/bin/env python3
"""M/M/3 bank simulation. Usage: python3 bank_sim.py [seed]"""
import heapq
import random
import sys

SEED = int(sys.argv[1]) if len(sys.argv) > 1 else 12345
N = 200_000
TELLERS = 3
ARRIVAL_RATE = 2.5   # customers per minute
MEAN_SERVICE = 1.1   # minutes

def main():
    rng = random.Random(SEED)
    free = [0.0] * TELLERS  # heap of times each teller becomes free
    heapq.heapify(free)
    t = 0.0
    busy = 0.0
    waits = []
    end = 0.0
    for _ in range(N):
        t += rng.expovariate(ARRIVAL_RATE)
        s = rng.expovariate(1 / MEAN_SERVICE)
        f = heapq.heappop(free)
        start = max(t, f)
        waits.append(start - t)
        done = start + s
        heapq.heappush(free, done)
        busy += s
        end = max(end, done)

    waits.sort()
    p95 = waits[int(0.95 * (N - 1))]
    print(f"seed={SEED} customers={N}")
    print(f"average wait:     {sum(waits) / N:.4f} min")
    print(f"95th pct wait:    {p95:.4f} min")
    print(f"teller utilisation: {busy / (TELLERS * end):.4f}")
    print(f"fraction who waited: {sum(w > 0 for w in waits) / N:.4f}")


if __name__ == "__main__":
    main()
