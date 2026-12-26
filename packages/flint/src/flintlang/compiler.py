#!/usr/bin/env python3
"""flintc: compiles a Flint program to a native binary.

Flint's syntax is Python's, so models write it fluently. Its semantics are
chosen for speed: int is 64-bit, str is a byte string, every variable has one
static type inferred from use. The program is parsed with Python's own parser,
typed by unification, emitted as C++ against runtime/flint.h, and built with
clang++ or g++ at -O2, using a cached precompiled header with clang++.

  flint build main.py -o prog     compile
  flint run main.py [args]        compile (cached) and run
  flint emit main.py              print the generated C++
  flint build main.py --web -o app.js   WebAssembly for the browser (@export functions)
  flint init [dir]                make Claude Code write Flint in that project
"""
import ast
import hashlib
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)  # the directory holding the flintlang package
RUNTIME = os.path.join(HERE, "runtime", "flint.h")
CACHE = os.environ.get("FLINT_CACHE", os.path.join(os.path.expanduser("~"), ".cache", "flint"))


def _default_cxx():
    # clang++ everywhere it exists. Many Linux systems ship g++ without clang, and Flint builds
    # with either, so fall back rather than fail on a missing compiler. FLINT_CXX always wins.
    if os.environ.get("FLINT_CXX"):
        return os.environ["FLINT_CXX"]
    return "clang++" if shutil.which("clang++") or not shutil.which("g++") else "g++"


CXX = _default_cxx()
# -pthread: the runtime starts a worker thread. macOS links pthread from libSystem either way,
# Linux needs it named. -ffp-contract=off: no fused multiply-add, same rounding as Python.
CXXFLAGS = ["-std=c++20", "-O2", "-w", "-pthread", "-ffp-contract=off"]


def uses_pch(cxx=None):
    """Only clang takes -include-pch and the .pch format. g++ precompiled headers are a
    different mechanism, so with g++ (or anything else) the header is parsed each build."""
    return "clang" in os.path.basename(cxx or CXX).lower()


def ext_link_flags(platform=None):
    """Link flags for a CPython extension. macOS leaves Python symbols to be found in the
    interpreter at load time. Linux ELF shared objects allow undefined symbols by default,
    so -shared -fPIC is enough there and libpython stays unlinked."""
    flags = ["-shared", "-fPIC"]
    if (platform or sys.platform) == "darwin":
        flags += ["-undefined", "dynamic_lookup"]
    return flags


def python_config():
    """The python-config for the running interpreter, not whatever python3 is on PATH.
    On Linux those are often different Pythons (a uv or venv interpreter beside a system
    python3), and embedding the wrong one fails to compile or to load. FLINT_PYCONFIG wins."""
    if os.environ.get("FLINT_PYCONFIG"):
        return os.environ["FLINT_PYCONFIG"]
    import sysconfig
    names = [f"python{sysconfig.get_config_var('py_version_short')}-config", "python3-config"]
    for base in (os.path.dirname(sys.executable), os.path.join(sys.base_prefix, "bin")):
        for name in names:
            candidate = os.path.join(base, name)
            if os.path.exists(candidate):
                return candidate
    return "python3-config"


_version = None


def version_hash():
    """Changes whenever the compiler, the runtime or the hybrid runner changes."""
    global _version
    if _version is None:
        h = hashlib.sha1()
        for f in ("compiler.py", "hybrid.py", os.path.join("runtime", "flint.h"), os.path.join("runtime", "flint_py.h")):
            with open(os.path.join(HERE, f), "rb") as fh:
                h.update(fh.read())
        # Cached binaries, extensions and hybrid decisions key on this hash, so switching
        # compiler or platform must not reuse what another compiler built.
        h.update(" ".join([CXX, sys.platform] + CXXFLAGS).encode())
        _version = h.hexdigest()[:12]
    return _version


class FlintError(Exception):
    def __init__(self, node, msg, fix=None):
        super().__init__(msg)
        self.line = getattr(node, "lineno", 0)
        self.col = getattr(node, "col_offset", 0) + 1
        self.msg = msg
        self.fix = fix


# ---------- types: union-find nodes holding an optional concrete type

class TV:
    __slots__ = ("parent", "t")

    def __init__(self, t=None):
        self.parent = None
        self.t = t


class T:
    __slots__ = ("k", "a")

    def __init__(self, k, *a):
        self.k = k
        self.a = list(a)


def find(x):
    root = x
    while root.parent is not None:
        root = root.parent
    while x.parent is not None and x.parent is not root:
        x.parent, x = root, x.parent
    return root


def mk(k, *a):
    return TV(T(k, *a))


def kind(tv):
    t = find(tv).t
    return t.k if t else None


def arg(tv, i):
    return find(tv).t.a[i]


NUM = {"bool": 0, "int": 1, "float": 2}
PY_MINOR = sys.version_info.minor  # Python behaviour that changed between versions follows this one
SCALAR = {"int", "float", "bool", "str"}


def show(tv):
    t = find(tv).t
    if t is None:
        return "?"
    if t.k in ("list", "set", "deque", "iter"):
        return f"{t.k}[{show(t.a[0])}]"
    if t.k == "dict":
        return f"dict[{show(t.a[0])}, {show(t.a[1])}]"
    if t.k == "tuple":
        return "tuple[" + ", ".join(show(x) for x in t.a) + "]"
    return t.k


def unify(a, b, node):
    a, b = find(a), find(b)
    if a is b:
        return
    if a.t is None:
        a.parent = b
        return
    if b.t is None:
        b.parent = a
        return
    ka, kb = a.t.k, b.t.k
    if ka == kb:
        if len(a.t.a) != len(b.t.a):
            raise FlintError(node, f"type mismatch: {show(a)} vs {show(b)}")
        b.parent = a
        for x, y in zip(a.t.a, b.t.a):
            unify(x, y, node)
        return
    if ka in NUM and kb in NUM:
        if NUM[ka] < NUM[kb]:
            a, b = b, a
        b.parent = a
        return
    if "py" in (ka, kb):
        raise FlintError(node, f"a Python value meets a Flint {kb if ka == 'py' else ka}",
                         "convert at the boundary with int(...), float(...) or str(...)")
    raise FlintError(node, f"type mismatch: {show(a)} vs {show(b)}",
                     "a Flint variable, list element or dict value holds one type; use a separate name")


MODULES = {"sys", "math", "heapq", "collections", "string", "bisect", "functools", "itertools"}
BUILTINS = {"print", "len", "range", "enumerate", "zip", "sorted", "reversed", "list", "set", "dict", "tuple",
            "int", "float", "str", "bool", "ord", "chr", "abs", "min", "max", "sum", "any", "all", "map",
            "input", "iter", "next", "divmod", "pow", "round", "open", "exit", "quit", "repr", "bytearray",
            "bytes"}
IMPORTABLE = {
    "collections": {"deque", "defaultdict", "Counter"},
    "heapq": {"heappush", "heappop", "heapify", "heappushpop", "heapreplace"},
    "math": {"sqrt", "floor", "ceil", "log", "log2", "log10", "exp", "sin", "cos", "tan", "atan2", "hypot",
             "gcd", "isqrt", "inf", "pi", "e", "fabs", "pow", "lcm", "comb", "factorial", "atan", "asin", "acos"},
    "sys": {"stdin", "stdout", "stderr", "exit", "setrecursionlimit", "maxsize", "argv"},
    "string": {"ascii_lowercase", "ascii_uppercase", "ascii_letters", "digits"},
    "bisect": {"bisect_left", "bisect_right", "insort"},
    "js": {"export"},
}
MATH_FLOAT = {"sqrt", "log", "log2", "log10", "exp", "sin", "cos", "tan", "atan2", "hypot", "fabs", "pow",
              "atan", "asin", "acos"}
UNSUPPORTED = {
    ast.ClassDef: ("classes are not in Flint v0", "use tuples, or parallel lists or dicts"),
    ast.Try: ("try/except is not in Flint v0", "check the condition before the operation"),
    ast.AsyncFunctionDef: ("async is not in Flint v0", None),
    ast.Yield: ("generators are not in Flint v0", "build and return a list"),
    ast.Starred: ("*args unpacking is not in Flint v0", "pass values one by one"),
}


# Keyword arguments and argument counts the compiler implements. Anything else is an error (so the
# function runs in CPython) rather than an argument that is silently ignored.
BUILTIN_KW = {"print": {"sep", "end", "file", "flush"}, "sorted": {"key", "reverse"}, "min": {"key"},
              "max": {"key"}, "enumerate": {"start"}, "open": {"mode", "encoding", "newline", "errors"}}
METHOD_KW = {("list", "sort"): {"key", "reverse"}}
# Parameters that may be given by keyword: they are moved into their positional slot.
POSITIONAL = {"sum": ["iterable", "start"], "round": ["number", "ndigits"], "int": ["x", "base"],
              "pow": ["base", "exp", "mod"], ("str", "split"): ["sep", "maxsplit"],
              ("str", "rsplit"): ["sep", "maxsplit"], ("str", "splitlines"): ["keepends"],
              ("str", "expandtabs"): ["tabsize"], ("str", "replace"): ["old", "new", "count"]}
NONE_DEFAULT = {"sep"}  # a keyword-only call such as s.split(maxsplit=1) fills these with None
MAX_ARGS = {"next": 1, "map": 2, "iter": 1, "str": 1, "repr": 1, "collections.deque": 1, "list": 1, "set": 1,
            "tuple": 1, "sorted": 1, "reversed": 1, "any": 1, "all": 1, "len": 1, "abs": 1, "ord": 1, "chr": 1,
            "bool": 1, "float": 1, "enumerate": 2, "sum": 2, "int": 2, "round": 2, "pow": 3, "divmod": 2,
            "input": 1, "dict.fromkeys": 2, "open": 2, "bytearray": 1, "bytes": 1, "range": 3,
            "collections.Counter": 1, "collections.defaultdict": 1}


def check_args(n, name, key):
    """Moves keyword arguments into their positional slots and rejects any the compiler would ignore."""
    pos = POSITIONAL.get(key)
    if pos and n.keywords:
        args = list(n.args)
        rest = []
        for k in n.keywords:
            if k.arg in pos and pos.index(k.arg) >= len(n.args):
                i = pos.index(k.arg)
                while len(args) <= i:
                    args.append(None)
                args[i] = k.value
            else:
                rest.append(k)
        for i, a in enumerate(args):
            if a is None:
                if pos[i] not in NONE_DEFAULT:
                    raise FlintError(n, f"{name}() with {pos[i]} left out is not in Flint v0")
                args[i] = ast.copy_location(ast.Constant(None), n)
        n.args, n.keywords = args, rest
    allowed = (BUILTIN_KW if isinstance(key, str) else METHOD_KW).get(key, set())
    for k in n.keywords:
        if k.arg not in allowed:
            raise FlintError(n, f"{name}() with keyword {k.arg}= is not in Flint v0")
    if isinstance(key, str) and len(n.args) > MAX_ARGS.get(key, 99):
        raise FlintError(n, f"{name}() with {len(n.args)} arguments is not in Flint v0")
    if key in ("min", "max") and len(n.args) > 1 and n.keywords:
        raise FlintError(n, f"{name}() of several values with key= is not in Flint v0", f"{name}([a, b], key=...)")


# set methods taking iterables, and what they return
SET_METHODS = {"update": "none", "union": "set", "intersection": "set", "difference": "set",
               "symmetric_difference": "set", "intersection_update": "none", "difference_update": "none",
               "symmetric_difference_update": "none", "issubset": "bool", "issuperset": "bool", "isdisjoint": "bool"}
SET_FN = {"union": "s_union", "intersection": "s_inter", "difference": "s_diff", "symmetric_difference": "s_symdiff",
          "intersection_update": "s_inter_update", "difference_update": "s_diff_update",
          "symmetric_difference_update": "s_symdiff_update", "issubset": "s_issubset", "issuperset": "s_issuperset",
          "isdisjoint": "s_isdisjoint"}


def is_const(e):
    """True if CPython folds `e` to a constant, which makes a display of 3+ of them a frozenset constant."""
    if isinstance(e, ast.Constant):
        return True
    if isinstance(e, ast.UnaryOp) and isinstance(e.op, (ast.USub, ast.UAdd, ast.Invert)):
        return is_const(e.operand) and not isinstance(e.operand, ast.Tuple)
    if isinstance(e, ast.Tuple):
        return all(is_const(x) for x in e.elts)
    if isinstance(e, ast.BinOp) and isinstance(e.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
                                                      ast.LShift, ast.RShift, ast.BitAnd, ast.BitOr, ast.BitXor)):
        if not (is_const(e.left) and is_const(e.right)):
            return False
        try:
            v = eval(compile(ast.Expression(e), "<const>", "eval"), {"__builtins__": {}})
        except Exception:  # noqa: BLE001 - CPython does not fold an expression that raises
            return False
        return type(v) in (int, float)
    return False


class Fn:
    def __init__(self, node):
        self.node = node
        self.name = node.name
        self.params = [a.arg for a in node.args.args]
        self.ptv = {p: TV() for p in self.params}
        self.ret = TV()
        self.locals = {}
        self.globals = set()
        self.called = False
        self.returns_value = False
        self.export = False


def assigned_names(body):
    """Names a Python function body binds, not counting nested comprehensions and lambdas."""
    names, glob = set(), set()

    def target(t):
        if isinstance(t, ast.Name):
            names.add(t.id)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for e in t.elts:
                target(e)

    def walk(stmts):
        for s in stmts:
            if isinstance(s, ast.Assign):
                for t in s.targets:
                    target(t)
            elif isinstance(s, (ast.AugAssign, ast.AnnAssign)):
                target(s.target)
            elif isinstance(s, ast.For):
                target(s.target)
                walk(s.body)
                walk(s.orelse)
            elif isinstance(s, (ast.While, ast.If)):
                walk(s.body)
                walk(s.orelse)
            elif isinstance(s, ast.With):
                for item in s.items:
                    if item.optional_vars is not None:
                        target(item.optional_vars)
                walk(s.body)
            elif isinstance(s, ast.Global):
                glob.update(s.names)
    walk(body)
    return names - glob, glob


def ascii_only(node, v):
    """Native strings are bytes with ASCII semantics, so non-ASCII text is left to CPython."""
    if any(c > 127 for c in (v.encode("utf-8", "surrogatepass") if isinstance(v, str) else v)):
        raise FlintError(node, "non-ASCII text is not in native Flint yet (it runs in CPython)")


def cstr(s):
    b = s.encode("utf-8") if isinstance(s, str) else s
    out = []
    for c in b:
        if c in (34, 92):
            out.append("\\" + chr(c))
        elif 32 <= c < 127:
            out.append(chr(c))
        else:
            out.append("\\%03o" % c)
    return f'Str("{"".join(out)}", {len(b)})'


