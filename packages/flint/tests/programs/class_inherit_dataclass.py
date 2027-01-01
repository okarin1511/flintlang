# flint: native
# flint: no-rerun
# Dataclasses in a hierarchy: fields of the dataclass bases come first, a redefined field keeps its
# place, the repr names the object's own class, == is True only between objects of one class, and a
# plain subclass keeps its dataclass base's __init__, __repr__ and __eq__.
from dataclasses import dataclass


class Shape:
    def area(self):
        raise NotImplementedError

    def report(self):
        return f"{self!r} has area {self.area()}"


@dataclass
class Rect(Shape):
    w: int
    h: int = 1

    def area(self):
        return self.w * self.h


@dataclass
class Box(Rect):
    d: int = 2
    h: int = 5

    def area(self):
        return super().area() * self.d


class Square(Rect):
    def __init__(self, s):
        super().__init__(s, s)

    def side(self):
        return self.w


class Tagged(Rect):
    pass


shapes = [Rect(2), Rect(2, 3), Box(1), Box(1, 2, 3), Square(4), Tagged(3, 4)]
for s in shapes:
    print(s, s.report(), s.area(), isinstance(s, Rect), isinstance(s, Box), isinstance(s, Square))
print(shapes)
print(Rect(2, 1) == Rect(2), Rect(1, 1) == Square(1), Square(2) == Square(2), Box(1) == Box(1, 5, 2))
print(Tagged(3, 4) == Tagged(3, 4), Tagged(3, 4) == Rect(3, 4), Rect(3, 4) != Tagged(3, 4), shapes[0] in shapes[1:])
print(sum(s.area() for s in shapes), max(shapes, key=lambda s: s.area()))
sq = Square(7)
sq.h = 2
print(sq, sq.side(), sq.area(), sorted(shapes, key=lambda s: (s.area(), s.w)))
