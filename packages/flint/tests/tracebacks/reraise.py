def f(n):
    if n == 0:
        raise ValueError("x")
    return f(n - 1)


def g():
    try:
        f(5)
    except ValueError:
        raise


g()
