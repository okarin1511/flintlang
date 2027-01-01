"""Machine output: with no terminal on stderr, Flint's diagnostics are JSON lines with codes, and the program's own
output is untouched."""
import json
import os
import subprocess
import sys

import pytest

PROGRAM = '''import sys
import random


def outer(n):
    # a comment, so the lines of the source and of its parse differ

    def inner(k):
        s = 0
        for i in range(k):
            s += i * i % 13
        return s
    return inner(n)


def total(xs):
    t = 0
    for x in xs:
        t += x % 7
    return t


print("to stderr", file=sys.stderr)
print(outer(3000000), total(list(range(100000))), random.Random(1).randint(1, 6))
print("{\\"flint\\" is not this program's to print", file=sys.stderr)
'''


def env(**kw):
    e = {k: v for k, v in os.environ.items() if not k.startswith("FLINT_")}
    e.update(kw)
    return e


def run(tmp_path, cmd, src=PROGRAM, **kw):
    (tmp_path / "prog.py").write_text(src)
    return subprocess.run([sys.executable, "-m", "flintlang", *cmd, "prog.py"], capture_output=True, text=True,
                          cwd=tmp_path, env=env(FLINT_CACHE=str(tmp_path / "cache"), **kw), timeout=300)


def split(stderr):
    """(Flint's lines, parsed; the rest of stderr)."""
    ours = [ln for ln in stderr.splitlines(True) if ln.startswith('{"flint":')]
    return [json.loads(ln) for ln in ours], "".join(ln for ln in stderr.splitlines(True) if ln not in ours)


def test_report_is_json_lines_and_the_programs_output_is_untouched(tmp_path):
    (tmp_path / "prog.py").write_text(PROGRAM)
    want = subprocess.run([sys.executable, "prog.py"], capture_output=True, text=True, cwd=tmp_path)
    for _ in range(2):  # compiling, then cached
        got = run(tmp_path, ["run"], FLINT_REPORT="1")
        assert got.stdout == want.stdout
        lines, rest = split(got.stderr)
        assert rest == want.stderr
        assert lines[0]["flint"] == "hybrid" and lines[0]["code"] == "F-NESTED-FN" and lines[0]["at"] == "prog.py:8:5"
        fallbacks = [x for x in lines if x["flint"] == "fallback"]
        assert {"F-NESTED-FN"} <= {x["code"] for x in fallbacks}
        nested = next(x for x in fallbacks if x["code"] == "F-NESTED-FN")
        assert nested["fn"] == "outer" and nested["at"] == "prog.py:8:5" and "fix" not in nested  # told above
        assert all(set(x) <= {"flint", "code", "at", "fn", "s", "why", "fix", "eg"} for x in fallbacks)
        assert lines[-1]["flint"] == "run" and "total" in lines[-1]["native"]
        assert [x["s"] for x in fallbacks] == sorted((x["s"] for x in fallbacks), reverse=True)


def test_without_a_report_stderr_is_pythons(tmp_path):
    (tmp_path / "prog.py").write_text(PROGRAM)
    want = subprocess.run([sys.executable, "prog.py"], capture_output=True, text=True, cwd=tmp_path)
    got = run(tmp_path, ["run"])
    assert (got.returncode, got.stdout, got.stderr) == (want.returncode, want.stdout, want.stderr)


def test_text_when_asked(tmp_path):
    got = run(tmp_path, ["run"], FLINT_REPORT="1", FLINT_FORMAT="text")
    assert "flint: whole program stays hybrid (prog.py:8: nested functions are not in Flint v0)" in got.stderr
    assert "flint: total(list[int]) -> native" in got.stderr
    assert '{"flint":"' not in got.stderr.replace('{"flint" is not', "")


@pytest.mark.skipif(sys.platform == "win32", reason="no pty module on Windows")
def test_text_on_a_terminal(tmp_path):
    import pty
    (tmp_path / "prog.py").write_text("x = 1\ny = 'a' + x\n")
    leader, follower = pty.openpty()
    p = subprocess.Popen([sys.executable, "-m", "flintlang", "build", "prog.py"], stderr=follower,
                         stdout=subprocess.DEVNULL, cwd=tmp_path, env=env(FLINT_CACHE=str(tmp_path / "cache")))
    os.close(follower)
    out = b""
    try:
        while True:
            try:
                chunk = os.read(leader, 4096)
            except OSError:  # the child closed its end (Linux)
                break
            if not chunk:
                break
            out += chunk
    finally:
        os.close(leader)
    assert p.wait(timeout=120) == 1
    assert out.decode().startswith("prog.py:2:5: error: unsupported operation")


def test_build_error_has_code_location_fix_and_rewrite(tmp_path):
    got = run(tmp_path, ["build"], src="xs = [1, 2]\nprint(tuple(xs))\n")
    assert got.returncode == 1 and got.stdout == ""
    (e,) = [json.loads(ln) for ln in got.stderr.splitlines()]
    assert e == {"flint": "error", "code": "F-TYPE-OP", "at": "prog.py:2:7", "why": "tuple() of a sequence is not in Flint v0",
                 "fix": e["fix"], "eg": "use a list, or write (a, b) directly"}
    got = run(tmp_path, ["emit"], src="x = 1\nx = 'a'\n", FLINT_FORMAT="json")
    assert json.loads(got.stderr)["code"] == "F-MIXED-TYPES" and got.returncode == 1
    missing = subprocess.run([sys.executable, "-m", "flintlang", "build", "nope.py"], capture_output=True, text=True,
                             cwd=tmp_path, env=env())
    assert json.loads(missing.stderr)["code"] == "F-NO-FILE" and missing.returncode == 2


def test_advise_writes_json_lines(tmp_path):
    (tmp_path / "prog.py").write_text(PROGRAM)
    want = subprocess.run([sys.executable, "prog.py"], capture_output=True, text=True, cwd=tmp_path)
    got = run(tmp_path, ["advise"])
    assert got.stdout == want.stdout
    lines, rest = split(got.stderr)
    assert rest == want.stderr
    assert lines[0]["flint"] == "advise" and lines[0]["prog"] == "prog.py" and lines[0]["whole"] == "hybrid"
    hot = [x for x in lines if x["flint"] == "hot"]
    nested = next(x for x in hot if x["code"] == "F-NESTED-FN")
    assert nested["at"] == "prog.py:8:5" and nested["fix"].startswith("Lift the nested def")
    assert all(x["pct"] >= 3 for x in hot)


def test_report_json_file_has_codes(tmp_path):
    out = tmp_path / "report.jsonl"
    got = run(tmp_path, ["run"], FLINT_REPORT_JSON=str(out))
    (tmp_path / "prog.py").write_text(PROGRAM)
    want = subprocess.run([sys.executable, "prog.py"], capture_output=True, text=True, cwd=tmp_path)
    assert (got.stdout, got.stderr) == (want.stdout, want.stderr)
    entry = json.loads(out.read_text())
    assert entry["hybrid_code"] == "F-NESTED-FN"
    by = {f["function"]: f for f in entry["functions"] if f["loop_line"] is None}
    assert by["outer"]["code"] == "F-NESTED-FN" and by["outer"]["at"] == [8, 5] and by["outer"]["py_s"] > 0
    assert "code" not in by["total"]
