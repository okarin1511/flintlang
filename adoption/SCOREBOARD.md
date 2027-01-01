# Scoreboard: Flint on the Python agents actually write

Flint's claim is zero code changes, so the number that matters is how it does on code nobody wrote for it.
This corpus is 60 everyday prompts (the 20 from [RESULTS.md](RESULTS.md) plus 40 more: text processing with
real-world non-ASCII data, data wrangling with classes and dataclasses, simulations, parsers, graph search,
games, CLI tools, algorithms). Each prompt went to `claude -p` (Sonnet, Claude Code 2.1.311) in a fresh temp
directory holding seeded fixtures, with **nothing installed**: no Flint plugin, no CLAUDE.md, `flint` not on
PATH. The prompts never mention Flint, Python or speed. What came back is kept in [corpus/](corpus), one
directory per prompt: the prompt, the program, the fixtures, and the commands the agent ran it with.

`make scoreboard` replays every program under python3 and under `flint run` (no model calls) and rewrites the
tables below, so they can be rerun after each compiler change. Per program it records:

- **mode**: the whole program compiled and ran natively, or compiled but restarted in CPython (an int past
  64 bits, non-ASCII input), or ran hybrid (CPython, with loop-heavy functions and loops compiled natively).
- **why not**: the compiler's reason for keeping the program hybrid, and for each loop-bearing function
  that stayed in CPython, its reason (from `FLINT_REPORT_JSON`).
- **identical**: stdout, exit status and every file the run writes, compared byte for byte with python3,
  on the agent's fixtures and on fixtures 10x bigger. Programs whose python3 output changes from run to run
  (timings, unseeded randomness) are compared with numbers masked.
- **time**: python3 against `flint run` with its compiled code cached, on the 10x fixtures where the task's
  fixtures scale.

The corpus cost $3.92 in model calls (58 Python programs; for `primes` and `collatz` Sonnet wrote C).

## Results

<!-- scoreboard:start -->
Measured 2027-01-01: Flint `023bcbb`, Python 3.13.18, 57 programs (not measured: collatz (wrote cc, not Python); http (a server that runs until it is stopped: nothing to replay); primes (wrote cc, not Python)).

| | |
|---|---|
| whole program runs natively | **5/57 (9%)** |
| compiles whole, but the run restarts in CPython | 1/57 (2%) |
| hybrid (CPython plus native functions and loops) | 51/57 (89%) |
| loop-bearing functions that run natively (a module body with loops counts as one) | **13/119 (11%)** |
| loops outlined from hybrid functions that run natively | 5/43 (12%) |
| output identical to python3 | **57/57 (100%)** |
| speedup over python3, median / geomean | **0.99x / 1.12x** |
| programs with non-ASCII text in their input | 15: 0 native, 0 restarted in CPython for it, 15 hybrid |

Speedup is python3 time / `flint run` time with the compiled code already cached, over the recorded commands, on fixtures 10x the size the agent saw where the task's fixtures scale (the rest run as the agent ran them). Programs whose output differs are left out.

| programs | count | median | geomean |
|---|---:|---:|---:|
| all | 56 | 0.99x | 1.12x |
| compiles whole | 6 | 2.05x | 1.96x |
| hybrid | 50 | 0.98x | 1.05x |
| python3 takes 0.5 s or more | 14 | 1.00x | 1.51x |
| python3 takes under 0.5 s (startup-bound) | 42 | 0.97x | 1.02x |

### What keeps programs from compiling whole

A program can have several blockers; the compiler reports only the first one it meets, so the counts below the library row are lower bounds.

