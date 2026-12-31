#!/usr/bin/env python3
"""Exhaustive tic-tac-toe analysis: reachable positions, game outcomes, best opening."""
from functools import lru_cache

LINES = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]


def winner(b, lines):
    for a, c, d in lines:
        if b[a] != '.' and b[a] == b[c] == b[d]:
            return b[a]
    return None


def go(b, player, seen, games, lines):
    seen.add(b)
    w = winner(b, lines)
    if w or '.' not in b:
        games[w or 'draw'] += 1
        return
    for i in range(9):
        if b[i] == '.':
            go(b[:i] + player + b[i+1:], 'O' if player == 'X' else 'X', seen, games, lines)


def explore():
    """DFS over all move sequences. Returns (positions set, game counts, terminal positions)."""
    seen = set()
    games = {'X': 0, 'O': 0, 'draw': 0}
    go('.' * 9, 'X', seen, games, LINES)
    return seen, games


@lru_cache(maxsize=None)
def value(b, player):
    """Minimax value from X's view: +1 X wins, 0 draw, -1 O wins."""
    w = winner(b, LINES)
    if w:
        return 1 if w == 'X' else -1
    if '.' not in b:
        return 0
    nxt = 'O' if player == 'X' else 'X'
    vals = [value(b[:i] + player + b[i+1:], nxt) for i in range(9) if b[i] == '.']
    return max(vals) if player == 'X' else min(vals)


def main():
    seen, games = explore()
    terminal = [b for b in seen if winner(b, LINES) or '.' not in b]
    print(f"Reachable positions (incl. empty board): {len(seen)}")
    print(f"Terminal positions: {len(terminal)}")
    print(f"Total games: {sum(games.values())}")
    print(f"  X wins: {games['X']}   O wins: {games['O']}   draws: {games['draw']}")
    print("\nOpening move analysis (perfect play afterwards; 0 = draw, 1 = X wins):")
    names = ['corner', 'edge', 'corner', 'edge', 'center', 'edge', 'corner', 'edge', 'corner']
    for i in range(9):
        b = '.' * i + 'X' + '.' * (8 - i)
        # Also count how many O replies lose for O (practical chances vs. errors)
        replies = [value(b[:j] + 'O' + b[j+1:], 'X') for j in range(9) if j != i]
        wins = sum(1 for v in replies if v == 1)
        print(f"  square {i} ({names[i]:6}): value {value(b, 'O')}, "
              f"O replies that lose: {wins}/8")


if __name__ == '__main__':
    main()
