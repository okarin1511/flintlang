# flint: native
# An iterator is one object however many names, tuples or lists hold it: advancing it through one
# advances it for all, as in Python. A DFS that keeps (node, iterator) pairs on a stack relies on it.


def take(it):
    return next(it)


def main():
    a = iter([1, 2, 3, 4])
    b = a
    print(next(a), next(b))
    for x in a:
        print("rest", x)

    stack = [(0, iter([1, 2, 3]))]
    n, it = stack[-1]
    for x in it:
        break
    n, it = stack[-1]
    for x in it:
        print("stack", n, x)

    c = iter([10, 20, 30])
    print(take(c), take(c), next(c))

    graph = {0: [1, 2], 1: [2], 2: [0], 3: [1]}
    seen = set()
    cycles = 0
    for root in sorted(graph):
        if root in seen:
            continue
        seen.add(root)
        on_path = {root}
        todo = [(root, iter(graph[root]))]
        while todo:
            node, nbrs = todo[-1]
            advanced = False
            for nb in nbrs:
                if nb in on_path:
                    cycles += 1
                elif nb not in seen:
                    seen.add(nb)
                    on_path.add(nb)
                    todo.append((nb, iter(graph[nb])))
                    advanced = True
                    break
            if not advanced:
                on_path.discard(node)
                todo.pop()
    print("cycles", cycles)


main()
