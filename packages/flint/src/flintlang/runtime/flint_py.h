// Flint <-> CPython bridge. Included only by programs that import a module
// Flint does not implement natively (numpy, torch, pandas, ...). Python values
// are `Py` handles with automatic reference counting; native values convert
// at the boundary.
#pragma once
#include <Python.h>
#include <typeinfo>

#ifdef FLINT_EXT
struct PyFail {};  // the Python error indicator is already set
[[noreturn]] inline void py_fail() { throw PyFail{}; }
#else
[[noreturn]] inline void py_fail() {
  flush_out();
  PyErr_Print();
  die("PythonError", "a Python call raised an exception (traceback above)");
}
#endif

struct Py {
  PyObject* o = nullptr;
  Py() = default;
  explicit Py(PyObject* x) : o(x) { if (!o) py_fail(); }  // takes ownership of a new reference
  static Py borrow(PyObject* x) { Py p; p.o = x; Py_XINCREF(x); return p; }
  Py(const Py& p) : o(p.o) { Py_XINCREF(o); }
  Py(Py&& p) noexcept : o(p.o) { p.o = nullptr; }
  Py& operator=(Py p) { std::swap(o, p.o); return *this; }
  ~Py() { Py_XDECREF(o); }
};

// The interpreter starts on first use. An active virtualenv's site-packages is
// put on sys.path, the way `python` itself would see it.
inline void py_init() {
  if (Py_IsInitialized()) return;
  Py_InitializeEx(0);
  if (const char* venv = getenv("VIRTUAL_ENV")) {
    std::string code = "import sys, glob\nfor p in glob.glob(r'''" + std::string(venv) +
                       "/lib/python*/site-packages'''):\n    sys.path.insert(0, p)\n";
    PyRun_SimpleString(code.c_str());
  }
}
inline Py py_import(const char* name) { py_init(); return Py(PyImport_ImportModule(name)); }
inline Py py_none() { return Py::borrow(Py_None); }

// ---------- native -> Python
inline Py to_py(const Py& p) { return p; }
inline Py to_py(i64 x) { return Py(PyLong_FromLongLong(x)); }
inline Py to_py(double x) { return Py(PyFloat_FromDouble(x)); }
inline Py to_py(bool x) { return Py(PyBool_FromLong(x)); }
inline Py to_py(B8 x) { return to_py((bool)x); }
inline Py to_py(Num x) { return x.t == 2 ? to_py(x.d) : x.t == 1 ? to_py(x.i) : to_py((bool)x.i); }
inline Py to_py(Str s) { return Py(PyUnicode_DecodeUTF8(s.p, (Py_ssize_t)s.n, "surrogateescape")); }
inline Py to_py(Bytes s) { return Py(PyBytes_FromStringAndSize(s.p, (Py_ssize_t)s.n)); }
template <class T> Py to_py(const List<T>& l) {
  Py r(PyList_New((Py_ssize_t)l.v->size()));
  for (size_t i = 0; i < l.v->size(); i++) {
    Py x = to_py((T)(*l.v)[i]);
    PyList_SET_ITEM(r.o, (Py_ssize_t)i, x.o);
    x.o = nullptr;
  }
  return r;
}
template <class... Ts> Py to_py(const std::tuple<Ts...>& t) {
  Py r(PyTuple_New(sizeof...(Ts)));
  Py_ssize_t i = 0;
  std::apply([&](const auto&... x) { ((PyTuple_SET_ITEM(r.o, i++, [&] { Py p = to_py(x); PyObject* o = p.o; p.o = nullptr; return o; }())), ...); }, t);
  return r;
}
template <class K, class V> Py to_py(const Dict<K, V>& d) {
  Py r(PyDict_New());
  d.each([&](const K& k, auto& v) { PyDict_SetItem(r.o, to_py(k).o, to_py((V)v).o); });
  if (d.d->flavor == D_DICT) return r;
  // A Counter or defaultdict goes back to Python as one, in the same order.
  Py col(PyImport_ImportModule("collections"));
  if (!col.o) py_fail();
  if (d.d->flavor == D_COUNTER) return Py(PyObject_CallFunctionObjArgs(Py(PyObject_GetAttrString(col.o, "Counter")).o, r.o, nullptr));
  PyObject* fac[] = {nullptr, nullptr, (PyObject*)&PyLong_Type, (PyObject*)&PyFloat_Type, (PyObject*)&PyUnicode_Type,
                     (PyObject*)&PyList_Type, (PyObject*)&PySet_Type, (PyObject*)&PyBool_Type};
  return Py(PyObject_CallFunctionObjArgs(Py(PyObject_GetAttrString(col.o, "defaultdict")).o, fac[d.d->flavor], r.o, nullptr));
}

