"""Blackjack simulation: 6-deck shoe, reshuffle at 75% penetration.
Player: hit below 17, stand on 17+ (soft totals count as best total).
Dealer: stands on all 17s (including soft 17). No doubles/splits/surrender.
Blackjack pays 3:2; dealer peeks (player loses 1 unit to dealer BJ, push if both).
Usage: python3 blackjack_sim.py [hands] [seed]
"""
import random, sys

def total(cards):
    s = sum(cards)
    if 1 in cards and s + 10 <= 21:
        return s + 10
    return s

def fresh(base, rng):
    shoe = base[:]; rng.shuffle(shoe)
    return shoe

def main(hands=1_000_000, seed=12345):
    rng = random.Random(seed)
    base = [min(r, 10) for r in range(1, 14)] * 4 * 6
    shoe, pos, cut = [], 0, int(len(base) * 0.75)
    shoe = fresh(base, rng); pos = 0
    net = 0.0
    wins = losses = pushes = 0
    for _ in range(hands):
        if pos >= cut:
            shoe = fresh(base, rng); pos = 0
        p = [shoe[pos], shoe[pos + 2]]; d = [shoe[pos + 1], shoe[pos + 3]]; pos += 4
        pbj, dbj = total(p) == 21, total(d) == 21
        if pbj or dbj:
            r = 0.0 if (pbj and dbj) else (1.5 if pbj else -1.0)
        else:
            while total(p) < 17:
                p.append(shoe[pos]); pos += 1
            pt = total(p)
            if pt > 21:
                r = -1.0
            else:
                while total(d) < 17:
                    d.append(shoe[pos]); pos += 1
                dt = total(d)
                r = 1.0 if dt > 21 or pt > dt else (-1.0 if pt < dt else 0.0)
        net += r
        if r > 0: wins += 1
        elif r < 0: losses += 1
        else: pushes += 1
    print(f"hands={hands} seed={seed}")
    print(f"win={wins/hands:.4f} loss={losses/hands:.4f} push={pushes/hands:.4f}")
    print(f"expected return per hand: {net/hands:+.5f}")

if __name__ == "__main__":
    a = sys.argv[1:]
    main(int(a[0]) if a else 1_000_000, int(a[1]) if len(a) > 1 else 12345)
