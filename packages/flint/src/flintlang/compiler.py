#!/usr/bin/env python3
"""flintc: compiles a Flint program to a native binary.

Flint's syntax is Python's, so models write it fluently. Its semantics are
chosen for speed: int is 64-bit, str is a byte string, every variable has one
static type inferred from use. The program is parsed with Python's own parser,
typed by unification, emitted as C++ against runtime/flint.h, and built with
clang++ or g++ at -O2, using a cached precompiled header with clang++.

  flint build main.py -o prog     compile
  flint run main.py [args]        compile (cached) and run
  flint advise main.py [args]     run it, then say how to rewrite its hot code so it compiles (--json)
  flint emit main.py              print the generated C++
  flint build main.py --web -o app.js   WebAssembly for the browser (@export functions)
  flint init [dir]                make Claude Code write Flint in that project
"""
import ast
import builtins
import hashlib
import os
import shutil
import sys
import time
import tokenize

from flintlang import reasons, unidata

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
        for f in ("compiler.py", "hybrid.py", "outline.py", "launch.py", "unidata.py", os.path.join("runtime", "flint.h"),
                  os.path.join("runtime", "flint_py.h")):
            with open(os.path.join(HERE, f), "rb") as fh:
                h.update(fh.read())
        # Cached binaries, extensions and hybrid decisions key on this hash, so switching
        # compiler or platform must not reuse what another compiler built.
        h.update(" ".join([CXX, sys.platform] + CXXFLAGS).encode())
        _version = h.hexdigest()[:12]
    return _version


class SourceError(Exception):
    """The input source file could not be opened or read."""


class BackendError(Exception):
    """clang rejected generated C++: a Flint bug. `flint run` then runs the program in CPython instead."""


class BackendUnavailable(OSError):
    """The C++ compiler did not judge the generated code: it could not start or write its files (TMPDIR,
    a full disk), was killed by a signal or timed out. Unlike a rejection, this may not happen again,
    so nothing remembers it."""


def cxx_failed(r, src, what):
    """The error for a C++ compile `r` of `src` that failed: a rejection when the compiler ran and reported
    errors located in the generated file, BackendUnavailable otherwise."""
    lines = r.stderr.splitlines()
    if r.returncode > 0 and any(line.startswith(src + ":") for line in lines):
        return what(f"{src}):\n" + "\n".join(lines[:12]))
    return BackendUnavailable(f"the C++ compiler failed without judging the code (exit {r.returncode}): "
                              + " ".join(lines[:3]))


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
# "num" is a value that is a bool, an int or a float depending on the moment (`x = 0` then `x += 0.5`).
# It appears only where such values really meet; the C++ type is Num, a tagged int64/double.
NUMK = {"bool", "int", "float", "num"}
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
    if t.k.startswith("obj:"):
        return t.k[4:]
    return t.k


# The base class of each native class that has one, for the program being compiled (set by Compiler.infer).
OBJ_BASE = {}


def obj_chain(k):
    """The kinds of a class and its bases, nearest first: obj:B, obj:A."""
    out = []
    while k is not None:
        out.append(k)
        b = OBJ_BASE.get(k[4:])
        k = f"obj:{b}" if b else None
    return out


def obj_join(ka, kb):
    """The nearest common base of two classes' kinds, or None (not classes, or of unrelated hierarchies).
    A value typed by a base class may hold an instance of any of its subclasses."""
    if not (ka.startswith("obj:") and kb.startswith("obj:")):
        return None
    up = obj_chain(kb)
    return next((k for k in obj_chain(ka) if k in up), None)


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
    if ka in NUMK and kb in NUMK:
        b.parent = a
        a.t = T("num")  # one place holding two kinds of number: Python keeps each value's own type
        return
    j = obj_join(ka, kb)
    if j is not None:  # instances of two classes of one hierarchy: typed by the nearest common base
        b.parent = a
        a.t = T(j)
        return
    if "py" in (ka, kb):
        raise FlintError(node, f"a Python value meets a Flint {kb if ka == 'py' else ka}",
                         "convert at the boundary with int(...), float(...) or str(...)")
    raise FlintError(node, f"type mismatch: {show(a)} vs {show(b)}",
                     "a Flint variable, list element or dict value holds one type; use a separate name")


MODULES = {"sys", "math", "heapq", "collections", "string", "bisect", "functools", "itertools", "dataclasses"}
BUILTINS = {"print", "len", "range", "enumerate", "zip", "sorted", "reversed", "list", "set", "dict", "tuple",
            "int", "float", "str", "bool", "ord", "chr", "abs", "min", "max", "sum", "any", "all", "map",
            "input", "iter", "next", "divmod", "pow", "round", "open", "exit", "quit", "repr", "bytearray",
            "bytes", "isinstance"}
IMPORTABLE = {
    "collections": {"deque", "defaultdict", "Counter"},
    "heapq": {"heappush", "heappop", "heapify", "heappushpop", "heapreplace"},
    "math": {"sqrt", "floor", "ceil", "log", "log2", "log10", "exp", "sin", "cos", "tan", "atan2", "hypot",
             "gcd", "isqrt", "inf", "pi", "e", "fabs", "pow", "lcm", "comb", "factorial", "atan", "asin", "acos"},
    "sys": {"stdin", "stdout", "stderr", "exit", "setrecursionlimit", "maxsize", "argv"},
    "string": {"ascii_lowercase", "ascii_uppercase", "ascii_letters", "digits"},
    "bisect": {"bisect_left", "bisect_right", "insort"},
    "dataclasses": {"dataclass"},
    "js": {"export"},
}
ANNOTATION_ONLY = {"typing", "__future__"}
# The builtin exceptions native code raises, or a program may raise or catch, and their base classes.
EXC_PARENT = {"BaseException": None, "Exception": "BaseException", "SystemExit": "BaseException",
              "ArithmeticError": "Exception", "ZeroDivisionError": "ArithmeticError",
              "OverflowError": "ArithmeticError", "LookupError": "Exception", "KeyError": "LookupError",
              "IndexError": "LookupError", "ValueError": "Exception", "TypeError": "Exception",
              "RuntimeError": "Exception", "NotImplementedError": "RuntimeError", "AssertionError": "Exception",
              "AttributeError": "Exception", "NameError": "Exception", "UnboundLocalError": "NameError",
              "StopIteration": "Exception", "EOFError": "Exception", "OSError": "Exception",
              "FileNotFoundError": "OSError", "PermissionError": "OSError", "IsADirectoryError": "OSError",
              "NotADirectoryError": "OSError", "FileExistsError": "OSError"}
EXC_ALIAS = {"IOError": "OSError", "EnvironmentError": "OSError"}
# Raised by native code only, with more than one base class.
EXC_BASES = [("io.UnsupportedOperation", "OSError"), ("io.UnsupportedOperation", "ValueError")]
# builtins that take numbers or strings: given an object, Python needs dunders Flint does not compile
NUMBER_BUILTINS = {"abs", "int", "float", "round", "divmod", "pow", "ord", "chr", "sum", "range", "bytes",
                   "bytearray", "dict.fromkeys", "collections.Counter", "set"}
MATH_FLOAT = {"sqrt", "log", "log2", "log10", "exp", "sin", "cos", "tan", "atan2", "hypot", "fabs", "pow",
              "atan", "asin", "acos"}