| blocker | programs | examples |
|---|---:|---|
| imports a library that runs in CPython | 42 | backtest, bank, blackjack, calc, connect4, contacts, csv, customers ... |
| `__file__` / `__doc__` module globals | 11 | csv, customers, du, expenses, flights, photos, roman, sorts ... |
| open() keyword arguments (encoding=, newline=, errors=) | 8 | cipher, contacts, friends, logs, meetings, payroll, slugs, tour |
| library values inside compiled code (results of re, json, csv, ...) | 7 | bank, dice, events, grades, lcs, library, links |
| `*` unpacking in calls (`zip(*rows)`, `main(*sys.argv[1:])`) | 5 | connect4, forest, life, matmul, orbits |
| `None` values / Optional | 3 | ladder, sudoku, toc |
| builtin types as values (argparse `type=float`, ...) | 3 | backtest, latency, ratelimit |
| lambdas outside `key=` / `map()` | 3 | invoices, maze, reconcile |
| nested functions / closures | 2 | blackjack, queens |
| class inheritance | 1 | jsonparse |
| decorators (`functools.lru_cache`, ...) | 1 | tictactoe |
| import inside a block (e.g. under `if __name__`) | 1 | poker |
| one variable holding different types | 1 | deps |
| other: bytes.join needs bytes | 1 | huffman |
| other: defaultdict factory must be int, float, str, list or set | 1 | reviews |
| other: next() of a list[int] is not in Flint v0 | 1 | monty |
| other: this runs before class Parser is defined | 1 | calc |

### Why functions stay in CPython in hybrid programs

Each loop-bearing function of a hybrid program, by the reason it did not run natively (outlined loops are not counted here).

| reason | programs | functions | example |
|---|---:|---:|---|
| module-level loops that cannot be moved out (read by functions, the stdin read twice, ...) | 22 | 22 | bank: a module-level loop that cannot be moved out of the module body |
| reads a module-level container or library object | 11 | 14 | calc: reads global TOKEN (a Pattern); only int, float, str and bool globals, and tuple |
| library values inside compiled code (results of re, json, csv, ...) | 10 | 13 | calc: try in a program that calls Python libraries is not in Flint v0 |
| argument is a library object (argparse Namespace, Random, Path, ndarray, ...) | 5 | 8 | connect4: argument 3 is a Random |
| nested functions / closures | 5 | 8 | blackjack: nested functions are not in Flint v0 |
| builtin types as values (argparse `type=float`, ...) | 5 | 5 | backtest: name float is not defined |
| native calls too quick to pay for the hybrid wrapper (timed, then run in Python) | 4 | 6 | connect4: a native call costs more than it saves (5.0 us native, 0.9 us in Python) |
| mutates a list/dict it was given | 3 | 4 | connect4: drop() changes a container it was given |
| open() keyword arguments (encoding=, newline=, errors=) | 3 | 3 | logs: open(errors=...) is not in Flint v0 |
| class methods (hybrid mode compiles top-level functions only) | 2 | 7 | calc: a class method: hybrid mode compiles top-level functions only |
| `*` unpacking in calls (`zip(*rows)`, `main(*sys.argv[1:])`) | 2 | 2 | connect4: *args unpacking is not in Flint v0 |
| falls back at run time | 2 | 2 | forest: falls back at run time (wrong number of arguments) |
| a list, set or dict handed to Python code (it would get a copy) | 1 | 1 | orbits: a list[list[float]] passed to Python code is a copy there, so a change on either |
| argument is a Counter / defaultdict / deque | 1 | 1 | huffman: argument 1 is a Counter |
| decorators (`functools.lru_cache`, ...) | 1 | 1 | tictactoe: value() is decorated |
| functions passed as values | 1 | 1 | connect4: argument 1 is a function |
| generators (`yield`, `yield from`) | 1 | 1 | logs: YieldFrom expressions are not in Flint v0 |
| lambdas outside `key=` / `map()` | 1 | 1 | maze: lambda is only allowed as key= or as the function given to map() |
| other: Slice expressions are not in Flint v0 | 1 | 1 | orbits: Slice expressions are not in Flint v0 |
| other: bytes.join needs bytes | 1 | 1 | huffman: bytes.join needs bytes |
| other: cannot loop over a int | 1 | 1 | todo: cannot loop over a int |
| other: iter() with 2 arguments is not in Flint v0 | 1 | 1 | photos: iter() with 2 arguments is not in Flint v0 |
| other: next() of a list[int] is not in Flint v0 | 1 | 1 | monty: next() of a list[int] is not in Flint v0 |

### Libraries the programs import

`csv` 12, `pathlib` 11, `argparse` 10, `re` 10, `os` 7, `random` 5, `datetime` 4, `decimal` 4, `json` 4, `numpy` 3, `unicodedata` 3, `fractions` 2, `hashlib` 2, `itertools` 2, `time` 2, `functools` 1, `shlex` 1, `struct` 1, `urllib` 1.

### Every program

