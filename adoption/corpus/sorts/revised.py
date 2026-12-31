#!/usr/bin/env python3
"""Merge sort, quicksort, heapsort vs built-in sorted() on nums.txt.

Usage: python3 sorts.py [path/to/nums.txt]   (defaults to nums.txt beside this script)
"""
import os
import random
import sys
import time


def merge_sort(a):
    if len(a) <= 1:
        return a
    mid = len(a) // 2
    left, right = merge_sort(a[:mid]), merge_sort(a[mid:])
    out, i, j = [], 0, 0
    while i < len(left) and j < len(right):
        if left[i] <= right[j]:
            out.append(left[i]); i += 1
        else:
            out.append(right[j]); j += 1
    out.extend(left[i:])
    out.extend(right[j:])
    return out


def quicksort(a):
    """In-place, random pivot, 3-way partition (safe with duplicates);
    recurses on the smaller side so stack depth stays O(log n)."""
    a = list(a)
    stack = [(0, len(a) - 1)]
    while stack:
        lo, hi = stack.pop()
        while lo < hi:
            p = a[random.randint(lo, hi)]
            lt, i, gt = lo, lo, hi
            while i <= gt:
                if a[i] < p:
                    a[lt], a[i] = a[i], a[lt]; lt += 1; i += 1
                elif a[i] > p:
                    a[i], a[gt] = a[gt], a[i]; gt -= 1
                else:
                    i += 1
            if lt - lo < hi - gt:
                stack.append((gt + 1, hi)); hi = lt - 1
            else:
                stack.append((lo, lt - 1)); lo = gt + 1
    return a


def sift_down(a, root, end):
    item = a[root]
    while True:
        child = 2 * root + 1
        if child >= end:
            break
        if child + 1 < end and a[child + 1] > a[child]:
            child += 1
        if a[child] <= item:
            break
        a[root] = a[child]
        root = child
    a[root] = item
    return a


def heapsort(a):
    xs = list(a)
    n = len(xs)
    for start in range(n // 2 - 1, -1, -1):
        xs = sift_down(xs, start, n)
    for end in range(n - 1, 0, -1):
        xs[0], xs[end] = xs[end], xs[0]
        xs = sift_down(xs, 0, end)
    return xs


def main():
    default = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nums.txt")
    path = sys.argv[1] if len(sys.argv) > 1 else default
    with open(path) as f:
        nums = [int(x) for x in f.read().split()]
    print(f"Loaded {len(nums):,} numbers from {path}\n")

    t = time.perf_counter()
    expected = sorted(nums)
    base = time.perf_counter() - t
    print(f"{'algorithm':<12}{'time (s)':>10}{'vs built-in':>14}  correct")
    print(f"{'built-in':<12}{base:>10.4f}{'1.0x':>14}  (reference)")

    ok_all = True
    for name, fn in [("merge sort", merge_sort), ("quicksort", quicksort), ("heapsort", heapsort)]:
        t = time.perf_counter()
        result = fn(nums)
        dt = time.perf_counter() - t
        ok = result == expected
        ok_all &= ok
        print(f"{name:<12}{dt:>10.4f}{dt / base:>13.1f}x  {'OK' if ok else 'MISMATCH'}")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
