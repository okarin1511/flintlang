def order(xs):
    return sorted(xs, key=lambda v: 10 // v)


print(order([3, 1, 2]))
print(order([3, 0]))
