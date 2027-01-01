"""`flint run` on programs that fail or exit: same exit code and error as CPython, without Flint's own frames."""
import json
import os
import subprocess
import sys

import pytest


def run(args, tmp_path, src):
    p = tmp_path / "prog.py"
    p.write_text(src)
    return subprocess.run([sys.executable] + args + [str(p)], capture_output=True, text=True, timeout=120)


def test_uncaught_error_looks_like_python(tmp_path):
    # In hybrid mode (importing json keeps this program in CPython) the whole traceback is Python's.
    src = "import json\n\n\ndef f():\n    raise ValueError(json.dumps('boom'))\n\nf()\n"
    want = run([], tmp_path, src)
    got = run(["-m", "flintlang", "run"], tmp_path, src)
    assert got.returncode == want.returncode == 1
    assert got.stderr == want.stderr
    assert "flintlang" not in got.stderr


def test_hybrid_traceback_is_pythons_from_a_relative_path(tmp_path):
    # A function the hybrid runner wraps (it has a loop) fails, while handling another error: the
    # traceback shows the script's absolute path and no frame of Flint's, and sys.argv[0] is as given.
    src = ("import json\nimport sys\n\n\ndef f(xs):\n    for x in xs:\n        pass\n    return xs[0]\n\n\n"
           "print(sys.argv[0], __file__ == sys.argv[0])\ntry:\n    json.loads('{')\nexcept ValueError:\n    f([])\n")
    (tmp_path / "prog.py").write_text(src)
    want = subprocess.run([sys.executable, "prog.py"], capture_output=True, text=True, cwd=tmp_path)
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", "prog.py"], capture_output=True, text=True, cwd=tmp_path)
    assert (got.returncode, got.stdout, got.stderr) == (want.returncode, want.stdout, want.stderr)
    assert "During handling" in got.stderr and "flintlang" not in got.stderr


@pytest.mark.parametrize("src", [
    "def f():\n    raise ValueError('boom')\n\nprint('out')\nf()\n",
    "def f(x):\n    if x > 1:\n        raise KeyError(x)\n    return x\n\nprint(f(1))\nf(5)\n",
    "try:\n    {}['a']\nexcept KeyError:\n    raise RuntimeError('wrapped')\n",
    "try:\n    int('x')\nexcept ValueError:\n    raise\n",
    "try:\n    print(1)\nfinally:\n    raise IndexError\n",
    "raise Exception('plain', )\n",
])
def test_uncaught_native_exception_ends_like_python(tmp_path, src):
    # Natively: the same output, then Python's last traceback line and exit code 1.
    p = tmp_path / "prog.py"
    p.write_text(src)
    subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")], check=True)
    want = run([], tmp_path, src)
    for got in (run(["-m", "flintlang", "run"], tmp_path, src), subprocess.run([str(tmp_path / "prog")], capture_output=True, text=True)):
        assert (got.returncode, got.stdout) == (want.returncode, want.stdout) == (1, want.stdout)
        assert got.stderr.splitlines()[-1] == want.stderr.splitlines()[-1]


def test_exit_code_passes_through(tmp_path):
    src = "import sys\ntry:\n    sys.exit(3)\nexcept KeyError:\n    pass\n"
    assert run(["-m", "flintlang", "run"], tmp_path, src).returncode == 3


@pytest.mark.parametrize("call", ["sys.exit(4)", "sys.exit('bad input')", "sys.exit()", "exit(2)", "sys.exit(n > 0)"])
def test_sys_exit_in_native_code(tmp_path, call):
    src = f"import sys\nn = len(sys.argv)\nprint('out')\n{call}\nprint('never')\n"
    p = tmp_path / "prog.py"
    p.write_text(src)
    subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")], check=True)
    want = run([], tmp_path, src)
    for got in (run(["-m", "flintlang", "run"], tmp_path, src), subprocess.run([str(tmp_path / "prog")], capture_output=True, text=True)):
        assert (got.returncode, got.stdout, got.stderr) == (want.returncode, want.stdout, want.stderr)


def test_exit_code_from_native_code_in_hybrid_mode(tmp_path):
    # sys.exit(3) inside a function compiled in hybrid mode (the program imports json) exits with 3.
    src = "import json\nimport sys\n\n\ndef bye(n):\n    for i in range(n):\n        print(i)\n    sys.exit(n)\n\n\n" \
          "print(json.dumps(0))\nbye(3)\n"
    want = run([], tmp_path, src)
    got = run(["-m", "flintlang", "run"], tmp_path, src)
    assert (got.returncode, got.stdout, got.stderr) == (want.returncode, want.stdout, want.stderr) == (3, want.stdout, "")


