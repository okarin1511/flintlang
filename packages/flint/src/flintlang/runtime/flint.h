// Flint runtime. Every compiled Flint program includes this one header.
// Containers are handles (a pointer to shared storage), so assignment aliases
// exactly like Python. Memory is never freed: Flint v0 targets short-lived
// programs, and skipping frees is part of why it is fast.
#pragma once
#include <algorithm>
#include <charconv>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <initializer_list>
#include <numeric>
#include <string>
#include <tuple>
#include <utility>
#include <vector>
#include <pthread.h>
#include <unistd.h>

using i64 = int64_t;
constexpr i64 NOARG = INT64_MIN;  // an omitted slice bound

// Flint never frees, so small allocations are a pointer bump from 64 MB chunks.
inline char* g_bump = nullptr;
inline size_t g_left = 0;
inline void* bump(size_t n) {
  n = (n + 15) & ~(size_t)15;
  if (n > (1 << 20)) return malloc(n);
  if (n > g_left) { g_left = (size_t)64 << 20; g_bump = (char*)malloc(g_left); }
  void* p = g_bump;
  g_bump += n;
  g_left -= n;
  return p;
}
template <class T> struct Bump {
  using value_type = T;
  Bump() = default;
  template <class U> Bump(const Bump<U>&) {}
  T* allocate(size_t n) { return (T*)bump(n * sizeof(T)); }
  void deallocate(T* p, size_t n) { if (n * sizeof(T) > (1 << 20)) free(p); }
  template <class U> bool operator==(const Bump<U>&) const { return true; }
  template <class U> bool operator!=(const Bump<U>&) const { return false; }
};
template <class T> using Vec = std::vector<T>;

// Containers are reference-counted handles. A Flint type cannot contain itself, so no cycles
// can form and counting frees everything. Not atomic: a Flint program is single-threaded.
template <class T> struct Rc {
  struct Box { i64 rc; T val; };
  Box* b = nullptr;
  Rc() = default;
  static Rc make() { Rc r; r.b = new Box{1, T()}; return r; }
  Rc(const Rc& o) : b(o.b) { if (b) b->rc++; }
  Rc(Rc&& o) noexcept : b(o.b) { o.b = nullptr; }
  Rc& operator=(const Rc& o) { if (b != o.b) { if (o.b) o.b->rc++; release(); b = o.b; } return *this; }
  Rc& operator=(Rc&& o) noexcept { if (this != &o) { release(); b = o.b; o.b = nullptr; } return *this; }
  ~Rc() { release(); }
  void release() { if (b && --b->rc == 0) delete b; b = nullptr; }
  T* operator->() const { return &b->val; }
  T& operator*() const { return b->val; }
  bool operator==(const Rc& o) const { return b == o.b; }
};

// ---------- output

inline std::string g_out;
// Inside a CPython extension (FLINT_EXT), output and input go through Python's sys.stdout and sys.stdin.
inline void (*g_out_hook)(const char*, size_t) = nullptr;
// True once something outside the process has seen output. Until then a native run that meets
// something only CPython can do exactly (an int past 64 bits) can start over in CPython unseen.
inline bool g_committed = false;
inline size_t g_flush_at = (size_t)1 << 16;  // `flint run` raises this so that a rerun stays possible
inline void flush_out() {
  if (g_out.empty()) { if (!g_out_hook) fflush(stdout); return; }
  g_committed = true;
  if (g_out_hook) g_out_hook(g_out.data(), g_out.size());
  else { fwrite(g_out.data(), 1, g_out.size(), stdout); fflush(stdout); }
  g_out.clear();
}
inline void maybe_flush() { if (g_out.size() > g_flush_at) flush_out(); }

#ifdef FLINT_EXT
// In an extension, errors become Python exceptions instead of ending the process.
struct FlintRaise { const char* kind; std::string msg; };
[[noreturn]] inline void die(const char* kind, const char* msg) { throw FlintRaise{kind, msg}; }
[[noreturn]] inline void die(const char* kind, const std::string& msg) { throw FlintRaise{kind, msg}; }
[[noreturn]] inline void sys_exit(i64 code = 0) { throw FlintRaise{"SystemExit", std::to_string(code)}; }
[[noreturn]] __attribute__((cold, noinline)) inline void beyond_native(const char* why) { throw FlintRaise{"FlintFallback", why}; }
#else
[[noreturn]] inline void die(const char* kind, const char* msg) {
  flush_out();
  fprintf(stderr, "%s: %s\n", kind, msg);
  exit(1);
}
[[noreturn]] inline void die(const char* kind, const std::string& msg) { die(kind, msg.c_str()); }
[[noreturn]] inline void sys_exit(i64 code = 0) { flush_out(); exit((int)code); }
void rerun_in_python(const char* why);
// The program needs something only CPython does exactly (an int past 64 bits, ...). Under `flint run`,
// if no output has left the process yet, it starts over in CPython; otherwise it stops with an error.
[[noreturn]] __attribute__((cold, noinline)) inline void beyond_native(const char* why) {
  rerun_in_python(why);
  flush_out();
  fprintf(stderr, "OverflowError: %s, and Flint's native build cannot continue exactly (it had already "
                  "written output, or was not started by `flint run`; python3 runs this program correctly)\n", why);
  exit(1);
}
#endif

// The CPython minor version whose behaviour the program matches (messages that changed between
// versions); the generated program sets it first thing.
inline int g_py_minor = 13;
[[noreturn]] inline void empty_arg(const char* fn) {
  std::string m = std::string(fn) + (g_py_minor >= 12 ? "() iterable argument is empty" : "() arg is an empty sequence");
  die("ValueError", m.c_str());
}

// A variable read before anything was assigned to it: CPython raises NameError or UnboundLocalError (with
// its own wording and suggestions), so the program reruns there; a standalone binary raises it itself.
[[noreturn]] __attribute__((cold, noinline)) inline bool unbound(const char* name, bool local) {
#ifdef FLINT_EXT
  beyond_native("a variable was read before it was assigned");
#else
  rerun_in_python("a variable was read before it was assigned");
  std::string n(name);
  if (!local) die("NameError", ("name '" + n + "' is not defined").c_str());
  die("UnboundLocalError", (g_py_minor >= 11 ? "cannot access local variable '" + n + "' where it is not associated with a value"
                                             : "local variable '" + n + "' referenced before assignment").c_str());
#endif
}

// 64-bit integer arithmetic, checked: where Python would grow the int, the work moves to CPython.
[[noreturn]] inline void int_overflow() { beyond_native("an int outgrew 64 bits"); }
inline i64 ck_add(i64 a, i64 b) { i64 r; if (__builtin_add_overflow(a, b, &r)) int_overflow(); return r; }
inline i64 ck_sub(i64 a, i64 b) { i64 r; if (__builtin_sub_overflow(a, b, &r)) int_overflow(); return r; }
inline i64 ck_mul(i64 a, i64 b) { i64 r; if (__builtin_mul_overflow(a, b, &r)) int_overflow(); return r; }
inline bool small40(i64 x) { return x >= -((i64)1 << 40) && x <= ((i64)1 << 40); }
inline i64 ck_neg(i64 a) { if (a == INT64_MIN) int_overflow(); return -a; }

// ---------- strings: byte strings, views into memory that is never freed

inline uint64_t r8(const unsigned char* p) { uint64_t v; memcpy(&v, p, 8); return v; }
inline uint64_t r4(const unsigned char* p) { uint32_t v; memcpy(&v, p, 4); return v; }

struct Str {
  const char* p = "";
  i64 n = 0;
  Str() = default;
  constexpr Str(const char* s, i64 len) : p(s), n(len) {}
};
// bytes: the same storage as str, a different Python type (b'..' when printed, ints when indexed).
struct Bytes : Str {
  Bytes() = default;
  constexpr Bytes(const char* s, i64 len) : Str(s, len) {}
  explicit Bytes(Str x) : Str(x) {}
};
inline Str mkstr(const std::string& s) {
  char* m = (char*)bump(s.size() + 1);
  memcpy(m, s.data(), s.size());
  m[s.size()] = 0;
  return Str(m, (i64)s.size());
}
inline bool operator==(Str a, Str b) {
  if (a.n != b.n) return false;
  const unsigned char* x = (const unsigned char*)a.p;
  const unsigned char* y = (const unsigned char*)b.p;
  size_t n = (size_t)a.n;
  if (n >= 8 && n <= 16) return r8(x) == r8(y) && r8(x + n - 8) == r8(y + n - 8);
  if (n >= 4 && n < 8) return r4(x) == r4(y) && r4(x + n - 4) == r4(y + n - 4);
  if (n < 4) { for (size_t i = 0; i < n; i++) if (x[i] != y[i]) return false; return true; }
  return memcmp(x, y, n) == 0;
}
inline bool operator!=(Str a, Str b) { return !(a == b); }
inline int scmp(Str a, Str b) {
  int c = memcmp(a.p, b.p, (size_t)std::min(a.n, b.n));
  return c ? c : (a.n < b.n ? -1 : a.n > b.n ? 1 : 0);
}
inline bool operator<(Str a, Str b) { return scmp(a, b) < 0; }
inline bool operator>(Str a, Str b) { return scmp(a, b) > 0; }
inline bool operator<=(Str a, Str b) { return scmp(a, b) <= 0; }
inline bool operator>=(Str a, Str b) { return scmp(a, b) >= 0; }

struct CharTab { char t[256]; constexpr CharTab() : t() { for (int i = 0; i < 256; i++) t[i] = (char)i; } };
inline constexpr CharTab g_ct{};
inline Str ch1(unsigned char c) { return Str(g_ct.t + c, 1); }

// ---------- hashing

inline uint64_t mix(uint64_t x) {
  x ^= x >> 33; x *= 0xff51afd7ed558ccdULL; x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53ULL; x ^= x >> 33;
  return x;
}
inline uint64_t fhash(i64 x) { return mix((uint64_t)x); }
inline uint64_t fhash(bool x) { return mix(x); }
inline uint64_t fhash(double x) { uint64_t u; memcpy(&u, &x, 8); return mix(u); }
inline uint64_t mum(uint64_t a, uint64_t b) { __uint128_t r = (__uint128_t)a * b; return (uint64_t)(r >> 64) ^ (uint64_t)r; }
// wyhash-style: fixed-size overlapping loads, no calls for short keys.
inline uint64_t fhash(Str s) {
  const unsigned char* p = (const unsigned char*)s.p;
  size_t n = (size_t)s.n;
  uint64_t a, b, seed = 0x9E3779B97F4A7C15ULL;
  if (n <= 16) {
    if (n >= 4) {
      size_t q = (n >> 3) << 2;
      a = (r4(p) << 32) | r4(p + q);
      b = (r4(p + n - 4) << 32) | r4(p + n - 4 - q);
    } else if (n > 0) {
      a = ((uint64_t)p[0] << 16) | ((uint64_t)p[n >> 1] << 8) | p[n - 1];
      b = 0;
    } else a = b = 0;
  } else {
    size_t i = n;
    while (i > 16) { seed = mum(r8(p) ^ 0xa0761d6478bd642fULL, r8(p + 8) ^ seed); p += 16; i -= 16; }
    a = r8(p + i - 16);
    b = r8(p + i - 8);
  }
  return mum(a ^ 0xa0761d6478bd642fULL, b ^ seed ^ n ^ 0xe7037ed1a0b428dbULL);
}
template <class... Ts> uint64_t fhash(const std::tuple<Ts...>& t) {
  uint64_t h = 0;
  std::apply([&](const auto&... x) { ((h = mix(h * 31 + fhash(x))), ...); }, t);
  return h;
}

// ---------- list: List<bool> stores bytes so element references work

template <class T> struct StoreT { using type = T; };
// A byte-sized bool that, unlike uint8_t, does not alias every other object,
// so the optimizer can keep list metadata in registers across stores.
struct B8 {
  uint8_t x = 0;
  B8() = default;
  B8(bool b) : x(b) {}
  operator bool() const { return x; }
  B8& operator=(bool b) { x = b; return *this; }
};
template <> struct StoreT<bool> { using type = B8; };
template <class T> using Store = typename StoreT<T>::type;

template <class T> struct List {
  Rc<Vec<Store<T>>> v;
  List() : v(Rc<Vec<Store<T>>>::make()) {}
  List(std::initializer_list<T> xs) : v(Rc<Vec<Store<T>>>::make()) {
    v->reserve(xs.size());
    for (auto& x : xs) v->push_back(x);
  }
  i64 size() const { return (i64)v->size(); }
  Store<T>& operator[](i64 i) const {
    i64 n = (i64)v->size();
    if (__builtin_expect((uint64_t)i >= (uint64_t)n, 0)) {
      if (i < 0 && i + n >= 0) i += n;
      else die("IndexError", "list index out of range");
    }
    return (*v)[i];
  }
  void append(const T& x) const { v->push_back(x); }
  T pop() const {
    if (v->empty()) die("IndexError", "pop from empty list");
    T x = v->back();
    v->pop_back();
    return x;
  }
  T pop(i64 i) const {
    T x = (*this)[i];
    v->erase(v->begin() + (i < 0 ? i + size() : i));
    return x;
  }
  void del(i64 i) const { pop(i); }
  void insert(i64 i, const T& x) const {
    i64 n = size();
    if (i < 0) i = std::max<i64>(0, i + n);
    v->insert(v->begin() + std::min(i, n), x);
  }
  void extend(const List& o) const { auto c = *o.v; v->insert(v->end(), c.begin(), c.end()); }
  void reverse() const { std::reverse(v->begin(), v->end()); }
  void clear() const { v->clear(); }
  List copy() const { List r; *r.v = *v; return r; }
  i64 index(const T& x, i64 start = 0, i64 stop = NOARG) const {
    i64 n = size();
    if (start < 0) start = std::max<i64>(0, start + n);
    i64 end = stop == NOARG ? n : stop < 0 ? std::max<i64>(0, stop + n) : std::min(stop, n);
    for (i64 i = start; i < end; i++) if ((T)(*v)[i] == x) return i;
    die("ValueError", "value is not in list");
  }
  i64 count(const T& x) const { i64 c = 0; for (auto& y : *v) c += ((T)y == x); return c; }
};
template <class T> bool operator==(const List<T>& a, const List<T>& b) { return *a.v == *b.v; }
template <class T> bool operator!=(const List<T>& a, const List<T>& b) { return !(a == b); }
// list_richcompare: the first items that differ (by ==) decide, else the lengths do.
template <class T, class F> bool l_order(const List<T>& a, const List<T>& b, F op) {
  size_t n = std::min(a.v->size(), b.v->size()), i = 0;
  while (i < n && (T)(*a.v)[i] == (T)(*b.v)[i]) i++;
  if (i < n) return op((T)(*a.v)[i], (T)(*b.v)[i]);
  return op(a.v->size(), b.v->size());
}
template <class T> bool operator<(const List<T>& a, const List<T>& b) { return l_order(a, b, [](const auto& x, const auto& y) { return x < y; }); }
template <class T> bool operator<=(const List<T>& a, const List<T>& b) { return l_order(a, b, [](const auto& x, const auto& y) { return x <= y; }); }
template <class T> bool operator>(const List<T>& a, const List<T>& b) { return l_order(a, b, [](const auto& x, const auto& y) { return x > y; }); }
template <class T> bool operator>=(const List<T>& a, const List<T>& b) { return l_order(a, b, [](const auto& x, const auto& y) { return x >= y; }); }

