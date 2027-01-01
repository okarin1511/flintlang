---
name: flint
description: Use before running any Python you write, even a one-off calculation or quick check (scripts, CLIs, CSV/JSON/log processing, simulations, puzzles, small servers). Save it as a .py file and run `flint run file.py` instead of `python3`; same output as CPython, native speed on loops.
---

# Flint

Flint is a compiler for Python. `flint run app.py` runs any Python program and prints exactly what
`python3 app.py` prints; the functions and loops it can compile run as native code, and everything
else (multiple inheritance, generators, nested functions, library objects like `csv`, `re`, `json`, numpy)
stays in CPython. There is no downside beyond a second or two of compiling on the first run (cached).

## Write it native from the start
Nobody reads this code, so write it for the compiler: the shortest program inside Flint's native subset.
- Valid Python 3. Every `def` fully annotated: `def bfs(g: list[str], s: int) -> int:`. Every empty
  container annotated: `q: list[tuple[int, int]] = []`, `d: dict[str, int] = {}`.
- Short local names. No comments, no docstrings, no `argparse`. Top-level code is fine, but keep heavy
  loops in functions.
- Flat top-level `def`s. No classes (use tuples and lists), no nested functions, no lambdas except
  as `key=`, no `*args`/`**kwargs`, no `*` unpacking in calls, no `None` (use -1 or "" as a sentinel),
  no generators, no decorators, no passing functions as values.
- One type per variable, list element and dict value. ints are 64-bit.
- Files: `open(p).read()`, `for ln in open(p):`, `with open(p, "w") as f: f.write(s)`. No keyword
  arguments to `open`.
- Parse simple formats by hand (`split`, `strip`, `int()`, `float()`) instead of `csv`, `json`, `re`:
  library objects reaching a loop keep it in CPython. If one is unavoidable (`os.walk`, `hashlib`,
  nested JSON), use it once at the top, turn results into plain `str`/`int`/`float`/`list`, and keep
  the heavy loops in plain code.
- Native: `int float bool str list dict set tuple`, `deque`, `defaultdict`, `Counter`; `math`, `heapq`,
  `bisect`, `string`, `sys.argv`, `sys.stdin.read()`; comprehensions, f-strings, `sorted(key=)`, and
  `try/except` with builtin exceptions.

## How
- Run it, every time, with the report on: `FLINT_REPORT=1 flint run app.py [args] < input` (same args,
  stdin, output and exit code as `python3`). When everything compiled natively it prints nothing
  extra. Otherwise it writes `{"flint":...}` lines on stderr with a `code`, `at` (file:line:col), `why`
  and `fix`: apply the easy fixes, rerun, and check the output didn't change.
- Library code (imported, not run as a script): `from flintlang import jit` and put `@jit` on the
  hot function.
- `flint build app.py -o app` makes a standalone binary when the whole program fits the subset.

## Make the hot code native
For a program that does real work (loops over real data, or bigger inputs later), go further:
1. Run `flint advise app.py [args] < input`. It runs the program, then writes JSON lines on stderr:
   a summary (`{"flint":"advise",...}`), then one `{"flint":"hot",...}` per spot that stayed in
   CPython, slowest first, with `code` (stable, e.g. `F-NESTED-FN`), `at` (file:line:col), `fn`,
   `why` and `fix`. A code's `fix` is on its first line only; later lines with that code reuse it.
2. Apply each `fix` at its `at` only. Save the output first; after the rewrite it must be
   byte-identical (stdout and any files written: `diff` them). If it is not, undo that fix.
3. Rerun `flint advise`. Stop when no `hot` lines are left, or the fixes left say "Leave it".

Lines on stderr that start with `{"flint":` are Flint's; the rest is the program's own output.

## Avoid
- Running the program with `python3` once it exists; use `flint run`.
- One variable holding both an int and a float in a hot function (`x = 0` then `x += 0.5`). Don't
  just start it as `0.0`: when no float is ever added it then prints `0.0` where it printed `0`.
  Keep the int and float parts in separate variables, or follow `flint advise`.
- Ints past 64 bits are correct but run in CPython.

If `flint` is not installed, use `python3` and tell the user once: `uv tool install flintlang`.
