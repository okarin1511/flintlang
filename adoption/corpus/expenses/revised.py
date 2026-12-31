#!/usr/bin/env python3
"""Tiny expense tracker. Data lives in expenses.json next to this script.

Usage:
  expenses.py add AMOUNT CATEGORY [-d DATE]
  expenses.py list
  expenses.py totals
"""
import argparse
import json
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / "expenses.json"


def load():
    if not DATA_FILE.exists():
        return []
    return json.loads(DATA_FILE.read_text())


def save(items):
    DATA_FILE.write_text(json.dumps(items, indent=2) + "\n")


def cmd_add(args):
    try:
        amount = Decimal(args.amount)
    except InvalidOperation:
        sys.exit(f"Invalid amount: {args.amount}")
    if amount <= 0:
        sys.exit("Amount must be positive")
    items = load()
    items.append({
        "date": args.date or date.today().isoformat(),
        "amount": str(amount.quantize(Decimal("0.01"))),
        "category": args.category.lower(),
    })
    save(items)
    print(f"Added {amount:.2f} to {args.category.lower()}")


def cmd_list(_):
    items = load()
    if not items:
        print("No expenses yet.")
        return
    for i, e in enumerate(items, 1):
        print(f"{i:>3}  {e['date']}  {Decimal(e['amount']):>10.2f}  {e['category']}")


def cmd_totals(_):
    totals = defaultdict(Decimal)
    for e in load():
        totals[e["category"]] += Decimal(e["amount"])
    if not totals:
        print("No expenses yet.")
        return
    for cat, total in sorted(totals.items(), key=lambda kv: -kv[1]):
        print(f"{cat:<15}{total:>10.2f}")
    print(f"{'TOTAL':<15}{sum(totals.values()):>10.2f}")


def main():
    p = argparse.ArgumentParser(description="Simple expense tracker")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add an expense")
    a.add_argument("amount")
    a.add_argument("category")
    a.add_argument("-d", "--date", help="YYYY-MM-DD (default: today)")
    a.set_defaults(func=cmd_add)
    sub.add_parser("list", help="list expenses").set_defaults(func=cmd_list)
    sub.add_parser("totals", help="totals per category").set_defaults(func=cmd_totals)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
