"""`flint advise`: runs a program as `flint run` does, then says how to rewrite its hot Python code so it compiles.

    flint advise [--json] [-o FILE] app.py [args]

The program runs in hybrid mode under cProfile, with its own stdin, stdout, args and exit status. Afterwards,
each piece of loop-bearing code that stayed in CPython (a top-level function, a loop outlined from one, a class
method, a nested function, the module body) is ranked by the time spent in its own Python code (with the
builtins and loop-free helpers it calls, but not native code or library code reached through other loops).
The cold ones are skipped. For each hot one: where it is, the exact reason Flint gave, its code and the rewrite
recipe for it, from reasons.py. The advice goes to stderr (or FILE): as text on a terminal (or FLINT_FORMAT=text),
else as JSON lines (see reasons.py), or as one JSON object with --json.

Every recipe keeps the program's output identical. Where a rewrite could change it, the recipe says when it
is safe, or says to leave the code alone.
"""
import ast
import os
import re
import sys
from time import perf_counter

from flintlang import reasons

HERE = os.path.dirname(os.path.abspath(__file__))
COLD_SHARE = 0.03   # code under this share of the run's time, or COLD_SECONDS, is not worth a rewrite
COLD_SECONDS = 0.002
TOP = 8             # the most items reported

# What "convert library results to plain types" means for the libraries agents use most.
LIBRARY_HINTS = {
    "csv": "csv rows: `rows = [list(r) for r in csv.reader(f)]` (list[list[str]]) before the loop; DictReader "
           "rows: `[dict(r) for r in reader]`",
    "re": "re: call the regex outside the loop, or in a helper, and pass `m.group(1)` / `pattern.findall(s)` "
          "results (str, list[str])",
    "json": "json: pass the lists and dicts json.load gives, not a value that mixes types in one list or dict",
    "pathlib": "pathlib: pass `str(p)` or the file's text, not the Path",
    "argparse": "argparse: pass `args.x` values, not the Namespace",
    "datetime": "datetime: pass ints (`d.toordinal()`, a timestamp) or ISO strings, and convert back after",
    "decimal": "Decimal: leave the money arithmetic in CPython; Decimal results are not floats",
    "fractions": "Fraction: leave it in CPython; it is exact only there",
    "numpy": "numpy: `arr.tolist()` in, `np.array(...)` back out, only for scalar float64/int64 arithmetic",
}


def recipe(reason, libraries=()):
    """(code, fix) for a fallback reason, as Flint reports it ("python: line 12: ..." or bare), from reasons.py.
    `libraries`, the CPython-only modules the program imports, adds what converting their values means."""
    r = reasons.classify(reason)
    hints = [LIBRARY_HINTS[m] for m in libraries if m in LIBRARY_HINTS]
    if r.code == "F-PY-VALUE" and hints:
        return r.code, r.fix + " For this program: " + "; ".join(hints) + "."
    return r.code, r.fix


bare = reasons.bare


# ---------- the program's loop-bearing code

LOOPS = (ast.For, ast.While, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def has_loop(n):
    return any(isinstance(x, LOOPS) for x in ast.walk(n))


def first_line(f):
    return min([f.lineno] + [d.lineno for d in f.decorator_list])


def units(tree):
    """{(code name, first line): unit} for the loop-bearing code hybrid mode could leave in CPython."""
    out = {}
    fdefs = (ast.FunctionDef, ast.AsyncFunctionDef)

    def add(node, kind, name, why=None):
        out[(node.name, first_line(node))] = {"kind": kind, "name": name, "line": node.lineno,
                                              "col": node.col_offset + 1, "why": why,
                                              "decorated": bool(node.decorator_list)}
    for s in tree.body:
        if isinstance(s, ast.ClassDef):
            for m in s.body:
                if isinstance(m, fdefs) and has_loop(m):
                    add(m, "method", f"{s.name}.{m.name}", "a class method: hybrid mode compiles top-level functions only")
        elif isinstance(s, fdefs):
            if has_loop(s):
                add(s, "function", s.name, "async functions are not in Flint v0" if isinstance(s, ast.AsyncFunctionDef) else None)
            for n in ast.walk(s):
                if n is not s and isinstance(n, fdefs) and has_loop(n):
                    add(n, "nested", f"{s.name}.{n.name}", "nested functions are not compiled in hybrid mode")
    loop_lines = [s.lineno for s in tree.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                                                    ast.Import, ast.ImportFrom)) and has_loop(s)]
    if loop_lines:
        out[("<module>", 0)] = {"kind": "module", "name": "module level", "line": loop_lines[0], "col": 1,
                                "why": "a module-level loop that cannot be moved out of the module body"}
    return out


