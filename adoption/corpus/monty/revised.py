#!/usr/bin/env python3
"""Monty Hall simulation: compare always-switch vs always-stay."""
import random
import sys


def goat_doors(car, pick):
    """Doors the host may open: not the player's pick, not the car."""
    return [d for d in range(3) if d != pick and d != car]


def score(car, pick, host):
    """Return (stay_wins, switch_wins) for one game."""
    switch = 0
    for d in range(3):
        if d != pick and d != host:
            switch = d
            break
    return pick == car, switch == car


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
    rng = random.Random()
    stay = switch = 0
    for _ in range(n):
        car = rng.randrange(3)
        pick = rng.randrange(3)
        host = rng.choice(goat_doors(car, pick))
        s, w = score(car, pick, host)
        stay += s
        switch += w
    print(f"Games:  {n:,}")
    print(f"Stay:   {stay:,} wins ({stay / n:.2%})")
    print(f"Switch: {switch:,} wins ({switch / n:.2%})")


if __name__ == "__main__":
    main()
