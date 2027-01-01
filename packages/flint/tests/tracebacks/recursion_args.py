def f(n):
    if n == 0:
        return 0
    return f(1 // (n - 1))


print(f(2))
