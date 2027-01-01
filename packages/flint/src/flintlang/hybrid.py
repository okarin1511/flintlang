"""Runs any Python program with CPython, compiling loop-heavy top-level functions to native code.

`flint run app.py` uses this when the whole program cannot be compiled natively (classes, exceptions,
libraries, ...). Each top-level function that contains a loop is wrapped; on its first call the
argument types are read off the actual values, and the function (plus the top-level functions it
calls) is compiled into a CPython extension for that signature. Anything that does not fit stays in
CPython: a function that mutates its arguments or shares mutable globals, strings with lone surrogates, ints
beyond 64 bits (checked on every operation), or any construct Flint cannot compile.

Native code must pay for itself: a function that keeps running in Python soon has its wrapper step
aside, and a native function whose calls are quick (the wrapper and the arguments' conversion can cost
more than the call) is timed against its Python version for a few calls after its first, whole calls
each way, and stays native only if it is clearly faster.

  flint run app.py [args]      FLINT_REPORT=1 prints what ran natively, and why not (as JSON lines with
                               codes when stderr is not a terminal: see reasons.py)
                               FLINT_REPORT_JSON=path appends the same, as one JSON line per run

Library code uses the same machinery through `@flintlang.jit`.
"""
import ast
import builtins
import io
import os
import sys
from time import perf_counter

from flintlang import launch
from flintlang.launch import exec_main, main_module, plain_marker, print_exception  # noqa: F401

HERE = os.path.dirname(os.path.abspath(__file__))

MUTATORS = {"append", "extend", "insert", "pop", "remove", "sort", "reverse", "clear", "add", "discard",
            "update", "setdefault", "popleft", "appendleft", "__setitem__"}
REPORT = os.environ.get("FLINT_REPORT") == "1"
RETIRE = 16       # calls in Python, all for signatures that cannot be native, before a wrapper steps aside
SAMPLES = 8       # timed calls each way, native and Python, for a function whose native call is cheap
CHEAP = 50e-6     # a native call quicker than this (in seconds) may cost more in the wrapper than it saves
MARGIN = 1.25     # a cheap native call must be this many times faster than Python to keep (its median call)
WINS = 4          # Python calls this many times slower than the native ones so far end a trial early, for native
SCALAR = frozenset(("int", "float", "str", "bool"))  # argument types the native side checks as strictly as type_sig
PAYOFF = 20       # native code assumed at most this many times faster, when weighing it against hybrid's setup
REPORT_JSON = os.environ.get("FLINT_REPORT_JSON")
EXPLAIN = REPORT or bool(REPORT_JSON)  # record why each call ran in Python (flint advise sets it too)
TIMED = EXPLAIN   # time each function's calls in Python, so the report can leave out the cold ones
COLD_SHARE = 0.03   # code under this share of the run's time, or COLD_SECONDS, is not worth a rewrite
COLD_SECONDS = 0.002


def compiler():
    """The compiler module, imported only when something has to be compiled (or a cache key computed)."""
    from flintlang import compiler as flintc
    return flintc


def runtime_hash():
    """compiler.version_hash(), from the launcher's index when it found one (no compiler import, no hashing)."""
    return launch.VERSION or compiler().version_hash()


def run_memo(path):
    return launch.MEMO if launch.MEMO and launch.MEMO_FOR == path else compiler().run_memo(path)


def native_error(kind, msg, rep):
    """The exception native code raised (its type's name, str() of it, and the repr of its arguments
    when they are not just the message), built as Python would have raised it."""
    import ast
    cls = getattr(builtins, kind, None)
    if not (isinstance(cls, type) and issubclass(cls, BaseException)):
        cls = RuntimeError
    try:
        if kind == "SystemExit":
            return cls(int(msg)) if rep else cls(msg)
        if kind == "KeyError" and not rep:
            return cls(ast.literal_eval(msg))  # the message is the key's repr
        if rep:
            args = ast.literal_eval(f"({rep},)")
            head = f"[Errno {args[0]}] {args[-1]}: " if issubclass(cls, OSError) and len(args) == 2 else None
            if head and msg.startswith(head):
                return cls(*args, ast.literal_eval(msg[len(head):]))  # with its filename
            return cls(*args)
    except (ValueError, SyntaxError):  # a key Python cannot read back (nan): its repr as the message
        pass
    return cls(msg) if msg else cls()


class Frozen(tuple):
    """An immutable list for jit functions, made by freeze(): converted to native form on its first native
    call and reused by later calls, instead of being converted on every call."""

    def __repr__(self):
        return "freeze(" + repr(list(self)) + ")"


def freeze(xs):
    """A read-only copy of the list `xs` that jit-compiled functions can keep in native form between calls.

    It is a tuple (index it, slice it, iterate it, take its len); nested lists are frozen too. Elements
    must be ints, floats, strs, bools, bytes or tuples of them, so nothing inside can change.
    """
    out = []
    for x in xs:
        if type(x) is list or type(x) is Frozen:
            x = freeze(x)
        elif not _immutable(x):
            raise TypeError(f"freeze() needs ints, floats, strs, bools, bytes, tuples or lists of them, not {type(x).__name__}")
        out.append(x)
    return Frozen(out)


