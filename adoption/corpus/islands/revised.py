#!/usr/bin/env python3
"""Count islands ('#' connected 4-way) in a map file and print the largest sizes.

Usage: python3 islands.py [map.txt] [top_n]
"""
import sys


def island_sizes(grid):
    h = len(grid)
    seen = [[False] * len(row) for row in grid]
    sizes = []
    for r in range(h):
        for c in range(len(grid[r])):
            if grid[r][c] != '#' or seen[r][c]:
                continue
            seen[r][c] = True
            stack = [(r, c)]
            size = 0
            while stack:
                y, x = stack.pop()
                size += 1
                for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                    if (0 <= ny < h and 0 <= nx < len(grid[ny])
                            and grid[ny][nx] == '#' and not seen[ny][nx]):
                        seen[ny][nx] = True
                        stack.append((ny, nx))
            sizes.append(size)
    return sorted(sizes, reverse=True)


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "map.txt"
    top = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    with open(path) as f:
        grid = [line.rstrip("\n") for line in f]
    sizes = island_sizes(grid)
    print(f"Islands: {len(sizes)}")
    print(f"Largest {top}: {sizes[:top]}")


if __name__ == "__main__":
    main()
