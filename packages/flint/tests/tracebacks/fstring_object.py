class P:
    def __init__(self, x):
        self.x = x

    def __str__(self):
        return str(10 // self.x)


p = P(0)
print(f"value {p}")
