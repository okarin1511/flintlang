def f():
    try:
        x = [1][3]
    finally:
        y = {}["k"]


f()