| program | mode | first blocker | functions native | identical | python3 | flint | speedup |
|---|---|---|---:|---|---:|---:|---:|
| anagrams | native |  | 1/1 | yes | 0.45s (x10) | 0.21s | 2.13x |
| backtest | hybrid | name float is not defined | 0/1 | yes | 0.03s (x10) | 0.03s | 0.96x |
| bank | hybrid | a Python value meets a Flint float | 0/1 | yes | 0.10s | 0.10s | 0.97x |
| blackjack | hybrid | nested functions are not in Flint v0 | 0/1 | yes | 1.24s | 1.23s | 1.01x |
| calc | hybrid | this runs before class Parser is defined | 0/4 | yes | 17.82s (x10) | 17.83s | 1.00x |
| cipher | hybrid | open(encoding=...) is not in Flint v0 | 1/2 | yes | 0.28s (x10) | 0.15s | 1.86x |
| coins | native |  | 1/1 | yes | 0.02s | 0.03s | 0.84x |
| connect4 | hybrid | *args unpacking is not in Flint v0 | 0/8 | yes | 1.10s | 1.10s | 1.00x |
| contacts | hybrid | open(newline=...) is not in Flint v0 | 0/2 | yes | 0.03s (x10) | 0.03s | 0.99x |
| csv | hybrid | name __file__ is not defined | 0/1 | yes | 0.11s (x10) | 0.12s | 0.94x |
| customers | hybrid | name __file__ is not defined | 0/1 | yes | 0.30s (x10) | 0.30s | 0.99x |
| deps | hybrid | type mismatch: int vs str | 0/2 | yes | 0.01s | 0.01s | 0.87x |
| dice | hybrid | sorted() of a Python value is not in Flint v0 | 0/1 | yes | 0.02s | 0.02s | 0.96x |
| du | hybrid | name __doc__ is not defined | 0/4 | yes | 0.07s (x10) | 0.07s | 1.01x |
| epidemic | hybrid | imports numpy | 0/1 | yes | 0.29s | 0.29s | 1.00x |
| events | hybrid | a Python value meets a Flint str | 0/1 | yes | 0.24s (x10) | 0.25s | 0.97x |
| expenses | hybrid | name __file__ is not defined | 0/2 | yes | 0.12s | 0.13s | 0.92x |
| flights | hybrid | name __file__ is not defined | 0/2 | yes | 0.04s (x10) | 0.04s | 0.94x |
| forest | hybrid | *args unpacking is not in Flint v0 | 0/1 | yes | 0.01s | 0.02s | 0.70x |
| friends | hybrid | open(encoding=...) is not in Flint v0 | 0/1 | yes | 0.02s (x10) | 0.02s | 0.92x |
| grades | hybrid | a Python value meets a Flint str | 0/2 | yes | 0.04s (x10) | 0.04s | 0.98x |
| huffman | hybrid | bytes.join needs bytes | 0/4 | yes | 3.65s (x10) | 3.75s | 0.97x |
| invoices | hybrid | lambda is only allowed as key= or as the function given to map() | 0/1 | yes | 0.88s (x10) | 0.99s | 0.88x |
| islands | native |  | 2/2 | yes | 0.04s | 0.02s | 1.96x |
| jsonparse | hybrid | class inheritance is not in Flint v0 | 0/6 | yes | 0.38s (x10) | 0.38s | 0.99x |
| ladder | hybrid | type mismatch: none vs str | 0/1 | yes | 0.03s | 0.03s | 0.92x |
| latency | hybrid | name int is not defined | 0/1 | yes | 1.00s (x10) | 1.05s | 0.95x |
| lcs | hybrid | cannot unpack a py | 2/3 | yes | 18.77s | 1.27s | 14.81x |
| library | hybrid | a Python value meets a Flint str | 0/1 | yes | 0.46s (x10) | 0.45s | 1.03x |
| life | hybrid | *args unpacking is not in Flint v0 | 0/1 | yes | 0.11s | 0.06s | 1.95x |
| links | hybrid | sorted() of a Python value is not in Flint v0 | 0/1 | yes | 0.02s | 0.02s | 0.90x |
| logs | hybrid | open(errors=...) is not in Flint v0 | 0/2 | yes | 0.38s (x10) | 0.36s | 1.05x |
| matmul | hybrid | *args unpacking is not in Flint v0 | 1/3 | yes | 0.46s | 0.47s | 0.97x |
| maze | hybrid | lambda is only allowed as key= or as the function given to map() | 0/1 | yes | 0.02s | 0.02s | 0.98x |
| median | native |  | 1/1 | yes | 0.70s (x10) | 0.18s | 4.00x |
| meetings | hybrid | open(encoding=...) is not in Flint v0 | 0/1 | yes | 0.02s | 0.02s | 0.89x |
| monty | hybrid | next() of a list[int] is not in Flint v0 | 0/2 | yes | 0.76s | 0.72s | 1.05x |
| orbits | hybrid | *args unpacking is not in Flint v0 | 0/2 | yes | 1.58s | 1.60s | 0.99x |
| payroll | hybrid | open(encoding=...) is not in Flint v0 | 0/1 | yes | 0.46s (x10) | 0.46s | 1.00x |
| photos | hybrid | name __doc__ is not defined | 0/4 | yes | 0.02s | 0.02s | 0.93x |
| poker | hybrid | name os is not defined | 0/3 | yes | 0.67s (x10) | 0.67s | 1.00x |
| queens | hybrid | nested functions are not in Flint v0 | 0/3 | yes | 0.17s | 0.17s | 1.00x |
| ratelimit | hybrid | name float is not defined | 0/1 | yes | 0.33s (x10) | 0.31s | 1.09x |
| reconcile | hybrid | map() takes int, float, str, a lambda or a top-level def | 1/3 | yes | 0.03s (x10) | 0.03s | 0.95x |
| reviews | hybrid | defaultdict factory must be int, float, str, list or set | 0/1 | yes | 0.29s (x10) | 0.29s | 0.99x |
| roman | hybrid | name __file__ is not defined | 0/2 | yes | 0.68s (x10) | 0.68s | 0.99x |
| slugs | hybrid | open(encoding=...) is not in Flint v0 | 0/2 | yes | 0.21s (x10) | 0.22s | 0.97x |
| sorts | hybrid | name __file__ is not defined | 1/5 | yes | 12.43s (x10) | 10.00s | 1.24x |
| spell | native |  | 2/2 | yes | 12.31s | 2.51s | 4.91x |
| stairs | native, reran in CPython | restarts: an int outgrew 64 bits | 0/1 | yes | 0.01s | 0.01s | 0.82x |
| sudoku | hybrid | type mismatch: none vs int | 0/3 | yes | 0.34s (x10) | 0.34s | 0.99x |
| tictactoe | hybrid | the only decorator is @export (from js import export) | 0/4 | yes | 0.32s | 0.32s | 0.99x |
| toc | hybrid | a Python value meets a Flint none | 0/2 | yes | 0.05s (x10) | 0.06s | 0.95x |
| todo | hybrid | name __file__ is not defined | 0/2 | yes | 0.15s | 0.17s | 0.89x |
| tour | hybrid | open(encoding=...) is not in Flint v0 | 0/5 | yes | 6.15s | 6.15s |  |
| wc | hybrid | name __file__ is not defined | 0/1 | yes | 0.09s (x10) | 0.10s | 0.94x |
| words | hybrid | name __doc__ is not defined | 0/1 | yes | 0.40s (x10) | 0.40s | 1.02x |
<!-- scoreboard:end -->

