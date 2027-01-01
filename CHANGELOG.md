# Changelog

All notable changes to `flintlang` and `nx-flint`. Both packages are released together with the
same version. The rule behind most entries: every observable difference from CPython is a bug
([GOVERNANCE.md](GOVERNANCE.md)).

## [Unreleased]

### Changed

- The Claude Code plugin's skill has agents write for the native subset from the first draft, and
  run every program as `FLINT_REPORT=1 flint run`, fixing what it reports. On 20 tasks (Sonnet, one
  run each), programs that compiled whole went from 9/20 with the previous skill to 15/20. All 20
  stayed correct. Agents checked the report in 20/20 runs, against 2/20 when the check was a
  separate step for programs that "do real work". The geomean speedup didn't move (1.55x to 1.53x):
  the algorithm an agent picks varies more between runs than anything the skill says.

### Added

- Native single inheritance: a class may inherit from one class of the program defined before it,
  with overriding, `super().method(...)` and `super().__init__(...)`, class constants a subclass
  redefines, `isinstance` against native classes, and `__repr__`/`__str__`/`__lt__` (and a dataclass's
  generated `__repr__`/`__eq__`) inherited as in Python. Lists, dicts and variables of base-class
  objects call each object's own method. Multiple inheritance, builtin base classes, metaclasses and
  other `super()` forms still run in CPython, with the new codes `F-MULTI-INHERIT`, `F-BUILTIN-BASE`,
  `F-METACLASS` and `F-SUPER`. On `packages/flint/examples/classes/ecosystem.py 1000` (a predator-prey
  simulation over six classes; Apple M4 Pro, Python 3.13, best of 5) `flint run` goes from 0.423s,
  when the whole program stayed in CPython, to 0.044s; python3 takes 0.465s. `make fuzz` now
  generates class hierarchies too.
- `adoption/corpus.py revise` runs the agent loop over the scoreboard corpus: `flint advise` on each
  program, then one revision by `claude -p` (Sonnet) that must keep the output identical, measured
  against the original with `measure --variant revised`. On the 57 programs, loop-bearing functions
  that run natively went from 13/119 to 35/128, whole-program native from 5 to 12, and the geomean
  speedup over the original under python3 from 1.14x to 1.37x (median unchanged at 1.00x), with all
  57 outputs identical, for $4.06 of model calls.
- Every reason Flint gives has a stable code, such as `F-INHERIT`, `F-NESTED-FN` or `F-NONASCII-INT`,
  with what it means and the fix: one ordered table, `flintlang/reasons.py` (`flint advise`'s recipes
  moved there). Tests read every FlintError raise site, every hybrid fallback and every reason a native
  run restarts in CPython for, and fail on a message with no code.
- Machine output by default when no terminal is watching: with stderr not a TTY (or `FLINT_FORMAT=json`),
  `flint run` (under `FLINT_REPORT=1`), `build`, `emit` and `advise` write each diagnostic as one compact
  JSON line on stderr, `{"flint":"fallback","code":"F-INHERIT","at":"app.py:17:1","fn":"Parser","why":"...","fix":"..."}`.
  Each line starts with `{"flint":`; a code's fix is written once per run; the run report leaves out cold
  code, as advise does. The program's own stdout and stderr are unchanged. `FLINT_FORMAT=text` keeps the
  text. `FLINT_REPORT_JSON` entries gain `code`, `at` and `py_s`.

### Changed

- `flint advise --json`: each reason's `key` and `recipe` are now `code` and `fix`, and it has an `at`.

### Fixed

