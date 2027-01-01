"""@flintlang.jit: native on a fitting call, CPython otherwise, same answers either way."""
import importlib.util
import os
import sys
import textwrap

import flintlang


def load(tmp_path, src):
    path = tmp_path / "kern.py"
    path.write_text(textwrap.dedent(src))
    spec = importlib.util.spec_from_file_location(f"kern_{abs(hash(str(tmp_path)))}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_native_and_fallback(tmp_path):
    m = load(tmp_path, """
        from flintlang import jit

        @jit
        def total(xs: list[int]) -> int:
            s = 0
            for x in xs:
                s += x * x
            return s
    """)
    assert m.total([1, 2, 3]) == 14
    assert m.total([2**40, 2**40]) == 2 * 2**80  # outgrows 64 bits: falls back, still exact
    assert m.total([]) == 0                     # no signature to compile for: plain Python
    how = {sig: v for (mod, name, sig), v in flintlang.jit_report().items() if name == "total"}
    assert how[("list[int]",)].startswith("native")


def test_mutating_function_stays_python(tmp_path):
    m = load(tmp_path, """
        from flintlang import jit

        @jit
        def fill(xs: list[int]) -> int:
            for i in range(len(xs)):
                xs[i] = 0
            return len(xs)
    """)
    xs = [1, 2]
    assert m.fill(xs) == 2 and xs == [0, 0]


def test_fallback_reports_the_real_reason(tmp_path):
    m = load(tmp_path, """
        from flintlang import jit

        @jit
        def upper_count(words: list[str]) -> int:
            n = 0
            for w in words:
                for c in w:
                    if c.isupper():
                        n += 1
            return n

        @jit
        def square_sum(xs: list[int]) -> int:
            s = 0
            for x in xs:
                s += x * x
            return s
    """)
    assert m.upper_count(["A", "\ud800"]) == 1      # first element fits, so it tries native; a lone surrogate falls back
    assert m.square_sum([3, 2**40]) == 9 + 2**80
    how = {name: v for (mod, name, sig), v in flintlang.jit_report().items() if mod == m.__name__}
    assert "argument 'words'" in how["upper_count"]
    assert "int outgrew 64 bits" in how["square_sum"]


def test_missing_headers_is_loud(tmp_path, capsys, monkeypatch):
    from flintlang import hybrid
    monkeypatch.setattr(hybrid, "has_python_headers", lambda: False)
    m = load(tmp_path, """
        from flintlang import jit

        @jit
        def total3(xs: list[int]) -> int:
            s = 0
            for x in xs:
                s += x
            return s
    """)
    assert m.total3([1, 2]) == 3
    assert "Python.h" in capsys.readouterr().err  # text on a terminal, a JSON line (F-NO-HEADERS) here


def test_sets_keep_python_order_across_the_boundary(tmp_path):
    src = """
        from flintlang import jit

        @jit
        def walk(s: set[int], extra: list[int]) -> list[int]:
            out = []
            for x in s:
                out.append(x)
            t = set()
            for x in extra:
                t.add(x)
            for x in s:
                t.add(x * 3)
            for x in t:
                out.append(x)
            return out

        @jit
        def grow(s: set[int], n: int) -> set[int]:
            r = s | {n}
            for i in range(n):
                r.add(i * 1000003)
            r.discard(0)
            return r
    """
    m = load(tmp_path, src)
    s = set()
    for i in range(200):
        s.add(i * 7919 % 1009 - 300)
    for i in range(0, 200, 3):
        s.discard(i * 7919 % 1009 - 300)  # leaves deleted slots the native copy must keep
    extra = [(i * 37) % 64 * 2**40 for i in range(50)]
    want_walk = m.walk.__wrapped__(s, extra)
    want_grow = list(m.grow.__wrapped__(s, 40))
    got_grow = m.grow(s, 40)
    assert m.walk(s, extra) == want_walk
    assert list(got_grow) == want_grow
    got_grow.add(123456789)  # the returned set's table must be a valid CPython set
    assert 123456789 in got_grow and len(got_grow) == len(want_grow) + 1
    how = {name for (mod, name, sig), v in flintlang.jit_report().items() if v == "native"}
    assert {"walk", "grow"} <= how


def test_frozen_arguments_stay_native_between_calls(tmp_path):
    m = load(tmp_path, """
        from flintlang import jit

        @jit
        def score(words: list[str], weights: list[float], utt: str) -> float:
            s = 0.0
            for i in range(len(words)):
                if words[i] in utt:
                    s += weights[i]
            return s

        @jit
        def nested(rows: list[list[int]]) -> int:
            t = 0
            for r in rows:
                for x in r:
                    t += x
            return t
    """)
    words = ["w%d" % i for i in range(2000)]
    weights = [i / 7 for i in range(2000)]
    fw, fx = flintlang.freeze(words), flintlang.freeze(weights)
    assert isinstance(fw, tuple) and list(fw) == words and fw[3] == "w3" and len(fw) == 2000
    for utt in ["w1 w2", "w19 w199 w1999", ""]:
        assert m.score(fw, fx, utt) == m.score(words, weights, utt) == m.score.__wrapped__(words, weights, utt)
    rows = flintlang.freeze([[1, 2], [3], [4, 5, 6]])
    assert m.nested(rows) == m.nested(rows) == 21
    how = {sig: v for (mod, name, sig), v in flintlang.jit_report().items() if name in ("score", "nested")}
    assert set(how.values()) == {"native"}
    try:
        flintlang.freeze([object()])
        raise AssertionError("freeze accepted a mutable object")
    except TypeError:
        pass


def test_compiler_bug_runs_in_python(tmp_path, monkeypatch):
    # An unexpected exception anywhere in compiling a function (a Flint bug) means it runs in CPython,
    # with the reason in the report, never a crash.
    from flintlang import hybrid

    def boom(*a):
        raise IndexError("list index out of range")
    monkeypatch.setattr(hybrid.Hybrid, "analyse_and_build", boom)
    m = load(tmp_path, """
        from flintlang import jit

        @jit
        def total(n: int) -> int:
            s = 0
            for i in range(n):
                s += i
            return s
    """)
    assert m.total(10) == 45
    how = {sig: v for (mod, name, sig), v in flintlang.jit_report().items() if name == "total"}
    assert how[("int",)] == "python: internal error: IndexError: list index out of range"


def test_long_non_ascii_text_is_not_reconverted_every_call(tmp_path):
    # A parser calling a native helper with the same long text on every call: converting the text, checking
    # it for surrogates and indexing its code points must happen once, not once per call (that was
    # quadratic: a 582 KB JSON file took over 15 minutes, against 0.06 s in Python).
    import time

    m = load(tmp_path, """
        from flintlang import jit

        @jit
        def skip_ws(s: str, i: int) -> int:
            while i < len(s) and s[i] in " \\n\\t":
                i += 1
            return i
    """)
    text = ("Zoë Łukasz Zürich " * 20000)[:300000]
    i, calls = 0, 0
    start = time.perf_counter()
    while i < len(text):
        i = m.skip_ws(text, i) + 1
        calls += 1
    took = time.perf_counter() - start
    assert calls > 200000
    how = {sig: v for (mod, name, sig), v in flintlang.jit_report().items() if name == "skip_ws"}
    assert how[("str", "int")].startswith("native")
    assert took < 20, took


def test_settled_scalar_calls_still_pick_the_right_signature(tmp_path):
    # Once a native function with scalar arguments is settled, its calls skip the signature check and the
    # native side turns away arguments that do not fit. Each call here must still give Python's answer.
    m = load(tmp_path, """
        from flintlang import jit

        K = 3

        @jit
        def scale(x: int, n: int) -> int:
            s = 0
            for i in range(n):
                s += x * K + i
            return s
    """)
    py = m.scale.__wrapped__
    calls = [(j, 50) for j in range(20)] + [
        (True, 5), (1.5, 5), (2**70, 2), (2**61, 5), (-2**63, 0), ("ab", 0), (7, 50)]
    for args in calls:
        got, want = m.scale(*args), py(*args)
        assert (type(got), got) == (type(want), want), args
    m.K = 5  # an inlined constant rebound: compiled again for the new value
    assert m.scale(2, 50) == py(2, 50) == 50 * 10 + sum(range(50))
    how = {sig: v for (mod, name, sig), v in flintlang.jit_report().items() if name == "scale"}
    assert how[("int", "int")].startswith("native")
    assert how[("bool", "int")].startswith("native") and how[("float", "int")].startswith("native")
