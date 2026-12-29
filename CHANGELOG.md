# Changelog

All notable changes to `flintlang` and `nx-flint`. Both packages are released together with the
same version. The rule behind most entries: every observable difference from CPython is a bug
([GOVERNANCE.md](GOVERNANCE.md)).

## [0.1.0] - unreleased

The first release: `flintlang` (the compiler, `flint run` / `flint build` / `@flintlang.jit`) and
`nx-flint` (a NetworkX backend). macOS only; Python 3.10 or newer, and `clang++` at run time.

### Flint: what compiles natively

- Python syntax compiled to C++ through a cached precompiled header: functions, loops, ints, floats,
  bools, `str`, `bytes`, lists, dicts, sets, tuples, `collections.deque` / `defaultdict` / `Counter`,
  comprehensions, slicing, f-strings, `%`-formatting and `str.format`, `heapq`, `bisect`, `math`,
  and the common builtins (`FLINT.md` lists them).
- String methods: `find`/`rfind`/`index`/`count` with start and end, `partition`, `rpartition`,
  `ljust`/`rjust`/`center`, `rsplit`, `title`, `swapcase`, `isnumeric`, `isdecimal` and the
  remaining `str` methods, behaving as CPython's.
- `bytes` is its own native type; text input uses universal newlines.
- Sets: the full set algebra, using CPython's own hash table so sets of ints, floats and tuples
  iterate in CPython's order.
- `heapq` is CPython's algorithm, so the heap list's layout and the order equal keys pop in match.

### Flint: exactly CPython's answers

- **Ints and floats mix as in Python.** A variable, list element or dict value that holds an int
  at one point and a float at another (`x = 0` then `x += 0.5`, `[1, 2.5]`, `d[k] = 0` then
  `d[k] += 0.1`) keeps each value's own type: it prints `0` and later `2.0`, and `//`, `%`,
  comparisons, `sum`, `min`/`max`, sorting and hashing (`1`, `1.0` and `True` are one dict key)
  follow CPython. Only places where inference finds such a mix use the tagged number type; all
  other code is unchanged.
- Ints are exact: overflow never wraps. Past 64 bits, `flint run` reruns the program in CPython
  before any output is seen; a `flint build` binary stops with an error. `**`, `<<`, `//`, `%`,
  `int()` and `math` give Python's results and raise Python's errors.
- Floats are exact: `math` errors as Python raises them, `int / int` correctly rounded, exact int
  vs float comparisons, `round()` on the exact binary value with ties to even, `sum()` of floats
  with CPython's compensated algorithm (3.12+) and an empty sum as the int `0`.
- Format specs follow Python: a precision with no type (`f"{x:.3}"`), `_` grouping (every 4 digits
  in hex, octal and binary), the `+` and space sign flags (`-0.0` keeps its minus), `E`, `G` and
  `c` on ints, and Python's `ValueError` for specs it rejects (`f"{n:.2}"` of an int). In
  `%`-formatting, `%r` is `repr()` and `%5s` right-aligns.
- Sorting keeps `0.0` and `-0.0` in their original order, as Python's stable sort does; a sort
  that meets a NaN runs in CPython (where a NaN lands depends on timsort's exact steps).
- Reading a missing dict key raises `KeyError('key')`; a `Counter` gives 0 without storing the key,
  a `defaultdict` stores its default. `Counter` and `defaultdict` print as Python prints them.
- A variable read before it is assigned fails as in Python (the program reruns in CPython, which
  raises its own `NameError` or `UnboundLocalError`; a standalone binary raises it itself),
  instead of reading a zero.
- Values computed from an empty container's items (`sum([]) ** 0.5`) get their own types.
- A dict or set that changes size while being looped over raises Python's `RuntimeError`.
- `min()`/`max()` of nothing raise the `ValueError` text of the Python version in use.
- Non-ASCII text never reaches native strings: such literals keep their function in CPython, and
  non-ASCII input makes `flint run` rerun the program in CPython.
- An unknown keyword or an extra argument to a builtin is never ignored: that code runs in CPython.
- Lists support `<`, `<=`, `>`, `>=` with CPython's comparison rules.

### flint run, hybrid mode and the jit

- `flint run` starts Python once, and uncaught errors print exactly as Python prints them.
- Programs that cannot compile whole run in CPython with their loop-heavy functions compiled
  natively (hybrid mode); hot loops of functions that cannot compile are outlined and compiled on
  their own. `FLINT_REPORT=1` gives the real reason anything stayed in Python.
- `@flintlang.jit` compiles a function for the argument types it is called with;
  `flintlang.freeze()` keeps large read-only arguments in native form between calls.
- `flint run` remembers what compiled last time, so a restart skips the analysis; builds are
  cached in `~/.cache/flint` (`FLINT_CACHE`), and the precompiled header is rebuilt when `flint.h`
  changes.
- Compiler crashes and C++ backend rejections fall back to CPython with a one-line note, instead
  of stopping the program.
- `flint run` on a missing, unreadable, binary or non-UTF-8 file, or a directory, behaves as
  `python3` does (same message and exit code).
- `flint run` says so loudly when nothing could compile natively.

### nx-flint

- A NetworkX backend (`backend="flint"` on a call, or `nx.config.backend_priority = ["flint"]`)
  whose results are `==` NetworkX's: `betweenness_centrality` and `closeness_centrality`
  (unweighted and weighted), `triangles`, `clustering`, `average_clustering`, `transitivity`,
  `square_clustering`, `core_number`, `connected_components`, `number_connected_components`,
  `single_source_shortest_path_length` and `all_pairs_shortest_path_length`.
- On the SNAP facebook and astro-ph graphs: 27-52x faster for betweenness, closeness, clustering
  and transitivity, 6-14x for triangles, core number, square clustering and all-pairs shortest
  paths (README has the table). NetworkX's own test files for these algorithms pass with every
  graph routed to the backend (211 passed).

### Testing and tooling

- `make test`: every program in `packages/flint/tests/programs/` must print under `flint run`
  exactly what `python3` prints (`# flint: native` ones must also compile whole), plus the
  nx-flint equality tests and NetworkX's upstream tests.
- `make fuzz`: a differential fuzzer that writes random programs in the typed subset, runs them
  under `flint run` and `python3`, and saves any difference, minimized.
- Release workflow: builds both packages, checks the wheels in a fresh virtualenv, and publishes
  each with PyPI Trusted Publishing from its own environment (`pypi` and `pypi-nx-flint`).

### Project

- Apache-2.0 license, governance (the CPython rule, how decisions are made, claiming issues),
  Contributor Covenant 2.1, a private security policy, CODEOWNERS, issue forms and a pull request
  template, Dependabot for GitHub Actions.
- A project site (GitHub Pages), and a Claude Code plugin with a `flint` skill.