// ---------- Python -> native
inline i64 py_int(const Py& p) {
  Py n(PyNumber_Long(p.o));
  i64 v = PyLong_AsLongLong(n.o);
  if (v == -1 && PyErr_Occurred()) py_fail();
  return v;
}
inline double py_float(const Py& p) {
  double v = PyFloat_AsDouble(p.o);
  if (v == -1.0 && PyErr_Occurred()) py_fail();
  return v;
}
inline Str py_str(const Py& p) {
  Py s(PyObject_Str(p.o));
  Py_ssize_t n;
  const char* c = PyUnicode_AsUTF8AndSize(s.o, &n);
  if (!c) py_fail();
  check_text(c, (i64)n, "text from a Python library that is not valid UTF-8");
  return mkstr(std::string(c, (size_t)n));
}
inline bool truthy(const Py& p) { int r = PyObject_IsTrue(p.o); if (r < 0) py_fail(); return r; }
inline i64 len(const Py& p) { Py_ssize_t n = PyObject_Length(p.o); if (n < 0) py_fail(); return n; }
inline void put(std::string& o, const Py& p) { put(o, py_str(p)); }
inline void putr(std::string& o, const Py& p) { Py r(PyObject_Repr(p.o)); put(o, py_str(r)); }
// A format spec on a Python value goes to its own __format__ (numpy numbers, Decimal, datetime, ...).
inline void fmt(std::string& o, const Py& p, const char* spec) {
  Py sp(PyUnicode_FromString(spec));
  put(o, py_str(Py(PyObject_Format(p.o, sp.o))));
}

// ---------- operations
inline Py py_attr(const Py& o, const char* a) { return Py(PyObject_GetAttrString(o.o, a)); }
template <class V> void py_setattr(const Py& o, const char* a, const V& v) {
  if (PyObject_SetAttrString(o.o, a, to_py(v).o) < 0) py_fail();
}
inline Py py_call(const Py& f, std::initializer_list<Py> args, std::initializer_list<std::pair<const char*, Py>> kw = {}) {
  Py t(PyTuple_New((Py_ssize_t)args.size()));
  Py_ssize_t i = 0;
  for (auto& a : args) { Py_XINCREF(a.o); PyTuple_SET_ITEM(t.o, i++, a.o); }
  Py d;
  if (kw.size()) {
    d = Py(PyDict_New());
    for (auto& [k, v] : kw) PyDict_SetItemString(d.o, k, v.o);
  }
  return Py(PyObject_Call(f.o, t.o, d.o));
}
template <class K> Py py_getitem(const Py& o, const K& k) { return Py(PyObject_GetItem(o.o, to_py(k).o)); }
template <class K, class V> void py_setitem(const Py& o, const K& k, const V& v) {
  if (PyObject_SetItem(o.o, to_py(k).o, to_py(v).o) < 0) py_fail();
}
inline Py py_slice(i64 lo, i64 hi, i64 st) {
  auto b = [](i64 x) { return x == NOARG ? py_none() : to_py(x); };
  return Py(PySlice_New(b(lo).o, b(hi).o, st == 1 ? Py_None : to_py(st).o));
}
enum PyOp { P_ADD, P_SUB, P_MUL, P_DIV, P_FDIV, P_MOD, P_POW, P_MATMUL, P_AND, P_OR, P_XOR, P_LSH, P_RSH };
template <class A, class B> Py py_bin(PyOp op, const A& a, const B& b) {
  Py x = to_py(a), y = to_py(b);
  switch (op) {
    case P_ADD: return Py(PyNumber_Add(x.o, y.o));
    case P_SUB: return Py(PyNumber_Subtract(x.o, y.o));
    case P_MUL: return Py(PyNumber_Multiply(x.o, y.o));
    case P_DIV: return Py(PyNumber_TrueDivide(x.o, y.o));
    case P_FDIV: return Py(PyNumber_FloorDivide(x.o, y.o));
    case P_MOD: return Py(PyNumber_Remainder(x.o, y.o));
    case P_POW: return Py(PyNumber_Power(x.o, y.o, Py_None));
    case P_MATMUL: return Py(PyNumber_MatrixMultiply(x.o, y.o));
    case P_AND: return Py(PyNumber_And(x.o, y.o));
    case P_OR: return Py(PyNumber_Or(x.o, y.o));
    case P_XOR: return Py(PyNumber_Xor(x.o, y.o));
    case P_LSH: return Py(PyNumber_Lshift(x.o, y.o));
    case P_RSH: return Py(PyNumber_Rshift(x.o, y.o));
  }
  return py_none();
}
template <class A, class B> Py py_cmp(int op, const A& a, const B& b) { return Py(PyObject_RichCompare(to_py(a).o, to_py(b).o, op)); }
template <class A> Py py_neg(const A& a) { return Py(PyNumber_Negative(to_py(a).o)); }
template <class C, class X> bool py_contains(const C& c, const X& x) {
  int r = PySequence_Contains(to_py(c).o, to_py(x).o);
  if (r < 0) py_fail();
  return r;
}
inline Py py_iter(const Py& o) { return Py(PyObject_GetIter(o.o)); }
inline bool py_next(const Py& it, Py& out) {
  PyObject* x = PyIter_Next(it.o);
  if (!x) { if (PyErr_Occurred()) py_fail(); return false; }
  out = Py(x);
  return true;
}

