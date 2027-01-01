# flint: native
# flint: no-rerun
# math.isclose, prod, trunc, copysign, fsum and dist, with CPython's rounding and errors.
import math

print(math.isclose(1.0, 1.0000001), math.isclose(1.0, 1.000000001), math.isclose(0.0, 1e-10))
print(math.isclose(0.0, 1e-10, abs_tol=1e-9), math.isclose(100, 101, rel_tol=0.01), math.isclose(100, 102, rel_tol=0.01))
print(math.isclose(1.0, 1.1, abs_tol=0.2, rel_tol=0.0), math.isclose(5, 5), math.isclose(True, 1.0))
inf = math.inf
nan = float("nan")
print(math.isclose(inf, inf), math.isclose(inf, -inf), math.isclose(inf, 1e308), math.isclose(nan, nan))
try:
    print(math.isclose(1.0, 1.0, rel_tol=-1.0))
except ValueError as e:
    print("ValueError", e)
try:
    print(math.isclose(1.0, 2.0, abs_tol=-0.5))
except ValueError as e:
    print("ValueError", e)

print(math.prod([1, 2, 3]), math.prod([]), math.prod([2.5, 4.0]), math.prod([], start=7))
print(math.prod([1.5, 2.0], start=2), math.prod([3, 4], start=0.5), math.prod(x + 1 for x in range(10)))
print(math.prod([0.1] * 7), math.prod([True, True, False]), math.prod([2, 3], start=-1))
fl: list[float] = []
print(math.prod(fl, start=2.0), math.prod(range(1, 21)))

print(math.trunc(2.7), math.trunc(-2.7), math.trunc(5), math.trunc(True), math.trunc(-0.5), math.trunc(1e18))
try:
    print(math.trunc(inf))
except OverflowError as e:
    print("OverflowError", e)
try:
    print(math.trunc(nan))
except ValueError as e:
    print("ValueError", e)

print(math.copysign(1.0, -2.0), math.copysign(3, -0.0), math.copysign(-1, 1), math.copysign(inf, -1))
print(math.copysign(0.0, -1.0), math.copysign(nan, 1.0), math.copysign(2, True))

print(math.fsum([0.1] * 10), sum([0.1] * 10), math.fsum([]), math.fsum([1, 2, 3]))
print(math.fsum([1e100, 1.0, -1e100, 1e-100, 1e50, -1.0, -1e50]), math.fsum([1e-16, 1, 1e16]))
print(math.fsum(x / 7 for x in range(100)), math.fsum([2.0 ** 53, -0.5, -2.0 ** -54]))
print(math.fsum([inf, 1.0]), math.fsum([-inf, -inf]), math.fsum([nan, 1.0]))
try:
    print(math.fsum([inf, -inf]))
except ValueError as e:
    print("ValueError", e)
try:
    print(math.fsum([1e308, 1e308, -1e308]))
except OverflowError as e:
    print("OverflowError", e)
print(math.fsum([1e308, -1e308, 1e308]))

print(math.dist([0, 0], [3, 4]), math.dist((1.0, 2.0, 3.0), (4.0, 6.0, 8.0)), math.dist([5.5], [1.25]))
print(math.dist([], []), math.dist([1e-320, 0.0], [0.0, 1e-320]), math.dist([1e308, 1e308], [-1e308, 0.0]))
print(math.dist([inf, 0.0], [0.0, nan]), math.dist([nan, 0.0], [0.0, 1.0]), math.dist((1, 2), [2.5, 0.5]))
try:
    print(math.dist([1, 2], [1, 2, 3]))
except ValueError as e:
    print("ValueError", e)

# many values: dist and fsum must round exactly as CPython does
seed = 12345
xs: list[float] = []
for i in range(600):
    seed = (seed * 1103515245 + 12345) % 2147483648
    xs.append((seed / 2147483648.0 - 0.5) * 10.0 ** (seed % 7 - 3))
out = []
for i in range(0, 590, 7):
    out.append(repr(math.dist(xs[i:i + 3], xs[i + 3:i + 6])))
    out.append(repr(math.fsum(xs[i:i + 40])))
print(" ".join(out))
print(repr(math.fsum(xs)), repr(math.prod(xs[:30])))

# arguments are evaluated in source order, and an iterable before start=
log = []
def f(x):
    log.append(x)
    return x
print(math.isclose(f(1.0), f(1.0 + 1e-12), rel_tol=f(1e-9), abs_tol=f(0.0)), log)
print(math.copysign(f(2), f(-1.0)), math.dist([f(1), f(2)], [f(4), f(6)]), log)
print(math.prod((f(x) for x in [2, 3]), start=f(5)), log)
print(math.prod([f(2), f(3)], start=f(7)), log)
ns = [1, 2.5, 3]
print(math.prod(ns), math.fsum(ns), math.trunc(ns[1]), math.trunc(ns[0]), math.dist(ns, [0, 0, 0]))
n = 0
n += 1
m = n
m += 0.5
print(math.trunc(n), math.trunc(m), math.prod([n, m]), math.fsum(x * 0.1 for x in range(20)))
print(math.prod([], start=2.5))
