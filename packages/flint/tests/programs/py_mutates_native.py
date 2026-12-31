# Python code that receives a native list, set or dict may change it (random.shuffle, a callback, an
# object that keeps it): every change must show, so this code runs in CPython instead of on a copy.
import random
import types


def shuffled(seed):
    rng = random.Random(seed)
    xs = list(range(10))
    rng.shuffle(xs)
    t = 0
    for i in range(len(xs)):
        t += xs[i] * i
    return xs, t


def kept(n):
    box = types.SimpleNamespace()
    items = []
    box.items = items
    for i in range(n):
        items.append(i * i)
    return box.items


def sampled(seed):
    rng = random.Random(seed)
    pool = {"a": 1, "b": 2}
    rng.choice([pool]).update({"c": 3})
    total = 0
    for k in sorted(pool):
        total += pool[k]
    return total


print(shuffled(1))
print(kept(5))
print(sampled(2))