def _immutable(x):
    if type(x) in (int, float, str, bool, bytes):
        return True
    return type(x) is tuple and all(_immutable(y) for y in x)


_utf8_seen = []  # the last few non-ASCII strs checked, kept alive so their ids can't be reused


def _utf8(s):
    """Native strings are UTF-8, which cannot hold a lone surrogate. Checking encodes the whole str, so
    the answer for the last few long strs is remembered: a loop that passes the same text to a native
    function on every call would otherwise pay for the whole text each time."""
    for x, ok in _utf8_seen:
        if x is s:
            return ok
    try:
        s.encode("utf-8")
        ok = True
    except UnicodeEncodeError:
        ok = False
    if len(s) > 64:
        _utf8_seen.insert(0, (s, ok))
        del _utf8_seen[8:]
    return ok


def type_sig(v):
    """The Flint annotation for a runtime value, or None if it has no compiled equivalent."""
    t = type(v)  # the common exact types first: this runs for every argument of every wrapped call
    if t is int:
        return "int" if -9223372036854775808 <= v <= 9223372036854775807 else None
    if t is str:
        return "str" if v.isascii() or _utf8(v) else None
    if t is float:
        return "float"
    if t is list:
        if not v:
            return None
        e = type_sig(v[0])
        return None if e is None else f"list[{e}]"
    if t is bool:
        return "bool"
    if type(v) is Frozen:
        if not v:
            return None
        e = type_sig(v[0])
        return None if e is None else f"list[{e}]"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int" if -2**63 <= v < 2**63 else None
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str" if v.isascii() or _utf8(v) else None
    if type(v) is bytes:
        return "bytes"
    if isinstance(v, (list, set)) and type(v) in (list, set):
        if not v:
            return None
        e = type_sig(next(iter(v)))
        return None if e is None else f"{type(v).__name__}[{e}]"
    if type(v) is dict:
        if not v:
            return None
        k, x = next(iter(v.items()))
        ks, xs = type_sig(k), type_sig(x)
        return None if ks is None or xs is None else f"dict[{ks}, {xs}]"
    if type(v) is tuple and v:
        parts = [type_sig(x) for x in v]
        return None if None in parts else "tuple[" + ", ".join(parts) + "]"
    return None


def unsupported_value(v):
    """Why a runtime value has no native type (type_sig gave None), for the hybrid report."""
    if isinstance(v, str):
        return "a str with a lone surrogate"
    if isinstance(v, int):
        return "an int beyond 64 bits"
    if v is None:
        return "None"
    if type(v) in (list, set, dict, tuple, Frozen):
        if not v:
            return f"an empty {type(v).__name__}"
        for x in (v.items() if type(v) is dict else v):
            for y in (x if type(v) is dict else (x,)):
                if type_sig(y) is None:
                    return f"a {type(v).__name__} holding {unsupported_value(y)}"
        return f"a {type(v).__name__} of mixed types"
    return f"a {type(v).__name__}"


def has_loop(fn):
    return any(isinstance(n, (ast.For, ast.While, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp))
               for n in ast.walk(fn))


def called_names(fn):
    return {n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}


def mutated_params(fn, fns):
    """Indexes of fn's parameters it may change, directly, through an alias, or by passing them to a function that does."""
    out = set()
    for i, a in enumerate(fn.args.args):
        if mutates_params(fn, {a.arg}, fns):
            out.add(i)
    return out


def mutates_params(fn, tainted=None, fns=None, seen=None, inplace=frozenset()):
    """True if fn may change a container named in `tainted` (default: all its parameters). Names in
    `inplace` hold a list, set or dict, which `x += ...`, `x |= ...` and the like change in place."""
    seen = (seen or set()) | {fn.name}
    if fns:
        for n in ast.walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in fns and n.func.id not in seen:
                callee = fns[n.func.id]
                for i, a in enumerate(n.args):
                    if isinstance(a, ast.Name) and a.id in (tainted or {x.arg for x in fn.args.args}) \
                            and i < len(callee.args.args) \
                            and mutates_params(callee, {callee.args.args[i].arg}, fns, seen,
                                               {callee.args.args[i].arg} if a.id in inplace else frozenset()):
                        return True
    tainted = set(tainted) if tainted is not None else {a.arg for a in fn.args.args}
    inplace = set(inplace)
    changed = True
    while changed:
        changed = False
        for n in ast.walk(fn):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Name) and n.value.id in tainted:
                for t in n.targets:
                    if isinstance(t, ast.Name) and t.id not in tainted:
                        tainted.add(t.id)
                        changed = True
                    if isinstance(t, ast.Name) and n.value.id in inplace and t.id not in inplace:
                        inplace.add(t.id)
                        changed = True
    for n in ast.walk(fn):
        if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) and n.target.id in inplace:
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in MUTATORS:
            if isinstance(n.func.value, ast.Name) and n.func.value.id in tainted:
                return True
            if isinstance(n.func.value, ast.Subscript) and isinstance(n.func.value.value, ast.Name) \
                    and n.func.value.value.id in tainted:
                return True
        targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AugAssign) else \
            n.targets if isinstance(n, ast.Delete) else []
        for t in targets:
            base = t
            while isinstance(base, (ast.Subscript, ast.Attribute)):
                base = base.value
                if isinstance(base, ast.Name) and base.id in tainted:
                    return True
    return False