template <class T> List<T> l_fill(i64 n, const T& x) { List<T> r; if (n > 0) r.v->assign((size_t)n, x); return r; }
template <class T> List<T> l_mul(const List<T>& l, i64 n) {
  List<T> r;
  for (i64 i = 0; i < n; i++) r.v->insert(r.v->end(), l.v->begin(), l.v->end());
  return r;
}
template <class T> List<T> l_add(const List<T>& a, const List<T>& b) {
  List<T> r;
  r.v->reserve(a.v->size() + b.v->size());
  r.v->insert(r.v->end(), a.v->begin(), a.v->end());
  r.v->insert(r.v->end(), b.v->begin(), b.v->end());
  return r;
}
inline void norm_slice(i64 n, i64& lo, i64& hi, i64 step) {
  if (step > 0) {
    lo = lo == NOARG ? 0 : lo < 0 ? std::max<i64>(0, lo + n) : std::min(lo, n);
    hi = hi == NOARG ? n : hi < 0 ? std::max<i64>(0, hi + n) : std::min(hi, n);
  } else {
    lo = lo == NOARG ? n - 1 : lo < 0 ? std::max<i64>(-1, lo + n) : std::min(lo, n - 1);
    hi = hi == NOARG ? -1 : hi < 0 ? std::max<i64>(-1, hi + n) : std::min(hi, n - 1);
  }
}
template <class T> List<T> l_slice(const List<T>& l, i64 lo, i64 hi, i64 step = 1) {
  if (step == 0) die("ValueError", "slice step cannot be zero");
  norm_slice(l.size(), lo, hi, step);
  List<T> r;
  if (step == 1) { if (hi > lo) r.v->assign(l.v->begin() + lo, l.v->begin() + hi); return r; }
  for (i64 i = lo; step > 0 ? i < hi : i > hi; i += step) r.v->push_back((*l.v)[i]);
  return r;
}
template <class T> void l_setslice(const List<T>& l, i64 lo, i64 hi, i64 step, const List<T>& src) {
  auto data = *src.v;
  if (step == 1) {
    norm_slice(l.size(), lo, hi, 1);
    if (hi < lo) hi = lo;
    l.v->erase(l.v->begin() + lo, l.v->begin() + hi);
    l.v->insert(l.v->begin() + lo, data.begin(), data.end());
    return;
  }
  norm_slice(l.size(), lo, hi, step);
  size_t j = 0;
  for (i64 i = lo; step > 0 ? i < hi : i > hi; i += step, j++) {
    if (j >= data.size()) die("ValueError", "attempt to assign sequence of wrong size to extended slice");
    (*l.v)[i] = data[j];
  }
  if (j != data.size()) die("ValueError", "attempt to assign sequence of wrong size to extended slice");
}
inline i64 range_step(i64 s) { if (s == 0) die("ValueError", "range() arg 3 must not be zero"); return s; }
template <class T> List<T> l_range(i64 a, i64 b, i64 s = 1) {
  range_step(s);
  List<T> r;
  for (i64 i = a; s > 0 ? i < b : i > b; i += s) r.v->push_back(i);
  return r;
}

// ---------- dict: insertion-ordered entries plus an open-addressing index

template <class V> V dflt() { return V(); }

// Each slot carries 32 bits of the key's hash, so a probe only touches the key
// itself when the hashes already match. Erased slots become tombstones (-2).
struct Slot { int32_t e; uint32_t h; };
// KeyError(key), with the key's repr as CPython prints it (defined after repr below).
template <class K> [[noreturn]] void key_error(const K& k);
// What a dict is in Python, which decides what reading a missing key does.
enum DictFlavor : uint8_t { D_DICT, D_COUNTER, D_INT, D_FLOAT, D_STR, D_LIST, D_SET, D_BOOL };  // D_INT..: defaultdict(int)...
template <class K, class V> struct DictImpl {
  // Dense mode (int keys only): while keys stay small and non-negative, direct[k] holds the entry
  // index and a lookup is one array read. The first key outside that range switches to hashing.
  static constexpr bool kInt = std::is_same_v<K, i64>;
  Vec<K> keys;
  std::vector<Store<V>> vals;
  Vec<uint8_t> dead;
  Vec<Slot> slots;
  Vec<int32_t> direct;
  uint64_t mask = 7;
  i64 live = 0;
  bool dense = kInt;
  uint8_t flavor = D_DICT;
  DictImpl() { if (!kInt) slots.assign(8, Slot{-1, 0}); }
  i64 find(const K& k) const {
    if constexpr (kInt) {
      if (dense) {
        if ((uint64_t)k < direct.size()) { int32_t e = direct[(size_t)k]; return e >= 0 ? e : -1; }
        return -1;
      }
    }
    i64 r = find(k, fhash(k));
    return r >= 0 ? r : -1;
  }
  i64 find(const K& k, uint64_t h) const {
    uint64_t i = h & mask;
    uint32_t h32 = (uint32_t)(h >> 32);
    while (true) {
      Slot sl = slots[i];
      if (sl.e == -1) return -1 - (i64)i;
      if (sl.e >= 0 && sl.h == h32 && keys[sl.e] == k) return sl.e;
      i = (i + 1) & mask;
    }
  }
  void rebuild(size_t ns) {
    slots.assign(ns, Slot{-1, 0});
    mask = ns - 1;
    for (size_t e = 0; e < keys.size(); e++) {
      if (dead[e]) continue;
      uint64_t h = fhash(keys[e]);
      uint64_t i = h & mask;
      while (slots[i].e != -1) i = (i + 1) & mask;
      slots[i] = Slot{(int32_t)e, (uint32_t)(h >> 32)};
    }
  }
  void to_hashed() {
    dense = false;
    direct = Vec<int32_t>();
    size_t ns = 8;
    while (ns * 3 < (keys.size() + 1) * 4) ns *= 2;
    rebuild(ns);
  }
  Store<V>& append(const K& k) {
    keys.push_back(k);
    vals.push_back(dflt<V>());
    dead.push_back(0);
    live++;
    return vals.back();
  }
  Store<V>& ref(const K& k) {
    if constexpr (kInt) {
      if (dense) {
        if ((uint64_t)k < direct.size()) {
          int32_t e = direct[(size_t)k];
          if (e >= 0) return vals[e];
          direct[(size_t)k] = (int32_t)keys.size();
          return append(k);
        }
        if (k >= 0 && (uint64_t)k < 16 * keys.size() + 65536) {  // at most 4 bytes per possible key
          direct.resize(std::max<size_t>((size_t)k + 1, direct.size() * 2), -1);
          direct[(size_t)k] = (int32_t)keys.size();
          return append(k);
        }
        to_hashed();
      }
    }
    uint64_t h = fhash(k);
    i64 r = find(k, h);
    if (r >= 0) return vals[r];
    if ((keys.size() + 1) * 4 > slots.size() * 3) { rebuild(slots.size() * 2); r = find(k, h); }
    slots[-1 - r] = Slot{(int32_t)keys.size(), (uint32_t)(h >> 32)};
    return append(k);
  }
  bool erase(const K& k) {
    if constexpr (kInt) {
      if (dense) {
        i64 e = find(k);
        if (e < 0) return false;
        direct[(size_t)k] = -1;
        dead[e] = 1;
        live--;
        return true;
      }
    }
    uint64_t h = fhash(k);
    uint64_t i = h & mask;
    while (true) {
      Slot sl = slots[i];
      if (sl.e == -1) return false;
      if (sl.e >= 0 && sl.h == (uint32_t)(h >> 32) && keys[sl.e] == k) {
        dead[sl.e] = 1;
        slots[i].e = -2;
        live--;
        return true;
      }
      i = (i + 1) & mask;
    }
  }
};

template <class K, class V> struct Dict {
  Rc<DictImpl<K, V>> d;
  Dict() : d(Rc<DictImpl<K, V>>::make()) {}
  Dict(std::initializer_list<std::pair<K, V>> xs) : d(Rc<DictImpl<K, V>>::make()) { for (auto& [k, v] : xs) d->ref(k) = v; }
  i64 size() const { return d->live; }
  Store<V>& operator[](const K& k) const {
    if constexpr (DictImpl<K, V>::kInt) {  // inline fast path: dense key already present
      auto* im = &*d;
      if (im->dense && (uint64_t)k < im->direct.size()) { int32_t e = im->direct[(size_t)k]; if (e >= 0) return im->vals[e]; }
    }
    return d->ref(k);
  }
  // d[k] as a value: a missing key is a KeyError in a dict, 0 (not stored) in a Counter, and a new
  // default entry in a defaultdict. A copy (containers are handles, so it shares their storage): a
  // reference could dangle when a later read in the same expression adds an entry.
  V at(const K& k) const {
    if constexpr (DictImpl<K, V>::kInt) {
      auto* im = &*d;
      if (im->dense && (uint64_t)k < im->direct.size()) { int32_t e = im->direct[(size_t)k]; if (e >= 0) return im->vals[e]; }
    }
    i64 r = d->find(k);
    if (r >= 0) return d->vals[r];
    return missing(k);
  }
  __attribute__((noinline)) V missing(const K& k) const {
    if (d->flavor == D_DICT) key_error(k);
    if (d->flavor == D_COUNTER) return dflt<V>();
    return d->ref(k);
  }
  // d[k] op= v: reads d[k] first (a KeyError in a plain dict), then stores.
  Store<V>& aug(const K& k) const {
    if (d->flavor == D_DICT) { i64 r = d->find(k); if (r < 0) key_error(k); return d->vals[r]; }
    return d->ref(k);
  }
  bool has(const K& k) const { return d->find(k) >= 0; }
  V get(const K& k, const V& dv) const { i64 r = d->find(k); return r >= 0 ? (V)d->vals[r] : dv; }
  Store<V>& setdefault(const K& k, const V& dv) const {
    i64 r = d->find(k);
    if (r >= 0) return d->vals[r];
    auto& x = d->ref(k);
    x = dv;
    return x;
  }
  V pop(const K& k) const {
    i64 r = d->find(k);
    if (r < 0) key_error(k);
    V x = d->vals[r];
    d->erase(k);
    return x;
  }
  V pop(const K& k, const V& dv) const { return has(k) ? pop(k) : dv; }
  void erase(const K& k) const { if (!d->erase(k)) key_error(k); }
  template <class F> void each(F f) const {
    for (size_t e = 0; e < d->keys.size(); e++) if (!d->dead[e]) f(d->keys[e], d->vals[e]);
  }
  List<K> keys() const { List<K> r; r.v->reserve(d->live); each([&](const K& k, auto&) { r.v->push_back(k); }); return r; }
  List<V> values() const { List<V> r; r.v->reserve(d->live); each([&](const K&, auto& v) { r.v->push_back(v); }); return r; }
  List<std::tuple<K, V>> items() const {
    List<std::tuple<K, V>> r;
    r.v->reserve(d->live);
    each([&](const K& k, auto& v) { r.v->push_back(std::tuple<K, V>(k, (V)v)); });
    return r;
  }
  List<std::tuple<K, V>> most_common(i64 n = NOARG) const {
    auto r = items();
    std::stable_sort(r.v->begin(), r.v->end(), [](auto& a, auto& b) { return std::get<1>(a) > std::get<1>(b); });
    if (n != NOARG && n < r.size()) r.v->resize((size_t)std::max<i64>(0, n));
    return r;
  }
  void update(const Dict& o) const { o.each([&](const K& k, auto& v) { d->ref(k) = v; }); }
  void clear() const { uint8_t f = d->flavor; *d = DictImpl<K, V>(); d->flavor = f; }
  Dict copy() const { Dict r; r.d->flavor = d->flavor; update_into(r); return r; }
  void update_into(const Dict& r) const { each([&](const K& k, auto& v) { r.d->ref(k) = v; }); }
};

// ---------- set: CPython's own hash table (Objects/setobject.c), so iteration order is Python's

// CPython's hash values for the types whose hash is deterministic. str hashes are randomized per
// process in CPython, so any order is one Python could print; Flint uses its own string hash.
inline i64 py_hash(i64 x) {
  const i64 M = ((i64)1 << 61) - 1;
  if (x > -M && x < M) return x == -1 ? -2 : x;
  uint64_t a = x < 0 ? (uint64_t)0 - (uint64_t)x : (uint64_t)x;
  i64 h = (i64)(a % (uint64_t)M);
  if (x < 0) h = -h;
  return h == -1 ? -2 : h;
}
inline i64 py_hash(bool b) { return b; }
inline i64 py_hash(B8 b) { return b.x; }
inline i64 py_hash(double v) {  // _Py_HashDouble
  const uint64_t M = ((uint64_t)1 << 61) - 1;
  if (!std::isfinite(v)) return std::isinf(v) ? (v > 0 ? 314159 : -314159) : 0;
  int e;
  double m = std::frexp(v, &e);
  int sign = 1;
  if (m < 0) { sign = -1; m = -m; }
  uint64_t x = 0;
  while (m) {
    x = ((x << 28) & M) | x >> (61 - 28);
    m *= 268435456.0;
    e -= 28;
    uint64_t y = (uint64_t)m;
    m -= (double)y;
    x += y;
    if (x >= M) x -= M;
  }
  e = e >= 0 ? e % 61 : 61 - 1 - ((-1 - e) % 61);
  x = ((x << e) & M) | x >> (61 - e);
  x = x * (uint64_t)(i64)sign;
  if (x == (uint64_t)-1) x = (uint64_t)-2;
  return (i64)x;
}
inline i64 py_hash(Str s) { i64 h = (i64)fhash(s); return h == -1 ? -2 : h; }
template <class... Ts> i64 py_hash(const std::tuple<Ts...>& t) {  // tuplehash (xxHash-based, 3.8+)
  uint64_t acc = 2870177450012600261ULL;
  std::apply([&](const auto&... x) {
    ((acc += (uint64_t)py_hash(x) * 14029467366897019727ULL, acc = (acc << 31) | (acc >> 33),
      acc *= 11400714785074694791ULL), ...);
  }, t);
  acc += (uint64_t)sizeof...(Ts) ^ (2870177450012600261ULL ^ 3527539UL);
  return acc == (uint64_t)-1 ? 1546275796 : (i64)acc;
}

template <class T> struct SetImpl {
  struct E { i64 hash = 0; T key{}; uint8_t st = 0; };  // st: 0 unused, 1 active, 2 dummy (hash -1)
  static constexpr size_t LP = 9;                         // LINEAR_PROBES
  Vec<E> table;
  size_t mask = 7;
  i64 fill = 0, used = 0, finger = 0;
  SetImpl() : table(8) {}
  i64 lookup(const T& k, i64 h) const {
    size_t m = mask, i = (size_t)h & m;
    uint64_t perturb = (uint64_t)h;
    while (true) {
      size_t probes = i + LP <= m ? LP : 0;
      const E* e = &table[i];
      for (size_t j = 0; j <= probes; j++, e++) {
        if (e->st == 0) return -1;
        if (e->hash == h && e->st == 1 && e->key == k) return e - table.data();
      }
      perturb >>= 5;
      i = (i * 5 + 1 + perturb) & m;
    }
  }
  static void insert_clean(Vec<E>& tab, size_t m, const T& k, i64 h) {
    uint64_t perturb = (uint64_t)h;
    size_t i = (size_t)h & m;
    while (true) {
      E* e = &tab[i];
      if (e->st == 0) { e->key = k; e->hash = h; e->st = 1; return; }
      if (i + LP <= m)
        for (size_t j = 0; j < LP; j++) { e++; if (e->st == 0) { e->key = k; e->hash = h; e->st = 1; return; } }
      perturb >>= 5;
      i = (i * 5 + 1 + perturb) & m;
    }
  }
  void resize(i64 minused) {
    size_t ns = 8;
    while (ns <= (size_t)minused) ns <<= 1;
    Vec<E> old(ns);
    old.swap(table);
    mask = ns - 1;
    fill = used;
    for (auto& e : old) if (e.st == 1) insert_clean(table, mask, e.key, e.hash);
  }
  bool add(const T& k, i64 h) {
    size_t m = mask, i = (size_t)h & m;
    uint64_t perturb = (uint64_t)h;
    E* freeslot = nullptr;
    E* e;
    while (true) {
      size_t probes = i + LP <= m ? LP : 0;
      e = &table[i];
      for (size_t j = 0; j <= probes; j++, e++) {
        if (e->st == 0) goto found;
        if (e->hash == h && e->st == 1) { if (e->key == k) return false; }
        else if (e->st == 2) freeslot = e;  // the last dummy on the probe path (CPython 3.10+)
      }
      perturb >>= 5;
      i = (i * 5 + 1 + perturb) & m;
    }
  found:
    if (freeslot) { freeslot->key = k; freeslot->hash = h; freeslot->st = 1; used++; return true; }
    e->key = k; e->hash = h; e->st = 1;
    fill++; used++;
    if ((size_t)fill * 5 < m * 3) return true;
    resize(used > 50000 ? used * 2 : used * 4);
    return true;
  }
  bool discard(const T& k, i64 h) {
    i64 i = lookup(k, h);
    if (i < 0) return false;
    E& e = table[(size_t)i];
    e.st = 2; e.hash = -1; e.key = T{};
    used--;
    return true;
  }
  void merge(const SetImpl& o) {  // set_merge
    if (&o == this || o.used == 0) return;
    if ((fill + o.used) * 5 >= (i64)mask * 3) resize((used + o.used) * 2);
    if (fill == 0 && mask == o.mask && o.fill == o.used) {
      for (size_t i = 0; i <= o.mask; i++) if (o.table[i].st == 1) table[i] = o.table[i];
      fill = o.fill; used = o.used;
      return;
    }
    if (fill == 0) {
      fill = used = o.used;
      for (auto& e : o.table) if (e.st == 1) insert_clean(table, mask, e.key, e.hash);
      return;
    }
    for (auto& e : o.table) if (e.st == 1) add(e.key, e.hash);
  }
  void clear() { table = Vec<E>(8); mask = 7; fill = used = 0; }
  void swap_body(SetImpl& o) { table.swap(o.table); std::swap(mask, o.mask); std::swap(fill, o.fill); std::swap(used, o.used); }
};