def test_changing_size_while_looping_stops_like_python(tmp_path):
    # Native builds: the same output up to the error, then the same exception and exit code.
    for src in ["d = {1: 2, 3: 4}\nfor k in d:\n    print(k)\n    d[k * 10] = 0\n",
                "s = {1, 2, 3}\nfor x in s:\n    print(x)\n    if x == 3:\n        s.discard(x)\n"]:
        want = run([], tmp_path, src)
        got = run(["-m", "flintlang", "run"], tmp_path, src)
        assert got.returncode == want.returncode == 1
        assert got.stdout == want.stdout
        assert want.stderr.splitlines()[-1] == got.stderr.splitlines()[-1]


def test_restart_reuses_decisions_but_not_stale_constants(tmp_path):
    # Hybrid (a class keeps it from compiling whole); f() compiles with the global N inlined.
    src = ("import sys\n\nclass Box:\n    pass\n\nN = int(sys.argv[1])\n\n\ndef f(k):\n    t = 0\n"
           "    for i in range(k):\n        t += i % N\n    return t\n\n\nprint(f(1000), Box.__name__)\n")
    p = tmp_path / "prog.py"
    p.write_text(src)
    for arg in ["7", "7", "11", "7"]:
        want = subprocess.run([sys.executable, str(p), arg], capture_output=True, text=True)
        got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p), arg], capture_output=True, text=True,
                             env={**__import__("os").environ, "FLINT_REPORT": "1", "FLINT_FORMAT": "text"})
        assert got.stdout == want.stdout
        assert "f(int) -> native" in got.stderr


def test_report_gives_the_real_reason_for_globals(tmp_path):
    src = ("TABLE = {'x': 1}\n\n\ndef shout(s):\n    return s.upper()\n\n\ndef look(k):\n    t = 0\n"
           "    for i in range(3):\n        t += TABLE[k]\n    return t\n\n\ndef apply_all(xs):\n    f = shout\n"
           "    return [f(x) for x in xs]\n\n\nprint(look('x'), apply_all(['p']))\n")
    (tmp_path / "prog.py").write_text(src)
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(tmp_path / "prog.py")], capture_output=True,
                         text=True, env={**__import__("os").environ, "FLINT_REPORT": "1", "FLINT_FORMAT": "text"})
    assert got.stdout == "3 ['P']\n"
    assert "look(str) -> python: line 11: reads global TABLE (a dict" in got.stderr
    assert "apply_all(list[str]) -> python: line 16: shout is a function" in got.stderr
    assert "not defined" not in got.stderr


def test_native_overflow_reruns_in_python_or_stops_clearly(tmp_path):
    src = "import sys\nx = int(sys.stdin.read())\nprint('start')\nfor i in range(70):\n    x = x * 2\nprint(x)\n"
    p = tmp_path / "prog.py"
    p.write_text(src)
    want = subprocess.run([sys.executable, str(p)], input="3\n", capture_output=True, text=True)
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p)], input="3\n", capture_output=True, text=True)
    assert got.returncode == 0 and got.stdout == want.stdout
    # A standalone binary cannot rerun: it stops with an error rather than print a wrong number.
    subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")], check=True)
    alone = subprocess.run([str(tmp_path / "prog")], input="3\n", capture_output=True, text=True)
    assert alone.returncode == 1 and alone.stdout == "start\n"
    assert alone.stderr.startswith("OverflowError: an int outgrew 64 bits")


BEYOND_64_BITS = ["n << 63", "-(-n - 1)", "abs(-n - 1)", "(-n - 1) // -1", "int(1e19 * n)", "math.factorial(20 + n)",
                  "math.comb(100, 50 * n)", "math.lcm(2 ** 62, 3 * n)", "int('9' * (19 + n))", "pow(2, -n)",
                  "(-8.0 * n) ** (1 / 3)", "n ** 64", "sum([n, 9223372036854775807])", "sum([0.5][:n - 1])",
                  "sum(x * 0.5 for x in range(n - 1))"]


@pytest.mark.parametrize("expr", BEYOND_64_BITS)
def test_results_past_64_bits_rerun_in_python(tmp_path, expr):
    src = f"import math, sys\nn = int(sys.argv[1])\nprint({expr})\n"
    p = tmp_path / "prog.py"
    p.write_text(src)
    subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")], check=True)
    want = subprocess.run([sys.executable, str(p), "1"], capture_output=True, text=True)
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p), "1"], capture_output=True, text=True)
    assert (got.returncode, got.stdout) == (want.returncode, want.stdout) == (0, want.stdout)


