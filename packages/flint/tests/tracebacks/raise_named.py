def check(xs):
    try:
        xs.pop()
    except IndexError as e:
        print("empty")
        raise e


check([1])
check([])