## The agent loop: `flint advise`, then one revision

"Zero code changes" is a human constraint; an agent can rewrite its own code for free. So the other way to
raise these numbers is to tell the agent what to change. `flint advise` runs a program and lists, slowest first,
each function or loop that stayed in CPython, with Flint's reason and a rewrite recipe that keeps the output
identical. Here every corpus program went through that loop once: `corpus.py revise` ran `flint advise` on the
program's own fixtures and gave the report to `claude -p` (Sonnet) with the program, asking it to apply the
fixes without changing what the program prints or writes (programs with no hot code in CPython were left as
they are). `corpus.py measure --variant revised` then measured each `revised.py` like the original, and checked
its output, under python3 and under `flint run`, against the original program's under python3 on the agent's
fixtures and the 10x ones. Any difference counts as a failure of the loop. The advice each program got is in
`corpus/<task>/advice.txt`.

<!-- revise:start -->
Measured 2027-01-01: Flint `023bcbb`, Python 3.13.18, 57 programs; revisions by `claude -p` (sonnet), $4.06 in model calls, plus 2 whose cost `claude -p` did not report (at most $0.30 each).

| | before (as the agent wrote it) | after `flint advise` and one revision |
|---|---|---|
| programs given advice to act on | | 47/57 (the rest had no hot code in CPython) |
| programs the agent changed | | 47/57 |
| whole program runs natively | 5/57 (9%) | 12/57 (21%) |
| loop-bearing functions that run natively | **13/119 (11%)** | **33/128 (26%)** |
| output identical to the original program's (python3 and `flint run`, agent's and 10x fixtures) | 57/57 (100%) | **57/57 (100%)** |
| speedup, `flint run` over python3 of the same program, median / geomean | 0.99x / 1.12x | 0.99x / 1.34x |
| speedup, revised under `flint run` over the original under python3 | | **1.00x / 1.39x** |