// ---------- Python -> Flint at an extension boundary. A false return means the
// value does not fit the compiled signature, and the call falls back to CPython.
inline bool from_py(PyObject* o, i64& out) {
  if (!PyLong_Check(o) || PyBool_Check(o)) return false;
  int overflow = 0;
  out = PyLong_AsLongLongAndOverflow(o, &overflow);
  return !overflow;
}
inline bool from_py(PyObject* o, double& out) {
  if (PyFloat_Check(o)) { out = PyFloat_AS_DOUBLE(o); return true; }
  return false;
}
inline bool from_py(PyObject* o, bool& out) { if (!PyBool_Check(o)) return false; out = o == Py_True; return true; }
inline bool from_py(PyObject* o, Num& out) {
  if (PyBool_Check(o)) { out = Num(o == Py_True); return true; }
  if (PyFloat_Check(o)) { out = Num(PyFloat_AS_DOUBLE(o)); return true; }
  i64 v;
  if (!from_py(o, v)) return false;
  out = Num(v);
  return true;
}
inline bool from_py(PyObject* o, Str& out) {
  if (!PyUnicode_Check(o)) return false;
  Py_ssize_t n;
  const char* c = PyUnicode_AsUTF8AndSize(o, &n);
  if (!c) { PyErr_Clear(); return false; }  // a lone surrogate, which UTF-8 cannot hold: the call stays in CPython
  if (PyUnicode_IS_ASCII(o)) { out = Str(c, (i64)n); return true; }  // a view: the caller keeps it alive for the call
  if (!g_uni) { if (!utf8_env()) return false; g_uni = true; }
  // A copy, never freed, so its cached code point index stays right. The last few str objects copied are
  // remembered (holding a reference, so the address can't be reused for another str): a loop calling a
  // native function with the same long text reuses the copy and its index instead of copying it each call.
  struct Seen { PyObject* o; Str s; };
  static Seen seen[8] = {};
  static int next = 0;
  for (auto& e : seen) if (e.o == o) { out = e.s; return true; }
  out = mkstr(std::string(c, (size_t)n));
  Seen& e = seen[next];
  next = (next + 1) % 8;
  Py_XDECREF(e.o);
  Py_INCREF(o);
  e = {o, out};
  return true;
}
inline bool from_py(PyObject* o, Bytes& out) {
  if (!PyBytes_Check(o)) return false;
  out = Bytes(PyBytes_AS_STRING(o), (i64)PyBytes_GET_SIZE(o));  // a view, like str
  return true;
}
inline bool from_py(PyObject* o, Py& out) { out = Py::borrow(o); return true; }
template <class T> bool from_frozen(PyObject* o, List<T>& out);
template <class T> bool from_py(PyObject* o, List<T>& out) {
  if (!PyList_Check(o)) return PyTuple_Check(o) && !PyTuple_CheckExact(o) && from_frozen(o, out);
  Py_ssize_t n = PyList_GET_SIZE(o);
  out.v->reserve((size_t)n);
  for (Py_ssize_t i = 0; i < n; i++) {
    T x;
    if (!from_py(PyList_GET_ITEM(o, i), x)) return false;
    out.v->push_back(x);
  }
  return true;
}
// Sets cross the boundary with their hash table copied slot for slot, so iteration order stays
// Python's on both sides. That needs Flint's hash to equal CPython's for every element (ints,
// floats, tuples of them); a str set is rebuilt instead (its order is per-process random in CPython).
// flintlang.freeze(): an immutable tuple subclass. Its native form, built on the first call that needs it,
// is kept on the object (one per native type); each later call gets a memcpy-speed deep copy of it (so
// nothing a call does can change what the next call sees) instead of a conversion from Python objects.
template <class T> struct IsList : std::false_type {};
template <class U> struct IsList<List<U>> : std::true_type {};
template <class T> List<T> deep_copy(const List<T>& l) {
  List<T> r;
  if constexpr (IsList<T>::value) { r.v->reserve(l.v->size()); for (auto& x : *l.v) r.v->push_back(deep_copy(x)); }
  else *r.v = *l.v;
  return r;
}
template <class T> void drop_list(PyObject* cap) { delete (List<T>*)PyCapsule_GetPointer(cap, "flint.list"); }
template <class T> bool from_frozen(PyObject* o, List<T>& out) {
  static PyObject* frozen = [] {
    PyObject* m = PyImport_ImportModule("flintlang.hybrid");
    PyObject* t = m ? PyObject_GetAttrString(m, "Frozen") : nullptr;
    Py_XDECREF(m);
    if (!t) PyErr_Clear();
    return t;  // kept for the life of the process
  }();
  if (!frozen || (PyObject*)Py_TYPE(o) != frozen) return false;
  PyObject* d = PyObject_GenericGetDict(o, nullptr);
  if (!d) { PyErr_Clear(); return false; }
  Py dict(d);
  const char* key = typeid(List<T>).name();
  if (PyObject* cap = PyDict_GetItemString(d, key)) {  // borrowed
    out = deep_copy(*(List<T>*)PyCapsule_GetPointer(cap, "flint.list"));
    return true;
  }
  Py_ssize_t n = PyTuple_GET_SIZE(o);
  out.v->reserve((size_t)n);
  for (Py_ssize_t i = 0; i < n; i++) {
    T x;
    if (!from_py(PyTuple_GET_ITEM(o, i), x)) return false;
    out.v->push_back(x);
  }
  PyObject* cap = PyCapsule_New(new List<T>(deep_copy(out)), "flint.list", drop_list<T>);
  if (!cap || PyDict_SetItemString(d, key, cap) < 0) { PyErr_Clear(); Py_XDECREF(cap); return true; }
  Py_DECREF(cap);
  return true;
}
template <class T> bool from_py(PyObject* o, Set<T>& out) {
  if (!PySet_Check(o) && !PyFrozenSet_Check(o)) return false;
#ifndef Py_GIL_DISABLED
  PySetObject* so = (PySetObject*)o;
  auto& im = *out.s;
  im.table = Vec<typename SetImpl<T>::E>((size_t)so->mask + 1);
  im.mask = (size_t)so->mask;
  bool exact = true;
  for (Py_ssize_t i = 0; i <= so->mask && exact; i++) {
    setentry& e = so->table[i];
    if (!e.key) continue;
    auto& d = im.table[(size_t)i];
    if (e.hash == -1) { d.st = 2; d.hash = -1; continue; }
    if (!from_py(e.key, d.key)) return false;
    d.hash = e.hash;
    d.st = 1;
    exact = py_hash(d.key) == e.hash;
  }
  if (exact) { im.fill = so->fill; im.used = so->used; im.finger = so->finger; return true; }
  im = SetImpl<T>();
#else
  if (!std::is_same_v<T, Str>) return false;  // the table cannot be read safely; run the call in CPython
#endif
  Py it(PyObject_GetIter(o));
  PyObject* x;
  while ((x = PyIter_Next(it.o))) { Py hold(x); T v; if (!from_py(x, v)) return false; out.add(v); }
  return !PyErr_Occurred();
}
template <class K, class V> bool from_py(PyObject* o, Dict<K, V>& out) {
  if (!PyDict_CheckExact(o)) return false;  // a Counter or defaultdict reads missing keys its own way: CPython
  PyObject *k, *v;
  Py_ssize_t pos = 0;
  while (PyDict_Next(o, &pos, &k, &v)) {
    K kk; V vv;
    if (!from_py(k, kk) || !from_py(v, vv)) return false;
    out[kk] = vv;
  }
  return true;
}
template <class... Ts> bool from_py(PyObject* o, std::tuple<Ts...>& out) {
  if (!PyTuple_Check(o) || PyTuple_GET_SIZE(o) != (Py_ssize_t)sizeof...(Ts)) return false;
  bool ok = true;
  Py_ssize_t i = 0;
  std::apply([&](auto&... x) { ((ok = ok && from_py(PyTuple_GET_ITEM(o, i++), x)), ...); }, out);
  return ok;
}
inline PyObject* py_set_dummy() {  // CPython's marker for a deleted slot, found by deleting from a set
  static PyObject* dummy = [] {
    Py s(PySet_New(nullptr)), one(PyLong_FromLong(1));
    PySet_Add(s.o, one.o);
    PySet_Discard(s.o, one.o);
    PySetObject* so = (PySetObject*)s.o;
    for (Py_ssize_t i = 0; i <= so->mask; i++) if (so->table[i].hash == -1 && so->table[i].key) return so->table[i].key;
    return (PyObject*)nullptr;
  }();
  return dummy;
}
template <class T> Py to_py(const Set<T>& s) {
  Py r(PySet_New(nullptr));
  auto& im = *s.s;
  bool exact = true;
  s.each([&](const T& k) { exact = exact && !std::is_same_v<T, Str> && py_hash(k) == PyObject_Hash(to_py(k).o); });
#ifndef Py_GIL_DISABLED
  PyObject* dummy = py_set_dummy();
  if (exact && dummy) {
    PySetObject* so = (PySetObject*)r.o;
    if (im.mask + 1 > PySet_MINSIZE) {
      so->table = (setentry*)PyMem_Calloc(im.mask + 1, sizeof(setentry));
      if (!so->table) { so->table = so->smalltable; py_fail(); }
    }
    so->mask = (Py_ssize_t)im.mask;
    for (size_t i = 0; i <= im.mask; i++) {
      auto& e = im.table[i];
      if (e.st == 1) { Py k = to_py(e.key); so->table[i].key = k.o; k.o = nullptr; so->table[i].hash = e.hash; }
      else if (e.st == 2) { so->table[i].key = dummy; so->table[i].hash = -1; }
    }
    so->fill = im.fill;
    so->used = im.used;
    so->finger = im.finger;
    return r;
  }
#else
  if (exact) die("FlintFallback", "a set would come back to Python in a different order");
#endif
  s.each([&](const T& k) { PySet_Add(r.o, to_py(k).o); });
  return r;
}

