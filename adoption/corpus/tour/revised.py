"""Heuristic TSP tour for cities.csv: nearest neighbour + 2-opt/Or-opt (numpy), then Or-opt perturbation restarts.
Usage: python3 tsp.py [cities.csv] [seconds]  -> writes tour.csv, prints length."""
import sys, time, csv, numpy as np
path = sys.argv[1] if len(sys.argv) > 1 else "cities.csv"
budget = float(sys.argv[2]) if len(sys.argv) > 2 else 30
rows = list(csv.DictReader(open(path, encoding="utf-8")))
P = np.array([[float(r["x"]), float(r["y"])] for r in rows]); n = len(P)
D = np.sqrt(((P[:, None] - P[None]) ** 2).sum(-1))
K = 10
NB = np.argsort(D, axis=1)[:, 1:K+1]

def length(t): return D[t, np.roll(t, -1)].sum()

def nn():
    un = np.ones(n, bool); t = [0]; un[0] = False
    for _ in range(n-1):
        d = np.where(un, D[t[-1]], np.inf); j = int(d.argmin()); t.append(j); un[j] = False
    return np.array(t)

def two_opt(t):
    t = t.tolist(); pos = [0] * n
    for q in range(n): pos[t[q]] = q
    improved = True
    while improved:
        improved = False
        for i in range(n):
            a = t[i]; b = t[(i+1) % n]
            for c in NB[a].tolist():
                j = pos[c]; d = t[(j+1) % n]
                if c == b or d == a: continue
                if D[a, c] + D[b, d] < D[a, b] + D[c, d] - 1e-9:
                    lo, hi = sorted((i+1, j)) if i < j else sorted((j+1, i))
                    t[lo:hi+1] = t[lo:hi+1][::-1]
                    for q in range(lo, hi+1): pos[t[q]] = q
                    improved = True
                    break
    return np.array(t)

def or_opt(t):
    imp = True
    while imp:
        imp = False
        for seg in (1, 2, 3):
            i = 0
            while i < n:
                idx = [(i+k) % n for k in range(seg)]
                if i + seg >= n: break
                s = t[i:i+seg]; p = t[i-1]; nx = t[(i+seg) % n]
                rem = D[p, s[0]] + D[s[-1], nx] - D[p, nx]
                rest = np.concatenate([t[:i], t[i+seg:]]); m = len(rest)
                nxt = np.roll(rest, -1)
                c1 = D[rest, s[0]] + D[s[-1], nxt] - D[rest, nxt]
                c2 = D[rest, s[-1]] + D[s[0], nxt] - D[rest, nxt]
                k1, k2 = c1.argmin(), c2.argmin()
                if min(c1[k1], c2[k2]) < rem - 1e-9:
                    if c1[k1] <= c2[k2]: k, ss = k1, s
                    else: k, ss = k2, s[::-1]
                    t = np.concatenate([rest[:k+1], ss, rest[k+1:]]); imp = True
                i += 1
    return t

def local(t):
    while True:
        L = length(t); t = or_opt(two_opt(t))
        if length(t) > L - 1e-9: return t

t = local(nn()); best = length(t); print("initial", best, flush=True)
rng = np.random.default_rng(0); end = time.time() + budget
while time.time() < end:  # double-bridge perturbation + local search
    a, b, c = np.sort(rng.choice(np.arange(1, n), 3, replace=False))
    u = np.concatenate([t[:a], t[b:c], t[a:b], t[c:]])
    u = local(u); L = length(u)
    if L < best - 1e-9: t, best = u, L; print("improved", best, flush=True)
with open("tour.csv", "w") as f:
    f.write("city\n"); [f.write(rows[i]["city"] + "\n") for i in t]
print("final length", best)
