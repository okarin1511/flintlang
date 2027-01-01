"""Flint's vocabulary: a stable code for every reason it gives that code does not run natively.

Every reason Flint reports (a FlintError from the compiler, a fallback in hybrid mode, a native run that restarts
in CPython, a construct `flint advise` finds) is a message written for a person. `classify(message)` gives it a
code from REASONS, so a program reading Flint's output can act on the code and its `fix` instead of parsing
English. The codes are stable: a code is never renamed or reused for another meaning, only added.

REASONS is ordered: the first pattern that matches the message wins (tests check that each entry's example
message gets its own code, and that every message Flint can produce gets one other than F-OTHER).

Machine output. When nobody is watching (stderr is not a terminal, or FLINT_FORMAT=json), `flint run`, `build`,
`emit` and `advise` write each diagnostic as one compact JSON line on stderr instead of text:

    {"flint":"fallback","code":"F-INHERIT","at":"app.py:17:1","fn":"Parser","why":"...","fix":"..."}

Every such line starts with `{"flint":`, which no program output is mistaken for unless the program prints that
itself; FLINT_REPORT_JSON=path keeps Flint's run report out of stderr entirely. Diagnostics appear only where
the text ones do (FLINT_REPORT=1, a compile error, advise, a Flint bug), so a program's own stdout and stderr
are exactly python3's. A code's `fix` is written once per run: later lines with the same code leave it out.
FLINT_FORMAT=text keeps the text.
"""
import json
import os
import re
import sys
from collections import namedtuple

# code; pattern on the message; what the code means, in a few words; fix: what to do about it, the rewrite recipe
# `flint advise` gives (it keeps the output identical); example: a message Flint gives for it.
Reason = namedtuple("Reason", "code pattern what fix example")


