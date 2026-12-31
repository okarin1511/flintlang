#!/usr/bin/env python3
"""Per-course grade report from a grades CSV.

Usage: python3 grades_report.py [grades.csv] [output_dir]

Percentage = total points earned / total points possible in the course.
Writes student_grades.csv, top3.csv, distribution.csv and prints a summary.
"""
import csv
import sys
from collections import defaultdict
from pathlib import Path

LETTERS = "ABCDF"


def letter(pct):
    for cutoff, grade in ((90, "A"), (80, "B"), (70, "C"), (60, "D")):
        if pct >= cutoff:
            return grade
    return "F"


def out_paths(src_arg, out_arg):
    src = Path(src_arg)
    out = Path(out_arg if out_arg is not None else src.parent)
    out.mkdir(parents=True, exist_ok=True)
    return str(out), str(out / "student_grades.csv"), str(out / "top3.csv"), str(out / "distribution.csv")


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "grades.csv"
    totals = defaultdict(lambda: [0.0, 0.0])
    with open(src, encoding="utf-8-sig", newline="") as f:
        data = [dict(r) for r in csv.DictReader(f)]
    for row in data:
        t = totals[(row["course"].strip(), row["student"].strip())]
        t[0] += float(row["score"])
        t[1] += float(row["max_score"])

    by_course = defaultdict(list)
    for (course, student), (earned, possible) in totals.items():
        if possible <= 0:
            continue
        pct = 100 * earned / possible
        by_course[course].append((student, round(pct, 2), letter(pct)))

    out, p_sg, p_tp, p_ds = out_paths(src, sys.argv[2] if len(sys.argv) > 2 else None)
    with open(p_sg, "w", encoding="utf-8", newline="") as sg, \
         open(p_tp, "w", encoding="utf-8", newline="") as tp, \
         open(p_ds, "w", encoding="utf-8", newline="") as ds:
        w_sg, w_tp, w_ds = csv.writer(sg), csv.writer(tp), csv.writer(ds)
        w_sg.writerow(["course", "student", "percentage", "letter"])
        w_tp.writerow(["course", "rank", "student", "percentage", "letter"])
        w_ds.writerow(["course", *LETTERS])
        for course in sorted(by_course):
            rows = sorted(by_course[course], key=lambda r: (-r[1], r[0]))
            for s, p, g in rows:
                w_sg.writerow([course, s, f"{p:.2f}", g])
            for i, (s, p, g) in enumerate(rows[:3], 1):
                w_tp.writerow([course, i, s, f"{p:.2f}", g])
            dist = {g: 0 for g in LETTERS}
            for _, _, g in rows:
                dist[g] += 1
            w_ds.writerow([course, *(dist[g] for g in LETTERS)])
            print(f"\n{course} ({len(rows)} students)")
            print("  Top 3: " + "; ".join(f"{s} {p:.2f}% ({g})" for s, p, g in rows[:3]))
            print("  Distribution: " + "  ".join(f"{g}={dist[g]}" for g in LETTERS))
    print(f"\nWrote student_grades.csv, top3.csv, distribution.csv to {out}")


if __name__ == "__main__":
    main()
