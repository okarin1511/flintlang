# Flint

Flint is Python syntax compiled to native code. Write ordinary, idiomatic Python 3; it runs at C speed.

**Plain code is the fast code.** Loops, indexing, `dict`, `list` and string methods compile to tight
native code. Do not micro-optimise: no `bytearray` tricks, no slice-assignment sieves, no
`sys.stdin.buffer`, no binding methods to locals. Write the simplest correct program.

## Rules that differ from Python
- Every variable, list element and dict value has one type, inferred from use. `x = 0` then
  `x = "a"` is an error. Numbers mix as in Python: `x = 0` then `x += 0.5` is the int 0 before
  and a float after, and `[1, 2.5]` keeps both as they are.
- `int` is 64-bit in native code; past that, `flint run` reruns the program in CPython before any output is seen (a standalone binary stops with an error). Sets iterate in the same order as CPython's. `str` is Unicode text as in Python (UTF-8 inside; `len`, indexing and slicing count characters; `upper`, `isalpha` and the rest follow Python's Unicode tables). `int()`/`float()` of non-ASCII text, `chr()` of a surrogate and encodings other than UTF-8, ASCII and Latin-1 make `flint run` rerun the program in CPython.
- An empty `[]`, `{}` or `set()` gets its type from later use; annotate if it is never filled: `xs: list[int] = []`.
- Functions are top-level `def`s. Parameter types are inferred from the calls.
- Classes are top-level: a plain class whose `__init__` sets every attribute (attributes are the ones
  it sets), or a `@dataclass` with literal defaults. Each attribute holds one type for all instances.

## Available
- Statements: `def`, `return`, `if/elif/else`, `for`/`while` (with `else`), `break`, `continue`,
  assignment and unpacking (`a, b = b, a`), `+=` etc., `del d[k]`, `assert`, `global`,
  `with open(path) as f:` (`read`, `readline`, `readlines`, `write`, iterate lines; modes `r`, `w`, `a`),
  `try`/`except E as e`/`else`/`finally` with builtin exceptions, `raise ValueError("...")`, bare `raise`.
- Classes: methods, class constants, `__repr__`, `__str__`, `__lt__` (comparisons, sorting, heapq),
  `@dataclass` (`from dataclasses import dataclass`), `is`, instances in lists and dict values.
- Types: `int`, `float`, `bool`, `str`, `list`, `dict`, `set`, `tuple`, `collections.deque`,
  `collections.defaultdict` (factory `int`/`float`/`str`/`list`/`set`), `collections.Counter`.
- Expressions: arithmetic (`//` and `%` follow Python), comparisons (chained), `and/or/not`,
  `x if c else y`, `in`, indexing, slicing, list/set/dict comprehensions, generator expressions,
  f-strings with format specs, `%` formatting, `str.format`, `lambda` as `key=` or in `map()`.
- Builtins: `print` (`sep`, `end`), `input`, `len`, `range`, `enumerate`, `zip`, `reversed`, `sorted`
  (`key`, `reverse`), `min`, `max`, `sum`, `any`, `all`, `abs`, `map`, `int`, `float`, `str`, `bool`,
  `ord`, `chr`, `divmod`, `pow`, `round`, `iter`, `next`, `list`, `set`, `dict`.
- Methods: list `append pop extend insert sort reverse index count remove copy clear`;
  str `split rsplit strip lstrip rstrip lower upper casefold capitalize title swapcase replace join
  startswith endswith removeprefix removesuffix find rfind index rindex count partition rpartition
  ljust rjust center zfill expandtabs splitlines isalpha isdigit isalnum isspace islower isupper
  istitle isnumeric isdecimal isascii isidentifier isprintable`; dict `get(k, default) items keys
  values setdefault pop update most_common`; set `add discard remove pop update union intersection difference symmetric_difference issubset
  issuperset isdisjoint` and their `_update` forms, operators `| & - ^` (and `|=` ...) and `< <= > >=`; deque `append
  appendleft popleft pop`.
- Modules: `sys` (`sys.argv`, `sys.stdin.read()`, `sys.stdin.readline()`, `for line in sys.stdin`,
  `sys.stdout.write`, `sys.exit`), `math`, `heapq`, `bisect`, `collections`, `string`. heapq keeps the same list layout as CPython's.

## Not available
Inheritance, `@property`/`@staticmethod`, dunders other than the ones above, objects as dict keys or in
sets, user exception classes, `return`/`break`/`continue` inside `try ... finally`, generators (`yield`),
nested functions, passing functions as values, `*args`/`**kwargs`, `None` values (`return` with no
value is fine), arbitrary-precision ints.

## Tracebacks
An uncaught exception in native code prints python3's traceback: every frame with its source line
and carets, `During handling of the above exception` chains, repeated frames shortened, the colors
Python 3.13 uses on a terminal, and exit code 1. The running Python's `traceback` module renders each
frame when the program is compiled. What still differs:
- In hybrid mode a function that ran natively has no frame of its own. The traceback stops at the
  line that called it.
- An augmented assignment to a subscript whose operator can also raise (`xs[i] //= d`, `/=`, `%=`,
  `**=`, `<<=`, `>>=`): a division or shift error shows carets under `xs[i]`, where python3 shows none.
- The source lines are the file as it was compiled. python3 reads the file again when it prints,
  and a `flint build` binary shows the path the script had when it was built.

## Python libraries
Any other import (`numpy`, `pandas`, `re`, `json`, ...) runs through CPython. Its values are Python
objects: call them normally, and convert results to Flint values with `int()`, `float()` or `str()`.

## Flint's own output
With no terminal on stderr (or `FLINT_FORMAT=json`), Flint writes each of its diagnostics as one JSON line
on stderr: `{"flint":"error","code":"F-TYPE-OP","at":"app.py:3:5","why":"...","fix":"...","eg":"..."}`.
`code` is stable (the table is `flintlang/reasons.py`), `at` is file:line:col, `fix` says what to change
(on a code's first line in a run only), and `eg` is a concrete rewrite when there is one. A line from the
program never starts with `{"flint":` unless the program prints that. A fix that says "Leave it"
(F-BIGINT, F-NONASCII-INT, F-SURROGATE, ...) means the code is right as it is and runs in CPython.
`FLINT_FORMAT=text` gives the text form.
