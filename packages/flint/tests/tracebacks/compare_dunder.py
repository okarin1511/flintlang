class P:
    def __init__(self, x):
        self.x = x

    def __lt__(self, o):
        return 10 // self.x < o.x


a = P(0)
b = P(1)
print(a < b)