- `flint run` no longer keeps a tiny native helper that costs more than it saves when its first call
  was slow ([#43](https://github.com/okarin1511/flintlang/issues/43)). The first call converts a long
  str once for every later call, and counted as native work, it kept the agent-revised `jsonparse`'s
  `skip_ws` native for 734k calls of 0.8 us against 0.19 us in Python: 0.40x of python3, now 1.0x. A
  cheap native call is now timed after its first call, median against median, and stays native only
  when it is 1.25x faster than the same call in Python; the trial ends early when Python is plainly
  slower.
- Native calls with int, float, str and bool arguments cost 110 ns in the hybrid wrapper instead of
  590 ns: once settled, they skip the signature check and the extension's own conversion turns away
  arguments that would need another signature.
- The line a hybrid fallback reason names is the source's own: a comment or a blank line in a function
  no longer shifts it.

## [0.2.1] - 2026-12-31

### Fixed

- Native iterators share their position as Python's do: after `b = a`, or with an iterator held in a
  tuple or list (a DFS keeping `(node, iter(...))` on a stack), advancing one advances it everywhere
  (#38).
- A native function called in a loop with the same long non-ASCII str converts, checks and indexes the
  text once instead of on every call. A parser over a 582 KB non-ASCII JSON file went from over 15
  minutes to 0.11 s (python3: 0.06 s) (#39).

## [0.2.0] - 2026-12-31

### Added

- `flint advise app.py [args]` runs the program as `flint run` would, then lists, slowest first, each
  function or loop that stayed in CPython: where it is, Flint's exact reason, and a rewrite recipe
  that compiles natively without changing the output (`--json` for agents, `-o FILE`). Recipes are
  one table keyed by fallback reason (`flintlang/advise.py`), with an example reason each that the
  tests check.
- The Claude Code plugin's skill and session hook tell Claude to run `flint advise` after writing a
  program that does real work, apply its fixes to the hot code, and check the output is unchanged.
- **Non-ASCII text compiles natively**, with CPython's semantics. Native strings are UTF-8 (valid,
  checked where text enters); `len`, indexing, slicing, iteration, `find` positions, widths and
  padding count code points, with a cached index for long strings, and ASCII text keeps the byte
  path. Case mapping (full mappings, final sigma) and the `is*()` methods use Unicode tables
  generated from the running Python's own str methods, checked against python3 for every code point.
  `encode`/`decode` with UTF-8, ASCII and Latin-1; non-ASCII `str` arguments in hybrid mode and `@jit`.
  Word statistics over 27 MB of multilingual text (`packages/flint/examples/unicode/words.py`, Apple
  M4 Pro, best of 5): python3 1.45 s, `flint run` before (in CPython) 1.47 s, now 0.47 s natively (3.1x).
  Still CPython, by rerun before any output: `int()`/`float()` of non-ASCII text, `chr()` of a
  surrogate, other codecs, invalid UTF-8 input, and non-ASCII text when Python's stream or file
  encoding is not UTF-8.
- `make fuzz` generates non-ASCII text, and reports programs that compiled but reran in CPython.
- `flint run` is close to python3 even when little compiles natively. A cached program starts
  without importing the compiler. Wrappers step aside for functions that stay in CPython, tiny
  native calls that are slower than Python are timed and dropped, and a program whose native code
  doesn't pay for itself runs in plain CPython next time. On the scoreboard's 57 agent-written
  programs the median went from 0.85x to 0.99x of python3 (geomean 0.87x to 1.14x).
- `adoption/SCOREBOARD.md` and `make scoreboard`: how much of 57 programs Claude wrote runs
  natively, how fast, and why the rest falls back. `FLINT_REPORT_JSON=path` writes the reasons as JSON.
- Tuples in `x in (...)` compile natively; `next(f)` on an open file is native.

### Fixed

- Under g++, tuple and dict literals evaluate their elements left to right, as Python does (C++ leaves
  a constructor's argument order unspecified, and g++ runs it right to left) (#35).
- Native code that hands a list, set, deque or dict to Python code, as an argument or stored on a
  Python object, runs in CPython. Python only gets a copy, so `random.shuffle(xs)` was lost (#36).

- `sys.stdin` keeps `\r` as it is, as Python's does (only files translate newlines).
- Source files are read as Python reads them (UTF-8, or the coding line), whatever the locale.
- `f"{-7:*=6}"` puts the fill after the sign; `'='` alignment on a str is a ValueError, and `"05"` on a
  str pads with zeros on the right, as in Python.
- `ord()` of a str of another length gives Python's message; `b[i]` out of range says "index out of
  range"; `s[::0]` raises ValueError instead of looping.
- A str position or width that may be a float runs in CPython instead of failing to compile.
- Hybrid mode: a loop that assigns a variable only on some iterations, or that ran zero times, no longer
  raises `UnboundLocalError` when the loop is outlined; the variable keeps its value from before the loop.
- `flint build` and `flint emit` on a missing file or a directory print one line, like `python3`, and
  exit 2 instead of showing a traceback (#24, by @Gagandeepkharb).
- Loop outlining no longer breaks nested functions, lambdas or `nonlocal` (NameError, or a lambda
  seeing a stale value) (#26).
- Top-level loops: every module variable they assign is kept, and in-place `+=`/`|=` on a list, set
  or dict that another name shares now stays in CPython (#34).
- A chained comparison evaluates each operand once (#29); `str.format` evaluates a reused argument
  once (#33).
- `x in [x]` for a NaN matches CPython's identity check (#30).
- Reading or writing a closed file raises CPython's error (#31).
- A function the C++ backend rejects is remembered, so it isn't rebuilt on every run (#27); a
  compiler that can't start or write temp files is never remembered as a rejection. Any unexpected
  error inside the compiler makes the function run in CPython instead of crashing.


## [0.1.1] - 2026-12-29

- **rouge-flint**, a new package: Google's rouge-score with identical scores, 14x faster on the
  CNN/DailyMail test set and 24x on arXiv for the default ROUGE set (`rouge_flint.patch()`).
- **Linux support** (#11, by @ShashankS1011): portable compiler flags and runtime header, CI on
  Ubuntu with clang++ and g++ alongside macOS, g++ chosen automatically when clang++ is missing.
- **Function arguments are evaluated left to right** on every compiler, as in Python. g++ evaluated
  them right to left, so `print(f(), g())` could call `g` first (#11).
- The Claude Code plugin installs Flint from PyPI (`uv tool install flintlang`).
- **Classes compile natively**: plain classes whose `__init__` sets their attributes, `@dataclass`
  (Python's generated `__init__`, `__repr__` and `__eq__`), methods, class constants, `__repr__`,
  `__str__`, and `__lt__` for comparisons, sorting, `min`/`max`, `heapq` and `bisect`. Instances are
  shared references, as in Python (aliasing, mutation through lists and dicts, `is`). Inheritance,
  properties, other dunders and objects as dict keys or set items run in CPython.
- **try/except compiles natively**: `except` of builtin exceptions with Python's hierarchy,
  `as e`, `else`, `finally`, `raise` of builtin exceptions and bare `raise`; uncaught, Python's last
  traceback line and exit code 1.
- `typing` and `from __future__ import annotations` imports keep a program native.
- Error messages as Python's: float division and modulo by zero, `divmod`, `list.index`/`remove`/`pop`,
  unpacking, `assert` (with or without a message), `open()` (the OSError subclass for errno),
  `next()`.
- Hybrid mode: an error from native code keeps the output printed before it, a KeyError its key and
  `sys.exit()` its code; tracebacks show the script's absolute path and no Flint frames.
- A file closes (writing what it buffered) when a `with` block returns early or raises.
- `flint run` keeps a native binary per Python version.
- `make fuzz` generates classes and try/except.

## [0.1.0] - 2026-12-29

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
