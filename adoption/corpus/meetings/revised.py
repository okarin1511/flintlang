#!/usr/bin/env python3
"""Find slots when everyone is free. Usage: free_slots.py [busy.txt] [min_minutes]"""
import sys, re

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"]
START, END = 9 * 60, 17 * 60  # working hours, in minutes

def mins(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)

def fmt(m):
    return f"{m // 60:02d}:{m % 60:02d}"

def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "busy.txt"
    min_len = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    busy = {d: [] for d in DAYS}
    pat = re.compile(r"^(.+?)\s+(\w{3})\s+(\d{1,2}:\d{2})-(\d{1,2}:\d{2})$")
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            m = pat.match(line)
            if not m or m[2] not in busy:
                print(f"warning: skipping line {n}: {line!r}", file=sys.stderr)
                continue
            # clamp to working hours (some entries run past 17:00)
            s, e = max(mins(m[3]), START), min(mins(m[4]), END)
            if s < e:
                busy[m[2]].append((s, e))

    for d in DAYS:
        cur, free = START, []
        for s, e in sorted(busy[d]):
            if s - cur >= min_len:
                free.append((cur, s))
            cur = max(cur, e)
        if END - cur >= min_len:
            free.append((cur, END))
        slots = ", ".join(f"{fmt(a)}-{fmt(b)}" for a, b in free) or "none"
        print(f"{d}: {slots}")

main()
