#!/usr/bin/env python3
"""Suggest closest dictionary words (Levenshtein) for each typo.

Usage: python3 suggest.py [typos.txt] [dictionary.txt] [suggestions.txt]
Output lines: typo<TAB>distance<TAB>sugg1, sugg2, sugg3 (alphabetical among ties).
"""
import sys

def lev(a, b, limit):
    """Levenshtein distance, or limit+1 if it exceeds limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]

def main():
    tp, dp, op = (sys.argv[1:] + ["typos.txt", "dictionary.txt", "suggestions.txt"][len(sys.argv) - 1:])[:3]
    words = sorted({w.strip() for w in open(dp) if w.strip()})
    typos = [w.strip() for w in open(tp) if w.strip()]
    one_edit = 0
    with open(op, "w") as out:
        for t in typos:
            best, limit = [], max(len(t), 1)
            for w in words:
                d = lev(t, w, limit)
                if d < limit or (d == limit and len(best) < 3 and d <= limit):
                    if d < limit:
                        best, limit = [w], d
                    elif len(best) < 3:
                        best.append(w)
            # best holds the smallest-distance words in alphabetical order
            d = limit
            if d == 1:
                one_edit += 1
            out.write(f"{t}\t{d}\t{', '.join(best)}\n")
    print(f"{len(typos)} typos; {one_edit} had an exact one-edit fix")

main()
