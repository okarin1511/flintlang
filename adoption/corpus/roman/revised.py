#!/usr/bin/env python3
"""Sum the canonical Roman numerals in a file (one per line) and count invalid lines.

Usage: python3 roman.py [path]   (default: roman.txt next to this script)
Pass -v to list each invalid line.
"""
import re
import sys
from pathlib import Path

CANONICAL = re.compile(r"M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})")
VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


def canonical_or_empty(lines):
    """Strip each line; keep it if it is a canonical numeral, else "" (regex stays out of the hot loop)."""
    return [t if CANONICAL.fullmatch(t) else "" for t in [line.strip() for line in lines]]


def parse(s):
    """Return the value of a canonical numeral (checked by the caller), or None if empty."""
    if not s:
        return None
    total = 0
    for ch, nxt in zip(s, s[1:] + " "):
        v = VALUES[ch]
        total += -v if VALUES.get(nxt, 0) > v else v
    return total


def main():
    args = [a for a in sys.argv[1:] if a != "-v"]
    verbose = "-v" in sys.argv[1:]
    path = Path(args[0]) if args else Path(__file__).with_name("roman.txt")
    total = valid = invalid = 0
    lines = path.read_text().splitlines()
    checked = canonical_or_empty(lines)
    for n, line in enumerate(lines, 1):
        value = parse(checked[n - 1])
        if value is None:
            invalid += 1
            if verbose:
                print(f"line {n}: invalid {line!r}")
        else:
            valid += 1
            total += value
    print(f"valid: {valid}  invalid: {invalid}  sum of valid: {total}")


if __name__ == "__main__":
    main()
