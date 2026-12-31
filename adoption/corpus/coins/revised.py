#!/usr/bin/env python3
"""Count ways to make a target amount from US coins (default $10)."""
import sys

COINS = [1, 5, 10, 25, 50, 100]  # penny, nickel, dime, quarter, half-dollar, dollar


def count_ways(cents, coins=COINS):
    ways = [1] + [0] * cents
    for c in coins:
        for amt in range(c, cents + 1):
            ways[amt] += ways[amt - c]
    return ways[cents]


if __name__ == "__main__":
    cents = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    print(count_ways(cents))
