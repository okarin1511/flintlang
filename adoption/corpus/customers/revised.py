#!/usr/bin/env python3
"""Per-country customer count, average lifetime value, and top 3 first names.

Usage: python3 country_summary.py [customers.csv]
"""
import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("customers.csv")

    counts = Counter()
    ltv_sum = defaultdict(float)
    ltv_n = Counter()
    names = defaultdict(Counter)

    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            country = (row["country"] or "").strip() or "(unknown)"
            counts[country] += 1
            parts = (row["name"] or "").split()
            if parts:
                names[country][parts[0]] += 1
            try:
                ltv_sum[country] += float(row["lifetime_value"])
                ltv_n[country] += 1
            except (TypeError, ValueError):
                pass  # missing/invalid LTV: excluded from the average

    print(f"{'Country':<20}{'Customers':>10}{'Avg LTV':>12}  Top 3 first names")
    for country, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        avg = f"{ltv_sum[country] / ltv_n[country]:,.2f}" if ltv_n[country] else "n/a"
        # ties broken alphabetically for stable output
        top = sorted(names[country].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        top_s = ", ".join(f"{nm} ({c})" for nm, c in top)
        print(f"{country:<20}{n:>10}{avg:>12}  {top_s}")


main()
