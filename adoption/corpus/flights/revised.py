#!/usr/bin/env python3
"""Cheapest route from every airport to a destination (default LHR); prints the N most expensive.
Usage: cheapest_to_lhr.py [routes.csv] [dest] [top_n]"""
import csv, heapq, sys, os
from collections import defaultdict

def route(a, dest, nxt):
    parts = [a]
    while a != dest:
        a, al = nxt[a]
        parts.append(f"({al}) {a}")
    return " -> ".join(parts)


def read_rows(path):
    with open(path, newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def solve(rows, dest, top):
    # Reverse graph: Dijkstra outward from dest over incoming edges.
    rev = defaultdict(list)
    airports = set()
    for r in rows:
        a, b, p = r["from"].strip(), r["to"].strip(), float(r["price"])
        rev[b].append((a, p, r["airline"]))
        airports.update((a, b))

    dist = {dest: 0.0}
    nxt = {}  # airport -> (next hop, airline)
    pq = [(0.0, dest)]
    while pq:
        d, u = heapq.heappop(pq)
        if d > dist[u]:
            continue
        for v, p, al in rev[u]:
            if d + p < dist.get(v, float("inf")):
                dist[v] = d + p
                nxt[v] = (u, al)
                heapq.heappush(pq, (dist[v], v))

    unreachable = sorted(airports - dist.keys())
    for a in sorted((a for a in dist if a != dest), key=lambda a: (-dist[a], a))[:top]:
        print(f"{a:6} {dist[a]:8g}  {route(a, dest, nxt)}")
    if unreachable:
        print(f"\n{len(unreachable)} airports cannot reach {dest}: {', '.join(unreachable[:20])}{'...' if len(unreachable) > 20 else ''}")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "routes.csv")
    dest = sys.argv[2] if len(sys.argv) > 2 else "LHR"
    top = int(sys.argv[3]) if len(sys.argv) > 3 else 10
    solve(read_rows(path), dest, top)


if __name__ == "__main__":
    main()