template <class T> struct Set {
  Rc<SetImpl<T>> s;
  Set() : s(Rc<SetImpl<T>>::make()) {}
  Set(std::initializer_list<T> xs) : s(Rc<SetImpl<T>>::make()) { for (auto& x : xs) add(x); }
  i64 size() const { return s->used; }
  void add(const T& x) const { s->add(x, py_hash(x)); }
  bool has(const T& x) const { return s->lookup(x, py_hash(x)) >= 0; }
  bool discard_(const T& x) const { return s->discard(x, py_hash(x)); }
  void discard(const T& x) const { discard_(x); }
  void remove(const T& x) const { if (!discard_(x)) die("KeyError", "key not found in set"); }
  void clear() const { s->clear(); }
  T pop() const {
    auto& im = *s;
    if (im.used == 0) die("KeyError", "pop from an empty set");
    size_t i = (size_t)im.finger & im.mask;
    while (im.table[i].st != 1) { i++; if (i > im.mask) i = 0; }
    T x = im.table[i].key;
    im.table[i].st = 2; im.table[i].hash = -1; im.table[i].key = T{};
    im.used--;
    im.finger = (i64)i + 1;
    return x;
  }
  template <class F> void each(F f) const { for (auto& e : s->table) if (e.st == 1) f(e.key); }
  List<T> keys() const { List<T> r; r.v->reserve((size_t)s->used); each([&](const T& k) { r.v->push_back(k); }); return r; }
  Set copy() const { Set r; r.s->merge(*s); return r; }
  // set_update_internal: a set merges, a dict pre-sizes, anything else adds one by one.
  void update(const Set& o) const { s->merge(*o.s); }
  void update(const List<T>& xs) const { for (auto& x : *xs.v) add(x); }
  template <class V> void update(const Dict<T, V>& d) const {
    if ((s->fill + d.size()) * 5 >= (i64)s->mask * 3) s->resize((s->used + d.size()) * 2);
    d.each([&](const T& k, auto&) { add(k); });
  }
  void update(Str str) const;
};
template <class T> bool operator==(const Set<T>& a, const Set<T>& b) {
  if (a.size() != b.size()) return false;
  bool ok = true;
  a.each([&](const T& k) { ok = ok && b.has(k); });
  return ok;
}
template <class T> bool operator!=(const Set<T>& a, const Set<T>& b) { return !(a == b); }
template <class T> bool set_le(const Set<T>& a, const Set<T>& b) {  // a.issubset(b)
  if (a.size() > b.size()) return false;
  bool ok = true;
  a.each([&](const T& k) { ok = ok && b.has(k); });
  return ok;
}
template <class T> bool operator<=(const Set<T>& a, const Set<T>& b) { return set_le(a, b); }
template <class T> bool operator>=(const Set<T>& a, const Set<T>& b) { return set_le(b, a); }
template <class T> bool operator<(const Set<T>& a, const Set<T>& b) { return a.size() < b.size() && set_le(a, b); }
template <class T> bool operator>(const Set<T>& a, const Set<T>& b) { return b.size() < a.size() && set_le(b, a); }
// A set display of three or more constants is a frozenset constant merged into a new set. The
// compiler builds that frozenset twice: from the elements, then (merging constants) from its own order.
template <class T> Set<T> set_const(std::initializer_list<T> xs) {
  Set<T> f1(xs), f2;
  f1.each([&](const T& k) { f2.add(k); });
  Set<T> r;
  r.update(f2);
  return r;
}
template <class T> Set<T> set_from(const Set<T>& o) { return o.copy(); }
template <class T> Set<T> set_from(const List<T>& l) { Set<T> s; s.update(l); return s; }
template <class K, class V> Set<K> set_from(const Dict<K, V>& d) { Set<K> s; s.update(d); return s; }

// The set algebra, step for step as CPython does it (the order of the result is observable).
template <class T, class B> void s_union_one(const Set<T>& x, const Set<T>& a, const B& b) {
  if constexpr (std::is_same_v<B, Set<T>>) { if (b.s.b == a.s.b) return; }  // a | a is a copy of a
  x.update(b);
}
template <class T, class... R> Set<T> s_union(const Set<T>& a, const R&... r) {
  Set<T> x = a.copy();
  (s_union_one(x, a, r), ...);
  return x;
}
template <class T> Set<T> s_inter2(const Set<T>& a, const Set<T>& b) {
  if (a.s.b == b.s.b) return a.copy();
  Set<T> r;
  const Set<T>* so = &a; const Set<T>* other = &b;
  if (b.size() > a.size()) std::swap(so, other);
  other->each([&](const T& k) { if (so->has(k)) r.add(k); });
  return r;
}
template <class T> Set<T> s_inter2(const Set<T>& a, const List<T>& b) {
  Set<T> r;
  for (auto& x : *b.v) if (a.has(x)) { r.add(x); if (r.size() >= a.size()) break; }
  return r;
}
template <class T, class V> Set<T> s_inter2(const Set<T>& a, const Dict<T, V>& b) { return s_inter2(a, b.keys()); }
template <class T> Set<T> s_inter(const Set<T>& a) { return a.copy(); }
template <class T, class... R> Set<T> s_inter(const Set<T>& a, const R&... r) {
  Set<T> x = a;
  ((x = s_inter2(x, r)), ...);
  return x;
}
template <class T, class... R> void s_inter_update(const Set<T>& a, const R&... r) {
  Set<T> t = s_inter(a, r...);
  if (t.s.b != a.s.b) a.s->swap_body(*t.s);
}
template <class T> void s_diff_update1(const Set<T>& a, const Set<T>& b) {
  if (a.s.b == b.s.b) { a.clear(); return; }
  b.each([&](const T& k) { a.discard_(k); });
}
template <class T> void s_diff_update1(const Set<T>& a, const List<T>& b) { for (auto& x : *b.v) a.discard_(x); }
template <class T, class V> void s_diff_update1(const Set<T>& a, const Dict<T, V>& b) { s_diff_update1(a, b.keys()); }
template <class T> void s_diff_shrink(const Set<T>& a) {
  auto& im = *a.s;
  if ((size_t)(im.fill - im.used) <= im.mask / 4) return;
  im.resize(im.used > 50000 ? im.used * 2 : im.used * 4);
}
template <class T, class... R> void s_diff_update(const Set<T>& a, const R&... r) { ((s_diff_update1(a, r), s_diff_shrink(a)), ...); }
template <class T, class B> Set<T> s_copy_and_diff(const Set<T>& a, const B& b) { Set<T> r = a.copy(); s_diff_update(r, b); return r; }
template <class T, class B> Set<T> s_diff2(const Set<T>& a, const B& b, i64 other_size, bool lookup) {
  if (!lookup || (a.size() >> 2) > other_size) return s_copy_and_diff(a, b);
  Set<T> r;
  a.each([&](const T& k) { if (!contains(b, k)) r.add(k); });
  return r;
}
template <class T> Set<T> s_diff1(const Set<T>& a, const Set<T>& b) { return s_diff2(a, b, b.size(), true); }
template <class T, class V> Set<T> s_diff1(const Set<T>& a, const Dict<T, V>& b) { return s_diff2(a, b, b.size(), true); }
template <class T> Set<T> s_diff1(const Set<T>& a, const List<T>& b) { return s_copy_and_diff(a, b); }
template <class T> Set<T> s_diff(const Set<T>& a) { return a.copy(); }
template <class T, class B, class... R> Set<T> s_diff(const Set<T>& a, const B& b, const R&... r) {
  Set<T> x = s_diff1(a, b);
  (s_diff_update(x, r), ...);
  return x;
}
template <class T> void s_symdiff_update(const Set<T>& a, const Set<T>& b) {
  if (a.s.b == b.s.b) { a.clear(); return; }
  b.each([&](const T& k) { if (!a.discard_(k)) a.add(k); });
}
template <class T> void s_symdiff_update(const Set<T>& a, const List<T>& b) { s_symdiff_update(a, set_from(b)); }
template <class T, class V> void s_symdiff_update(const Set<T>& a, const Dict<T, V>& b) {
  b.each([&](const T& k, auto&) { if (!a.discard_(k)) a.add(k); });
}
template <class T, class B> Set<T> s_symdiff(const Set<T>& a, const B& b) { Set<T> r; r.update(b); s_symdiff_update(r, a); return r; }
template <class T> bool s_issubset(const Set<T>& a, const Set<T>& b) { return set_le(a, b); }
template <class T> bool s_issubset(const Set<T>& a, const List<T>& b) { return set_le(a, set_from(b)); }
template <class T, class V> bool s_issubset(const Set<T>& a, const Dict<T, V>& b) { return set_le(a, set_from(b)); }
template <class T> bool s_issuperset(const Set<T>& a, const Set<T>& b) { return set_le(b, a); }
template <class T> bool s_issuperset(const Set<T>& a, const List<T>& b) { for (auto& x : *b.v) if (!a.has(x)) return false; return true; }
template <class T, class V> bool s_issuperset(const Set<T>& a, const Dict<T, V>& b) { return s_issuperset(a, b.keys()); }
template <class T> bool s_isdisjoint(const Set<T>& a, const Set<T>& b) {
  const Set<T>* x = &a; const Set<T>* y = &b;
  if (x->size() > y->size()) std::swap(x, y);
  bool ok = true;
  x->each([&](const T& k) { ok = ok && !y->has(k); });
  return ok;
}
template <class T> bool s_isdisjoint(const Set<T>& a, const List<T>& b) { for (auto& x : *b.v) if (a.has(x)) return false; return true; }
template <class T, class V> bool s_isdisjoint(const Set<T>& a, const Dict<T, V>& b) { return s_isdisjoint(a, b.keys()); }

template <class T> struct Deque {
  struct Impl { Vec<Store<T>> v; size_t head = 0; };
  Rc<Impl> d;
  Deque() : d(Rc<Impl>::make()) {}
  i64 size() const { return (i64)(d->v.size() - d->head); }
  void append(const T& x) const { d->v.push_back(x); }
  void appendleft(const T& x) const {
    if (d->head > 0) d->v[--d->head] = x;
    else d->v.insert(d->v.begin(), x);
  }
  T popleft() const {
    if (d->head >= d->v.size()) die("IndexError", "pop from an empty deque");
    T x = d->v[d->head++];
    if (d->head > 4096 && d->head * 2 > d->v.size()) { d->v.erase(d->v.begin(), d->v.begin() + d->head); d->head = 0; }
    return x;
  }
  T pop() const {
    if (d->head >= d->v.size()) die("IndexError", "pop from an empty deque");
    T x = d->v.back();
    d->v.pop_back();
    return x;
  }
  Store<T>& operator[](i64 i) const {
    i64 n = size();
    if (i < 0) i += n;
    if ((uint64_t)i >= (uint64_t)n) die("IndexError", "deque index out of range");
    return d->v[d->head + i];
  }
};
template <class T> Deque<T> deque_from(const List<T>& l) { Deque<T> r; r.d->v.assign(l.v->begin(), l.v->end()); return r; }

template <class T> struct Iter {
  List<T> l;
  i64 i = 0;
  T next() { if (i >= l.size()) die("StopIteration", "iterator is exhausted"); return (*l.v)[i++]; }
};

// ---------- len, truthiness, membership

inline i64 len(Str s) { return s.n; }
template <class T> i64 len(const List<T>& x) { return x.size(); }
template <class K, class V> i64 len(const Dict<K, V>& x) { return x.size(); }
template <class T> i64 len(const Set<T>& x) { return x.size(); }
template <class T> i64 len(const Deque<T>& x) { return x.size(); }
template <class... Ts> i64 len(const std::tuple<Ts...>&) { return sizeof...(Ts); }

inline bool truthy(bool x) { return x; }
inline bool truthy(uint8_t x) { return x; }
inline bool truthy(B8 x) { return x.x; }
inline bool truthy(i64 x) { return x != 0; }
inline bool truthy(double x) { return x != 0; }
inline bool truthy(Str s) { return s.n > 0; }
template <class T> bool truthy(const T& x) { return len(x) > 0; }

inline bool contains(Str s, Str sub) {
  if (sub.n == 0) return true;
  return memmem(s.p, (size_t)s.n, sub.p, (size_t)sub.n) != nullptr;
}
template <class T, class U> bool contains(const List<T>& l, const U& x) {
  for (auto& y : *l.v) if ((T)y == x) return true;
  return false;
}
template <class K, class V, class U> bool contains(const Dict<K, V>& d, const U& x) { return d.has(x); }
template <class T, class U> bool contains(const Set<T>& s, const U& x) { return s.has(x); }
template <class T, class U> bool contains(const Deque<T>& q, const U& x) {
  for (size_t i = q.d->head; i < q.d->v.size(); i++) if ((T)q.d->v[i] == x) return true;
  return false;
}

// ---------- numbers
// fdiv_ and fmod_ carry a trailing underscore: glibc declares fdiv(double, double),
// so a plain fdiv overload does not compile with g++ on Linux.

