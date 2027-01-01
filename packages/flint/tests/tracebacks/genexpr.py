def total(xs):
    return sum(100 // x for x in xs if x != 5)


print(total([1, 2, 5]))
print(total([1, 0]))