#ifdef FLINT_EXT
inline void py_out_hook(const char* p, size_t n) {
  PyObject* out = PySys_GetObject("stdout");  // borrowed
  if (!out) return;
  Py s(PyUnicode_DecodeUTF8(p, (Py_ssize_t)n, "surrogateescape"));
  Py r(PyObject_CallMethod(out, "write", "O", s.o));
}
inline Str py_in_hook() {
  // The hybrid runner provides __flint_stdin__ so it can replay stdin if a call falls back.
  Py b(PyImport_ImportModule("builtins"));
  Py f(PyObject_GetAttrString(b.o, "__flint_stdin__"));
  Py data(PyObject_CallNoArgs(f.o));
  char* p;
  Py_ssize_t n;
  if (PyBytes_AsStringAndSize(data.o, &p, &n) < 0) py_fail();
  return mkstr(std::string(p, (size_t)n));
}
// Writes the native output buffer while a Python error is pending (writing calls into Python).
inline void flush_keeping_error() {
  PyObject *t, *v, *tb;
  PyErr_Fetch(&t, &v, &tb);
  flush_out();
  PyErr_Restore(t, v, tb);
}
// Raises a native error in Python as Python raises it: flintlang.hybrid.native_error builds the
// exception (a KeyError holding its key, SystemExit its code, OSError its errno and filename).
inline void py_raise(const FlintRaise& e) {
  Py m(PyImport_ImportModule("flintlang.hybrid"));
  Py inst(m.o ? PyObject_CallMethod(m.o, "native_error", "sss", e.kind, e.msg.c_str(), e.rep.c_str()) : nullptr);
  if (!inst.o) return;  // that failed: its error is set instead
  PyErr_SetObject((PyObject*)Py_TYPE(inst.o), inst.o);
}
#endif
