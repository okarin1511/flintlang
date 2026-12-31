#!/usr/bin/env python3
"""Print lines, words and characters (not bytes) for each file in a directory.

Usage: wc.py [directory]    (default: ./texts, relative to this script)
"""
import sys
from pathlib import Path


def count(path):
    # newline="" keeps \r\n intact so line counts match wc (number of \n).
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        text = f.read()
    return text.count("\n"), len(text.split()), len(text)


def list_files(folder):
    files = sorted(p for p in folder.iterdir() if p.is_file())
    return [str(p) for p in files], [p.name for p in files]


def report(paths, names):
    rows = []
    for i in range(len(paths)):
        lines, words, chars = count(paths[i])
        rows.append((lines, words, chars, names[i]))
    total = [sum(r[i] for r in rows) for i in range(3)]
    rows.append((total[0], total[1], total[2], "total"))
    width = max(len(str(r[i])) for r in rows for i in range(3))
    for lines, words, chars, name in rows:
        print(f"{lines:>{width}} {words:>{width}} {chars:>{width}} {name}")


def main():
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "texts"
    paths, names = list_files(folder)
    report(paths, names)


if __name__ == "__main__":
    main()
