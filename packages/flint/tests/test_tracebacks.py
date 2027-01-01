"""An uncaught exception in native code prints python3's whole traceback: every frame, source line and
caret line, chained exceptions, and the exit code. Each program in tests/tracebacks/ must compile whole;
its stdout, stderr and exit code under `flint run` and as a `flint build` binary must equal python3's."""
import glob
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAMS = sorted(glob.glob(os.path.join(HERE, "tracebacks", "*.py")))
ENV = {k: v for k, v in os.environ.items() if k not in ("PYTHON_COLORS", "FORCE_COLOR", "NO_COLOR")}


def outcome(r):
    return r.returncode, r.stdout, r.stderr


@pytest.mark.parametrize("path", PROGRAMS, ids=[os.path.basename(p)[:-3] for p in PROGRAMS])
def test_traceback_matches_cpython(path, tmp_path):
    prog = str(tmp_path / "prog")
    b = subprocess.run([sys.executable, "-m", "flintlang", "build", path, "-o", prog],
                       capture_output=True, text=True, timeout=300, env=ENV)
    assert b.returncode == 0, "must compile as a whole program:\n" + b.stderr
    want = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=120, cwd=tmp_path, env=ENV)
    assert want.returncode == 1 and "Traceback (most recent call last):" in want.stderr
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", path], capture_output=True, text=True,
                         timeout=300, cwd=tmp_path, env=ENV)
    assert outcome(got) == outcome(want)
    alone = subprocess.run([prog], capture_output=True, text=True, timeout=120, cwd=tmp_path, env=ENV)
    assert outcome(alone) == outcome(want)


@pytest.mark.skipif(sys.version_info < (3, 13), reason="Python 3.13 colors tracebacks")
def test_colored_traceback_matches_cpython(tmp_path):
    # PYTHON_COLORS=1 stands for a terminal: Python 3.13 colors the frames, carets and the last line.
    path = os.path.join(HERE, "tracebacks", "during_handling.py")
    env = dict(ENV, PYTHON_COLORS="1")
    want = subprocess.run([sys.executable, path], capture_output=True, text=True, timeout=120, env=env)
    assert "\x1b[" in want.stderr
    got = subprocess.run([sys.executable, "-m", "flintlang", "run", path], capture_output=True, text=True,
                         timeout=300, env=env)
    assert outcome(got) == outcome(want)
