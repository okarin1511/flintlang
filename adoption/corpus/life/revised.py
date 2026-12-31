import sys
from collections import Counter

def run(path="glider_gun.txt", size=200, gens=1000):
    live = set()
    for r, line in enumerate(open(path).read().splitlines()):
        for c, ch in enumerate(line):
            if ch == "O":
                live.add((r % size, c % size))
    for _ in range(gens):
        counts = Counter(((r + dr) % size, (c + dc) % size)
                         for r, c in live
                         for dr in (-1, 0, 1) for dc in (-1, 0, 1)
                         if dr or dc)
        live = {p for p, n in counts.items() if n == 3 or (n == 2 and p in live)}
    return len(live)

if __name__ == "__main__":
    args = sys.argv[1:2] or ["glider_gun.txt"]
    print(run(args[0]))
