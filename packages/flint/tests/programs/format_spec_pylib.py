# A format spec on a Python library's value goes to its own __format__, also in a function compiled natively.
import decimal


def show(n):
    x = decimal.Decimal("1.25")
    t = 0
    s = ""
    for i in range(n):
        t += i
        s = f"[{x:>9.1f}|{x:*^7}]{t}"
    return s


for k in range(200):
    r = show(1000)
print(r)