R = Reason
REASONS = [
    # ----- Flint itself, not the code
    R("F-QUICK-CALL", r"costs more than it saves", "a native call costs more than it saves",
      "The function is too small for a native call to pay off; make the loop that calls it native instead "
      "(fix what keeps the caller in CPython), and this function compiles inside it.",
      "a native call costs more than it saves (11.5 us native, 1.2 us in Python)"),
    R("F-INTERNAL", r"internal error|backend rejected|^internal: ", "a Flint bug",
      "A Flint bug, not your code: leave it, and report it at https://github.com/okarin1511/flintlang/issues.",
      "internal error: KeyError: 'x'"),
    R("F-NO-HEADERS", r"development headers", "this Python has no Python.h",
      "Run with a Python that has Python.h (python.org, Homebrew or uv); the code needs no change.",
      "this Python has no development headers (Python.h)"),
    R("F-NO-CXX", r"C\+\+ compiler failed without judging", "the C++ compiler could not run",
      "Check that clang++ or g++ runs (FLINT_CXX picks it) and that TMPDIR and the disk are writable; the code "
      "needs no change.",
      "the C++ compiler failed without judging the code (exit -9): "),
    R("F-OLD-PYTHON", r"needs Python 3\.9", "Python older than 3.9",
      "Run with Python 3.9 or later; the code needs no change.",
      "needs Python 3.9+"),
    R("F-NO-FILE", r"can't open file", "the source file cannot be read",
      "Check the path; Flint compiles a readable .py file of UTF-8 text.",
      "flint: can't open file 'app.py': [Errno 2] No such file or directory"),
    R("F-SOURCE-ENCODING", r"can't decode file", "the source file cannot be decoded",
      "The file is not text in its declared encoding (UTF-8 by default, or the `# -*- coding: ... -*-` line); save it as valid text or fix its coding line.",
      "flint: can't decode file 'app.py': invalid or missing encoding declaration for 'app.py'"),

    # ----- values only CPython handles exactly (a native run that meets one restarts in CPython)
    R("F-ARG-VALUE", r"holds a value with no exact native form", "an argument with no exact native form",
      "Pass plain values of one type each (ints within 64 bits, text without lone surrogates); else leave it.",
      "argument 'xs' holds a value with no exact native form (text with a lone surrogate, mixed types, or an int "
      "past 64 bits)"),
    R("F-NONASCII-INT", r"\bint\(\) of non-ASCII", "int() of non-ASCII text",
      "Leave it: int() of non-ASCII text (Unicode digits, spaces) is exact only in CPython.",
      "int() of non-ASCII text"),
    R("F-NONASCII-FLOAT", r"\bfloat\(\) of non-ASCII", "float() of non-ASCII text",
      "Leave it: float() of non-ASCII text is exact only in CPython.",
      "float() of non-ASCII text"),
    R("F-NONASCII-STR", r"^str\.\S+\(\) of non-ASCII", "a str method Flint has only for ASCII",
      "Leave it: this str method on non-ASCII text is exact only in CPython.",
      "str.zfill() of non-ASCII text"),
    R("F-ENCODE", r"encode\('|decode\('|codec|unknown encoding|encoding problem|encode\(\)/decode\(\)", "an encoding other than UTF-8",
      "Use UTF-8 (`s.encode()`, `b.decode()`) where the bytes stay inside the program; text in other encodings "
      "is exact only in CPython, so leave it otherwise.",
      "str.encode('ascii') of non-ASCII text"),
    R("F-NONUTF8-ENV", r"encoding is not UTF-8", "Python's I/O encoding is not UTF-8",
      "Run with a UTF-8 locale (LANG=C.UTF-8, or PYTHONIOENCODING unset); the code needs no change.",
      "non-ASCII text where Python's I/O encoding is not UTF-8"),
    R("F-BAD-UTF8", r"not valid UTF-8", "input that is not valid UTF-8",
      "Leave it: text that is not valid UTF-8 is exact only in CPython (or read it as bytes, with mode 'rb').",
      "text on stdin that is not valid UTF-8"),
    R("F-SURROGATE", r"surrogate", "a str with a lone surrogate",
      "Leave it: text with lone surrogates is exact only in CPython.",
      "argument 1 is a str with a lone surrogate"),
    R("F-BIGINT", r"64 bits|outgrew|int too big", "an int past 64 bits",
      "Leave it: ints past 64 bits are exact only in CPython.",
      "an int outgrew 64 bits"),
    R("F-UNBOUND", r"read before it was assigned", "a variable read before it is assigned",
      "Assign the variable on every path before it is read (CPython raises NameError or UnboundLocalError there).",
      "a variable was read before it was assigned"),
    R("F-NAN", r"\bNaN\b", "a NaN compared, sorted or looked up",
      "Leave it: NaN in comparisons, sorting and `in` is exact only in CPython.",
      "sorting floats that include a NaN"),
    R("F-POW", r"negative exponent|negative int is a float|fractional power|pow\(\) of three",
      "a power whose result type depends on its values",
      "Write `a ** b` with a float base when the exponent may be negative (`float(a) ** b`), and pow(a, b, m) "
      "with a non-negative exponent; leave it if the type must follow the values.",
      "int ** negative int is a float"),
    R("F-SORT-TYPES", r"sort compared objects|sorting exceptions|sorting \S+ objects by", "sorting values Flint cannot order",
      "Sort by a key of plain values (`key=lambda o: (o.a, o.b)`) when that orders them the same; else leave it.",
      "a sort compared objects that cannot be compared"),
    R("F-EMPTY-SUM", r"sum\(\) of no items", "sum() of no floats is the int 0",
      "Give sum() a float start, `sum(xs, 0.0)`, only if printing 0.0 instead of 0 for an empty list is right; "
      "else leave it.",
      "sum() of no items is the int 0, not a float"),
    R("F-NO-REPR", r"no __repr__", "printing an object with no __repr__",
      "Leave it: an object without __repr__ prints its address, which only CPython knows.",
      "printing an object with no __repr__"),
    R("F-SET-ORDER", r"set would come back", "a set returned to Python in another order",
      "Return a sorted list (`sorted(s)`) if the caller only iterates it; else leave it.",
      "a set would come back to Python in a different order"),

    # ----- how the code is written: rewrite recipes
    R("F-ARITY", r"wrong number of arguments", "a call that leaves out defaulted arguments",
      "Pass every argument at each call of this function, including the ones that have defaults: native "
      "calls do not fill in defaults.",
      "wrong number of arguments"),
    R("F-PY-CONTAINER-ARG", r"passed to Python code is a copy", "a container handed to Python code",
      "Make the library call that gets the list, set or dict (`rng.shuffle(xs)`, `writer.writerow(row)`, "
      "`json.dumps(d)`, `obj.items = xs`) outside the hot function, in its caller or a loop-free helper, and "
      "pass the hot function what it needs: the shuffled list, the rows to write, as arguments or return values.",
      "a list[int] passed to Python code is a copy there, so a change on either side would be lost; this runs in "
      "CPython"),
    R("F-KWARGS", r"called with keyword arguments", "called with keyword arguments",
      "Call it with positional arguments at the hot call sites: `f(a, b)`, not `f(a, b=b)`.",
      "called with keyword arguments"),
    R("F-OPEN-KWARGS", r"^open\(\w+=", "open() with encoding=, newline= or errors=",
      "Open and read the file in a loop-free helper or in the caller, keeping the same open() arguments, and "
      "pass the text (or `f.read().splitlines()`-style lines, or csv rows as list[list[str]]) to the hot code.",
      "open(encoding=...) is not in Flint v0"),
    R("F-OPEN", r"open\(\) needs a literal mode|only works with open", "with, or open() with a computed mode",
      "Use `with open(path, 'r') as f:` with a literal mode; other `with` blocks go in a loop-free helper.",
      "with only works with open(...) in Flint v0"),
    R("F-MODULE-DUNDER", r"name __(file|doc|name)__ is not defined", "__file__ / __doc__ / __name__ in a function",
      "Read it once at module level into a str (`DOC = __doc__`, `HERE = os.path.dirname(os.path.abspath(__file__))`) "
      "and use that name in the function: module-level str globals reach native code.",
      "name __file__ is not defined"),
    R("F-LATE-IMPORT", r"name (os|re|json|time|random|argparse|pathlib|csv|datetime|itertools|functools) is not defined",
      "a module imported inside a function",
      "Move the import to the top of the module (standard library modules only: same behaviour).",
      "name os is not defined"),
    R("F-BUILTIN-VALUE", r"name (int|float|bool|str|list|dict|set|tuple) is not defined", "a builtin type used as a value",
      "A builtin type is used as a value (argparse `type=float`, `defaultdict(list)` with another factory, ...). "
      "Move that setup (argument parsing, building the structure) into a loop-free function, and pass its "
      "results to a separate function that holds the loop.",
      "name float is not defined"),
    R("F-UNDEFINED", r"^name \S+ is not defined", "a name Flint does not know",
      "Define the name at module level as an int, float, str, bool or tuple, or pass it in as an argument.",
      "name colors is not defined"),
    R("F-STAR-ARGS", r"\*args unpacking|unpacking in a call|\*\*kwargs|\*\* in dict literals", "*args, **kwargs or ** unpacking",
      "Write the arguments out: `f(xs[0], xs[1])` for `f(*xs)`, `main(sys.argv[1:])` with main taking the list. "
      "For `zip(*rows)`, index explicitly: "
      "`[[r[i] for r in rows] for i in range(min(len(r) for r in rows))] if rows else []` "
      "(lists, not tuples: wrap each in tuple() if the columns are printed, hashed or compared). "
      "For `{**a, **b}`: `d = dict(a)` then `d.update(b)`.",
      "*args unpacking is not in Flint v0"),
    R("F-NESTED-FN", r"nested function|closure|^Nonlocal", "a nested function",
      "Lift the nested def to module level and pass the variables it reads from the enclosing function as "
      "extra arguments; if it rebinds them (nonlocal), return the new values and assign them at the call site.",
      "nested functions are not in Flint v0"),
    R("F-GENERATOR", r"\byield\b|YieldFrom|generator", "a generator (yield)",
      "If every caller uses the whole generator right away and its body prints or writes nothing, build and "
      "return a list instead (`out.append(x)` for `yield x`). Otherwise leave it.",
      "YieldFrom expressions are not in Flint v0"),
    R("F-ASYNC", r"\basync\b|^Await", "async code",
      "Leave the async code; move CPU-heavy loops into plain top-level functions it calls.",
      "async functions are not in Flint v0"),
    R("F-WEB", r"--web builds|@export|^exported ", "something --web builds cannot have",
      "In a --web build, import no Python libraries, and annotate every parameter of an @export function.",
      "Python libraries are not available in --web builds"),
    R("F-DECORATOR", r"decorat", "a decorated function",
      "For @lru_cache/@cache on a function without side effects: drop the decorator and memoise in a dict that "
      "the hot caller creates and passes down (`memo: dict`), filling it the same way. For other decorators, "
      "move the loop into an undecorated helper that the decorated function calls.",
      "value() is decorated"),
    R("F-LAMBDA", r"lambda", "a lambda outside key= or map()",
      "Write the lambda's expression inline where it is called (or as a top-level def called by name); a "
      "lambda compiles only as the key= of sorted/min/max/.sort() or as map()'s function.",
      "lambda is only allowed as key= or as the function given to map()"),
    R("F-FN-VALUE", r"is a function; |argument \d+ is a (function|builtin_function_or_method|method)\b|"
                    r"used as a value|^cannot use \S+ as a value", "a function passed around as a value",
      "Call the function by name in the hot code instead of passing it around; if the caller chooses between "
      "several, pass a str or int that says which and branch on it.",
      "merge_sort is a function; Flint v0 only calls functions, it does not pass them around"),
    R("F-CLASS-VALUE", r"is a class; ", "a class used as a value",
      "Create instances with `Cls(...)` where they are needed; pass a str or int to choose between classes.",
      "Point is a class; Flint v0 only creates instances of it with Point(...)"),
    R("F-MULTI-INHERIT", r"multiple inheritance", "a class with more than one base",
      "Leave the classes: only single inheritance compiles natively. Move the hot loop into a top-level function "
      "over plain values (the fields it reads, as arguments) and call it from the method.",
      "multiple inheritance is not in Flint v0"),
    R("F-BUILTIN-BASE", r"inheritance from a builtin", "a class that inherits from a builtin type",
      "Hold the builtin value in an attribute (`self.items = []`) instead of inheriting from it, when nothing "
      "else relies on the object being one; else leave it.",
      "inheritance from a builtin type (list) is not in Flint v0"),
    R("F-METACLASS", r"metaclass", "a metaclass or class keyword argument",
      "Leave it: a metaclass or a class keyword (`class A(B, metaclass=M)`) runs in CPython.",
      "a metaclass or class keyword argument is not in Flint v0"),
    R("F-SUPER", r"super\(\)", "a super() form Flint lacks",
      "Call `super().method(...)` or `super().__init__(...)` directly in a method's own body (not in a lambda or "
      "comprehension, not as a value), once per __init__, as a statement of its own.",
      "super() other than super().method(...) in a method is not in Flint v0"),
    R("F-INHERIT", r"inheritance", "class inheritance",
      "Leave the classes. Move the hot loop into a top-level function over plain values (the fields it "
      "reads, as arguments) and call it from the method.",
      "class inheritance is not in Flint v0"),
    R("F-METHOD", r"^a class method", "a loop in a class method (hybrid mode)",
      "Move the loop out of the method into a top-level function that takes the fields it reads (`self.items`, "
      "`self.n`) as arguments and returns what it computes; the method calls it and assigns the results to self.",
      "a class method: hybrid mode compiles top-level functions only"),
    R("F-MODULE-LOOP", r"^a module-level loop", "a module-level loop that cannot be outlined",
      "Move the module-level code (the loop and the statements around it) into `def main():` and call `main()` "
      "where it was (under `if __name__ == \"__main__\":` if it was there). A variable that other functions read "
      "as a global must stay at module level, or be passed to them as an argument.",
      "a module-level loop that cannot be moved out of the module body"),
    R("F-COLLECTION-ARG", r"^argument \d+ is an? (Counter|defaultdict|OrderedDict|deque)\b", "a Counter, defaultdict or deque argument",
      "Pass plain types: `dict(c)` for a Counter or defaultdict, read with `.get(k, 0)` (or the default) instead "
      "of `c[k]`; for a deque, a list and a head index instead of popleft(). Only when the function does not "
      "print or compare the container itself, and does not change it.",
      "argument 1 is a Counter"),
    R("F-EMPTY-ARG", r"^argument \d+ is an empty", "an empty container argument",
      "No rewrite: an empty container has no element type, so that call runs in CPython; the calls that get "
      "items compile.",
      "argument 1 is an empty list"),
    R("F-CLASS-INIT", r"__init__ (sets|returns before|uses|does not set|should return)|has no attribute|"
                      r"both an attribute and", "attributes not all set by __init__",
      "Set every attribute in __init__, on every path, before anything else reads self (`self.cache = {}`, "
      "`self.best = 0`); attributes are the ones __init__ sets.",
      "Node.__init__ sets parent only on some paths"),
    R("F-NONE", r"\bNone\b|\bnone\b|Optional", "a None value",
      "Keep None out of the hot code: use a sentinel of the same type that cannot be a real value (-1 for an "
      "index or count, \"\" for a name that is never empty) inside the function, and turn it back into None "
      "before it leaves (is returned, printed or compared with `is None`).",
      "type mismatch: none vs int"),
    R("F-NAMESPACE-ARG", r"^argument \d+ is an? Namespace\b", "an argparse Namespace argument",
      "Pass the fields the function uses (`args.n`, `args.path`) as separate arguments instead of the "
      "argparse Namespace.",
      "argument 1 is a Namespace"),
    R("F-PATH-ARG", r"^argument \d+ is an? \w*Path\b", "a Path argument",
      "Pass `str(path)`, or read the file in the caller and pass its text or lines.",
      "argument 2 is a PosixPath"),
    R("F-RANDOM-ARG", r"^argument \d+ is an? (Random|Generator|SystemRandom)\b", "a random generator argument",
      "A random generator stays in CPython. If the loop draws from it, leave that loop; move the work that "
      "draws nothing into its own function over plain values. Drawing the numbers ahead changes the output "
      "unless nothing else draws in between, in the same order.",
      "argument 3 is a Random"),
    R("F-NDARRAY-ARG", r"^argument \d+ is an? (ndarray|matrix|float64|int64)\b", "a numpy array argument",
      "Pass `arr.tolist()` and return plain lists, then convert back with `np.array(...)` before anything prints "
      "or reuses it: only when the function does scalar arithmetic on float64 or int64 elements.",
      "argument 1 is a ndarray"),
    R("F-BYTEARRAY-ARG", r"^argument \d+ is an? bytearray\b", "a bytearray argument",
      "Pass `bytes(buf)` when the function only reads it (indexing a bytes gives the same ints); keep the "
      "bytearray where the code changes it.",
      "argument 3 is a bytearray"),
    R("F-MIXED-ARG", r"^argument \d+ is an? \w+ of mixed types", "a container argument of mixed types",
      "Give the container one element type (split it into one list per type, or convert as you build it).",
      "argument 1 is a list of mixed types"),
    R("F-OBJECT-ARG", r"^argument \d+ is an? ", "an argument of a type with no native form",
      "Pass the plain values the function uses (fields of the object, as int, float, str, bool, or lists, dicts "
      "and sets of them) instead of the object.",
      "argument 1 is a Grid"),
    R("F-TRY", r"\btry\b", "try in a program that imports libraries",
      "Keep the try/except where it is, and move the loop inside it into a new top-level function, called from "
      "inside the same try, that takes the values the loop reads and returns the ones it assigns.",
      "try in a program that calls Python libraries is not in Flint v0"),
    R("F-GLOBAL-LIBRARY", r"reads global \S+ \(an? (?!(list|dict|set|tuple)\b)", "a global library object",
      "Use the library object (a compiled regex, a module-level Random, ...) in the caller or a loop-free "
      "helper and pass plain results (str, list[str], int) into the hot function. Replace a regex with str "
      "methods only if they match exactly the same strings.",
      "reads global TOKEN (a Pattern); only int, float, str and bool globals, and tuple, reach native code"),
    R("F-GLOBAL-CONTAINER", r"reads global", "a global list, dict or set",
      "Pass the global as an argument instead of reading it (`def f(xs, table)` called as `f(xs, TABLE)`). "
      "If f is called in a loop, make that loop native too, so the container converts once.",
      "reads global RANKS (a dict, which native code may not share with Python)"),
    R("F-GLOBAL-REBIND", r"rebinds a global", "a function that rebinds a global",
      "Return the new value and assign the global in the caller, instead of `global x` in the function.",
      "solve() rebinds a global"),
    R("F-MUTATES-ARG", r"changes a container it was given", "a function that changes a container argument",
      "Work on a copy and return it (`xs = list(xs)` or `d = dict(d)` first, `return xs`), and have the caller "
      "write it back in place, `data[:] = f(data)` (a dict: `d.clear(); d.update(f(d))`), so every other "
      "reference still sees the change.",
      "drop() changes a container it was given"),
    R("F-PY-LIBRARY", r"^uses Python libraries|^imports ", "the program imports a library that runs in CPython",
      "Nothing to rewrite for the program as a whole: each function compiles on its own when library values "
      "stay out of it.",
      "uses Python libraries"),
    R("F-PY-VALUE", r"a Python value meets|of a Python value|not a py\b|unpack a py|of a py\b|a py\b|"
                    r"calls Python libraries", "a library value in native code",
      "Library results reach the hot code. Convert them to plain types in the caller or a loop-free helper, and "
      "pass those in: the hot function should see only int, float, str, bool and lists, dicts, sets and tuples "
      "of them.",
      "a Python value meets a Flint str"),
    R("F-OBJECT-KEY", r"objects in a dict key or a set", "objects as dict keys or set items",
      "Key the dict or set by a tuple of the object's fields (`(p.x, p.y)`), if equal fields mean the same "
      "object; else leave it.",
      "objects in a dict key or a set (Point) are not in Flint v0"),
    R("F-MIXED-TYPES", r"type mismatch|mixes kinds|one type|mixed types", "one variable holding two types",
      "Give each variable one type: split a name reused for different kinds of values into two names; use a "
      "list where tuples of different lengths share a variable. Start an int accumulator at 0.0 only when a "
      "float is always added (else it prints 0.0, not 0).",
      "type mismatch: int vs str"),
    R("F-ITER-SENTINEL", r"iter\(\) with 2 arguments", "iter(f, sentinel)",
      "Write `iter(f, sentinel)` as `while True: x = f()` / `if x == sentinel: break`.",
      "iter() with 2 arguments is not in Flint v0"),
    R("F-NEXT", r"next\(\) of a", "next() of a list or other non-iterator",
      "Index the list (`xs[0]`, or an index variable you advance) instead of calling next() on it.",
      "next() of a list[int] is not in Flint v0"),

    # ----- the compiler's subset (FlintErrors that `flint build` reports, and hybrid functions that hit them)
    R("F-DEFINED-TWICE", r"is defined twice", "a function, class or method defined twice",
      "Give each definition its own name (Python keeps only the last one).",
      "function solve is defined twice"),
    R("F-DATACLASS", r"dataclass|ClassVar|^field \S+ is not in|non-default argument", "a dataclass form Flint lacks",
      "Use a plain `@dataclass` with annotated fields and literal defaults, or a plain class whose __init__ sets "
      "every attribute.",
      "@dataclass(...) with options is not in Flint v0"),
    R("F-EXCEPT", r"\bexcept\b|\bfinally\b|\braise\b|exception|\b[A-Z]\w*(Error|Exception)\(\) (with|of)",
      "an exception form Flint lacks",
      "Raise and catch builtin exceptions (`raise ValueError(msg)`, `except KeyError as e:`) with one message "
      "argument; move a return out of a try/finally into a variable returned after it.",
      "raise ... from ... is not in Flint v0"),
    R("F-CLASS", r"\bclass|\bmethod\b|^method |__lt__|__eq__|must return a str|wrong number of parameters|"
                 r"takes no arguments|has no method|^\w+\.\w+(\(\))? is not in Flint v0$", "a class form Flint lacks",
      "Use a top-level class with plain methods (self first, no decorators) and the dunders FLINT.md lists; "
      "or move the hot loop into a top-level function over the fields it reads.",
      "method area needs self and plain parameters in Flint v0"),
    R("F-TUPLE-INDEX", r"tuple index", "a tuple indexed by a variable",
      "Index tuples with constants (`t[0]`, `t[1]`), or use a list when the index varies.",
      "tuple index must be a constant"),
    R("F-INFER", r"cannot infer the type", "a value whose type nothing decides",
      "Annotate it where it is created: `xs: list[int] = []`, `seen: dict[str, int] = {}`.",
      "cannot infer the type of xs"),
    R("F-IS", r"\bis / is not\b", "is / is not between values",
      "Compare with `==` (or check a length, `len(xs) == 0`), when that means the same thing.",
      "is / is not are not in Flint v0"),
    R("F-FORMAT", r"format spec|format string|nested \{\}", "a format string Flint cannot compile",
      "Use an f-string with a literal format spec: `f\"{x:.2f}\"`, and format objects through str(obj).",
      "str.format needs a literal format string in Flint v0"),
    R("F-ASSIGN", r"assign|^del |augmented assignment|^\+= on", "an assignment form Flint lacks",
      "Assign to a name, an item (`xs[i] = v`, `d[k] = v`) or an attribute of self; set a slice item by item "
      "in a loop.",
      "slice assignment only works on lists"),
    R("F-CALL-FORM", r"\(\) with |\(\) takes |\(\) needs |\(\) has no parameter|\(\) is missing arguments|"
                     r"needs a default|needs a value|with arguments is not|factory|^key= |must take \d|"
                     r"takes exactly one argument|^print\(file=|\(\) of several values|\(\) of \S+ values", "a builtin called in a form Flint lacks",
      "Call it in a form FLINT.md lists: the plain positional arguments (`d.get(k, 0)`, `dict.fromkeys(keys, 0)`, "
      "`{}` then assign keys); a call that is a TypeError in Python is a bug to fix.",
      "dict.get needs a default in Flint v0"),
    R("F-TYPE-OP", r"^cannot (loop over|index|slice|unpack|assign into)|^unsupported operation|bit operation|^~ of|"
                   r"is a TypeError|comparison of|`in\b|join needs|given a str|given bytes|an int is needed|"
                   r"\(\) of (an? |\S+ items)|on a number that may be a float|^looping over a tuple",
      "an operation on a type that does not support it natively",
      "Make the operand the type the operation needs where it is created (`int(...)`, `float(...)`, `str(...)`, "
      "a list instead of a tuple), keeping the same output.",
      "cannot loop over a int"),
    R("F-NOT-AVAILABLE", r"is not available|has no \.|cannot be compiled|is not supported here|^unsupported call",
      "a builtin, method or module function Flint lacks",
      "Use one FLINT.md lists, written with plain loops if needed; or call it from a loop-free helper and pass "
      "its result in.",
      "str.casefold2() is not available in Flint v0"),
    R("F-SYNTAX", r"^syntax error|return outside a function", "a SyntaxError",
      "Fix the syntax; python3 rejects it too.",
      "syntax error: invalid syntax"),
    R("F-UNSUPPORTED", r"(statements|expressions) are not in Flint v0|^cannot compile|^\w+ is not in Flint v0$|"
                       r"unsupported literal|^classes are not|^this runs before", "a construct outside Flint's subset",
      "Rewrite the construct with the statements and expressions FLINT.md lists, or move it into a loop-free "
      "helper that stays in CPython.",
      "Match statements are not in Flint v0"),
]
del R
OTHER = Reason("F-OTHER", "", "a reason with no code yet",
               "No recipe for this one yet: rewrite the construct the reason names with plain loops over lists, "
               "dicts and strings of int/float/str, or leave it in CPython.", "")
