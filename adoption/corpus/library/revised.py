#!/usr/bin/env python3
"""Library fines report. Usage: python3 fines.py [loans.csv] [--as-of YYYY-MM-DD]"""
import argparse, csv, sys
from collections import defaultdict
from datetime import date

LOAN_DAYS, FINE_CENTS = 21, 25

p = argparse.ArgumentParser()
p.add_argument("loans", nargs="?", default="loans.csv")
p.add_argument("--as-of", default="2026-12-01", type=date.fromisoformat)
a = p.parse_args()

def main(loans, as_of):
    fines = defaultdict(int)  # member -> cents
    bad = future = 0
    with open(loans, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            b = date.fromisoformat(r["borrowed"])
            ret = r["returned"].strip()
            end = date.fromisoformat(ret) if ret else as_of
            if ret and end < b:
                bad += 1  # return before borrow: bad record, no fine charged
            if ret and end > as_of:
                future += 1
                end = as_of
            late = (end - b).days - LOAN_DAYS
            if late > 0:
                fines[r["member"].strip()] += late * FINE_CENTS

    money = lambda c: f"${c/100:,.2f}"
    print(f"Fines as of {as_of}")
    for i, (m, c) in enumerate(sorted(fines.items(), key=lambda x: (-x[1], x[0]))[:10], 1):
        print(f"{i:>2}. {m:<25}{money(c):>10}")
    print(f"\nTotal fines owed: {money(sum(fines.values()))} ({len(fines)} members with fines)")
    if bad: print(f"Note: {bad} loans have returned < borrowed (data error); charged no fine.", file=sys.stderr)
    if future: print(f"Note: {future} returns dated after as-of; treated as of as-of date.", file=sys.stderr)


if __name__ == "__main__":
    main(a.loans, a.as_of)
