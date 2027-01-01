"""`flint run` started from what it remembers (launch.py): the second run behaves exactly like the first."""
import os
import subprocess
import sys

import pytest


def runs(tmp_path, src, args=(), times=3, stdin=None):
    """python3's result, then `flint run`'s on each of `times` runs, with a cache of the test's own."""
    p = tmp_path / "prog.py"
    p.write_text(src)
    env = {**os.environ, "FLINT_CACHE": str(tmp_path / "cache")}
    env.pop("FLINT_REPORT", None)
    env.pop("FLINT_REPORT_JSON", None)

    def one(cmd):
        r = subprocess.run(cmd + [str(p), *args], input=stdin, capture_output=True, text=True, env=env,
                           cwd=tmp_path, timeout=120)
        return r.returncode, r.stdout, r.stderr.replace(str(tmp_path), "TMP")
    want = one([sys.executable])
    return want, [one([sys.executable, "-m", "flintlang", "run"]) for _ in range(times)]


PROGRAMS = [
    "import sys\nprint(sum(range(10)), sys.argv[1:])\n",                             # compiles whole
    "import re\ndef f(n):\n    s = 0\n    for i in range(n):\n        s += i\n    return s\nprint(f(10))\n",
    "import re\nprint(re.sub('a', 'b', 'banana'))\n",                                  # no loops: plain CPython
    "import sys, re\nprint(sys.modules['__main__'].__dict__ is globals(), __name__, __doc__)\n",
    '"""Doc."""\nimport re\nprint(__doc__, __file__.endswith("prog.py"))\n',
    "import re\nraise ValueError('no')\n",
    "import re\nimport sys\nsys.exit(3)\n",
    "import re\nprint(1)\ntry:\n    pass\nexcept:\n    pass\nexcept ValueError:\n    pass\n",  # compile-time SyntaxError
    "import re\nprint(1\n",                                                            # parse error
    "import re, sys\nprint(sys.stdin.read().upper())\n",
]


@pytest.mark.parametrize("src", PROGRAMS)
def test_every_run_is_pythons(tmp_path, src):
    want, got = runs(tmp_path, src, args=["a b"], stdin="some input\n")
    for g in got:
        assert g == want


def test_a_tiny_native_call_is_dropped_even_when_its_first_call_was_slow(tmp_path):
    # The first call converts a long non-ASCII text, which later calls reuse: it must not count as work done
    # natively. Each later call costs more natively (wrapper, conversion) than in Python, so it is dropped.
    p = tmp_path / "prog.py"
    p.write_text(SLOW_FIRST_CALL)
    report = tmp_path / "report.jsonl"
    env = {**os.environ, "FLINT_CACHE": str(tmp_path / "cache"), "FLINT_REPORT_JSON": str(report)}
    env.pop("FLINT_REPORT", None)
    r = subprocess.run([sys.executable, "-m", "flintlang", "run", str(p)], capture_output=True, text=True, env=env,
                       cwd=tmp_path, timeout=120)
    assert r.returncode == 0, r.stderr
    import json
    how = {(f["function"], tuple(f["sig"])): f["how"] for f in json.loads(report.read_text())["functions"]}
    assert "costs more than it saves" in how[("skip", ("str", "int"))], how


def test_a_run_that_compiled_nothing_is_plain_cpython_next_time(tmp_path):
    want, got = runs(tmp_path, "import re\ndef f(xs):\n    for x in xs:\n        xs.append(x)\n        break\n"
                     "    return len(xs)\nprint(f([1]))\n", times=2)
    assert got == [want, want]
    assert any(n.startswith("plain-") for n in os.listdir(tmp_path / "cache"))


def test_native_code_keeps_the_hybrid_runner(tmp_path):
    want, got = runs(tmp_path, "import re\ndef f(n):\n    s = 0\n    for i in range(n):\n        s += i * i % 7\n"
                     "    return s\nprint(f(20000000))\n", times=2)
    assert got == [want, want]
    assert not any(n.startswith("plain-") for n in os.listdir(tmp_path / "cache"))