inline i64 fdiv_(i64 a, i64 b) {
  if (b == 0) die("ZeroDivisionError", "integer division or modulo by zero");
  if (b == -1) return ck_neg(a);
  i64 q = a / b;
  if ((a % b != 0) && ((a < 0) != (b < 0))) q--;
  return q;
}
inline i64 fmod_(i64 a, i64 b) {
  if (b == 0) die("ZeroDivisionError", "integer modulo by zero");
  if (b == -1) return 0;  // INT64_MIN % -1 traps in C++
  i64 r = a % b;
  if (r != 0 && ((r < 0) != (b < 0))) r += b;
  return r;
}
inline i64 fmod_c(i64 a, i64 d) { i64 r = a % d; return r + ((r >> 63) & d); }
inline i64 fdiv_c(i64 a, i64 d) { i64 q = a / d; return q - ((a % d) < 0); }
// float // and % exactly as CPython's float_floor_div / float_rem (_float_div_mod).
inline double fmod_(double a, double b) {
  if (b == 0) die("ZeroDivisionError", "float modulo by zero");
  double r = std::fmod(a, b);
  if (r) { if ((b < 0) != (r < 0)) r += b; }
  else r = std::copysign(0.0, b);
  return r;
}
inline double fdiv_(double a, double b) {
  if (b == 0) die("ZeroDivisionError", "float floor division by zero");
  double mod = std::fmod(a, b), div = (a - mod) / b;
  if (mod && ((b < 0) != (mod < 0))) div -= 1.0;
  double fd;
  if (div) { fd = std::floor(div); if (div - fd > 0.5) fd += 1.0; }
  else fd = std::copysign(0.0, a / b);
  return fd;
}
inline double tdiv(double a, double b) {
  if (b == 0) die("ZeroDivisionError", "division by zero");
  return a / b;
}
inline i64 ipow(i64 b, i64 e) {
  if (e < 0) beyond_native("int ** negative int is a float");
  i64 r = 1;
  while (true) { if (e & 1) r = ck_mul(r, b); e >>= 1; if (!e) break; b = ck_mul(b, b); }
  return r;
}
inline i64 pymod128(__int128 x, i64 m) { i64 r = (i64)(x % m); return (r != 0 && ((r < 0) != (m < 0))) ? r + m : r; }
inline i64 ipow(i64 b, i64 e, i64 m) {
  if (m == 0) die("ValueError", "pow() 3rd argument cannot be 0");
  if (e < 0) beyond_native("pow() with a negative exponent and a modulus");
  i64 r = pymod128(1, m);
  b = pymod128(b, m);
  while (e) { if (e & 1) r = pymod128((__int128)r * b, m); b = pymod128((__int128)b * b, m); e >>= 1; }
  return r;
}
// float ** float as CPython's float_pow: errors where Python raises, CPython for complex results.
inline double f_pow(double x, double y) {
  if (y == 0) return 1.0;
  if (std::isnan(x)) return x;
  if (std::isnan(y)) return x == 1.0 ? 1.0 : y;
  if (std::isfinite(x) && std::isfinite(y)) {
    if (x == 0 && y < 0) die("ZeroDivisionError", "0.0 cannot be raised to a negative power");
    if (x < 0 && y != std::floor(y)) beyond_native("a negative float to a fractional power is a complex number");
    double r = std::pow(x, y);
    // CPython reports errno here, and its text differs by platform: "Result too large"
    // on macOS, "Numerical result out of range" on Linux. Ask the C library, as CPython does.
    if (std::isinf(r)) die("OverflowError", "(34, '" + std::string(std::strerror(ERANGE)) + "')");
    return r;
  }
  return std::pow(x, y);
}
// math's float functions with CPython's math_1 rules: a NaN from a number, or an infinity from a
// finite number, is "math domain error" (or "math range error" where the function can overflow).
inline double m_check(double x, double r, bool can_overflow) {
  if (std::isnan(r) && !std::isnan(x)) die("ValueError", "math domain error");
  if (std::isinf(r) && std::isfinite(x)) die(can_overflow ? "OverflowError" : "ValueError", can_overflow ? "math range error" : "math domain error");
  return r;
}
inline double m_sqrt(double x) { return m_check(x, std::sqrt(x), false); }
inline double m_exp(double x) { return m_check(x, std::exp(x), true); }
inline double m_log(double x) { if (x <= 0) die("ValueError", "math domain error"); return std::log(x); }
inline double m_log(double x, double b) {
  double num = m_log(x), den = m_log(b);
  if (den == 0) die("ZeroDivisionError", "float division by zero");
  return num / den;
}
inline double m_log2(double x) { if (x <= 0) die("ValueError", "math domain error"); return std::log2(x); }
inline double m_log10(double x) { if (x <= 0) die("ValueError", "math domain error"); return std::log10(x); }
inline double m_sin(double x) { return m_check(x, std::sin(x), false); }
inline double m_cos(double x) { return m_check(x, std::cos(x), false); }
inline double m_tan(double x) { return m_check(x, std::tan(x), false); }
inline double m_asin(double x) { return m_check(x, std::asin(x), false); }
inline double m_acos(double x) { return m_check(x, std::acos(x), false); }
inline double m_atan(double x) { return std::atan(x); }
inline double m_atan2(double y, double x) { return std::atan2(y, x); }
inline double m_hypot(double x, double y) { return std::hypot(x, y); }
inline double m_fabs(double x) { return std::fabs(x); }
inline double m_pow(double x, double y) {  // math.pow: like **, but its own errors
  if (std::isfinite(x) && std::isfinite(y)) {
    double r = std::pow(x, y);
    if (std::isnan(r)) die("ValueError", "math domain error");
    if (std::isinf(r)) die(x == 0 ? "ValueError" : "OverflowError", x == 0 ? "math domain error" : "math range error");
    return r;
  }
  return std::pow(x, y);
}
// int / int correctly rounded, as CPython does it, even when the ints do not fit a double exactly.
inline double idiv(i64 a, i64 b) {
  if (b == 0) die("ZeroDivisionError", "division by zero");
  uint64_t ua = a < 0 ? (uint64_t)0 - (uint64_t)a : (uint64_t)a, ub = b < 0 ? (uint64_t)0 - (uint64_t)b : (uint64_t)b;
  if (ua <= ((uint64_t)1 << 53) && ub <= ((uint64_t)1 << 53)) return (double)a / (double)b;
  bool neg = (a < 0) != (b < 0);
  if (ua == 0) return neg ? -0.0 : 0.0;
  int sh = 127 - (63 - __builtin_clzll(ua));  // put ua's top bit at bit 127
  unsigned __int128 n = (unsigned __int128)ua << sh, q = n / ub, r = n % ub;
  q |= (r != 0);  // sticky bit: q has 64+ significant bits, far below double's rounding position
  double d = std::ldexp((double)q, -sh);
  return neg ? -d : d;
}
// int vs float compared exactly, as CPython does (2**53 + 1 != 2.0**53): -1, 0, 1, or 2 for NaN.
inline int cmp_if(i64 a, double b) {
  if (std::isnan(b)) return 2;
  if (b >= 9223372036854775808.0) return -1;
  if (b < -9223372036854775808.0) return 1;
  double fl = std::floor(b);
  i64 bi = (i64)fl;
  if (a != bi) return a < bi ? -1 : 1;
  return fl == b ? 0 : -1;
}
inline int cmp_if(double a, i64 b) { int c = cmp_if(b, a); return c == 2 ? 2 : -c; }
inline i64 isqrt(i64 n) {
  if (n < 0) die("ValueError", "isqrt() argument must be nonnegative");
  i64 r = (i64)std::sqrt((double)n);
  while ((__int128)r * r > n) r--;
  while ((__int128)(r + 1) * (r + 1) <= n) r++;
  return r;
}
inline i64 sh_l(i64 a, i64 n) {
  if (n < 0) die("ValueError", "negative shift count");
  if (a == 0) return 0;
  if (n >= 63 || ((a << n) >> n) != a) int_overflow();
  return a << n;
}
inline i64 sh_r(i64 a, i64 n) {
  if (n < 0) die("ValueError", "negative shift count");
  return n >= 63 ? (a < 0 ? -1 : 0) : a >> n;
}
// int(x) of a float: truncates; past 64 bits the value moves to CPython.
inline i64 f2i(double x) {
  if (std::isnan(x)) die("ValueError", "cannot convert float NaN to integer");
  if (std::isinf(x)) die("OverflowError", "cannot convert float infinity to integer");
  if (!(x > -9223372036854775809.0 && x < 9223372036854775808.0)) int_overflow();
  return (i64)x;
}
inline i64 f2i(i64 x) { return x; }
inline i64 m_gcd(i64 a, i64 b) {
  uint64_t x = a < 0 ? (uint64_t)0 - (uint64_t)a : (uint64_t)a, y = b < 0 ? (uint64_t)0 - (uint64_t)b : (uint64_t)b;
  while (y) { uint64_t t = x % y; x = y; y = t; }
  if (x > (uint64_t)INT64_MAX) int_overflow();
  return (i64)x;
}
inline i64 m_lcm(i64 a, i64 b) {
  if (a == 0 || b == 0) return 0;
  i64 g = m_gcd(a, b);
  __int128 r = (__int128)(a / g) * b;
  if (r < 0) r = -r;
  if (r > INT64_MAX) int_overflow();
  return (i64)r;
}
inline i64 m_factorial(i64 n) {
  if (n < 0) die("ValueError", "factorial() not defined for negative values");
  i64 r = 1;
  for (i64 i = 2; i <= n; i++) r = ck_mul(r, i);
  return r;
}
inline i64 m_comb(i64 n, i64 k) {
  if (n < 0) die("ValueError", "n must be a non-negative integer");
  if (k < 0) die("ValueError", "k must be a non-negative integer");
  if (k > n) return 0;
  if (k > n - k) k = n - k;
  __int128 r = 1;
  for (i64 i = 1; i <= k; i++) { r = r * (n - k + i) / i; if (r > INT64_MAX) int_overflow(); }
  return (i64)r;
}
// round() as Python does it: on the exact binary value of x, ties to even. printf prints exact
// decimals, so for n >= 0 it does the rounding; for n < 0 we round the exact digits by hand.
inline i64 round_(double x) {
  if (std::isnan(x)) die("ValueError", "cannot convert float NaN to integer");
  double r = std::nearbyint(x);
  if (std::isinf(r)) die("OverflowError", "cannot convert float infinity to integer");
  if (!(r >= -9223372036854775808.0 && r < 9223372036854775808.0)) int_overflow();
  return (i64)r;
}
inline double round_(double x, i64 n) {
  if (!std::isfinite(x) || x == 0 || n > 330) return x;
  std::vector<char> buf(400 + (n > 0 ? n : 0));
  if (n >= 0) {
    snprintf(buf.data(), buf.size(), "%.*f", (int)n, x);
    return strtod(buf.data(), nullptr);
  }
  snprintf(buf.data(), buf.size(), "%.400f", std::fabs(x));  // exact: a double has at most ~330 integer digits
  std::string d(buf.data());
  size_t dot = d.find('.');
  std::string ip = d.substr(0, dot), frac = d.substr(dot + 1);
  i64 k = -n;
  if (k > (i64)ip.size()) return x < 0 ? -0.0 : 0.0;
  size_t cut = ip.size() - (size_t)k;
  int digit = ip[cut] - '0';
  bool rest = frac.find_first_not_of('0') != std::string::npos ||
              ip.find_first_not_of('0', cut + 1) != std::string::npos;
  std::string head = ip.substr(0, cut);
  bool up = digit > 5 || (digit == 5 && (rest || (!head.empty() && (head.back() - '0') % 2 == 1)));
  if (up) {
    int i = (int)head.size() - 1;
    while (i >= 0 && head[i] == '9') head[i--] = '0';
    if (i < 0) head.insert(head.begin(), '1'); else head[i]++;
  }
  if (head.empty()) head = "0";
  double r = strtod((head + std::string((size_t)k, '0')).c_str(), nullptr);
  return x < 0 ? -r : r;
}
inline i64 round_(i64 x) { return x; }
inline i64 round_(i64 x, i64 n) {  // ints stay ints; ties go to the even multiple, as in Python
  if (n >= 0) return x;
  if (n < -18) return 0;
  i64 p = 1;
  for (i64 i = 0; i < -n; i++) p *= 10;
  i64 q = x / p, r = x % p;
  if (r < 0) { r += p; q--; }
  if (2 * r > p || (2 * r == p && (q & 1))) q++;
  return ck_mul(q, p);
}
inline i64 iabs(i64 x) { return x < 0 ? ck_neg(x) : x; }
inline double iabs(double x) { return std::fabs(x); }

// ---------- Num: a variable, list element or dict value that holds an int at one point and a float (or a
// bool) at another, as Python allows (`x = 0` then `x += 0.5`). Only places where type inference finds such a
// mix get one; everything else stays a plain i64 or double. The tag decides each operation as CPython would.
struct Num {
  union { i64 i; double d; };
  uint8_t t;  // 0 bool, 1 int, 2 float
  Num() : i(0), t(1) {}
  template <class I, std::enable_if_t<std::is_integral_v<I> && !std::is_same_v<I, bool>, int> = 0>
  Num(I v) : i((i64)v), t(1) {}
  Num(bool b) : i(b), t(0) {}
  Num(B8 b) : i(b.x), t(0) {}
  Num(double v) : d(v), t(2) {}
  double f() const { return t == 2 ? d : (double)i; }
  explicit operator double() const { return f(); }
};
inline bool truthy(Num x) { return x.t == 2 ? x.d != 0 : x.i != 0; }
inline bool n_fl(Num a, Num b) { return (a.t | b.t) & 2; }  // a float is involved: the result is a float
inline Num n_add(Num a, Num b) { return n_fl(a, b) ? Num(a.f() + b.f()) : Num(ck_add(a.i, b.i)); }
inline Num n_sub(Num a, Num b) { return n_fl(a, b) ? Num(a.f() - b.f()) : Num(ck_sub(a.i, b.i)); }
inline Num n_mul(Num a, Num b) { return n_fl(a, b) ? Num(a.f() * b.f()) : Num(ck_mul(a.i, b.i)); }
inline double n_div(Num a, Num b) { return n_fl(a, b) ? tdiv(a.f(), b.f()) : idiv(a.i, b.i); }
inline Num n_fdiv(Num a, Num b) { return n_fl(a, b) ? Num(fdiv_(a.f(), b.f())) : Num(fdiv_(a.i, b.i)); }
inline Num n_mod(Num a, Num b) { return n_fl(a, b) ? Num(fmod_(a.f(), b.f())) : Num(fmod_(a.i, b.i)); }
inline Num n_pow(Num a, Num b) {  // int ** negative int is float ** float in CPython
  if (n_fl(a, b) || b.i < 0) return Num(f_pow(a.f(), b.f()));
  return Num(ipow(a.i, b.i));
}
inline Num n_neg(Num a) { return a.t == 2 ? Num(-a.d) : Num(ck_neg(a.i)); }
inline Num n_pos(Num a) { return a.t == 2 ? a : Num(a.i); }  // +True is 1
inline Num iabs(Num a) { return a.t == 2 ? Num(std::fabs(a.d)) : Num(iabs(a.i)); }
inline Num fdiv_(Num a, Num b) { return n_fdiv(a, b); }
inline Num fmod_(Num a, Num b) { return n_mod(a, b); }
inline i64 f2i(Num a) { return a.t == 2 ? f2i(a.d) : a.i; }
inline i64 n_floor(Num a) { return a.t == 2 ? f2i(std::floor(a.d)) : a.i; }
inline i64 n_ceil(Num a) { return a.t == 2 ? f2i(std::ceil(a.d)) : a.i; }
inline i64 round_(Num a) { return a.t == 2 ? round_(a.d) : a.i; }
inline Num round_(Num a, i64 n) { return a.t == 2 ? Num(round_(a.d, n)) : Num(round_(a.i, n)); }
// Compared exactly, as CPython does: -1, 0, 1, or 2 when a NaN is involved.
inline int n_cmp(Num a, Num b) {
  if (!n_fl(a, b)) return a.i < b.i ? -1 : a.i > b.i;
  if (a.t == 2 && b.t == 2) return a.d < b.d ? -1 : a.d > b.d ? 1 : a.d == b.d ? 0 : 2;
  return a.t == 2 ? cmp_if(a.d, b.i) : cmp_if(a.i, b.d);
}
inline bool operator==(Num a, Num b) { return n_cmp(a, b) == 0; }
inline bool operator!=(Num a, Num b) { return n_cmp(a, b) != 0; }
inline bool operator<(Num a, Num b) { return n_cmp(a, b) == -1; }
inline bool operator>(Num a, Num b) { return n_cmp(a, b) == 1; }
inline bool operator<=(Num a, Num b) { int c = n_cmp(a, b); return c == -1 || c == 0; }
inline bool operator>=(Num a, Num b) { int c = n_cmp(a, b); return c == 1 || c == 0; }
// Equal numbers hash equally (1, 1.0 and True are one dict key), and sets use CPython's own hash.
inline uint64_t fhash(Num x) {
  if (x.t != 2) return fhash(x.i);
  if (x.d >= -9223372036854775808.0 && x.d < 9223372036854775808.0 && x.d == std::floor(x.d)) return fhash((i64)x.d);
  return fhash(x.d);
}
inline i64 py_hash(Num x) { return x.t == 2 ? py_hash(x.d) : x.t == 1 ? py_hash(x.i) : x.i; }
// Values that compare equal yet print differently (1 and 1.0): sorting them must keep their order, as Python's does.
template <class T> struct EqDistinct : std::false_type {};
template <> struct EqDistinct<Num> : std::true_type {};
// Floats: only 0.0 and -0.0 are equal yet print differently, so a sort is stable only when a zero is present.
template <class T> struct HasFloat : std::false_type {};
template <> struct HasFloat<double> : std::true_type {};
template <> struct HasFloat<Num> : std::true_type {};
template <class... Ts> struct HasFloat<std::tuple<Ts...>> : std::bool_constant<(HasFloat<Ts>::value || ...)> {};
template <class T> struct HasFloat<List<T>> : HasFloat<T> {};
// (A NaN compares false with everything, so where it ends up depends on timsort's exact steps: CPython.)
template <class T> bool has_zero(const T&) { return false; }
inline bool has_zero(double x) {
  if (x != x) beyond_native("sorting floats that include a NaN");
  return x == 0;
}
inline bool has_zero(Num x) { return x.t == 2 && has_zero(x.d); }
template <class... Ts> bool has_zero(const std::tuple<Ts...>& t) { return std::apply([](const auto&... x) { return (has_zero(x) | ...); }, t); }
template <class T> bool has_zero(const List<T>& l) { bool z = false; for (auto& x : *l.v) z |= has_zero((T)x); return z; }  // all of it: a NaN anywhere
template <class... Ts> struct EqDistinct<std::tuple<Ts...>> : std::bool_constant<(EqDistinct<Ts>::value || ...)> {};
template <class T> struct EqDistinct<List<T>> : EqDistinct<T> {};