def attribute(stats, path, unit_of):
    """Seconds of each unit's own Python code: its own bytecode plus, split by caller, the time of the builtins,
    loop-free helpers and comprehensions it calls. Frames of Flint itself (the wrappers around native calls,
    the compiler) are attributed to nobody, and neither is code reached only from them."""
    mass = {}

    def owners(fn, seen):
        if fn in mass:
            return mass[fn]
        u = unit_of(fn)
        if u is not None:
            mass[fn] = {u: 1.0}
            return mass[fn]
        if fn[0].startswith(HERE + os.sep) or fn in seen or fn not in stats:
            return {}
        seen = seen | {fn}
        callers = stats[fn][4]
        total = sum(c[2] for c in callers.values()) or sum(c[1] for c in callers.values()) or 1
        out = {}
        for caller, c in callers.items():
            w = (c[2] if any(x[2] for x in callers.values()) else c[1]) / total
            for k, v in owners(caller, seen).items():
                out[k] = out.get(k, 0.0) + w * v
        mass[fn] = out
        return out
    secs = {}
    for fn, st in stats.items():
        for k, v in owners(fn, frozenset()).items():
            secs[k] = secs.get(k, 0.0) + st[2] * v
    return secs


def collect(h, path, tree, stats, libraries=()):
    """The ranked items: [{location, unit, fn, kind, seconds, share, reasons: [{reason, code, fix, at}]}]. A share is
    of the time the program's own code took: in CPython plus in native code, leaving out compiling. `fn` names the
    code as the JSON lines do: `f`, `C.m`, `f.g`, `f:L12` (a loop at line 12 of f), `<module>`."""
    us = units(tree)
    rel = os.path.relpath(path) if not os.path.relpath(path).startswith("..") else path
    by_fn = {}
    for (name, sig), how in h.report.items():
        by_fn.setdefault(name, []).append((how, h.location(name, sig)))

    def unit_of(fn):
        if os.path.abspath(fn[0]) != path:
            return None
        if fn[2] in h.loops:
            return ("loop", fn[2])
        if fn[2] == "<module>":
            return ("unit", ("<module>", 0)) if ("<module>", 0) in us else None
        key = (fn[2], fn[1])
        return ("unit", key) if key in us else None
    secs = attribute(stats, path, unit_of)
    items = []
    for u, s in secs.items():
        if u[0] == "loop":
            parent, line = h.loops[u[1]]
            hows = by_fn.get(u[1], [])
            label = f"{'module level' if parent == '<module>' else parent + '()'}: loop at line {line}"
            item = {"location": f"{rel}:{line}", "line": line, "unit": label, "fn": f"{parent}:L{line}", "kind": "loop"}
            here = h.location(u[1])
        else:
            info = us[u[1]]
            here = [info["line"], info["col"]]
            if info["kind"] == "function":
                name = info["name"]
                hows = by_fn.get(name, [])
                if not hows:
                    hows = [(f"python: {name}() is decorated" if info["decorated"] else "python: called with keyword arguments",
                             None)]
                if info["why"]:
                    hows = [("python: " + info["why"], None)]
            else:
                hows = [("python: " + info["why"], None)]
                if info["kind"] == "module" and by_fn.get("<module>"):
                    hows = by_fn["<module>"] + hows
            label = info["name"] + ("()" if info["kind"] in ("function", "method", "nested") else "")
            item = {"location": f"{rel}:{info['line']}", "line": info["line"], "unit": label,
                    "fn": "<module>" if info["kind"] == "module" else info["name"], "kind": info["kind"]}
        found, seen = [], set()
        for how, where in hows:
            if how == "native" or bare(how) in seen:
                continue
            seen.add(bare(how))
            code, fix = recipe(how, libraries)
            found.append({"reason": re.sub(r"^python: ", "", how), "code": code, "fix": fix,
                          "at": reasons.at(path, *(where or here or []), start=h.cwd)})
        if not found:
            continue  # it ran natively; what Python time it shows is the timing of its trial calls
        item.update(seconds=s, reasons=found)
        items.append(item)
    base = sum(x["seconds"] for x in items) + h.native_time
    for x in items:
        x["share"] = round(x["seconds"] / base, 4) if base else 0.0
        x["seconds"] = round(x["seconds"], 4)
    items.sort(key=lambda x: -x["seconds"])
    return items


