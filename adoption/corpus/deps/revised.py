#!/usr/bin/env python3
"""Detect dependency cycles and print an install order. Usage: toposort.py [deps.txt]"""
import sys
from collections import defaultdict

path = sys.argv[1] if len(sys.argv) > 1 else "deps.txt"
deps = defaultdict(set)  # a -> {b}: a depends on b
nodes = set()
for n, line in enumerate(open(path), 1):
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    parts = [p.strip() for p in line.split("->")]
    if len(parts) != 2 or not all(parts):
        sys.exit(f"{path}:{n}: bad line: {line!r}")
    a, b = parts
    deps[a].add(b)
    nodes |= {a, b}

WHITE, GREY, BLACK = 0, 1, 2
color = dict.fromkeys(nodes, WHITE)
order, cycles = [], []

def visit(root):
    color[root] = GREY
    stack = [(root, iter(sorted(deps[root])))]
    path = [root]
    while stack:
        node, it = stack[-1]
        for nxt in it:
            if color[nxt] == WHITE:
                color[nxt] = GREY
                path.append(nxt)
                stack.append((nxt, iter(sorted(deps[nxt]))))
                break
            if color[nxt] == GREY:
                cycles.append(path[path.index(nxt):] + [nxt])
        else:
            color[node] = BLACK
            order.append(node)  # dependencies are emitted before dependents
            stack.pop()
            path.pop()

for name in sorted(nodes):
    if color[name] == WHITE:
        visit(name)

if cycles:
    print(f"{len(cycles)} cycle(s) found:")
    for c in cycles:
        print("  " + " -> ".join(c))
    sys.exit(1)
print(f"No cycles. Install order ({len(order)} packages, dependencies first):")
for i, p in enumerate(order, 1):
    print(f"{i:3}. {p}")
