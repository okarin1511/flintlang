#!/usr/bin/env python3
"""Shortest path through a maze via BFS. Usage: python3 solve_maze.py [maze.txt]"""
import sys
from collections import deque

def find(grid, c):
    return next((r, l.index(c)) for r, l in enumerate(grid) if c in l)

def solve(path):
    grid = [l.rstrip("\n") for l in open(path) if l.strip()]
    start, end = find(grid, "S"), find(grid, "E")
    prev = {start: None}
    q = deque([start])
    while q:
        cur = q.popleft()
        if cur == end:
            steps = []
            while cur:
                steps.append(cur)
                cur = prev[cur]
            return steps[::-1]
        r, c = cur
        for n in ((r+1, c), (r-1, c), (r, c+1), (r, c-1)):
            if (n not in prev and 0 <= n[0] < len(grid)
                    and 0 <= n[1] < len(grid[n[0]]) and grid[n[0]][n[1]] != "#"):
                prev[n] = cur
                q.append(n)
    return None

if __name__ == "__main__":
    p = solve(sys.argv[1] if len(sys.argv) > 1 else "maze.txt")
    print("No path" if p is None else f"Shortest path: {len(p) - 1} steps")
