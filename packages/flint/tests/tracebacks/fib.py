def fib(n):
    if n < 0:
        raise ValueError("negative")
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)


print(fib(10))
print(fib(-1))