UNSUPPORTED = {
    ast.ClassDef: ("classes are not in Flint v0", "use tuples, or parallel lists or dicts"),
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


def literal(e):
    """A constant expression with no None in it: a class attribute or dataclass default Flint inlines."""
    return is_const(e) and not any(isinstance(x, ast.Constant) and x.value is None for x in ast.walk(e))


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


def is_super(e):
    """super() with no arguments."""
    return isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id == "super" and \
        not e.args and not e.keywords


def is_super_init(st):
    """A statement `super().__init__(...)`."""
    return isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and \
        isinstance(st.value.func, ast.Attribute) and st.value.func.attr == "__init__" and is_super(st.value.func.value)


def always_raises(fn):
    """True if a function body ends in a raise (an abstract method), so it never returns."""
    body = [b for b in fn.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
    return bool(body) and isinstance(body[-1], ast.Raise)


def done_before(at, body, st):
    """The attributes set by the statements before `st`."""
    out = set()
    for a, b in zip(at, body):
        if b is st:
            break
        out.update(a)
    return out


class Fn:
    def __init__(self, node, cls=None):
        self.node = node
        self.name = node.name if cls is None else f"{cls}.{node.name}"
        self.cname = f"f_{node.name}" if cls is None else f"m_{cls}_{node.name}"
        self.cls = cls  # the class a method belongs to, else None
        self.params = [a.arg for a in node.args.args]
        self.ptv = {p: TV() for p in self.params}
        self.ret = TV()
        self.locals = {}
        self.globals = set()
        self.called = False
        self.returns_value = False
        self.export = False


class Cls:
    """A class Flint compiles: a plain class whose __init__ sets its attributes, or a @dataclass.
    Instances are handles to one struct of fields, so aliasing works as in Python."""

    def __init__(self, node, dataclass):
        self.node = node
        self.name = node.name
        self.dataclass = dataclass
        self.fields = {}     # attribute -> TV, in the order dataclass fields (or __init__) set them
        self.consts = {}     # class-level constant -> its value expression
        self.methods = {}    # name -> Fn
        self.base = None     # the Cls it inherits from (single inheritance), else None
        self.subs = []       # the classes that inherit from it directly
        self.made = False    # an instance is created somewhere (only those classes' methods can be dispatched to)

    def mro(self):
        """The class and its bases, as Python's method resolution order has them (single inheritance)."""
        c, out = self, []
        while c is not None:
            out.append(c)
            c = c.base
        return out

    def subtree(self):
        """The class and every class that inherits from it, in class-id order (depth first)."""
        out = [self]
        for s in self.subs:
            out += s.subtree()
        return out

    def root(self):
        return self.mro()[-1]

    def hier(self):
        """True if instances share a handle type with other classes (it has a base or a subclass)."""
        r = self.root()
        return bool(r.subs)

    def owner(self, f):
        """The class whose struct holds field f: the furthest base that has it."""
        return [k for k in self.mro() if f in k.fields][-1]

    def find(self, name, where="methods"):
        """The class in the MRO that defines `name` in its methods (or consts), or None."""
        return next((k for k in self.mro() if name in getattr(k, where)), None)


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
            elif isinstance(s, ast.Try):
                walk(s.body)
                for h in s.handlers:
                    walk(h.body)
                walk(s.orelse)
                walk(s.finalbody)
            elif isinstance(s, ast.With):
                for item in s.items:
                    if item.optional_vars is not None:
                        target(item.optional_vars)
                walk(s.body)
            elif isinstance(s, ast.Global):
                glob.update(s.names)
    walk(body)
    return names - glob, glob


def text_literal(node, v):
    """True if a str literal holds non-ASCII text. Native strings are UTF-8, which cannot hold a lone
    surrogate ("\\ud800"), so a literal with one stays in CPython."""
    if v.isascii():
        return False
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        raise FlintError(node, "a string with a lone surrogate is not in native Flint (it runs in CPython)")
    return True


def spec_lit(spec):
    """A format spec as the inside of a C string literal (a fill character may be any character)."""
    return cstr(spec)[5:].rsplit('", ', 1)[0]


CODECS = {"utf-8": "", "ascii": "_ascii", "iso8859-1": "_latin1"}  # codecs.lookup() names Flint does natively


def codec(node, args, kw):
    """The runtime suffix for str.encode() / bytes.decode() with these arguments (literals only)."""
    import codecs
    if len(args) > 2 or set(kw) - {"encoding", "errors"}:
        raise FlintError(node, "encode()/decode() takes an encoding and errors")
    enc = args[0] if args else kw.get("encoding")
    errors = args[1] if len(args) > 1 else kw.get("errors")
    for a in (enc, errors):
        if a is not None and not (isinstance(a, ast.Constant) and isinstance(a.value, str)):
            raise FlintError(node, "encode()/decode() needs a literal encoding and errors in native Flint")
    try:
        name = codecs.lookup(enc.value).name if enc is not None else "utf-8"
    except LookupError:
        raise FlintError(node, f"unknown encoding {enc.value!r}")
    if name not in CODECS:
        raise FlintError(node, f"the {name} codec is not in native Flint (it runs in CPython)")
    return CODECS[name]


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
        self.classes = {}   # class name -> Cls
        self.obj_base = {}  # class name -> the name of its base class, for classes that have one
        self.attrk = {}     # id(Attribute) -> ("field" | "const" | "constd", class name)
        self.dret = {}      # id(node) -> the type of a call or constant that is one of several (see impls)
        self.globals = {}
        self.cur = None
        self.scopes = []
        self.final = False
        self.tmp = 0
        self.held = {}  # id(node) -> the C++ temporary already holding its value (chained comparisons)
        self.ext = None     # extension mode: (module name, [exported function names])
        self.non_ascii = False  # a str literal holds non-ASCII text
        self.pymods = {}    # local name -> Python module, e.g. np -> numpy
        self.pyfrom = {}    # local name -> (module, attr) from `from numpy import array`
        self.known = {}     # hybrid: module globals that exist in Python but are not passed in -> what they are
        self.late = False   # inference: values of unknown type may now link with where they flow (see flow)
        self.cond_only = set()  # id(BoolOp) mixing kinds like str and int: compiled only where a truth value is wanted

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
        OBJ_BASE.clear()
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
            elif isinstance(s, (ast.Import, ast.ImportFrom)) and \
                    all((getattr(s, "module", None) or a.name) in ANNOTATION_ONLY for a in s.names):
                # typing and __future__ only shape annotations, which Flint reads itself; a name from them
                # used as a value is undefined here, so that code runs in CPython.
                pass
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
        for i, s in enumerate(tree.body):
            if isinstance(s, ast.ClassDef):
                if s.name in self.fns or s.name in self.classes:
                    raise FlintError(s, f"{s.name} is defined twice")
                self.classes[s.name] = self.setup_class(s)
                # Python creates the class when this statement runs: code before it that could reach the
                # class (any call, or its name) would meet a NameError there, so it runs in CPython.
                for e in tree.body[:i]:
                    if not isinstance(e, (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom)) and \
                            any(isinstance(x, ast.Call) or (isinstance(x, ast.Name) and x.id == s.name) for x in ast.walk(e)):
                        raise FlintError(e, f"this runs before class {s.name} is defined")
        main_body = [s for s in tree.body if not isinstance(s, (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom))]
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
        for fn in self.all_fns():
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
        # Passes until nothing changes. A value flowing somewhere before its own type is known waits for a
        # later pass; only in the late phase does it link the two (see flow), then a final pass checks.
        for phase in ("normal", "late", "settle"):
            self.late = phase != "normal"
            if phase == "settle" and not self.settle_empty():
                break
            same = 0
            for _ in range(40):
                before = self.snapshot()
                self.i_pass()
                same = same + 1 if self.snapshot() == before else 0
                if same == 2:
                    break
        self.final = True
        self.i_pass()

    def all_fns(self):
        """Top-level functions, then every class's methods."""
        return list(self.fns.values()) + [m for c in self.classes.values() for m in c.methods.values()]

    def setup_class(self, s):
        """Checks that a class is one Flint compiles exactly and records its fields, constants and methods.
        A class may inherit from one native class defined before it. Anything else (multiple inheritance,
        a builtin base, a metaclass, properties, other dunders, attributes set outside __init__, ...) is
        a FlintError, so the program runs in CPython."""
        if not s.name.isascii():
            raise FlintError(s, "non-ASCII class names are not in native Flint yet")
        if s.keywords:
            raise FlintError(s, "a metaclass or class keyword argument is not in Flint v0")
        if len(s.bases) > 1:
            raise FlintError(s, "multiple inheritance is not in Flint v0")
        base = None
        for b in s.bases:
            if isinstance(b, ast.Name) and b.id in self.classes:
                base = self.classes[b.id]
            elif isinstance(b, ast.Name) and b.id == "object":
                pass
            elif isinstance(b, ast.Name) and hasattr(builtins, b.id):
                raise FlintError(b, f"inheritance from a builtin type ({b.id}) is not in Flint v0")
            else:
                raise FlintError(b, f"inheritance from {ast.unparse(b)}, which is not a native class defined "
                                    "before it, is not in Flint v0")
        dataclass = False
        for d in s.decorator_list:
            dc = d.func if isinstance(d, ast.Call) else d
            if self.canonical(dc) != "dataclasses.dataclass":
                raise FlintError(d, "the only class decorator in Flint v0 is @dataclass")
            if isinstance(d, ast.Call) and (d.args or d.keywords):
                raise FlintError(d, "@dataclass(...) with options is not in Flint v0")
            dataclass = True
        c = Cls(s, dataclass)
        c.base = base
        defaults = {}
        for b in s.body:
            if isinstance(b, ast.Pass) or (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant)
                                           and isinstance(b.value.value, str)):
                continue
            if isinstance(b, ast.FunctionDef):
                self.add_method(c, b)
            elif isinstance(b, ast.Assign) and len(b.targets) == 1 and isinstance(b.targets[0], ast.Name):
                self.add_const(c, b.targets[0].id, b.value, b)
            elif isinstance(b, ast.AnnAssign) and isinstance(b.target, ast.Name) and b.simple:
                name = b.target.id
                if not dataclass:
                    if b.value is not None:
                        self.add_const(c, name, b.value, b)
                    continue  # an annotation alone makes no attribute
                ann = b.annotation
                if any(isinstance(x, (ast.Name, ast.Attribute)) and getattr(x, "id", getattr(x, "attr", None))
                       in ("ClassVar", "InitVar", "KW_ONLY") for x in ast.walk(ann)):
                    raise FlintError(b, "ClassVar, InitVar and KW_ONLY fields are not in Flint v0")
                if name in c.fields or name.startswith("__"):
                    raise FlintError(b, f"field {name} is not in Flint v0")
                if b.value is not None and not literal(b.value):
                    raise FlintError(b.value, "a dataclass field default must be a literal in Flint v0",
                                     "field(default_factory=...) is not in Flint v0 yet")
                c.fields[name] = (ann, b.value)
            else:
                raise FlintError(b, "this statement in a class body is not in Flint v0")
        inherited = base.fields if base else {}
        if dataclass:
            if "__init__" in c.methods:
                raise FlintError(c.methods["__init__"].node, "a dataclass with its own __init__ is not in Flint v0")
            # The fields of the nearest dataclass base come first, in their order; one redefined here keeps
            # its place and takes its new annotation and default.
            up = next((k for k in base.mro() if k.dataclass), None) if base else None
            c.dcf = dict(up.dcf) if up else {}
            c.dcf.update(c.fields)
            if "self" in c.dcf:
                raise FlintError(s, "a dataclass field named self is not in Flint v0")
            seen_default = False
            for f, (ann, dflt) in c.dcf.items():
                if dflt is None and seen_default:
                    raise FlintError(s, f"non-default argument '{f}' follows default argument")
                seen_default = seen_default or dflt is not None
            src = "def __init__(self" + "".join(f", {f}" for f in c.dcf) + "):\n" + \
                "".join(f"    self.{f} = {f}\n" for f in c.dcf) + ("    pass\n" if not c.dcf else "")
            init = ast.parse(src).body[0]
            for x in ast.walk(init):
                if "lineno" in x._attributes:
                    x.lineno, x.col_offset, x.end_lineno, x.end_col_offset = s.lineno, s.col_offset, s.lineno, s.col_offset
            for a, (f, (ann, _)) in zip(init.args.args[1:], c.dcf.items()):
                a.annotation = ann
            init.args.defaults = [d for _, d in c.dcf.values() if d is not None]
            c.methods["__init__"] = Fn(init, c.name)
            names = list(c.dcf)
        else:
            names = self.init_fields(c)
        missing = [f for f in inherited if f not in names]
        if missing:
            raise FlintError(s, f"{c.name}.__init__ does not set {missing[0]}, which {base.name} objects have")
        # Inherited attributes are the same ones (one type for every instance), and come first.
        c.fields = {**{f: inherited[f] for f in inherited}, **{f: TV() for f in names if f not in inherited}}
        for k in c.mro():
            for name in c.fields:
                if name in k.methods or name in k.consts:
                    raise FlintError(s, f"{name} is both an attribute and a class attribute or method")
            if k is not c and (set(c.methods) & set(k.consts) or set(c.consts) & set(k.methods)):
                name = min(set(c.methods) & set(k.consts) or set(c.consts) & set(k.methods))
                raise FlintError(s, f"{name} is both a class attribute and a method")
        if base:
            base.subs.append(c)
            self.obj_base[c.name] = OBJ_BASE[c.name] = base.name
        return c

    def add_method(self, c, b):
        a = b.args
        if b.decorator_list:
            raise FlintError(b, "decorated methods (@property, @staticmethod, ...) are not in Flint v0")
        if a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs or not a.args:
            raise FlintError(b, f"method {b.name} needs self and plain parameters in Flint v0")
        if b.name.startswith("__") and b.name not in ("__init__", "__repr__", "__str__", "__lt__") or \
                (b.name == "__eq__" and not c.dataclass):
            raise FlintError(b, f"method {b.name} is not in Flint v0")
        if b.name == "__eq__":
            raise FlintError(b, "a dataclass with its own __eq__ is not in Flint v0")
        if b.name in c.methods or b.name in c.consts:
            raise FlintError(b, f"{c.name}.{b.name} is defined twice")
        if b.name in ("__repr__", "__str__") and len(a.args) != 1 or b.name == "__lt__" and len(a.args) != 2:
            raise FlintError(b, f"{b.name} takes the wrong number of parameters")
        c.methods[b.name] = Fn(b, c.name)

    def add_const(self, c, name, value, node):
        if name.startswith("__") or name in c.consts or name in c.methods:
            raise FlintError(node, f"class attribute {name} is not in Flint v0")
        if not literal(value):
            raise FlintError(value, "a class attribute must be a literal in Flint v0",
                             "set it on self in __init__, or make it a module constant")
        c.consts[name] = value

    def init_fields(self, c):
        """The attributes a plain class's __init__ sets: every assignment to self.X at its top level, and
        the base class's attributes where it calls super().__init__(...) as a statement of its own. A class
        with no __init__ has its base's. Any other self.X store, or a use of self before all of them are set
        (a method call, a read of an attribute not set yet, an early return), would let code meet a missing
        attribute: CPython."""
        init = c.methods.get("__init__")
        if init is None:
            return list(c.base.fields) if c.base else []
        me = init.node.args.args[0].arg
        fields, at = [], []  # the fields, and for each top-level statement the fields it sets
        sup = None  # the statement that is super().__init__(...)
        for st in init.node.body:
            mine = []
            if is_super_init(st):
                if sup is not None:
                    raise FlintError(st, f"{c.name}.__init__ calls super().__init__() twice; that runs in CPython")
                sup = st
                mine += list(c.base.fields) if c.base else []
            for t in (st.targets if isinstance(st, ast.Assign) else [st.target] if isinstance(st, ast.AnnAssign) else []):
                for x in (t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]):
                    if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == me:
                        mine.append(x.attr)
            at.append(mine)
            fields += [f for f in mine if f not in fields]
        for x in ast.walk(init.node):
            if isinstance(x, ast.Attribute) and isinstance(x.ctx, (ast.Store, ast.Del)) and \
                    isinstance(x.value, ast.Name) and x.value.id == me and x.attr not in fields:
                raise FlintError(x, f"{c.name}.__init__ sets {x.attr} only on some paths")
        last = max((i for i, m in enumerate(at) if m), default=-1)
        done = set()
        for i, st in enumerate(init.node.body[:last + 1]):
            parents = {id(ch): p for p in ast.walk(st) for ch in ast.iter_child_nodes(p)}
            aug = {id(x.target) for x in ast.walk(st) if isinstance(x, ast.AugAssign)}  # += reads first
            for x in ast.walk(st):
                if isinstance(x, ast.Return):
                    raise FlintError(x, f"{c.name}.__init__ returns before it sets every attribute")
                if is_super(x) and not (st is sup and x is st.value.func.value):  # super() passes self
                    raise FlintError(x, f"{c.name}.__init__ uses {me} before it sets every attribute")
                if isinstance(x, ast.Name) and x.id == me:
                    p = parents.get(id(x))
                    ok = isinstance(p, ast.Attribute) and ((isinstance(p.ctx, ast.Store) and id(p) not in aug)
                                                           or p.attr in done or c.find(p.attr, "consts"))
                    if not ok:
                        raise FlintError(x, f"{c.name}.__init__ uses {me} before it sets every attribute")
            done.update(at[i])
        if sup is not None and c.base and set(fields) - set(c.base.fields) - done_before(at, init.node.body, sup):
            # The base's __init__ runs before this one sets the rest: it must not reach them through self.
            self.init_touches_only_fields(c.base, c.name)
        return fields

    def init_touches_only_fields(self, k, name):
        """Checks that class k's __init__ (and the ones it reaches through super()) only stores and reads
        its own attributes on self, so it cannot call a method that reads an attribute not set yet."""
        owner = k.find("__init__")
        if owner is None:
            return
        init = owner.methods["__init__"].node
        me = init.args.args[0].arg
        parents = {id(ch): p for p in ast.walk(init) for ch in ast.iter_child_nodes(p)}
        for x in ast.walk(init):
            if isinstance(x, ast.Name) and x.id == me:
                p = parents.get(id(x))
                if not (isinstance(p, ast.Attribute) and (p.attr in owner.fields or owner.find(p.attr, "consts"))):
                    raise FlintError(x, f"{name}.__init__ sets attributes after super().__init__(), whose {me} "
                                        "could reach them first; that runs in CPython")
            if is_super(x) and owner.base:
                self.init_touches_only_fields(owner.base, name)

    def settle_empty(self):
        """Items of containers that never receive one (`sum([])`, `for w in []`) have no type after inference.
        No value of that type ever exists, so they become ints (as the C++ already defaults), and inference
        runs again so that what is computed from them gets its own type (`sum([]) ** 0.5` is a float)."""
        changed = False
        seen = set()

        def visit(tv):
            nonlocal changed
            r = find(tv)
            if id(r) in seen or r.t is None:
                return
            seen.add(id(r))
            for a in r.t.a:
                if kind(a) is None and r.t.k in ("list", "set", "deque", "iter", "dict"):
                    unify(a, mk("int"), None)
                    changed = True
                visit(a)
        for tv in list(self.nt.values()):
            visit(tv)
        return changed

    def i_pass(self):
        self.cur = None
        for s in self.main_body:
            self.i_stmt(s)
        for c in self.classes.values():
            for v in c.consts.values():
                self.ex(v)
        for fn in self.all_fns():
            if fn.called:
                self.cur = fn
                defaults = fn.node.args.defaults
                for p, d in zip(fn.params[len(fn.params) - len(defaults):], defaults):
                    self.flow(fn.ptv[p], self.ex(d), d)
                for s in fn.node.body:
                    self.i_stmt(s)
        self.cur = None

    def snapshot(self):
        tvs = list(self.nt.values()) + [tv for tv, _ in self.globals.values()]
        for fn in self.all_fns():
            tvs += [fn.ret] + list(fn.ptv.values()) + [tv for tv, _ in fn.locals.values()]
        for c in self.classes.values():
            tvs += list(c.fields.values())
        tvs += list(self.dret.values())
        return [show(tv) for tv in tvs] + [(fn.called, fn.returns_value) for fn in self.all_fns()] + \
            [c.made for c in self.classes.values()]

    def flow(self, dst, src, node):
        """A value of type `src` is stored where `dst` lives (assignment, argument, return, list element...).

        Numbers are values, so `dst` widens to hold them without tying `src` to it: `y = xs[0]` then
        `y += 0.5` makes y a num and leaves xs a list of ints. Containers are shared, so they unify."""
        ks, kd = kind(src), kind(dst)
        if ks is None:
            if self.late:  # nothing else will tell us its type: the two must be one
                unify(dst, src, node)
            return
        if ks in NUMK or ks in ("str", "bytes"):
            if kd is None:
                find(dst).t = T(ks)
            elif kd in NUMK and ks in NUMK:
                if kd != ks and kd != "num":
                    find(dst).t = T("num")
            elif kd != ks:
                unify(dst, src, node)  # the type error
            return
        if ks.startswith("obj:") and (kd is None or kd.startswith("obj:")):
            # A handle is a value: storing a subclass instance where a base class is typed widens only
            # the destination, so the source keeps its own (narrower) class.
            j = ks if kd is None else obj_join(kd, ks)
            if j is not None:
                if j != kd:
                    find(dst).t = T(j)
                return
        if ks == "tuple" and kd in (None, "tuple"):
            parts = arg_list(src)
            if kd is None:
                find(dst).t = T("tuple", *[TV() for _ in parts])
            if len(arg_list(dst)) == len(parts):
                for d, s in zip(arg_list(dst), parts):
                    self.flow(d, s, node)
                return
        unify(dst, src, node)

    def want_int(self, tv, node):
        """Positions Python only accepts an int in (an index, a range bound): never widens the value."""
        k = kind(tv)
        if k is None:
            unify(tv, mk("int"), node)
        elif k not in ("int", "bool"):
            raise FlintError(node, f"an int is needed here, not a {show(tv)}")

    def infer_with_exports(self, tree, exports):
        orig = Fn.__init__

        def init(fn, node, cls=None):
            orig(fn, node, cls)
            if cls is None and node.name in exports:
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
            if a.id in self.classes:
                return mk(f"obj:{a.id}")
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
                self.flow(tv, self.ex(s.value), s)
            self.i_assign(s.target, tv)
        elif isinstance(s, ast.AugAssign):
            tt = self.ex(s.target)
            vt = self.ex(s.value)
            r = self.binop_type(s, s.op, tt, vt)
            if r is not None:
                self.flow(tt, r, s)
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
                self.flow(self.cur.ret, self.ex(s.value), s)
        elif isinstance(s, ast.Try):
            self.i_try(s)
        elif isinstance(s, ast.Raise):
            self.i_raise(s)
        elif isinstance(s, ast.Assert):
            self.ex(s.test)
            if s.msg is not None:
                self.ex(s.msg)
        elif isinstance(s, ast.Delete):
            for t in s.targets:
                if not isinstance(t, ast.Subscript):
                    raise FlintError(s, "del only removes a list item or dict key in Flint v0")
                c = self.ex(t.value)
                if isinstance(t.slice, ast.Slice):
                    raise FlintError(s, "del of a slice is not in Flint v0")
                if kind(c) in ("list", "deque"):
                    self.want_int(self.ex(t.slice), t)
                elif kind(c) == "dict":
                    self.flow(arg(c, 0), self.ex(t.slice), t)
                else:
                    self.ex(t.slice)
                    if kind(c) is None:
                        self.need(t, "the container being deleted from")
        elif isinstance(s, (ast.Pass, ast.Break, ast.Continue, ast.Global, ast.Import, ast.ImportFrom, ast.Nonlocal)):
            pass
        elif isinstance(s, ast.FunctionDef):
            raise FlintError(s, "nested functions are not in Flint v0", "define it at the top level")
        else:
            raise FlintError(s, f"{type(s).__name__} statements are not in Flint v0")

    def exc_types(self, h):
        """The builtin exception names an except clause names (BaseException for a bare except)."""
        if h.type is None:
            return ["BaseException"]
        names = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
        out = []
        for e in names:
            if not (isinstance(e, ast.Name) and EXC_ALIAS.get(e.id, e.id) in EXC_PARENT and
                    self.lookup(e.id, e) is None and e.id not in self.classes and e.id not in self.fns):
                raise FlintError(e, "except of this exception type is not in Flint v0", "catch a builtin exception")
            out.append(EXC_ALIAS.get(e.id, e.id))
        return out

    def i_try(self, s):
        if self.pymods or self.pyfrom:
            # a Python call inside could raise an exception native handlers do not see
            raise FlintError(s, "try in a program that calls Python libraries is not in Flint v0")
        if s.finalbody:
            # C++ has no finally: Flint runs it after catching everything, which a return, break or
            # continue would jump over
            for part in [s.body, s.orelse, s.finalbody] + [h.body for h in s.handlers]:
                for x in ast.walk(ast.Module(body=part, type_ignores=[])):
                    if isinstance(x, (ast.Return, ast.Break, ast.Continue)) and not self.inside_loop_or_def(part, x):
                        raise FlintError(x, "return, break or continue across a finally is not in Flint v0")
        for h in s.handlers[:-1]:
            if h.type is None:  # Python's compiler rejects this: CPython raises its SyntaxError
                raise FlintError(h, "default 'except:' must be last")
        for b in s.body:
            self.i_stmt(b)
        self.handling = getattr(self, "handling", 0)
        for h in s.handlers:
            self.exc_types(h)
            sc = {}
            if h.name:
                if h.name in assigned_names(h.body)[0]:
                    raise FlintError(h, f"assigning to {h.name} inside its except clause is not in Flint v0")
                self.handler_name_unique(h)
                sc[h.name] = (self.nt.setdefault(id(h), mk("exc")), f"x{self.scope_no(h)}_{h.name}")
            self.scopes.append(sc)
            self.handling += 1
            try:
                for b in h.body:
                    self.i_stmt(b)
            finally:
                self.handling -= 1
                self.scopes.pop()
        for b in s.orelse + s.finalbody:
            self.i_stmt(b)

    def inside_loop_or_def(self, part, x):
        """True if `x` (a return/break/continue) only leaves a loop or a def that is itself inside `part`."""
        for top in part:
            for n in ast.walk(top):
                if isinstance(n, (ast.FunctionDef, ast.Lambda)) and any(c is x for c in ast.walk(n)):
                    return True
                if isinstance(x, (ast.Break, ast.Continue)) and isinstance(n, (ast.For, ast.While)) and \
                        any(c is x for b in n.body for c in ast.walk(b)):
                    return True
        return False

    def handler_name_unique(self, h):
        """`except E as e` deletes e when the clause ends, and makes e local to the whole function: any
        other use of that name in the function would see that, so it runs in CPython."""
        body = self.cur.node.body if self.cur else self.main_body
        binders = [x for top in body for x in ast.walk(top) if isinstance(x, ast.ExceptHandler) and x.name == h.name]
        inside = {id(x) for b in binders for x in ast.walk(ast.Module(body=b.body, type_ignores=[]))}
        for b in binders:
            if b is not h and id(b) in {id(x) for x in ast.walk(ast.Module(body=h.body, type_ignores=[]))}:
                raise FlintError(b, f"nested except clauses both named {h.name} are not in Flint v0")
        for top in body:
            for x in ast.walk(top):
                if isinstance(x, ast.Name) and x.id == h.name and id(x) not in inside:
                    raise FlintError(x, f"{h.name} is also used outside its except clause; Python deletes it there")
        if h.name in self.globals or (self.cur and h.name in self.cur.globals):
            raise FlintError(h, f"{h.name} is also a global; Python deletes it after the except clause")

    def i_raise(self, s):
        if s.cause is not None:
            raise FlintError(s, "raise ... from ... is not in Flint v0")
        e = s.exc
        if e is None:
            if not getattr(self, "handling", 0):
                raise FlintError(s, "a bare raise outside an except clause is not in Flint v0")
            return
        if isinstance(e, ast.Name) and kind(self.ex(e) if self.lookup(e.id, e) else mk("?")) == "exc":
            return
        call = e if isinstance(e, ast.Call) else None
        f = call.func if call else e
        if not (isinstance(f, ast.Name) and f.id in EXC_PARENT and self.lookup(f.id, f) is None and
                f.id not in self.classes and f.id not in self.fns):
            raise FlintError(s, "raise of this exception is not in Flint v0", "raise a builtin exception such as ValueError")
        if call is not None:
            if call.keywords or len(call.args) > 1:
                raise FlintError(s, f"{f.id}() with more than one argument is not in Flint v0")
            for a in call.args:
                if kind(self.ex(a)) not in ("int", "float", "bool", "str", None):
                    raise FlintError(a, f"{f.id}() of a {show(self.ex(a))} is not in Flint v0")

    def is_main_guard(self, test):
        return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__")

    def i_assign(self, t, v):
        if isinstance(t, ast.Name):
            b = self.lookup(t.id, t)
            if b is None:
                raise FlintError(t, f"cannot assign to {t.id} here")
            self.bind[id(t)] = b[1]
            self.nt[id(t)] = b[0]
            self.flow(b[0], v, t)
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
        elif isinstance(t, ast.Attribute) and (kind(self.ex(t.value)) or "").startswith("obj:"):
            self.flow(self.i_attr(t, self.classes[kind(self.ex(t.value))[4:]]), v, t)
        elif isinstance(t, ast.Attribute) and kind(self.ex(t.value)) is None:
            self.need(t, f"the object whose .{t.attr} is set")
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
                        self.want_int(self.ex(p), p)
                unify(c, v, t)
                return
            if k in ("list", "deque"):
                self.want_int(self.ex(t.slice), t)
                self.flow(arg(c, 0), v, t)
            elif k == "dict":
                self.flow(arg(c, 0), self.ex(t.slice), t)
                self.flow(arg(c, 1), v, t)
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
                if text_literal(n, v):
                    self.uni_literal(n)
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
            if n.id in self.classes:
                raise FlintError(n, f"{n.id} is a class; Flint v0 only creates instances of it with {n.id}(...)")
            if n.id in self.fns or self.known.get(n.id) == "a function":
                raise FlintError(n, f"{n.id} is a function; Flint v0 only calls functions, it does not pass them around")
            if n.id in self.known:
                raise FlintError(n, f"reads global {n.id} ({self.known[n.id]}); only int, float, str and bool "
                                    "globals, and tuples of them, reach native code")
            raise FlintError(n, f"name {n.id} is not defined")
        if isinstance(n, ast.Attribute):
            if isinstance(n.value, ast.Name) and n.value.id in self.classes and self.lookup(n.value.id, n.value) is None:
                cls = self.classes[n.value.id].find(n.attr, "consts")
                if cls is None or not isinstance(n.ctx, ast.Load):
                    raise FlintError(n, f"{n.value.id}.{n.attr} is not in Flint v0")
                self.attrk[id(n)] = ("const", cls.name)
                return self.ex(cls.consts[n.attr])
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
            if c is None and (kind(self.ex(n.value)) or "").startswith("obj:"):
                return self.i_attr(n, self.classes[kind(self.ex(n.value))[4:]])
            if c is None and kind(self.ex(n.value)) is None:
                return self.need(n, f"the object whose .{n.attr} is used")
            raise FlintError(n, f"attribute .{n.attr} is not supported here")
        if isinstance(n, ast.BinOp):
            return self.binop_type(n, n.op, self.ex(n.left), self.ex(n.right))
        if isinstance(n, ast.UnaryOp):
            o = self.ex(n.operand)
            if isinstance(n.op, ast.Not):
                return mk("bool")
            if isinstance(n.op, ast.Invert):
                if kind(o) in ("float", "num"):
                    raise FlintError(n, f"~ of a {show(o)} is not in Flint v0")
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
            ks = {kind(t) for t in ts}
            if not (ks <= NUMK or len(ks) == 1):
                self.cond_only.add(id(n))
                return mk("bool")  # `s and n` of a str and an int: only usable as a condition, like `if s and n:`
            r = TV()  # `a or b` is one of its operands, whichever decides
            for t, v in zip(ts, n.values):
                self.flow(r, t, v)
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
                    if k in ("dict", "set", "list", "deque"):
                        self.flow(arg(ct, 0), prev, n)
                    elif k is None:
                        self.need(c, "the value `in` looks into")
                elif kind(ct) == kind(prev) and kind(ct) in ("dict", "set", "list", "deque"):
                    unify(prev, ct, n)  # [1, 2.0] == [1, 2]: compared as one element type, exactly
                prev = ct
            return mk("bool")
        if isinstance(n, ast.IfExp):
            self.ex(n.test)
            a, b = self.ex(n.body), self.ex(n.orelse)
            r = TV()
            self.flow(r, a, n.body)
            self.flow(r, b, n.orelse)
            return r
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
                        self.want_int(self.ex(p), p)
                if k in ("list", "str", "bytes"):
                    return c
                if k is None:
                    return self.need(n, "the value being sliced")
                raise FlintError(n, f"cannot slice a {show(c)}")
            if k in ("list", "deque"):
                self.want_int(self.ex(n.slice), n)
                return arg(c, 0)
            if k == "str":
                self.want_int(self.ex(n.slice), n)
                return mk("str")
            if k == "bytes":
                self.want_int(self.ex(n.slice), n)
                return mk("int")
            if k == "dict":
                self.flow(arg(c, 0), self.ex(n.slice), n)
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
                self.flow(el, self.ex(e), e)
            return mk("list", el)
        if isinstance(n, ast.Tuple):
            return mk("tuple", *[self.ex(e) for e in n.elts])
        if isinstance(n, ast.Set):
            el = TV()
            for e in n.elts:
                self.flow(el, self.ex(e), e)
            return mk("set", el)
        if isinstance(n, ast.Dict):
            k, v = TV(), TV()
            for a, b in zip(n.keys, n.values):
                if a is None:
                    raise FlintError(n, "** in dict literals is not in Flint v0")
                self.flow(k, self.ex(a), a)
                self.flow(v, self.ex(b), b)
            return mk("dict", k, v)
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return self.i_comp(n)
        if isinstance(n, ast.JoinedStr):
            for v in n.values:
                if isinstance(v, ast.Constant) and text_literal(v, v.value):
                    self.uni_literal(v)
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

    def i_attr(self, n, cls):
        """The type of obj.attr for an instance of cls: a field, or a class constant (read only), which a
        subclass may redefine: then it is the one of the object's class."""
        if n.attr in cls.fields:
            self.attrk[id(n)] = ("field", cls.name)
            return cls.fields[n.attr]
        if cls.find(n.attr, "consts") and isinstance(n.ctx, ast.Load):
            ks = self.impls(cls, n.attr, "consts")
            if len(ks) == 1:
                self.attrk[id(n)] = ("const", ks[0][0].name)
                return self.ex(ks[0][0].consts[n.attr])
            self.attrk[id(n)] = ("constd", cls.name)
            r = self.dret.setdefault(id(n), TV())
            for k, _ in ks:
                self.flow(r, self.ex(k.consts[n.attr]), n)
            return r
        if cls.find(n.attr):
            raise FlintError(n, f"method {cls.name}.{n.attr} used as a value is not in Flint v0", "call it")
        if not isinstance(n.ctx, ast.Load):
            raise FlintError(n, f"{cls.name}.__init__ does not set {n.attr}; Flint v0 attributes are the ones it sets")
        raise FlintError(n, f"'{cls.name}' object has no attribute '{n.attr}'")

    def impls(self, cls, name, where="methods"):
        """What obj.name can be for obj typed `cls`: for each class an instance of cls or of a subclass is
        made of, the class in its MRO that defines `name`. Each comes once, with the class its receivers are
        (cls, or the subclass that redefines it). With no instance made, cls's own."""
        out = {}
        for d in [d for d in cls.subtree() if d.made] or [cls]:
            k = d.find(name, where)
            if k is not None and k.name not in out:
                out[k.name] = (k, cls if k in cls.mro() else k)
        return list(out.values())

    def dunder(self, cls, name):
        """The method Python runs for print/str/repr/< on an instance of cls: the nearest definition in
        its MRO, or None (object's own, or a dataclass's generated __repr__)."""
        for k in cls.mro():
            if name in k.methods:
                return k.methods[name]
            if name == "__repr__" and k.dataclass:
                return None
        return None

    def i_new(self, n, cls, kw):
        """Cls(args): a new instance, with __init__ run on it."""
        t = mk(f"obj:{cls.name}")
        self.ck[id(n)] = ("new", cls.name)
        cls.made = True
        # Python calls these on its own (print, sorted, <): they are inferred once instances exist. The
        # other side of a < is any instance of the hierarchy.
        for name in ("__repr__", "__str__", "__lt__"):
            m = self.dunder(cls, name)
            if m is not None:
                m.called = True
                for i, p in enumerate(m.params):
                    self.flow(m.ptv[p], t if i == 0 else mk(f"obj:{cls.root().name}"), m.node)
        k = cls.find("__init__")
        if k is None:
            if n.args or kw:
                raise FlintError(n, f"{cls.name}() takes no arguments")
            return t
        init = k.methods["__init__"]
        self.i_user(n, init, kw, bound=t)
        if init.returns_value:
            raise FlintError(init.node, "__init__ should return None")
        return t

    def i_dispatch(self, n, cls, recv, name, kw):
        """obj.name(...) for obj typed cls: a call of each method it can reach (see impls), each with
        its receivers' class. The result holds what any of them returns."""
        rets = []
        for k, r in self.impls(cls, name):
            fn = k.methods[name]
            rets.append((fn, self.i_user(n, fn, kw, bound=recv if r is cls else mk(f"obj:{r.name}"))))
        if len(rets) == 1:
            return rets[0][1]
        vals = [(fn, t) for fn, t in rets if fn.returns_value]
        if not vals:
            return rets[0][1]
        if self.final:
            for fn, _ in rets:
                if not fn.returns_value and not always_raises(fn.node):
                    raise FlintError(n, f"{fn.name}() returns None where {vals[0][0].name}() returns a value; "
                                        "that runs in CPython")
        res = self.dret.setdefault(id(n), TV())
        for fn, t in vals:
            self.flow(res, t, n)
        return res

    def i_super(self, n, f, kw):
        """super().name(...) in a method: the base class's method, called on this method's own self."""
        fn = self.cur
        if fn is None or fn.cls is None or self.scopes:
            raise FlintError(n, "super() outside a method's own body is not in Flint v0")
        me = fn.params[0]
        if me in assigned_names(fn.node.body)[0]:
            raise FlintError(n, f"super() in a method that rebinds {me} is not in Flint v0")
        cls = self.classes[fn.cls]
        k = None
        for b in (cls.base.mro() if cls.base else []):
            if f.attr in b.methods:
                k = b
                break
            if f.attr == "__repr__" and b.dataclass:
                break
        if k is None or (f.attr.startswith("__") and f.attr not in ("__init__", "__repr__", "__str__", "__lt__")):
            if f.attr == "__init__" and not n.args and not kw and k is None:
                self.ck[id(n)] = ("super0",)  # object.__init__(): nothing to do
                return mk("none")
            raise FlintError(n, f"super().{f.attr}() reaches a method Flint does not compile (object's, or one a "
                                "dataclass generates); that runs in CPython")
        m = k.methods[f.attr]
        self.ck[id(n)] = ("super", k.name, f.attr)
        r = self.i_user(n, m, kw, bound=self.lookup(me, n)[0])
        if f.attr == "__init__" and m.returns_value:
            raise FlintError(m.node, "__init__ should return None")
        return r

    def isinstance_of(self, e):
        """The classes isinstance(x, e) names: native classes, "object", or builtin types no object is of."""
        out = []
        for x in (e.elts if isinstance(e, ast.Tuple) else [e]):
            if not isinstance(x, ast.Name) or self.lookup(x.id, x) is not None or x.id in self.fns:
                raise FlintError(x, "isinstance() with this class argument is not in Flint v0")
            if x.id in self.classes:
                out.append(self.classes[x.id])
            elif x.id == "object":
                out.append("object")
            elif x.id not in ("int", "float", "str", "bool", "list", "dict", "set", "tuple", "bytes"):
                raise FlintError(x, "isinstance() with this class argument is not in Flint v0")
        return out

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
        if ka in NUMK and kb in NUMK:
            if isinstance(op, ast.Div):
                return mk("float")
            if isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift)) and \
                    {ka, kb} & {"float", "num"}:
                raise FlintError(n, f"bit operation on a {ka if ka in ('float', 'num') else kb} is not in Flint v0")
            if isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor)) and ka == kb == "bool":
                return mk("bool")
            if isinstance(op, (ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift)):
                return mk("int")
            if "float" in (ka, kb):
                return mk("float")
            if "num" in (ka, kb):
                return mk("num")  # each value's own kind decides at run time
            if isinstance(op, ast.Pow) and (self.const_int(n.right) or 0) < 0:
                return mk("float")  # int ** negative int is a float
            return mk("int")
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
                    self.want_int(self.ex(a), a)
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
                self.flow(r, e, it)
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
            self.ck[id(n)] = ("user", f.id)
            return self.i_user(n, self.fns[f.id], kw)
        if isinstance(f, ast.Name) and f.id in self.classes and self.lookup(f.id, f) is None:
            return self.i_new(n, self.classes[f.id], kw)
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
        if isinstance(f, ast.Attribute) and is_super(f.value):
            return self.i_super(n, f, kw)
        if isinstance(f, ast.Name) and f.id == "super" and self.lookup(f.id, f) is None:
            raise FlintError(n, "super() other than super().method(...) in a method is not in Flint v0")
        if isinstance(f, ast.Attribute):
            recv = self.ex(f.value)
            k = kind(recv)
            if k == "py":
                return self.i_pycall(n, kw)
            if k is not None and k.startswith("obj:"):
                cls = self.classes[k[4:]]
                m = cls.find(f.attr)
                if m is None or f.attr.startswith("__"):
                    raise FlintError(n, f"{cls.name}.{f.attr}() is not in Flint v0" if m else
                                     f"'{cls.name}' object has no method '{f.attr}'")
                self.ck[id(n)] = ("meth", cls.name, f.attr)
                return self.i_dispatch(n, cls, recv, f.attr, kw)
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

    def i_user(self, n, fn, kw, bound=None):
        """A call of a top-level function, or of a method with `bound` the type of its object."""
        fn.called = True
        args = list(n.args)
        params = fn.params if bound is None else fn.params[1:]
        if bound is not None:
            self.flow(fn.ptv[fn.params[0]], bound, n)
        if len(args) > len(params):
            raise FlintError(n, f"{fn.name}() takes {len(params)} arguments")
        for a, p in zip(args, params):
            self.flow(fn.ptv[p], self.ex(a), a)
        for k, v in kw.items():
            if k not in params or k in [p for p, _ in zip(params, args)]:
                raise FlintError(n, f"{fn.name}() has no parameter {k}, or it is given twice")
            self.flow(fn.ptv[k], self.ex(v), v)
        given = len(args) + len(kw)
        if given < len(params) - len(fn.node.args.defaults):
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
                self.flow(fn.ptv[fn.params[0]], el, k)
        elif self.canonical(k) in ("len", "abs", "str", "int", "float", "str.lower"):
            if el is not None and kind(el) is None:
                self.need(k, "the items given to the key function")  # sorted([], key=len)
            if el is not None and self.canonical(k) == "len" and kind(el) in NUMK:
                raise FlintError(k, f"len() of a {show(el)} is a TypeError in Python")
        else:
            raise FlintError(k, "key= must be a lambda, a top-level def, or len/abs/str/int/float")

    def i_builtin(self, n, c, args, kw):
        A = lambda i: self.ex(args[i])  # noqa: E731
        nargs = len(args)
        if self.final and (c in NUMBER_BUILTINS or c.startswith("math.")):
            for a in args:
                if self.has_obj(self.ex(a)):
                    raise FlintError(n, f"{c}() of a {show(self.ex(a))} is not in Flint v0")
        if c == "isinstance":
            if nargs != 2 or kw:
                raise FlintError(n, "isinstance() takes exactly two arguments")
            t = A(0)
            if kind(t) is None:
                return self.need(n, "the value given to isinstance()")
            if not kind(t).startswith("obj:"):
                raise FlintError(n, f"isinstance() of a {show(t)} is not in Flint v0")
            self.isinstance_of(args[1])
            return mk("bool")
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
            elif kind(A(0)) is None:
                self.need(n, "the value given to len()")  # e.g. `for w in []: len(w)`
            elif kind(A(0)) in NUMK or kind(A(0)).startswith("obj:"):
                raise FlintError(n, f"len() of a {show(A(0))} is a TypeError in Python")
            return mk("int")
        if c == "range":
            for a in args:
                self.want_int(self.ex(a), a)
            return mk("list", mk("int"))
        if c in ("sorted", "list", "reversed", "set", "tuple", "sum", "min", "max", "any", "all", "iter",
                 "collections.deque", "collections.Counter", "enumerate", "zip"):
            if c in ("min", "max") and nargs >= 2:
                ts = [A(i) for i in range(nargs)]
                r = TV()  # one of the arguments, with its own type: min(1, 2.5) is the int 1
                if any(kind(t) is None for t in ts) and not self.final:
                    return None
                for t, a in zip(ts, args):
                    self.flow(r, t if kind(t) is not None else mk("int"), a)  # unknown at the end: an int (sum([]))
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
            if c == "sum" and el is not None and self.has_obj(el):
                raise FlintError(n, f"sum() of {show(el)} items is not in Flint v0")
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
                ek = "int" if kind(el) == "bool" else kind(el)
                if nargs > 1:
                    sk = "int" if kind(self.ex(args[1])) == "bool" else kind(self.ex(args[1]))
                    if sk is None or ek not in NUMK or sk not in NUMK:
                        unify(el, self.ex(args[1]), n)
                        return el
                    # A float start makes the sum a float; an int start and float items give a float unless
                    # there are no items (the native code reruns in CPython then); num anywhere is a num.
                    return mk("num" if "num" in (ek, sk) else "float" if "float" in (ek, sk) else "int")
                return mk(ek) if ek in NUMK else el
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
            self.want_int(A(0), n)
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
                self.flow(f.ptv[f.params[0]], el, fn)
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
            if kind(t) in ("file", "fileb"):
                return mk("str" if kind(t) == "file" else "bytes")
            if kind(t) not in (None, "iter"):
                raise FlintError(n, f"next() of a {show(t)} is not in Flint v0")
            return None if kind(t) is None else arg(t, 0)
        if c == "divmod":
            ks = (kind(A(0)), kind(A(1)))
            t = "float" if "float" in ks else "num" if "num" in ks else "int"
            return mk("tuple", mk(t), mk(t))
        if c in ("pow",):
            ts = [A(i) for i in range(nargs)]
            if any(kind(t) == "num" for t in ts):
                if nargs > 2:
                    raise FlintError(n, "pow() of three numbers that may be floats is not in Flint v0")
                return mk("float") if any(kind(t) == "float" for t in ts) else mk("num")
            if nargs == 2 and (self.const_int(args[1]) or 0) < 0:
                return mk("float")
            return mk("float") if any(kind(t) == "float" for t in ts) else mk("int")
        if c == "round":
            t0 = A(0)
            if nargs > 1:
                self.want_int(A(1), n)
                if kind(t0) is None and not self.final:
                    return None  # (still unknown at the end, it is an int: sum([]) is 0)
                return mk("int") if kind(t0) in ("int", "bool", None) else mk("num") if kind(t0) == "num" else mk("float")
            return mk("int")
        if c in ("exit", "quit", "sys.exit"):
            if nargs and kind(A(0)) not in ("int", "bool", "str", None):
                raise FlintError(n, f"{c}() of a {show(A(0))} is not in Flint v0")
            return mk("none")
        if c == "sys.setrecursionlimit":
            A(0)
            return mk("none")
        if c in ("heapq.heappush", "heapq.heappushpop", "heapq.heapreplace"):
            h, x = A(0), A(1)
            unify(h, mk("list", TV()), n)
            self.flow(arg(h, 0), x, n)
            return mk("none") if c == "heapq.heappush" else arg(h, 0)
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
            unify(A(0), mk("list", TV()), n)
            self.flow(arg(A(0), 0), A(1), n)
            return mk("none")
        if c.startswith("math."):
            fname = c[5:]
            ts = [A(i) for i in range(nargs)]
            if fname in ("isqrt", "gcd", "lcm", "comb", "factorial"):
                for t, a in zip(ts, args):
                    self.want_int(t, a)
                return mk("int")
            if fname in ("floor", "ceil"):
                return mk("int")
            if fname in MATH_FLOAT:
                return mk("float")
        raise FlintError(n, f"{c}() is not available in Flint v0")

    def uni_literal(self, n):
        if self.ext:
            # An extension writes through Python's own streams, but its files are UTF-8: so is this Python's?
            import locale
            if locale.getpreferredencoding(False).lower().replace("-", "").replace("_", "") != "utf8":
                raise FlintError(n, "non-ASCII text where Python's file encoding is not UTF-8 (it runs in CPython)")
        self.non_ascii = True

    def i_method(self, n, recv, k, m, args, kw):
        A = lambda i: self.ex(args[i])  # noqa: E731
        for a in args:  # every argument gets a type, even ones a method below ignores
            if not isinstance(a, ast.Lambda):
                self.ex(a)
        if k == "list":
            el = arg(recv, 0)
            if m == "append":
                self.flow(el, A(0), n)
                return mk("none")
            if m == "pop":
                if args:
                    self.want_int(A(0), n)
                return el
            if m == "extend":
                o = self.i_iter(args[0])
                if o is not None:
                    unify(el, o, n)
                return mk("none")
            if m == "insert":
                self.want_int(A(0), n)
                self.flow(el, A(1), n)
                return mk("none")
            if m == "sort":
                self.i_key(kw, el)
                return mk("none")
            if m in ("reverse", "clear"):
                return mk("none")
            if m == "copy":
                return recv
            if m in ("index", "count"):
                self.flow(el, A(0), n)
                return mk("int")
            if m == "remove":
                self.flow(el, A(0), n)
                return mk("none")
        if k == "str":
            for i in range(len(args)):
                A(i)
            # positions and widths, where Python takes only an int: (first, end) of those arguments
            ints = {"find": (1, 3), "rfind": (1, 3), "index": (1, 3), "rindex": (1, 3), "count": (1, 3),
                    "startswith": (1, 3), "endswith": (1, 3), "ljust": (0, 1), "rjust": (0, 1), "center": (0, 1),
                    "zfill": (0, 1), "expandtabs": (0, 1)}.get(m, (0, 0))
            for i in range(ints[0], min(ints[1], len(args))):
                self.want_int(A(i), n)
            if m in ("split", "splitlines", "rsplit"):
                return mk("list", mk("str"))
            if m == "encode":
                codec(n, args, kw)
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
                if el is not None and kind(el) is None:
                    unify(el, mk("str"), n)  # "".join([]): only strs can be joined
                if el is not None and kind(el) not in (None, "str"):
                    raise FlintError(n, "str.join needs strings", "convert first: ' '.join(map(str, xs))")
                return mk("str")
            if m == "format":
                for v in kw.values():
                    self.ex(v)
                return mk("str")
        if k == "bytes":
            for a in args if m != "decode" else ():  # decode takes str arguments: the encoding and errors
                if kind(self.ex(a)) == "str" or (kind(self.ex(a)) == "tuple" and
                                                  any(kind(x) == "str" for x in arg_list(self.ex(a)))):
                    raise FlintError(n, f"bytes.{m}() given a str", "use bytes, e.g. b' '")
            if m == "decode":
                codec(n, args, kw)
                return mk("str")
            if m == "join":
                el = self.i_iter(args[0])
                if el is not None and kind(el) is None:
                    unify(el, mk("bytes"), n)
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
                self.flow(kt, A(0), n)
                if len(args) < 2:
                    raise FlintError(n, "dict.get needs a default in Flint v0", "write d.get(k, 0)")
                r = TV()  # a value from the dict, or the default with its own type
                self.flow(r, vt, n)
                self.flow(r, A(1), n)
                return r
            if m == "setdefault":
                self.flow(kt, A(0), n)
                self.flow(vt, A(1), n)
                return vt
            if m == "pop":
                self.flow(kt, A(0), n)
                if len(args) > 1:
                    r = TV()
                    self.flow(r, vt, n)
                    self.flow(r, A(1), n)
                    return r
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
                self.flow(el, A(0), n)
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
                self.flow(el, A(0), n)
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
        if k == "num":
            return "Num"
        if k == "bool":
            return "bool"
        if k == "str":
            return "Str"
        if k == "bytes":
            return "Bytes"
        if k == "list":
            return f"List<{self.ct(t.a[0])}>"
        if k == "set":
            self.hashable(t.a[0])
            return f"Set<{self.ct(t.a[0])}>"
        if k == "deque":
            return f"Deque<{self.ct(t.a[0])}>"
        if k == "iter":
            return f"Iter<{self.ct(t.a[0])}>"
        if k == "dict":
            self.hashable(t.a[0])
            return f"Dict<{self.ct(t.a[0])}, {self.ct(t.a[1])}>"
        if k == "tuple":
            return "std::tuple<" + ", ".join(self.ct(x) for x in t.a) + ">"
        if k in ("file", "fileb"):
            return "File"
        if k == "none":
            return "void"
        if k == "py":
            return "Py"
        if k.startswith("obj:"):
            return f"O_{k[4:]}"
        if k == "exc":
            return "FlintRaise"
        return "i64"

    def has_obj(self, tv):
        """True if values of this type hold objects (class instances or caught exceptions), which only
        compare, hash and sort as Python does where Flint says so."""
        t = find(tv).t
        return t is not None and (t.k.startswith("obj:") or t.k == "exc" or any(self.has_obj(a) for a in t.a))

    def to_python(self, node, tv=None):
        """Check that a native value can be handed to Python code (a call or a store into a Python
        object). Python gets a copy of a native list, set, deque or dict, so a mutation on either side
        would not show on the other (random.shuffle(xs) would shuffle the copy): such code runs in CPython."""
        def mutable(tv):
            t = find(tv).t
            return t is not None and (t.k in ("list", "set", "deque", "dict") or any(mutable(a) for a in t.a))
        tv = self.t(node) if tv is None else tv
        if mutable(tv):
            raise FlintError(node, f"a {show(tv)} passed to Python code is a copy there, so a change on "
                                   "either side would be lost; this runs in CPython")

    def hashable(self, tv):
        """Objects as dict keys or set items: a dataclass is unhashable and a plain object hashes by its
        address, which sets iterate in; neither is native yet, so that code runs in CPython."""
        if self.has_obj(tv):
            raise FlintError(self.cur.node if self.cur else None,
                             f"objects in a dict key or a set ({show(tv)}) are not in Flint v0")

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
        for fn in self.all_fns():
            if fn.called:
                bad.update((fn.name, f"v_{p}") for p in fn.params)
                walk(fn.name, fn.node.body)
        return ok - bad - {None}

    def find_unbound(self):
        """Reads of a variable that some path reaches before any assignment to it (Python raises NameError
        or UnboundLocalError there). Only these variables get a 'bound' flag, checked at those reads.

        Sets self.ub_reads (ids of the Name nodes to check) and self.ub_vars ((scope, C++ name) pairs:
        scope None for globals, else the function's name)."""
        self.ub_reads, self.ub_vars = set(), set()
        fn_names = set(self.fns)

        def walk(stmts, local, scope, calls):
            def ex(e, da, shadow):
                if isinstance(e, ast.Name) and isinstance(e.ctx, ast.Load):
                    if e.id in shadow:
                        return
                    if e.id in local and e.id not in da:
                        self.ub_reads.add(id(e))
                        self.ub_vars.add((scope, self.bind.get(id(e))))
                    if calls is not None and e.id in fn_names:
                        calls.append(frozenset(da))  # a user function may run here
                    return
                if calls is not None and isinstance(e, ast.Call) and self.ck.get(id(e), ("",))[0] in ("meth", "new"):
                    calls.append(frozenset(da))  # a method (or __init__) may run here
                if isinstance(e, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                    sh = set(shadow)
                    for g in e.generators:
                        ex(g.iter, da, sh)
                        sh |= target_names(g.target)
                        for c in g.ifs:
                            ex(c, da, sh)
                    for part in ((e.key, e.value) if isinstance(e, ast.DictComp) else (e.elt,)):
                        ex(part, da, sh)
                    return
                if isinstance(e, ast.Lambda):
                    ex(e.body, da, shadow | {a.arg for a in e.args.args})
                    return
                for c in ast.iter_child_nodes(e):
                    ex(c, da, shadow)

            def store(t, da):  # an assignment target: subscripts read their parts, names become bound
                if isinstance(t, (ast.Tuple, ast.List)):
                    for x in t.elts:
                        store(x, da)
                elif isinstance(t, ast.Name):
                    da.add(t.id)
                else:
                    ex(t, da, set())

            def block(ss, da):
                for s in ss:
                    da = stmt(s, da)
                return da

            def stmt(s, da):
                da = set(da)
                if isinstance(s, ast.Assign):
                    ex(s.value, da, set())
                    for t in s.targets:
                        store(t, da)
                elif isinstance(s, ast.AugAssign):
                    ex(s.value, da, set())
                    if isinstance(s.target, ast.Name):
                        if s.target.id in local and s.target.id not in da:
                            self.ub_reads.add(id(s.target))
                            self.ub_vars.add((scope, self.bind.get(id(s.target))))
                    store(s.target, da)
                elif isinstance(s, ast.AnnAssign):
                    if s.value is not None:
                        ex(s.value, da, set())
                        store(s.target, da)
                elif isinstance(s, ast.If):
                    ex(s.test, da, set())
                    return block(s.body, da) & block(s.orelse, da)
                elif isinstance(s, ast.While):
                    ex(s.test, da, set())
                    block(s.body, da)
                    block(s.orelse, da)
                elif isinstance(s, ast.For):
                    ex(s.iter, da, set())
                    inner = set(da)
                    store(s.target, inner)
                    block(s.body, inner)
                    block(s.orelse, da)
                elif isinstance(s, ast.With):
                    for item in s.items:
                        ex(item.context_expr, da, set())
                        if item.optional_vars is not None:
                            store(item.optional_vars, da)
                    return block(s.body, da)
                elif isinstance(s, ast.Try):
                    # A handler can start after any part of the body ran, so it is checked as if none
                    # did; after the statement, what every way through it (body and else, or a
                    # handler) assigned, plus the finally.
                    outs = [block(s.orelse, block(s.body, da))]
                    for h in s.handlers:
                        if h.type is not None:
                            ex(h.type, da, set())
                        outs.append(block(h.body, set(da)))
                    block(s.finalbody, set(da))
                    return block(s.finalbody, set.intersection(*outs))
                elif not isinstance(s, (ast.FunctionDef, ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal)):
                    ex(s, da, set())
                return da
            block(stmts, set())

        calls = []
        walk(self.main_body, set(self.globals), None, calls)
        safe = frozenset.intersection(*calls) if calls else frozenset(self.globals)  # bound wherever a function may run
        for fn in self.all_fns():
            if not fn.called:
                continue
            local = {n for n in fn.locals if n not in fn.params}
            walk(fn.node.body, local, fn.name, None)
            # print(), sorted() and < run __repr__, __str__ and __lt__ with no call in sight: no global is safe there
            fsafe = frozenset() if fn.cls and fn.node.name.startswith("__") else safe
            for x in ast.walk(fn.node):  # globals the function reads
                if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load) and x.id not in fn.locals \
                        and x.id in self.globals and x.id not in fsafe and self.bind.get(id(x), "").startswith("gv_"):
                    self.ub_reads.add(id(x))
                    self.ub_vars.add((None, self.bind[id(x)]))
        self.ub_vars.discard((None, None))

    def ub_flag(self, cname):
        """The 'bound' flag of a variable that may be read before it is assigned, or None."""
        scope = None if cname.startswith("gv_") else (self.cur.name if self.cur else None)
        return f"ub_{cname}" if (scope, cname) in self.ub_vars else None

    def generate(self):
        OBJ_BASE.clear()
        OBJ_BASE.update(self.obj_base)
        self.counters = self.find_counters()
        self.find_unbound()
        out = ["// generated by flintc", ""]
        for local, mod in self.pymods.items():
            out.append(f'static Py& pm_{local}() {{ static Py* m = new Py(py_import("{mod}")); return *m; }}')
        for local, (mod, attr) in self.pyfrom.items():
            out.append(f'static Py& pf_{local}() {{ static Py* f = new Py(py_attr(py_import("{mod}"), "{attr}")); return *f; }}')
        called = [fn for fn in self.all_fns() if fn.called]
        pairs = ", ".join(f'{{"{k}", "{v}"}}' for k, v in list(EXC_PARENT.items()) + EXC_BASES if v)
        out.append(f"static const char* const exc_up[][2] = {{{pairs}}};  // (class, a base class)")
        out.append("static bool exc_is_k(const char* k, const char* cls) {")
        out.append("  if (!strcmp(k, cls)) return true;")
        out.append("  for (auto& u : exc_up) if (!strcmp(u[0], k) && exc_is_k(u[1], cls)) return true;")
        out.append("  return false; }")
        out.append("static bool exc_is(const FlintRaise& e, const char* cls) { return exc_is_k(e.kind, cls); }  // isinstance(e, cls)")
        self.g_class_decls(out)
        for name, (tv, cname) in self.globals.items():
            if kind(tv) == "none":
                continue
            out.append(f"static {self.ct(tv)} {cname};")
            if (None, cname) in self.ub_vars:
                out.append(f"static bool ub_{cname} = false;")
        out.append("")
        for fn in called:
            out.append(self.signature(fn) + ";")
        out.append("")
        self.g_class_defs(out)
        for fn in called:
            self.cur = fn
            out.append(self.signature(fn) + " {")
            for name, (tv, cname) in fn.locals.items():
                if name not in fn.params and kind(tv) != "none":
                    out.append(f"  {self.ct(tv)} {cname}{{}};")
                    if (fn.name, cname) in self.ub_vars:
                        out.append(f"  bool ub_{cname} = false;")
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
        out.append(f"  g_py_minor = {PY_MINOR};")
        if self.non_ascii:  # the program has non-ASCII literals (an extension checked its Python's encoding)
            out.append("  g_uni = true;" if self.ext else "  uni_enter();")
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
                                f"(text with a lone surrogate, mixed types, or an int past 64 bits)\");")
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
                # A fallback reruns the call in CPython, which prints everything again; a real error keeps
                # what was printed before it, as in Python.
                out.append("  } catch (FlintRaise& e) {")
                out.append('    if (std::string(e.kind) == "FlintFallback") { g_out.clear(); return fallback(e.msg.c_str()); }')
                out.append("    flush_out(); py_raise(e); return nullptr;")
                out.append("  } catch (PyFail&) { flush_keeping_error(); return nullptr; }")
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
            out.append('int main(int argc, char** argv) { set_argv(argc, argv); py_init(); flint_main_caught(); flush_out(); '
                       'if (Py_IsInitialized()) PyRun_SimpleString("import sys; sys.stdout.flush()"); _exit(0); }')
        else:
            out.append("int main(int argc, char** argv) { set_argv(argc, argv); return flint_start(); }")
        return "\n".join(out) + "\n"

    def signature(self, fn):
        ret = self.ct(fn.ret) if fn.returns_value else "void"
        ps = ", ".join(f"{self.ct(fn.ptv[p])} v_{p}" for p in fn.params)
        return f"static {ret} {fn.cname}({ps})"

    # ----- codegen: classes

    def clsid(self, c):
        """A class's id within its hierarchy: depth first, so a class and its subclasses are a range."""
        return c.root().subtree().index(c)

    def fld(self, code, cname, f):
        """obj.f for obj typed class cname: a field of the struct that holds it."""
        o = self.classes[cname].owner(f)
        return f"({code})->a_{f}" if o.base is None else f"obj_as<C_{o.name}>({code})->a_{f}"

    def g_class_decls(self, out):
        """Each class is a struct of its fields behind an Obj handle; its operators are declared here
        and defined (g_class_defs) once the methods they call are declared. The classes of one hierarchy
        share the root's handle (and operators); a subclass's struct extends its base's."""
        # Internal linkage throughout: extension modules loaded into one process must not share these.
        for c in self.classes.values():
            r = c.root()
            out.append(f"namespace {{ struct C_{c.name}; }} using O_{c.name} = Obj<C_{r.name}>;")
        for c in self.classes.values():
            own = " ".join(f"{self.ct(tv)} a_{f}{{}};" for f, tv in c.fields.items() if c.owner(f) is c)
            if c.base is not None:
                head = f"C_{c.base.name}"
            elif c.hier():
                head = f"ObjHead {{ int cid_ = 0; virtual ~C_{c.name}() = default;"
                out.append(f"namespace {{ struct C_{c.name} : {head} {own} }}; }}")
                continue
            else:
                head = "ObjHead"
            out.append(f"namespace {{ struct C_{c.name} : {head} {{ {own} }}; }}")
        for c in self.classes.values():
            if c.base is not None:
                continue
            o = f"const O_{c.name}&"
            out.append(" ".join(f"static bool operator{op}({o}, {o});" for op in ("==", "!=", "<", ">", "<=", ">=")) +
                       f" static void put(std::string&, {o}); static void putr(std::string&, {o});")

    def dc_eq_terms(self, x, a, b):
        """The field comparisons of dataclass x's generated __eq__, on handles a and b."""
        return "".join(f" && dc_eq<{self.ct(x.fields[f])}>({self.fld(a, x.name, f)}, {self.fld(b, x.name, f)})"
                       for f in x.dcf)

    def dc_repr(self, d, x, v):
        """The repr dataclass x generates, for an instance of class d (its name is the object's class's)."""
        parts = ' o += ", "; '.join(f'o += "{f}="; putr(o, ({self.ct(x.fields[f])}){self.fld(v, x.name, f)});'
                                    for f in x.dcf)
        return f'{{ ReprGuard g({v}.b); if (g.busy) {{ o += "..."; return; }} o += "{d.name}("; {parts} o += ")"; }}'

    def g_class_defs(self, out):
        for c in self.classes.values():
            for m in (c.methods.get("__repr__"), c.methods.get("__str__")):
                if m is not None and m.called and kind(m.ret) != "str":
                    raise FlintError(m.node, f"{m.name} must return a str")
        for c in self.classes.values():
            if c.base is not None:
                continue
            if c.hier():
                self.g_hier_defs(c, out)
                continue
            o, n = f"const O_{c.name}&", c.name
            if c.dataclass:  # Python 3.13: identity, then each field's ==; before, a tuple of the fields (see dc_eq)
                out.append(f"static bool operator==({o} a, {o} b) {{ return same(a, b) || (true{self.dc_eq_terms(c, 'a', 'b')}); }}")
            else:
                out.append(f"static bool operator==({o} a, {o} b) {{ return same(a, b); }}")
            out.append(f"static bool operator!=({o} a, {o} b) {{ return !(a == b); }}")
            lt = c.methods.get("__lt__")
            if lt is not None and lt.called:
                out.append(f"static bool operator<({o} a, {o} b) {{ return truthy({lt.cname}(a, b)); }}")
                out.append(f"static bool operator>({o} a, {o} b) {{ return truthy({lt.cname}(b, a)); }}")  # reflected
            for op in (("<=", ">=") if lt is not None and lt.called else ("<", ">", "<=", ">=")):
                out.append(f'static bool operator{op}({o}, {o}) {{ no_order("{op}", "{n}"); }}')
            r, st = c.methods.get("__repr__"), c.methods.get("__str__")
            if r is not None and r.called:
                out.append(f"static void putr(std::string& o, {o} x) {{ put(o, {r.cname}(x)); }}")
            elif c.dataclass:
                out.append(f"static void putr(std::string& o, {o} x) {self.dc_repr(c, c, 'x')}")
            else:  # the default repr shows an address: only CPython prints that
                out.append(f'static void putr(std::string&, {o}) {{ beyond_native("printing an object with no __repr__"); }}')
            if st is not None and st.called:
                out.append(f"static void put(std::string& o, {o} x) {{ put(o, {st.cname}(x)); }}")
            else:
                out.append(f"static void put(std::string& o, {o} x) {{ putr(o, x); }}")
        out.append("")

    def g_hier_defs(self, r, out):
        """The operators of a hierarchy: each does what the object's own class does, by its class id.
        Only classes with instances get a case; a comparison Python has no method for raises its TypeError."""
        o, n = f"const O_{r.name}&", r.name
        allc = r.subtree()
        made = [d for d in allc if d.made]
        names = ", ".join(f'"{d.name}"' for d in allc)
        out.append(f"static const char* const cn_{n}[] = {{{names}}};")

        def switch(on, cases, tail):
            body = " ".join(f"case {self.clsid(d)}: {code}" for d, code in cases)
            return f"switch ({on}->cid_) {{ {body} default: break; }} {tail}"
        eqs = []
        for d in made:
            x = next((k for k in d.mro() if k.dataclass), None)
            if x is not None:
                eqs.append((d, f"return true{self.dc_eq_terms(x, 'a', 'b')};"))
        out.append(f"static bool operator==({o} a, {o} b) {{ if (same(a, b)) return true; if (a->cid_ != b->cid_) return false; "
                   + switch("a", eqs, "return false;") + " }")
        out.append(f"static bool operator!=({o} a, {o} b) {{ return !(a == b); }}")
        lts = [(d, self.dunder(d, "__lt__")) for d in made]
        lts = [(d, m) for d, m in lts if m is not None]
        out.append(f"static bool operator<({o} a, {o} b) {{ "
                   + switch("a", [(d, f"return truthy({m.cname}(a, b));") for d, m in lts],
                            f'no_order("<", cn_{n}[a->cid_], cn_{n}[b->cid_]);') + " }")
        out.append(f"static bool operator>({o} a, {o} b) {{ "  # a > b is b.__lt__(a)
                   + switch("b", [(d, f"return truthy({m.cname}(b, a));") for d, m in lts],
                            f'no_order(">", cn_{n}[a->cid_], cn_{n}[b->cid_]);') + " }")
        for op in ("<=", ">="):
            out.append(f'static bool operator{op}({o} a, {o} b) {{ no_order("{op}", cn_{n}[a->cid_], cn_{n}[b->cid_]); }}')
        reprs, strs = [], []
        for d in made:
            m = self.dunder(d, "__repr__")
            if m is not None:
                reprs.append((d, f"put(o, {m.cname}(x)); return;"))
            else:
                x = next((k for k in d.mro() if k.dataclass or "__repr__" in k.methods), None)
                if x is not None and x.dataclass:
                    reprs.append((d, self.dc_repr(d, x, "x") + " return;"))
            m = self.dunder(d, "__str__")
            if m is not None:
                strs.append((d, f"put(o, {m.cname}(x)); return;"))
        out.append(f"static void putr(std::string& o, {o} x) {{ "
                   + switch("x", reprs, 'beyond_native("printing an object with no __repr__");') + " }")
        out.append(f"static void put(std::string& o, {o} x) {{ " + switch("x", strs, "putr(o, x);") + " }")

    def sortable(self, node, tv, seen=()):
        """Sorting items that hold objects gives Python's result whatever the algorithm only if each
        class's __lt__ is a strict weak order that cannot fail or have effects: a comparison of fields
        that are not floats (a NaN breaks the order). Otherwise only timsort's own steps give Python's
        list, so the sort runs in CPython."""
        t = find(tv).t
        if t is None:
            return
        if t.k == "exc":
            raise FlintError(node, "sorting exceptions is a TypeError in Python")
        if t.k.startswith("obj:"):
            c = self.classes[t.k[4:]]
            lts = {id(m): m for m in (self.dunder(d, "__lt__") for d in c.subtree() if d.made) if m is not None}
            if len(lts) > 1:  # two orders at once need not be one strict weak order
                raise FlintError(node, f"sorting {c.name} objects whose classes define different __lt__ runs in CPython")
            lt = next(iter(lts.values()), None)
            if lt is None or not lt.called or c.name in seen:
                return  # no __lt__: a comparison raises, and the sort reruns in CPython (see l_sort)
            body = [b for b in lt.node.body if not (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant))]
            me = set(lt.params)
            ok = len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None
            for x in ast.walk(body[0]) if ok else ():
                if isinstance(x, ast.Compare):
                    for e in [x.left] + x.comparators:
                        if any(kind(a) in ("float", "num") for a in self.leaf_types(self.t(e))):
                            ok = False
                        self.sortable(node, self.t(e), seen + (c.name,))
                elif isinstance(x, ast.Name):
                    ok = ok and x.id in me
                elif isinstance(x, ast.Attribute):
                    ok = ok and self.attrk.get(id(x), ("",))[0] == "field"
                elif isinstance(x, (ast.BinOp, ast.UnaryOp)):
                    ok = ok and isinstance(x.op, (ast.Add, ast.Sub, ast.Mult, ast.USub, ast.Not))
                elif not isinstance(x, (ast.Return, ast.BoolOp, ast.Tuple, ast.Constant, ast.expr_context,
                                        ast.cmpop, ast.boolop, ast.operator, ast.unaryop)):
                    ok = False
            if not ok:
                raise FlintError(node, f"sorting {c.name} objects by a __lt__ that is not a plain comparison of "
                                       "int or str fields runs in CPython")
            return
        for a in t.a:
            self.sortable(node, a, seen)

    def leaf_types(self, tv):
        t = find(tv).t
        if t is None or not t.a:
            return [tv]
        return [x for a in t.a for x in self.leaf_types(a)]

    def printable(self, node, tv, rep=False):
        """str() or repr() of a value holding objects: an object Python would print as
        <__main__.X object at 0x...> keeps that code in CPython."""
        t = find(tv).t
        if t is None:
            return
        if t.k.startswith("obj:"):
            for c in [d for d in self.classes[t.k[4:]].subtree() if d.made] or [self.classes[t.k[4:]]]:
                if not (any(k.dataclass or "__repr__" in k.methods for k in c.mro()) or
                        (not rep and self.dunder(c, "__str__"))):
                    raise FlintError(node, f"printing a {c.name} with no __repr__ shows its address; that runs in CPython")
            return
        for a in t.a:
            self.printable(node, a, True)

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
            if closers:  # the file closes however the block ends, as Python's with does
                out.append(f"{ind}  try {{")
                self.g_block(s.body, out, d + 2)
                out.append(f"{ind}  }} catch (...) {{ {' '.join(f'{c}.close();' for c in closers)} throw; }}")
            else:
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
        elif isinstance(s, ast.Try):
            self.g_try(s, out, d)
        elif isinstance(s, ast.Raise):
            e = s.exc
            if e is None:
                out.append(f"{ind}throw;")  # inside a catch block: the exception being handled
            elif isinstance(e, ast.Name) and id(e) in self.nt and kind(self.t(e)) == "exc":
                out.append(f"{ind}throw FlintRaise({self.g(e)});")
            else:
                f = e.func if isinstance(e, ast.Call) else e
                if isinstance(e, ast.Call) and e.args:
                    self.printable(e.args[0], self.t(e.args[0]))
                    out.append(f'{ind}raise_("{f.id}", {self.g(e.args[0])});')
                else:
                    out.append(f'{ind}throw FlintRaise{{"{f.id}", "", ""}};')
        elif isinstance(s, ast.Assert):
            msg = ""
            if s.msg is not None:  # evaluated only when the assertion fails
                self.printable(s.msg, self.t(s.msg))
                msg = f"([&]() {{ Str _m = to_str({self.g(s.msg)}); return std::string(_m.p, (size_t)_m.n); }}())"
            out.append(f'{ind}if (!({self.truth(s.test)})) die("AssertionError", {msg or "std::string()"});')
        elif isinstance(s, ast.Delete):
            for t in s.targets:
                c = self.g(t.value)
                k = kind(self.t(t.value))
                out.append(f"{ind}{c}.{'erase' if k == 'dict' else 'del'}({self.g(t.slice)});")
        elif isinstance(s, (ast.Global, ast.Import, ast.ImportFrom, ast.Nonlocal)):
            pass
        else:
            raise FlintError(s, f"{type(s).__name__} is not in Flint v0")

    def g_try(self, s, out, d):
        """try/except/else/finally as C++ try/catch. A handler checks the exception's type against the
        builtin hierarchy and rethrows what it does not name; else runs when the body completed; finally
        runs after catching everything, then rethrows what it caught (Flint keeps return, break and
        continue out of a try that has a finally, see i_try)."""
        ind = "  " * d
        if s.finalbody:
            pend = self.fresh("_pend")
            out.append(f"{ind}{{ std::optional<FlintRaise> {pend};")
            out.append(f"{ind}try {{")
            self.g_try_except(s, out, d + 1)
            out.append(f"{ind}}} catch (FlintRaise& _x) {{ {pend} = _x; }}")
            self.g_block(s.finalbody, out, d)
            out.append(f"{ind}if ({pend}) throw *{pend}; }}")
        else:
            self.g_try_except(s, out, d)

    def g_try_except(self, s, out, d):
        ind = "  " * d
        if not s.handlers:
            self.g_block(s.body, out, d)
            return
        ok = self.fresh("_ok") if s.orelse else None
        if ok:
            out.append(f"{ind}bool {ok} = false;")
        out.append(f"{ind}try {{")
        self.g_block(s.body, out, d + 1)
        if ok:
            out.append(f"{ind}  {ok} = true;")
        e = self.fresh("_e")
        out.append(f"{ind}}} catch (FlintRaise& {e}) {{")
        for i, h in enumerate(s.handlers):
            cond = " || ".join(f'exc_is({e}, "{t}")' for t in self.exc_types(h))
            out.append(f"{ind}  {'if' if i == 0 else '} else if'} ({cond}) {{")
            if h.name:
                out.append(f"{ind}    FlintRaise x{self.scope_no(h)}_{h.name} = {e};")
            self.g_block(h.body, out, d + 2)
        out.append(f"{ind}  }} else throw;")
        out.append(f"{ind}}}")
        if ok:
            out.append(f"{ind}if ({ok}) {{")
            self.g_block(s.orelse, out, d + 1)
            out.append(f"{ind}}}")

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
            if self.ub_flag(self.bind[id(t)]):
                out.append(f"{ind}{self.ub_flag(self.bind[id(t)])} = true;")
        elif isinstance(t, ast.Attribute) and id(t) in self.attrk:
            out.append(f"{ind}{self.fld(self.g(t.value), self.attrk[id(t)][1], t.attr)} = {code};")  # C++17: the value is computed first
        elif isinstance(t, ast.Attribute):
            self.to_python(t, tv)
            out.append(f'{ind}py_setattr({self.g(t.value)}, "{t.attr}", {code});')
        elif isinstance(t, ast.Subscript) and kind(self.t(t.value)) == "py":
            self.to_python(t, tv)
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
                out.append(f'{ind}if (len({tmp}) != {len(t.elts)}) unpack_error({len(t.elts)}, len({tmp}));')
                for i, e in enumerate(t.elts):
                    self.g_assign(e, f"{tmp}[{i}]", arg(tv, 0), out, d)

    def g_augassign(self, s, out, d):
        ind = "  " * d
        tk = kind(self.t(s.target))
        v = self.g(s.value)
        post = ""
        if isinstance(s.target, ast.Name):
            lhs, pre = self.bind[id(s.target)], ""
            if id(s.target) in self.ub_reads:
                out.append(f'{ind}if (!ub_{lhs}) unbound("{s.target.id}", {"false" if lhs.startswith("gv_") else "true"});')
        elif isinstance(s.target, ast.Attribute):
            if self.attrk.get(id(s.target), ("",))[0] != "field":
                raise FlintError(s, f"+= on .{s.target.attr} is not in Flint v0")
            # Python: the object, then its attribute's value, then the right side, then the store. The
            # handle keeps the object alive even if the right side drops every other reference to it.
            h, ref = self.fresh("_h"), self.fresh("_r")
            pre = f"auto {h} = {self.g(s.target.value)}; auto& {ref} = {self.fld(h, self.attrk[id(s.target)][1], s.target.attr)}; auto _o = {ref}; "
            lhs, post = "_o", f" {ref} = _o;"
        else:
            ref = self.fresh("_r")
            how = ".aug({})" if kind(self.t(s.target.value)) == "dict" else "[{}]"  # d[k] += v reads d[k] first
            pre = f"auto& {ref} = {self.g(s.target.value)}{how.format(self.g(s.target.slice))}; "
            lhs = ref
        op = s.op
        simple = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^",
                  ast.LShift: "<<", ast.RShift: ">>"}
        if kind(self.t(s.value)) == "num" and tk == "float":
            v = f"(double)({v})"
        if tk == "num":
            fn = {ast.Add: "n_add", ast.Sub: "n_sub", ast.Mult: "n_mul", ast.Div: "n_div",
                  ast.FloorDiv: "n_fdiv", ast.Mod: "n_mod", ast.Pow: "n_pow"}.get(type(op))
            if fn is None:
                raise FlintError(s, "this augmented assignment on a number that may be a float is not in Flint v0")
            if kind(self.t(s.value)) == "float" and type(op) in simple:  # num op float is float op float
                body = f"{lhs} = Num((double)({lhs}) {simple[type(op)]} ({v}));"
            else:
                body = f"{lhs} = Num({fn}(Num({lhs}), Num({v})));"
        elif tk == "str" and isinstance(op, ast.Add):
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
        out.append(f"{ind}{{ {pre}{body}{post} }}" if pre else f"{ind}{body}")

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
        elif k == "str":  # one character (a UTF-8 sequence) at a time
            w = self.fresh("_w")
            out.append(f"{ind}for (i64 {i} = 0, {w} = 0; {i} < {tmp}.n; {i} += {w}) {{")
            out.append(f"{ind}  {w} = __builtin_expect(g_uni, 0) ? u8w({tmp}.p[{i}]) : 1;")
            body(out, d + 1, f"Str({tmp}.p + {i}, {w})", mk("str"))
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
            etv = elts[0] if elts else mk("int")
            if any(self.ct(e) != el for e in elts) and all(kind(e) in NUMK for e in elts):
                el, etv = "Num", mk("num")  # (1, 2.5): each item keeps its own type
            elif any(self.ct(e) != el for e in elts):
                raise FlintError(it, "looping over a tuple of mixed types is not in Flint v0")
            lst = self.fresh("_l")
            out.append(f"{ind}List<{el}> {lst}{{{', '.join(f'std::get<{j}>({tmp})' for j in range(len(elts)))}}};")
            out.append(f"{ind}for (i64 {i} = 0; {i} < len({lst}); {i}++) {{")
            body(out, d + 1, f"({el}){lst}[{i}]", etv)
        elif k == "iter":
            out.append(f"{ind}while ({tmp}.more()) {{")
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
        if how and how[0] in ("enumerate", "zip") and id(it) in self.nt:
            return arg(self.t(it), 0)
        if how and how[0] == "enumerate":  # list(enumerate(xs)): the call itself was only looped over
            return mk("tuple", mk("int"), self.elem_tv(it.args[0]))
        if how and how[0] == "zip":
            return mk("tuple", *[self.elem_tv(a) for a in it.args])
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

    def g_aslist(self, it, want=None):
        """C++ expression for `it` materialised as a List (of C++ type `want` items, when given: a new list
        whose inferred item type is wider than what `it` yields, e.g. list(range(3)) that later gets 0.5)."""
        how = self.itk.get(id(it))
        k = kind(self.t(it)) if id(it) in self.nt else None
        if how and how[0] == "value" and k == "list":
            return self.g(it)
        if how and how[0] == "range" and len(it.args) <= 3:
            a = [self.g(x) for x in it.args]
            if len(a) == 1:
                a = ["(i64)0"] + a
            return f"l_range<{want or 'i64'}>({', '.join(a)})"
        el = self.elem_tv(it)
        ct = want or self.ct(el)
        lines = []

        def body(o, dd, code, tv):
            o.append(f"_r.append({code});")
        self.g_loop(it, body, lines, 0)
        return f"([&]() {{ List<{ct}> _r; {' '.join(lines)} return _r; }}())"

    # ----- codegen: expressions

    def truth(self, n):
        if isinstance(n, ast.BoolOp):  # `a or b` is true exactly when one of them is, whatever it evaluates to
            j = " && " if isinstance(n.op, ast.And) else " || "
            return "(" + j.join(self.truth(v) for v in n.values) + ")"
        if kind(self.t(n)) == "bool":
            return self.g(n)
        return f"truthy({self.g(n)})"

    def g(self, n):
        if id(n) in self.held:
            return self.held[id(n)]
        tv = self.t(n)
        if isinstance(n, ast.Constant):
            v = n.value
            if isinstance(v, bool):
                return "true" if v else "false"
            if isinstance(v, int):
                if kind(tv) == "num":
                    return f"Num((i64){v})" if v != -2**63 else "Num(INT64_MIN)"
                if kind(tv) == "float":
                    return f"{float(v)!r}"
                if v == -2**63:
                    return "INT64_MIN"
                return f"(i64){v}"
            if isinstance(v, float):
                r = repr(v)
                r = {"inf": "INFINITY", "-inf": "(-INFINITY)", "nan": "NAN"}.get(r, r)
                return f"Num({r})" if kind(tv) == "num" else r
            if isinstance(v, bytes):
                return "Bytes" + cstr(v)[3:]
            if isinstance(v, str):
                return cstr(v)
            raise FlintError(n, "None is only allowed as a statement-less return in Flint v0")
        if isinstance(n, ast.Name):
            if n.id == "__name__":
                return cstr("__main__")
            if id(n) in self.bind:
                if id(n) in self.ub_reads and self.ub_flag(self.bind[id(n)]):
                    c = self.bind[id(n)]
                    return f'(ub_{c} || unbound("{n.id}", {"false" if c.startswith("gv_") else "true"}), {c})'
                return self.bind[id(n)]
            return self.g_const_name(self.canonical(n), n)
        if isinstance(n, ast.Attribute) and id(n) in self.attrk:
            how, cname = self.attrk[id(n)]
            if how == "field":
                return self.fld(self.g(n.value), cname, n.attr)
            if how == "constd":  # the constant of the object's class
                cls = self.classes[cname]
                v = self.fresh("_o")
                rt = self.ct(self.dret[id(n)])
                cases = " ".join(f"case {self.clsid(d)}: return ({rt})({self.g(d.find(n.attr, 'consts').consts[n.attr])});"
                                 for d in cls.subtree() if d.made)
                return f"([&]() -> {rt} {{ auto {v} = {self.g(n.value)}; switch ({v}->cid_) {{ {cases} default: abort(); }} }}())"
            const = self.g(self.classes[cname].consts[n.attr])
            if isinstance(n.value, ast.Name):
                return const
            return f"((void)({self.g(n.value)}), {const})"  # obj().K still evaluates obj()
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
            if kind(self.t(n.operand)) == "num" and isinstance(n.op, (ast.USub, ast.UAdd)):
                return f"{'n_neg' if isinstance(n.op, ast.USub) else 'n_pos'}(Num({o}))"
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
            if id(n) in self.cond_only:
                raise FlintError(n, "this and/or mixes kinds of value; Flint v0 compiles it only as a condition")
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
            if len(n.ops) == 1:
                return self.g_cmp(n.ops[0], n.left, n.comparators[0])
            # a < b < c: each operand once, left to right, stopping at the first false comparison.
            # Operands other than names, constants and their attributes go in a temporary when first evaluated.
            def pure(x):
                return isinstance(x, (ast.Name, ast.Constant)) or (isinstance(x, ast.Attribute) and pure(x.value))
            code = []
            left = n.left
            for i, (op, right) in enumerate(zip(n.ops, n.comparators)):
                for x in ([left] if i == 0 else []) + ([right] if i + 1 < len(n.ops) else []):
                    if not pure(x):
                        v = self.fresh("_c")
                        code.append(f"auto {v} = {self.g(x)};")
                        self.held[id(x)] = v
                code.append(f"if (!({self.g_cmp(op, left, right)})) return false;")
                left = right
            for x in [n.left] + n.comparators:
                self.held.pop(id(x), None)
            return "([&]() -> bool { " + " ".join(code) + " return true; }())"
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
                    return f"Bytes(a_slice({c}, {p[0]}, {p[1]}, {st}))"
                return f"{'s_slice' if k == 'str' else 'l_slice'}({c}, {p[0]}, {p[1]}, {st})"
            if k == "tuple":
                i = self.const_int(n.slice)
                if i < 0:
                    i += len(arg_list(self.t(n.value)))
                return f"std::get<{i}>({c})"
            if k == "str":
                return f"s_at({c}, {self.g(n.slice)})"
            if k == "bytes":
                return f"a_ord_at({c}, {self.g(n.slice)})"
            if k in ("list", "deque", "dict"):
                at = f"{c}.at({self.g(n.slice)})" if k == "dict" else f"{c}[{self.g(n.slice)}]"  # a read: see Dict::at
                return f"(({self.ct(tv)}){at})" if kind(tv) == "bool" else at
        if isinstance(n, ast.List):
            return f"{self.ct(tv)}{{{', '.join(self.g(e) for e in n.elts)}}}"
        if isinstance(n, ast.Set):
            if len(n.elts) > 2 and all(is_const(e) for e in n.elts):
                el = self.ct(arg(tv, 0))
                return f"set_const<{el}>({{{', '.join(f'({el})({self.g(e)})' for e in n.elts)}}})"
            return f"{self.ct(tv)}{{{', '.join(self.g(e) for e in n.elts)}}}"
        if isinstance(n, ast.Tuple):
            vals, decls = self.in_order(n.elts)
            code = f"{self.ct(tv)}({', '.join(vals)})"
            return f"([&]() {{ {' '.join(decls)} return {code}; }}())" if decls else code
        if isinstance(n, ast.Dict):
            kt, vt = self.ct(arg(tv, 0)), self.ct(arg(tv, 1))
            vals, decls = self.in_order([x for kv in zip(n.keys, n.values) for x in kv])
            items = ", ".join(f"std::pair<{kt}, {vt}>({a}, {b})" for a, b in zip(vals[::2], vals[1::2]))
            code = f"{self.ct(tv)}{{{items}}}"
            return f"([&]() {{ {' '.join(decls)} return {code}; }}())" if decls else code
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
            for v in vals:
                self.printable(v, self.t(v))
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
        if "num" in (ka, kb):
            if "float" in (ka, kb):  # a float is involved, so the result is a float: as float op float
                a, b = (f"(double)({x})" if k == "num" else x for x, k in ((a, ka), (b, kb)))
                ka = kb = "float"
            else:
                fn = {ast.Add: "n_add", ast.Sub: "n_sub", ast.Mult: "n_mul", ast.Div: "n_div",
                      ast.FloorDiv: "n_fdiv", ast.Mod: "n_mod", ast.Pow: "n_pow"}[type(op)]
                return f"{fn}(Num({a}), Num({b}))"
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

    def in_order(self, elts):
        """C++ for each of elts, evaluated left to right as Python does. A constructor's arguments are
        evaluated in an unspecified order (g++ runs them right to left), so when any element can have
        an effect, every element that isn't a constant goes in a temporary first, in source order."""
        def pure(x):
            return isinstance(x, (ast.Name, ast.Constant)) or (isinstance(x, ast.Attribute) and pure(x.value))
        if len(elts) < 2 or all(pure(e) for e in elts):
            return [self.g(e) for e in elts], []
        vals, decls = [], []
        for e in elts:
            if isinstance(e, ast.Constant):
                vals.append(self.g(e))
                continue
            v = self.fresh("_e")
            decls.append(f"auto {v} = {self.g(e)};")
            vals.append(v)
        return vals, decls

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
            if isinstance(r, ast.Call) and self.canonical(r.func) == "range" and id(r) not in self.held:
                if kind(self.t(l)) not in ("int", "bool"):
                    raise FlintError(l, f"`in range(...)` of a {show(self.t(l))} is not in Flint v0")
                args = [self.g(x) for x in r.args]
                lo, hi = ("0", args[0]) if len(args) == 1 else (args[0], args[1])
                code = f"([&]() {{ i64 _v = {a}; return _v >= {lo} && _v < {hi}; }}())"
            elif kind(self.t(r)) == "tuple":
                # C++ == matches Python's within ints and bools, within floats (contains() sends a NaN
                # that meets a NaN to CPython, which compares identity first) and within strs.
                group = {"int": "int", "bool": "int", "float": "float", "str": "str"}
                kinds = {group.get(kind(x)) for x in find(self.t(r)).t.a} | {group.get(kind(self.t(l)))}
                if None in kinds or len(kinds) > 1:
                    raise FlintError(l, f"`in` of a {show(self.t(l))} in a {show(self.t(r))} is not in Flint v0")
                x, t = self.fresh("_x"), self.fresh("_t")  # Python evaluates the left side first
                code = f"([&]() {{ auto {x} = {a}; auto {t} = {b}; return contains({t}, {x}); }}())"
            else:
                code = f"contains({b}, {a})"
            return f"(!{code})" if isinstance(op, ast.NotIn) else code
        kl, kr = kind(self.t(l)), kind(self.t(r))
        if "exc" in (kl, kr) or (isinstance(op, (ast.In, ast.NotIn)) and self.has_obj(self.t(r)) and kl == "exc"):
            raise FlintError(l, "comparing exceptions is not in Flint v0")
        objs = [k for k in (kl, kr) if k and k.startswith("obj:")]
        if len(objs) == 2 and obj_join(kl, kr) and self.classes[kl[4:]].hier():
            # One hierarchy: the operators of its root handle do what each object's class does.
            sym = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.Gt: ">", ast.LtE: "<=", ast.GtE: ">=",
                   ast.Is: "is", ast.IsNot: "is not"}.get(type(op))
            if sym is None:
                raise FlintError(l, f"this comparison of a {show(self.t(l))} and a {show(self.t(r))} is not in Flint v0")
            if sym in ("<", ">"):
                for k in self.classes[kl[4:]].root().subtree():
                    m = self.dunder(k, "__lt__")
                    if k.made and m is not None and kind(m.ret) != "bool":
                        raise FlintError(m.node, "__lt__ that returns something other than a bool is not in Flint v0")
            x, y = self.fresh("_l"), self.fresh("_r")
            code = {"is": f"same({x}, {y})", "is not": f"!same({x}, {y})"}.get(sym, f"{x} {sym} {y}")
            return f"([&]() -> bool {{ auto {x} = {a}; auto {y} = {b}; return {code}; }}())"
        if isinstance(op, (ast.Is, ast.IsNot)) and len(objs) == 2 and kl == kr:
            return f"({'' if isinstance(op, ast.Is) else '!'}same({a}, {b}))"
        if objs and (kl != kr or isinstance(op, (ast.Is, ast.IsNot))) and \
                isinstance(op, (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)) and len(objs) == 2:
            # objects of two classes are never equal, nor the same object
            return f"((void)({a}), (void)({b}), {'false' if isinstance(op, (ast.Eq, ast.Is)) else 'true'})"
        if objs and (kl != kr or not isinstance(op, (ast.Eq, ast.NotEq))):
            c = self.classes[objs[0][4:]]
            sym = {ast.Lt: "<", ast.Gt: ">", ast.LtE: "<=", ast.GtE: ">="}.get(type(op))
            lt = c.methods.get("__lt__")
            if kl != kr or sym is None:
                raise FlintError(l, f"this comparison of a {show(self.t(l))} and a {show(self.t(r))} is not in Flint v0")
            if lt is not None and sym in ("<", ">"):
                if kind(lt.ret) != "bool":
                    raise FlintError(lt.node, "__lt__ that returns something other than a bool is not in Flint v0")
                x, y = self.fresh("_l"), self.fresh("_r")
                first, second = (x, y) if sym == "<" else (y, x)  # a > b is b.__lt__(a)
                return f"([&]() {{ auto {x} = {a}; auto {y} = {b}; return {lt.cname}({first}, {second}); }}())"
            return f'([&]() -> bool {{ (void)({a}); (void)({b}); no_order("{sym}", "{c.name}"); }}())'
        if isinstance(op, (ast.Is, ast.IsNot)):
            raise FlintError(l, "is / is not are not in Flint v0", "compare with == or check a length")
        ops = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
        kl, kr = kind(self.t(l)), kind(self.t(r))
        if "num" in (kl, kr) and kl in NUMK and kr in NUMK and type(op) in ops:
            return f"(Num({a}) {ops[type(op)]} Num({b}))"  # exact, whatever each one holds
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
                    if isinstance(x, ast.Subscript) and not isinstance(x.slice, ast.Slice) and kind(self.t(x.value)) == "str" \
                            and id(x) not in self.held:
                        code = f"(s_ord_at({self.g(x.value)}, {self.g(x.slice)}) == (unsigned char){ch})"
                    else:
                        code = f"is_ch({self.g(x)}, {ch})"
                    return code if isinstance(op, ast.Eq) else f"(!{code})"
        return f"({a} {ops[type(op)]} {b})"

    def spec_check(self, node, tv):
        """A format spec goes to the value's __format__. Numbers and str have their own; lists, tuples, dicts,
        sets, deques, bytes and exceptions raise TypeError natively (fmt in flint.h). An iterator's or a file's
        type name depends on where it came from, so those run in CPython, like objects."""
        k = kind(tv) or ""
        if k.startswith("obj:"):
            raise FlintError(node, "a format spec on an object is not in Flint v0")
        if k in ("iter", "file", "fileb"):
            raise FlintError(node, f"a format spec on {'an iterator' if k == 'iter' else 'a file'} is not in Flint v0")

    def g_fstring(self, values):
        parts = []
        for v in values:
            if isinstance(v, ast.Constant):
                parts.append(f"put(_s, {cstr(v.value)});")
            elif isinstance(v, ast.FormattedValue):
                x = self.g(v.value)
                self.printable(v, self.t(v.value), v.conversion == ord("r"))
                if v.conversion == ord("r"):
                    x = f"repr({x})"
                spec = ""
                if v.format_spec is not None:
                    spec = "".join(p.value for p in v.format_spec.values)
                if spec and v.conversion == -1:
                    self.spec_check(v, self.t(v.value))
                elif spec and v.conversion != ord("r"):  # !s: the spec formats str(x)
                    x = f"to_str({x})"
                if spec:
                    parts.append(f'fmt(_s, {x}, "{spec_lit(spec)}");')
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
                "int": f"[&](const {ect}& _a) {{ return f2i(_a); }}",
                "float": f"[&](const {ect}& _a) {{ return (double)_a; }}",
                "str.lower": f"[&](const {ect}& _a) {{ return s_lower(_a); }}"}[c]

    def g_make(self, cname):
        """A new, empty instance of class cname."""
        c = self.classes[cname]
        return f"O_{cname}::make_as<C_{cname}>({self.clsid(c)})" if c.hier() else f"O_{cname}::make()"

    def g_args(self, fn, bound, args, kw, typed=True, method=None):
        """Temporaries holding a call's object (C++ code) and arguments, in source order: C++ argument
        evaluation order is unspecified, and g++ runs them right to left where Python runs left to right.
        A method's object comes first; a new object is made once its arguments are computed."""
        params = fn.params[1:] if (bound is not None if method is None else method) else fn.params
        decls, vals = [], {}

        def ty(p, node):
            return self.ct(fn.ptv[p]) if typed or node is None else self.ct(self.t(node))
        if bound is not None:
            v = self.fresh("_a")
            decls.append(f"{self.ct(fn.ptv[fn.params[0]])} {v} = {bound};")
            vals[fn.params[0]] = v
        for a, p in zip(args, params):
            v = self.fresh("_a")
            decls.append(f"{ty(p, a)} {v} = {self.g(a)};")
            vals[p] = v
        for k, node in kw.items():
            v = self.fresh("_a")
            decls.append(f"{ty(k, node)} {v} = {self.g(node)};")
            vals[k] = v
        return decls, vals

    def g_fncall(self, fn, vals):
        """fn(...) on the temporaries in vals, with its defaults for the parameters they leave out."""
        vals = dict(vals)
        defaults = fn.node.args.defaults
        for p, dflt in zip(fn.params[len(fn.params) - len(defaults):], defaults):
            if p not in vals:
                vals[p] = self.g(dflt)
        return f"{fn.cname}({', '.join(f'({self.ct(fn.ptv[p])})({vals[p]})' for p in fn.params)})"

    def g_dispatch(self, n, cls, ks, name):
        """obj.name(...) where the object's class decides which method runs: the object and arguments
        are computed once, in order, then a switch on its class id calls that class's method."""
        kw = {k.arg: k.value for k in n.keywords}
        first = ks[0][0].methods[name]
        decls, vals = self.g_args(first, self.g(n.func.value), n.args, kw, typed=False)
        me = vals[first.params[0]]
        rt = self.ct(self.dret[id(n)]) if id(n) in self.dret else "void"
        cases = []
        for d in cls.subtree():
            if not d.made:
                continue
            fn = d.find(name).methods[name]
            mine = {fn.params[0]: me}
            given = list(first.params[1:len(n.args) + 1])
            for p, q in zip(fn.params[1:], given):
                mine[p] = vals[q]
            for k in kw:
                mine[k] = vals[k]
            call = self.g_fncall(fn, mine)
            if rt == "void":
                cases.append(f"case {self.clsid(d)}: {call}; return;")
            elif fn.returns_value:
                cases.append(f"case {self.clsid(d)}: return ({rt})({call});")
            else:  # it always raises
                cases.append(f"case {self.clsid(d)}: {call}; abort();")
        return (f"([&]() -> {rt} {{ {' '.join(decls)} switch ({me}->cid_) {{ {' '.join(cases)} default: abort(); }} }}())")

    def g_call(self, n):
        tag = self.ck.get(id(n))
        kw = {k.arg: k.value for k in n.keywords}
        args = n.args
        if tag is None:
            raise FlintError(n, "internal: call was not typed")
        if tag[0] == "super0":
            return "((void)0)"
        if tag[0] == "meth":
            cls = self.classes[tag[1]]
            ks = self.impls(cls, tag[2])
            if len(ks) > 1:
                return self.g_dispatch(n, cls, ks, tag[2])
        if tag[0] in ("user", "meth", "new", "super"):
            if tag[0] == "user":
                fn, bound = self.fns[tag[1]], None
            elif tag[0] == "meth":
                fn, bound = ks[0][0].methods[tag[2]], self.g(n.func.value)
            elif tag[0] == "super":
                fn = self.classes[tag[1]].methods[tag[2]]
                bound = self.cur.locals[self.cur.params[0]][1]
            else:
                k = self.classes[tag[1]].find("__init__")
                fn, bound = (k.methods["__init__"] if k else None), None
                if fn is None:
                    return self.g_make(tag[1])
            decls, vals = self.g_args(fn, bound, args, kw, method=tag[0] != "user")
            if tag[0] == "new":
                o = self.fresh("_o")
                decls.append(f"auto {o} = {self.g_make(tag[1])};")
                vals[fn.params[0]] = o
            call = self.g_fncall(fn, vals)
            if tag[0] == "new":
                return f"([&]() {{ {' '.join(decls)} {call}; return {o}; }}())"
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
                self.to_python(a)
                v = self.fresh("_a")
                decls.append(f"auto {v} = to_py({self.g(a)});")
                pa.append(v)
            pk = []
            for k, node in kw.items():
                self.to_python(node)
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
        if c == "isinstance":
            cls = self.classes[kind(self.t(args[0]))[4:]]
            want = self.isinstance_of(args[1])
            if "object" in want or any(k in cls.mro() for k in want):
                return f"((void)({G(0)}), true)"
            subs = [k for k in want if cls in k.mro()]  # subclasses: the object's class decides
            if not subs:
                return f"((void)({G(0)}), false)"
            test = " || ".join(f"(_c >= {self.clsid(k)} && _c < {self.clsid(k) + len(k.subtree())})" for k in subs)
            return f"([&]() {{ int _c = ({G(0)})->cid_; return {test}; }}())"
        if c == "print":
            # Python evaluates the arguments left to right, then the keywords. C++ leaves
            # function argument order unspecified and g++ evaluates right to left, so
            # print(heapreplace(h, x), heappop(h)) would run the calls backwards. Sequence
            # every argument into a temporary first; container copies share storage, so a
            # list printed beside a call that mutates it still shows the final state.
            decls, vals = [], []
            for a in args:
                self.printable(a, self.t(a))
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
            if "key" not in kw:
                self.sortable(n, arg(tv, 0))
            rev = self.g(kw["reverse"]) if "reverse" in kw else "false"
            key = self.g_key(kw, arg(tv, 0))
            src = self.g_aslist(args[0], self.ct(arg(tv, 0))) if self.itk.get(id(args[0]), ("",))[0] != "value" else G(0)
            return f"l_sorted({src}, {key + ', ' if key else ''}{rev})"
        if c == "list":
            if not args:
                return f"{self.ct(tv)}()"
            if self.itk.get(id(args[0]), ("",))[0] == "value" and kind(self.t(args[0])) == "list":
                return f"{G(0)}.copy()"
            if self.itk.get(id(args[0]), ("",))[0] == "value":
                return f"to_list({G(0)})"
            return self.g_aslist(args[0], self.ct(arg(tv, 0)))
        if c == "reversed":
            return f"l_reversed({self.g_aslist(args[0], self.ct(arg(tv, 0)))})"
        if c == "set":
            if not args:
                return f"{self.ct(tv)}()"
            return f"set_from({self.g_setarg(args[0])})"
        if c == "collections.Counter":
            if not args:
                return f"dflav({self.ct(tv)}(), D_COUNTER)"
            if kind(self.t(args[0])) == "str" and self.itk.get(id(args[0]), ("",))[0] == "value":
                return f"counter_from({G(0)})"
            return f"counter_from({self.g_aslist(args[0])})"
        if c == "collections.deque":
            if not args:
                return f"{self.ct(tv)}()"
            return f"deque_from({self.g_aslist(args[0])})"
        if c == "collections.defaultdict":
            fac = {"int": "D_INT", "float": "D_FLOAT", "str": "D_STR", "list": "D_LIST", "set": "D_SET",
                   "bool": "D_BOOL"}[self.canonical(args[0])]
            return f"dflav({self.ct(tv)}(), {fac})"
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
            return f"Bytes({G(0)}.next())" if kind(self.t(args[0])) == "fileb" else f"{G(0)}.next()"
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
            if args:
                self.printable(args[0], self.t(args[0]))
            return f"to_str({G(0)})" if args else cstr("")
        if c == "repr":
            self.printable(args[0], self.t(args[0]), True)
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
                        ("str", None): "to_str(_a)", ("int", "float"): "f2i(_a)", ("int", "num"): "f2i(_a)",
                        ("float", "num"): "(double)(_a)"}.get(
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
            return f"([&]() {{ {t} _a = ({t})({G(0)}), _b = ({t})({G(1)}); divmod_zero(_a, _b); {t} _q = fdiv_(_a, _b); return std::tuple<{t}, {t}>(_q, fmod_(_a, _b)); }}())"  # // first, as its error is the one Python gives
        if c == "pow":
            if kind(tv) == "num":
                return f"n_pow(Num({G(0)}), Num({G(1)}))"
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
                if kind(self.t(args[0])) == "num":
                    return f"n_{f}(Num({a[0]}))"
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
        if c in ("min", "max") and len(args) >= 2 and self.has_obj(tv):  # the operator CPython uses: < or >
            return f"l_{c}(List<{ct}>{{{', '.join(f'({ct})({self.g(a)})' for a in args)}}})"
        if c in ("min", "max") and len(args) >= 2:
            fn = "std::min" if c == "min" else "std::max"
            return f"{fn}<{ct}>({{{', '.join(f'({ct})({self.g(a)})' for a in args)}}})"
        src = args[0]
        if isinstance(src, ast.GeneratorExp) and "key" not in kw:
            if c == "sum":
                start = self.g(args[1]) if len(args) > 1 else "(i64)0"
                fs = "true" if len(args) > 1 and kind(self.t(args[1])) == "float" else "false"
                ek = kind(self.t(src.elt))
                item = "Num({})" if ct == "Num" else f"({ct})({{}})" if ct == "i64" or ek == "float" else "(i64)({})"
                return self.g_fused(src, f"Summer<{ct}, {PY_MINOR}> _acc(({ct})({start}), {fs});",
                                    lambda e: f"_acc.add({item.format(e)});", "return _acc.get();")
            if c == "any":
                return self.g_fused(src, "", lambda e: f"if (truthy({e})) return true;", "return false;")
            if c == "all":
                return self.g_fused(src, "", lambda e: f"if (!truthy({e})) return false;", "return true;")
            cmp = "<" if c == "min" else ">"
            return self.g_fused(src, f"{ct} _acc{{}}; bool _has = false;",
                                lambda e: f"{{ {ct} _v = {e}; if (!_has || _v {cmp} _acc) {{ _acc = _v; _has = true; }} }}",
                                f'if (!_has) empty_arg("{c}"); return _acc;')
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

    def g_method(self, n, k, m, recv, args, kw, pre="s_"):
        G = lambda i: self.g(args[i])  # noqa: E731
        a = ", ".join(G(i) for i in range(len(args)) if not (isinstance(args[i], ast.Constant) and args[i].value is None))
        if k == "list":
            if m == "sort":
                if "key" not in kw:
                    self.sortable(n, arg(self.t(n.func.value), 0))
                rev = self.g(kw["reverse"]) if "reverse" in kw else "false"
                key = self.g_key(kw, arg(self.t(n.func.value), 0))
                return f"l_sort({recv}, {key + ', ' if key else ''}{rev})"
            if m == "extend":
                return f"{recv}.extend({self.g_aslist(args[0])})"
            if m == "remove":
                return f"{recv}.remove({a})"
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
            if m == "decode":
                return f"b_decode{codec(n, args, kw)}({recv})"
            if m in ("splitlines", "partition", "rpartition", "isspace") or \
                    (m in ("strip", "lstrip", "rstrip") and not args):
                return f"b_{m}({recv}{', ' + a if a else ''})"
            if m == "join":
                src = args[0]
                lst = self.g_aslist(src) if self.itk.get(id(src), ("",))[0] != "value" or kind(self.t(src)) != "list" else G(0)
                return f"b_join({recv}, {lst})"
            code = self.g_method(n, "str", m, recv, args, kw, "a_")  # the byte versions of str's methods
            return f"Bytes({code})" if kind(self.t(n)) == "bytes" else code
        if k == "str" and m == "encode":
            return f"s_encode{codec(n, args, kw)}({recv})"
        if k == "str":
            if m in ("split", "rsplit"):
                nosep = not args or (isinstance(args[0], ast.Constant) and args[0].value is None)
                limit = f", {G(1)}" if len(args) > 1 else ""
                if nosep:
                    return f"{pre}split({recv})" if m == "split" and not limit else \
                        f"{pre}{'split_ws' if m == 'split' else 'rsplit'}({recv}{limit or ', -1'})"
                return f"{pre}{m}({recv}, {G(0)}{limit})"
            if m == "join":
                src = args[0]
                lst = self.g_aslist(src) if self.itk.get(id(src), ("",))[0] != "value" or kind(self.t(src)) != "list" else G(0)
                return f"{pre}join({recv}, {lst})"
            if m == "format":
                return self.g_format(n, args, kw)
            return f"{pre}{m}({recv}{', ' + a if a else ''})"
        if k == "dict":
            if m in ("get", "pop") and len(args) > 1 and self.ct(self.t(n)) != self.ct(arg(self.t(n.func.value), 1)):
                # the value found, or the default, each keeping its own type (d.get(k, 0) of float values)
                rt, vt = self.ct(self.t(n)), self.ct(arg(self.t(n.func.value), 1))
                d, k, dv = self.fresh("_d"), self.fresh("_k"), self.fresh("_v")
                return (f"([&]() {{ auto {d} = {recv}; auto {k} = {G(0)}; {rt} {dv} = {G(1)}; i64 _e = {d}.d->find({k}); "
                        f"if (_e < 0) return {dv}; {rt} _r = ({rt})(({vt}){d}.d->vals[_e]); "
                        + (f"{d}.erase({k}); " if m == "pop" else "") + "return _r; }())")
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
        try:
            return self.g_format_fields(n, args, kw)
        finally:
            for node in list(args) + list(kw.values()):
                self.held.pop(id(node), None)

    def g_format_fields(self, n, args, kw):
        f = n.func.value
        if not isinstance(f, ast.Constant) or not isinstance(f.value, str):
            raise FlintError(n, "str.format needs a literal format string in Flint v0", "use an f-string")
        s, parts, auto = f.value, [], 0
        # Python evaluates every argument once, in order, before formatting: a field may use one twice, or never.
        pre = []
        for node in list(args) + list(kw.values()):
            v = self.fresh("_f")
            pre.append(f"auto {v} = {self.g(node)};")
            self.held[id(node)] = v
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
                    node = args[auto]
                    auto += 1
                elif name.isdigit():
                    node = args[int(name)]
                else:
                    node = kw[name]
                x = self.g(node)
                if spec:
                    self.spec_check(n, self.t(node))
                self.printable(n, self.t(node))
                parts.append(f'fmt(_s, {x}, "{spec_lit(spec)}");' if spec else f"put(_s, {x});")
                i = j + 1
            else:
                j = i
                while j < len(s) and s[j] not in "{}":
                    j += 1
                parts.append(f"put(_s, {cstr(s[i:j])});")
                i = j
        return f"([&]() {{ {' '.join(pre)} std::string _s; {' '.join(parts)} return mkstr(_s); }}())"


def arg_list(tv):
    return find(tv).t.a


def target_names(t):
    return {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}


# ---------- driver

def to_cpp(path):
    try:
        with tokenize.open(path) as f:  # as Python reads source: UTF-8, or the coding line's encoding
            src = f.read()
    except OSError as e:
        detail = f"[Errno {e.errno}] {e.strerror}" if e.errno is not None else str(e)
        raise SourceError(f"flint: can't open file '{path}': {detail}") from e
    except (SyntaxError, UnicodeDecodeError) as e:  # a bad coding line, or bytes that are not its encoding
        raise SourceError(f"flint: can't decode file '{path}': {e}") from e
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
    r = subprocess.run([CXX] + CXXFLAGS + ["-DFLINT_EXT", "-include", RUNTIME, "-include", unidata.header(CACHE),
                                           "-I", os.path.dirname(RUNTIME),
                        "-I", sysconfig.get_paths()["include"]] + flags + [src, "-o", so + ".tmp"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise cxx_failed(r, src, lambda m: RuntimeError("C++ backend rejected extension code (" + m))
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
        cmd = [CXX] + CXXFLAGS + (["-include-pch", p] if p else []) + ["-include", RUNTIME, "-include", unidata.header(CACHE),
                                                                      src, "-o", cached + ".tmp"]
        if cpp.startswith('#include "flint_py.h"'):
            pc = python_config()
            if not (os.path.exists(pc) or shutil.which(pc)):
                if reasons.machine():
                    reasons.emit("error", f"internal error: {pc} not found, so this program cannot embed CPython", at=path)
                else:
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
            raise cxx_failed(r, src, lambda m: BackendError("the C++ backend rejected generated code (" + m))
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
and runs). `flint build file.py -o prog` makes a binary. If the compiler reports an error it gives a
fix (a `fix:` line, or the `fix` and `eg` of its JSON line); apply it and rerun. Imports Flint does not implement natively (numpy, pandas, torch, ...)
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
    r = subprocess.run([os.environ.get("FLINT_EMCC", "em++"), "-std=c++20", "-O3", "-w", "-include", RUNTIME,
                        "-include", unidata.header(CACHE), src,
                        "-o", out, "-sALLOW_MEMORY_GROWTH=1", "-sSTACK_SIZE=8MB"] +
                       (["-sENVIRONMENT=node", "-sNODERAWFS=1"] if node else
                        ["-sMODULARIZE=1", "-sEXPORT_ES6=1", "-sEXPORTED_RUNTIME_METHODS=HEAPF64,HEAP64", "-sENVIRONMENT=web"]),
                       capture_output=True, text=True)
    if r.returncode != 0:
        if reasons.machine():
            reasons.emit("error", f"internal error: emcc rejected generated code ({src})", at=path,
                         detail="\n".join(r.stderr.splitlines()[:12]))
        else:
            sys.stderr.write(f"{path}: internal error: emcc rejected generated code ({src})\n")
            sys.stderr.write("\n".join(r.stderr.splitlines()[:12]) + "\n")
        sys.exit(2)


def plain_source(path):
    """True if `path` is a readable file of UTF-8 text, the only kind Flint compiles."""
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as f:
            data = f.read()
        data.decode("utf-8")
        return b"\0" not in data
    except (OSError, UnicodeDecodeError):
        return False


def run_memo(path):
    try:
        st = os.stat(path)
    except OSError:
        return os.devnull
    # The binary matches the running Python's behaviour (g_py_minor), so another Python needs its own.
    key = f"{os.path.abspath(path)}|{st.st_mtime_ns}|{st.st_size}|{version_hash()}|{CXX}|{sys.version_info[:2]}"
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
    if argv and argv[0] == "advise":
        from flintlang import advise
        return advise.main(argv[1:])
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
            py = os.environ.get("FLINT_PYTHON", sys.executable)
            if not plain_source(path):
                # Missing, unreadable, a directory, binary, another encoding: CPython says what it says.
                os.execv(py, [py, path] + argv[2:])
            # Remember, per source file version, whether it compiles whole, so a restart skips type inference.
            memo = run_memo(path)
            known = None
            try:
                with open(memo) as f:
                    known = f.read().split("\t", 1)
            except OSError:
                pass
            # If the native run meets something only CPython does exactly, it starts over in CPython.
            os.environ["FLINT_RERUN"] = f"{py}\n{os.path.abspath(path)}\n{SRC}"
            if known and known[0] == "native" and os.path.exists(known[1]):
                os.execv(known[1], [known[1]] + argv[2:])
            if known and known[0] == "hybrid":
                if os.environ.get("FLINT_REPORT") == "1":
                    reasons.report_hybrid(known[1])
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
                    import subprocess
                    transient = isinstance(e, (OSError, subprocess.SubprocessError))  # a compiler that could not run
                    if not isinstance(e, FlintError):
                        if reasons.machine():
                            reasons.emit("warn", f"internal error: {type(e).__name__}: {e}".splitlines()[0], at=path)
                        else:
                            sys.stderr.write(f"flint: internal error compiling {path}; it runs in Python (please "
                                             f"report it: https://github.com/okarin1511/flintlang/issues)\n  "
                                             f"{type(e).__name__}: {e}\n")
                        e = FlintError(type("N", (), {"lineno": 0, "col_offset": 0})(), f"internal error: {type(e).__name__}: {e}")
                    # Not compilable as a whole: run it in CPython with loop-heavy functions compiled natively.
                    # The memo keeps the column after a tab, for the JSON report.
                    why = f"{path}:{e.line}: {e.msg}" + (f"\t{e.col}" if e.line else "")
                    if os.environ.get("FLINT_REPORT") == "1":
                        reasons.report_hybrid(why)
                    if not transient:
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
    except SourceError as e:
        if reasons.machine():
            reasons.emit("error", str(e).removeprefix("flint: "), at=path)
        else:
            sys.stderr.write(f"{e}\n")
        return 2
    except FlintError as e:
        if reasons.machine():
            reasons.emit("error", e.msg, at=reasons.at(path, e.line, e.col), eg=e.fix)
        elif e.fix:
            sys.stderr.write(f"{path}:{e.line}:{e.col}: error: {e.msg}\n  fix: {e.fix}\n")
        else:
            sys.stderr.write(f"{path}:{e.line}:{e.col}: error: {e.msg}\n")
        return 1
    except BackendError as e:
        if reasons.machine():
            first, _, rest = str(e).partition("\n")
            reasons.emit("error", "internal error: " + first, at=path, detail=rest)
        else:
            sys.stderr.write(f"{path}: internal error: {e}\n")
        return 2
    except BackendUnavailable as e:
        if reasons.machine():
            reasons.emit("error", str(e), at=path)
        else:
            sys.stderr.write(f"{path}: error: {e}\n")
        return 2



def cli():
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    cli()
