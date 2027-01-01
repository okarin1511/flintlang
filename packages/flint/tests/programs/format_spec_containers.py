# flint: native
# flint: no-rerun
# A format spec on a list, tuple, dict, set, deque, bytes or exception raises TypeError, as object.__format__
# does; an empty spec, !s and !r format the text instead.
from collections import deque, defaultdict, Counter

xs = [1]
try:
    print(f"[{xs:>5}]")
except TypeError as e:
    print("TypeError", e)
t = (1, 2)
try:
    print(f"{t:5}")
except TypeError as e:
    print("TypeError", e)
d = {1: 2}
try:
    print("{:<4}".format(d))
except TypeError as e:
    print("TypeError", e)
s = {3}
try:
    print(f"{s:^6}")
except TypeError as e:
    print("TypeError", e)
q = deque([1])
try:
    print(f"{q:>5}")
except TypeError as e:
    print("TypeError", e)
c = Counter("ab")
try:
    print(f"{c:>3}")
except TypeError as e:
    print("TypeError", e)
dd = defaultdict(int)
try:
    print("{0:>3}".format(dd))
except TypeError as e:
    print("TypeError", e)
b = b"x"
try:
    print(f"{b:>3}")
except TypeError as e:
    print("TypeError", e)
try:
    int("z")
except ValueError as e:
    try:
        print(f"{e:>40}")
    except TypeError as e2:
        print("TypeError", e2)
n = 0
try:
    n += 1
    print(f"{[n]:x}")
    n += 1
except TypeError as e:
    print("TypeError", e, n)
print(f"{xs}|{xs:}|{xs!s:>5}|{xs!r:>5}|{t!s:<8}|{b!r:>6}|{d!s:_^10}|")
print("{}|{:}".format(xs, t))
print(f"{5!s:>3}|{2.5!s:<5}|{True!s:>6}|")
try:
    print(f"{255!s:x}")
except ValueError as e:
    print("ValueError", e)