def whole_program(path, tree):
    """How the program as a whole compiles: {"status": "native" | "hybrid", "why", "libraries", ...}."""
    from flintlang import compiler
    libs = sorted({(a.name if isinstance(n, ast.Import) else n.module).split(".")[0]
                   for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) and not getattr(n, "level", 0)
                   for a in (n.names if isinstance(n, ast.Import) else [n])}
                  - compiler.MODULES - compiler.ANNOTATION_ONLY - {"js", "flintlang"})
    try:
        cpp = compiler.to_cpp(path)
    except compiler.FlintError as e:
        out = {"status": "hybrid", "why": f"line {e.line}: {e.msg}", "libraries": libs, "at": reasons.at(path, e.line, e.col)}
        if not libs:  # nothing else keeps it in CPython: this one fix could make the whole program native
            out["code"], out["fix"] = recipe(e.msg)
        return out
    except Exception as e:  # noqa: BLE001 - a compiler bug must not lose the advice on the functions
        return {"status": "hybrid", "why": f"internal error: {type(e).__name__}: {e}", "libraries": libs}
    if cpp.startswith('#include "flint_py.h"'):
        return {"status": "hybrid", "why": "imports " + ", ".join(libs or ["a Python library"]), "libraries": libs}
    return {"status": "native", "why": "", "libraries": []}


def text_report(r):
    out = [f"flint advise: {r['program']} ran {r['wall_s']:.3f}s: {r['python_s']:.3f}s in loop-bearing code that "
           f"stayed in CPython, {r['native_s']:.3f}s in native code (the rest: startup, compiling, libraries)."]
    w = r["whole"]
    if w["status"] == "native":
        out.append("program: compiles whole to one native binary (`flint run` runs it natively). Nothing to rewrite.")
        return "\n".join(out) + "\n"
    if w.get("fix"):
        out.append(f"program: hybrid, only because of: {w['why']} [{w['code']}]")
        out.append(f"   fix: {w['fix']}")
    elif w["libraries"]:
        out.append(f"program: hybrid (imports {', '.join(w['libraries'])}): each function compiles on its own when "
                   "library values stay out of it.")
    else:
        out.append(f"program: hybrid ({w['why']})")
    if not r["items"]:
        out.append("hot code: none. Nothing that stayed in CPython costs measurable time; leave the program as it is.")
    for i, it in enumerate(r["items"], 1):
        out.append(f"{i}. {it['location']} {it['unit']}: {it['seconds']:.3f}s ({100 * it['share']:.0f}%)")
        for x in it["reasons"]:
            out.append(f"   why: {x['reason']} [{x['code']}]")
            out.append(f"   fix: {x['fix']}")
    if r["cold"]:
        out.append(f"cold, skipped: {r['cold']} more ({r['cold_s']:.3f}s together).")
    if r["items"] or w.get("fix"):
        out.append("Apply the fixes to these spots only, keep the output byte-identical (run before and after and "
                   "compare), then rerun `flint advise` to check.")
    return "\n".join(out) + "\n"


