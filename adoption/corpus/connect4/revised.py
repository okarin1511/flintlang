#!/usr/bin/env python3
"""Random vs. 2-ply Connect Four bots. Usage: python3 connect4.py [games] [seed]"""
import random
import sys

ROWS, COLS = 6, 7


def new_board():
    return [[0] * COLS for _ in range(ROWS)]  # row 0 is the top


def legal_moves(b):
    return [c for c in range(COLS) if b[0][c] == 0]


def drop(b, col, p):
    b = [row[:] for row in b]
    for r in range(ROWS - 1, -1, -1):
        if b[r][col] == 0:
            b[r][col] = p
            return b, r
    raise ValueError("column full")


def undo(b, col):
    b = [row[:] for row in b]
    for r in range(ROWS):
        if b[r][col] != 0:
            b[r][col] = 0
            return b
    return b


def wins_at(b, r, c, p):
    for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
        n = 1
        for s in (1, -1):
            rr, cc = r + dr * s, c + dc * s
            while 0 <= rr < ROWS and 0 <= cc < COLS and b[rr][cc] == p:
                n += 1
                rr += dr * s
                cc += dc * s
        if n >= 4:
            return True
    return False


def wins_now(b, col, p):
    """Would playing col win immediately for p?"""
    nb, r = drop(b, col, p)
    return wins_at(nb, r, col, p)


def random_bot(b, p, rng):
    return rng.choice(legal_moves(b))


def lookahead_bot(b, p, rng):
    """Win if possible, else block opponent's win, else avoid moves that let
    the opponent win immediately, else random (prefer center-ish by chance)."""
    moves = legal_moves(b)
    opp = 3 - p
    for c in moves:
        if wins_now(b, c, p):
            return c
    for c in moves:
        if wins_now(b, c, opp):
            return c
    safe = []
    for c in moves:
        nb, _ = drop(b, c, p)
        if not any(wins_now(nb, o, opp) for o in legal_moves(nb)):
            safe.append(c)
    return rng.choice(safe or moves)


def play(first, second, rng):
    """Returns 1 if first wins, 2 if second wins, 0 for a draw."""
    b = new_board()
    bots = {1: first, 2: second}
    p = 1
    for _ in range(ROWS * COLS):
        c = bots[p](b, p, rng)
        nb, r = drop(b, c, p)
        b[:] = nb
        if wins_at(b, r, c, p):
            return p
        p = 3 - p
    return 0


def main():
    games = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 12345
    rng = random.Random(seed)
    stats = {"lookahead": 0, "random": 0, "draw": 0}
    by_start = {"lookahead": [0, 0], "random": [0, 0]}  # [games, lookahead wins]
    for i in range(games):
        la_first = i % 2 == 0
        res = play(*((lookahead_bot, random_bot) if la_first else (random_bot, lookahead_bot)), rng)
        key = "lookahead" if la_first else "random"
        by_start[key][0] += 1
        if res == 0:
            stats["draw"] += 1
        elif (res == 1) == la_first:
            stats["lookahead"] += 1
            by_start[key][1] += 1
        else:
            stats["random"] += 1
    print(f"{games} games, seed {seed}, alternating starter")
    for k, v in stats.items():
        print(f"  {k:10s} {v:5d}  {100 * v / games:6.2f}%")
    for k, (g, w) in by_start.items():
        print(f"  lookahead win rate when {k} starts: {100 * w / g:.2f}% ({w}/{g})")


if __name__ == "__main__":
    main()
