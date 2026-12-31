#!/usr/bin/env python3
"""Exact distribution of the sum of the highest 3 of 6 six-sided dice."""
from collections import Counter
from fractions import Fraction
from itertools import product


def main():
    counts = Counter(sum(sorted(roll)[-3:]) for roll in product(range(1, 7), repeat=6))
    total = 6 ** 6

    print(f"{'Sum':>3}  {'Count':>6}  {'Fraction':>12}  Percent")
    for s in sorted(counts):
        p = Fraction(counts[s], total)
        print(f"{s:>3}  {counts[s]:>6}  {str(p):>12}  {float(p) * 100:.4f}%")
    assert sum(counts.values()) == total
    print(f"Total outcomes: {total}")
    print(f"Mean: {float(sum(Fraction(c * s, total) for s, c in counts.items())):.4f}")


if __name__ == "__main__":
    main()
