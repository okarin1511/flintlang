# Flint

Python syntax compiled to native code. Models already write Python fluently, so Flint keeps Python's
token cost and gets C's run time. In our benchmark of Claude writing 6 tasks in each language, its Flint
used fewer output tokens than its Python (367 vs 438 median) and ran within 1.7x of the fastest language,
against Python's 12.9x.

- **Whole programs** that fit Flint's typed subset compile to one native binary (`src/flintlang/FLINT.md`
  is the language reference models are given).
- **Everything else** runs in CPython, with each loop-heavy function compiled natively on its first call
  for the argument types it actually gets (hybrid mode). Anything Flint can't do exactly (an int past
  64 bits, non-ASCII text, a function that changes what it was given) runs in Python, so answers never change.
- **Libraries** use the same machinery through `@flintlang.jit` (see `packages/nx-flint`). A big
  read-only argument passed on every call can be wrapped once in `flintlang.freeze(xs)` (an immutable
  tuple): its native form is built on the first call and reused, instead of converted each time.
- **Browsers**: `flint build --web` compiles to WebAssembly.

```
flint run app.py [args]        compile (cached) and run; hybrid when the program doesn't compile whole
flint build app.py -o app      native binary
flint build app.py --web       WebAssembly + ES module (@export functions)
flint emit app.py              the generated C++
flint init [dir]               make Claude Code write Flint in that project
```

Needs clang++ on macOS, or clang++ or g++ on Linux (`FLINT_CXX` chooses, and g++ is picked when
clang++ is missing; em++ for `--web`).
Layout: `src/flintlang/compiler.py` (parse, infer types by
unification, emit C++), `hybrid.py` (CPython fallback and `jit`), `runtime/flint.h` (containers,
strings, I/O), `runtime/flint_py.h` (CPython interop). Tests: `tests/programs/*.py` must print the
same under `flint run` as under CPython.

The browser demo: `flint build examples/web/particles.py --web -o examples/web/dist/particles.js`, then
serve `examples/web` (for example `python3 -m http.server -d examples/web`) and open it.
