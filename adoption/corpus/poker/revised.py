#!/usr/bin/env python3
"""Count hands won by player 1 in poker.txt (or a path given as argv[1])."""
import sys
from collections import Counter

RANKS = {r: i for i, r in enumerate("23456789TJQKA", 2)}


def score(hand, ranks_table):
    """Return a comparable tuple: (category, tiebreak ranks...)."""
    ranks = [ranks_table[c[0]] for c in hand]
    flush = len({c[1] for c in hand}) == 1
    counts = Counter(ranks)
    # Order ranks by (multiplicity, rank) descending.
    ordered = sorted(counts, key=lambda r: (counts[r], r), reverse=True)
    shape = sorted(counts.values(), reverse=True)

    uniq = sorted(set(ranks))
    straight = len(uniq) == 5 and uniq[-1] - uniq[0] == 4
    if uniq == [2, 3, 4, 5, 14]:  # wheel: A-2-3-4-5
        straight = True
        ordered = [5, 4, 3, 2, 1]

    if straight and flush:
        cat = 8
    elif shape == [4, 1]:
        cat = 7
    elif shape == [3, 2]:
        cat = 6
    elif flush:
        cat = 5
    elif straight:
        cat = 4
    elif shape == [3, 1, 1]:
        cat = 3
    elif shape == [2, 2, 1]:
        cat = 2
    elif shape == [2, 1, 1, 1]:
        cat = 1
    else:
        cat = 0
    return [cat] + ordered


def main(path, ranks_table):
    wins = 0
    with open(path) as f:
        for line in f:
            cards = line.split()
            if len(cards) != 10:
                continue
            if score(cards[:5], ranks_table) > score(cards[5:], ranks_table):
                wins += 1
    return wins


if __name__ == "__main__":
    import os
    default = os.path.join(os.path.dirname(os.path.abspath(__file__)), "poker.txt")
    print(main(sys.argv[1] if len(sys.argv) > 1 else default, RANKS))