PYTHON_ERRORS = ["1.0 // (n - 1.0)", "1.0 % (n - 1.0)", "1 % (n - 1)", "int('12a' * n)", "pow(2, 3, n - 1)", "1 << -n",
                 "math.factorial(-n)", "math.isqrt(-n)", "float('1.5x' * n)", "int(float('nan') * n)",
                 "list(range(1, 5, n - 1))", "0.0 ** -n", "10.0 ** (400 * n)", "int('9' * n, 37)", "int('010' * n, 0)",
                 "max(list(range(n - 1)))", "min([n * 0.5 for _ in range(n - 1)])", "max(x for x in range(n - 1))",
                 "min(list(range(n - 1)), key=lambda v: -v)", "{'a': n}['b' * n]", "{7: n}[n + 5]",
                 "{(1, 2): n}[(n, 3)]", "{'k': n}.pop('q' * n)", "f'{n:.2}'", "f'{n:^12.4x}'", "f'{n * 2.5:d}'",
                 "f'{str(n):d}'", "f'{n == 1:.2}'", "open('missing' * n).read()", "open('.' * n).read()",
                 "n * 1.5 / (n - 1)", "n * 1.5 // (n - 1)", "n * 1.5 % (n - 1)", "divmod(n * 1.5, n - 1)",
                 "divmod(n, n - 1)", "[1, 2].index(n - 1)", "['a'].index('b' * n)", "[n, n][:n + 2].pop(5)",
                 "[n][:n - 1].pop(-1)", "[n, n][:n + 2].pop(-3)",
                 "next(iter(list(range(n - 1))))"]


@pytest.mark.parametrize("expr", PYTHON_ERRORS)
def test_errors_match_python(tmp_path, expr):
    src = f"import math, sys\nn = int(sys.argv[1])\nprint('before')\nprint({expr})\n"
    p = tmp_path / "prog.py"
    p.write_text(src)
    subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")], check=True)
    want = subprocess.run([sys.executable, str(p), "1"], capture_output=True, text=True)
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p), "1"], capture_output=True, text=True)
    assert got.returncode == want.returncode == 1
    assert got.stdout == want.stdout
    assert got.stderr.splitlines()[-1] == want.stderr.splitlines()[-1]


@pytest.mark.parametrize("stmt", ["a, b = [n]", "a, b = [n, n, n]", "a, b = list(range(n * 5))",
                                  "a = b = [(n, 'a')]\na.remove((2, 'a'))"])
def test_unpacking_fails_like_python(tmp_path, stmt):
    test_errors_match_python(tmp_path, f"0)\n{stmt}\nprint(a, b")


@pytest.mark.parametrize("stmt", ["assert n > 5", "assert n > 5, 'n is small'", "assert n > 5, n * 10",
                                  "assert n > 5, ''", "assert n > 5, 1 // (n - 1)"])
def test_assert_fails_like_python(tmp_path, stmt):
    test_errors_match_python(tmp_path, f"0)\n{stmt}\nprint(1")


@pytest.mark.parametrize("expr", ["math.sqrt(-n)", "math.log(0 * n)", "math.log(-n)", "math.exp(1000 * n)",
                                  "math.log(5, n)", "math.tan(float('inf') * n)", "math.pow(0, -n)",
                                  "math.pow(10, 400 * n)", "math.acos(2 * n)"])
def test_math_errors_match_python(tmp_path, expr):
    test_errors_match_python(tmp_path, expr)


@pytest.mark.parametrize("src", [
    "n = 2\nfor i in range(n):\n    print(i)\nprint(after)\nafter = 1\n",
    "x = 0\nif x > 1:\n    y = 2\nprint(x)\ny += 1\n",
    "def f(k):\n    if k > 1:\n        r = k\n    return r\n\n\nprint(f(5))\nprint(f(0))\n",
    "def g():\n    return M * 2\n\n\nprint(g())\nM = 1\n",
    "total = 0\nfor i in range(3):\n    if i == 2:\n        print(prevv)\n    total += i\nprevv = 1\n",
])
def test_unbound_reads_fail_like_python(tmp_path, src):
    # Native code reads a variable before any assignment reached it: python3's NameError or
    # UnboundLocalError, after the same output, never a stale zero.
    p = tmp_path / "prog.py"
    p.write_text(src)
    subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")], check=True)
    want = subprocess.run([sys.executable, str(p)], capture_output=True, text=True)
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p)], capture_output=True, text=True)
    assert (got.returncode, got.stdout) == (want.returncode, want.stdout) and want.returncode == 1
    assert got.stderr.splitlines()[-1] == want.stderr.splitlines()[-1]
    # A standalone binary cannot rerun in CPython: it raises the same error itself (without the
    # "Did you mean" suggestion CPython 3.12+ adds).
    alone = subprocess.run([str(tmp_path / "prog")], capture_output=True, text=True)
    assert (alone.returncode, alone.stdout) == (1, want.stdout)
    assert alone.stderr.splitlines()[-1] == want.stderr.splitlines()[-1].split(". Did you mean")[0]


