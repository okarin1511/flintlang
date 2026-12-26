"""Platform and compiler choices in compiler.py, checked without compiling anything.

These pin the Linux and g++ behaviour: the flags that keep results exact and link the
worker thread, which compilers get a precompiled header, how extensions link on each
platform, and that cached builds never survive a compiler switch.
"""
from flintlang import compiler


def test_flags_keep_exact_rounding_and_link_pthread():
    # Without -ffp-contract=off, x86 and ARM can fuse a += b * c and results stop
    # matching Python bit for bit. Without -pthread, Linux cannot link pthread_create.
    assert "-ffp-contract=off" in compiler.CXXFLAGS
    assert "-pthread" in compiler.CXXFLAGS


def test_only_clang_gets_a_precompiled_header():
    assert compiler.uses_pch("clang++")
    assert compiler.uses_pch("/usr/bin/clang++-18")
    assert not compiler.uses_pch("g++")
    assert not compiler.uses_pch("/usr/bin/g++-13")
    assert not compiler.uses_pch("c++")


def test_extension_link_flags_per_platform():
    # Linux ELF shared objects allow undefined symbols, so the extension resolves
    # Python symbols from the interpreter at load time and libpython stays unlinked.
    assert compiler.ext_link_flags("linux") == ["-shared", "-fPIC"]
    assert compiler.ext_link_flags("darwin") == ["-shared", "-fPIC", "-undefined", "dynamic_lookup"]


def test_flint_cxx_env_wins(monkeypatch):
    monkeypatch.setenv("FLINT_CXX", "g++-13")
    assert compiler._default_cxx() == "g++-13"


def test_default_cxx_prefers_clang_and_falls_back_to_gpp(monkeypatch):
    monkeypatch.delenv("FLINT_CXX", raising=False)
    monkeypatch.setattr(compiler.shutil, "which",
                        lambda name: "/usr/bin/" + name)
    assert compiler._default_cxx() == "clang++"
    monkeypatch.setattr(compiler.shutil, "which",
                        lambda name: "/usr/bin/g++" if name == "g++" else None)
    assert compiler._default_cxx() == "g++"
    monkeypatch.setattr(compiler.shutil, "which", lambda name: None)
    assert compiler._default_cxx() == "clang++"


def test_python_config_env_wins(monkeypatch):
    monkeypatch.setenv("FLINT_PYCONFIG", "/opt/python/bin/python3.13-config")
    assert compiler.python_config() == "/opt/python/bin/python3.13-config"


def test_version_hash_changes_with_the_compiler(monkeypatch):
    # Cached binaries, extensions and hybrid decisions are keyed on this hash, so a
    # switch from clang++ to g++ must not reuse what the other compiler built.
    monkeypatch.setattr(compiler, "_version", None)
    monkeypatch.setattr(compiler, "CXX", "clang++")
    clang_hash = compiler.version_hash()
    monkeypatch.setattr(compiler, "_version", None)
    monkeypatch.setattr(compiler, "CXX", "g++")
    assert compiler.version_hash() != clang_hash
