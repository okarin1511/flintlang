def inv(xs):
    ys = [1.0 / x for x in xs]
    return ys


print(inv([1, 2]))
print(inv([2, 0]))
