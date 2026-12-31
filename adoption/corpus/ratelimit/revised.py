#!/usr/bin/env python3
"""Replay a request log through a per-client token bucket.

Usage: ratelimit.py [logfile] [--rate 10] [--burst 20] [--top 5]
Log lines: <timestamp-seconds> <client-ip> <request...>
Buckets start full; rejected requests do not consume tokens.
"""
import argparse
from collections import defaultdict

def parse_line(line):
    p = line.split(None, 2)
    return (float(p[0]), p[1])


def read_events(path):
    events = []
    bad = 0
    with open(path) as f:
        for line in f:
            try:
                events.append(parse_line(line))
            except (IndexError, ValueError):
                bad += 1
    events.sort(key=lambda e: e[0])  # stable; tolerate unsorted logs
    return events, bad


def replay(events, burst, rate, total, rejected):
    tokens, last = {}, {}
    for ts, ip in events:
        total[ip] += 1
        t = tokens.get(ip, burst)
        t = min(burst, t + (ts - last.get(ip, ts)) * rate)
        last[ip] = ts
        if t >= 1:
            t -= 1
        else:
            rejected[ip] += 1
        tokens[ip] = t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log", nargs="?", default="requests.log")
    ap.add_argument("--rate", type=float, default=10.0)
    ap.add_argument("--burst", type=float, default=20.0)
    ap.add_argument("--top", type=int, default=5)
    a = ap.parse_args()

    total, rejected = defaultdict(int), defaultdict(int)
    events, bad = read_events(a.log)
    replay(events, a.burst, a.rate, total, rejected)

    print(f"{len(events)} requests, {len(total)} clients, {sum(rejected.values())} rejected"
          + (f", {bad} unparseable lines skipped" if bad else ""))
    print(f"Top {a.top} clients by request count (rate={a.rate}/s, burst={a.burst:g}):")
    print(f"{'client':<18}{'requests':>10}{'rejected':>10}{'rej %':>8}")
    for ip in sorted(total, key=lambda i: (-total[i], i))[:a.top]:
        print(f"{ip:<18}{total[ip]:>10}{rejected[ip]:>10}{100*rejected[ip]/total[ip]:>7.1f}%")


if __name__ == "__main__":
    main()