class Compiler:
    def __init__(self, path):
        self.path = path
        self.nt = {}        # id(expr) -> TV
        self.bind = {}      # id(Name) -> C++ name
        self.ck = {}        # id(Call) -> how to emit it
        self.itk = {}       # id(iterable expr) -> how to loop over it
        self.cid = {}       # id(comprehension or lambda) -> scope number
        self.names = {}     # imported or aliased name -> canonical builtin
        self.fns = {}
        self.globals = {}
        self.cur = None
        self.scopes = []
        self.final = False
        self.tmp = 0
        self.ext = None     # extension mode: (module name, [exported function names])
        self.pymods = {}    # local name -> Python module, e.g. np -> numpy
        self.pyfrom = {}    # local name -> (module, attr) from `from numpy import array`
        self.known = {}     # hybrid: module globals that exist in Python but are not passed in -> what they are

    # ----- name resolution

    def scope_no(self, node):
        return self.cid.setdefault(id(node), len(self.cid))

    def lookup(self, name, node):
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        if self.cur and name in self.cur.locals:
            return self.cur.locals[name]
        if name in self.globals:
            return self.globals[name]
        return None

    def canonical(self, node):
        """Dotted builtin name for a Name/Attribute chain, e.g. 'math.sqrt', or None."""
        if isinstance(node, ast.Name):
            if self.lookup(node.id, node) or node.id in self.fns or node.id in self.pymods or node.id in self.pyfrom:
                return None
            if node.id in self.names:
                return self.names[node.id]
            if node.id in MODULES:
                return node.id
            if node.id in BUILTINS:
                return node.id
            return None
        if isinstance(node, ast.Attribute):
            base = self.canonical(node.value)
            if base is None:
                return None
            full = f"{base}.{node.attr}"
            return full
        return None

    # ----- inference driver

    def infer(self, tree):
        for s in tree.body:
            if isinstance(s, ast.FunctionDef):
                if s.name in self.fns:
                    raise FlintError(s, f"function {s.name} is defined twice")
                self.fns[s.name] = Fn(s)
                for dec in s.decorator_list:
                    if not (isinstance(dec, ast.Name) and dec.id == "export"):
                        raise FlintError(dec, "the only decorator is @export (from js import export)")
                    fn = self.fns[s.name]
                    fn.export = fn.called = True
                    if any(a.annotation is None for a in s.args.args):
                        raise FlintError(s, f"exported {s.name}() needs annotated parameters", "e.g. def step(dt: float) -> list[float]:")
            elif isinstance(s, ast.Import):
                for a in s.names:
                    if a.name in MODULES and a.name in IMPORTABLE:
                        if a.asname:
                            self.names[a.asname] = a.name
                    else:
                        # Not native: call it through embedded CPython.
                        local = a.asname or a.name.split(".")[0]
                        self.pymods[local] = a.name if a.asname else a.name.split(".")[0]
            elif isinstance(s, ast.ImportFrom):
                for a in s.names:
                    if s.module in IMPORTABLE and a.name in IMPORTABLE[s.module]:
                        self.names[a.asname or a.name] = f"{s.module}.{a.name}"
                    elif s.module in IMPORTABLE:
                        raise FlintError(s, f"{s.module}.{a.name} is not available in Flint v0")
                    else:
                        self.pyfrom[a.asname or a.name] = (s.module, a.name)
        main_body = [s for s in tree.body if not isinstance(s, (ast.FunctionDef, ast.Import, ast.ImportFrom))]
        for s in main_body:
            if isinstance(s, ast.Assign) and len(s.targets) == 1 and isinstance(s.targets[0], ast.Name):
                c = self.canonical(s.value)
                if c and c not in MODULES and not c.startswith("math.") and c not in ("sys.maxsize",) \
                        and not c.startswith("string."):
                    self.names[s.targets[0].id] = c
                    s.flint_alias = True
        self.main_body = [s for s in main_body if not getattr(s, "flint_alias", False)]
        gnames, _ = assigned_names(self.main_body)
        self.globals = {n: (TV(), f"gv_{n}") for n in sorted(gnames)}
        for fn in self.fns.values():
            loc, glob = assigned_names(fn.node.body)
            fn.globals = glob
            for g in glob:
                self.globals.setdefault(g, (TV(), f"gv_{g}"))
            fn.locals = {p: (fn.ptv[p], f"v_{p}") for p in fn.params}
            for n in sorted(loc):
                fn.locals.setdefault(n, (TV(), f"v_{n}"))
            for a in fn.node.args.args:
                if a.annotation is not None:
                    unify(fn.ptv[a.arg], self.annot(a.annotation), a)
            if fn.node.returns is not None:
                unify(fn.ret, self.annot(fn.node.returns), fn.node)
        for i in range(12):
            self.final = i == 11
            self.cur = None
            for s in self.main_body:
                self.i_stmt(s)
            for fn in self.fns.values():
                if fn.called:
                    self.cur = fn
                    defaults = fn.node.args.defaults
                    for p, d in zip(fn.params[len(fn.params) - len(defaults):], defaults):
                        unify(fn.ptv[p], self.ex(d), d)
                    for s in fn.node.body:
                        self.i_stmt(s)
            self.cur = None

    def infer_with_exports(self, tree, exports):
        orig = Fn.__init__

        def init(fn, node):
            orig(fn, node)
            if node.name in exports:
                fn.called = True
        Fn.__init__ = init
        try:
            self.infer(tree)
        finally:
            Fn.__init__ = orig

    def annot(self, a):
        if isinstance(a, ast.Constant) and isinstance(a.value, str):
            a = ast.parse(a.value, mode="eval").body
        if isinstance(a, ast.Name):
            simple = {"int": "int", "float": "float", "str": "str", "bool": "bool", "bytes": "bytes"}
            if a.id in simple:
                return mk(simple[a.id])
            if a.id in ("list", "List"):
                return mk("list", TV())
            if a.id in ("dict", "Dict"):
                return mk("dict", TV(), TV())
            if a.id in ("set", "Set"):
                return mk("set", TV())
        if isinstance(a, ast.Constant) and a.value is None:
            return mk("none")
        if isinstance(a, ast.Subscript):
            base = a.value.id if isinstance(a.value, ast.Name) else getattr(a.value, "attr", "")
            args = a.slice.elts if isinstance(a.slice, ast.Tuple) else [a.slice]
            ts = [self.annot(x) for x in args]
            if base in ("list", "List"):
                return mk("list", ts[0])
            if base in ("set", "Set"):
                return mk("set", ts[0])
            if base in ("deque",):
                return mk("deque", ts[0])
            if base in ("dict", "Dict", "defaultdict"):
                return mk("dict", ts[0], ts[1])
            if base in ("tuple", "Tuple"):
                return mk("tuple", *ts)
        return TV()

    # ----- statements (inference)

    def need(self, node, what):
        if self.final:
            raise FlintError(node, f"cannot infer the type of {what}",
                             "add an annotation, e.g. `xs: list[int] = []`")

    def i_stmt(self, s):
        for t, (msg, fix) in UNSUPPORTED.items():
            if isinstance(s, t):
                raise FlintError(s, msg, fix)
        if isinstance(s, ast.Expr):
            if not isinstance(s.value, ast.Constant):  # a docstring is not code
                self.ex(s.value)
        elif isinstance(s, ast.With):
            for item in s.items:
                v = self.ex(item.context_expr)
                if kind(v) not in ("file", "fileb", "stdin", None):
                    raise FlintError(s, "with only works with open(...) in Flint v0")
                if item.optional_vars is not None:
                    self.i_assign(item.optional_vars, v)
            for b in s.body:
                self.i_stmt(b)
        elif isinstance(s, ast.Assign):
            v = self.ex(s.value)
            for t in s.targets:
                self.i_assign(t, v)
        elif isinstance(s, ast.AnnAssign):
            tv = self.annot(s.annotation)
            if s.value is not None:
                unify(tv, self.ex(s.value), s)
            self.i_assign(s.target, tv)
        elif isinstance(s, ast.AugAssign):
            tt = self.ex(s.target)
            vt = self.ex(s.value)
            r = self.binop_type(s, s.op, tt, vt)
            if r is not None:
                unify(tt, r, s)
        elif isinstance(s, ast.For):
            el = self.i_iter(s.iter)
            if el is not None:
                self.i_assign(s.target, el)
            for b in s.body + s.orelse:
                self.i_stmt(b)
        elif isinstance(s, ast.While):
            self.ex(s.test)
            for b in s.body + s.orelse:
                self.i_stmt(b)
        elif isinstance(s, ast.If):
            if not self.is_main_guard(s.test):
                self.ex(s.test)
            for b in s.body + s.orelse:
                self.i_stmt(b)
        elif isinstance(s, ast.Return):
            if self.cur is None:
                raise FlintError(s, "return outside a function")
            if s.value is not None:
                self.cur.returns_value = True
                unify(self.cur.ret, self.ex(s.value), s)
        elif isinstance(s, ast.Assert):
            self.ex(s.test)
        elif isinstance(s, ast.Delete):
            for t in s.targets:
                if not isinstance(t, ast.Subscript):
                    raise FlintError(s, "del only removes a list item or dict key in Flint v0")
                self.ex(t.value)
                self.ex(t.slice)
        elif isinstance(s, (ast.Pass, ast.Break, ast.Continue, ast.Global, ast.Import, ast.ImportFrom, ast.Nonlocal)):
            pass
        elif isinstance(s, ast.FunctionDef):
            raise FlintError(s, "nested functions are not in Flint v0", "define it at the top level")
        else:
            raise FlintError(s, f"{type(s).__name__} statements are not in Flint v0")

    def is_main_guard(self, test):
        return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__")

    def i_assign(self, t, v):
        if isinstance(t, ast.Name):
            b = self.lookup(t.id, t)
            if b is None:
                raise FlintError(t, f"cannot assign to {t.id} here")
            self.bind[id(t)] = b[1]
            self.nt[id(t)] = b[0]
            unify(b[0], v, t)
        elif isinstance(t, (ast.Tuple, ast.List)):
            k = kind(v)
            if k == "tuple":
                if len(arg_list(v)) != len(t.elts):
                    raise FlintError(t, f"cannot unpack {show(v)} into {len(t.elts)} names")
                for e, et in zip(t.elts, arg_list(v)):
                    self.i_assign(e, et)
            elif k in ("list", "deque"):
                for e in t.elts:
                    self.i_assign(e, arg(v, 0))
            elif k is None:
                self.need(t, "the value being unpacked")
            else:
                raise FlintError(t, f"cannot unpack a {show(v)}")
        elif isinstance(t, ast.Attribute) and kind(self.ex(t.value)) == "py":
            pass
        elif isinstance(t, ast.Subscript) and kind(self.ex(t.value)) == "py":
            self.i_pykey(t.slice)
        elif isinstance(t, ast.Subscript):
            c = self.ex(t.value)
            k = kind(c)
            if isinstance(t.slice, ast.Slice):
                if k != "list":
                    raise FlintError(t, "slice assignment only works on lists", "assign items in a loop; loops are fast")
                for p in (t.slice.lower, t.slice.upper, t.slice.step):
                    if p is not None:
                        unify(self.ex(p), mk("int"), p)
                unify(c, v, t)
                return
            if k in ("list", "deque"):
                unify(self.ex(t.slice), mk("int"), t)
                unify(arg(c, 0), v, t)
            elif k == "dict":
                unify(arg(c, 0), self.ex(t.slice), t)
                unify(arg(c, 1), v, t)
            elif k is None:
                self.ex(t.slice)
                self.need(t, "the container being assigned into")
            else:
                raise FlintError(t, f"cannot assign into a {show(c)}")
        else:
            raise FlintError(t, "unsupported assignment target")

    # ----- expressions (inference)

    def ex(self, n):
        tv = self.nt.get(id(n))
        if tv is None:
            tv = self.nt[id(n)] = TV()
        r = self._ex(n)
        if r is not None and r is not tv:
            unify(tv, r, n)
        return tv

    def _ex(self, n):
        if isinstance(n, ast.Constant):
            v = n.value
            if isinstance(v, bool):
                return mk("bool")
            if isinstance(v, int):
                if not -2**63 <= v < 2**63:
                    raise FlintError(n, "integer literal does not fit in 64 bits")
                return mk("int")
            if isinstance(v, float):
                return mk("float")
            if isinstance(v, str):
                ascii_only(n, v)
                return mk("str")
            if isinstance(v, bytes):
                return mk("bytes")
            if v is None:
                return mk("none")
            raise FlintError(n, f"unsupported literal {v!r}")
        if isinstance(n, ast.Name):
            if n.id == "__name__":
                return mk("str")
            b = self.lookup(n.id, n)
            if b is not None:
                self.bind[id(n)] = b[1]
                return b[0]
            if n.id in self.pymods:
                self.bind[id(n)] = f"pm_{n.id}()"
                return mk("py")
            if n.id in self.pyfrom:
                self.bind[id(n)] = f"pf_{n.id}()"
                return mk("py")
            c = self.canonical(n)
            if c in ("math.inf", "math.pi", "math.e"):
                return mk("float")
            if c == "sys.maxsize":
                return mk("int")
            if c and c.startswith("string."):
                return mk("str")
            if n.id in self.fns or self.known.get(n.id) == "a function":
                raise FlintError(n, f"{n.id} is a function; Flint v0 only calls functions, it does not pass them around")
            if n.id in self.known:
                raise FlintError(n, f"reads global {n.id} ({self.known[n.id]}); only int, float, str and bool "
                                    "globals, and tuples of them, reach native code")
            raise FlintError(n, f"name {n.id} is not defined")
        if isinstance(n, ast.Attribute):
            c = self.canonical(n)
            if c in ("sys.stdin",):
                return mk("stdin")
            if c == "sys.stdin.buffer":
                return mk("stdinb")
            if c == "sys.stdout.buffer":
                return mk("stdoutb")
            if c == "sys.stdout":
                return mk("stdout")
            if c == "sys.stderr":
                return mk("stderr")
            if c in ("math.inf", "math.pi", "math.e", "math.tau"):
                return mk("float")
            if c == "sys.maxsize":
                return mk("int")
            if c == "sys.argv":
                return mk("list", mk("str"))
            if c and c.startswith("string."):
                return mk("str")
            if c is None and kind(self.ex(n.value)) == "py":
                return mk("py")
            raise FlintError(n, f"attribute .{n.attr} is not supported here")
        if isinstance(n, ast.BinOp):
            return self.binop_type(n, n.op, self.ex(n.left), self.ex(n.right))
        if isinstance(n, ast.UnaryOp):
            o = self.ex(n.operand)
            if isinstance(n.op, ast.Not):
                return mk("bool")
            if isinstance(n.op, ast.Invert):
                return mk("int") if kind(o) != "py" else o
            if kind(o) == "bool":
                return mk("int")
            return o
        if isinstance(n, ast.BoolOp):
            ts = [self.ex(v) for v in n.values]
            if all(kind(t) == "bool" for t in ts):
                return mk("bool")
            if any(kind(t) is None for t in ts):
                return None
            if len({kind(t) for t in ts} - {"bool"}) > 1 or "bool" in {kind(t) for t in ts}:
                return mk("bool")  # mixed operands: only usable as a condition, like `if s and ok:`
            r = TV()
            for t, v in zip(ts, n.values):
                unify(r, t, v)
            return r
        if isinstance(n, ast.Compare):
            kinds = [kind(self.ex(x)) for x in [n.left] + n.comparators]
            if "py" in kinds and len(n.ops) == 1 and not isinstance(n.ops[0], (ast.In, ast.NotIn)):
                return mk("py")
            prev = self.ex(n.left)
            for op, c in zip(n.ops, n.comparators):
                ct = self.ex(c)
                if isinstance(op, (ast.In, ast.NotIn)):
                    k = kind(ct)
                    if k == "dict" or k == "set":
                        unify(arg(ct, 0), prev, n)
                    elif k in ("list", "deque"):
                        unify(arg(ct, 0), prev, n)
                prev = ct
            return mk("bool")
        if isinstance(n, ast.IfExp):
            self.ex(n.test)
            a, b = self.ex(n.body), self.ex(n.orelse)
            unify(a, b, n)
            return a
        if isinstance(n, ast.Call):
            return self.i_call(n)
        if isinstance(n, ast.Subscript):
            c = self.ex(n.value)
            k = kind(c)
            if k == "py":
                self.i_pykey(n.slice)
                return mk("py")
            if isinstance(n.slice, ast.Slice):
                for p in (n.slice.lower, n.slice.upper, n.slice.step):
                    if p is not None:
                        unify(self.ex(p), mk("int"), p)
                if k in ("list", "str", "bytes"):
                    return c
                if k is None:
                    return self.need(n, "the value being sliced")
                raise FlintError(n, f"cannot slice a {show(c)}")
            if k in ("list", "deque"):
                unify(self.ex(n.slice), mk("int"), n)
                return arg(c, 0)
            if k == "str":
                unify(self.ex(n.slice), mk("int"), n)
                return mk("str")
            if k == "bytes":
                unify(self.ex(n.slice), mk("int"), n)
                return mk("int")
            if k == "dict":
                unify(arg(c, 0), self.ex(n.slice), n)
                return arg(c, 1)
            if k == "tuple":
                i = self.const_int(n.slice)
                elts = arg_list(c)
                if i is None:
                    raise FlintError(n, "tuple index must be a constant", "use t[0], t[1], ...")
                if not -len(elts) <= i < len(elts):
                    raise FlintError(n, "tuple index out of range")
                return elts[i]
            if k is None:
                self.ex(n.slice)
                return self.need(n, "the value being indexed")
            raise FlintError(n, f"cannot index a {show(c)}")
        if isinstance(n, ast.List):
            el = TV()
            for e in n.elts:
                unify(el, self.ex(e), e)
            return mk("list", el)
        if isinstance(n, ast.Tuple):
            return mk("tuple", *[self.ex(e) for e in n.elts])
        if isinstance(n, ast.Set):
            el = TV()
            for e in n.elts:
                unify(el, self.ex(e), e)
            return mk("set", el)
        if isinstance(n, ast.Dict):
            k, v = TV(), TV()
            for a, b in zip(n.keys, n.values):
                if a is None:
                    raise FlintError(n, "** in dict literals is not in Flint v0")
                unify(k, self.ex(a), a)
                unify(v, self.ex(b), b)
            return mk("dict", k, v)
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return self.i_comp(n)
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                if isinstance(v, ast.Constant):
                    ascii_only(v, v.value)
                if isinstance(v, ast.FormattedValue):
                    self.ex(v.value)
                    if v.format_spec is not None:
                        for p in v.format_spec.values:
                            if isinstance(p, ast.FormattedValue):
                                raise FlintError(p, "nested {} inside a format spec is not in Flint v0")
            return mk("str")
        if isinstance(n, ast.Lambda):
            raise FlintError(n, "lambda is only allowed as key= or as the function given to map()")
        for t, (msg, fix) in UNSUPPORTED.items():
            if isinstance(n, t):
                raise FlintError(n, msg, fix)
        raise FlintError(n, f"{type(n).__name__} expressions are not in Flint v0")

    def i_pykey(self, key):
        for e in (key.elts if isinstance(key, ast.Tuple) else [key]):
            if isinstance(e, ast.Slice):
                for p in (e.lower, e.upper, e.step):
                    if p is not None:
                        self.ex(p)
            else:
                self.ex(e)

    def const_int(self, n):
        if isinstance(n, ast.Constant) and isinstance(n.value, int):
            return n.value
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub) and isinstance(n.operand, ast.Constant):
            return -n.operand.value
        return None

    def binop_type(self, n, op, a, b):
        ka, kb = kind(a), kind(b)
        if "py" in (ka, kb):
            return mk("py")
        if ka is None or kb is None:
            if isinstance(op, ast.Div):
                return mk("float")
            if ka == "str" and isinstance(op, ast.Mod):
                return mk("str")
            return None
        if isinstance(op, ast.Mod) and ka == "str":
            return mk("str")
        if ka in NUM and kb in NUM:
            if isinstance(op, ast.Div):
                return mk("float")
            if isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor)) and ka == kb == "bool":
                return mk("bool")
            if isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift)):
                return mk("int")
            if isinstance(op, ast.Pow) and (self.const_int(n.right) or 0) < 0:
                return mk("float")  # int ** negative int is a float
            w = max(NUM[ka], NUM[kb], 1)
            return mk("float" if w == 2 else "int")
        if isinstance(op, ast.Add) and ka == kb and ka in ("str", "bytes"):
            return mk(ka)
        if isinstance(op, ast.Mult) and {ka, kb} == {"bytes", "int"}:
            return mk("bytes")
        if isinstance(op, ast.Add) and ka == kb == "list":
            unify(arg(a, 0), arg(b, 0), n)
            return a
        if isinstance(op, ast.Add) and ka == kb == "tuple":
            return mk("tuple", *(arg_list(a) + arg_list(b)))
        if isinstance(op, ast.Mult) and {ka, kb} <= {"str", "int"} and ka != kb:
            return mk("str")
        if isinstance(op, ast.Mult) and {ka, kb} <= {"list", "int"} and ka != kb:
            return a if ka == "list" else b
        if isinstance(op, (ast.BitOr, ast.BitAnd, ast.Sub, ast.BitXor)) and ka == kb == "set":
            unify(arg(a, 0), arg(b, 0), n)
            return mk("set", arg(a, 0))
        raise FlintError(n, f"unsupported operation: {show(a)} {type(op).__name__} {show(b)}")

    def i_comp(self, n):
        sc = {}
        self.scopes.append(sc)
        no = self.scope_no(n)
        try:
            for g in n.generators:
                el = self.i_iter(g.iter)
                for name in sorted(target_names(g.target)):
                    sc.setdefault(name, (TV(), f"c{no}_{name}"))
                if el is not None:
                    self.i_assign(g.target, el)
                for c in g.ifs:
                    self.ex(c)
            if isinstance(n, ast.DictComp):
                return mk("dict", self.ex(n.key), self.ex(n.value))
            e = self.ex(n.elt)
            return mk("set" if isinstance(n, ast.SetComp) else "list", e)
        finally:
            self.scopes.pop()

    def i_lambda(self, lam, argtvs):
        if not isinstance(lam, ast.Lambda):
            return None
        if len(lam.args.args) != len(argtvs):
            raise FlintError(lam, f"this lambda must take {len(argtvs)} argument(s)")
        no = self.scope_no(lam)
        sc = {a.arg: (t, f"l{no}_{a.arg}") for a, t in zip(lam.args.args, argtvs)}
        self.scopes.append(sc)
        try:
            return self.ex(lam.body)
        finally:
            self.scopes.pop()

    def i_iter(self, it):
        """Element type of iterating over `it`, recording how codegen should loop."""
        if isinstance(it, ast.Call):
            c = self.canonical(it.func)
            if c == "range":
                for a in it.args:
                    unify(self.ex(a), mk("int"), a)
                self.itk[id(it)] = ("range",)
                return mk("int")
            if c == "enumerate":
                el = self.i_iter(it.args[0])
                for k in it.keywords:
                    self.ex(k.value)
                if len(it.args) > 1:
                    self.ex(it.args[1])
                self.itk[id(it)] = ("enumerate",)
                return None if el is None else mk("tuple", mk("int"), el)
            if c == "zip":
                els = [self.i_iter(a) for a in it.args]
                self.itk[id(it)] = ("zip",)
                return None if any(e is None for e in els) else mk("tuple", *els)
            if c == "reversed":
                el = self.i_iter(it.args[0])
                self.itk[id(it)] = ("reversed",)
                return el
            if isinstance(it.func, ast.Attribute) and it.func.attr in ("items", "keys", "values") and not it.args:
                d = self.ex(it.func.value)
                if kind(d) == "dict":
                    self.itk[id(it)] = (it.func.attr,)
                    if it.func.attr == "items":
                        return mk("tuple", arg(d, 0), arg(d, 1))
                    return arg(d, 0 if it.func.attr == "keys" else 1)
        t = self.ex(it)
        k = kind(t)
        self.itk[id(it)] = ("value", k)
        if k in ("list", "set", "deque", "iter"):
            return arg(t, 0)
        if k == "dict":
            return arg(t, 0)
        if k == "str":
            return mk("str")
        if k == "bytes":
            return mk("int")
        if k in ("stdin", "file"):
            return mk("str")
        if k in ("stdinb", "fileb"):
            return mk("bytes")
        if k == "py":
            return mk("py")
        if k == "tuple":
            elts = arg_list(t)
            r = TV()
            for e in elts:
                unify(r, e, it)
            return r
        if k is None:
            return self.need(it, "the value being looped over")
        raise FlintError(it, f"cannot loop over a {show(t)}")

    # ----- calls (inference)

    def i_call(self, n):
        f = n.func
        kw = {k.arg: k.value for k in n.keywords}
        if None in kw:
            raise FlintError(n, "**kwargs is not in Flint v0")
        if isinstance(f, ast.Name) and f.id in self.fns and self.lookup(f.id, f) is None:
            return self.i_user(n, self.fns[f.id], kw)
        c = self.canonical(f)
        if c is not None and c not in MODULES:
            check_args(n, c, c)
            kw = {k.arg: k.value for k in n.keywords}
            self.ck[id(n)] = ("b", c)
            return self.i_builtin(n, c, n.args, kw)
        if isinstance(f, ast.Name) and (f.id in self.pymods or f.id in self.pyfrom or
                                        (self.lookup(f.id, f) and kind(self.lookup(f.id, f)[0]) == "py")):
            self.ex(f)
            return self.i_pycall(n, kw)
        if isinstance(f, ast.Attribute):
            recv = self.ex(f.value)
            k = kind(recv)
            if k == "py":
                return self.i_pycall(n, kw)
            if k is None:
                for a in n.args:
                    if not isinstance(a, ast.Lambda):
                        self.ex(a)
                return self.need(n, f"the object .{f.attr}() is called on")
            if k not in ("file", "fileb", "stdin", "stdinb", "stdout", "stdoutb", "stderr"):
                check_args(n, f"{show(recv)}.{f.attr}", (k, f.attr))
                kw = {k.arg: k.value for k in n.keywords}
            self.ck[id(n)] = ("m", k, f.attr)
            return self.i_method(n, recv, k, f.attr, n.args, kw)
        raise FlintError(n, "unsupported call", "call a top-level def or a listed builtin")

    def i_pycall(self, n, kw):
        self.ck[id(n)] = ("py",)
        for a in n.args:
            if isinstance(a, ast.Lambda):
                raise FlintError(a, "Flint cannot pass a lambda to Python yet")
            self.ex(a)
        for v in kw.values():
            self.ex(v)
        return mk("py")

    def i_user(self, n, fn, kw):
        fn.called = True
        self.ck[id(n)] = ("user", fn.name)
        args = list(n.args)
        if len(args) > len(fn.params):
            raise FlintError(n, f"{fn.name}() takes {len(fn.params)} arguments")
        for a, p in zip(args, fn.params):
            unify(fn.ptv[p], self.ex(a), a)
        for k, v in kw.items():
            if k not in fn.ptv:
                raise FlintError(n, f"{fn.name}() has no parameter {k}")
            unify(fn.ptv[k], self.ex(v), v)
        given = len(args) + len(kw)
        if given < len(fn.params) - len(fn.node.args.defaults):
            raise FlintError(n, f"{fn.name}() is missing arguments")
        return fn.ret if fn.returns_value or kind(fn.ret) is not None else (mk("none") if self.final else fn.ret)

    def i_key(self, kw, el):
        if "reverse" in kw:
            self.ex(kw["reverse"])
        k = kw.get("key")
        if k is None:
            return
        if isinstance(k, ast.Lambda):
            if el is not None:
                self.i_lambda(k, [el])
        elif isinstance(k, ast.Name) and k.id in self.fns:
            fn = self.fns[k.id]
            fn.called = True
            if el is not None:
                unify(fn.ptv[fn.params[0]], el, k)
        elif self.canonical(k) in ("len", "abs", "str", "int", "float", "str.lower"):
            pass
        else:
            raise FlintError(k, "key= must be a lambda, a top-level def, or len/abs/str/int/float")

    def i_builtin(self, n, c, args, kw):
        A = lambda i: self.ex(args[i])  # noqa: E731
        nargs = len(args)
        if c == "print":
            for a in args:
                self.ex(a)
            for k in ("sep", "end", "flush"):
                if k in kw:
                    self.ex(kw[k])
            if "file" in kw and self.canonical(kw["file"]) not in ("sys.stdout", "sys.stderr") \
                    and kind(self.ex(kw["file"])) not in ("file", None):  # text files only, as in Python
                raise FlintError(n, "print(file=...) takes sys.stdout, sys.stderr or an open file")
            return mk("none")
        if c in ("len",):
            if nargs == 1 and isinstance(args[0], ast.Call) and self.canonical(args[0].func) == "range":
                self.i_iter(args[0])
            else:
                A(0)
            return mk("int")
        if c == "range":
            for a in args:
                unify(self.ex(a), mk("int"), a)
            return mk("list", mk("int"))
        if c in ("sorted", "list", "reversed", "set", "tuple", "sum", "min", "max", "any", "all", "iter",
                 "collections.deque", "collections.Counter", "enumerate", "zip"):
            if c in ("min", "max") and nargs >= 2:
                ts = [A(i) for i in range(nargs)]
                r = TV()
                for t, a in zip(ts, args):
                    if kind(t) is None:
                        return None
                if all(kind(t) in NUM for t in ts):
                    w = max(NUM[kind(t)] for t in ts)
                    return mk("float" if w == 2 else "int")
                for t, a in zip(ts, args):
                    unify(r, t, a)
                return r
            if nargs == 0:
                if c in ("list", "collections.deque"):
                    return mk("deque" if c != "list" else "list", TV())
                if c == "set":
                    return mk("set", TV())
                if c == "collections.Counter":
                    return mk("dict", TV(), mk("int"))
                raise FlintError(n, f"{c}() needs an argument")
            if c in ("enumerate", "zip"):
                el = self.i_iter(n)
                return None if el is None else mk("list", el)
            el = self.i_iter(args[0])
            if el is not None and kind(el) == "py":
                raise FlintError(n, f"{c}() of a Python value is not in Flint v0",
                                 "convert at the boundary with int(...), float(...) or str(...)")
            self.i_key(kw, el)
            if c == "sum" and nargs > 1:
                self.ex(args[1])
            if el is None:
                return None
            if c in ("sorted", "list", "reversed"):
                return mk("list", el)
            if c == "tuple":
                raise FlintError(n, "tuple() of a sequence is not in Flint v0", "use a list, or write (a, b) directly")
            if c == "set":
                return mk("set", el)
            if c == "iter":
                return mk("iter", el)
            if c == "collections.deque":
                return mk("deque", el)
            if c == "collections.Counter":
                return mk("dict", el, mk("int"))
            if c == "sum":
                if nargs > 1:
                    unify(el, self.ex(args[1]), n)
                return mk("int") if kind(el) == "bool" else el
            if c in ("any", "all"):
                return mk("bool")
            return el  # min, max
        if c in ("bytearray", "bytes"):
            if nargs:
                a = A(0)
                if kind(a) not in ("int", "str", None):
                    raise FlintError(n, f"{c}() takes a size or a bytes literal")
            return mk("list", mk("int"))
        if c == "dict.fromkeys":
            el = self.i_iter(args[0])
            v = A(1) if nargs > 1 else None
            if v is None:
                raise FlintError(n, "dict.fromkeys needs a value in Flint v0", "write dict.fromkeys(keys, 0)")
            return None if el is None else mk("dict", el, v)
        if c == "dict":
            if nargs:
                raise FlintError(n, "dict(...) with arguments is not in Flint v0", "use {} and assign keys")
            return mk("dict", TV(), TV())
        if c == "collections.defaultdict":
            if nargs != 1:
                raise FlintError(n, "defaultdict needs one factory: int, float, str, list or set")
            fac = self.canonical(args[0])
            v = {"int": mk("int"), "float": mk("float"), "str": mk("str"), "bool": mk("bool"),
                 "list": mk("list", TV()), "set": mk("set", TV())}.get(fac)
            if v is None:
                raise FlintError(n, "defaultdict factory must be int, float, str, list or set")
            return mk("dict", TV(), v)
        if c == "int":
            if nargs:
                A(0)
            if nargs > 1:
                A(1)
            return mk("int")
        if c == "float":
            if nargs:
                A(0)
            return mk("float")
        if c in ("str", "repr"):
            if nargs:
                A(0)
            return mk("str")
        if c == "bool":
            if nargs:
                A(0)
            return mk("bool")
        if c == "ord":
            A(0)
            return mk("int")
        if c == "chr":
            unify(A(0), mk("int"), n)
            return mk("str")
        if c == "abs":
            t = A(0)
            return None if kind(t) is None else (mk("int") if kind(t) == "bool" else t)
        if c == "map":
            el = self.i_iter(args[1])
            if el is None:
                return None
            fn = args[0]
            if isinstance(fn, ast.Lambda):
                r = self.i_lambda(fn, [el])
                return mk("list", r)
            fc = self.canonical(fn)
            if fc in ("int", "float", "str"):
                return mk("list", mk(fc))
            if isinstance(fn, ast.Name) and fn.id in self.fns:
                f = self.fns[fn.id]
                f.called = True
                unify(f.ptv[f.params[0]], el, fn)
                return mk("list", f.ret)
            raise FlintError(n, "map() takes int, float, str, a lambda or a top-level def")
        if c in ("input", "sys.stdin.readline"):
            return mk("str")
        if c in ("sys.stdin.read",):
            return mk("str")
        if c == "sys.stdin.readlines":
            return mk("list", mk("str"))
        if c in ("sys.stdin.buffer.read", "sys.stdin.buffer.readline"):
            return mk("bytes")
        if c == "sys.stdin.buffer.readlines":
            return mk("list", mk("bytes"))
        if c == "sys.stdout.buffer.write":
            unify(A(0), mk("bytes"), n)
            return mk("none")
        if c == "sys.stdout.buffer.flush":
            return mk("none")
        if c in ("sys.stdout.write", "sys.stderr.write"):
            A(0)
            return mk("none")
        if c in ("sys.stdout.flush",):
            return mk("none")
        if c == "open":
            if nargs >= 1 and isinstance(args[0], ast.Constant) and args[0].value == 0:
                return mk("stdin")
            unify(A(0), mk("str"), n)
            mode = args[1] if nargs > 1 else kw.get("mode")
            if mode is not None:
                self.ex(mode)
                if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
                    raise FlintError(n, "open() needs a literal mode in Flint v0")
            for k in ("encoding", "newline", "errors"):
                if k in kw:
                    raise FlintError(n, f"open({k}=...) is not in Flint v0")
            return mk("fileb" if mode is not None and "b" in mode.value else "file")
        if c == "next":
            t = A(0)
            return None if kind(t) is None else arg(t, 0)
        if c == "divmod":
            t = "float" if "float" in (kind(A(0)), kind(A(1))) else "int"
            return mk("tuple", mk(t), mk(t))
        if c in ("pow",):
            ts = [A(i) for i in range(nargs)]
            if nargs == 2 and (self.const_int(args[1]) or 0) < 0:
                return mk("float")
            return mk("float") if any(kind(t) == "float" for t in ts) else mk("int")
        if c == "round":
            t0 = A(0)
            if nargs > 1:
                A(1)
                return mk("int") if kind(t0) == "int" else mk("float")
            return mk("int")
        if c in ("exit", "quit", "sys.exit"):
            if nargs:
                A(0)
            return mk("none")
        if c == "sys.setrecursionlimit":
            A(0)
            return mk("none")
        if c in ("heapq.heappush", "heapq.heappushpop", "heapq.heapreplace"):
            h, x = A(0), A(1)
            unify(h, mk("list", x), n)
            return mk("none") if c == "heapq.heappush" else x
        if c in ("heapq.heappop",):
            h = A(0)
            return None if kind(h) is None else arg(h, 0)
        if c == "heapq.heapify":
            A(0)
            return mk("none")
        if c in ("bisect.bisect_left", "bisect.bisect_right"):
            A(0)
            A(1)
            return mk("int")
        if c == "bisect.insort":
            unify(A(0), mk("list", A(1)), n)
            return mk("none")
        if c.startswith("math."):
            fname = c[5:]
            ts = [A(i) for i in range(nargs)]
            if fname in ("floor", "ceil", "isqrt", "gcd", "lcm", "comb", "factorial"):
                return mk("int")
            if fname in MATH_FLOAT:
                return mk("float")
        raise FlintError(n, f"{c}() is not available in Flint v0")

    def i_method(self, n, recv, k, m, args, kw):
        A = lambda i: self.ex(args[i])  # noqa: E731
        for a in args:  # every argument gets a type, even ones a method below ignores
            if not isinstance(a, ast.Lambda):
                self.ex(a)
        if k == "list":
            el = arg(recv, 0)
            if m == "append":
                unify(el, A(0), n)
                return mk("none")
            if m == "pop":
                if args:
                    unify(A(0), mk("int"), n)
                return el
            if m == "extend":
                o = self.i_iter(args[0])
                if o is not None:
                    unify(el, o, n)
                return mk("none")
            if m == "insert":
                A(0)
                unify(el, A(1), n)
                return mk("none")
            if m == "sort":
                self.i_key(kw, el)
                return mk("none")
            if m in ("reverse", "clear"):
                return mk("none")
            if m == "copy":
                return recv
            if m in ("index", "count"):
                unify(el, A(0), n)
                return mk("int")
            if m == "remove":
                unify(el, A(0), n)
                return mk("none")
        if k == "str":
            for i in range(len(args)):
                A(i)
            if m in ("split", "splitlines", "rsplit"):
                return mk("list", mk("str"))
            if m == "encode":
                return mk("bytes")
            if m in ("strip", "lstrip", "rstrip", "lower", "upper", "replace", "capitalize",
                     "zfill", "title", "swapcase", "ljust", "rjust", "center", "removeprefix", "removesuffix",
                     "expandtabs", "casefold"):
                return mk("str")
            if m in ("startswith", "endswith", "isalpha", "isdigit", "isalnum", "isspace", "islower", "isupper",
                     "isnumeric", "isdecimal", "istitle", "isascii", "isidentifier", "isprintable"):
                return mk("bool")
            if m in ("find", "rfind", "index", "rindex", "count"):
                return mk("int")
            if m in ("partition", "rpartition"):
                return mk("tuple", mk("str"), mk("str"), mk("str"))
            if m == "join":
                el = self.i_iter(args[0])
                if el is not None and kind(el) not in (None, "str"):
                    raise FlintError(n, "str.join needs strings", "convert first: ' '.join(map(str, xs))")
                return mk("str")
            if m == "format":
                for v in kw.values():
                    self.ex(v)
                return mk("str")
        if k == "bytes":
            for a in args:
                if kind(self.ex(a)) == "str" or (kind(self.ex(a)) == "tuple" and
                                                  any(kind(x) == "str" for x in arg_list(self.ex(a)))):
                    raise FlintError(n, f"bytes.{m}() given a str", "use bytes, e.g. b' '")
            if m == "decode":
                return mk("str")
            if m == "join":
                el = self.i_iter(args[0])
                if el is not None and kind(el) not in (None, "bytes"):
                    raise FlintError(n, "bytes.join needs bytes")
                return mk("bytes")
            if m in ("encode", "format", "casefold", "isdecimal", "isnumeric", "isidentifier", "isprintable"):
                raise FlintError(n, f"bytes has no .{m}()")
            r = self.i_method(n, mk("str"), "str", m, args, kw)
            rk = kind(r)
            if rk == "str":
                return mk("bytes")
            if rk == "list":
                return mk("list", mk("bytes"))
            if rk == "tuple":
                return mk("tuple", mk("bytes"), mk("bytes"), mk("bytes"))
            return r
        if k == "dict":
            kt, vt = arg(recv, 0), arg(recv, 1)
            if m == "get":
                unify(kt, A(0), n)
                if len(args) < 2:
                    raise FlintError(n, "dict.get needs a default in Flint v0", "write d.get(k, 0)")
                unify(vt, A(1), n)
                return vt
            if m == "setdefault":
                unify(kt, A(0), n)
                unify(vt, A(1), n)
                return vt
            if m == "pop":
                unify(kt, A(0), n)
                if len(args) > 1:
                    unify(vt, A(1), n)
                return vt
            if m == "items":
                return mk("list", mk("tuple", kt, vt))
            if m == "keys":
                return mk("list", kt)
            if m == "values":
                return mk("list", vt)
            if m == "most_common":
                if args:
                    A(0)
                return mk("list", mk("tuple", kt, vt))
            if m == "update":
                unify(recv, A(0), n)
                return mk("none")
            if m == "copy":
                return recv
            if m == "clear":
                return mk("none")
        if k == "set":
            el = arg(recv, 0)
            if m in ("add", "discard", "remove"):
                unify(el, A(0), n)
                return mk("none")
            if m in SET_METHODS:
                if m in ("symmetric_difference", "symmetric_difference_update", "issubset", "issuperset",
                         "isdisjoint") and len(args) != 1:
                    raise FlintError(n, f"set.{m}() takes exactly one argument")
                for a in args:
                    o = self.i_iter(a)
                    if o is not None:
                        unify(el, o, n)
                r = SET_METHODS[m]
                return mk("set", el) if r == "set" else mk(r)
            if m == "clear":
                return mk("none")
            if m == "pop":
                return el
            if m == "copy":
                return mk("set", el)
        if k == "deque":
            el = arg(recv, 0)
            if m in ("append", "appendleft"):
                unify(el, A(0), n)
                return mk("none")
            if m in ("popleft", "pop"):
                return el
        if k == "file":
            for i in range(len(args)):
                if kind(A(i)) == "bytes":
                    raise FlintError(n, "a text file given bytes")
            if m in ("read", "readline"):
                return mk("str")
            if m == "readlines":
                return mk("list", mk("str"))
            if m in ("write", "close", "flush"):
                return mk("none")
        if k == "stdin":
            if m in ("read", "readline"):
                return mk("str")
            if m == "readlines":
                return mk("list", mk("str"))
        if k == "stdinb":
            if m in ("read", "readline"):
                return mk("bytes")
            if m == "readlines":
                return mk("list", mk("bytes"))
        if k == "fileb":
            if m in ("read", "readline"):
                return mk("bytes")
            if m == "readlines":
                return mk("list", mk("bytes"))
            if m == "write":
                unify(A(0), mk("bytes"), n)
                return mk("none")
            if m in ("close", "flush"):
                return mk("none")
        if k == "stdoutb":
            if m == "write":
                unify(A(0), mk("bytes"), n)
                return mk("none")
            if m == "flush":
                return mk("none")
        if k in ("stdout", "stderr"):
            if m == "write":
                A(0)
                return mk("none")
            if m == "flush":
                return mk("none")
        raise FlintError(n, f"{show(recv)}.{m}() is not available in Flint v0")

    # ----- C++ types

    def ct(self, tv):
        t = find(tv).t
        if t is None:
            return "i64"
        k = t.k
        if k == "int":
            return "i64"
        if k == "float":
            return "double"
        if k == "bool":
            return "bool"
        if k == "str":
            return "Str"
        if k == "bytes":
            return "Bytes"
        if k == "list":
            return f"List<{self.ct(t.a[0])}>"
        if k == "set":
            return f"Set<{self.ct(t.a[0])}>"
        if k == "deque":
            return f"Deque<{self.ct(t.a[0])}>"
        if k == "iter":
            return f"Iter<{self.ct(t.a[0])}>"
        if k == "dict":
            return f"Dict<{self.ct(t.a[0])}, {self.ct(t.a[1])}>"
        if k == "tuple":
            return "std::tuple<" + ", ".join(self.ct(x) for x in t.a) + ">"
        if k in ("file", "fileb"):
            return "File"
        if k == "none":
            return "void"
        if k == "py":
            return "Py"
        return "i64"

    def t(self, n):
        return self.nt[id(n)]

    def fresh(self, base="_t"):
        self.tmp += 1
        return f"{base}{self.tmp}"

    # ----- codegen: program

    def find_counters(self):
        """Int variables that are only ever set to a small constant or stepped by += 1 / -= 1.

        Overflowing one would take 2**62 steps (over a century at a billion steps a second), so
        their steps skip the overflow check. Keys are (function name or None, C++ name)."""
        ok, bad = set(), set()

        def key(scope, t):
            c = self.bind.get(id(t))
            if c is None:
                return None
            return (None if c.startswith("gv_") else scope, c)

        def names(scope, t):
            return [key(scope, x) for x in ast.walk(t) if isinstance(x, ast.Name)]

        def small(v):
            return isinstance(v, ast.Constant) and type(v.value) is int and abs(v.value) <= 2**32

        def walk(scope, nodes):
            for n in nodes:
                for x in ast.walk(n):
                    if isinstance(x, (ast.Assign, ast.AnnAssign)):
                        for t in (x.targets if isinstance(x, ast.Assign) else [x.target]):
                            if isinstance(t, ast.Name) and small(x.value):
                                ok.add(key(scope, t))
                            else:
                                bad.update(names(scope, t))
                    elif isinstance(x, ast.AugAssign) and isinstance(x.target, ast.Name):
                        if isinstance(x.op, (ast.Add, ast.Sub)) and isinstance(x.value, ast.Constant) \
                                and type(x.value.value) is int and x.value.value == 1:
                            ok.add(key(scope, x.target))
                        else:
                            bad.add(key(scope, x.target))
                    elif isinstance(x, (ast.For, ast.comprehension)):
                        bad.update(names(scope, x.target))
                    elif isinstance(x, ast.With):
                        for item in x.items:
                            if item.optional_vars is not None:
                                bad.update(names(scope, item.optional_vars))
        walk(None, self.main_body)
        for fn in self.fns.values():
            if fn.called:
                bad.update((fn.name, f"v_{p}") for p in fn.params)
                walk(fn.name, fn.node.body)
        return ok - bad - {None}

    def generate(self):
        self.counters = self.find_counters()
        out = ["// generated by flintc", ""]
        for local, mod in self.pymods.items():
            out.append(f'static Py& pm_{local}() {{ static Py* m = new Py(py_import("{mod}")); return *m; }}')
        for local, (mod, attr) in self.pyfrom.items():
            out.append(f'static Py& pf_{local}() {{ static Py* f = new Py(py_attr(py_import("{mod}"), "{attr}")); return *f; }}')
        for name, (tv, cname) in self.globals.items():
            if kind(tv) == "none":
                continue
            out.append(f"static {self.ct(tv)} {cname};")
        out.append("")
        called = [fn for fn in self.fns.values() if fn.called]
        for fn in called:
            out.append(self.signature(fn) + ";")
        out.append("")
        for fn in called:
            self.cur = fn
            out.append(self.signature(fn) + " {")
            for name, (tv, cname) in fn.locals.items():
                if name not in fn.params and kind(tv) != "none":
                    out.append(f"  {self.ct(tv)} {cname}{{}};")
            self.g_block(fn.node.body, out, 1)
            out.append("}")
            out.append("")
        self.cur = None
        exported = [fn for fn in called if fn.export]
        if exported:
            out.append("#ifdef __EMSCRIPTEN__")
            out.append("static i64 g_ret_len = 0;")
            out.append('extern "C" EMSCRIPTEN_KEEPALIVE double fl_ret_len() { return (double)g_ret_len; }')
            for fn in exported:
                ps = ", ".join(f"double a{i}" for i in range(len(fn.params)))
                call = f"f_{fn.name}(" + ", ".join(f"({self.ct(fn.ptv[p])})a{i}" for i, p in enumerate(fn.params)) + ")"
                rk = kind(fn.ret) if fn.returns_value else "none"
                if rk == "list":
                    et = self.ct(arg(fn.ret, 0))
                    out.append(f'extern "C" EMSCRIPTEN_KEEPALIVE {et}* fl_{fn.name}({ps}) {{ auto r = {call}; g_ret_len = len(r); return ({et}*)r.v->data(); }}')
                elif rk in ("int", "float", "bool"):
                    out.append(f'extern "C" EMSCRIPTEN_KEEPALIVE double fl_{fn.name}({ps}) {{ return (double){call}; }}')
                else:
                    out.append(f'extern "C" EMSCRIPTEN_KEEPALIVE void fl_{fn.name}({ps}) {{ {call}; }}')
            out.append("#endif")
            out.append("")
        out.append("void flint_main() {")
        self.g_block(self.main_body, out, 1)
        out.append("}")
        out.append("")
        if self.ext:
            modname, names = self.ext
            for name in names:
                fn = self.fns[name]
                conv, call_args = [], []
                for i, p in enumerate(fn.params):
                    ct = self.ct(fn.ptv[p])
                    conv.append(f"{ct} a{i}{{}}; if (!from_py(PyTuple_GET_ITEM(args, {i}), a{i})) "
                                f"return fallback(\"argument '{p}' holds a value with no exact native form "
                                f"(non-ASCII text, mixed types, or an int past 64 bits)\");")
                    call_args.append(f"a{i}")
                call = f"f_{name}({', '.join(call_args)})"
                if fn.returns_value and kind(fn.ret) != "none":
                    run = f"auto r = {call}; flush_out(); Py pr = to_py(r); PyObject* o = pr.o; pr.o = nullptr; return o;"
                else:
                    run = f"{call}; flush_out(); Py_RETURN_NONE;"
                out.append(f"static PyObject* w_{name}(PyObject*, PyObject* args) {{")
                out.append(f'  if (PyTuple_GET_SIZE(args) != {len(fn.params)}) return fallback("wrong number of arguments");')
                out.append("  try {")
                out.append("    " + " ".join(conv))
                out.append(f"    {run}")
                out.append("  } catch (FlintRaise& e) {")
                out.append('    g_out.clear();')
                out.append('    if (std::string(e.kind) == "FlintOverflow") return fallback("an int outgrew 64 bits");')
                out.append('    if (std::string(e.kind) == "FlintFallback") return fallback(e.msg.c_str());')
                out.append("    PyErr_SetString(py_exc(e.kind), e.msg.c_str()); return nullptr;")
                out.append("  } catch (PyFail&) { g_out.clear(); return nullptr; }")
                out.append("}")
            out.append("static PyMethodDef methods[] = {" + "".join(
                f'{{"{n}", w_{n}, METH_VARARGS, nullptr}}, ' for n in names) + "{nullptr, nullptr, 0, nullptr}};")
            out.append(f'static PyModuleDef module = {{PyModuleDef_HEAD_INIT, "{modname}", nullptr, -1, methods}};')
            out.append(f'PyMODINIT_FUNC PyInit_{modname}() {{ g_out_hook = py_out_hook; g_in_hook = py_in_hook; '
                       f'try {{ flint_main(); }} catch (...) {{ PyErr_SetString(PyExc_RuntimeError, "flint init failed"); return nullptr; }} '
                       f'return PyModule_Create(&module); }}')
        elif self.pymods or self.pyfrom:
            # py_init first: argument evaluation order is unspecified, so a to_py() conversion
            # in the first Python call can run before the import that would start CPython.
            # g++ evaluates that way and PyList_New before Py_Initialize segfaults.
            out.append('int main(int argc, char** argv) { set_argv(argc, argv); py_init(); flint_main(); flush_out(); '
                       'if (Py_IsInitialized()) PyRun_SimpleString("import sys; sys.stdout.flush()"); _exit(0); }')
        else:
            out.append("int main(int argc, char** argv) { set_argv(argc, argv); return flint_start(); }")
        return "\n".join(out) + "\n"

    def signature(self, fn):
        ret = self.ct(fn.ret) if fn.returns_value else "void"
        ps = ", ".join(f"{self.ct(fn.ptv[p])} v_{p}" for p in fn.params)
        return f"static {ret} f_{fn.name}({ps})"

    def g_block(self, stmts, out, d):
        for s in stmts:
            self.g_stmt(s, out, d)

    def g_stmt(self, s, out, d):
        ind = "  " * d
        if isinstance(s, ast.Expr):
            if isinstance(s.value, ast.Constant):
                return
            out.append(f"{ind}{self.g(s.value)};")
        elif isinstance(s, ast.Assign):
            if len(s.targets) == 1:
                self.g_assign(s.targets[0], self.g(s.value), self.t(s.value), out, d)
            else:
                tmp = self.fresh()
                out.append(f"{ind}auto {tmp} = {self.g(s.value)};")
                for t in s.targets:
                    self.g_assign(t, tmp, self.t(s.value), out, d)
        elif isinstance(s, ast.AnnAssign):
            if s.value is not None:
                self.g_assign(s.target, self.g(s.value), self.t(s.value), out, d)
        elif isinstance(s, ast.With):
            out.append(f"{ind}{{")
            closers = []
            for item in s.items:
                code = self.g(item.context_expr)
                if item.optional_vars is not None:
                    self.g_assign(item.optional_vars, code, self.t(item.context_expr), out, d + 1)
                    if kind(self.t(item.context_expr)) in ("file", "fileb"):
                        closers.append(self.g(item.optional_vars))
            self.g_block(s.body, out, d + 1)
            for c in closers:
                out.append(f"{ind}  {c}.close();")
            out.append(f"{ind}}}")
        elif isinstance(s, ast.AugAssign):
            self.g_augassign(s, out, d)
        elif isinstance(s, ast.If):
            if self.is_main_guard(s.test):
                self.g_block(s.body, out, d)
                return
            out.append(f"{ind}if ({self.truth(s.test)}) {{")
            self.g_block(s.body, out, d + 1)
            if s.orelse:
                out.append(f"{ind}}} else {{")
                self.g_block(s.orelse, out, d + 1)
            out.append(f"{ind}}}")
        elif isinstance(s, ast.While):
            flag = self.loop_open(s, out, d)
            out.append(f"{ind}while ({self.truth(s.test)}) {{")
            self.g_block(s.body, out, d + 1)
            out.append(f"{ind}}}")
            self.loop_close(s, flag, out, d)
        elif isinstance(s, ast.For):
            flag = self.loop_open(s, out, d)
            # An innermost range loop whose variable the body never assigns: see small_linear.
            if isinstance(s.target, ast.Name) and self.itk.get(id(s.iter), ("",))[0] == "range" \
                    and s.target.id not in assigned_names(s.body)[0] \
                    and not any(isinstance(x, (ast.For, ast.While)) for b in s.body for x in ast.walk(b)):
                self.guard_next = self.bind[id(s.target)]

            def body(o, dd, code, tv):
                self.g_assign(s.target, code, tv, o, dd)
                self.g_block(s.body, o, dd)
            self.g_loop(s.iter, body, out, d)
            self.loop_close(s, flag, out, d)
        elif isinstance(s, ast.Break):
            flag = self.loops[-1] if self.loops else None
            out.append(f"{ind}{{ {flag} = true; break; }}" if flag else f"{ind}break;")
        elif isinstance(s, ast.Continue):
            out.append(f"{ind}continue;")
        elif isinstance(s, ast.Return):
            out.append(f"{ind}return {self.g(s.value)};" if s.value is not None else f"{ind}return;")
        elif isinstance(s, ast.Pass):
            pass
        elif isinstance(s, ast.Assert):
            out.append(f'{ind}if (!({self.truth(s.test)})) die("AssertionError", "line {s.lineno}");')
        elif isinstance(s, ast.Delete):
            for t in s.targets:
                c = self.g(t.value)
                k = kind(self.t(t.value))
                out.append(f"{ind}{c}.{'erase' if k == 'dict' else 'del'}({self.g(t.slice)});")
        elif isinstance(s, (ast.Global, ast.Import, ast.ImportFrom, ast.Nonlocal)):
            pass
        else:
            raise FlintError(s, f"{type(s).__name__} is not in Flint v0")

    loops = []
    guards = set()      # range loop variables (C++ names) known to be within 2**40 in the code being emitted
    guard_next = None
    guard_hit = False
    unchecked = False

    def loop_open(self, s, out, d):
        flag = None
        if s.orelse:
            flag = self.fresh("_brk")
            out.append(f"{'  ' * d}bool {flag} = false;")
        self.loops = self.loops + [flag]
        return flag

    def loop_close(self, s, flag, out, d):
        self.loops = self.loops[:-1]
        if s.orelse:
            out.append(f"{'  ' * d}if (!{flag}) {{")
            self.g_block(s.orelse, out, d + 1)
            out.append(f"{'  ' * d}}}")

    def g_assign(self, t, code, tv, out, d):
        ind = "  " * d
        if isinstance(t, ast.Name):
            out.append(f"{ind}{self.bind[id(t)]} = {code};")
        elif isinstance(t, ast.Attribute):
            out.append(f'{ind}py_setattr({self.g(t.value)}, "{t.attr}", {code});')
        elif isinstance(t, ast.Subscript) and kind(self.t(t.value)) == "py":
            out.append(f"{ind}py_setitem({self.g(t.value)}, {self.g_pykey(t.slice)}, {code});")
        elif isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Slice):
            sl = t.slice
            p = [self.g(x) if x is not None else "NOARG" for x in (sl.lower, sl.upper)]
            st = self.g(sl.step) if sl.step is not None else "1"
            out.append(f"{ind}l_setslice({self.g(t.value)}, {p[0]}, {p[1]}, {st}, {code});")
        elif isinstance(t, ast.Subscript):
            out.append(f"{ind}{self.g(t.value)}[{self.g(t.slice)}] = {code};")
        elif isinstance(t, (ast.Tuple, ast.List)):
            tmp = self.fresh()
            out.append(f"{ind}auto {tmp} = {code};")
            if kind(tv) == "tuple":
                for i, (e, et) in enumerate(zip(t.elts, arg_list(tv))):
                    self.g_assign(e, f"std::get<{i}>({tmp})", et, out, d)
            else:
                out.append(f'{ind}if (len({tmp}) != {len(t.elts)}) die("ValueError", "wrong number of values to unpack");')
                for i, e in enumerate(t.elts):
                    self.g_assign(e, f"{tmp}[{i}]", arg(tv, 0), out, d)

    def g_augassign(self, s, out, d):
        ind = "  " * d
        tk = kind(self.t(s.target))
        v = self.g(s.value)
        if isinstance(s.target, ast.Name):
            lhs, pre = self.bind[id(s.target)], ""
        else:
            ref = self.fresh("_r")
            pre = f"auto& {ref} = {self.g(s.target.value)}[{self.g(s.target.slice)}]; "
            lhs = ref
        op = s.op
        simple = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^",
                  ast.LShift: "<<", ast.RShift: ">>"}
        if tk == "str" and isinstance(op, ast.Add):
            body = f"{lhs} = s_add({lhs}, {v});"
        elif tk == "bytes" and isinstance(op, ast.Add):
            body = f"{lhs} = Bytes(s_add({lhs}, {v}));"
        elif tk == "list" and isinstance(op, ast.Add):
            body = f"{lhs}.extend({self.g_aslist(s.value)});"
        elif tk == "set" and type(op) in (ast.BitOr, ast.BitAnd, ast.Sub, ast.BitXor):
            fn = {ast.BitOr: "s_union_update", ast.BitAnd: "s_inter_update", ast.Sub: "s_diff_update",
                  ast.BitXor: "s_symdiff_update"}[type(op)]
            body = f"{lhs}.update({v});" if fn == "s_union_update" else f"{fn}({lhs}, {v});"
        elif tk == "int" and isinstance(s.target, ast.Name) and \
                (None if lhs.startswith("gv_") or not self.cur else self.cur.name, lhs) in self.counters:
            body = f"{lhs} {'+' if isinstance(op, ast.Add) else '-'}= 1;"  # a counter (see find_counters)
        elif tk == "int" and type(op) in (ast.Add, ast.Sub, ast.Mult):
            ck = {ast.Add: "ck_add", ast.Sub: "ck_sub", ast.Mult: "ck_mul"}[type(op)]
            body = f"{lhs} = {ck}({lhs}, (i64)({v}));"
        elif tk == "int" and type(op) in (ast.LShift, ast.RShift):
            body = f"{lhs} = {'sh_l' if isinstance(op, ast.LShift) else 'sh_r'}({lhs}, (i64)({v}));"
        elif type(op) in simple:
            body = f"{lhs} {simple[type(op)]}= {v};"
        elif isinstance(op, ast.Div):
            body = f"{lhs} = tdiv({lhs}, {v});"
        elif isinstance(op, (ast.FloorDiv, ast.Mod)):
            fn = "fdiv_" if isinstance(op, ast.FloorDiv) else "fmod_"
            ct = "double" if tk == "float" else "i64"
            body = f"{lhs} = {fn}(({ct}){lhs}, ({ct})({v}));"
        elif isinstance(op, ast.Pow):
            body = f"{lhs} = f_pow({lhs}, (double)({v}));" if tk == "float" else f"{lhs} = ipow({lhs}, {v});"
        else:
            raise FlintError(s, "unsupported augmented assignment")
        out.append(f"{ind}{{ {pre}{body} }}" if pre else f"{ind}{body}")

    # ----- codegen: loops

    def g_loop(self, it, body, out, d):
        """Emits a loop over `it`; body(out, depth, element_code, element_tv) emits the inside."""
        ind = "  " * d
        how = self.itk.get(id(it)) or ("value", kind(self.t(it)))
        i = self.fresh("_i")
        if how[0] == "range":
            a = [self.g(x) for x in it.args]
            lo, hi, st = ("(i64)0", a[0], "1") if len(a) == 1 else (a[0], a[1], a[2] if len(a) > 2 else "1")
            e = self.fresh("_e")
            var, self.guard_next = self.guard_next, None
            if var is not None:
                # Two versions of the loop: if both range bounds are within 2**40, the variable's small
                # linear expressions (2 * i + 1, n - i, ...) cannot overflow and run unchecked.
                l0, h0 = self.fresh("_lo"), self.fresh("_hi")
                out.append(f"{ind}i64 {l0} = {lo}, {h0} = {hi};")
                fast = []
                self.guards, self.guard_hit = {var}, False
                try:
                    self.g_range_loop(it, body, fast, d + 1, l0, h0, st)
                finally:
                    self.guards = set()
                if not self.guard_hit:
                    self.g_range_loop(it, body, out, d, l0, h0, st)
                    return
                out.append(f"{ind}if (small40({l0}) && small40({h0})) {{")
                out.extend(fast)
                out.append(f"{ind}}} else {{")
                self.g_range_loop(it, body, out, d + 1, l0, h0, st)
                out.append(f"{ind}}}")
                return
            self.g_range_loop(it, body, out, d, lo, hi, st)
            return
        if how[0] == "enumerate":
            start = self.g(it.args[1]) if len(it.args) > 1 else "0"
            for k in it.keywords:
                if k.arg == "start":
                    start = self.g(k.value)
            # continue inside the body would skip the counter; increment before the body instead
            self.g_loop_enum(it.args[0], body, start, out, d)
            return
        if how[0] == "zip":
            srcs = []
            for a in it.args:
                tmp = self.fresh("_z")
                out.append(f"{ind}auto {tmp} = {self.g_aslist(a)};")
                srcs.append((tmp, self.elem_tv(a)))
            n = " , ".join(f"len({s})" for s, _ in srcs)
            out.append(f"{ind}for (i64 {i} = 0, {i}n = std::min({{{n}}}); {i} < {i}n; {i}++) {{")
            tt = mk("tuple", *[t for _, t in srcs])
            tup = "std::tuple<" + ", ".join(self.ct(t) for _, t in srcs) + ">(" + \
                  ", ".join(f"{s}[{i}]" for s, _ in srcs) + ")"
            body(out, d + 1, tup, tt)
            out.append(f"{ind}}}")
            return
        if how[0] == "reversed":
            inner_it = it.args[0]
            if isinstance(inner_it, ast.Call) and self.canonical(inner_it.func) == "range":
                a = [self.g(x) for x in inner_it.args]
                if len(a) == 1:
                    out.append(f"{ind}for (i64 {i} = {a[0]} - 1; {i} >= 0; {i}--) {{")
                elif len(a) == 2:
                    out.append(f"{ind}for (i64 {i} = {a[1]} - 1; {i} >= {a[0]}; {i}--) {{")
                else:
                    tmp = self.fresh("_l")
                    out.append(f"{ind}auto {tmp} = l_reversed(l_range<i64>({a[0]}, {a[1]}, {a[2]}));")
                    out.append(f"{ind}for (i64 {i} = 0; {i} < len({tmp}); {i}++) {{")
                    body(out, d + 1, f"(i64){tmp}[{i}]", mk("int"))
                    out.append(f"{ind}}}")
                    return
                body(out, d + 1, i, mk("int"))
                out.append(f"{ind}}}")
                return
            tmp = self.fresh("_l")
            out.append(f"{ind}auto {tmp} = {self.g_aslist(inner_it)};")
            el = self.elem_tv(inner_it)
            out.append(f"{ind}for (i64 {i} = len({tmp}) - 1; {i} >= 0; {i}--) {{")
            body(out, d + 1, f"({self.ct(el)}){tmp}[{i}]", el)
            out.append(f"{ind}}}")
            return
        if how[0] in ("items", "keys", "values"):
            dd = self.fresh("_d")
            out.append(f"{ind}auto {dd} = {self.g(it.func.value)};")
            dt = self.t(it.func.value)
            self.g_dict_loop(dd, i, out, ind)
            kt, vt = arg(dt, 0), arg(dt, 1)
            k = f"{dd}.d->keys[{i}]"
            v = f"({self.ct(vt)}){dd}.d->vals[{i}]"
            if how[0] == "items":
                body(out, d + 1, f"std::tuple<{self.ct(kt)}, {self.ct(vt)}>({k}, {v})", mk("tuple", kt, vt))
            elif how[0] == "keys":
                body(out, d + 1, k, kt)
            else:
                body(out, d + 1, v, vt)
            out.append(f"{ind}}}")
            return
        t = self.t(it)
        k = kind(t)
        if k == "py":
            it_v, el_v = self.fresh("_pi"), self.fresh("_pv")
            out.append(f"{ind}{{ Py {it_v} = py_iter({self.g(it)}); Py {el_v};")
            out.append(f"{ind}while (py_next({it_v}, {el_v})) {{")
            body(out, d + 1, el_v, mk("py"))
            out.append(f"{ind}}} }}")
            return
        if k in ("file", "fileb"):
            fv = self.fresh("_f")
            out.append(f"{ind}auto {fv} = {self.g(it)};")
            out.append(f"{ind}while ({fv}.has_line()) {{")
            if k == "file":
                body(out, d + 1, f"{fv}.readline()", mk("str"))
            else:
                body(out, d + 1, f"Bytes({fv}.readline())", mk("bytes"))
            out.append(f"{ind}}}")
            return
        if k == "stdin":
            out.append(f"{ind}while (has_line()) {{")
            body(out, d + 1, "read_line_nl()", mk("str"))
            out.append(f"{ind}}}")
            return
        if k == "stdinb":
            out.append(f"{ind}while (has_line_b()) {{")
            body(out, d + 1, "read_line_b()", mk("bytes"))
            out.append(f"{ind}}}")
            return
        tmp = self.fresh("_l")
        out.append(f"{ind}auto {tmp} = {self.g(it)};")
        if k in ("list", "deque"):
            el = arg(t, 0)
            out.append(f"{ind}for (i64 {i} = 0; {i} < len({tmp}); {i}++) {{")
            body(out, d + 1, f"({self.ct(el)}){tmp}[{i}]", el)
        elif k == "str":
            out.append(f"{ind}for (i64 {i} = 0; {i} < {tmp}.n; {i}++) {{")
            body(out, d + 1, f"ch1((unsigned char){tmp}.p[{i}])", mk("str"))
        elif k == "bytes":
            out.append(f"{ind}for (i64 {i} = 0; {i} < {tmp}.n; {i}++) {{")
            body(out, d + 1, f"(i64)(unsigned char){tmp}.p[{i}]", mk("int"))
        elif k == "set":
            # Python's order (the hash table's), and its error if the set changes size while looping
            n0 = self.fresh("_n")
            out.append(f"{ind}i64 {n0} = {tmp}.s->used;")
            out.append(f"{ind}for (size_t {i} = 0;; {i}++) {{")
            out.append(f'{ind}  if ({tmp}.s->used != {n0}) die("RuntimeError", "Set changed size during iteration");')
            out.append(f"{ind}  while ({i} <= {tmp}.s->mask && {tmp}.s->table[{i}].st != 1) {i}++;")
            out.append(f"{ind}  if ({i} > {tmp}.s->mask) break;")
            body(out, d + 1, f"{tmp}.s->table[{i}].key", arg(t, 0))
        elif k == "dict":
            self.g_dict_loop(tmp, i, out, ind)
            body(out, d + 1, f"{tmp}.d->keys[{i}]", arg(t, 0))
        elif k == "tuple":
            elts = arg_list(t)
            el = self.ct(elts[0]) if elts else "i64"
            if any(self.ct(e) != el for e in elts):
                raise FlintError(it, "looping over a tuple of mixed types is not in Flint v0")
            lst = self.fresh("_l")
            out.append(f"{ind}List<{el}> {lst}{{{', '.join(f'std::get<{j}>({tmp})' for j in range(len(elts)))}}};")
            out.append(f"{ind}for (i64 {i} = 0; {i} < len({lst}); {i}++) {{")
            body(out, d + 1, f"({el}){lst}[{i}]", elts[0] if elts else mk("int"))
        elif k == "iter":
            out.append(f"{ind}while ({tmp}.i < len({tmp}.l)) {{")
            body(out, d + 1, f"{tmp}.next()", arg(t, 0))
        else:
            raise FlintError(it, f"cannot loop over a {show(t)}")
        out.append(f"{ind}}}")

    def g_dict_loop(self, dv, i, out, ind):
        """Opens a loop over a dict's live entries that stops, as Python does, if the dict changes size."""
        n0 = self.fresh("_n")
        out.append(f"{ind}i64 {n0} = {dv}.d->live;")
        out.append(f"{ind}for (size_t {i} = 0;; {i}++) {{")
        out.append(f'{ind}  if ({dv}.d->live != {n0}) die("RuntimeError", "dictionary changed size during iteration");')
        out.append(f"{ind}  if ({i} >= {dv}.d->keys.size()) break;")
        out.append(f"{ind}  if ({dv}.d->dead[{i}]) continue;")

    def g_range_loop(self, it, body, out, d, lo, hi, st):
        ind = "  " * d
        i, e = self.fresh("_i"), self.fresh("_e")
        sc = self.const_int(it.args[2]) if len(it.args) > 2 else 1
        if sc is None:
            s = self.fresh("_s")
            out.append(f"{ind}for (i64 {i} = {lo}, {e} = {hi}, {s} = range_step({st}); {s} > 0 ? {i} < {e} : {i} > {e}; {i} += {s}) {{")
        else:
            out.append(f"{ind}for (i64 {i} = {lo}, {e} = {hi}; {i} {'<' if sc > 0 else '>'} {e}; {i} += {sc}) {{")
        body(out, d + 1, i, mk("int"))
        out.append(f"{ind}}}")

    def g_loop_enum(self, src, body, start, out, d):
        ind = "  " * d
        c = self.fresh("_n")
        out.append(f"{ind}i64 {c} = ({start}) - 1;")

        def inner(o, dd, code, tv):
            o.append(f"{'  ' * dd}{c}++;")
            body(o, dd, f"std::tuple<i64, {self.ct(tv)}>({c}, {code})", mk("tuple", mk("int"), tv))
        self.g_loop(src, inner, out, d)

    def elem_tv(self, it):
        """Element type of an iterable expression whose types are already inferred."""
        how = self.itk.get(id(it))
        if how and how[0] == "range":
            return mk("int")
        if how and how[0] in ("items", "keys", "values"):
            dt = self.t(it.func.value)
            if how[0] == "items":
                return mk("tuple", arg(dt, 0), arg(dt, 1))
            return arg(dt, 0 if how[0] == "keys" else 1)
        if how and how[0] in ("enumerate", "zip"):
            return arg(self.t(it), 0)
        if how and how[0] == "reversed":
            return self.elem_tv(it.args[0])
        t = self.t(it)
        k = kind(t)
        if k == "str" or k == "stdin":
            return mk("str")
        if k == "bytes":
            return mk("int")
        if k in ("stdinb", "fileb"):
            return mk("bytes")
        return arg(t, 0)

    def g_setarg(self, a):
        """C++ for an iterable given to a set operation: sets, dicts and lists as they are, the rest as a List."""
        if self.itk.get(id(a), ("",))[0] == "value" and kind(self.t(a)) in ("set", "list", "dict"):
            return self.g(a)
        return self.g_aslist(a)

    def g_aslist(self, it):
        """C++ expression for `it` materialised as a List."""
        how = self.itk.get(id(it))
        k = kind(self.t(it)) if id(it) in self.nt else None
        if how and how[0] == "value" and k == "list":
            return self.g(it)
        if how and how[0] == "range" and len(it.args) <= 3:
            a = [self.g(x) for x in it.args]
            if len(a) == 1:
                a = ["(i64)0"] + a
            return f"l_range<i64>({', '.join(a)})"
        el = self.elem_tv(it)
        ct = self.ct(el)
        lines = []

        def body(o, dd, code, tv):
            o.append(f"_r.append({code});")
        self.g_loop(it, body, lines, 0)
        return f"([&]() {{ List<{ct}> _r; {' '.join(lines)} return _r; }}())"

    # ----- codegen: expressions

    def truth(self, n):
        if kind(self.t(n)) == "bool":
            return self.g(n)
        return f"truthy({self.g(n)})"

    def g(self, n):
        tv = self.t(n)
        if isinstance(n, ast.Constant):
            v = n.value
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, int):
                if kind(tv) == "float":
                    return f"{float(v)!r}"
                if v == -2**63:
                    return "INT64_MIN"
                return f"(i64){v}"
            if isinstance(v, float):
                r = repr(v)
                return {"inf": "INFINITY", "-inf": "(-INFINITY)", "nan": "NAN"}.get(r, r)
            if isinstance(v, bytes):
                return "Bytes" + cstr(v)[3:]
            if isinstance(v, str):
                return cstr(v)
            raise FlintError(n, "None is only allowed as a statement-less return in Flint v0")
        if isinstance(n, ast.Name):
            if n.id == "__name__":
                return cstr("__main__")
            if id(n) in self.bind:
                return self.bind[id(n)]
            return self.g_const_name(self.canonical(n), n)
        if isinstance(n, ast.Attribute):
            if kind(tv) == "py" and self.canonical(n) is None:
                return f'py_attr({self.g(n.value)}, "{n.attr}")'
            return self.g_const_name(self.canonical(n), n)
        if isinstance(n, ast.BinOp):
            return self.g_binop(n)
        if isinstance(n, ast.UnaryOp):
            o = self.g(n.operand)
            if isinstance(n.op, ast.Not):
                return f"(!{self.truth(n.operand)})"
            if isinstance(n.op, ast.USub) and kind(self.t(n.operand)) == "py":
                return f"py_neg({o})"
            if isinstance(n.op, ast.USub):
                if kind(self.t(n.operand)) == "bool":
                    return f"(-(i64){o})"
                if kind(self.t(n.operand)) == "int" and not isinstance(n.operand, ast.Constant):
                    return f"ck_neg({o})"
                return f"(-{o})"
            if isinstance(n.op, ast.UAdd):
                return o
            return f"(~{o})"
        if isinstance(n, ast.BoolOp):
            if kind(tv) == "bool":
                j = " && " if isinstance(n.op, ast.And) else " || "
                return "(" + j.join(self.truth(v) for v in n.values) + ")"
            ct = self.ct(tv)
            code = f"({ct})({self.g(n.values[-1])})"
            for v in reversed(n.values[:-1]):
                tmp = self.fresh("_b")
                if isinstance(n.op, ast.Or):
                    code = f"([&]() {{ {ct} {tmp} = {self.g(v)}; return truthy({tmp}) ? {tmp} : {code}; }}())"
                else:
                    code = f"([&]() {{ {ct} {tmp} = {self.g(v)}; return !truthy({tmp}) ? {tmp} : {code}; }}())"
            return code
        if isinstance(n, ast.Compare) and kind(tv) == "py":
            pyops = {ast.Eq: "Py_EQ", ast.NotEq: "Py_NE", ast.Lt: "Py_LT", ast.LtE: "Py_LE", ast.Gt: "Py_GT", ast.GtE: "Py_GE"}
            return f"py_cmp({pyops[type(n.ops[0])]}, {self.g(n.left)}, {self.g(n.comparators[0])})"
        if isinstance(n, ast.Compare):
            parts = []
            left = n.left
            for op, right in zip(n.ops, n.comparators):
                parts.append(self.g_cmp(op, left, right))
                left = right
            return "(" + " && ".join(parts) + ")" if len(parts) > 1 else parts[0]
        if isinstance(n, ast.IfExp):
            ct = self.ct(tv)
            return f"({self.truth(n.test)} ? ({ct})({self.g(n.body)}) : ({ct})({self.g(n.orelse)}))"
        if isinstance(n, ast.Call):
            return self.g_call(n)
        if isinstance(n, ast.Subscript):
            c = self.g(n.value)
            k = kind(self.t(n.value))
            if k == "py":
                return f"py_getitem({c}, {self.g_pykey(n.slice)})"
            if isinstance(n.slice, ast.Slice):
                sl = n.slice
                p = [self.g(x) if x is not None else "NOARG" for x in (sl.lower, sl.upper)]
                st = self.g(sl.step) if sl.step is not None else "1"
                if k == "bytes":
                    return f"Bytes(s_slice({c}, {p[0]}, {p[1]}, {st}))"
                return f"{'s_slice' if k == 'str' else 'l_slice'}({c}, {p[0]}, {p[1]}, {st})"
            if k == "tuple":
                i = self.const_int(n.slice)
                if i < 0:
                    i += len(arg_list(self.t(n.value)))
                return f"std::get<{i}>({c})"
            if k == "str":
                return f"s_at({c}, {self.g(n.slice)})"
            if k == "bytes":
                return f"s_ord_at({c}, {self.g(n.slice)})"
            if k in ("list", "deque", "dict"):
                return f"(({self.ct(tv)}){c}[{self.g(n.slice)}])" if kind(tv) == "bool" else f"{c}[{self.g(n.slice)}]"
        if isinstance(n, ast.List):
            return f"{self.ct(tv)}{{{', '.join(self.g(e) for e in n.elts)}}}"
        if isinstance(n, ast.Set):
            if len(n.elts) > 2 and all(is_const(e) for e in n.elts):
                el = self.ct(arg(tv, 0))
                return f"set_const<{el}>({{{', '.join(f'({el})({self.g(e)})' for e in n.elts)}}})"
            return f"{self.ct(tv)}{{{', '.join(self.g(e) for e in n.elts)}}}"
        if isinstance(n, ast.Tuple):
            return f"{self.ct(tv)}({', '.join(self.g(e) for e in n.elts)})"
        if isinstance(n, ast.Dict):
            kt, vt = self.ct(arg(tv, 0)), self.ct(arg(tv, 1))
            items = ", ".join(f"std::pair<{kt}, {vt}>({self.g(a)}, {self.g(b)})" for a, b in zip(n.keys, n.values))
            return f"{self.ct(tv)}{{{items}}}"
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return self.g_comp(n)
        if isinstance(n, ast.JoinedStr):
            return self.g_fstring(n.values)
        raise FlintError(n, f"cannot compile {type(n).__name__}")

    def g_pykey(self, key):
        def one(e):
            if isinstance(e, ast.Slice):
                p = [self.g(x) if x is not None else "NOARG" for x in (e.lower, e.upper)]
                return f"py_slice({p[0]}, {p[1]}, {self.g(e.step) if e.step is not None else 1})"
            return f"to_py({self.g(e)})"
        if isinstance(key, ast.Tuple):
            return f"to_py(std::make_tuple({', '.join(one(e) for e in key.elts)}))"
        return one(key)

    def g_const_name(self, c, n):
        consts = {"math.inf": "INFINITY", "math.pi": "M_PI", "math.e": "M_E", "math.tau": "(2 * M_PI)",
                  "sys.maxsize": "INT64_MAX", "sys.argv": "g_argv",
                  "string.ascii_lowercase": cstr("abcdefghijklmnopqrstuvwxyz"),
                  "string.ascii_uppercase": cstr("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
                  "string.ascii_letters": cstr("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"),
                  "string.digits": cstr("0123456789")}
        if c in consts:
            return consts[c]
        if c in ("sys.stdin", "sys.stdout", "sys.stderr"):
            return "0"
        raise FlintError(n, f"cannot use {c or getattr(n, 'id', '?')} as a value")

    def g_binop(self, n):
        a, b = self.g(n.left), self.g(n.right)
        ka, kb = kind(self.t(n.left)), kind(self.t(n.right))
        op = n.op
        if "py" in (ka, kb):
            names = {ast.Add: "ADD", ast.Sub: "SUB", ast.Mult: "MUL", ast.Div: "DIV", ast.FloorDiv: "FDIV",
                     ast.Mod: "MOD", ast.Pow: "POW", ast.MatMult: "MATMUL", ast.BitAnd: "AND", ast.BitOr: "OR",
                     ast.BitXor: "XOR", ast.LShift: "LSH", ast.RShift: "RSH"}
            return f"py_bin(P_{names[type(op)]}, {a}, {b})"
        if ka == "str" and isinstance(op, ast.Mod):
            vals = n.right.elts if isinstance(n.right, ast.Tuple) else [n.right]
            return f"pct({a}, {', '.join(self.g(v) for v in vals)})"
        if isinstance(op, ast.Add):
            if ka == "str":
                return f"s_add({a}, {b})"
            if ka == "bytes":
                return f"Bytes(s_add({a}, {b}))"
            if ka == "list":
                return f"l_add({a}, {b})"
            if ka == "tuple":
                return f"std::tuple_cat({a}, {b})"
        if isinstance(op, ast.Mult):
            if ka == "str" or kb == "str":
                return f"s_mul({a}, {b})" if ka == "str" else f"s_mul({b}, {a})"
            if ka == "bytes" or kb == "bytes":
                return f"Bytes(s_mul({a}, {b}))" if ka == "bytes" else f"Bytes(s_mul({b}, {a}))"
            if ka == "list" or kb == "list":
                lst, cnt = (n.left, b) if ka == "list" else (n.right, a)
                if isinstance(lst, ast.List) and len(lst.elts) == 1:
                    el = arg(self.t(lst), 0)
                    return f"l_fill<{self.ct(el)}>({cnt}, ({self.ct(el)})({self.g(lst.elts[0])}))"
                return f"l_mul({self.g(lst)}, {cnt})"
        if ka == "set":
            fn = {ast.BitOr: "s_union", ast.BitAnd: "s_inter", ast.Sub: "s_diff", ast.BitXor: "s_symdiff"}[type(op)]
            return f"{fn}({a}, {b})"
        wide = "double" if "float" in (ka, kb) else "i64"
        d = self.const_int(n.right)
        if wide == "i64" and d is not None and d > 0 and isinstance(op, (ast.FloorDiv, ast.Mod)):
            # Python floors; for a positive constant divisor that is a shift/mask or a branchless fix-up.
            if d & (d - 1) == 0:
                k = d.bit_length() - 1
                return f"((i64)({a}) >> {k})" if isinstance(op, ast.FloorDiv) else f"((i64)({a}) & {d - 1})"
            return f"fdiv_c((i64)({a}), (i64){d})" if isinstance(op, ast.FloorDiv) else f"fmod_c((i64)({a}), (i64){d})"
        if isinstance(op, ast.Div):
            if ka in ("int", "bool") and kb in ("int", "bool"):
                return f"idiv((i64)({a}), (i64)({b}))"
            return f"tdiv((double)({a}), (double)({b}))"
        if isinstance(op, ast.FloorDiv):
            return f"fdiv_(({wide})({a}), ({wide})({b}))"
        if isinstance(op, ast.Mod):
            return f"fmod_(({wide})({a}), ({wide})({b}))"
        if isinstance(op, ast.Pow):
            if wide == "double" or kind(self.t(n)) == "float":
                return f"f_pow((double)({a}), (double)({b}))"
            return f"ipow({a}, {b})"
        if wide == "i64" and isinstance(op, (ast.LShift, ast.RShift)):
            k = self.const_int(n.right)
            if isinstance(op, ast.RShift) and k is not None and 0 <= k < 63:
                return f"((i64)({a}) >> {k})"
            return f"{'sh_l' if isinstance(op, ast.LShift) else 'sh_r'}((i64)({a}), (i64)({b}))"
        ops = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^",
               ast.LShift: "<<", ast.RShift: ">>"}
        if wide == "i64" and type(op) in (ast.Add, ast.Sub, ast.Mult):
            plain = f"((i64)({a}) {ops[type(op)]} (i64)({b}))"
            if self.unchecked:
                return plain
            ck = {ast.Add: "ck_add", ast.Sub: "ck_sub", ast.Mult: "ck_mul"}[type(op)]
            checked = f"{ck}((i64)({a}), (i64)({b}))"
            if self.guards and self.small_linear(n):
                self.guard_hit = True
                self.unchecked = True
                try:
                    return f"((i64)({self.g(n.left)}) {ops[type(op)]} (i64)({self.g(n.right)}))"
                finally:
                    self.unchecked = False
            return checked
        if ka == "bool" and kb == "bool" and type(op) in (ast.BitAnd, ast.BitOr, ast.BitXor):
            return f"(bool)({a} {ops[type(op)]} {b})"
        if ka == "bool":
            a = f"(i64)({a})"
        if kb == "bool":
            b = f"(i64)({b})"
        return f"({a} {ops[type(op)]} {b})"

    def small_linear(self, n):
        """True if `n` is linear in a guarded range variable (|value| <= 2**40) with constants of at
        most 2**20, so it cannot overflow."""
        found = set()

        def lin(x):  # bound on |coefficient| of the variable, or None
            if isinstance(x, ast.Constant) and type(x.value) is int and abs(x.value) <= 2**20:
                return 0
            if isinstance(x, ast.Name) and self.bind.get(id(x)) in self.guards:
                found.add(self.bind[id(x)])
                return 1
            if isinstance(x, ast.UnaryOp) and isinstance(x.op, ast.USub):
                return lin(x.operand)
            if isinstance(x, ast.BinOp) and isinstance(x.op, (ast.Add, ast.Sub)):
                a, b = lin(x.left), lin(x.right)
                return None if a is None or b is None or a + b > 2**20 else a + b
            if isinstance(x, ast.BinOp) and isinstance(x.op, ast.Mult):
                a, b = lin(x.left), lin(x.right)
                if a is None or b is None or (a and b):
                    return None
                c = x.right if a else x.left  # the constant side
                if not (isinstance(c, ast.Constant) and type(c.value) is int):
                    return 0 if not (a or b) else None
                k = (a or b) * abs(c.value)
                return k if k <= 2**20 else None
            return None
        return lin(n) is not None and len(found) == 1

    def g_cmp(self, op, l, r):
        a, b = self.g(l), self.g(r)
        if "py" in (kind(self.t(l)), kind(self.t(r))) and not isinstance(op, (ast.In, ast.NotIn)):
            pyops = {ast.Eq: "Py_EQ", ast.NotEq: "Py_NE", ast.Lt: "Py_LT", ast.LtE: "Py_LE", ast.Gt: "Py_GT", ast.GtE: "Py_GE"}
            return f"truthy(py_cmp({pyops[type(op)]}, {a}, {b}))"
        if isinstance(op, (ast.In, ast.NotIn)) and kind(self.t(r)) == "py":
            code = f"py_contains({b}, {a})"
            return f"(!{code})" if isinstance(op, ast.NotIn) else code
        if isinstance(op, (ast.In, ast.NotIn)):
            how = self.itk.get(id(r))
            if isinstance(r, ast.Call) and self.canonical(r.func) == "range":
                args = [self.g(x) for x in r.args]
                lo, hi = ("0", args[0]) if len(args) == 1 else (args[0], args[1])
                code = f"([&]() {{ i64 _v = {a}; return _v >= {lo} && _v < {hi}; }}())"
            else:
                code = f"contains({b}, {a})"
            return f"(!{code})" if isinstance(op, ast.NotIn) else code
        if isinstance(op, (ast.Is, ast.IsNot)):
            raise FlintError(l, "is / is not are not in Flint v0", "compare with == or check a length")
        ops = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
        kl, kr = kind(self.t(l)), kind(self.t(r))
        if {kl, kr} == {"bytes", "str"}:
            if isinstance(op, (ast.Eq, ast.NotEq)):  # never equal in Python
                return f"((void)({a}), (void)({b}), {'false' if isinstance(op, ast.Eq) else 'true'})"
            raise FlintError(l, "comparing bytes with str is a TypeError in Python")
        if {kl, kr} == {"int", "float"} and type(op) in ops:
            want = {ast.Eq: "== 0", ast.NotEq: "!= 0", ast.Lt: "== -1", ast.LtE: "<= 0", ast.Gt: "== 1",
                    ast.GtE: ">= 0"}[type(op)]
            if isinstance(op, (ast.LtE, ast.GtE)):  # NaN (2) is never <= or >=
                c = self.fresh("_c")
                return f"([&]() {{ int {c} = cmp_if({a}, {b}); return {c} != 2 && {c} {want}; }}())"
            return f"(cmp_if({a}, {b}) {want})"
        if isinstance(op, (ast.Eq, ast.NotEq)):
            # Comparing one character of a string with a one-character literal is a byte compare.
            for x, lit in ((l, r), (r, l)):
                if isinstance(lit, ast.Constant) and isinstance(lit.value, str) and len(lit.value.encode()) == 1 \
                        and kind(self.t(x)) == "str":
                    ch = f"(char){lit.value.encode()[0]}"
                    if isinstance(x, ast.Subscript) and not isinstance(x.slice, ast.Slice) and kind(self.t(x.value)) == "str":
                        code = f"(s_ord_at({self.g(x.value)}, {self.g(x.slice)}) == (unsigned char){ch})"
                    else:
                        code = f"is_ch({self.g(x)}, {ch})"
                    return code if isinstance(op, ast.Eq) else f"(!{code})"
        return f"({a} {ops[type(op)]} {b})"

    def g_fstring(self, values):
        parts = []
        for v in values:
            if isinstance(v, ast.Constant):
                parts.append(f"put(_s, {cstr(v.value)});")
            elif isinstance(v, ast.FormattedValue):
                x = self.g(v.value)
                if v.conversion == ord("r"):
                    x = f"repr({x})"
                spec = ""
                if v.format_spec is not None:
                    spec = "".join(p.value for p in v.format_spec.values)
                if spec:
                    parts.append(f'fmt(_s, {x}, "{spec}");')
                else:
                    parts.append(f"put(_s, {x});")
        return f"([&]() {{ std::string _s; {' '.join(parts)} return mkstr(_s); }}())"

    def g_comp(self, n):
        tv = self.t(n)
        ct = self.ct(tv)
        no = self.scope_no(n)
        decls = []
        for g in n.generators:
            for name in sorted(target_names(g.target)):
                pass
        lines = []
        sc_vars = {}
        for g in n.generators:
            for t in ast.walk(g.target):
                if isinstance(t, ast.Name):
                    sc_vars[self.bind[id(t)]] = self.t(t)
        for cname, vt in sc_vars.items():
            decls.append(f"{self.ct(vt)} {cname}{{}};")

        def build(i, o, dd):
            if i == len(n.generators):
                if isinstance(n, ast.DictComp):
                    o.append(f"_r[{self.g(n.key)}] = {self.g(n.value)};")
                elif isinstance(n, ast.SetComp):
                    o.append(f"_r.add({self.g(n.elt)});")
                else:
                    o.append(f"_r.append({self.g(n.elt)});")
                return
            g = n.generators[i]

            def body(o2, d2, code, etv):
                self.g_assign(g.target, code, etv, o2, d2)
                if g.ifs:
                    cond = " && ".join(self.truth(c) for c in g.ifs)
                    o2.append(f"if ({cond}) {{")
                    build(i + 1, o2, d2)
                    o2.append("}")
                else:
                    build(i + 1, o2, d2)
            self.g_loop(g.iter, body, o, dd)
        build(0, lines, 0)
        return f"([&]() {{ {ct} _r; {' '.join(decls)} {' '.join(lines)} return _r; }}())"

    def g_fused(self, gen, init, step, result):
        """Loop over a generator expression without building a list: sum/any/all/min/max."""
        lines, decls = [], []
        for g in gen.generators:
            for t in ast.walk(g.target):
                if isinstance(t, ast.Name):
                    decls.append(f"{self.ct(self.t(t))} {self.bind[id(t)]}{{}};")

        def build(i, o, dd):
            if i == len(gen.generators):
                o.append(step(self.g(gen.elt)))
                return
            g = gen.generators[i]

            def body(o2, d2, code, etv):
                self.g_assign(g.target, code, etv, o2, d2)
                if g.ifs:
                    o2.append(f"if ({' && '.join(self.truth(c) for c in g.ifs)}) {{")
                    build(i + 1, o2, d2)
                    o2.append("}")
                else:
                    build(i + 1, o2, d2)
            self.g_loop(g.iter, body, o, dd)
        build(0, lines, 0)
        return f"([&]() {{ {init} {' '.join(decls)} {' '.join(lines)} {result} }}())"

    def g_key(self, kw, el):
        k = kw.get("key")
        if k is None:
            return None
        ect = self.ct(el)
        if isinstance(k, ast.Lambda):
            p = k.args.args[0].arg
            no = self.scope_no(k)
            return f"[&](const {ect}& l{no}_{p}) {{ return {self.g(k.body)}; }}"
        if isinstance(k, ast.Name) and k.id in self.fns:
            return f"[&](const {ect}& _a) {{ return f_{k.id}(_a); }}"
        c = self.canonical(k)
        return {"len": f"[&](const {ect}& _a) {{ return len(_a); }}",
                "abs": f"[&](const {ect}& _a) {{ return iabs(_a); }}",
                "str": f"[&](const {ect}& _a) {{ return to_str(_a); }}",
                "int": f"[&](const {ect}& _a) {{ return (i64)_a; }}",
                "float": f"[&](const {ect}& _a) {{ return (double)_a; }}",
                "str.lower": f"[&](const {ect}& _a) {{ return s_lower(_a); }}"}[c]

    def g_call(self, n):
        tag = self.ck.get(id(n))
        kw = {k.arg: k.value for k in n.keywords}
        args = n.args
        if tag is None:
            raise FlintError(n, "internal: call was not typed")
        if tag[0] == "user":
            fn = self.fns[tag[1]]
            # Sequence the arguments in source order: C++ argument evaluation order is
            # unspecified, and g++ runs them right to left where Python runs left to right.
            decls, vals = [], {}
            for a, p in zip(args, fn.params):
                v = self.fresh("_a")
                decls.append(f"{self.ct(fn.ptv[p])} {v} = {self.g(a)};")
                vals[p] = v
            for k, node in kw.items():
                v = self.fresh("_a")
                decls.append(f"{self.ct(fn.ptv[k])} {v} = {self.g(node)};")
                vals[k] = v
            defaults = fn.node.args.defaults
            for p, dflt in zip(fn.params[len(fn.params) - len(defaults):], defaults):
                if p not in vals:
                    vals[p] = self.g(dflt)
            call = f"f_{fn.name}({', '.join(f'({self.ct(fn.ptv[p])})({vals[p]})' for p in fn.params)})"
            if not decls:
                return call
            return f"([&]() {{ {' '.join(decls)} return {call}; }}())"
        if tag[0] == "py":
            f = n.func
            # Sequence the callable and conversions in source order, as for user calls.
            # This also starts CPython through the import before any to_py conversion.
            fc = f'py_attr({self.g(f.value)}, "{f.attr}")' if isinstance(f, ast.Attribute) else self.g(f)
            decls = [f"auto _f = {fc};"]
            pa = []
            for a in args:
                v = self.fresh("_a")
                decls.append(f"auto {v} = to_py({self.g(a)});")
                pa.append(v)
            pk = []
            for k, node in kw.items():
                v = self.fresh("_a")
                decls.append(f"auto {v} = to_py({self.g(node)});")
                pk.append(f'{{"{k}", {v}}}')
            call = f"py_call(_f, {{{', '.join(pa)}}}{', {' + ', '.join(pk) + '}' if pk else ''})"
            return f"([&]() {{ {' '.join(decls)} return {call}; }}())"
        if tag[0] == "b":
            return self.g_builtin(n, tag[1], args, kw)
        return self.g_method(n, tag[1], tag[2], self.g(n.func.value), args, kw)

    def g_builtin(self, n, c, args, kw):
        G = lambda i: self.g(args[i])  # noqa: E731
        tv = self.t(n)
        if c == "print":
            # Python evaluates the arguments left to right, then the keywords. C++ leaves
            # function argument order unspecified and g++ evaluates right to left, so
            # print(heapreplace(h, x), heappop(h)) would run the calls backwards. Sequence
            # every argument into a temporary first; container copies share storage, so a
            # list printed beside a call that mutates it still shows the final state.
            decls, vals = [], []
            for a in args:
                v = self.fresh("_p")
                decls.append(f"auto {v} = {self.g(a)};")
                vals.append(v)
            kwvals = {}
            for k, node in kw.items():
                if k == "file" and self.canonical(node) in ("sys.stdout", "sys.stderr"):
                    continue  # not a typed value; the err flag below carries it
                v = self.fresh("_p")
                decls.append(f"auto {v} = {self.g(node)};")
                kwvals[k] = v
            sep = kwvals.get("sep", cstr(" "))
            end = kwvals.get("end", cstr("\n"))
            err = "true" if "file" in kw and self.canonical(kw["file"]) == "sys.stderr" else "false"
            joined = "".join(f", {v}" for v in vals)
            if "file" in kw and self.canonical(kw["file"]) not in ("sys.stdout", "sys.stderr"):
                call = f"pr_file({kwvals['file']}, {sep}, {end}{joined})"
            else:
                call = f"pr({sep}, {end}, {err}{joined})"
            return f"([&]() {{ {' '.join(decls)} {call}; }}())"
        if c == "len":
            if isinstance(args[0], ast.Call) and self.canonical(args[0].func) == "range":
                return f"len({self.g_aslist(args[0])})"
            return f"len({G(0)})"
        if c == "range":
            return self.g_aslist(n)
        if c in ("enumerate", "zip"):
            return self.g_aslist(n)
        if c in ("sorted",):
            rev = self.g(kw["reverse"]) if "reverse" in kw else "false"
            key = self.g_key(kw, self.elem_tv(args[0]))
            src = self.g_aslist(args[0]) if self.itk.get(id(args[0]), ("",))[0] != "value" else G(0)
            return f"l_sorted({src}, {key + ', ' if key else ''}{rev})"
        if c == "list":
            if not args:
                return f"{self.ct(tv)}()"
            if self.itk.get(id(args[0]), ("",))[0] == "value" and kind(self.t(args[0])) == "list":
                return f"{G(0)}.copy()"
            if self.itk.get(id(args[0]), ("",))[0] == "value":
                return f"to_list({G(0)})"
            return self.g_aslist(args[0])
        if c == "reversed":
            return f"l_reversed({self.g_aslist(args[0])})"
        if c == "set":
            if not args:
                return f"{self.ct(tv)}()"
            return f"set_from({self.g_setarg(args[0])})"
        if c == "collections.Counter":
            if not args:
                return f"{self.ct(tv)}()"
            if kind(self.t(args[0])) == "str" and self.itk.get(id(args[0]), ("",))[0] == "value":
                return f"counter_from({G(0)})"
            return f"counter_from({self.g_aslist(args[0])})"
        if c == "collections.deque":
            if not args:
                return f"{self.ct(tv)}()"
            return f"deque_from({self.g_aslist(args[0])})"
        if c == "collections.defaultdict":
            return f"{self.ct(tv)}()"
        if c == "dict.fromkeys":
            d, val = self.fresh("_d"), self.fresh("_v")
            lines = []
            self.g_loop(args[0], lambda o, dd, code, etv: o.append(f"{d}[{code}] = {val};"), lines, 0)
            return f"([&]() {{ {self.ct(tv)} {d}; {self.ct(arg(tv, 1))} {val} = {G(1)}; {' '.join(lines)} return {d}; }}())"
        if c == "dict":
            return f"{self.ct(tv)}()"
        if c in ("bytearray", "bytes"):
            if not args:
                return "List<i64>()"
            if kind(self.t(args[0])) == "str":
                return f"l_bytes({G(0)})"
            return f"l_fill<i64>({G(0)}, (i64)0)"
        if c == "iter":
            return f"{self.ct(tv)}{{{self.g_aslist(args[0])}, 0}}"
        if c == "next":
            return f"{G(0)}.next()"
        if c in ("sum", "min", "max", "any", "all"):
            return self.g_reduce(n, c, args, kw)
        if args and c in ("int", "float", "str", "bool") and kind(self.t(args[0])) == "py":
            return {"int": "py_int", "float": "py_float", "str": "py_str", "bool": "truthy"}[c] + f"({G(0)})"
        if c == "int":
            if not args:
                return "(i64)0"
            k = kind(self.t(args[0]))
            if k in ("str", "bytes"):
                return f"parse_int({G(0)}, {G(1)})" if len(args) > 1 else f"parse_int({G(0)})"
            return f"f2i({G(0)})"
        if c == "float":
            if not args:
                return "0.0"
            return f"parse_float({G(0)})" if kind(self.t(args[0])) in ("str", "bytes") else f"(double)({G(0)})"
        if c == "str":
            return f"to_str({G(0)})" if args else cstr("")
        if c == "repr":
            return f"repr({G(0)})"
        if c == "bool":
            return f"truthy({G(0)})" if args else "false"
        if c == "ord":
            x = args[0]
            if isinstance(x, ast.Subscript) and not isinstance(x.slice, ast.Slice) and kind(self.t(x.value)) == "str":
                return f"s_ord_at({self.g(x.value)}, {self.g(x.slice)})"
            return f"ord_({G(0)})"
        if c == "chr":
            return f"chr_({G(0)})"
        if c == "abs":
            return f"iabs({G(0)})"
        if c == "map":
            el = self.elem_tv(args[1])
            fn = args[0]
            rt = arg(tv, 0)
            if isinstance(fn, ast.Lambda):
                p = fn.args.args[0].arg
                f = f"[&](const {self.ct(el)}& l{self.scope_no(fn)}_{p}) {{ return {self.g(fn.body)}; }}"
            elif isinstance(fn, ast.Name) and fn.id in self.fns:
                f = f"[&](const {self.ct(el)}& _a) {{ return f_{fn.id}(_a); }}"
            else:
                fc = self.canonical(fn)
                ek = kind(el)
                ek = "str" if ek == "bytes" else ek
                conv = {("int", "str"): "parse_int(_a)", ("float", "str"): "parse_float(_a)",
                        ("str", None): "to_str(_a)", ("int", "float"): "f2i(_a)"}.get(
                    (fc, ek if fc != "str" else None), f"({self.ct(rt)})(_a)")
                f = f"[&](const {self.ct(el)}& _a) {{ return {conv}; }}"
            src = self.fresh("_m")
            lines = []

            def body(o, dd, code, etv):
                o.append(f"_r.append({src}({code}));")
            self.g_loop(args[1], body, lines, 0)
            return f"([&]() {{ auto {src} = {f}; List<{self.ct(rt)}> _r; {' '.join(lines)} return _r; }}())"
        if c == "input":
            if args:
                return f"(out_write({G(0)}), read_line())"
            return "read_line()"
        if c == "sys.stdin.readline":
            return "read_line_nl()"
        if c == "sys.stdin.read":
            return "read_all()"
        if c == "sys.stdin.readlines":
            return "read_lines()"
        if c == "sys.stdin.buffer.read":
            return "read_all_b()"
        if c == "sys.stdin.buffer.readline":
            return "read_line_b()"
        if c == "sys.stdin.buffer.readlines":
            return "read_lines_b()"
        if c == "sys.stdout.buffer.write":
            return f"out_write({G(0)})"
        if c == "sys.stdout.buffer.flush":
            return "flush_out()"
        if c == "sys.stdout.write":
            return f"out_write({G(0)})"
        if c == "sys.stderr.write":
            return f"pr(Str(), Str(), true, {G(0)})"
        if c == "sys.stdout.flush":
            return "flush_out()"
        if c == "open":
            if isinstance(args[0], ast.Constant) and args[0].value == 0:
                return "0"
            mode = self.g(args[1]) if len(args) > 1 else (self.g(kw["mode"]) if "mode" in kw else cstr("r"))
            return f"f_open({G(0)}, {mode})"
        if c == "divmod":
            t = self.ct(arg(tv, 0))
            return f"([&]() {{ {t} _a = {G(0)}, _b = {G(1)}; return std::tuple<{t}, {t}>(fdiv_(_a, _b), fmod_(_a, _b)); }}())"
        if c == "pow":
            if kind(tv) == "float":
                return f"f_pow((double)({G(0)}), (double)({G(1)}))"
            return f"ipow({', '.join(G(i) for i in range(len(args)))})"
        if c == "round":
            return f"round_({', '.join(G(i) for i in range(len(args)))})"
        if c in ("exit", "quit", "sys.exit"):
            return f"sys_exit({G(0) if args else ''})"
        if c == "sys.setrecursionlimit":
            return "(void)0"
        if c == "heapq.heappush":
            return f"h_push({G(0)}, ({self.ct(arg(self.t(args[0]), 0))})({G(1)}))"
        if c == "heapq.heappop":
            return f"h_pop({G(0)})"
        if c == "heapq.heapify":
            return f"h_heapify({G(0)})"
        if c in ("heapq.heappushpop", "heapq.heapreplace"):
            el = self.ct(arg(self.t(args[0]), 0))
            return f"h_{'pushpop' if c.endswith('pushpop') else 'replace'}({G(0)}, ({el})({G(1)}))"
        if c in ("bisect.bisect_left", "bisect.bisect_right"):
            fn = "lower_bound" if c.endswith("left") else "upper_bound"
            return f"([&]() {{ auto _l = {G(0)}; return (i64)(std::{fn}(_l.v->begin(), _l.v->end(), {G(1)}) - _l.v->begin()); }}())"
        if c == "bisect.insort":
            return f"([&]() {{ auto _l = {G(0)}; auto _x = {G(1)}; _l.v->insert(std::upper_bound(_l.v->begin(), _l.v->end(), _x), _x); }}())"
        if c.startswith("math."):
            f = c[5:]
            a = [G(i) for i in range(len(args))]
            if f in ("floor", "ceil"):
                if kind(self.t(args[0])) in ("int", "bool"):
                    return f"(i64)({a[0]})"
                return f"f2i(std::{f}((double)({a[0]})))"
            if f == "isqrt":
                return f"isqrt({a[0]})"
            if f in ("gcd", "lcm"):
                if len(a) != 2:
                    raise FlintError(n, f"math.{f}() of {len(a)} values is not in Flint v0")
                return f"m_{f}((i64)({a[0]}), (i64)({a[1]}))"
            if f == "factorial":
                return f"m_factorial({a[0]})"
            if f == "comb":
                return f"m_comb({a[0]}, {a[1]})"
            return f"m_{f}({', '.join(f'(double)({x})' for x in a)})"
        raise FlintError(n, f"{c}() is not available in Flint v0")

    def g_reduce(self, n, c, args, kw):
        tv = self.t(n)
        ct = self.ct(tv)
        if c in ("min", "max") and len(args) >= 2:
            fn = "std::min" if c == "min" else "std::max"
            return f"{fn}<{ct}>({{{', '.join(f'({ct})({self.g(a)})' for a in args)}}})"
        src = args[0]
        if isinstance(src, ast.GeneratorExp) and "key" not in kw:
            if c == "sum":
                start = self.g(args[1]) if len(args) > 1 else "(i64)0"
                fs = "true" if len(args) > 1 and kind(self.t(args[1])) == "float" else "false"
                ek = kind(self.t(src.elt))
                item = f"({ct})({{}})" if ct == "i64" or ek == "float" else "(i64)({})"
                return self.g_fused(src, f"Summer<{ct}, {PY_MINOR}> _acc(({ct})({start}), {fs});",
                                    lambda e: f"_acc.add({item.format(e)});", "return _acc.get();")
            if c == "any":
                return self.g_fused(src, "", lambda e: f"if (truthy({e})) return true;", "return false;")
            if c == "all":
                return self.g_fused(src, "", lambda e: f"if (!truthy({e})) return false;", "return true;")
            cmp = "<" if c == "min" else ">"
            return self.g_fused(src, f"{ct} _acc{{}}; bool _has = false;",
                                lambda e: f"{{ {ct} _v = {e}; if (!_has || _v {cmp} _acc) {{ _acc = _v; _has = true; }} }}",
                                f'if (!_has) die("ValueError", "{c}() arg is an empty sequence"); return _acc;')
        lst = self.g_aslist(src)
        if c == "sum":
            start = self.g(args[1]) if len(args) > 1 else "(i64)0"
            fs = "true" if len(args) > 1 and kind(self.t(args[1])) == "float" else "false"
            return f"l_sum<{ct}, {PY_MINOR}>({lst}, {start}, {fs})"
        if c == "any":
            return f"([&]() {{ auto _l = {lst}; for (auto& x : *_l.v) if (truthy(x)) return true; return false; }}())"
        if c == "all":
            return f"([&]() {{ auto _l = {lst}; for (auto& x : *_l.v) if (!truthy(x)) return false; return true; }}())"
        key = self.g_key(kw, self.elem_tv(src))
        return f"l_{c}({lst}{', ' + key if key else ''})"

    def g_method(self, n, k, m, recv, args, kw):
        G = lambda i: self.g(args[i])  # noqa: E731
        a = ", ".join(G(i) for i in range(len(args)) if not (isinstance(args[i], ast.Constant) and args[i].value is None))
        if k == "list":
            if m == "sort":
                rev = self.g(kw["reverse"]) if "reverse" in kw else "false"
                key = self.g_key(kw, arg(self.t(n.func.value), 0))
                return f"l_sort({recv}, {key + ', ' if key else ''}{rev})"
            if m == "extend":
                return f"{recv}.extend({self.g_aslist(args[0])})"
            if m == "remove":
                return f"{recv}.pop({recv}.index({a}))"
            if m == "pop" and args:
                return f"{recv}.pop({a})"
            return f"{recv}.{m}({a})"
        if k == "bytes":
            if m in ("split", "rsplit"):
                nosep = not args or (isinstance(args[0], ast.Constant) and args[0].value is None)
                limit = f", {G(1)}" if len(args) > 1 else ""
                if nosep:
                    return f"b_{'split_ws' if m == 'split' else 'rsplit_ws'}({recv}{limit})"
                return f"b_{m}({recv}, {G(0)}{limit})"
            if m in ("splitlines", "partition", "rpartition", "isspace", "decode") or \
                    (m in ("strip", "lstrip", "rstrip") and not args):
                return f"b_{m}({recv}{', ' + a if a and m != 'decode' else ''})"
            if m == "join":
                src = args[0]
                lst = self.g_aslist(src) if self.itk.get(id(src), ("",))[0] != "value" or kind(self.t(src)) != "list" else G(0)
                return f"b_join({recv}, {lst})"
            code = self.g_method(n, "str", m, recv, args, kw)
            return f"Bytes({code})" if kind(self.t(n)) == "bytes" else code
        if k == "str" and m == "encode":
            return f"Bytes({recv})"
        if k == "str":
            if m in ("split", "rsplit"):
                nosep = not args or (isinstance(args[0], ast.Constant) and args[0].value is None)
                limit = f", {G(1)}" if len(args) > 1 else ""
                if nosep:
                    return f"s_split({recv})" if m == "split" and not limit else \
                        f"s_{'split_ws' if m == 'split' else 'rsplit'}({recv}{limit or ', -1'})"
                return f"s_{m}({recv}, {G(0)}{limit})"
            if m in ("decode", "encode"):
                return recv
            if m == "join":
                src = args[0]
                lst = self.g_aslist(src) if self.itk.get(id(src), ("",))[0] != "value" or kind(self.t(src)) != "list" else G(0)
                return f"s_join({recv}, {lst})"
            if m == "format":
                return self.g_format(n, args, kw)
            if m == "isnumeric" or m == "isdecimal":
                m = "isdigit"
            if m in ("index",):
                return f"s_index({recv}, {a})"
            return f"s_{m}({recv}{', ' + a if a else ''})"
        if k == "dict":
            if m == "get":
                vt = self.ct(arg(self.t(n.func.value), 1))
                return f"{recv}.get({G(0)}, ({vt})({G(1)}))"
            if m == "setdefault":
                vt = self.ct(arg(self.t(n.func.value), 1))
                return f"{recv}.setdefault({G(0)}, ({vt})({G(1)}))"
            if m == "most_common":
                return f"{recv}.most_common({a})"
            return f"{recv}.{m}({a})"
        if k == "set":
            if m in SET_FN:
                return f"{SET_FN[m]}({recv}{''.join(', ' + self.g_setarg(x) for x in args)})"
            if m == "update":
                return "(" + ", ".join(f"{recv}.update({self.g_setarg(x)})" for x in args) + ")" if args else "(void)0"
            return f"{recv}.{m}({a})"
        if k == "deque":
            return f"{recv}.{m}({a})"
        if k == "file":
            return f"{recv}.{m}({a})"
        if k == "fileb":
            if m == "readlines":
                return f"as_bytes({recv}.readlines())"
            return f"Bytes({recv}.{m}())" if m in ("read", "readline") else f"{recv}.{m}({a})"
        if k == "stdin":
            return {"read": "read_all()", "readline": "read_line_nl()", "readlines": "read_lines()"}[m]
        if k == "stdinb":
            return {"read": "read_all_b()", "readline": "read_line_b()", "readlines": "read_lines_b()"}[m]
        if k == "stdoutb":
            return "flush_out()" if m == "flush" else f"out_write({a})"
        if k == "stdout":
            return "flush_out()" if m == "flush" else f"out_write({a})"
        if k == "stderr":
            return "(void)0" if m == "flush" else f"pr(Str(), Str(), true, {a})"
        raise FlintError(n, f".{m}() cannot be compiled")

    def g_format(self, n, args, kw):
        f = n.func.value
        if not isinstance(f, ast.Constant) or not isinstance(f.value, str):
            raise FlintError(n, "str.format needs a literal format string in Flint v0", "use an f-string")
        s, parts, auto = f.value, [], 0
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "{" and i + 1 < len(s) and s[i + 1] == "{":
                parts.append(f"put(_s, {cstr('{')});")
                i += 2
            elif ch == "}" and i + 1 < len(s) and s[i + 1] == "}":
                parts.append(f"put(_s, {cstr('}')});")
                i += 2
            elif ch == "{":
                j = s.index("}", i)
                field = s[i + 1:j]
                name, _, spec = field.partition(":")
                if name == "":
                    x = self.g(args[auto])
                    auto += 1
                elif name.isdigit():
                    x = self.g(args[int(name)])
                else:
                    x = self.g(kw[name])
                parts.append(f'fmt(_s, {x}, "{spec}");' if spec else f"put(_s, {x});")
                i = j + 1
            else:
                j = i
                while j < len(s) and s[j] not in "{}":
                    j += 1
                parts.append(f"put(_s, {cstr(s[i:j])});")
                i = j
        return f"([&]() {{ std::string _s; {' '.join(parts)} return mkstr(_s); }}())"


