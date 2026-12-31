#!/usr/bin/env python3
"""Hand-written JSON parser; reports value counts per type and max nesting depth.

Usage: python3 jsonstats.py [file.json]   (default: config.json next to this script)

Depth: each open object/array adds 1; scalars at top level have depth 0,
a top-level array/object has depth 1. Object keys are not counted as values.
The parser is iterative, so deep nesting cannot hit Python's recursion limit.
"""
import os
import sys

WS = " \t\n\r"
ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class JSONError(Exception):
    pass


def fail(s, i, msg):
    line = s.count("\n", 0, i) + 1
    col = i - (s.rfind("\n", 0, i) + 1) + 1
    raise JSONError(f"{msg} at line {line}, column {col}")


def skip_ws(s, i):
    n = len(s)
    while i < n and s[i] in WS:
        i += 1
    return i


def read_string(s, i):
    """Parse the string starting at s[i] (the opening quote); return (value, next index)."""
    i += 1  # opening quote
    out = []
    while True:
        if i >= len(s):
            fail(s, i, "unterminated string")
        c = s[i]
        if c == '"':
            i += 1
            return "".join(out), i
        if c == "\\":
            i += 1
            e = s[i] if i < len(s) else ""
            if e in ESC:
                out.append(ESC[e])
                i += 1
            elif e == "u":
                h = s[i + 1:i + 5]
                if len(h) != 4 or any(x not in "0123456789abcdefABCDEF" for x in h):
                    fail(s, i, "bad \\u escape")
                cp = int(h, 16)
                i += 5
                # combine surrogate pairs
                if 0xD800 <= cp < 0xDC00 and s[i:i + 2] == "\\u":
                    h2 = s[i + 2:i + 6]
                    if len(h2) == 4 and all(x in "0123456789abcdefABCDEF" for x in h2):
                        lo = int(h2, 16)
                        if 0xDC00 <= lo < 0xE000:
                            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)
                            i += 6
                out.append(chr(cp))
            else:
                fail(s, i, "bad escape")
        elif c < " ":
            fail(s, i, "control character in string")
        else:
            out.append(c)
            i += 1


def read_number(s, i):
    """Validate the number starting at s[i]; return the next index."""
    n = len(s)
    start = i
    if i < n and s[i] == "-":
        i += 1
    if i < n and s[i] == "0":
        i += 1
    elif i < n and s[i] in "123456789":
        while i < n and s[i].isdigit():
            i += 1
    else:
        fail(s, i, "invalid number")
    if i < n and s[i] == ".":
        i += 1
        d = i
        while i < n and s[i] in "0123456789":
            i += 1
        if i == d:
            fail(s, i, "invalid number fraction")
    if i < n and s[i] in "eE":
        i += 1
        if i < n and s[i] in "+-":
            i += 1
        d = i
        while i < n and s[i] in "0123456789":
            i += 1
        if i == d:
            fail(s, i, "invalid number exponent")
    float(s[start:i])
    return i


def read_key(s, i):
    i = skip_ws(s, i)
    if i >= len(s) or s[i] != '"':
        fail(s, i, "expected string key")
    _, i = read_string(s, i)
    i = skip_ws(s, i)
    if i >= len(s) or s[i] != ":":
        fail(s, i, "expected ':'")
    return i + 1


def scan(s, counts, max_depth):
    """Parse all of s, updating counts; return the max nesting depth."""
    i = 0
    stack = []  # entries: "array" or "object"
    while True:
        # ---- parse one value (or open a container) ----
        i = skip_ws(s, i)
        if i >= len(s):
            fail(s, i, "unexpected end of input")
        c = s[i]
        if c == "{":
            i += 1
            counts["object"] += 1
            stack.append("object")
            max_depth = max(max_depth, len(stack))
            i = skip_ws(s, i)
            if i < len(s) and s[i] == "}":
                i += 1
                stack.pop()
            else:
                i = read_key(s, i)
                continue
        elif c == "[":
            i += 1
            counts["array"] += 1
            stack.append("array")
            max_depth = max(max_depth, len(stack))
            i = skip_ws(s, i)
            if i < len(s) and s[i] == "]":
                i += 1
                stack.pop()
            else:
                continue
        elif c == '"':
            _, i = read_string(s, i)
            counts["string"] += 1
        elif c == "-" or c.isdigit():
            i = read_number(s, i)
            counts["number"] += 1
        elif s.startswith("true", i):
            i += 4
            counts["boolean"] += 1
        elif s.startswith("false", i):
            i += 5
            counts["boolean"] += 1
        elif s.startswith("null", i):
            i += 4
            counts["null"] += 1
        else:
            fail(s, i, f"unexpected character {c!r}")

        # ---- a value just completed: close containers / move to next ----
        while True:
            if not stack:
                i = skip_ws(s, i)
                if i != len(s):
                    fail(s, i, "trailing data")
                return max_depth
            i = skip_ws(s, i)
            if i >= len(s):
                fail(s, i, "unexpected end of input")
            c = s[i]
            close = "]" if stack[-1] == "array" else "}"
            if c == ",":
                i += 1
                if stack[-1] == "object":
                    i = skip_ws(s, i)
                    i = read_key(s, i)
                break  # parse next value
            if c == close:
                i += 1
                stack.pop()
                continue  # container completed -> it is itself a finished value
            fail(s, i, f"expected ',' or '{close}'")


class Parser:
    def __init__(self, text):
        self.s = text
        self.i = 0
        self.counts = {t: 0 for t in ("object", "array", "string", "number", "boolean", "null")}
        self.max_depth = 0

    def parse(self):
        self.max_depth = scan(self.s, self.counts, self.max_depth)


def main():
    default = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    path = sys.argv[1] if len(sys.argv) > 1 else default
    with open(path, encoding="utf-8") as f:
        text = f.read()
    p = Parser(text)
    try:
        p.parse()
    except JSONError as e:
        sys.exit(f"parse error: {e}")
    total = sum(p.counts.values())
    for t, n in p.counts.items():
        print(f"{t:8} {n}")
    print(f"{'total':8} {total}")
    print(f"max nesting depth: {p.max_depth}")


if __name__ == "__main__":
    main()
