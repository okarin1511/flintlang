def parse(words):
    out = []
    for w in words:
        out.append(int(w))
    return out


print(parse(["1", "2"]))
print(parse(["3", "x"]))