def arg_list(tv):
    return find(tv).t.a


def target_names(t):
    return {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}


# ---------- driver

def to_cpp(path):
    with open(path) as f:
        src = f.read()
    try:
        tree = ast.parse(src, filename=path)
    except SyntaxError as e:
        raise FlintError(type("N", (), {"lineno": e.lineno or 0, "col_offset": (e.offset or 1) - 1})(),
                         f"syntax error: {e.msg}")
    c = Compiler(path)
    c.infer(tree)
    cpp = c.generate()
    return ('#include "flint_py.h"\n' + cpp) if (c.pymods or c.pyfrom) else cpp


FALLBACK = """// A value did not fit the compiled signature, or an int outgrew 64 bits: CPython runs this call instead.
static PyObject* fallback(const char* why) {
  PyErr_SetString(PyExc_RuntimeError, (std::string("__flint_fallback__: ") + why).c_str()); return nullptr;
}
"""


def ext_cpp(tree, modname, exports, known=None):
    """C++ for a CPython extension exposing `exports` (top-level functions whose parameters are annotated).
    `known` describes module globals that exist in Python but are not passed in, for error messages."""
    c = Compiler("<ext>")
    c.ext = (modname, exports)
    c.known = known or {}
    for s in tree.body:
        if isinstance(s, ast.FunctionDef) and s.name in exports:
            s.flint_export = True
    c.infer_with_exports(tree, exports)
    return '#include "flint_py.h"\n' + FALLBACK + c.generate()