BY_CODE = {r.code: r for r in REASONS + [OTHER]}
_compiled = [(re.compile(r.pattern, 0 if r.code == "F-NONE" else re.I), r) for r in REASONS]


def bare(reason):
    """The reason without "python: ", "native, but ...(", "restarted in CPython: ", or "file.py:N: " / "line N: "."""
    why = reason or ""
    why = re.sub(r"^python: ", "", why)
    m = re.match(r"native, but a call fell back to python \((.*)\)$", why)
    if m:
        why = m.group(1)
    why = re.sub(r"^restarted in CPython: ", "", why)
    return re.sub(r"^(?:\S+\.py:\d+(?::\d+)?: |line \d+(?::\d+)?: )", "", why)


def classify(reason):
    """The Reason for a message, as Flint reports it ("python: line 12: ..." or bare); OTHER if none matches."""
    why = bare(reason)
    for pat, r in _compiled:
        if pat.search(why):
            return r
    return OTHER


def code(reason):
    return classify(reason).code


def machine():
    """True when diagnostics go to a program: FLINT_FORMAT=json, or (unless FLINT_FORMAT=text) stderr is not a terminal."""
    fmt = os.environ.get("FLINT_FORMAT", "")
    if fmt in ("json", "text"):
        return fmt == "json"
    try:
        return not sys.stderr.isatty()
    except (AttributeError, ValueError):  # stderr replaced or closed: no terminal there
        return True


