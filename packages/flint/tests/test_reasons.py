"""reasons.py: every reason Flint can give has a stable code. A new message with no code fails here."""
import ast
import os
import re

from flintlang import compiler, hybrid, reasons

SRC = os.path.dirname(compiler.__file__)


def source(name):
    with open(os.path.join(SRC, name)) as f:
        return f.read()


def render(n):
    """The message an expression builds, with each formatted value as "x"; None if it is not built from literals.
    A conditional message gives each of its branches."""
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return [n.value]
    if isinstance(n, ast.JoinedStr):
        return ["".join(v.value if isinstance(v, ast.Constant) else "x" for v in n.values)]
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        a, b = render(n.left), render(n.right)
        return None if a is None or b is None else [x + y for x in a for y in b]
    if isinstance(n, ast.IfExp):
        a, b = render(n.body), render(n.orelse)
        return None if a is None or b is None else a + b
    return None


def uncoded(messages):
    return [m for m in messages if reasons.code(m) == "F-OTHER"]


def test_codes_are_unique_and_each_example_gets_its_own():
    codes = [r.code for r in reasons.REASONS]
    assert len(codes) == len(set(codes))
    for r in reasons.REASONS:
        assert re.fullmatch(r"F-[A-Z0-9]+(-[A-Z0-9]+)*", r.code), r.code
        assert r.what and r.fix and "\n" not in r.fix
        assert reasons.code(r.example) == r.code, (r.code, r.example, reasons.code(r.example))
        assert reasons.code("python: line 12: " + r.example) == r.code
        assert reasons.code("native, but a call fell back to python (" + r.example + ")") == r.code


def test_reasons_as_flint_reports_them():
    assert reasons.code("native, but a call fell back to python (wrong number of arguments)") == "F-ARITY"
    assert reasons.code("python: line 9: reads global LINES (a list, which native code may not share with Python)") \
        == "F-GLOBAL-CONTAINER"
    assert reasons.code("python: line 9: reads global FENCE (a Pattern); only int ...") == "F-GLOBAL-LIBRARY"
    assert reasons.code("python: argument 1 is a defaultdict") == "F-COLLECTION-ARG"
    assert reasons.code("python: line 21: a Python value meets a Flint none") == "F-NONE"
    assert reasons.code("app.py:3: class inheritance is not in Flint v0") == "F-INHERIT"
    assert reasons.code("restarted in CPython: int() of non-ASCII text") == "F-NONASCII-INT"
    assert reasons.code("python: something nobody has seen") == "F-OTHER"


def test_every_flint_error_the_compiler_raises_has_a_code():
    """Each FlintError(node, message, ...) in compiler.py: its message, with the formatted parts as "x"."""
    tree = ast.parse(source("compiler.py"))
    msgs, dynamic = [], []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "FlintError" and len(n.args) >= 2:
            got = render(n.args[1])
            if got is None:
                dynamic.append(ast.unparse(n.args[1]))
            else:
                msgs += got
    assert len(msgs) > 150
    assert uncoded(msgs) == []
    # The messages built at run time: UNSUPPORTED's.
    assert sorted(dynamic) == ["msg", "msg"]
    assert uncoded([m for m, _ in compiler.UNSUPPORTED.values()]) == []
    assert uncoded(["'utf-8' codec can't decode byte 0xff in position 0: invalid start byte",
                    "unknown encoding: latin-9", "encoding problem: utf-8 with BOM"]) == []


def literal_args(src, fn, pos):
    """The messages at argument `pos` of each call of `fn` in a C++ source (adjacent literals joined, a
    stringized macro argument as "x")."""
    out = []
    for m in re.finditer(re.escape(fn) + r"\(((?:[^()\"]|\"(?:[^\"\\]|\\.)*\"|\([^()]*\))*)\)", src):
        parts = [p.strip() for p in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", m.group(1))]
        if len(parts) > pos and parts[pos].startswith('"'):
            out.append("".join(lit if lit or not macro else "x"
                               for lit, macro in re.findall(r'"((?:[^"\\]|\\.)*)"|(#\w+)', parts[pos])))
    return out


def runtime_whys():
    out = []
    for name in ("runtime/flint.h", "runtime/flint_py.h", "compiler.py"):
        src = source(name)
        for fn, pos in (("beyond_native", 0), ("rerun_in_python", 0), ("check_text", 2), ("need_ascii", 2),
                        ("fallback", 0)):
            out += literal_args(src, fn, pos)
        out += re.findall(r'die\("FlintFallback", "([^"]*)"\)', src)
    return [w.replace('\\"', '"') for w in out]


def test_every_reason_a_native_run_restarts_or_falls_back_for_has_a_code():
    whys = runtime_whys()
    assert len(whys) > 20
    assert "int() of non-ASCII text" in whys and "an int outgrew 64 bits" in whys
    assert uncoded(whys) == []


def test_every_hybrid_fallback_has_a_code():
    tree = ast.parse(source("hybrid.py"))
    msgs = []
    for n in ast.walk(tree):
        # self.no(name, sig, why) and report[...] = "python: ..." / "native, but ..."
        if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "no" and len(n.args) == 3:
            got = render(n.args[2])
            if got is not None:
                msgs += got
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Subscript) \
                and getattr(n.targets[0].value, "attr", None) == "report":
            got = render(n.value)
            # "argument x is x": unsupported_value(), checked below on the values it describes
            msgs += [m for m in got or [] if m not in ("native", "python: argument x is x")]
    assert len(msgs) >= 7
    assert uncoded([m.replace("(x)", "(wrong number of arguments)") for m in msgs]) == []
    values = ["\ud800", 2**70, None, [], {}, set(), (), [2**70], [1, "a"], {"a": None}, len, print, object(),
              __import__("collections").Counter("ab"), __import__("collections").deque([1]), bytearray(b"x"),
              __import__("pathlib").Path("."), __import__("random").Random(1), __import__("argparse").Namespace()]
    for v in values:
        why = "argument 1 is " + hybrid.unsupported_value(v)
        assert reasons.code(why) != "F-OTHER", why


def test_every_reason_advise_finds_has_a_code():
    from flintlang import advise
    tree = ast.parse("class C:\n    def m(self):\n        for x in y: pass\n\nasync def a():\n    for x in y: pass\n\n"
                     "def f():\n    def g():\n        for x in y: pass\n\nfor i in y: pass\n")
    whys = [u["why"] for u in advise.units(tree).values() if u["why"]]
    assert len(whys) == 4
    assert [reasons.code(w) for w in whys] == ["F-METHOD", "F-ASYNC", "F-NESTED-FN", "F-MODULE-LOOP"]
    assert uncoded(["called with keyword arguments", "f() is decorated", "imports re, json"]) == []


def test_backend_and_source_errors_have_codes():
    assert reasons.code(str(compiler.cxx_failed(type("R", (), {"stderr": "", "returncode": -9})(), "x.cpp", None))) \
        == "F-NO-CXX"
    assert reasons.code("flint: can't open file 'a.py': [Errno 2] No such file or directory") == "F-NO-FILE"
    assert reasons.code("flint: can't decode file 'a.py': invalid or missing encoding declaration for 'a.py'") \
        == "F-SOURCE-ENCODING"
    assert reasons.code("flint: can't decode file 'a.py': 'utf-8' codec can't decode byte 0xff in position 0: invalid start byte") \
        == "F-SOURCE-ENCODING"
