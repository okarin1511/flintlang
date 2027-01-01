def f(x):
    return 1 // x


def g(xs):
    t = 0
    for x in xs:
        t += f(x) + xs[x]
    return t


def h():
    y = g([1, 2, 0])
    return y


print(h())
