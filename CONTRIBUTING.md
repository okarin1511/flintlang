# Contributing

Thanks for helping. Three documents are binding for every contribution; please read them first:

- [GOVERNANCE.md](GOVERNANCE.md): the rule (any difference from CPython is a bug), how decisions are
  made, and what every pull request must meet.
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md): how we treat each other.
- [SECURITY.md](SECURITY.md): report vulnerabilities privately, never in a public issue.

**Claim an issue before you start.** Comment on it with how you plan to do it and wait until the
maintainer assigns it to you (it gets the `claimed` label). Unassigned work that duplicates someone
else's may be closed. Bugs are filed with the
[bug report form](https://github.com/okarin1511/flintlang/issues/new?template=bug_report.yml): a
minimal program and what `python3` and `flint run` each print.

## Setup

You need macOS or Linux with `clang++` and [uv](https://docs.astral.sh/uv/). On macOS, `clang++`
comes with the Xcode command line tools. On Linux, `g++` works too: set `FLINT_CXX=g++` to choose
it, and Flint falls back to `g++` on its own when `clang++` is not installed. CI runs the full
suite on macOS with `clang++` and on Ubuntu with both `clang++` and `g++`.

```
make setup    # creates .venv (Python 3.13 by default; PYTHON_VERSION=3.12 make setup to change)
              # and installs packages/flint and packages/nx-flint editable, plus pytest, numpy, scipy
make test     # everything below
```

Compiled code is cached in `~/.cache/flint` (override with `FLINT_CACHE`). The cache key includes the
compiler's source, so the first run after you edit `compiler.py` recompiles and is slower.

## How the tests work

`make test` runs three suites. All must pass before a change is merged.

**`make test-flint`**: `packages/flint/tests`.
- Every program in `packages/flint/tests/programs/` must print exactly the same output under
  `flint run` as under `python3`. A first line `# args: ...` gives command-line arguments, and
  `name.in` next to `name.py` is its stdin. To test a language feature or a bug fix, add a small
  program there; whether it compiles whole or runs in hybrid mode, its output must match CPython's.
  A `# flint: native` line in the leading comments also requires it to compile whole, so a test of
  the native compiler cannot pass by quietly running in hybrid mode, and `# flint: no-rerun` requires
  the native binary itself to print CPython's output, without starting over in CPython.
- `test_jit.py` checks `@flintlang.jit`: native on a fitting call, CPython otherwise, same answers.

**`make test-nx-flint`**: `packages/nx-flint/tests`. Every nx-flint function must return exactly what
NetworkX returns (`==`, not approximately) on a set of varied graphs, and must actually run natively.
A new algorithm needs its graphs and calls added to `test_matches_networkx.py`.

**`make test-nx-upstream`**: NetworkX's own test files for the implemented algorithms, run with every
graph routed to the flint backend (`--backend flint --fallback-to-nx`). It currently reports 211 passed.
A new algorithm should add its NetworkX test file to the `test-nx-upstream` target in the `Makefile`.

**`make fuzz`** (not part of `make test`): a differential fuzzer. It writes random programs in the
typed subset (numbers, strings, lists, dicts, sets, slicing, comprehensions, formatting, sorting, a plain class,
a dataclass and a small class hierarchy with overriding and super(), try/except around operations that may raise), runs
each under `flint run` and `python3`, and saves any program whose output, exit code or error differs,
minimized, in `packages/flint/tests/fuzz/found/`. It runs for 10 minutes (`FUZZ_SECONDS=...` to change
that). A difference it finds is a bug: fix it and add the minimized program under `tests/programs/`.

## Adding a NetworkX algorithm

1. Write the kernel in `packages/nx-flint/src/nx_flint/kernels.py` as plain typed Python over the CSR
   arrays (`offs`, `tgts`), following NetworkX's implementation step for step so floating-point
   operations happen in the same order. Mark it `@jit`.
2. Add the wrapper to `BackendInterface` in `interface.py`, decline what it can't do exactly in
   `_unsupported`, and add the name to `FUNCTIONS` in `nx_flint/__init__.py`.
3. Add tests as above and, if it is worth showing, a row in `bench/bench.py`.

## Pull requests

- One change per pull request, linked to its issue (`Fixes #N`), with the tests that cover it and
  nothing unrelated.
- Run `make test` before opening it; CI runs it again and must pass on a branch that is up to date
  with `main`.
- A performance change states before/after numbers: the program, the input, the machine, best of N.
- The pull request template has the checklist. The maintainer reviews every pull request
  (`.github/CODEOWNERS`), and every review conversation must be resolved before it merges.
  Merges are squash or rebase, so history stays linear.
