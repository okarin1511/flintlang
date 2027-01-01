def check(x):
    if x > 2:
        raise KeyError(x)
    return x


print(check(1))
check(5)
