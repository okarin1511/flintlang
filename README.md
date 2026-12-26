<h1 align="center">Flint</h1>

<p align="center">
  <b>Your Python, at native speed. Same code, same answers.</b>
</p>

<p align="center">
  <a href="https://github.com/okarin1511/flintlang/actions/workflows/ci.yml"><img src="https://github.com/okarin1511/flintlang/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey" alt="macOS and Linux">
  <img src="https://img.shields.io/badge/status-v0.1%2C%20early-orange" alt="v0.1">
</p>

Flint is a compiler for Python. It turns ordinary Python into native code through C++, and anything
it can't compile exactly keeps running in CPython. You don't learn a new language or add annotations,
and you never get a different answer: **any difference from what Python prints is a bug.**

The first thing built on it is **nx-flint**, a backend that makes [NetworkX](https://networkx.org)
**27–52x faster on its expensive algorithms**, with results identical to NetworkX's bit for bit.

```python
import networkx as nx

nx.closeness_centrality(G, backend="flint")   # one call
nx.config.backend_priority = ["flint"]         # or every supported call, no other changes
```

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/speedup-dark.svg">
    <img src="docs/speedup-light.svg" alt="nx-flint speedup over NetworkX: closeness 39x and 42x, betweenness 34x and 37x, clustering 52x and 27x, transitivity 49x and 27x, triangles 10x and 6x, core_number 6x and 6x, on the SNAP facebook and astro-ph graphs" width="760">
  </picture>
</p>

On the 19k-node astro-ph collaboration graph, `closeness_centrality` goes from **7 minutes to 10 seconds**.

## Why Flint

- **Python is what AI agents write best.** In our benchmark of Claude writing six CPU-heavy tasks in
  each language, it used fewer output tokens writing Flint than writing Python (367 vs 438 median), and
  the result ran within **1.7x of the fastest language**. Plain Python was **12.9x** behind.
- **Nothing to rewrite.** Flint reads Python with Python's own parser and infers the types from how
  values are used. A Flint program is a Python program.
- **Nothing breaks.** Classes, exceptions, numpy and every other library keep running in CPython.
  Flint only takes over the loops it can prove give the same result.

## How it works

```mermaid
flowchart LR
    A[your .py] --> B{fits the typed subset?}
    B -- yes --> C[one native binary]
    B -- no --> D[CPython runs it]
    D --> E[each loop-heavy function compiles natively on its first call, for the types it gets]
    E -- "an int past 64 bits, non-ASCII text, a mutated argument" --> F[that call runs in Python]
```

- **Whole programs** that fit the typed subset compile to one binary (C++ via clang++ or g++, about
  0.3s with clang++, cached).
- **Hybrid mode** handles every other program: CPython runs it, and each function with a loop is
  compiled to a CPython extension the first time it's called, specialised to the argument types it
  actually receives.
- **Libraries** mark their hot functions with `@flintlang.jit`. That's how nx-flint works: its
  [kernels](packages/nx-flint/src/nx_flint/kernels.py) are plain Python that follows NetworkX's
  algorithms step for step.
- **Browsers:** `flint build --web` compiles the same code to WebAssembly.

## Try it

You need macOS or Linux with clang++ and [uv](https://docs.astral.sh/uv/). On macOS, clang++ comes
with the Xcode command line tools. On Linux, g++ works too: set `FLINT_CXX=g++` to choose it, and
Flint falls back to g++ on its own when clang++ is not installed.

```bash
git clone https://github.com/okarin1511/flintlang && cd flintlang
make setup        # a .venv with flintlang and nx-flint installed
make test         # Flint, nx-flint, and NetworkX's own test suite on the flint backend
make bench-nx     # reproduces the chart above (downloads two SNAP graphs once)
```

Run your own code:

```bash
.venv/bin/flint run app.py                # compiles what it can, runs the rest in CPython
FLINT_REPORT=1 .venv/bin/flint run app.py # shows which functions ran natively, and why not
.venv/bin/flint build app.py -o app       # a standalone binary, if the whole program fits
.venv/bin/flint init                      # make Claude Code write Flint in this project
```

Or speed up one function in a library:

```python
from flintlang import jit

@jit
def total(xs: list[int]) -> int:
    s = 0
    for x in xs:
        s += x * x
    return s
```

## nx-flint in detail

<details>
<summary>Full benchmark table</summary>

Real graphs from [SNAP](https://snap.stanford.edu/data/), Apple M-series. Times include converting
the graph, and every row checks that the result equals NetworkX's. Timings vary by about 10% between runs.

| | facebook (4k nodes, 88k edges) | | | astro-ph (19k nodes, 198k edges) | | |
|---|---:|---:|---:|---:|---:|---:|
| | networkx | nx-flint | | networkx | nx-flint | |
| betweenness_centrality (k=300) | 3.24s | 0.095s | **34x** | 21.75s | 0.585s | **37x** |
| closeness_centrality | 15.78s | 0.403s | **39x** | 423.41s | 10.05s | **42x** |
| clustering | 0.95s | 0.018s | **52x** | 1.56s | 0.058s | **27x** |
| transitivity | 0.96s | 0.020s | **49x** | 1.58s | 0.059s | **27x** |
| triangles | 0.17s | 0.018s | 10x | 0.28s | 0.050s | 6x |
| core_number | 0.04s | 0.007s | 6x | 0.22s | 0.038s | 6x |

</details>

- **Implemented:** `betweenness_centrality`, `closeness_centrality`, `triangles`, `clustering`,
  `average_clustering`, `transitivity`, `core_number`.
- **Declined, so NetworkX runs them itself:** edge weights, multigraphs, directed clustering.
  These are still correct, just not faster.
- **Checked against NetworkX's own tests:** its test files for these algorithms pass with every graph
  routed to this backend (185 passed, `make test-nx-upstream`).

## Honest limits

- **macOS and Linux.** CI runs the full test suite on macOS with clang++ and on Ubuntu with both
  clang++ and g++. Windows is untested.
- **The compiled subset is small:** no classes, exceptions, generators or nested functions natively.
  Code that uses them runs in CPython: correct, but not faster.
- **Hybrid works per function.** One unsupported line in a big `main()` keeps that whole function in
  CPython ([#6](https://github.com/okarin1511/flintlang/issues/6)).
- **Whole-program builds still differ from Python in two places:** ints are 64-bit and strings are
  bytes. Hybrid mode and `@jit` already check for both and fall back. Closing the gap in whole-program
  builds is the current work.
- **The first call compiles,** which takes a few seconds per kernel. Builds are cached in `~/.cache/flint`.

## Contributing

Issues labelled [good first issue](https://github.com/okarin1511/flintlang/labels/good%20first%20issue)
are scoped, with acceptance tests. See [CONTRIBUTING.md](CONTRIBUTING.md). The rule for every change:
if `flint run` and `python3` print different things, that's a bug.

```
packages/flint      the compiler: compiler.py, hybrid.py, runtime/*.h, tests/, examples/
packages/nx-flint   the NetworkX backend: src/nx_flint, tests/, bench/
docs/               README assets (make_chart.py draws the chart from the table)
```

Licensed under [Apache-2.0](LICENSE).