def build_ext(cpp, modname):
    """Compiles extension C++ against the running interpreter's headers; returns the .so path (cached)."""
    import subprocess
    import sysconfig
    os.makedirs(CACHE, exist_ok=True)
    so = os.path.join(CACHE, f"{modname}{sysconfig.get_config_var('EXT_SUFFIX') or '.so'}")
    if os.path.exists(so):
        return so
    src = os.path.join(CACHE, f"{modname}.cpp")
    with open(src, "w") as f:
        f.write(cpp)
    flags = ext_link_flags()
    r = subprocess.run([CXX] + CXXFLAGS + ["-DFLINT_EXT", "-include", RUNTIME, "-I", os.path.dirname(RUNTIME),
                        "-I", sysconfig.get_paths()["include"]] + flags + [src, "-o", so + ".tmp"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("C++ backend rejected extension code (" + src + "):\n" + "\n".join(r.stderr.splitlines()[:8]))
    os.replace(so + ".tmp", so)
    return so


def pch():
    import subprocess
    if not uses_pch():
        return None
    with open(RUNTIME, "rb") as f:
        # clang pins the header's path and mtime, so a touched (even unchanged) header needs a new PCH
        h = hashlib.sha1(f.read() + " ".join([CXX, RUNTIME, str(os.stat(RUNTIME).st_mtime_ns)] + CXXFLAGS).encode()).hexdigest()[:12]
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, f"flint-{h}.pch")
    if not os.path.exists(p):
        tmp = p + f".{os.getpid()}"
        subprocess.run([CXX] + CXXFLAGS + ["-x", "c++-header", RUNTIME, "-o", tmp], check=True)
        os.replace(tmp, p)
    return p


def build(path, out):
    import subprocess
    cpp = to_cpp(path)
    os.makedirs(CACHE, exist_ok=True)
    key = hashlib.sha1((cpp + open(RUNTIME).read() + version_hash()).encode()).hexdigest()[:16]
    cached = os.path.join(CACHE, f"bin-{key}")
    if not os.path.exists(cached):
        src = os.path.join(CACHE, f"src-{key}.cpp")
        with open(src, "w") as f:
            f.write(cpp)
        p = pch()
        cmd = [CXX] + CXXFLAGS + (["-include-pch", p] if p else []) + ["-include", RUNTIME, src, "-o", cached + ".tmp"]
        if cpp.startswith('#include "flint_py.h"'):
            pc = python_config()
            if not (os.path.exists(pc) or shutil.which(pc)):
                sys.stderr.write(f"{path}: internal error: {pc} not found, so this program cannot embed CPython\n")
                sys.exit(2)
            inc = subprocess.run([pc, "--includes"], capture_output=True, text=True).stdout.split()
            ld = subprocess.run([pc, "--embed", "--ldflags"], capture_output=True, text=True).stdout.split()
            if sys.platform.startswith("linux"):
                # The embedded binary must find libpython at run time. It often lives in a
                # uv or venv prefix that is not on the loader path, so record where it was.
                ld += ["-Wl,-rpath," + flag[2:] for flag in ld if flag.startswith("-L")]
            cmd += ["-I", os.path.dirname(RUNTIME)] + inc + ld
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            sys.stderr.write(f"{path}: internal error: the C++ backend rejected generated code ({src})\n")
            sys.stderr.write("\n".join(r.stderr.splitlines()[:12]) + "\n")
            sys.exit(2)
        os.replace(cached + ".tmp", cached)
    if out:
        if os.path.exists(out):
            os.remove(out)
        os.link(cached, out) if os.stat(CACHE).st_dev == os.stat(os.path.dirname(os.path.abspath(out))).st_dev \
            else subprocess.run(["cp", cached, out], check=True)
    return cached


SKILL = """---
name: flint
description: Write new programs, scripts, CLIs, data-processing jobs and algorithms in Flint - Python syntax compiled to native code (C speed, fewer tokens than Python). Use whenever you would otherwise write a standalone Python, Rust, Go or C program.
---

# Writing Flint

Save the program as a `.py` file and run it with `flint run file.py < input` (it compiles, caches
and runs). `flint build file.py -o prog` makes a binary. If the compiler reports an error it prints a
`fix:` line; apply it and rerun. Imports Flint does not implement natively (numpy, pandas, torch, ...)
run through CPython automatically; convert their results with int(), float() or str().

"""

CLAUDE_LINE = ("Write new standalone programs and scripts in Flint (Python syntax compiled to native code); "
               "see the flint skill and run them with `flint run file.py`.")


def init(target):
    """Installs the Flint skill and a CLAUDE.md line into a project, so Claude Code writes Flint by default."""
    with open(os.path.join(HERE, "FLINT.md")) as f:
        ref = f.read()
    skill_dir = os.path.join(target, ".claude", "skills", "flint")
    os.makedirs(skill_dir, exist_ok=True)
    with open(os.path.join(skill_dir, "SKILL.md"), "w") as f:
        f.write(SKILL + ref.split("\n", 1)[1])
    md = os.path.join(target, "CLAUDE.md")
    existing = open(md).read() if os.path.exists(md) else ""
    if CLAUDE_LINE not in existing:
        with open(md, "a") as f:
            f.write(("\n" if existing and not existing.endswith("\n") else "") + CLAUDE_LINE + "\n")
    sys.stdout.write(f"flint: installed the skill in {skill_dir} and the default in {md}\n")
    return 0


def build_web(path, out, node=False):
    """Compiles to WebAssembly: out.js (an ES module factory) and out.wasm; with node=True a script that runs main."""
    import subprocess
    cpp = to_cpp(path)
    if cpp.startswith('#include "flint_py.h"'):
        raise FlintError(type("N", (), {"lineno": 1, "col_offset": 0})(), "Python libraries are not available in --web builds")
    os.makedirs(CACHE, exist_ok=True)
    src = os.path.join(CACHE, "web-" + hashlib.sha1(cpp.encode()).hexdigest()[:16] + ".cpp")
    with open(src, "w") as f:
        f.write("#include <emscripten.h>\n" + cpp)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    r = subprocess.run([os.environ.get("FLINT_EMCC", "em++"), "-std=c++20", "-O3", "-w", "-include", RUNTIME, src,
                        "-o", out, "-sALLOW_MEMORY_GROWTH=1", "-sSTACK_SIZE=8MB"] +
                       (["-sENVIRONMENT=node", "-sNODERAWFS=1"] if node else
                        ["-sMODULARIZE=1", "-sEXPORT_ES6=1", "-sEXPORTED_RUNTIME_METHODS=HEAPF64,HEAP64", "-sENVIRONMENT=web"]),
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(f"{path}: internal error: emcc rejected generated code ({src})\n")
        sys.stderr.write("\n".join(r.stderr.splitlines()[:12]) + "\n")
        sys.exit(2)


def run_memo(path):
    try:
        st = os.stat(path)
    except OSError:
        return os.devnull
    key = f"{os.path.abspath(path)}|{st.st_mtime_ns}|{st.st_size}|{version_hash()}|{CXX}"
    return os.path.join(CACHE, "run-" + hashlib.sha1(key.encode()).hexdigest()[:16])


def save_memo(memo, what):
    if memo == os.devnull:
        return
    try:
        os.makedirs(CACHE, exist_ok=True)
        with open(memo + f".{os.getpid()}", "w") as f:
            f.write(what)
        os.replace(memo + f".{os.getpid()}", memo)
    except OSError:
        pass


def main(argv):
    if argv and argv[0] == "init":
        return init(argv[1] if len(argv) > 1 else ".")
    if len(argv) < 2 or argv[0] not in ("build", "run", "emit"):
        sys.stdout.write(__doc__)
        return 2
    cmd, path = argv[0], argv[1]
    try:
        if cmd == "emit":
            sys.stdout.write(to_cpp(path))
            return 0
        out = None
        if cmd == "build" and ("--web" in argv or "--wasm-node" in argv):
            build_web(path, argv[argv.index("-o") + 1] if "-o" in argv else os.path.splitext(path)[0] + ".js",
                      node="--wasm-node" in argv)
            return 0
        if cmd == "build":
            out = argv[argv.index("-o") + 1] if "-o" in argv else os.path.splitext(path)[0]
        t0 = time.time()
        if cmd == "run":
            # Remember, per source file version, whether it compiles whole, so a restart skips type inference.
            memo = run_memo(path)
            known = None
            try:
                with open(memo) as f:
                    known = f.read().split("\t", 1)
            except OSError:
                pass
            # If the native run meets something only CPython does exactly, it starts over in CPython.
            py = os.environ.get("FLINT_PYTHON", sys.executable)
            os.environ["FLINT_RERUN"] = f"{py}\n{os.path.abspath(path)}\n{SRC}"
            if known and known[0] == "native" and os.path.exists(known[1]):
                os.execv(known[1], [known[1]] + argv[2:])
            if known and known[0] == "hybrid":
                if os.environ.get("FLINT_REPORT") == "1":
                    sys.stderr.write(f"flint: whole program stays hybrid ({known[1]})\n")
                exe = None
            else:
                try:
                    if to_cpp(path).startswith('#include "flint_py.h"'):
                        # Values from Python libraries would all be dynamic objects; hybrid mode gives the hot
                        # functions real native types instead.
                        raise FlintError(type("N", (), {"lineno": 0, "col_offset": 0})(), "uses Python libraries")
                    exe = build(path, None)
                    save_memo(memo, f"native\t{exe}")
                except Exception as e:  # noqa: BLE001 - a compiler bug must not stop the program running
                    if not isinstance(e, FlintError):
                        sys.stderr.write(f"flint: internal error compiling {path}; it runs in Python (please report "
                                         f"it: https://github.com/okarin1511/flintlang/issues)\n  {type(e).__name__}: {e}\n")
                        e = FlintError(type("N", (), {"lineno": 0, "col_offset": 0})(), f"internal error: {e}")
                    # Not compilable as a whole: run it in CPython with loop-heavy functions compiled natively.
                    why = f"{path}:{e.line}: {e.msg}"
                    if os.environ.get("FLINT_REPORT") == "1":
                        sys.stderr.write(f"flint: whole program stays hybrid ({why})\n")
                    save_memo(memo, f"hybrid\t{why}")
                    exe = None
            if exe is None:
                del os.environ["FLINT_RERUN"]
                if os.path.realpath(py) == os.path.realpath(sys.executable):
                    from flintlang.hybrid import main as hybrid_main  # same interpreter: skip a second startup
                    hybrid_main([path] + argv[2:])
                    return 0
                os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [SRC, os.environ.get("PYTHONPATH")]))
                os.execv(py, [py, "-c", "import sys; from flintlang.hybrid import main; main(sys.argv[1:])", path] + argv[2:])
            os.execv(exe, [exe] + argv[2:])
        exe = build(path, out)
        if os.environ.get("FLINT_TIME"):
            sys.stderr.write(f"flintc: {time.time() - t0:.3f}s\n")
        if cmd == "run":
            os.execv(exe, [exe] + argv[2:])
        return 0
    except FlintError as e:
        sys.stderr.write(f"{path}:{e.line}:{e.col}: error: {e.msg}\n")
        if e.fix:
            sys.stderr.write(f"  fix: {e.fix}\n")
        return 1


def cli():
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    cli()
