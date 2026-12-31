#!/usr/bin/env python3
"""Daily active users (UTC) and top purchaser from a JSONL events dump.

Usage: python3 analyze_events.py [events.jsonl] [--exclude USER ...]
"""
import argparse
import json
import sys
from collections import Counter, defaultdict


def parse_line(line):
    """Return (ok, day, user, event, amount); ok is False for a malformed line."""
    try:
        e = json.loads(line)
        day, user = e["ts"][:10], e["user"]
    except (ValueError, KeyError, TypeError):
        return False, None, None, None, None
    return True, day, user, e.get("event"), e.get("amount")


def read_events(path):
    """Parse the file; return (rows, skipped) with rows as (day, user, event, amount)."""
    rows = []
    skipped = 0
    with open(path) as f:
        for line in f:
            if not line.strip():
                continue
            ok, day, user, event, amount = parse_line(line)
            if not ok:
                skipped += 1
                continue
            rows.append((day, user, event, amount))
    return rows, skipped


def plain_columns(rows):
    """Split rows into plain str/bool/float columns, or None if any value is not plain."""
    if len(rows) >= 1 << 20:
        return None
    days = []
    users = []
    buys = []
    amounts = []
    for day, user, event, amount in rows:
        if type(day) is not str or type(user) is not str:
            return None
        if event is not None and type(event) is not str:
            return None
        if amount is None:
            amt = 0.0
        elif type(amount) is float:
            amt = amount
        elif type(amount) is int and -4294967296 <= amount <= 4294967296:
            amt = float(amount)
        else:
            return None
        days.append(day)
        users.append(user)
        buys.append(event == "purchase")
        amounts.append(amt)
    return [days, users, buys, amounts]


def aggregate(days, users, buys, amounts, exclude):
    active = {}
    purchases = {}
    spend = {}
    for i in range(len(days)):
        user = users[i]
        if user in exclude:
            continue
        day = days[i]
        if day not in active:
            active[day] = set()
        active[day].add(user)
        if buys[i]:
            purchases[user] = purchases.get(user, 0) + 1
            spend[user] = spend.get(user, 0.0) + (amounts[i] or 0)
    return active, purchases, spend


def aggregate_generic(rows, exclude):
    active = defaultdict(set)
    purchases = Counter()
    spend = Counter()
    for day, user, event, amount in rows:
        if user in exclude:
            continue
        active[day].add(user)
        if event == "purchase":
            purchases[user] += 1
            spend[user] += amount or 0
    return dict(active), dict(purchases), dict(spend)


def top_purchasers(purchases):
    order = sorted([(-n, i, u) for i, (u, n) in enumerate(purchases.items())])
    return [(u, -neg) for neg, i, u in order]


def report(active, purchases, spend):
    print("Daily active users (UTC, any event counts):")
    for day in sorted(active):
        print(f"  {day}  {len(active[day])}")

    if purchases:
        top = max(purchases.values())
        print(f"\nMost purchases ({top}):")
        for u in sorted(u for u, n in purchases.items() if n == top):
            print(f"  {u}  spend={spend[u]:.2f}")
        print("Runners-up:", ", ".join(f"{u}={n}" for u, n in top_purchasers(purchases)[:6][1:]))


def run(path, exclude):
    rows, skipped = read_events(path)
    cols = plain_columns(rows)
    if cols is None:
        active, purchases, spend = aggregate_generic(rows, exclude)
    else:
        active, purchases, spend = aggregate(cols[0], cols[1], cols[2], cols[3], exclude)
    report(active, purchases, spend)
    if skipped:
        print(f"\nSkipped {skipped} malformed lines", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default="events.jsonl")
    ap.add_argument("--exclude", nargs="*", default=[], help="user ids to ignore (e.g. bots)")
    args = ap.parse_args()
    run(args.path, args.exclude)


if __name__ == "__main__":
    main()
