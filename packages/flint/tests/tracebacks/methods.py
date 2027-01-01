class Stack:
    def __init__(self):
        self.items = []

    def pop(self):
        return self.items.pop()

    def __repr__(self):
        return "Stack(" + str(len(self.items)) + ")"


s = Stack()
s.items.append(1)
print(s, s.pop())
s.pop()
