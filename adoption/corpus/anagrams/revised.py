#!/usr/bin/env python3
"""Find anagram groups in a word list and show the biggest group(s).

Usage: python3 anagrams.py [words.txt]
"""
import sys
from collections import defaultdict


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "words.txt"
    groups = defaultdict(set)
    with open(path) as f:
        for line in f:
            w = line.strip().lower()
            if w:
                groups["".join(sorted(w))].add(w)

    anagrams = sorted((sorted(g) for g in groups.values() if len(g) > 1),
                      key=lambda g: (-len(g), g))
    print(f"{len(anagrams)} anagram groups")
    if not anagrams:
        return
    top = len(anagrams[0])
    print(f"\nBiggest group size: {top}")
    for g in anagrams:
        if len(g) == top:
            print("  " + ", ".join(g))
    print("\nNext 5 groups:")
    for g in [g for g in anagrams if len(g) < top][:5]:
        print(f"  ({len(g)}) " + ", ".join(g))


if __name__ == "__main__":
    main()