_told = set()  # codes whose fix this process has written


def record(kind, why, at=None, fn=None, eg=None, fix=None, **extra):
    """One diagnostic as a dict, keys in output order: flint, code, at, fn, extra..., why, fix (once per code: the
    code's own, or `fix`), eg (a concrete rewrite, when the compiler has one)."""
    r = classify(why)
    out = {"flint": kind, "code": r.code}
    if at:
        out["at"] = at
    if fn:
        out["fn"] = fn
    out.update(extra)
    out["why"] = bare(why)
    if r.code not in _told:
        _told.add(r.code)
        out["fix"] = fix or r.fix
    if eg:
        out["eg"] = eg
    return out


def line(d):
    return json.dumps(d, separators=(",", ":")) + "\n"


def whole(what):
    """(why, at) from what a run memo says keeps a program hybrid: "file.py:line: message" and a tab and the column."""
    why, _, col = what.partition("\t")
    m = re.match(r"(.*?):(\d+): ", why)
    if not m:
        return why, None
    return why, at(m.group(1), int(m.group(2)), int(col) if col.isdigit() else None)


def report_hybrid(what):
    """FLINT_REPORT's line for a program that runs hybrid; `what` is the run memo's "file.py:line: message[\tcol]"."""
    why, where = whole(what)
    if machine():
        emit("hybrid", why, at=where)
    else:
        sys.stderr.write(f"flint: whole program stays hybrid ({why})\n")


def emit(kind, why, **kw):
    """Writes one diagnostic line to stderr."""
    sys.stderr.write(line(record(kind, why, **kw)))
    sys.stderr.flush()


def at(path, lineno=None, col=None, start=None):
    """`file:line:col` (or less, when they are unknown), the file relative to `start` (the working directory) if in it."""
    try:
        rel = os.path.relpath(path, start)
        path = path if rel.startswith("..") else rel
    except ValueError:  # another drive (Windows)
        pass
    return path + (f":{lineno}" if lineno else "") + (f":{col}" if lineno and col else "")