// ---------- str(), print and repr

inline void put(std::string& o, Str s) { o.append(s.p, (size_t)s.n); }
inline void put(std::string& o, i64 x) { char b[24]; auto r = std::to_chars(b, b + 24, x); o.append(b, r.ptr - b); }
inline void put(std::string& o, bool x) { o += x ? "True" : "False"; }
inline void put(std::string& o, double x) {
  if (std::isnan(x)) { o += "nan"; return; }
  if (std::isinf(x)) { o += x > 0 ? "inf" : "-inf"; return; }
  char b[64];
  auto r = std::to_chars(b, b + 64, x, std::chars_format::scientific);
  std::string s(b, r.ptr);
  if (s[0] == '-') { o += '-'; s.erase(0, 1); }
  size_t e = s.find('e');
  int ex = atoi(s.c_str() + e + 1);
  std::string dg;
  for (size_t i = 0; i < e; i++) if (s[i] != '.') dg += s[i];
  if (ex >= -4 && ex < 16) {
    if (ex >= 0) {
      if ((int)dg.size() <= ex + 1) { o += dg; o.append(ex + 1 - dg.size(), '0'); o += ".0"; }
      else { o.append(dg, 0, ex + 1); o += '.'; o.append(dg, ex + 1, std::string::npos); }
    } else { o += "0."; o.append(-ex - 1, '0'); o += dg; }
  } else {
    o += dg[0];
    if (dg.size() > 1) { o += '.'; o.append(dg, 1, std::string::npos); }
    o += ex < 0 ? "e-" : "e+";
    if (std::abs(ex) < 10) o += '0';
    o += std::to_string(std::abs(ex));
  }
}
inline void putr(std::string& o, Bytes s) {  // bytes repr: b'...' with \xNN for anything not printable ASCII
  bool dq = memchr(s.p, '\'', (size_t)s.n) && !memchr(s.p, '"', (size_t)s.n);
  char q = dq ? '"' : '\'';
  o += 'b';
  o += q;
  for (i64 i = 0; i < s.n; i++) {
    unsigned char c = (unsigned char)s.p[i];
    if (c == q || c == '\\') { o += '\\'; o += (char)c; }
    else if (c == '\n') o += "\\n";
    else if (c == '\t') o += "\\t";
    else if (c == '\r') o += "\\r";
    else if (c < 32 || c >= 127) { char b[5]; snprintf(b, sizeof b, "\\x%02x", c); o += b; }
    else o += (char)c;
  }
  o += q;
}
inline void put(std::string& o, Bytes s) { putr(o, s); }
inline void putr(std::string& o, Str s) {
  bool dq = memchr(s.p, '\'', (size_t)s.n) && !memchr(s.p, '"', (size_t)s.n);
  char q = dq ? '"' : '\'';
  o += q;
  for (i64 i = 0; i < s.n; i++) {
    char c = s.p[i];
    if (c == q || c == '\\') { o += '\\'; o += c; }
    else if (c == '\n') o += "\\n";
    else if (c == '\t') o += "\\t";
    else if (c == '\r') o += "\\r";
    else if ((unsigned char)c < 32 || c == 127) { char b[5]; snprintf(b, sizeof b, "\\x%02x", (unsigned char)c); o += b; }
    else o += c;
  }
  o += q;
}
inline void put(std::string& o, Num x) { if (x.t == 2) put(o, x.d); else if (x.t == 1) put(o, x.i); else put(o, (bool)x.i); }
template <class T> void put(std::string& o, const List<T>& l);
template <class... Ts> void put(std::string& o, const std::tuple<Ts...>& t);
template <class K, class V> void put(std::string& o, const Dict<K, V>& d);
template <class T> void put(std::string& o, const Set<T>& s);
template <class T> void put(std::string& o, const Deque<T>& q);
template <class T> void putr(std::string& o, const T& x) { put(o, x); }
template <class T> void put(std::string& o, const List<T>& l) {
  o += '[';
  for (size_t i = 0; i < l.v->size(); i++) { if (i) o += ", "; putr(o, (T)(*l.v)[i]); }
  o += ']';
}
template <class... Ts> void put(std::string& o, const std::tuple<Ts...>& t) {
  o += '(';
  size_t i = 0;
  std::apply([&](const auto&... x) { ((o += (i++ ? ", " : ""), putr(o, x)), ...); }, t);
  if (sizeof...(Ts) == 1) o += ',';
  o += ')';
}
template <class K, class V> void put(std::string& o, const Dict<K, V>& d) {
  static const char* factory[] = {"", "", "int", "float", "str", "list", "set", "bool"};
  uint8_t f = d.d->flavor;
  if (f == D_COUNTER) {  // Counter's repr: most common first, Counter() when empty
    if (!d.size()) { o += "Counter()"; return; }
    o += "Counter({";
    bool first = true;
    auto mc = d.most_common();  // (a range-for over a temporary's member would outlive it)
    for (auto& [k, v] : *mc.v) { if (!first) o += ", "; first = false; putr(o, k); o += ": "; putr(o, v); }
    o += "})";
    return;
  }
  if (f != D_DICT) { o += "defaultdict(<class '"; o += factory[f]; o += "'>, "; }
  o += '{';
  bool first = true;
  d.each([&](const K& k, auto& v) { if (!first) o += ", "; first = false; putr(o, k); o += ": "; putr(o, (V)v); });
  o += '}';
  if (f != D_DICT) o += ')';
}
template <class T> void put(std::string& o, const Set<T>& s) {
  if (!s.size()) { o += "set()"; return; }
  o += '{';
  bool first = true;
  s.each([&](const T& k) { if (!first) o += ", "; first = false; putr(o, k); });
  o += '}';
}
template <class T> void put(std::string& o, const Deque<T>& q) {
  o += "deque([";
  for (size_t i = q.d->head; i < q.d->v.size(); i++) { if (i > q.d->head) o += ", "; putr(o, (T)q.d->v[i]); }
  o += "])";
}

template <class... A> void pr(Str sep, Str end, bool err, const A&... a) {
  std::string tmp;
  std::string& o = err ? tmp : g_out;
  bool first = true;
  auto one = [&](const auto& x) { if (!first) put(o, sep); first = false; put(o, x); };
  (one(a), ...);
  put(o, end);
  if (err) { flush_out(); g_committed = true; fwrite(tmp.data(), 1, tmp.size(), stderr); }
  else maybe_flush();
}
inline void out_write(Str s) { put(g_out, s); maybe_flush(); }

template <class T> Str to_str(const T& x) { std::string o; put(o, x); return mkstr(o); }
inline Str to_str(Str s) { return s; }
template <class T> Str repr(const T& x) { std::string o; putr(o, x); return mkstr(o); }
template <class K> [[noreturn]] void key_error(const K& k) { std::string o; putr(o, k); die("KeyError", o.c_str()); }
template <class D> D dflav(D d, uint8_t f) { d.d->flavor = f; return d; }

// ---------- format specs ("{:>8.2f}", "%5d")

struct Spec { char fill = ' ', align = 0, sign = '-', type = 0, gsep = ','; bool zero = false, comma = false; int width = 0, prec = -1; };
inline Spec parse_spec(const char* s) {
  Spec p;
  auto isal = [](char c) { return c == '<' || c == '>' || c == '^' || c == '='; };
  if (s[0] && isal(s[1])) { p.fill = s[0]; p.align = s[1]; s += 2; }
  else if (isal(s[0])) { p.align = s[0]; s++; }
  if (*s == '+' || *s == '-' || *s == ' ') p.sign = *s++;
  if (*s == '0') { p.zero = true; s++; }
  while (*s >= '0' && *s <= '9') p.width = p.width * 10 + (*s++ - '0');
  if (*s == ',' || *s == '_') { p.comma = true; p.gsep = *s++; }
  if (*s == '.') { s++; p.prec = 0; while (*s >= '0' && *s <= '9') p.prec = p.prec * 10 + (*s++ - '0'); }
  if (*s) p.type = *s;
  return p;
}
// Digit grouping: "," or "_" every 3 digits; "_" every 4 in hex, octal and binary, as Python does.
inline void group3(std::string& digits, char sep = ',', int every = 3) {
  size_t start = (digits[0] == '-') ? 1 : 0;
  size_t dot = digits.find('.');
  size_t end = dot == std::string::npos ? digits.size() : dot;
  for (i64 i = (i64)end - every; i > (i64)start; i -= every) digits.insert((size_t)i, 1, sep);
}
inline void pad(std::string& o, std::string body, const Spec& p, char dalign) {
  char a = p.align ? p.align : dalign;
  i64 n = p.width - (i64)body.size();
  if (n <= 0) { o += body; return; }
  if (p.zero && !p.align) {
    size_t s = (!body.empty() && (body[0] == '-' || body[0] == '+')) ? 1 : 0;
    body.insert(s, (size_t)n, '0');
    o += body;
    return;
  }
  if (a == '<') { o += body; o.append(n, p.fill); }
  else if (a == '^') { o.append(n / 2, p.fill); o += body; o.append(n - n / 2, p.fill); }
  else { o.append(n, p.fill); o += body; }
}
[[noreturn]] inline void bad_code(char t, const char* type) {
  die("ValueError", (std::string("Unknown format code '") + t + "' for object of type '" + type + "'").c_str());
}
inline void fmt(std::string& o, double x, const char* spec) {
  Spec p = parse_spec(spec);
  std::string b;
  char t = p.type;
  if (t && !strchr("eEfFgG%", t)) bad_code(t, "float");
  if (!t && p.prec < 0) put(b, x);
  else if (!t && std::isfinite(x)) {
    // No type but a precision: like 'g', yet switching to an exponent one digit sooner and always
    // keeping a digit after the point (format(12.0, ".3") is "12.0", format(123.0, ".3") "1.23e+02").
    int P = p.prec ? p.prec : 1;
    char buf[512];
    snprintf(buf, sizeof buf, "%.*e", P - 1, x);
    int X = atoi(strchr(buf, 'e') + 1);
    if (X >= -4 && X < P - 1) {
      snprintf(buf, sizeof buf, "%.*f", P - 1 - X, x);
      b = buf;
      if (b.find('.') == std::string::npos) b += ".0";
      while (b.back() == '0' && b[b.size() - 2] != '.') b.pop_back();
    } else {
      std::string s = buf;
      size_t e = s.find('e');
      std::string m = s.substr(0, e);
      if (m.find('.') != std::string::npos) { while (m.back() == '0') m.pop_back(); if (m.back() == '.') m.pop_back(); }
      b = m + s.substr(e);
    }
  } else {
    char f[16];
    char tt = t ? t : 'g';
    if (tt == '%') { x *= 100; tt = 'f'; }
    snprintf(f, sizeof f, "%%.%d%c", p.prec < 0 ? 6 : p.prec, tt == 'F' ? 'f' : tt);
    char buf[512];
    snprintf(buf, sizeof buf, f, x);
    b = buf;
    if (t == '%') b += '%';
  }
  if (p.comma) group3(b, p.gsep);
  if (p.sign != '-' && !std::signbit(x)) b = std::string(1, p.sign) + b;  // "+" or " " (-0.0 keeps its minus)
  pad(o, b, p, '>');
}
inline void fmt(std::string& o, i64 x, const char* spec) {
  Spec p = parse_spec(spec);
  if (p.type && strchr("eEfFgG%", p.type)) { fmt(o, (double)x, spec); return; }
  if (p.prec >= 0) die("ValueError", "Precision not allowed in integer format specifier");
  if (p.type && !strchr("bcdoxX", p.type)) bad_code(p.type, "int");
  std::string b;
  if (p.type == 'c') {
    if (x < 0 || x > 127) beyond_native("format code 'c' past ASCII");
    b = std::string(1, (char)x);
    pad(o, b, p, '<');
    return;
  }
  if (p.type == 'x' || p.type == 'X' || p.type == 'o' || p.type == 'b') {
    int base = p.type == 'o' ? 8 : p.type == 'b' ? 2 : 16;
    char buf[80];
    auto r = std::to_chars(buf, buf + 80, x, base);
    b.assign(buf, r.ptr);
    if (p.type == 'X') for (auto& c : b) c = (char)toupper(c);
  } else put(b, x);
  if (p.comma) group3(b, p.gsep, (p.type == 'x' || p.type == 'X' || p.type == 'o' || p.type == 'b') ? 4 : 3);
  if (p.sign != '-' && x >= 0) b = std::string(1, p.sign) + b;
  pad(o, b, p, '>');
}
inline void fmt(std::string& o, bool x, const char* spec) {
  if (*spec) fmt(o, (i64)x, spec);
  else put(o, x);
}
inline void fmt(std::string& o, Num x, const char* spec) {
  if (x.t == 2) fmt(o, x.d, spec); else if (x.t == 1) fmt(o, x.i, spec); else fmt(o, (bool)x.i, spec);
}
inline void fmt(std::string& o, Str s, const char* spec) {
  Spec p = parse_spec(spec);
  if (p.type && p.type != 's') bad_code(p.type, "str");
  std::string b(s.p, (size_t)(p.prec >= 0 ? std::min<i64>(p.prec, s.n) : s.n));
  pad(o, b, p, '<');
}
template <class T> void fmt(std::string& o, const T& x, const char* spec) {
  std::string b;
  put(b, x);
  pad(o, b, parse_spec(spec), '<');
}

inline const char* pct_lit(std::string& o, const char* f) {
  while (*f) {
    if (f[0] == '%') { if (f[1] == '%') { o += '%'; f += 2; continue; } return f; }
    o += *f++;
  }
  return f;
}
template <class A> const char* pct_one(std::string& o, const char* f, const A& a) {
  if (*f != '%') die("TypeError", "not all arguments converted during string formatting");
  f++;
  std::string spec;
  bool left = false;
  while (*f == '-' || *f == '+' || *f == ' ' || *f == '0' || *f == '#') {
    if (*f == '-') left = true;
    else if (*f == '+') spec += '+';
    else if (*f == '0') spec += '0';
    f++;
  }
  if (left) spec.insert(0, "<");
  while (*f >= '0' && *f <= '9') spec += *f++;
  if (*f == '.') { spec += *f++; while (*f >= '0' && *f <= '9') spec += *f++; }
  char t = *f ? *f++ : 's';
  if (t == 'd' || t == 'i' || t == 'u') {
    if constexpr (std::is_same_v<A, double>) fmt(o, (i64)a, spec.c_str());
    else if constexpr (std::is_same_v<A, Num>) fmt(o, f2i(a), spec.c_str());
    else fmt(o, a, spec.c_str());
  } else if (t == 's' || t == 'r') {  // str() or repr() of the value, right-aligned in a width unless %-
    std::string b;
    if (t == 'r') putr(b, a); else put(b, a);
    if (!left) spec.insert(0, ">");
    fmt(o, mkstr(b), spec.c_str());
  }
  else { spec += t; fmt(o, a, spec.c_str()); }
  return f;
}
template <class... A> Str pct(Str f, const A&... a) {
  std::string fs(f.p, (size_t)f.n), o;
  const char* p = fs.c_str();
  ((p = pct_lit(o, p), p = pct_one(o, p, a)), ...);
  p = pct_lit(o, p);
  return mkstr(o);
}

// ---------- input: stdin is read once into memory; lines and splits are views