@pytest.mark.parametrize("src", [
    "for w in []:\n    print(len(w))\nprint(sorted([], key=len), [len(w) for w in []])\n",
    "xs = [5, 6]\nif len(xs) > 10:\n    print('' in never_set)\nprint(xs)\n",
    "xs = [5, 6, 7]\ni = 1\ni += 0.5\nif len(xs) > 10:\n    del xs[i]\ndel xs[1]\nprint(xs, i)\n",
])
def test_code_only_python_can_type_falls_back_cleanly(tmp_path, src):
    # Constructs native code cannot type (they could only fail in Python) keep the program in CPython,
    # with Python's output and no internal-error note from the C++ backend.
    want = run([], tmp_path, src)
    got = run(["-m", "flintlang", "run"], tmp_path, src)
    assert (got.returncode, got.stdout) == (want.returncode, want.stdout) == (0, want.stdout)
    assert "internal error" not in got.stderr


def test_loops_of_functions_that_stay_in_python_are_outlined(tmp_path):
    prog = os.path.join(os.path.dirname(__file__), "programs", "outline_loops.py")
    data = open(prog[:-3] + ".in").read()
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", prog], input=data, capture_output=True, text=True,
                         env={**os.environ, "FLINT_REPORT": "1", "FLINT_FORMAT": "text"})
    report = got.stderr
    assert "main: loop at line 16 (int, int, int, int) -> native" in report
    assert "main: loop at line 26 (int, int) -> native" in report
    assert "main: loop at line 30 (int) -> native, but a call fell back to python (an int outgrew 64 bits)" in report
    assert "main: loop at line 33 (list[int]) -> python: __flint_main_L33() changes a container it was given" in report
    assert "loop at line 37" not in report


def test_backend_failure_runs_in_python(tmp_path):
    # If clang rejects the generated C++ (a Flint bug), `flint run` still prints what python3 prints.
    cxx = tmp_path / "cxx"
    cxx.write_text('#!/bin/sh\ncase "$*" in *c++-header*) exec clang++ "$@";; esac\necho "rejected" >&2\nexit 1\n')
    cxx.chmod(0o755)
    src = "total = 0\nfor i in range(10):\n    total += i\nprint(total)\n"
    want = run([], tmp_path, src)
    p = tmp_path / "prog.py"
    env = {**os.environ, "FLINT_CXX": str(cxx), "FLINT_CACHE": str(tmp_path / "cache")}
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p)], capture_output=True, text=True, env=env)
    assert got.returncode == 0 and got.stdout == want.stdout == "45\n"
    assert "internal error" in got.stderr
    b = subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "x")],
                       capture_output=True, text=True, env=env)
    assert b.returncode == 2 and "rejected" in b.stderr


def test_rejected_function_is_not_rebuilt_every_run(tmp_path):
    # A function the C++ backend rejects (a Flint bug) runs in Python, and the next run remembers that
    # instead of compiling it again, with the reason in FLINT_REPORT_JSON. (json keeps the program hybrid.)
    log = tmp_path / "cxx.log"
    cxx = tmp_path / "cxx"
    # a rejection: errors located in the generated file, as clang reports them
    cxx.write_text(f'#!/bin/sh\ncase "$*" in *c++-header*) exec clang++ "$@";; esac\necho x >> {log}\n'
                   'for a in "$@"; do case "$a" in *.cpp) src="$a";; esac; done\n'
                   'echo "$src:1:1: error: rejected" >&2\nexit 1\n')
    cxx.chmod(0o755)
    src = "import json\n\n\ndef f(n):\n    t = 0\n    for i in range(n):\n        t += i\n    return t\n\n\nprint(f(json.loads('10')))\n"
    (tmp_path / "prog.py").write_text(src)
    out = tmp_path / "report.jsonl"
    env = {**os.environ, "FLINT_CXX": str(cxx), "FLINT_CACHE": str(tmp_path / "cache"), "FLINT_REPORT_JSON": str(out)}
    builds = []
    for _ in range(2):
        got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(tmp_path / "prog.py")], capture_output=True,
                             text=True, env=env)
        assert got.returncode == 0 and got.stdout == "45\n"
        builds.append(len(log.read_text().splitlines()))
    assert builds[0] >= 1 and builds[1] == builds[0]  # f() and its outlined loop, the first time only
    for entry in [json.loads(line) for line in out.read_text().splitlines()]:
        how = {fn["function"]: fn["how"] for fn in entry["functions"]}
        assert how["f"].startswith("python: internal error: RuntimeError: C++ backend rejected")