_warned = set()


def warn_once(msg, why=None, at=None, fn=None):
    """Writes msg to stderr once; as a JSON line with why's code instead when the reader is a program."""
    if msg not in _warned:
        _warned.add(msg)
        from flintlang import reasons
        if why is not None and reasons.machine():
            reasons.emit("warn", why, at=at, fn=fn)
        else:
            sys.stderr.write(msg + "\n")


_headers = None


def has_python_headers():
    global _headers
    if _headers is None:
        import sysconfig
        _headers = os.path.exists(os.path.join(sysconfig.get_paths()["include"], "Python.h"))
    return _headers


def inlinable(v):
    """A global's value as source, if it is inlined into native code as a constant (else None):
    ints, floats, strs and bools, and tuples of them, which cannot change."""
    if type(v) in (int, float, str, bool, tuple) and type_sig(v):
        r = repr(v)
        try:
            if ast.literal_eval(r) == v:
                return r
        except (ValueError, SyntaxError):  # inf, nan
            pass
    return None


def describe(v):
    """Why a module global does not reach native code, for the hybrid report."""
    if callable(v) and getattr(v, "__name__", None):
        return "a function"
    t = type(v).__name__
    if type(v) in (list, dict, set):
        return f"a {t}, which native code may not share with Python"
    return f"a {t}"


class Decisions:
    """What compiling each function of one source file gave last time, so a restart skips the analysis.

    Keyed by the file (path, mtime, size), the Flint version and the Python version. An entry also
    records the module globals the function's code reads and the constants inlined from them, so a
    different global value means a fresh compile, never a stale extension.
    """

    def __init__(self, path):
        self.data, self.file = {}, None
        try:
            st = os.stat(path)
        except OSError:
            return
        key = f"{os.path.abspath(path)}|{st.st_mtime_ns}|{st.st_size}|{runtime_hash()}|{sys.version}"
        self.file = os.path.join(launch.CACHE, "hybrid-" + launch._sha1(key) + ".json")
        try:
            with open(self.file) as f:
                import json
                self.data = json.load(f)
        except (OSError, ValueError):
            pass

    def get(self, name, sig, g):
        e = self.data.get(f"{name}{sig}")
        if e is None or [inlinable(g[n]) if n in g else None for n in e["globals"]] != e["consts"]:
            return None
        return e["result"]

    def put(self, name, sig, g, names, result, at=None):
        if self.file is None:
            return
        self.data[f"{name}{sig}"] = {"globals": names, "consts": [inlinable(g[n]) if n in g else None for n in names],
                                     "result": result, "at": at}
        try:
            import json
            os.makedirs(launch.CACHE, exist_ok=True)
            tmp = f"{self.file}.{os.getpid()}"
            with open(tmp, "w") as f:
                json.dump(self.data, f)
            os.replace(tmp, self.file)
        except OSError:
            pass


def escaping_names(tree):
    """Names the program uses other than by calling them (`f`, not `f(...)`): all of them if it can reach
    its globals dynamically. A function whose name never escapes can be rebound without anyone noticing."""
    from flintlang.outline import DYNAMIC
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id in DYNAMIC or isinstance(n, ast.Attribute) and n.attr in ("modules", "__dict__"):
            return Everything()
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in called:
            out.add(n.id)
    return out


class Everything:
    """The set of every name."""

    def __contains__(self, x):
        return True


def is_jit(d):
    return (isinstance(d, ast.Name) and d.id == "jit") or (isinstance(d, ast.Attribute) and d.attr == "jit")