inline Str g_in;
inline i64 g_pos = 0;
inline bool g_loaded = false;
inline Str (*g_in_hook)() = nullptr;
// Native strings are bytes with ASCII semantics: non-ASCII text from outside moves the run to CPython.
inline bool all_ascii(const char* p, i64 n) {
  i64 i = 0;
  uint64_t acc = 0;
  for (; i + 8 <= n; i += 8) { uint64_t w; memcpy(&w, p + i, 8); acc |= w; }
  for (; i < n; i++) acc |= (unsigned char)p[i];
  return (acc & 0x8080808080808080ULL) == 0;
}
inline void need_ascii(const char* p, i64 n, const char* where) {
  if (!all_ascii(p, n)) beyond_native(where);
}
inline void load_in() {
  if (g_loaded) return;
  g_loaded = true;
  if (g_in_hook) { g_in = g_in_hook(); return; }
  size_t cap = 1 << 20, n = 0;
  char* b = (char*)malloc(cap);
  while (true) {
    if (n == cap) { cap *= 2; b = (char*)realloc(b, cap); }
    ssize_t r = read(0, b + n, cap - n);
    if (r <= 0) break;
    n += (size_t)r;
  }
  g_in = Str(b, (i64)n);
}
// Text mode, as Python's: ASCII only (else the run moves to CPython), and universal newlines
// (\r\n and a lone \r read as \n).
inline Str text_of(Str raw, const char* where) {
  need_ascii(raw.p, raw.n, where);
  if (!memchr(raw.p, '\r', (size_t)raw.n)) return raw;
  std::string o;
  o.reserve((size_t)raw.n);
  for (i64 i = 0; i < raw.n; i++) {
    if (raw.p[i] == '\r') { o += '\n'; if (i + 1 < raw.n && raw.p[i + 1] == '\n') i++; }
    else o += raw.p[i];
  }
  return mkstr(o);
}
inline Str g_text;
inline i64 g_tpos = 0;
inline bool g_text_ready = false;
inline void text_in() { if (!g_text_ready) { load_in(); g_text = text_of(g_in, "non-ASCII text on stdin"); g_text_ready = true; } }
inline Str line_at(Str buf, i64& pos) {
  i64 s = pos;
  const char* nl = (const char*)memchr(buf.p + s, '\n', (size_t)(buf.n - s));
  i64 e = nl ? nl - buf.p + 1 : buf.n;
  pos = e;
  return Str(buf.p + s, e - s);
}
inline Str read_all() { text_in(); Str r(g_text.p + g_tpos, g_text.n - g_tpos); g_tpos = g_text.n; return r; }
inline bool has_line() { text_in(); return g_tpos < g_text.n; }
inline Str read_line_nl() { text_in(); return line_at(g_text, g_tpos); }
inline Str read_line() {
  if (!has_line()) die("EOFError", "EOF when reading a line");
  Str l = read_line_nl();
  if (l.n && l.p[l.n - 1] == '\n') l.n--;
  return l;
}
inline List<Str> s_splitlines(Str s, bool keepends = false);
inline List<Str> read_lines() { List<Str> r; while (has_line()) r.append(read_line_nl()); return r; }
// sys.stdin.buffer: the raw bytes
inline Bytes read_all_b() { load_in(); Bytes r(g_in.p + g_pos, g_in.n - g_pos); g_pos = g_in.n; return r; }
inline bool has_line_b() { load_in(); return g_pos < g_in.n; }
inline Bytes read_line_b() { load_in(); return Bytes(line_at(g_in, g_pos)); }
inline List<Bytes> read_lines_b() { List<Bytes> r; while (has_line_b()) r.append(read_line_b()); return r; }

// ---------- files: read mode loads the whole file; write mode buffers until close

struct File {
  struct Impl { Str data; i64 pos = 0; FILE* w = nullptr; std::string buf; bool binary = false; };
  Rc<Impl> f;
  File() : f(Rc<Impl>::make()) {}
  Str read() const { Str r(f->data.p + f->pos, f->data.n - f->pos); f->pos = f->data.n; return r; }
  bool has_line() const { return f->pos < f->data.n; }
  Str readline() const {
    i64 s = f->pos;
    const char* nl = (const char*)memchr(f->data.p + s, '\n', (size_t)(f->data.n - s));
    i64 e = nl ? nl - f->data.p + 1 : f->data.n;
    f->pos = e;
    return Str(f->data.p + s, e - s);
  }
  List<Str> readlines() const { List<Str> r; while (has_line()) r.append(readline()); return r; }
  void write(Str s) const {
    if (!f->w) die("io.UnsupportedOperation", "file not open for writing");
    f->buf.append(s.p, (size_t)s.n);
    if (f->buf.size() > (1 << 16)) { fwrite(f->buf.data(), 1, f->buf.size(), f->w); f->buf.clear(); }
  }
  void flush() const { if (f->w) { fwrite(f->buf.data(), 1, f->buf.size(), f->w); f->buf.clear(); fflush(f->w); } }
  void close() const { if (f->w) { flush(); fclose(f->w); f->w = nullptr; } }
};
template <class... A> void pr_file(const File& f, Str sep, Str end, const A&... a) {
  std::string o;
  bool first = true;
  auto one = [&](const auto& x) { if (!first) put(o, sep); first = false; put(o, x); };
  (one(a), ...);
  put(o, end);
  f.write(Str(o.data(), (i64)o.size()));
}
inline File f_open(Str path, Str mode) {
  std::string p(path.p, (size_t)path.n), m(mode.p, (size_t)mode.n);
  File r;
  if (m.find('w') != std::string::npos || m.find('a') != std::string::npos) {
    if (m.find('a') != std::string::npos) g_committed = true;  // appending twice would not be the same
    r.f->w = fopen(p.c_str(), m.find('a') != std::string::npos ? "ab" : "wb");
    if (!r.f->w) die("FileNotFoundError", p.c_str());
    return r;
  }
  FILE* fp = fopen(p.c_str(), "rb");
  if (!fp) die("FileNotFoundError", p.c_str());
  std::string data;
  char buf[1 << 16];
  size_t n;
  while ((n = fread(buf, 1, sizeof buf, fp)) > 0) data.append(buf, n);
  fclose(fp);
  r.f->binary = m.find('b') != std::string::npos;
  r.f->data = r.f->binary ? mkstr(data) : text_of(mkstr(data), "non-ASCII text in a file");
  return r;
}

// ---------- string methods

