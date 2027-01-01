def look(d, k):
    return d[k]


def parse(s):
    try:
        return int(s)
    except ValueError:
        return look({}, s)


print(parse("12"))
print(parse("x"))
