#!/usr/bin/env python3
"""Count N-Queens solutions for N = 1..12 using bitmask backtracking."""


def solve(full, cols, d1, d2):
    if cols == full:
        return 1
    total = 0
    avail = full & ~(cols | d1 | d2)
    while avail:
        bit = avail & -avail
        avail ^= bit
        total += solve(full, cols | bit, ((d1 | bit) << 1) & full, (d2 | bit) >> 1)
    return total


def count(n):
    full = (1 << n) - 1
    return solve(full, 0, 0, 0)


if __name__ == "__main__":
    for n in range(1, 13):
        print(f"N={n:2d}: {count(n)}")