// Python's whitespace among ASCII: space, \t \n \v \f \r and the separators \x1c-\x1f.
struct WsTab { bool t[256]; constexpr WsTab() : t() { t[(int)' '] = t[(int)'\n'] = t[(int)'\t'] = t[(int)'\r'] = t[11] = t[12] = t[0x1c] = t[0x1d] = t[0x1e] = t[0x1f] = true; } };
inline constexpr WsTab g_ws{};
inline bool isws(char c) { return g_ws.t[(unsigned char)c]; }
inline List<Str> s_split(Str s) {
  List<Str> r;
  const char* p = s.p;
  const char* e = s.p + s.n;
  r.v->reserve(s.n < 4096 ? 8 : (size_t)(s.n / 8));
  while (true) {
    while (p < e && isws(*p)) p++;
    if (p >= e) break;
    const char* q = p;
    while (q < e && !isws(*q)) q++;
    r.v->push_back(Str(p, q - p));
    p = q;
  }
  return r;
}
inline List<Str> s_split(Str s, Str sep, i64 maxsplit = -1) {
  if (sep.n == 0) die("ValueError", "empty separator");
  List<Str> r;
  i64 i = 0;
  while (maxsplit != 0) {
    const char* f = (const char*)memmem(s.p + i, (size_t)(s.n - i), sep.p, (size_t)sep.n);
    if (!f) break;
    r.v->push_back(Str(s.p + i, f - (s.p + i)));
    i = f - s.p + sep.n;
    if (maxsplit > 0) maxsplit--;
  }
  r.v->push_back(Str(s.p + i, s.n - i));
  return r;
}
// Whitespace split with a limit: the unsplit rest keeps its trailing whitespace, as in Python.
inline List<Str> s_split_ws(Str s, i64 maxsplit) {
  List<Str> r;
  const char* p = s.p;
  const char* e = s.p + s.n;
  while (true) {
    while (p < e && isws(*p)) p++;
    if (p >= e) break;
    if (maxsplit == 0) { r.v->push_back(Str(p, e - p)); break; }
    const char* q = p;
    while (q < e && !isws(*q)) q++;
    r.v->push_back(Str(p, q - p));
    p = q;
    if (maxsplit > 0) maxsplit--;
  }
  return r;
}
inline List<Str> s_rsplit(Str s, i64 maxsplit = -1) {
  List<Str> r;
  const char* p = s.p;
  const char* e = s.p + s.n;
  while (true) {
    while (e > p && isws(e[-1])) e--;
    if (e <= p) break;
    if (maxsplit == 0) { r.v->push_back(Str(p, e - p)); break; }
    const char* q = e;
    while (q > p && !isws(q[-1])) q--;
    r.v->push_back(Str(q, e - q));
    e = q;
    if (maxsplit > 0) maxsplit--;
  }
  std::reverse(r.v->begin(), r.v->end());
  return r;
}
inline i64 s_rfind(Str s, Str sub);
inline List<Str> s_rsplit(Str s, Str sep, i64 maxsplit = -1) {
  if (sep.n == 0) die("ValueError", "empty separator");
  List<Str> r;
  i64 i = s.n;
  while (maxsplit != 0) {
    i64 j = s_rfind(Str(s.p, i), sep);
    if (j < 0) break;
    r.v->push_back(Str(s.p + j + sep.n, i - j - sep.n));
    i = j;
    if (maxsplit > 0) maxsplit--;
  }
  r.v->push_back(Str(s.p, i));
  std::reverse(r.v->begin(), r.v->end());
  return r;
}
// Line boundaries among ASCII: \n, \r, \r\n, \v, \f, \x1c, \x1d, \x1e.
inline bool is_linebreak(char c) { return c == '\n' || c == '\r' || c == 11 || c == 12 || c == 0x1c || c == 0x1d || c == 0x1e; }
inline List<Str> s_splitlines(Str s, bool keepends) {
  List<Str> r;
  i64 i = 0;
  while (i < s.n) {
    i64 j = i;
    while (j < s.n && !is_linebreak(s.p[j])) j++;
    i64 eol = j;
    if (j < s.n) j += (s.p[j] == '\r' && j + 1 < s.n && s.p[j + 1] == '\n') ? 2 : 1;
    r.v->push_back(Str(s.p + i, (keepends ? j : eol) - i));
    i = j;
  }
  return r;
}
inline bool inset(char c, Str chars) { return memchr(chars.p, c, (size_t)chars.n) != nullptr; }
inline Str s_strip(Str s) { i64 a = 0, b = s.n; while (a < b && isws(s.p[a])) a++; while (b > a && isws(s.p[b - 1])) b--; return Str(s.p + a, b - a); }
inline Str s_lstrip(Str s) { i64 a = 0; while (a < s.n && isws(s.p[a])) a++; return Str(s.p + a, s.n - a); }
inline Str s_rstrip(Str s) { i64 b = s.n; while (b > 0 && isws(s.p[b - 1])) b--; return Str(s.p, b); }
inline Str s_strip(Str s, Str c) { i64 a = 0, b = s.n; while (a < b && inset(s.p[a], c)) a++; while (b > a && inset(s.p[b - 1], c)) b--; return Str(s.p + a, b - a); }
inline Str s_lstrip(Str s, Str c) { i64 a = 0; while (a < s.n && inset(s.p[a], c)) a++; return Str(s.p + a, s.n - a); }
inline Str s_rstrip(Str s, Str c) { i64 b = s.n; while (b > 0 && inset(s.p[b - 1], c)) b--; return Str(s.p, b); }
inline Str s_map(Str s, int (*f)(int)) {
  char* m = (char*)bump((size_t)s.n + 1);
  for (i64 i = 0; i < s.n; i++) m[i] = (char)f((unsigned char)s.p[i]);
  m[s.n] = 0;
  return Str(m, s.n);
}
inline Str s_lower(Str s) { return s_map(s, tolower); }
inline Str s_upper(Str s) { return s_map(s, toupper); }
inline Str s_capitalize(Str s) { Str r = s_lower(s); if (r.n) ((char*)r.p)[0] = (char)toupper(r.p[0]); return r; }
template <class F> bool s_all(Str s, F f) { if (!s.n) return false; for (i64 i = 0; i < s.n; i++) if (!f((unsigned char)s.p[i])) return false; return true; }
inline bool s_isalpha(Str s) { return s_all(s, isalpha); }
inline bool s_isdigit(Str s) { return s_all(s, isdigit); }
inline bool s_isalnum(Str s) { return s_all(s, isalnum); }
inline bool s_isspace(Str s) { return s_all(s, [](unsigned char c) { return isws((char)c); }); }
inline bool s_isascii(Str s) { for (i64 i = 0; i < s.n; i++) if ((unsigned char)s.p[i] >= 128) return false; return true; }
inline bool s_isprintable(Str s) { for (i64 i = 0; i < s.n; i++) if (s.p[i] < 32 || s.p[i] > 126) return false; return true; }
inline bool s_isidentifier(Str s) {
  if (!s.n || !(isalpha((unsigned char)s.p[0]) || s.p[0] == '_')) return false;
  for (i64 i = 1; i < s.n; i++) if (!(isalnum((unsigned char)s.p[i]) || s.p[i] == '_')) return false;
  return true;
}
// Uppercase only after uncased characters, lowercase only after cased ones, and at least one cased.
inline bool s_istitle(Str s) {
  bool cased = false, prev = false;
  for (i64 i = 0; i < s.n; i++) {
    int c = (unsigned char)s.p[i];
    if (isupper(c)) { if (prev) return false; prev = cased = true; }
    else if (islower(c)) { if (!prev) return false; prev = cased = true; }
    else prev = false;
  }
  return cased;
}
inline bool s_islower(Str s) { bool any = false; for (i64 i = 0; i < s.n; i++) { if (isupper((unsigned char)s.p[i])) return false; any |= islower((unsigned char)s.p[i]) != 0; } return any; }
inline bool s_isupper(Str s) { bool any = false; for (i64 i = 0; i < s.n; i++) { if (islower((unsigned char)s.p[i])) return false; any |= isupper((unsigned char)s.p[i]) != 0; } return any; }
inline bool s_startswith(Str s, Str p) { return p.n <= s.n && memcmp(s.p, p.p, (size_t)p.n) == 0; }
inline bool s_endswith(Str s, Str p) { return p.n <= s.n && memcmp(s.p + s.n - p.n, p.p, (size_t)p.n) == 0; }
// CPython's tailmatch: end is clamped, start is not, so a start past the end never matches.
inline bool s_tailmatch(Str s, Str p, i64 a, i64 b, bool tail) {
  i64 n = s.n;
  if (b > n) b = n; else if (b < 0) { b += n; if (b < 0) b = 0; }
  if (a < 0) { a += n; if (a < 0) a = 0; }
  if (b - p.n < a) return false;
  if (!p.n) return true;
  return memcmp(s.p + (tail ? b - p.n : a), p.p, (size_t)p.n) == 0;
}
inline bool s_startswith(Str s, Str p, i64 a, i64 b = INT64_MAX) { return s_tailmatch(s, p, a, b, false); }
inline bool s_endswith(Str s, Str p, i64 a, i64 b = INT64_MAX) { return s_tailmatch(s, p, a, b, true); }
template <class... Ts> bool s_startswith(Str s, const std::tuple<Ts...>& t, i64 a = 0, i64 b = INT64_MAX) {
  return std::apply([&](const auto&... p) { return (s_tailmatch(s, p, a, b, false) || ...); }, t);
}
template <class... Ts> bool s_endswith(Str s, const std::tuple<Ts...>& t, i64 a = 0, i64 b = INT64_MAX) {
  return std::apply([&](const auto&... p) { return (s_tailmatch(s, p, a, b, true) || ...); }, t);
}
inline Str s_removeprefix(Str s, Str p) { return s_startswith(s, p) ? Str(s.p + p.n, s.n - p.n) : s; }
inline Str s_removesuffix(Str s, Str p) { return p.n && s_endswith(s, p) ? Str(s.p, s.n - p.n) : s; }
inline i64 s_find(Str s, Str sub) {
  if (!sub.n) return 0;
  const char* f = (const char*)memmem(s.p, (size_t)s.n, sub.p, (size_t)sub.n);
  return f ? f - s.p : -1;
}
inline i64 s_rfind(Str s, Str sub) {
  for (i64 i = s.n - sub.n; i >= 0; i--) if (memcmp(s.p + i, sub.p, (size_t)sub.n) == 0) return i;
  return -1;
}
inline i64 s_index(Str s, Str sub) { i64 r = s_find(s, sub); if (r < 0) die("ValueError", "substring not found"); return r; }
inline i64 s_count(Str s, Str sub) {
  if (!sub.n) return s.n + 1;
  i64 c = 0, i = 0;
  while (true) {
    const char* f = (const char*)memmem(s.p + i, (size_t)(s.n - i), sub.p, (size_t)sub.n);
    if (!f) return c;
    c++;
    i = f - s.p + sub.n;
  }
}
// find/rfind/index/count with Python's start/end: clamped like slice bounds, negatives from the end.
inline void s_bounds(i64 n, i64& a, i64& b) {
  if (a < 0) a = a + n < 0 ? 0 : a + n; else if (a > n) a = n;
  if (b < 0) b = b + n < 0 ? 0 : b + n; else if (b > n) b = n;
}
inline i64 s_find(Str s, Str sub, i64 a, i64 b = INT64_MAX) {
  if (!sub.n && a > s.n) return -1;  // Python: "abc".find("", 5) == -1
  s_bounds(s.n, a, b);
  if (a > b || sub.n > b - a) return a <= b && !sub.n ? a : -1;
  i64 r = s_find(Str(s.p + a, b - a), sub);
  return r < 0 ? -1 : r + a;
}
inline i64 s_rfind(Str s, Str sub, i64 a, i64 b = INT64_MAX) {
  if (!sub.n && a > s.n) return -1;
  s_bounds(s.n, a, b);
  if (a > b) return -1;
  i64 r = s_rfind(Str(s.p + a, b - a), sub);
  return r < 0 ? -1 : r + a;
}
inline i64 s_index(Str s, Str sub, i64 a, i64 b = INT64_MAX) {
  i64 r = s_find(s, sub, a, b); if (r < 0) die("ValueError", "substring not found"); return r;
}
inline i64 s_count(Str s, Str sub, i64 a, i64 b = INT64_MAX) {
  if (!sub.n && a > s.n) return 0;
  s_bounds(s.n, a, b);
  return a > b ? 0 : s_count(Str(s.p + a, b - a), sub);
}
inline i64 s_rindex(Str s, Str sub) { i64 r = s_rfind(s, sub); if (r < 0) die("ValueError", "substring not found"); return r; }
inline i64 s_rindex(Str s, Str sub, i64 a, i64 b = INT64_MAX) {
  i64 r = s_rfind(s, sub, a, b); if (r < 0) die("ValueError", "substring not found"); return r;
}
inline std::tuple<Str, Str, Str> s_partition(Str s, Str sep) {
  if (!sep.n) die("ValueError", "empty separator");
  i64 i = s_find(s, sep);
  if (i < 0) return {s, Str(), Str()};
  return {Str(s.p, i), sep, Str(s.p + i + sep.n, s.n - i - sep.n)};
}
inline std::tuple<Str, Str, Str> s_rpartition(Str s, Str sep) {
  if (!sep.n) die("ValueError", "empty separator");
  i64 i = s_rfind(s, sep);
  if (i < 0) return {Str(), Str(), s};
  return {Str(s.p, i), sep, Str(s.p + i + sep.n, s.n - i - sep.n)};
}
inline char fillchar(Str f) {
  if (f.n != 1) die("TypeError", "The fill character must be exactly one character long");
  return f.p[0];
}
inline Str s_pad(Str s, i64 left, i64 right, char f) {
  std::string o((size_t)left, f);
  o.append(s.p, (size_t)s.n);
  o.append((size_t)right, f);
  return mkstr(o);
}
inline Str s_ljust(Str s, i64 w, Str f = Str(" ", 1)) { char c = fillchar(f); return w <= s.n ? s : s_pad(s, 0, w - s.n, c); }
inline Str s_rjust(Str s, i64 w, Str f = Str(" ", 1)) { char c = fillchar(f); return w <= s.n ? s : s_pad(s, w - s.n, 0, c); }
inline Str s_center(Str s, i64 w, Str f = Str(" ", 1)) {
  char c = fillchar(f);
  if (w <= s.n) return s;
  i64 marg = w - s.n, left = marg / 2 + (marg & w & 1);  // CPython's rounding for odd margins
  return s_pad(s, left, marg - left, c);
}
inline Str s_expandtabs(Str s, i64 tab = 8) {
  std::string o;
  i64 col = 0;
  for (i64 i = 0; i < s.n; i++) {
    char c = s.p[i];
    if (c == '\t') { if (tab > 0) { i64 k = tab - col % tab; o.append((size_t)k, ' '); col += k; } }
    else { o += c; col = (c == '\n' || c == '\r') ? 0 : col + 1; }
  }
  return mkstr(o);
}
inline Str s_casefold(Str s);
inline Str s_swapcase(Str s) {
  return s_map(s, [](int c) { return isupper(c) ? tolower(c) : islower(c) ? toupper(c) : c; });
}
inline Str s_title(Str s) {
  Str r = s_lower(s);
  bool prev = false;
  for (i64 i = 0; i < r.n; i++) {
    int c = (unsigned char)r.p[i];
    if (isalpha(c) && !prev) ((char*)r.p)[i] = (char)toupper(c);
    prev = isalpha(c) != 0;
  }
  return r;
}
inline bool s_isnumeric(Str s) { return s_isdigit(s); }
inline Str s_casefold(Str s) { return s_lower(s); }
inline bool s_isdecimal(Str s) { return s_isdigit(s); }
inline Str s_replace(Str s, Str a, Str b, i64 count = -1) {
  std::string o;
  if (!a.n) {  // Python inserts b before every character and at the end
    i64 i = 0;
    for (; i <= s.n && count != 0; i++, count--) { o.append(b.p, (size_t)b.n); if (i < s.n) o += s.p[i]; }
    if (i < s.n) o.append(s.p + i, (size_t)(s.n - i));
    return mkstr(o);
  }
  i64 i = 0;
  while (count != 0) {
    count--;
    const char* f = (const char*)memmem(s.p + i, (size_t)(s.n - i), a.p, (size_t)a.n);
    if (!f) break;
    o.append(s.p + i, f - (s.p + i));
    o.append(b.p, (size_t)b.n);
    i = f - s.p + a.n;
  }
  o.append(s.p + i, (size_t)(s.n - i));
  return mkstr(o);
}
inline Str s_join(Str sep, const List<Str>& l) {
  std::string o;
  for (size_t i = 0; i < l.v->size(); i++) { if (i) o.append(sep.p, (size_t)sep.n); o.append((*l.v)[i].p, (size_t)(*l.v)[i].n); }
  return mkstr(o);
}
// bytes methods that differ from str's: whitespace is only \t\n\v\f\r and space, lines end only at
// \n, \r and \r\n, and results are bytes.
struct BWsTab { bool t[256]; constexpr BWsTab() : t() { t[(int)' '] = t[(int)'\n'] = t[(int)'\t'] = t[(int)'\r'] = t[11] = t[12] = true; } };
inline constexpr BWsTab g_bws{};
inline bool isbws(char c) { return g_bws.t[(unsigned char)c]; }
inline List<Bytes> as_bytes(const List<Str>& l) { List<Bytes> r; r.v->reserve(l.v->size()); for (auto& x : *l.v) r.v->push_back(Bytes(x)); return r; }
inline List<Bytes> b_split_ws(Str s, i64 maxsplit = -1) {
  List<Bytes> r;
  const char* p = s.p;
  const char* e = s.p + s.n;
  if (maxsplit < 0) r.v->reserve(s.n < 4096 ? 8 : (size_t)(s.n / 8));
  while (true) {
    while (p < e && isbws(*p)) p++;
    if (p >= e) break;
    if (maxsplit == 0) { r.v->push_back(Bytes(p, e - p)); break; }
    const char* q = p;
    while (q < e && !isbws(*q)) q++;
    r.v->push_back(Bytes(p, q - p));
    p = q;
    if (maxsplit > 0) maxsplit--;
  }
  return r;
}
inline List<Bytes> b_rsplit_ws(Str s, i64 maxsplit = -1) {
  List<Bytes> r;
  const char* p = s.p;
  const char* e = s.p + s.n;
  while (true) {
    while (e > p && isbws(e[-1])) e--;
    if (e <= p) break;
    if (maxsplit == 0) { r.v->push_back(Bytes(p, e - p)); break; }
    const char* q = e;
    while (q > p && !isbws(q[-1])) q--;
    r.v->push_back(Bytes(q, e - q));
    e = q;
    if (maxsplit > 0) maxsplit--;
  }
  std::reverse(r.v->begin(), r.v->end());
  return r;
}
inline List<Bytes> b_split(Str s, Str sep, i64 maxsplit = -1) { return as_bytes(s_split(s, sep, maxsplit)); }
inline List<Bytes> b_rsplit(Str s, Str sep, i64 maxsplit = -1) { return as_bytes(s_rsplit(s, sep, maxsplit)); }
inline List<Bytes> b_splitlines(Str s, bool keepends = false) {
  List<Bytes> r;
  i64 i = 0;
  while (i < s.n) {
    i64 j = i;
    while (j < s.n && s.p[j] != '\n' && s.p[j] != '\r') j++;
    i64 eol = j;
    if (j < s.n) j += (s.p[j] == '\r' && j + 1 < s.n && s.p[j + 1] == '\n') ? 2 : 1;
    r.v->push_back(Bytes(s.p + i, (keepends ? j : eol) - i));
    i = j;
  }
  return r;
}
inline Bytes b_strip(Str s) { i64 a = 0, b = s.n; while (a < b && isbws(s.p[a])) a++; while (b > a && isbws(s.p[b - 1])) b--; return Bytes(s.p + a, b - a); }
inline Bytes b_lstrip(Str s) { i64 a = 0; while (a < s.n && isbws(s.p[a])) a++; return Bytes(s.p + a, s.n - a); }
inline Bytes b_rstrip(Str s) { i64 b = s.n; while (b > 0 && isbws(s.p[b - 1])) b--; return Bytes(s.p, b); }
inline bool b_isspace(Str s) { if (!s.n) return false; for (i64 i = 0; i < s.n; i++) if (!isbws(s.p[i])) return false; return true; }
inline std::tuple<Bytes, Bytes, Bytes> b_partition(Str s, Str sep) {
  auto t = s_partition(s, sep);
  return {Bytes(std::get<0>(t)), Bytes(std::get<1>(t)), Bytes(std::get<2>(t))};
}
inline std::tuple<Bytes, Bytes, Bytes> b_rpartition(Str s, Str sep) {
  auto t = s_rpartition(s, sep);
  return {Bytes(std::get<0>(t)), Bytes(std::get<1>(t)), Bytes(std::get<2>(t))};
}
inline Bytes b_join(Str sep, const List<Bytes>& l) {
  std::string o;
  for (size_t i = 0; i < l.v->size(); i++) { if (i) o.append(sep.p, (size_t)sep.n); o.append((*l.v)[i].p, (size_t)(*l.v)[i].n); }
  return Bytes(mkstr(o));
}
inline Str b_decode(Str s) { need_ascii(s.p, s.n, "non-ASCII text decoded from bytes"); return s; }
inline Str s_add(Str a, Str b) { std::string o(a.p, (size_t)a.n); o.append(b.p, (size_t)b.n); return mkstr(o); }
inline Str s_mul(Str a, i64 n) { std::string o; for (i64 i = 0; i < n; i++) o.append(a.p, (size_t)a.n); return mkstr(o); }
inline Str s_at(Str s, i64 i) {
  if (i < 0) i += s.n;
  if ((uint64_t)i >= (uint64_t)s.n) die("IndexError", "string index out of range");
  return ch1((unsigned char)s.p[i]);
}
inline Str s_slice(Str s, i64 lo, i64 hi, i64 step = 1) {
  if (step == 1) { norm_slice(s.n, lo, hi, 1); return hi > lo ? Str(s.p + lo, hi - lo) : Str(); }
  norm_slice(s.n, lo, hi, step);
  std::string o;
  for (i64 i = lo; step > 0 ? i < hi : i > hi; i += step) o += s.p[i];
  return mkstr(o);
}
inline Str s_zfill(Str s, i64 w) {
  if (s.n >= w) return s;
  std::string o(s.p, (size_t)s.n);
  size_t at = (!o.empty() && (o[0] == '-' || o[0] == '+')) ? 1 : 0;
  o.insert(at, (size_t)(w - s.n), '0');
  return mkstr(o);
}
inline i64 s_ord_at(Str s, i64 i) {
  if (__builtin_expect((uint64_t)i >= (uint64_t)s.n, 0)) {
    if (i < 0 && i + s.n >= 0) i += s.n;
    else die("IndexError", "string index out of range");
  }
  return (unsigned char)s.p[i];
}
inline bool is_ch(Str s, char c) { return s.n == 1 && s.p[0] == c; }
inline Str chr_(i64 c) {
  if (c < 0 || c > 0x10ffff) die("ValueError", "chr() arg not in range(0x110000)");
  if (c > 127) beyond_native("chr() of a non-ASCII code point");
  return ch1((unsigned char)c);
}
inline i64 ord_(Str s) { if (s.n != 1) die("TypeError", "ord() expected a character"); return (unsigned char)s.p[0]; }
inline List<Str> s_chars(Str s) { List<Str> r; r.v->reserve((size_t)s.n); for (i64 i = 0; i < s.n; i++) r.v->push_back(ch1((unsigned char)s.p[i])); return r; }

// int(str) and float(str) with CPython's grammar: surrounding whitespace, a sign, single underscores
// between digits, base prefixes; anything else is the same ValueError Python raises.
[[noreturn]] inline void bad_literal(const char* what, Str s) {
  std::string m(what);
  putr(m, s);
  die("ValueError", m.c_str());
}
inline int digit_val(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'z') return c - 'a' + 10;
  if (c >= 'A' && c <= 'Z') return c - 'A' + 10;
  return 99;
}
inline i64 parse_int(Str s, i64 base) {
  if (base != 0 && (base < 2 || base > 36)) die("ValueError", "int() base must be >= 2 and <= 36, or 0");
  std::string what = "invalid literal for int() with base " + std::to_string(base) + ": ";
  i64 i = 0, n = s.n;
  while (i < n && isws(s.p[i])) i++;
  while (n > i && isws(s.p[n - 1])) n--;
  bool neg = false;
  if (i < n && (s.p[i] == '-' || s.p[i] == '+')) neg = s.p[i++] == '-';
  i64 b = base;
  bool prefixed = false;
  if (i + 1 < n && s.p[i] == '0') {
    char x = (char)tolower(s.p[i + 1]);
    i64 pb = x == 'x' ? 16 : x == 'o' ? 8 : x == 'b' ? 2 : 0;
    if (pb && (base == 0 || base == pb)) { b = pb; i += 2; prefixed = true; }
  }
  if (b == 0) b = 10;
  if (prefixed && i < n && s.p[i] == '_') i++;  // 0x_1f
  if (i >= n) bad_literal(what.c_str(), s);
  if (base == 0 && !prefixed && s.p[i] == '0') {  // base 0: no leading zeros except in 0 itself
    for (i64 j = i; j < n; j++) if (s.p[j] != '0' && s.p[j] != '_') bad_literal(what.c_str(), s);
  }
  uint64_t v = 0;
  bool prev_digit = false;
  const uint64_t lim = neg ? (uint64_t)INT64_MAX + 1 : (uint64_t)INT64_MAX;
  bool over = false;
  for (; i < n; i++) {
    char c = s.p[i];
    if (c == '_') { if (!prev_digit) bad_literal(what.c_str(), s); prev_digit = false; continue; }
    int d = digit_val(c);
    if (d >= b) bad_literal(what.c_str(), s);
    prev_digit = true;
    if (!over && (v > (lim - (uint64_t)d) / (uint64_t)b)) over = true;
    if (!over) v = v * (uint64_t)b + (uint64_t)d;
  }
  if (!prev_digit) bad_literal(what.c_str(), s);
  if (over) int_overflow();
  return neg ? (i64)(0 - v) : (i64)v;
}
inline i64 parse_int(Str s) {
  // fast path: plain decimal digits, the common case when parsing input
  i64 i = 0, n = s.n;
  while (i < n && isws(s.p[i])) i++;
  bool neg = false;
  if (i < n && (s.p[i] == '-' || s.p[i] == '+')) neg = s.p[i++] == '-';
  i64 st = i;
  uint64_t v = 0;
  while (i < n && i - st < 18 && (unsigned)(s.p[i] - '0') < 10) v = v * 10 + (uint64_t)(s.p[i++] - '0');
  i64 j = i;
  while (j < n && isws(s.p[j])) j++;
  if (i > st && j == n && (i == n || isws(s.p[i]))) return neg ? -(i64)v : (i64)v;
  return parse_int(s, 10);
}
inline bool float_digits(const char*& p, const char* e) {  // digits with single underscores between them
  if (p >= e || !isdigit((unsigned char)*p)) return false;
  while (p < e) {
    if (isdigit((unsigned char)*p)) p++;
    else if (*p == '_' && p + 1 < e && isdigit((unsigned char)p[1])) p++;
    else break;
  }
  return true;
}
inline double parse_float(Str s) {
  const char* p = s.p;
  const char* e = s.p + s.n;
  while (p < e && isws(*p)) p++;
  while (e > p && isws(e[-1])) e--;
  const char* b = p;
  if (p < e && (*p == '+' || *p == '-')) p++;
  std::string word;
  for (const char* q = p; q < e; q++) word += (char)tolower(*q);
  bool ok;
  if (word == "inf" || word == "infinity" || word == "nan") ok = true;
  else {
    bool a = float_digits(p, e), c = false;
    if (p < e && *p == '.') { p++; c = float_digits(p, e); }
    ok = a || c;
    if (ok && p < e && (*p == 'e' || *p == 'E')) {
      p++;
      if (p < e && (*p == '+' || *p == '-')) p++;
      ok = float_digits(p, e);
    }
    ok = ok && p == e;
  }
  if (!ok || b == e) bad_literal("could not convert string to float: ", s);
  std::string t;
  for (const char* q = b; q < e; q++) if (*q != '_') t += *q;
  return strtod(t.c_str(), nullptr);
}