Speedups are over the 56 programs timed in both (output identical, no fixed-time budget). A revision whose output differs from the original's, under python3 or under `flint run`, is a failure of the loop and is left out of them.

| program | advice (hot spots, by recipe) | changed | functions native | python3 | flint before | flint after | speedup before | after |
|---|---|---|---:|---:|---:|---:|---:|---:|
| anagrams | no hot code to rewrite | no | 1/1 -> 1/1 | 0.45s | 0.21s | 0.24s | 2.13x | 1.89x |
| backtest | builtin-as-value | yes | 0/1 -> 1/2 | 0.03s | 0.03s | 0.03s | 0.96x | 0.89x |
| bank | module-loop | yes | 0/1 -> 0/1 | 0.10s | 0.10s | 0.08s | 0.97x | 1.22x |
| blackjack | nested-function | yes | 0/1 -> 0/1 | 1.24s | 1.23s | 1.27s | 1.01x | 0.98x |
| calc | class-method, global-library, class-method | yes | 0/4 -> 0/5 | 18.88s | 17.83s | 18.43s | 1.00x | 1.02x |
| cipher | global-container, open-kwargs | yes | 1/2 -> 2/2 | 0.28s | 0.15s | 0.09s | 1.86x | 3.14x |
| coins | no hot code to rewrite | no | 1/1 -> 1/1 | 0.02s | 0.03s | 0.03s | 0.84x | 0.90x |
| connect4 | quick-call, random-arg, mutates-arg, mutates-arg | yes | 0/8 -> 0/7 | 1.12s | 1.10s | 1.18s | 1.00x | 0.94x |
| contacts | module-loop | yes | 0/2 -> 0/2 | 0.03s | 0.03s | 0.03s | 0.99x | 0.96x |
| csv | library-values | yes | 0/1 -> 0/3 | 0.11s | 0.12s | 0.13s | 0.94x | 0.88x |
| customers | module-loop | yes | 0/1 -> 0/1 | 0.30s | 0.30s | 0.27s | 0.99x | 1.10x |
| deps | mixed-types | yes | 0/2 -> 2/2 | 0.01s | 0.01s | 0.02s | 0.87x | 0.73x |
| dice | module-loop | yes | 0/1 -> 0/1 | 0.02s | 0.02s | 0.03s | 0.96x | 0.94x |
| du | nested-function, builtin-as-value | yes | 0/4 -> 0/3 | 0.07s | 0.07s | 0.07s | 1.01x | 1.00x |
| epidemic | module-loop | yes | 0/1 -> 0/1 | 0.30s | 0.29s | 0.30s | 1.00x | 1.00x |
| events | library-values | yes | 0/1 -> 1/4 | 0.25s | 0.25s | 0.33s | 0.97x | 0.77x |
| expenses | no hot code to rewrite | no | 0/2 -> 0/2 | 0.12s | 0.13s | 0.13s | 0.92x | 0.94x |
| flights | module-loop | yes | 0/2 -> 1/3 | 0.04s | 0.04s | 0.05s | 0.94x | 0.83x |
| forest | collection-arg, star-args | yes | 0/1 -> 1/1 | 0.01s | 0.02s | 0.02s | 0.70x | 0.92x |
| friends | module-loop | yes | 0/1 -> 0/1 | 0.02s | 0.02s | 0.02s | 0.92x | 0.95x |
| grades | library-values | yes | 0/2 -> 0/2 | 0.04s | 0.04s | 0.05s | 0.98x | 0.91x |
| huffman | bytearray-arg, other | yes | 0/4 -> 0/4 | 3.75s | 3.75s | 4.15s | 0.97x | 0.90x |
| invoices | module-loop | yes | 0/1 -> 0/1 | 0.92s | 0.99s | 0.50s | 0.88x | 1.84x |
| islands | no hot code to rewrite | no | 2/2 -> 2/2 | 0.04s | 0.02s | 0.02s | 1.96x | 2.38x |
| jsonparse | class-method, class-method, class-method, class-method | yes | 0/6 -> 0/6 | 0.38s | 0.38s | 0.33s | 0.99x | 1.15x |
| ladder | module-loop, none | yes | 0/1 -> 1/1 | 0.03s | 0.03s | 0.02s | 0.92x | 1.27x |
| latency | builtin-as-value, mutates-arg | yes | 0/1 -> 1/2 | 1.04s | 1.05s | 0.68s | 0.95x | 1.53x |
| lcs | library-values | yes | 2/3 -> 3/3 | 18.48s | 1.27s | 1.27s | 14.81x | 14.57x |
| library | module-loop | yes | 0/1 -> 0/1 | 0.45s | 0.45s | 0.42s | 1.03x | 1.08x |
| life | star-args | yes | 0/1 -> 1/1 | 0.11s | 0.06s | 0.05s | 1.95x | 2.27x |
| links | module-loop | yes | 0/1 -> 0/1 | 0.02s | 0.02s | 0.02s | 0.90x | 0.95x |
| logs | open-kwargs | yes | 0/2 -> 0/2 | 0.38s | 0.36s | 0.37s | 1.05x | 1.04x |
| matmul | star-args, star-args | yes | 1/3 -> 2/3 | 0.46s | 0.47s | 0.04s | 0.97x | 12.52x |
| maze | lambda, lambda | yes | 0/1 -> 0/2 | 0.02s | 0.02s | 0.02s | 0.98x | 0.91x |
| median | no hot code to rewrite | no | 1/1 -> 1/1 | 0.70s | 0.18s | 0.18s | 4.00x | 3.88x |
| meetings | no hot code to rewrite | no | 0/1 -> 0/1 | 0.02s | 0.02s | 0.02s | 0.89x | 0.90x |
| monty | random-arg, random-arg | yes | 0/2 -> 0/3 | 0.76s | 0.72s | 0.65s | 1.05x | 1.17x |
| orbits | ndarray-arg | yes | 0/2 -> 1/2 | 1.61s | 1.60s | 0.09s | 0.99x | 17.38x |
| payroll | module-loop | yes | 0/1 -> 0/1 | 0.46s | 0.46s | 0.46s | 1.00x | 1.01x |
| photos | no hot code to rewrite | no | 0/4 -> 0/4 | 0.02s | 0.02s | 0.02s | 0.93x | 0.92x |
| poker | global-container, global-container | yes | 0/3 -> 1/2 | 0.69s | 0.67s | 0.46s | 1.00x | 1.50x |
| queens | nested-function, nested-function | yes | 0/3 -> 2/2 | 0.17s | 0.17s | 0.03s | 1.00x | 6.52x |
| ratelimit | module-loop | yes | 0/1 -> 0/3 | 0.32s | 0.31s | 0.25s | 1.09x | 1.28x |
| reconcile | module-loop, open-kwargs | yes | 1/3 -> 1/3 | 0.03s | 0.03s | 0.03s | 0.95x | 0.97x |
| reviews | module-loop | yes | 0/1 -> 0/1 | 0.30s | 0.29s | 0.28s | 0.99x | 1.05x |
| roman | global-library, path-arg | yes | 0/2 -> 0/3 | 0.71s | 0.68s | 0.69s | 0.99x | 1.03x |
| slugs | global-container, empty-arg | yes | 0/2 -> 0/2 | 0.23s | 0.22s | 0.23s | 0.97x | 0.96x |
| sorts | mutates-arg, nested-function, library-values, mutates-arg | yes | 1/5 -> 2/4 | 13.44s | 10.00s | 5.11s | 1.24x | 2.63x |
| spell | no hot code to rewrite | no | 2/2 -> 2/2 | 12.25s | 2.51s | 2.52s | 4.91x | 4.85x |
| stairs | no hot code to rewrite | no | 0/1 -> 0/1 | 0.01s | 0.01s | 0.01s | 0.82x | 0.90x |
| sudoku | mutates-arg, none, none | yes | 0/3 -> 3/3 | 0.34s | 0.34s | 0.15s | 0.99x | 2.22x |
| tictactoe | nested-function, global-container, decorator | yes | 0/4 -> 0/3 | 0.31s | 0.32s | 0.32s | 0.99x | 0.99x |
| toc | global-library, empty-arg | yes | 0/2 -> 0/2 | 0.06s | 0.06s | 0.06s | 0.95x | 0.90x |
| todo | no hot code to rewrite | no | 0/2 -> 0/2 | 0.16s | 0.17s | 0.17s | 0.89x | 0.92x |
| tour | ndarray-arg, ndarray-arg | yes | 0/5 -> 0/5 | 6.09s | 6.15s | 6.48s |  |  |
| wc | library-values | yes | 0/1 -> 0/2 | 0.10s | 0.10s | 0.10s | 0.94x | 1.00x |
| words | collection-arg | yes | 0/1 -> 0/1 | 0.41s | 0.40s | 0.43s | 1.02x | 0.96x |
<!-- revise:end -->

