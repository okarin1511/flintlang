#!/usr/bin/env python3
"""Analyze web server access logs (combined log format).

Usage: python3 analyze_logs.py [path ...]   (default: ./logs; dirs and files accepted)
Reports top 5 client IPs, busiest hour of day (UTC offset as logged), and error rate.
"""
import re
import sys
from collections import Counter
from pathlib import Path

LINE = re.compile(r'^(\S+) \S+ \S+ \[(\d+)/(\w+)/(\d+):(\d\d):\d\d:\d\d [^\]]*\] "[^"]*" (\d{3}) ')


def log_files(args):
    for a in args:
        p = Path(a)
        if p.is_dir():
            yield from sorted(f for f in p.iterdir() if f.is_file() and f.name.startswith("access.log"))
        else:
            yield p


def read_lines(path):
    with open(path, errors="replace") as f:
        return f.readlines()


def main():
    paths = list(log_files(sys.argv[1:] or ["logs"]))
    ips, hours, status = Counter(), Counter(), Counter()
    total = bad = 0
    for path in paths:
        for line in read_lines(path):
            m = LINE.match(line)
            if not m:
                bad += 1
                continue
            ip, _, _, _, hour, code = m.groups()
            total += 1
            ips[ip] += 1
            hours[int(hour)] += 1
            status[code[0] + "xx"] += 1

    if not total:
        sys.exit("No parseable log lines found.")
    print(f"Files: {len(paths)}  Parsed requests: {total}  Unparseable lines: {bad}\n")
    print("Top 5 client IPs:")
    for ip, n in ips.most_common(5):
        print(f"  {ip:<18}{n:>7}  ({n / total:.2%})")
    h, n = hours.most_common(1)[0]
    print(f"\nBusiest hour of day: {h:02d}:00-{h:02d}:59 with {n} requests ({n / total:.2%})")
    e4, e5 = status["4xx"], status["5xx"]
    print("\nStatus classes: " + ", ".join(f"{k}={v}" for k, v in sorted(status.items())))
    print(f"Error rate (4xx+5xx): {(e4 + e5) / total:.2%}")
    print(f"Server error rate (5xx only): {e5 / total:.2%}")


if __name__ == "__main__":
    main()