class Hybrid:
    def __init__(self, path, tree):
        self.path = path
        self.tree = tree
        self.defs = {s.name: s for s in tree.body if isinstance(s, ast.FunctionDef)}
        for f in self.defs.values():
            f.decorator_list = [d for d in f.decorator_list if not is_jit(d)]
        self.imports = [s for s in tree.body if isinstance(s, (ast.Import, ast.ImportFrom))
                        and not (getattr(s, "module", None) or s.names[0].name).startswith("flintlang")]
        self.globals = None
        self.stdin_data = None
        self.report = {}
        self.cwd = os.getcwd()   # what reported paths are relative to, even if the program changes directory
        self.where = {}          # (name, sig) -> [line, column] of what kept that call in Python, when known
        self.py_time = {}        # function name -> seconds its calls spent in its own Python code (TIMED only)
        self.inner = 0.0         # seconds of the timed calls made inside the current one (TIMED only)
        self.decisions = Decisions(path)
        self.deps = {}
        self.outlining = False   # flint run: functions that stay in Python get their loops outlined
        self.py_impls = {}       # function name -> the Python function to run when it is not native
        self.loops = {}          # synthetic loop function -> (function, line)
        self.plain_fns = {}      # function name -> its Python function as written (no loops outlined)
        self.retired = set()     # functions whose callers now reach their Python version directly
        self.adaptive = False    # flint run: measure tiny native calls, retire wrappers that only run Python
        self.escapes = escaping_names(tree)
        self.native_time = 0.0   # seconds spent in native calls and the wrapper code around them (see counted_enough)
        self.started = None      # when the program's own code started, after hybrid's own setup
        self.originals = dict(self.defs)  # nothing changes these nodes: outlining works on a deep copy

    def stdin(self):
        if self.stdin_data is None:
            self.stdin_data = sys.stdin.buffer.read()
        return self.stdin_data

    def replay_stdin(self):
        if self.stdin_data is not None:
            sys.stdin = io.TextIOWrapper(io.BytesIO(self.stdin_data))
            self.stdin_data = None

    def closure(self, name):
        seen, todo = set(), [name]
        while todo:
            n = todo.pop()
            if n in seen or n not in self.defs:
                continue
            seen.add(n)
            todo.extend(called_names(self.defs[n]))
        return [self.defs[n] for n in self.defs if n in seen]

    def compile(self, name, sig):
        known = self.decisions.get(name, sig, self.globals)
        if known is not None:
            how, _, what = known.partition(":")
            if how == "python":
                return self.no(name, sig, what, self.decisions.data[f"{name}{sig}"].get("at"))
            if os.path.exists(what):
                return self.load(name, sig, what, self.decisions.data[f"{name}{sig}"]["globals"])
        if not has_python_headers():
            warn_once(f"flint: {sys.executable} has no Python.h, so nothing compiles natively and everything runs "
                      "in plain Python. Use a Python with development headers (python.org, Homebrew or uv).",
                      f"{sys.executable} has no development headers (Python.h)")
            return self.no(name, sig, "this Python has no development headers (Python.h)")
        names = []
        impl = self.analyse_and_build(name, sig, names)
        if isinstance(impl, str):
            self.decisions.put(name, sig, self.globals, names, "native:" + impl)
            return self.load(name, sig, impl, names)
        if impl is not None:  # a failure that may not happen again (no compiler, a full disk): not remembered
            return None
        self.decisions.put(name, sig, self.globals, names, "python:" + self.report[(name, sig)][len("python: "):],
                           self.where.get((name, sig)))
        return None

    def load(self, name, sig, so, names):
        import importlib.util
        modname = os.path.basename(so).split(".")[0]
        spec = importlib.util.spec_from_file_location(modname, so)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.report[(name, sig)] = "native"
        # The values inlined as constants: if Python rebinds one of these globals, recompile.
        self.deps[(name, sig)] = [(n, self.globals[n]) for n in names if n in self.globals and inlinable(self.globals[n])]
        return getattr(m, name)

    def analyse_and_build(self, name, sig, names):
        """The extension's path, None if the function stays in Python, or False on a failure that may
        not happen again. Fills `names` with the globals the compiled code reads."""
        fns = self.closure(name)
        by_name = {f.name: f for f in fns}
        # Only containers that come from Python matter: callees may change what the compiled code created itself.
        containers = {a.arg for a, t in zip(self.defs[name].args.args, sig)
                      if t.split("[")[0] in ("list", "set", "dict")}  # `x |= ...` changes these in place
        if mutates_params(self.defs[name], None, by_name, inplace=containers):
            return self.no(name, sig, f"{name}() changes a container it was given")
        for f in fns:
            if f.decorator_list:
                return self.no(name, sig, f"{f.name}() is decorated")
            if any(isinstance(n, ast.Global) for n in ast.walk(f)):
                return self.no(name, sig, f"{f.name}() rebinds a global")
        fn_names = {f.name for f in fns}
        consts, known = [], {}
        names.extend(sorted({n.id for f in fns for n in ast.walk(f) if isinstance(n, ast.Name)} - fn_names))
        for gname in names:
            v = self.globals.get(gname, None)
            if gname in self.globals and inlinable(v):
                consts.append(ast.parse(f"{gname} = {inlinable(v)}").body[0])
            elif gname in self.globals:
                known[gname] = describe(v)
        if not hasattr(ast, "unparse"):
            return self.no(name, sig, "needs Python 3.9+")
        import copy  # copies keep the source's lines and columns, for the errors (ast.dump, the key, leaves them out)
        target = copy.deepcopy(self.defs[name])
        for a, t in zip(target.args.args, sig):
            a.annotation = ast.parse(t, mode="eval").body
        others = [copy.deepcopy(f) for f in fns if f.name != name]
        for f in [target] + others:
            f.decorator_list = []
        mod = ast.Module(body=list(self.imports) + consts + [target] + others, type_ignores=[])
        flintc = compiler()
        key = launch._sha1(ast.dump(mod) + repr(sorted(known.items())) + runtime_hash())
        modname = f"flx_{key}"
        import sysconfig
        so = os.path.join(launch.CACHE, modname + (sysconfig.get_config_var("EXT_SUFFIX") or ".so"))
        failed = os.path.join(launch.CACHE, modname + ".unsupported")
        def fail(line, col, msg):  # the cached line is relative to the def, which may sit elsewhere in this file
            if line == "":
                return self.no(name, sig, msg)
            line = int(line) + self.defs[name].lineno
            return self.no(name, sig, f"line {line}: {msg}", [line, int(col) if col else None])
        if os.path.exists(failed):  # same code, same Flint: it failed last time, so skip straight to Python
            with open(failed) as f:
                line, col, msg = (f.read().split("\t", 2) + ["", ""])[:3]
            return fail(line, col, msg)
        try:
            if not os.path.exists(so):
                so = flintc.build_ext(flintc.ext_cpp(mod, modname, [name], known), modname)
        except flintc.FlintError as e:
            line = str(e.line - target.lineno) if e.line else ""
            os.makedirs(launch.CACHE, exist_ok=True)
            with open(failed, "w") as f:
                f.write(f"{line}\t{e.col if e.line else ''}\t{e.msg}")
            return fail(line, e.col if e.line else "", e.msg)
        except Exception as e:  # noqa: BLE001 - a compiler or backend bug must not break the program
            why = self.internal(name, sig, e)
            import subprocess  # here, not at the top: a cached run never needs it
            if isinstance(e, (OSError, subprocess.SubprocessError)):
                return False
            # The same code fails the same way: remember it like a built extension, so it is not rebuilt every run.
            try:
                os.makedirs(flintc.CACHE, exist_ok=True)
                with open(failed, "w") as f:
                    f.write(f"\t\t{why}")
            except OSError:
                pass
            return self.no(name, sig, why)
        return so

    def no(self, name, sig, why, at=None):
        self.report[(name, sig)] = "python: " + why
        if at:
            self.where[(name, sig)] = at
        return None

    def internal(self, name, sig, e):
        """A Flint bug met compiling `name`: it runs in Python. Returns the reason, as reported."""
        why = f"internal error: {type(e).__name__}: {(str(e).splitlines() or [''])[0]}"
        # Unlike an unsupported construct, this is Flint's fault: say so even without FLINT_REPORT.
        warn_once(f"flint: internal error compiling {name}(); it runs in Python (please report it: "
                  f"https://github.com/okarin1511/flintlang/issues)\n  {why[len('internal error: '):]}",
                  why, self.at(name), name)
        self.no(name, sig, why)
        return why

    def location(self, name, sig=None):
        """(line, column) of what kept `name` (with `sig`) in Python: the construct, else the def (or the loop)."""
        at = self.where.get((name, sig))
        if at:
            return at
        d = self.defs.get(name)
        return [d.lineno, d.col_offset + 1] if d is not None and getattr(d, "lineno", None) else None

    def at(self, name, sig=None):
        """location() as `file:line:col`."""
        from flintlang import reasons
        return reasons.at(self.path, *(self.location(name, sig) or []), start=self.cwd)

    def python_impl(self, name, fn):
        """The function to run in CPython: `fn`, or with its loops outlined (see outline.py)."""
        impl = self.py_impls.get(name)
        if impl is not None:
            return impl
        impl = self.py_impls[name] = self.plain_fns[name] = fn
        if not self.outlining or name not in self.originals:
            return impl
        try:
            return self.outlined(name, fn)
        except Exception as e:  # noqa: BLE001 - a Flint bug must not break the program: run `fn` as it is
            self.internal(name, (), e)
            return impl

    def outlined(self, name, fn):
        import copy
        from flintlang import outline
        node = copy.deepcopy(self.originals[name])
        loops = outline.outline(node)
        if not loops:
            return fn
        for f, line in loops:
            self.defs[f.name] = f
            self.loops[f.name] = (name, line)
            ns = {}
            exec(compile(ast.Module(body=[f], type_ignores=[]), self.path, "exec"), self.globals, ns)
            self.globals[f.name] = self.wrap(ns[f.name], f.name)
        node.decorator_list = []
        ns = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), self.path, "exec"), self.globals, ns)
        new = ns[name]
        new.__defaults__, new.__kwdefaults__ = fn.__defaults__, fn.__kwdefaults__  # the same default objects
        impl = self.py_impls[name] = new
        return impl

    def wrap(self, fn, name):
        cache = {}    # signature -> native function, or None to run in Python
        trials = {}   # signature -> [calls, native seconds, Python seconds] while that is being measured
        hybrid = self
        orig = fn
        python_calls = [0]
        depth = [0]
        fast = [None, (), None]  # the one native function for scalar arguments, its inlined globals, its signature
        fast_off = [False]       # a call's arguments did not fit it once: every call takes the full path

        def py():
            return hybrid.python_impl(name, orig) if hybrid.outlining else orig

        def timed(args, kw):
            """The Python version, timed for the report: its own time, without the time of the other wrapped
            functions and the native code it calls (a recursive call counts in its outermost one)."""
            if depth[0]:
                return py()(*args, **kw)
            depth[0] = 1
            outer, hybrid.inner = hybrid.inner, 0.0
            nat, t = hybrid.native_time, perf_counter()
            try:
                return py()(*args, **kw)
            finally:
                took = perf_counter() - t
                depth[0] = 0
                own = took - hybrid.inner - (hybrid.native_time - nat)
                hybrid.py_time[name] = hybrid.py_time.get(name, 0.0) + max(own, 0.0)
                hybrid.inner = outer + took

        def call(*args, **kw):
            impl = fast[0]
            if impl is not None and not kw:
                # The common case, kept short: the native function checks and converts its arguments itself,
                # and turns away any that do not fit its signature exactly (see settle()).
                g = hybrid.globals
                for n, v in fast[1]:
                    if g.get(n, fast) is not v:
                        fast[0] = None  # a global it inlined was rebound: the full path compiles again
                        return call(*args)
                try:
                    return impl(*args)
                except RuntimeError as e:
                    why = str(e)
                    if not why.startswith("__flint_fallback__"):
                        raise
                if why.startswith(("__flint_fallback__: argument ", "__flint_fallback__: wrong number")):
                    fast[0], fast_off[0] = None, True  # other types: from now on every call finds its signature
                    return call(*args)
                return fell_back(fast[2], args, why)
            if name in hybrid.retired or kw:
                return timed(args, kw) if TIMED else py()(*args, **kw)
            t0 = perf_counter() if trials else 0.0
            sig = tuple(map(type_sig, args))
            if None in sig:
                if EXPLAIN:
                    i = sig.index(None)
                    shown = tuple(s or "?" for s in sig)
                    if (name, shown) not in hybrid.report:
                        hybrid.report[(name, shown)] = f"python: argument {i + 1} is {unsupported_value(args[i])}"
                return python(args, 256)
            impl = cache.get(sig, False)
            if impl:
                deps = hybrid.deps.get((name, sig))
                if deps and any(hybrid.globals.get(n, deps) is not v for n, v in deps):
                    impl = False  # a global it inlined was rebound: compile again for the new value
            if impl is False:
                try:
                    impl = hybrid.compile(name, sig)
                except Exception as e:  # noqa: BLE001 - a Flint bug must not break the program
                    impl = hybrid.internal(name, sig, e) and None
                cache[sig] = impl
                if impl is not None and hybrid.adaptive and hybrid.may_measure(name):
                    trials[sig] = [0, [], []]
                    t0 = perf_counter()
            if impl is None:
                return python(args, RETIRE)
            trial = trials.get(sig) if trials else None
            if trial is None:
                out = native(impl, sig, args)
                if not fast_off[0]:
                    settle(impl, sig)
                return out
            return measure(impl, sig, args, trial, t0)

        def measure(impl, sig, args, trial, t0):
            """One call of a native function on trial against its Python version, each timed whole: a native
            call from the wrapper's start (the arguments' types, their conversion and back, the native code),
            a Python call as the function as written, which is what callers reach once it is dropped."""
            n = trial[0]
            trial[0] = n + 1
            nat, pyt = trial[1], trial[2]
            if n == 0 or n % 2 == 1 or hybrid.stdin_data is not None:  # native (after stdin is read: always)
                out = native(impl, sig, args)
                took = perf_counter() - t0
                if n == 0:
                    return out  # the first call pays once for what later calls reuse (a long str's copy, ...)
                nat.append(took)
                if n == 1 and took > CHEAP or hybrid.stdin_data is not None:
                    del trials[sig]  # it has work to do, or it read the stdin: native from now on
                    return out
            else:
                t1 = perf_counter()
                out = orig(*args)  # as written: what python3 runs, without native loops outlined from it
                pyt.append(perf_counter() - t1)
                if sum(pyt) > WINS * sum(nat):
                    del trials[sig]  # native code is plainly faster: no need to keep paying for Python calls
                    return out
            if len(pyt) == SAMPLES and len(nat) == SAMPLES:
                del trials[sig]
                nat_s, py_s = sorted(nat)[SAMPLES // 2], sorted(pyt)[SAMPLES // 2]
                if nat_s * MARGIN > py_s:
                    cache[sig] = None  # the wrapper and the arguments' conversion cost about what native code saves
                    hybrid.report[(name, sig)] = ("python: a native call costs more than it saves "
                                                  f"({nat_s * 1e6:.1f} us native, {py_s * 1e6:.1f} us in Python)")
            return out

        def settle(impl, sig):
            """Calls with scalar arguments skip the signature check once the native function is final: its own
            conversion turns away any argument that does not fit (another type, an int past 64 bits, a str with
            a lone surrogate) exactly where type_sig() would have picked another signature. Not while the
            native time still has to be counted (for remember_plain), or is reported (TIMED)."""
            if fast[0] is None and not TIMED and SCALAR.issuperset(sig) and hybrid.counted_enough():
                fast[0], fast[1], fast[2] = impl, tuple(hybrid.deps.get((name, sig), ())), sig

        def python(args, enough):
            python_calls[0] += 1
            if python_calls[0] >= enough and hybrid.adaptive and not any(cache.values()):
                hybrid.retire(name, call)
            return timed(args, {}) if TIMED else py()(*args)

        def native(impl, sig, args):
            t = perf_counter()
            try:
                return impl(*args)
            except RuntimeError as e:
                why = str(e)
                if not why.startswith("__flint_fallback__"):
                    raise
            finally:
                hybrid.native_time += perf_counter() - t
            return fell_back(sig, args, why)

        def fell_back(sig, args, why):
            hybrid.replay_stdin()
            why = why.partition(": ")[2] or "unknown"
            hybrid.report[(name, sig)] = f"native, but a call fell back to python ({why})"
            return timed(args, {}) if TIMED else py()(*args)

        call.__name__ = name
        call.__wrapped__ = fn
        return call

    def counted_enough(self):
        """Whether the native time counted so far already keeps the next run hybrid (see remember_plain), so
        native calls no longer need timing. Library code (@jit) never needs it."""
        if self.started is None:
            return True
        return self.native_time * PAYOFF >= self.started - launch.T0

    def may_measure(self, name):
        """Whether calls of `name` may alternate between native and Python code to time both: not when
        the function is recursive, since its Python version would time calls of its own native version."""
        return not any(name in called_names(f) for f in self.closure(name))

    def retire(self, name, wrapper):
        """`name` has only run in Python so far, often enough: from now on its wrapper only passes calls
        on, and where nothing can tell, callers reach the Python function directly. A loop outlined from
        a function that runs in Python goes back inside it once all of that function's loops are retired."""
        self.retired.add(name)
        if name not in self.escapes and self.globals.get(name) is wrapper and not TIMED:  # timed: through the wrapper
            # Only ever called by name (never stored, passed or compared), so rebinding it is invisible.
            self.globals[name] = self.python_impl(name, wrapper.__wrapped__) if self.outlining else wrapper.__wrapped__
        parent = self.loops.get(name, (None,))[0]
        if parent in self.plain_fns and all(n in self.retired for n, (p, _) in self.loops.items() if p == parent):
            outlined = self.py_impls.get(parent)
            self.py_impls[parent] = self.plain_fns[parent]
            if outlined is not None and self.globals.get(parent) is outlined:
                self.globals[parent] = self.plain_fns[parent]


_modules = {}


def jit(fn):
    """Decorator for library code: fn compiles natively on its first call for each argument
    signature, and runs as plain Python whenever it cannot (same rules as `flint run`)."""
    mod = sys.modules[fn.__module__]
    h = _modules.get(mod.__name__)
    if h is None:
        import inspect
        path = inspect.getsourcefile(fn)
        import tokenize
        with tokenize.open(path) as f:
            h = _modules[mod.__name__] = Hybrid(path, ast.parse(f.read(), filename=path))
        h.globals = mod.__dict__
    return h.wrap(fn, fn.__name__)


def jit_report():
    """{(module, function, signature): 'native' or 'python: <why>'} for every jit call so far."""
    return {(m, name, sig): how for m, h in _modules.items() for (name, sig), how in h.report.items()}


def main(argv, done=None):
    """Runs the program at argv[0] in hybrid mode; `done(h)`, if given, gets the Hybrid object when it ends."""
    path = os.path.abspath(argv[0])  # CPython runs a script under its absolute path (tracebacks, __file__)
    if REPORT and os.environ.get("FLINT_RERUN_WHY"):
        from flintlang import reasons
        if reasons.machine():
            reasons.emit("rerun", os.environ["FLINT_RERUN_WHY"], at=reasons.at(path, start=os.getcwd()))
        else:
            sys.stderr.write(f"flint: the native build stopped before any output ({os.environ['FLINT_RERUN_WHY']}); "
                             "running it in Python instead\n")
    with open(path, "rb") as f:  # bytes: decoded as Python decodes source, whatever the locale's encoding
        src = f.read()
    try:
        tree = ast.parse(src, filename=path)
    except SyntaxError:
        tree = None
    if tree is None:
        return launch.run_plain(path, argv)  # which reports the SyntaxError as python3 does
    h = Hybrid(path, tree)
    g = main_module(path).__dict__
    h.globals = g
    h.outlining = os.environ.get("FLINT_OUTLINE", "1") != "0"
    h.adaptive = os.environ.get("FLINT_ADAPT", "1") != "0"
    loops = []
    if h.outlining:
        from flintlang import outline
        try:
            loops = outline.outline_module(tree)  # the program's own loops, as calls of synthetic functions
        except Exception as e:  # noqa: BLE001 - a Flint bug must not break the program: run it as written
            h.internal("<module>", (), e)
            tree = ast.parse(src, filename=path)
    body = []
    for s in tree.body:
        body.append(s)
        if isinstance(s, ast.FunctionDef) and has_loop(s) and not s.decorator_list:
            body.append(ast.parse(f"{s.name} = __flint_wrap__({s.name}, {s.name!r})").body[0])
    run_tree = ast.fix_missing_locations(ast.Module(body=body, type_ignores=[]))

    def make_code():
        try:
            for f, line in loops:
                h.defs[f.name] = f
                h.loops[f.name] = ("<module>", line)
                ns = {}
                exec(compile(ast.Module(body=[f], type_ignores=[]), path, "exec"), g, ns)
                g[f.name] = h.wrap(ns[f.name], f.name)
            code = compile(run_tree, path, "exec")
            h.started = perf_counter()
            return code
        except SyntaxError:
            pass
        return compile(src, path, "exec", dont_inherit=True)  # raises it as Python does, from the program as written
    builtins.__flint_wrap__ = h.wrap
    builtins.__flint_stdin__ = h.stdin
    sys.argv = list(argv)  # argv[0] as given, as CPython leaves it
    sys.path.insert(0, os.path.dirname(os.path.abspath(path)))
    try:
        exec_main(make_code, sys.modules["__main__"])
    finally:
        if done is not None:
            done(h)
        remember_plain(h, path, argv[1:])
        if REPORT_JSON:
            write_json_report(h, path)
        if REPORT and not machine_report(h, path):
            for (name, sig), how in sorted(h.report.items()):
                if name in h.loops:
                    fn, line = h.loops[name]
                    sys.stderr.write(f"flint: {fn}: loop at line {line} ({', '.join(sig)}) -> {how}\n")
                else:
                    sys.stderr.write(f"flint: {name}({', '.join(sig)}) -> {how}\n")


def remember_plain(h, path, args):
    """Whether the next run with the same arguments can skip hybrid mode (see launch.py): plain CPython if
    no function ran natively, or the native calls took so little time that even at PAYOFF times faster than
    Python they saved less than hybrid's setup cost; else forget any such marker. A native binary that
    restarted in CPython is remembered too, so the next run starts in CPython."""
    memo = run_memo(path)
    took = perf_counter() - launch.T0
    if os.environ.get("FLINT_RERUN_WHY"):
        rerun = plain_marker(memo, args, "rerun")
        if os.environ.get("FLINT_RERUN_REMEMBERED"):
            launch.on_probation(rerun)
        else:
            launch.remember(rerun, took, os.environ["FLINT_RERUN_WHY"])
    marker = plain_marker(memo, args)
    native = any(how.startswith("native") for how in h.report.values())
    setup = (h.started or launch.T0) - launch.T0
    if native and h.native_time * PAYOFF >= setup:
        try:
            os.remove(marker)
        except OSError:
            pass
    else:
        launch.remember(marker, took)


def unit(h, name):
    """What the report calls a function: its name, `f:L12` for the loop at line 12 of f, `<module>:L5` at module level."""
    if name in h.loops:
        fn, line = h.loops[name]
        return f"{fn}:L{line}"
    return name


def machine_report(h, path):
    """FLINT_REPORT as JSON lines, when stderr is not a terminal (or FLINT_FORMAT=json): one line per reason that
    kept code in CPython, hottest first, leaving out code whose Python calls took under COLD_SHARE of the run (or
    COLD_SECONDS), then a summary line with what ran natively. False if the text report is wanted instead."""
    from flintlang import reasons
    if not reasons.machine():
        return False
    wall = perf_counter() - launch.T0
    native, rows, seen, cold = [], [], set(), 0
    for (name, sig), how in sorted(h.report.items()):
        u = unit(h, name)
        if how == "native":
            if u not in native:
                native.append(u)
            continue
        key = (u, reasons.code(how), reasons.bare(how))
        if key in seen:
            continue
        seen.add(key)
        s = h.py_time.get(name, 0.0)
        if not how.startswith("native, but") and (s < COLD_SECONDS or s < COLD_SHARE * wall):
            cold += 1
            continue
        rows.append((s, u, name, sig, how))
    out = []
    for s, u, name, sig, how in sorted(rows, key=lambda r: -r[0]):
        out.append(reasons.record("fallback", how, at=h.at(name, sig), fn=u, s=round(s, 3)))
    summary = {"flint": "run", "native": native}
    if cold:
        summary["cold"] = cold
    sys.stderr.write("".join(reasons.line(d) for d in out + [summary]))
    return True


def write_json_report(h, path):
    """One JSON line: why the program is not running as one native binary, and each function's outcome."""
    from flintlang import reasons
    hybrid_why = None
    try:
        with open(run_memo(path)) as f:
            how, _, what = f.read().partition("\t")
        hybrid_why = what.partition("\t")[0] if how == "hybrid" else None
    except OSError:
        pass
    funcs = []
    for (name, sig), how in sorted(h.report.items()):
        fn, line = h.loops.get(name, (name, None))
        e = {"function": fn, "loop_line": line, "sig": list(sig), "how": how}
        if how != "native":
            e["code"], e["at"] = reasons.code(how), h.location(name, sig)
        if TIMED:
            e["py_s"] = round(h.py_time.get(name, 0.0), 4)
        funcs.append(e)
    import json
    rerun_why = os.environ.get("FLINT_RERUN_WHY")
    entry = {"rerun_why": rerun_why, "hybrid_why": hybrid_why, "functions": funcs}
    if rerun_why:
        entry["rerun_code"] = reasons.code(rerun_why)
    if hybrid_why:
        entry["hybrid_code"] = reasons.code(hybrid_why)
    try:
        with open(REPORT_JSON, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError as e:
        sys.stderr.write(f"flint: cannot write FLINT_REPORT_JSON ({e})\n")


if __name__ == "__main__":
    main(sys.argv[1:])
