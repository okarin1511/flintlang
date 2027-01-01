# math.prod() of no floats is its int start: the native run starts over in CPython to print 1, not 1.0.
import math

xs: list[float] = []
print(math.prod([2.5, 2.0]))
print(math.prod(xs))