inline List<i64> l_bytes(Str s) { List<i64> r; for (i64 i = 0; i < s.n; i++) r.v->push_back((unsigned char)s.p[i]); return r; }

// ---------- sorting, min, max, sum, heaps

// LSD radix sort on 64-bit ints (sign bit flipped), 8 passes of 8 bits, skipping passes where every key shares the byte.
inline void radix_i64(Vec<i64>& v) {
  size_t n = v.size();
  std::vector<uint64_t> a(n), b(n);
  for (size_t i = 0; i < n; i++) a[i] = (uint64_t)v[i] ^ (1ULL << 63);
  for (int shift = 0; shift < 64; shift += 8) {
    size_t cnt[257] = {0};
    for (size_t i = 0; i < n; i++) cnt[((a[i] >> shift) & 255) + 1]++;
    if (cnt[((a[0] >> shift) & 255) + 1] == n) continue;
    for (int k = 0; k < 256; k++) cnt[k + 1] += cnt[k];
    for (size_t i = 0; i < n; i++) b[cnt[(a[i] >> shift) & 255]++] = a[i];
    a.swap(b);
  }
  for (size_t i = 0; i < n; i++) v[i] = (i64)(a[i] ^ (1ULL << 63));
}

// Without a key, elements that compare equal are equal values, so an unstable sort gives Python's result.
inline void l_sort(const List<i64>& l, bool rev) {
  if (l.v->size() >= 4096) radix_i64(*l.v);
  else std::sort(l.v->begin(), l.v->end());
  if (rev) std::reverse(l.v->begin(), l.v->end());
}
template <class T> void l_sort(const List<T>& l, bool rev) {
  bool stable = EqDistinct<T>::value;
  if constexpr (HasFloat<T>::value || EqDistinct<T>::value) stable = has_zero(l) || stable;
  if (stable) {  // (an explicit comparator: libc++ radix-sorts big arithmetic arrays by bits, -0.0 before 0.0)
    if (!rev) std::stable_sort(l.v->begin(), l.v->end(), [](const auto& a, const auto& b) { return a < b; });
    else std::stable_sort(l.v->begin(), l.v->end(), [](const auto& a, const auto& b) { return b < a; });
  } else if (!rev) std::sort(l.v->begin(), l.v->end());
  else std::sort(l.v->begin(), l.v->end(), [](const auto& a, const auto& b) { return b < a; });
}
template <class T, class F> void l_sort(const List<T>& l, F key, bool rev) {
  using KT = decltype(key(std::declval<T>()));
  std::vector<std::pair<KT, size_t>> ks;
  ks.reserve(l.v->size());
  for (size_t i = 0; i < l.v->size(); i++) ks.emplace_back(key((T)(*l.v)[i]), i);
  if constexpr (HasFloat<KT>::value || EqDistinct<KT>::value) for (auto& k : ks) has_zero(k.first);  // NaN keys: CPython
  if (!rev) std::stable_sort(ks.begin(), ks.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
  else std::stable_sort(ks.begin(), ks.end(), [](const auto& a, const auto& b) { return b.first < a.first; });
  Vec<Store<T>> out;
  out.reserve(ks.size());
  for (auto& p : ks) out.push_back((*l.v)[p.second]);
  *l.v = std::move(out);
}
template <class T> List<T> to_list(const List<T>& l) { return l.copy(); }
template <class K, class V> List<K> to_list(const Dict<K, V>& d) { return d.keys(); }
template <class T> List<T> to_list(const Set<T>& s) { return s.keys(); }
template <class T> List<T> to_list(const Deque<T>& q) { List<T> r; r.v->assign(q.d->v.begin() + q.d->head, q.d->v.end()); return r; }
inline List<Str> to_list(Str s) { return s_chars(s); }
inline List<i64> to_list(Bytes s) { List<i64> r; r.v->reserve((size_t)s.n); for (i64 i = 0; i < s.n; i++) r.v->push_back((unsigned char)s.p[i]); return r; }
template <class T, class... Ts> List<T> to_list(const std::tuple<T, Ts...>& t) {
  List<T> r;
  std::apply([&](const auto&... x) { (r.append(x), ...); }, t);
  return r;
}
template <class C> auto l_sorted(const C& c, bool rev) { auto l = to_list(c); l_sort(l, rev); return l; }
template <class C, class F> auto l_sorted(const C& c, F key, bool rev) { auto l = to_list(c); l_sort(l, key, rev); return l; }
template <class C> auto l_reversed(const C& c) { auto l = to_list(c); l.reverse(); return l; }

template <class T> T l_max(const List<T>& l) {
  if (l.v->empty()) empty_arg("max");
  T b = (*l.v)[0];
  for (auto& x : *l.v) if (b < (T)x) b = x;
  return b;
}
template <class T> T l_min(const List<T>& l) {
  if (l.v->empty()) empty_arg("min");
  T b = (*l.v)[0];
  for (auto& x : *l.v) if ((T)x < b) b = x;
  return b;
}
template <class T, class F> T l_max(const List<T>& l, F key) {
  if (l.v->empty()) empty_arg("max");
  T b = (*l.v)[0];
  auto bk = key(b);
  for (auto& x : *l.v) { auto k = key((T)x); if (bk < k) { b = x; bk = k; } }
  return b;
}
template <class T, class F> T l_min(const List<T>& l, F key) {
  if (l.v->empty()) empty_arg("min");
  T b = (*l.v)[0];
  auto bk = key(b);
  for (auto& x : *l.v) { auto k = key((T)x); if (k < bk) { b = x; bk = k; } }
  return b;
}
template <class C> auto l_max(const C& c) { return l_max(to_list(c)); }
template <class C> auto l_min(const C& c) { return l_min(to_list(c)); }
// sum() exactly as CPython's builtin_sum, whose float algorithm depends on the version (V = minor):
// plain adds before 3.12, Neumaier's compensated sum from 3.12, and from 3.14 ints in a float sum
// are compensated too. sum() of no items (and no float start) is the int 0 in Python.
template <class R, int V> struct Summer;
template <int V> struct Summer<i64, V> {
  i64 s;
  Summer(i64 start, bool) : s(start) {}
  void add(i64 x) { s = ck_add(s, x); }
  i64 get() const { return s; }
};
template <int V> struct Summer<double, V> {
  double hi, lo = 0;
  bool any, float_start;
  Summer(double start, bool fs) : hi(start), any(false), float_start(fs) {}
  void addf(double x) {
    if constexpr (V >= 12) {
      double t = hi + x;
      if (std::fabs(hi) >= std::fabs(x)) lo += (hi - t) + x;
      else lo += (x - t) + hi;
      hi = t;
    } else hi += x;
  }
  void add(double x) { any = true; addf(x); }
  void add(i64 x) {  // an int item in a float sum
    any = true;
    if constexpr (V >= 14) addf((double)x);
    else hi += (double)x;
  }
  void add(bool x) { add((i64)x); }
  double get() const {
    if (!any && !float_start) beyond_native("sum() of no items is the int 0, not a float");
    return (lo && std::isfinite(lo)) ? hi + lo : hi;
  }
};
// A sum of ints and floats mixed, as builtin_sum does it: exact ints until the first float, then floats.
template <int V> struct Summer<Num, V> {
  Summer<double, V> f{0.0, true};
  i64 s = 0;
  bool fm = false;
  Summer(Num start, bool) { if (start.t == 2) { fm = true; f.hi = start.d; } else s = start.i; }
  void add(Num x) {
    if (fm) { if (x.t == 2) f.add(x.d); else f.add(x.i); }
    else if (x.t != 2) s = ck_add(s, x.i);
    else { fm = true; f.hi = (double)s + x.d; }  // int + float, then the float loop
  }
  Num get() const { return fm ? Num(f.get()) : Num(s); }
};
template <class R, int V, class T, class S> R l_sum(const List<T>& l, S start, bool float_start) {
  Summer<R, V> acc((R)start, float_start);
  for (auto& x : *l.v) acc.add((T)x);
  return acc.get();
}

// heapq exactly as CPython's: the same sift steps, so the list's layout (which a program can print or
// index) and the order equal keys come out in are Python's.
template <class T> void h_siftdown(Vec<Store<T>>& h, size_t start, size_t pos) {
  T item = h[pos];
  while (pos > start) {
    size_t parent = (pos - 1) >> 1;
    if ((T)item < (T)h[parent]) { h[pos] = h[parent]; pos = parent; continue; }
    break;
  }
  h[pos] = item;
}
template <class T> void h_siftup(Vec<Store<T>>& h, size_t pos) {
  size_t end = h.size(), start = pos, child = 2 * pos + 1;
  T item = h[pos];
  while (child < end) {
    size_t right = child + 1;
    if (right < end && !((T)h[child] < (T)h[right])) child = right;
    h[pos] = h[child];
    pos = child;
    child = 2 * pos + 1;
  }
  h[pos] = item;
  h_siftdown<T>(h, start, pos);
}
template <class T> void h_push(const List<T>& h, const T& x) { h.v->push_back(x); h_siftdown<T>(*h.v, 0, h.v->size() - 1); }
template <class T> T h_pop(const List<T>& h) {
  if (h.v->empty()) die("IndexError", "index out of range");
  T last = h.v->back();
  h.v->pop_back();
  if (h.v->empty()) return last;
  T r = (*h.v)[0];
  (*h.v)[0] = last;
  h_siftup<T>(*h.v, 0);
  return r;
}
template <class T> void h_heapify(const List<T>& h) { for (size_t i = h.v->size() / 2; i-- > 0;) h_siftup<T>(*h.v, i); }
template <class T> T h_pushpop(const List<T>& h, T x) {
  if (!h.v->empty() && (T)(*h.v)[0] < x) { T top = (*h.v)[0]; (*h.v)[0] = x; x = top; h_siftup<T>(*h.v, 0); }
  return x;
}
template <class T> T h_replace(const List<T>& h, const T& x) {
  if (h.v->empty()) die("IndexError", "index out of range");
  T r = (*h.v)[0];
  (*h.v)[0] = x;
  h_siftup<T>(*h.v, 0);
  return r;
}

template <class T> Dict<T, i64> counter_from(const List<T>& l) { Dict<T, i64> d; d.d->flavor = D_COUNTER; for (auto& x : *l.v) d[x] += 1; return d; }
inline Dict<Str, i64> counter_from(Str s) { Dict<Str, i64> d; d.d->flavor = D_COUNTER; for (i64 i = 0; i < s.n; i++) d[ch1((unsigned char)s.p[i])] += 1; return d; }
template <> inline void Set<Str>::update(Str str) const { for (i64 i = 0; i < str.n; i++) add(ch1((unsigned char)str.p[i])); }
inline Set<Str> set_from(Str s) { Set<Str> r; r.update(s); return r; }

inline List<Str> g_argv;
inline void set_argv(int argc, char** argv) {
  for (int i = 0; i < argc; i++) g_argv.append(Str(argv[i], (i64)strlen(argv[i])));
  for (int i = 1; i < argc; i++) need_ascii(argv[i], (i64)strlen(argv[i]), "non-ASCII text in the arguments");
}

#if !defined(FLINT_EXT) && !defined(__EMSCRIPTEN__)
// `flint run` passes FLINT_RERUN = "<python>\n<script>\n<pythonpath>". The rerun gets the same argv and
// the same stdin: whatever this process read is replayed from a temporary file.
inline void rerun_in_python(const char* why) {
  const char* spec = getenv("FLINT_RERUN");
  if (!spec || g_committed) return;
  std::string sp(spec);
  size_t a = sp.find('\n'), b = a == std::string::npos ? a : sp.find('\n', a + 1);
  if (b == std::string::npos) return;
  std::string py = sp.substr(0, a), script = sp.substr(a + 1, b - a - 1), path = sp.substr(b + 1);
  if (g_loaded) {
    const char* td = getenv("TMPDIR");
    std::string t = std::string(td && *td ? td : "/tmp") + "/flint-stdin-XXXXXX";
    int fd = mkstemp(t.data());
    if (fd < 0) return;
    unlink(t.c_str());
    for (i64 off = 0; off < g_in.n;) {
      ssize_t w = write(fd, g_in.p + off, (size_t)(g_in.n - off));
      if (w <= 0) { close(fd); return; }
      off += w;
    }
    lseek(fd, 0, SEEK_SET);
    dup2(fd, 0);
    close(fd);
  }
  if (!path.empty()) {
    const char* old = getenv("PYTHONPATH");
    setenv("PYTHONPATH", (old && *old ? path + ":" + old : path).c_str(), 1);
  }
  setenv("FLINT_RERUN_WHY", why, 1);
  unsetenv("FLINT_RERUN");
  std::vector<std::string> args = {py, "-c", "import sys; from flintlang.hybrid import main; main(sys.argv[1:])", script};
  for (i64 i = 1; i < len(g_argv); i++) args.push_back(std::string(g_argv[i].p, (size_t)g_argv[i].n));
  std::vector<char*> av;
  for (auto& x : args) av.push_back(x.data());
  av.push_back(nullptr);
  execv(py.c_str(), av.data());  // only returns on failure: then the caller reports the error
}
#endif

// ---------- entry point: run on a 1 GB stack so deep recursion works

void flint_main();
inline void* flint_thread(void*) { flint_main(); return nullptr; }
inline int flint_start() {
#ifdef __EMSCRIPTEN__
  flint_main();  // the browser has no big-stack thread; top-level code runs once at load
  flush_out();
  return 0;
#endif
  // 1 GB of stack is virtual until touched, but some Linux setups refuse a thread that
  // large. Step down rather than fail, and run on this thread if no thread will start.
  for (size_t stack : {(size_t)1 << 30, (size_t)256 << 20, (size_t)64 << 20, (size_t)8 << 20}) {
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setstacksize(&a, stack);
    if (getenv("FLINT_RERUN")) g_flush_at = (size_t)64 << 20;
    pthread_t t;
    int started = pthread_create(&t, &a, flint_thread, nullptr);
    pthread_attr_destroy(&a);
    if (started == 0) {
      pthread_join(t, nullptr);
      flush_out();
      return 0;
    }
  }
  flint_main();
  flush_out();
  return 0;
}