def test_compiler_that_cannot_write_temp_files_is_not_remembered(tmp_path):
    # A C++ compiler failing for its own reasons (here it can't write its temp files) has not judged the
    # code: the program runs in Python and nothing is cached, so a later run with a working compiler
    # compiles natively. A stand-in compiler fails the way clang does with an unwritable TMPDIR; g++
    # quietly falls back to /tmp, so an unwritable TMPDIR alone can't make it fail.
    broken = tmp_path / "broken-cxx"
    broken.write_text("#!/bin/sh\necho 'error: unable to make temporary file: Permission denied' >&2\nexit 1\n")
    broken.chmod(0o755)
    whole = tmp_path / "whole.py"
    whole.write_text("t = 0\nfor i in range(10):\n    t += i\nprint(t)\n")
    part = tmp_path / "part.py"  # json keeps it hybrid; f() alone compiles
    part.write_text("import json\n\n\ndef f(n):\n    t = 0\n    for i in range(n):\n        t += i\n    return t\n\n\n"
                    "print(f(json.loads('10')))\n")
    cache = tmp_path / "cache"
    for round_, cxx in (("broken", str(broken)), ("good", None)):
        out = tmp_path / f"report-{round_}.jsonl"
        env = {**os.environ, "FLINT_CACHE": str(cache), "FLINT_REPORT_JSON": str(out)}
        env.pop("FLINT_CXX", None)
        if cxx:
            env["FLINT_CXX"] = cxx
        for p in (whole, part):
            got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p)], capture_output=True, text=True,
                                 env=env)
            assert got.returncode == 0 and got.stdout == "45\n", got.stderr
        if round_ == "broken":
            assert not list(cache.glob("*.unsupported"))
            memos = [m.read_text() for m in cache.glob("run-*")]  # only part.py's: it imports json
            assert len(memos) == 1 and "internal error" not in memos[0], memos
            how = {f["function"]: f["how"] for e in map(json.loads, out.read_text().splitlines()) for f in e["functions"]}
            assert how["f"].startswith("python: internal error: BackendUnavailable")
    entries = [json.loads(line) for line in out.read_text().splitlines()]
    assert entries[-1]["hybrid_why"] is not None  # part.py: the program, not f(), stays in CPython
    assert {f["how"] for f in entries[-1]["functions"] if f["function"] == "f"} == {"native"}
    assert [m for m in cache.glob("run-*") if open(m).read().startswith("native")]  # whole.py compiled whole


@pytest.mark.parametrize("args", [["build"], ["emit"], ["build", "--web"]])
def test_missing_file_reports_clean_error(tmp_path, args):
    missing = str(tmp_path / "missing.py")
    cmd, extra = args[0], args[1:]
    got = subprocess.run([sys.executable, "-m", "flintlang", cmd, missing] + extra,
                         capture_output=True, text=True, env={**os.environ, "FLINT_FORMAT": "text"})
    assert got.returncode == 2
    assert got.stdout == ""
    assert "Traceback" not in got.stderr
    assert f"flint: can't open file '{missing}':" in got.stderr
    assert "No such file or directory" in got.stderr