**What the loop does.** One pass of advice and revision more than doubles the loop-bearing functions that run
natively (13/119 to 33/128; the revisions split some functions, so the count grows) and takes whole-program
native from 5 to 12 programs. The geomean speedup over the original program under python3 goes from 1.12x to
1.39x on the same 56 programs. The median stays at 1.00x because most of the corpus finishes in well under
half a second, where startup is the whole cost and there is nothing hot to fix. Where there was hot code the
gains are large: `orbits` 17x (a numpy array passed as plain lists), `matmul` 12.5x (`zip(*b)` indexed
explicitly), `queens` 6.5x (nested functions lifted; a 20 ms run, 9x best of 7), `cipher` 3.1x, `sorts` 2.6x,
`sudoku` 2.2x.

Four revisions were slower than their originals at first. `jsonparse` (0.46x) was Flint's doing: its parser
called a native `skip_ws` from Python 734k times, at 0.8 us a call against 0.19 us in Python, and the trial
that should have dropped it counted the first call's one-time conversion of the 5.8 MB text as native work
([#43](https://github.com/okarin1511/flintlang/issues/43)). Now the first call is left out of the trial and
`skip_ws` goes back to Python: 1.15x of the original. The other three are the rewrites themselves: under
python3, revised `events` takes 0.32 s against the original's 0.25 s, `csv` 0.13 s against 0.11 s and
`huffman` 4.1 s against 3.7 s, and `flint run` runs each at 0.97-1.00x of its own python3 time.

**Correctness.** All 57 revised programs print and write exactly what the originals did, under python3 and
under `flint run`, on the agent's fixtures and the 10x ones. The first measurement had two failures, both Flint
bugs that the revisions exposed rather than rewrites that changed behaviour. They were fixed in #40, and the
two programs were re-measured with the same `revised.py` and no new model calls:

- `deps` ([#38](https://github.com/okarin1511/flintlang/issues/38)): renaming a loop variable let the whole
  program compile, and native code copied an iterator kept in a tuple on a stack where Python shares it, so the
  DFS found two cycles instead of one.
- `jsonparse` ([#39](https://github.com/okarin1511/flintlang/issues/39)): every native call re-converted the
  582 KB non-ASCII text it was passed, which took 41 s against python3's 0.04 s, so the 10x run timed out. Now
  it takes 0.11 s.

The loop is also no better than the inputs it was run on: the agent was told the output must stay identical
for any input, but the check here covers only the fixtures.

## What to attack first

Ranked by how many of the 57 programs each limit keeps from running natively.

1. **Library imports (42 programs).** Any import outside `sys`, `math`, `heapq`, `bisect`, `collections`,
   `string` and `dataclasses` sends the whole program to hybrid mode. The imports are mundane: `csv` 12,
   `pathlib` 11, `argparse` 10, `re` 10, `os` 7, `random` 5. Native `csv` reading, `argparse`, `os.path` /
   `pathlib` basics and `random` would cover most of them; without that, whole-program native stays near 10%
   however good the core language gets.
2. **Loops at module level (22 programs).** Top-level loops can be outlined like a function's loops, but
   since #34 only when every module variable the loop assigns is bound before it (each goes back to the
   module, and a loop that runs zero times must leave it unbound). Agents' loops bind their own loop
   variable (`for row in rows:` with no `row` before), so none of the 22 qualifies yet. Returning "unbound"
   for such names would open all of them up; behind that, they pass a `Counter` / `defaultdict` (8 programs),
   a library object (`Random`, `Namespace`, `Path`, a numpy array) or an empty container into the loop.
3. **Small, cheap language gaps**, each the first blocker in several programs: `__file__` / `__doc__` (11),
   `open(..., encoding="utf-8")` and `newline=` (7), `*` unpacking in calls such as `zip(*rows)` and
   `main(*sys.argv[1:])` (5), builtin types as values such as argparse's `type=float` (3 programs, 5 functions),
   lambdas outside `key=` (3), `None` values (3).
4. **Library values inside compiled functions (11 programs) and module-level containers or library objects
   read by a function (10).** Hybrid functions that call `re`, `csv` or `json`, or read a global dict or a
   compiled regex, stay in CPython. Letting hybrid functions call back into CPython for those values would
   free them.
5. **Arguments with no native type**: argparse `Namespace`, `random.Random`, `Path`, numpy arrays, empty
   lists, `Counter` / `defaultdict` / `deque` (8 programs between them).

Generators, nested functions, inheritance and decorators, the usual suspects, each block one or two programs.

**Speed.** The six programs that compile whole run a median 2.2x faster (up to 5x for `spell`); `lcs`, a
hybrid program with a hot native function, 14x. Hybrid mode went from a median 0.82x of python3 to 0.98x:
a run starts without importing the compiler when it is cached (launch.py), a run with the same arguments as
one whose native code saved less than hybrid's setup cost is plain CPython, wrappers of functions that keep
running in Python step aside, and native calls too quick to pay for the wrapper are timed against Python and
dropped (`connect4` 0.27x to 1.02x, `roman` 0.42x to 1.06x; `photos` 0.06x to 1.01x with #27). What is left
below 0.95x are programs that finish in 10-40 ms, where `flint run` still costs about 1-2 ms more than
python3 to start (`python -m flintlang`, the launcher's stat() calls): `stairs` 0.70x, `forest` 0.72x.

**Correctness.** All 57 programs print exactly what python3 prints, on the agent's fixtures and on the 10x
ones. The NameErrors from outlining a function with a nested function (#26) and the hidden internal errors
(#27, #28) are fixed. Programs that print their own timings (`sorts`) are compared with numbers masked.

**Non-ASCII text.** 15 programs read non-ASCII input (names like Zoë and Łukasz, French and German reviews,
cities like Zürich). None of them compiled whole, for other reasons first, so the CPython restart on
non-ASCII input never fired; non-ASCII text is the first blocker only for `slugs`, and keeps 2 hybrid
functions in CPython. Once the blockers above are gone, it becomes the next one for all 15.

## Caveats

- One model, one run per prompt. The programs are what Sonnet wrote on 30 Dec 2026; another run would give
  other programs.
- The compiler reports only its first error, so every count except the library row is a lower bound.
- "Functions" are loop-bearing top-level functions that were called, class methods and nested functions with
  loops, and a module body with loops counted as one.
- Timings are best of two runs on a laptop for both python3 and `flint run` (single runs on the 10x fixtures). Programs under 0.5 s are dominated by
  interpreter startup; the table splits them out.
- `http` (a server) is not replayed. `todo`'s demo commands were not recoverable from the agent's run, so its
  runs.json was written by hand; `tour` runs a fixed-time search and is replayed with a 5 s budget instead of
  60 s, and has no speedup to measure.

## Reproduce

```bash
make scoreboard                                  # re-measure the saved corpus: no model calls
python3 adoption/corpus.py table                 # print the tables from scoreboard.json
python3 adoption/corpus.py generate --tasks name # regenerate one program (model call, ~$0.07)
python3 adoption/corpus.py revise                # the agent loop: advise, then one revision each (model calls)
python3 adoption/corpus.py measure --variant revised --write   # measure revised.py against the originals
```
