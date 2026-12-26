# Contributing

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
  the native compiler cannot pass by quietly running in hybrid mode.
- `test_jit.py` checks `@flintlang.jit`: native on a fitting call, CPython otherwise, same answers.

**`make test-nx-flint`**: `packages/nx-flint/tests`. Every nx-flint function must return exactly what
NetworkX returns (`==`, not approximately) on a set of varied graphs, and must actually run natively.
A new algorithm needs its graphs and calls added to `test_matches_networkx.py`.

**`make test-nx-upstream`**: NetworkX's own test files for the implemented algorithms, run with every
graph routed to the flint backend (`--backend flint --fallback-to-nx`). It currently reports 211 passed.
A new algorithm should add its NetworkX test file to the `test-nx-upstream` target in the `Makefile`.

## Adding a NetworkX algorithm

1. Write the kernel in `packages/nx-flint/src/nx_flint/kernels.py` as plain typed Python over the CSR
   arrays (`offs`, `tgts`), following NetworkX's implementation step for step so floating-point
   operations happen in the same order. Mark it `@jit`.
2. Add the wrapper to `BackendInterface` in `interface.py`, decline what it can't do exactly in
   `_unsupported`, and add the name to `FUNCTIONS` in `nx_flint/__init__.py`.
3. Add tests as above and, if it is worth showing, a row in `bench/bench.py`.

## Pull requests

Keep each pull request to one change, with the tests that cover it. Run `make test` before opening it.
