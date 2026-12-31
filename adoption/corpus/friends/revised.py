#!/usr/bin/env python3
"""Friend recommendations: usage: recommend.py [friends.csv] [n_users=20] [n_recs=3]"""
import csv, sys, unicodedata
from collections import defaultdict, Counter

def norm(s):
    return unicodedata.normalize("NFC", s).strip()

def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "friends.csv"
    n_users = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    n_recs = int(sys.argv[3]) if len(sys.argv) > 3 else 3

    adj = defaultdict(set)
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            a, b = norm(row["user"]), norm(row["friend"])
            if a and b and a != b:
                adj[a].add(b); adj[b].add(a)

    for u in sorted(adj)[:n_users]:
        counts = Counter()
        for f in adj[u]:
            for c in adj[f]:
                if c != u and c not in adj[u]:
                    counts[c] += 1
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n_recs]
        print(f"{u}:")
        if not top:
            print("  (no recommendations)")
        for c, k in top:
            print(f"  {c} ({k} mutual)")

if __name__ == "__main__":
    main()