def json_lines(r):
    """The advice as JSON lines (see reasons.py): a summary, then the one fix that would make the whole program
    native (when there is one), then each reason that keeps hot code in CPython, hottest first."""
    w = r["whole"]
    head = {"flint": "advise", "prog": r["program"], "s": round(r["wall_s"], 3), "py": round(r["python_s"], 3),
            "nat": round(r["native_s"], 3), "whole": w["status"]}
    if w.get("libraries"):
        head["libs"] = w["libraries"]
    if r["cold"]:
        head["cold"] = r["cold"]
    out = [head]
    if w.get("fix"):
        out.append(reasons.record("whole", w["why"], at=w.get("at"), fix=w["fix"]))
    for it in r["items"]:
        for x in it["reasons"]:
            out.append(reasons.record("hot", x["reason"], at=x["at"], fn=it["fn"], s=round(it["seconds"], 3),
                                      pct=round(100 * it["share"]), fix=x["fix"]))
    return "".join(reasons.line(d) for d in out)


def parse(argv):
    opts = {"json": False, "out": None}
    i = 0
    while i < len(argv) and argv[i].startswith("-"):
        if argv[i] == "--json":
            opts["json"] = True
        elif argv[i] in ("-o", "--out") and i + 1 < len(argv):
            i += 1
            opts["out"] = argv[i]
        else:
            return None, None
        i += 1
    if i >= len(argv):
        return None, None
    return opts, argv[i:]


def main(argv):
    opts, prog = parse(argv)
    if opts is None:
        sys.stderr.write("usage: flint advise [--json] [-o FILE] app.py [args]\n")
        return 2
    import cProfile
    import json
    import pstats
    from flintlang import hybrid
    path = os.path.abspath(prog[0])
    try:
        with open(path, "rb") as f:
            tree = ast.parse(f.read(), filename=path)
    except (OSError, SyntaxError, ValueError):
        from flintlang import launch
        launch.run_plain(path, prog)  # CPython reports it as python3 would
        return 1
    whole = whole_program(path, tree)
    hybrid.EXPLAIN = True
    prof = cProfile.Profile()
    state = {}

    def done(h):
        prof.disable()
        state["h"], state["wall"] = h, perf_counter() - state["t0"]
    code = 0
    try:
        state["t0"] = perf_counter()
        prof.enable()
        hybrid.main(prog, done=done)
    except SystemExit as e:
        code = e.code
    finally:
        prof.disable()
        sys.stdout.flush()
        if "h" in state:
            stats = pstats.Stats(prof).stats
            items = collect(state["h"], path, tree, stats, whole["libraries"])
            hot = [x for x in items if x["share"] >= COLD_SHARE and x["seconds"] >= COLD_SECONDS][:TOP]
            cold = items[len(hot):]
            report = {"program": os.path.relpath(path) if not os.path.relpath(path).startswith("..") else path,
                      "args": prog[1:], "wall_s": round(state["wall"], 4),
                      "python_s": round(sum(x["seconds"] for x in items), 4),
                      "native_s": round(state["h"].native_time, 4), "whole": whole, "items": hot,
                      "cold": len(cold), "cold_s": round(sum(x["seconds"] for x in cold), 4)}
            if whole["status"] == "native":
                report["items"], report["cold"], report["cold_s"] = [], 0, 0.0
            text = json.dumps(report) + "\n" if opts["json"] else json_lines(report) if reasons.machine() \
                else text_report(report)
            if opts["out"]:
                with open(opts["out"], "w") as f:
                    f.write(text)
            else:
                sys.stderr.write(text)
    return code
