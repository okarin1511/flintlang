#!/usr/bin/env python3
"""All-pairs LCS lengths for a FASTA file; prints the top-N most similar pairs.

Usage: python3 lcs_pairs.py [seqs.fasta] [top_n] [matrix_out.csv]
"""
import sys


def read_fasta(path):
    names, seqs = [], []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line.startswith(">"):
                names.append(line[1:].split()[0])
                seqs.append([])
            elif line and seqs:
                seqs[-1].append(line.upper())
    return names, ["".join(s) for s in seqs]


def lcs_len(a, b):
    if len(b) > len(a):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    for ca in a:
        cur = [0]
        for j, cb in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if ca == cb else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "seqs.fasta"
    top = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    out = sys.argv[3] if len(sys.argv) > 3 else "lcs_matrix.csv"
    names, seqs = read_fasta(path)
    n = len(seqs)
    m = [[0] * n for _ in range(n)]
    for i in range(n):
        m[i][i] = len(seqs[i])
    res = []
    for i in range(n):
        for j in range(i + 1, n):
            l = lcs_len(seqs[i], seqs[j])
            m[i][j] = m[j][i] = l
            res.append((l, i, j))
    with open(out, "w") as f:
        f.write("," + ",".join(names) + "\n")
        for i in range(n):
            f.write(names[i] + "," + ",".join(map(str, m[i])) + "\n")
    print(f"{n} sequences, {len(res)} pairs; matrix written to {out}")
    res.sort(key=lambda t: (-t[0], t[1], t[2]))
    print(f"Top {top} pairs by LCS length:")
    for l, i, j in res[:top]:
        sim = l / max(len(seqs[i]), len(seqs[j]))
        print(f"  {names[i]} vs {names[j]}: LCS={l} (lens {len(seqs[i])},{len(seqs[j])}; {sim:.1%} of longer)")


if __name__ == "__main__":
    main()