@pytest.mark.parametrize("args", [["build"], ["emit"], ["build", "--web"]])
def test_invalid_encoding_file_reports_clean_error(tmp_path, args):
    bad = tmp_path / "binary.py"
    bad.write_bytes(b"\x00\x01\xff\xfe")
    cmd, extra = args[0], args[1:]
    text_run = subprocess.run([sys.executable, "-m", "flintlang", cmd, str(bad)] + extra,
                              capture_output=True, text=True, env={**os.environ, "FLINT_FORMAT": "text"})
    assert text_run.returncode == 2
    assert text_run.stdout == ""
    assert "Traceback" not in text_run.stderr
    assert f"flint: can't decode file '{bad}':" in text_run.stderr
    json_run = subprocess.run([sys.executable, "-m", "flintlang", cmd, str(bad)] + extra,
                              capture_output=True, text=True, env={**os.environ, "FLINT_FORMAT": "json"})
    assert json_run.returncode == 2
    assert json_run.stdout == ""
    err = json.loads(json_run.stderr)
    assert err["code"] == "F-SOURCE-ENCODING"
    assert f"can't decode file '{bad}':" in err["why"]
    assert "declared encoding" in err["fix"]


def test_latin1_file_with_coding_line_still_emits(tmp_path):
    src = tmp_path / "latin1.py"
    src.write_bytes("# -*- coding: latin-1 -*-\nprint('caf\xe9')\n".encode("latin-1"))
    got = subprocess.run([sys.executable, "-m", "flintlang", "emit", str(src)],
                         capture_output=True, text=True, env={**os.environ, "FLINT_FORMAT": "text"})
    assert got.returncode == 0, got.stderr
    assert "Traceback" not in got.stderr


def test_unrunnable_paths_fail_like_python(tmp_path):
    # A missing file, a directory, a binary file, an unreadable file: python3's own message and exit code.
    (tmp_path / "adir").mkdir()
    (tmp_path / "bin.py").write_bytes(b"\x00\x01\xff\xfe")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__main__.py").write_text("print('run as a directory')\n")
    paths = ["nope.py", "adir", "bin.py", "pkg"]
    if os.geteuid() != 0:  # root can read anything
        (tmp_path / "locked.py").write_text("print(1)\n")
        (tmp_path / "locked.py").chmod(0)
        paths.append("locked.py")
    for name in paths:
        p = str(tmp_path / name)
        want = subprocess.run([sys.executable, p], capture_output=True, text=True)
        got = subprocess.run([sys.executable, "-m", "flintlang", "run", p], capture_output=True, text=True)
        assert (got.returncode, got.stdout, got.stderr) == (want.returncode, want.stdout, want.stderr), name


CLASSES_IN_PYTHON = [
    # inheritance Flint does not compile (several bases, a builtin base, a metaclass, super() forms, a subclass
    # that leaves out its base's attributes or whose base's __init__ could read one not set yet), decorators on
    # methods, attributes Python only creates on some paths or later
    "class A:\n    pass\n\n\nclass B:\n    pass\n\n\nclass C(A, B):\n    pass\n\n\nprint(isinstance(C(), B))\n",
    "class L(list):\n    pass\n\n\nx = L()\nx.append(1)\nprint(len(x))\n",
    "class M(type):\n    pass\n\n\nclass A(metaclass=M):\n    pass\n\n\nprint(isinstance(A(), A))\n",
    "class A:\n    def f(self):\n        return 1\n\n\nclass B(A):\n    def f(self):\n        return super(B, self).f() + 1\n\n\n"
    "print(B().f())\n",
    "class A:\n    def f(self):\n        return 1\n\n\nclass B(A):\n    def f(self):\n        g = lambda: super().f()\n"
    "        return g()\n\n\nprint(B().f())\n",
    "class A:\n    def __init__(self):\n        self.x = 1\n\n\nclass B(A):\n    def __init__(self):\n        self.y = 2\n\n\n"
    "b = B()\nprint(b.y)\nprint(b.x)\n",
    "class A:\n    def __init__(self):\n        self.x = 1\n        self.show()\n\n    def show(self):\n        print(self.x)\n\n\n"
    "class B(A):\n    def __init__(self):\n        super().__init__()\n        self.y = 2\n\n    def show(self):\n"
    "        print(self.y)\n\n\nB()\n",
    "class A:\n    def __init__(self):\n        self.x = 1\n\n\nclass B(A):\n    def __init__(self):\n        self.y = 0\n\n\n"
    "class C(B):\n    pass\n\n\nprint(C().x)\n",
    "class P:\n    def __init__(self):\n        self._x = 2\n\n    @property\n    def x(self):\n        return self._x\n\n\nprint(P().x)\n",
    "class P:\n    def __init__(self, a):\n        if a:\n            self.x = 1\n\n\np = P(True)\nprint(p.x)\n",
    "class P:\n    def __init__(self):\n        self.x = 1\n\n\np = P()\np.y = 2\nprint(p.x + p.y)\n",
    "class P:\n    def __init__(self):\n        self.show()\n        self.x = 1\n\n    def show(self):\n        print('init')\n\n\nprint(P().x)\n",
    "class P:\n    def __init__(self, v):\n        self.v = v\n\n    def __add__(self, o):\n        return P(self.v + o.v)\n\n\nprint((P(1) + P(2)).v)\n",
    "class P:\n    items = []\n\n    def __init__(self):\n        self.items.append(1)\n\n\nP()\nP()\nprint(P.items)\n",
    # objects as dict keys or in sets hash by address; printing one shows its address
    "class P:\n    pass\n\n\nd = {P(): 1}\nprint(len(d))\n",
    "class P:\n    pass\n\n\nprint(type(P()).__name__, isinstance(P(), P))\n",
    "class P:\n    def __init__(self):\n        self.x = 1\n\n\nprint(str(P())[:10])\n",
    # sorting by a __lt__ whose steps could show (side effects, NaN floats): only timsort's own steps match
    "class P:\n    def __init__(self, v):\n        self.v = v\n\n    def __lt__(self, o):\n        print('cmp')\n"
    "        return self.v < o.v\n\n\nprint([p.v for p in sorted([P(2), P(1), P(3)])])\n",
    "class P:\n    def __init__(self, v):\n        self.v = v\n\n    def __lt__(self, o):\n        return self.v < o.v\n\n\n"
    "n = float('nan')\nprint([p.v for p in sorted([P(2.0), P(n), P(1.0), P(0.5)])])\n",
    # the class is used before its statement runs
    "def make():\n    return P()\n\n\nm = make()\nclass P:\n    pass\n",
]


