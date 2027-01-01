def f(xs, i):
    r = 0
    try:
        r = xs[i]
    finally:
        print("done", i)
    return r


def g():
    try:
        print(f([1, 2], 1))
        print(f([1, 2], 5))
    finally:
        print("g")


g()
