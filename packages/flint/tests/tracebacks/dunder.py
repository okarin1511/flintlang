class P:
    def __init__(self, x):
        self.x = x

    def __str__(self):
        return "P" + str(10 // self.x)


print(P(2))
print(P(0))