TRY_IN_PYTHON = [
    # a return across finally, raise ... from, user exception classes, exception attributes
    "def f():\n    try:\n        return 1\n    finally:\n        print('fin')\n\n\nprint(f())\n",
    "try:\n    int('x')\nexcept ValueError as e:\n    raise KeyError('k') from e\n",
    "class E(Exception):\n    pass\n\n\ntry:\n    raise E('mine')\nexcept E as e:\n    print('caught', e)\n",
    "try:\n    int('x')\nexcept ValueError as e:\n    print(e.args)\n",
    "try:\n    int('x')\nexcept ValueError as e:\n    pass\nprint('e' in dir())\n",
    "def f(n):\n    return f(n + 1)\n\n\ntry:\n    f(0)\nexcept RecursionError:\n    print('deep')\n",
    "for i in range(3):\n    try:\n        continue\n    finally:\n        print(i)\n",
    "print(1)\ntry:\n    pass\nexcept:\n    pass\nexcept ValueError:\n    pass\n",  # a SyntaxError
]


@pytest.mark.parametrize("src", TRY_IN_PYTHON)
def test_try_flint_does_not_compile_runs_in_python(tmp_path, src):
    test_classes_flint_does_not_compile_run_in_python(tmp_path, src)


@pytest.mark.parametrize("src", CLASSES_IN_PYTHON)
def test_classes_flint_does_not_compile_run_in_python(tmp_path, src):
    p = tmp_path / "prog.py"
    p.write_text(src)
    b = subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")],
                       capture_output=True, text=True, env={**os.environ, "FLINT_FORMAT": "text"})
    assert b.returncode == 1 and "error:" in b.stderr  # a FlintError, never a C++ backend failure
    want = run([], tmp_path, src)
    got = run(["-m", "flintlang", "run"], tmp_path, src)
    assert (got.returncode, got.stdout, got.stderr) == (want.returncode, want.stdout, want.stderr)


@pytest.mark.parametrize("src", [
    "class P:\n    pass\n\n\nprint('before')\nxs = [P(), P()]\nxs.sort()\n",
    "class P:\n    pass\n\n\nprint('before')\nprint(P() < P())\n",
    "class P:\n    def __init__(self, v):\n        self.v = v\n\n\nprint(max([(1, P(1)), (1, P(2))])[0])\n",
    "class P:\n    def __init__(self, v):\n        self.v = v\n\n    def __lt__(self, o):\n        return self.v < o.v\n\n\n"
    "print(P(1) <= P(2))\n",
    # objects of a hierarchy: the TypeError names each object's own class
    "class A:\n    pass\n\n\nclass B(A):\n    pass\n\n\nclass C(A):\n    pass\n\n\nxs = [A(), B(), C()]\nprint('before')\n"
    "print(xs[1] > xs[2])\n",
    "class A:\n    pass\n\n\nclass B(A):\n    def __lt__(self, o):\n        return True\n\n\nxs = [B(), A()]\n"
    "print(xs[0] < xs[1], xs[1] > xs[0])\nprint(xs[1] < xs[0])\n",
])
def test_comparing_objects_python_cannot_order_fails_like_python(tmp_path, src):
    p = tmp_path / "prog.py"
    p.write_text(src)
    subprocess.run([sys.executable, "-m", "flintlang", "build", str(p), "-o", str(tmp_path / "prog")], check=True)
    want = run([], tmp_path, src)
    got = run(["-m", "flintlang", "run"], tmp_path, src)
    assert (got.returncode, got.stdout) == (want.returncode, want.stdout) and want.returncode == 1
    assert got.stderr.splitlines()[-1] == want.stderr.splitlines()[-1]


