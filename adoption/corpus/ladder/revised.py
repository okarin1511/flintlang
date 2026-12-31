#!/usr/bin/env python3
"""Shortest word ladder and reachable-set size. Usage: ladder.py [words] [start] [end]"""
import sys
from collections import deque

def main():
    words_file = sys.argv[1] if len(sys.argv) > 1 else "words5.txt"
    start = sys.argv[2] if len(sys.argv) > 2 else "stone"
    end = sys.argv[3] if len(sys.argv) > 3 else "money"

    words = {w.strip().lower() for w in open(words_file) if len(w.strip()) == len(start)}
    for w in (start, end):
        if w not in words:
            print(f"note: '{w}' not in {words_file}")
    words.add(start)

    buckets = {}
    for w in words:
        for i in range(len(w)):
            buckets.setdefault(w[:i] + "_" + w[i+1:], []).append(w)

    prev = {start: ""}
    q = deque([start])
    while q:
        w = q.popleft()
        for i in range(len(w)):
            for n in buckets[w[:i] + "_" + w[i+1:]]:
                if n not in prev:
                    prev[n] = w
                    q.append(n)

    print(f"Words reachable from '{start}' (including itself): {len(prev)}")
    print(f"Excluding itself: {len(prev) - 1}")
    if end in prev:
        path = []
        w = end
        while w:
            path.append(w)
            w = prev[w]
        path.reverse()
        print(f"Shortest ladder ({len(path) - 1} steps): " + " -> ".join(path))
    else:
        print(f"No ladder from '{start}' to '{end}'")


if __name__ == "__main__":
    main()
