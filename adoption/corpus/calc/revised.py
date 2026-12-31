#!/usr/bin/env python3
"""Evaluate arithmetic expressions (+ - * / parentheses) from a file, one per line.

Usage: python3 calc.py [exprs.txt]
Uses exact Fraction arithmetic and a recursive-descent parser (no eval).
"""
import re
import sys
from fractions import Fraction

TOKEN = re.compile(r"\s*(?:(\d+\.?\d*|\.\d+)|(.))")


def _first_bad(nums, ops):
    i = 0
    while i < len(ops):
        if nums[i] == "" and ops[i] not in "+-*/()":
            return i
        i += 1
    return -1


def _tokenize_slow(s):
    toks, pos = [], 0
    while pos < len(s):
        m = TOKEN.match(s, pos)
        if not m:
            break
        num, op = m.groups()
        if num is not None:
            toks.append(Fraction(num))
        elif op in "+-*/()":
            toks.append(op)
        else:
            raise ValueError(f"unexpected character {op!r}")
        pos = m.end()
    return toks


def tokenize(s):
    s = s.rstrip()
    if "\n" in s:
        return _tokenize_slow(s)
    pairs = TOKEN.findall(s)
    nums = [p[0] for p in pairs]
    ops = [p[1] for p in pairs]
    bad = _first_bad(nums, ops)
    if bad >= 0:
        raise ValueError(f"unexpected character {ops[bad]!r}")
    return [Fraction(n) if n != "" else o for n, o in pairs]


class Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        v = self.expr()
        if self.peek() is not None:
            raise ValueError("unexpected trailing input")
        return v

    def expr(self):
        v = self.term()
        while self.peek() in ("+", "-"):
            v = v + self.term() if self.next() == "+" else v - self.term()
        return v

    def term(self):
        v = self.factor()
        while self.peek() in ("*", "/"):
            if self.next() == "*":
                v = v * self.factor()
            else:
                d = self.factor()
                if d == 0:
                    raise ZeroDivisionError
                v = v / d
        return v

    def factor(self):
        tok = self.next()
        if tok == "-":
            return -self.factor()
        if tok == "+":
            return self.factor()
        if tok == "(":
            v = self.expr()
            if self.next() != ")":
                raise ValueError("missing )")
            return v
        if isinstance(tok, Fraction):
            return tok
        raise ValueError("unexpected end or token")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "exprs.txt"
    total, ok, bad = Fraction(0), 0, 0
    with open(path) as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                total += Parser(tokenize(line)).parse()
                ok += 1
            except ZeroDivisionError:
                bad += 1
                print(f"line {n}: division by zero: {line.strip()}")
            except ValueError as e:
                bad += 1
                print(f"line {n}: error ({e}): {line.strip()}")
    print(f"evaluated {ok}, failed {bad}")
    print(f"Sum: {float(total):.4f}")


if __name__ == "__main__":
    main()
