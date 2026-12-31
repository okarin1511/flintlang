import sys

def ways(n, steps=(1, 2, 3)):
    f = [1] + [0] * n
    for i in range(1, n + 1):
        f[i] = sum(f[i - s] for s in steps if i >= s)
    return f[n]

if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    w = ways(n)
    print(f"ways({n}) = {w}")
    print(f"digits: {len(str(w))}")
