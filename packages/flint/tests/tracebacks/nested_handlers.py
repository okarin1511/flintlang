def a():
    try:
        [][1]
    except IndexError:
        try:
            {}[2]
        except KeyError:
            int("z")


a()
