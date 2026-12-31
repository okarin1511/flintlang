# flint: native
# Tuple and dict literals evaluate their elements left to right, as Python does (C++ leaves a
# constructor's argument order unspecified, and g++ evaluates right to left).


def ni(tag, v):
    print("eval", tag)
    return v


def ns(tag, v):
    print("eval", tag)
    return v + ""


def main():
    t = (ni("a", 1), ni("b", 2), ni("c", 3))
    print(t)
    d = {ns("k1", "x"): ni("v1", 1), ns("k2", "y"): ni("v2", 2)}
    print(d)
    n = 5
    pair = (n, ni("after-name", 6))
    print(pair, 7 in (ni("first", 1), ni("second", 7)))


main()
