#!/usr/bin/env python3
"""N-body simulation with the kick-drift-kick leapfrog (symplectic, 2nd order), G=1."""
import sys
from math import sqrt
import numpy as np

def load(path):
    names, rows = [], []
    with open(path) as f:
        next(f)
        for line in f:
            p = line.strip().split(",")
            if len(p) < 6:
                continue
            names.append(p[0])
            rows.append([float(v) for v in p[1:]])
    a = np.array(rows)
    return names, a[:, 0], a[:, 1:3], a[:, 3:5]

def accel(m, x):
    d = x[None, :, :] - x[:, None, :]          # d[i,j] = x_j - x_i
    r2 = (d ** 2).sum(-1)
    np.fill_diagonal(r2, 1.0)
    w = m[None, :] / (r2 * np.sqrt(r2))
    np.fill_diagonal(w, 0.0)
    return (w[:, :, None] * d).sum(1)

def energy(m, x, v):
    ke = 0.5 * (m * (v ** 2).sum(1)).sum()
    d = x[None, :, :] - x[:, None, :]
    r = np.sqrt((d ** 2).sum(-1))
    iu = np.triu_indices(len(m), 1)
    return ke - (m[:, None] * m[None, :])[iu].__truediv__(r[iu]).sum()

def acc(m, x):
    n = len(m)
    out = []
    for i in range(n):
        xi, yi = x[i]
        sx = 0.0
        sy = 0.0
        for j in range(n):
            dx = x[j][0] - xi
            dy = x[j][1] - yi
            if i == j:
                w = 0.0
            else:
                r2 = dx * dx + dy * dy
                w = m[j] / (r2 * sqrt(r2))
            if j == 0:
                sx = w * dx
                sy = w * dy
            else:
                sx += w * dx
                sy += w * dy
        out.append([sx, sy])
    return out

def simulate(m, x0, v0, steps, dt):
    n = len(m)
    half = 0.5 * dt
    x = [list(p) for p in x0]
    v = [list(p) for p in v0]
    a = acc(m, x)
    for _ in range(steps):
        for i in range(n):
            v[i][0] += half * a[i][0]
            v[i][1] += half * a[i][1]
            x[i][0] += dt * v[i][0]
            x[i][1] += dt * v[i][1]
        a = acc(m, x)
        for i in range(n):
            v[i][0] += half * a[i][0]
            v[i][1] += half * a[i][1]
    return x, v

def main(path="bodies.csv", steps=200_000, dt=1e-4):
    names, m, x, v = load(path)
    e0 = energy(m, x, v)
    xl, vl = simulate(m.tolist(), x.tolist(), v.tolist(), steps, dt)
    x = np.array(xl)
    v = np.array(vl)
    e1 = energy(m, x, v)
    print(f"steps={steps} dt={dt} (t={steps*dt:g})")
    print(f"E0={e0:.15e}  E1={e1:.15e}")
    print(f"relative energy drift |E1-E0|/|E0| = {abs((e1-e0)/e0):.3e}")
    i = names.index("Earth")
    print(f"Earth final position (AU): x={x[i,0]:.10f} y={x[i,1]:.10f}")

if __name__ == "__main__":
    main(*(sys.argv[1:2] or ["bodies.csv"]))
