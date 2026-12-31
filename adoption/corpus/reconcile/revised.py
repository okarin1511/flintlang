#!/usr/bin/env python3
"""Reconcile ledger.csv (id,date,amount) against bank.csv (date,reference,amount).

Matches on ledger id == bank reference. Usage: reconcile.py [ledger.csv] [bank.csv]
"""
import csv, sys
from collections import defaultdict
from decimal import Decimal

def read_rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

def load(path, key):
    d = defaultdict(list)
    for r in read_rows(path):
        d[r[key].strip()].append(r)
    return d

def show(rows, idk):
    for k in sorted(rows):
        for r in rows[k]:
            print(f"  {k}  {r['date']}  {r['amount']}")

def main():
    ledger_path = sys.argv[1] if len(sys.argv) > 1 else "ledger.csv"
    bank_path = sys.argv[2] if len(sys.argv) > 2 else "bank.csv"

    ledger, bank = load(ledger_path, "id"), load(bank_path, "reference")

    only_l = {k: v for k, v in ledger.items() if k not in bank}
    only_b = {k: v for k, v in bank.items() if k not in ledger}
    print(f"In ledger but missing from bank ({sum(map(len, only_l.values()))}):")
    show(only_l, "id")
    print(f"\nIn bank but missing from ledger ({sum(map(len, only_b.values()))}):")
    show(only_b, "reference")

    print("\nMatched by id but amount/date differs:")
    n = 0
    for k in sorted(ledger.keys() & bank.keys()):
        l, b = ledger[k], bank[k]
        if len(l) != len(b):
            print(f"  {k}  count differs: ledger {len(l)}, bank {len(b)}"); n += 1; continue
        ls = sorted((r["date"], Decimal(r["amount"])) for r in l)
        bs = sorted((r["date"], Decimal(r["amount"])) for r in b)
        if ls != bs:
            print(f"  {k}  ledger {ls}  bank {bs}"); n += 1
    if not n: print("  none")

if __name__ == "__main__":
    main()
