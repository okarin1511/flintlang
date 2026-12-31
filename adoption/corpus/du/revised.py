#!/usr/bin/env python3
"""Show directory sizes (cumulative, largest first) and the largest files.

Usage: python3 -I diskusage.py [path] [-n TOP_FILES]
Sizes are disk usage (allocated blocks); symlinks are not followed.
"""
import argparse
import os
import sys


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def walk(path, dirs, files, seen):
    total = 0
    try:
        entries = list(os.scandir(path))
    except OSError as e:
        print(f"warning: {path}: {e}", file=sys.stderr)
        return 0
    for e in entries:
        try:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                total += walk(e.path, dirs, files, seen)
            elif e.is_file(follow_symlinks=False):
                st = e.stat(follow_symlinks=False)
                if st.st_nlink > 1:
                    if (st.st_dev, st.st_ino) in seen:
                        continue
                    seen.add((st.st_dev, st.st_ino))
                size = st.st_blocks * 512
                files.append((size, e.path))
                total += size
        except OSError as err:
            print(f"warning: {e.path}: {err}", file=sys.stderr)
    dirs[path] = total
    return total


def scan(root):
    dirs, files, seen = {}, [], set()
    walk(root, dirs, files, seen)
    return dirs, files


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path", nargs="?", default="./project")
    ap.add_argument("-n", type=int, default=10, help="number of largest files")
    return ap.parse_args()


def main():
    a = parse_args()
    if not os.path.isdir(a.path):
        sys.exit(f"not a directory: {a.path}")
    dirs, files = scan(a.path)
    print(f"Directories under {a.path} (including subdirectories):")
    for p, s in sorted(dirs.items(), key=lambda x: -x[1]):
        print(f"{human(s):>10}  {p}")
    print(f"\n{a.n} largest files:")
    for s, p in sorted(files, reverse=True)[: a.n]:
        print(f"{human(s):>10}  {p}")


if __name__ == "__main__":
    main()