def test_native_code_that_saves_less_than_hybrid_costs_is_skipped_next_time(tmp_path):
    want, got = runs(tmp_path, "import re\ndef f(n):\n    s = 0\n    for i in range(n):\n        s += i\n"
                     "    return s\nprint(f(10))\n", times=2)
    assert got == [want, want]
    assert any(n.startswith("plain-") for n in os.listdir(tmp_path / "cache"))


def test_a_binary_that_restarted_in_python_starts_there_next_time(tmp_path):
    want, got = runs(tmp_path, "x = 2 ** 62\nfor i in range(3):\n    x *= 2\nprint(x)\n")
    assert got == [want] * 3
    assert any(n.startswith("rerun-") for n in os.listdir(tmp_path / "cache"))


def test_editing_the_program_is_seen(tmp_path):
    want, got = runs(tmp_path, "import re\nprint('one')\n", times=2)
    assert got == [want, want]
    want, got = runs(tmp_path, "import re\nprint('two, longer')\n", times=2)
    assert got == [want, want]


# A tiny helper, called from Python, whose first call converts a long non-ASCII text: timed on the calls
# after it, and dropped.
SLOW_FIRST_CALL = (
    "import re\ndef skip(s, i):\n    while i < len(s) and s[i] == ' ':\n        i += 1\n    return i\n\n"
    "class Scan:\n    def run(self, text):\n        i = n = 0\n        while i < len(text):\n            i = skip(text, i) + 1\n"
    "            n += 1\n        return n, i\n\nprint(Scan().run('Zo\u00eb  ' * 20000))\n")


ADAPTIVE = [
    # A function that stays in Python, called often: its wrapper steps aside, and nothing can tell.
    "import re\ndef push(xs, x):\n    for _ in range(1):\n        xs.append(x)\n\nxs = []\nfor i in range(200):\n"
    "    push(xs, i)\nprint(len(xs), sum(xs))\n",
    # ... even when the program holds on to the function and compares it later.
    "import re\ndef push(xs, x):\n    for _ in range(1):\n        xs.append(x)\n\nkeep = {push: 1}\nxs = []\n"
    "for i in range(200):\n    push(xs, i)\nprint(keep[push], push in keep, len(xs))\n",
    # A tiny native function called in a hot loop: timed both ways, the faster one kept, same results.
    "import re\ndef at(b, i):\n    s = 0\n    for x in b[i]:\n        s += x\n    return s\n\nb = [[i, i + 1] for i in range(50)]\n"
    "t = 0\nfor k in range(3000):\n    t += at(b, k % 50)\nprint(t)\n",
    # Its loops outlined, and the loops staying in Python: the function gets its loops back.
    "import re\nP = re.compile('a')\ndef f(s):\n    n = 0\n    for c in s:\n        n += 1 if P.match(c) else 0\n"
    "    return n\nprint(sum(f('banana' * k) for k in range(300)))\n",
    # Recursive: never timed both ways.
    "import re\ndef fib(n):\n    for _ in range(1):\n        pass\n    return n if n < 2 else fib(n - 1) + fib(n - 2)\n"
    "print(sum(fib(k) for k in range(18)))\n",
    # Reads stdin natively, called repeatedly.
    "import re, sys\ndef first(k):\n    s = 0\n    for line in sys.stdin:\n        s += len(line) * k\n    return s\n"
    "print([first(k) for k in range(20)])\n",
    SLOW_FIRST_CALL,
    # A native function with scalar arguments called often, then with other types, an int that outgrows
    # 64 bits inside it, and an inlined global rebound.
    "import re\nK = 3\ndef f(x, n):\n    s = 0\n    for i in range(n):\n        s += x * K + i\n    return s\n\n"
    "t = 0\nfor j in range(200):\n    t += f(j, 20000)\nprint(t)\n"
    "print(f(True, 5), f(1.5, 5), f(2 ** 70, 2), f(2 ** 61, 5), f('ab', 0), f(4, 9))\nK = 5\nprint(f(2, 2000), f(3, 9))\n",
]


@pytest.mark.parametrize("src", ADAPTIVE)
def test_adapting_to_what_pays_changes_nothing(tmp_path, src):
    want, got = runs(tmp_path, src, stdin="ab\ncd\n")
    for g in got:
        assert g == want
