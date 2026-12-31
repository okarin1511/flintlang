import sys

def load(path):
    with open(path) as f:
        return [[int(x) for x in line.split()] for line in f if line.strip()]

def matmul(a, b):
    bt = [[r[i] for r in b] for i in range(min(len(r) for r in b))] if b else []
    return [[sum(x * y for x, y in zip(row, col)) for col in bt] for row in a]

if __name__ == "__main__":
    a_path = sys.argv[1] if len(sys.argv) > 1 else "matrix_a.txt"
    b_path = sys.argv[2] if len(sys.argv) > 2 else "matrix_b.txt"
    c = matmul(load(a_path), load(b_path))
    print("trace:", sum(c[i][i] for i in range(len(c))))
    print("sum:", sum(map(sum, c)))