def test_json_report_says_why_each_function_stays_in_python(tmp_path):
    # FLINT_REPORT_JSON appends one line per run: why the program is hybrid, and every function's outcome,
    # including calls whose arguments have no native type (they used to be skipped silently).
    # (json keeps the program hybrid.)
    src = ("import json\n\n\nclass P:\n    def __init__(self, x):\n        self.x = x\n\n\n"
           "def total(ps):\n    t = 0\n    for p in ps:\n        t += p.x\n    return t\n\n\n"
           "def digits(n):\n    k = 0\n    while n:\n        n //= 10\n        k += 1\n    return k\n\n\n"
           "def squares(k):\n    return sum(i * i for i in range(k))\n\n\n"
           "print(total([P(1), P(2)]), digits(10 ** 30), squares(json.loads('10')))\n")
    (tmp_path / "prog.py").write_text(src)
    out = tmp_path / "report.jsonl"
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(tmp_path / "prog.py")], capture_output=True,
                         text=True, env={**os.environ, "FLINT_REPORT_JSON": str(out)})
    assert got.stdout == "3 31 285\n"
    (entry,) = [json.loads(line) for line in out.read_text().splitlines()]
    assert entry["rerun_why"] is None and "prog.py" in entry["hybrid_why"]
    how = {f["function"]: f["how"] for f in entry["functions"]}
    assert how["total"] == "python: argument 1 is a list holding a P"
    assert how["digits"] == "python: argument 1 is an int beyond 64 bits"
    assert how["squares"] == "native"


def test_json_report_records_a_rerun_in_python(tmp_path):
    # The whole program compiles; the native run meets an int past 64 bits and starts over in CPython.
    src = "import sys\nx = int(sys.stdin.read())\nfor i in range(70):\n    x = x * 2\nprint(x)\n"
    (tmp_path / "prog.py").write_text(src)
    out = tmp_path / "report.jsonl"
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(tmp_path / "prog.py")], input="3\n",
                         capture_output=True, text=True, env={**os.environ, "FLINT_REPORT_JSON": str(out)})
    assert got.stdout == f"{3 * 2 ** 70}\n"
    (entry,) = [json.loads(line) for line in out.read_text().splitlines()]
    assert "64 bits" in entry["rerun_why"] and entry["hybrid_why"] is None


def _latin1_locale():
    import locale
    for name in ("en_US.ISO8859-1", "en_US.iso88591", "de_DE.ISO8859-1"):
        try:
            locale.setlocale(locale.LC_CTYPE, name)
            return name
        except locale.Error:
            pass
        finally:
            locale.setlocale(locale.LC_CTYPE, "")
    return None


@pytest.mark.parametrize("env", [{"PYTHONIOENCODING": "latin-1"}, {"LC_ALL": "latin-1 locale"}])
def test_non_utf8_io_runs_as_python(tmp_path, env):
    # Python writes (and here fails to write) non-ASCII text in the locale's or PYTHONIOENCODING's
    # encoding, and reads the source as UTF-8 whatever the locale: flint run does the same.
    if "LC_ALL" in env:
        env = {"LC_ALL": _latin1_locale()}
        if env["LC_ALL"] is None:
            pytest.skip("no Latin-1 locale here")
    src = "s = 'caf\u00e9 \u00fc'\nprint(len(s), s)\nprint(s.upper(), '\u65e5')\n"
    p = tmp_path / "prog.py"
    p.write_text(src, encoding="utf-8")
    e = {**os.environ, **env}
    want = subprocess.run([sys.executable, str(p)], capture_output=True, timeout=120, env=e)
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p)], capture_output=True, timeout=120, env=e)
    assert (got.returncode, got.stdout) == (want.returncode, want.stdout)
    assert got.stderr.splitlines()[-1:] == want.stderr.splitlines()[-1:]
