class P:
    def __init__(self, x):
        self.x = x

    def __repr__(self):
        return "P" + str(10 // self.x)


a = P(1)
b = P(0)
s = f"{a!r} and {b!r}"
