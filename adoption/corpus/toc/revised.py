#!/usr/bin/env python3
"""Generate a GitHub-style table of contents for a Markdown file.

Usage: make_toc.py [input.md] [output.md]   (defaults: HANDBOOK.md TOC.md)
"""
import re
import sys
from pathlib import Path

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")


def slugify(text):
    text = text.strip().lower()
    # keep letters, digits, underscore, hyphen, spaces (GitHub drops other punctuation)
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def fence_marker(line):
    m = FENCE.match(line)
    return m.group(1) if m else ""


def heading_parts(line):
    m = HEADING.match(line)
    if m and m.group(2):
        return len(m.group(1)), m.group(2)
    return 0, ""


def headings(lines):
    result = []
    fence = ""
    for line in lines:
        marker = fence_marker(line)
        if marker:
            if fence == "":
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ""
            continue
        if fence:
            continue
        level, text = heading_parts(line)
        if level:
            result.append((level, text))
    return result


def build_toc(lines):
    used = {}
    stack = []  # heading levels of open ancestors
    out = []
    for level, text in headings(lines):
        while stack and stack[-1] >= level:
            stack.pop()
        stack.append(level)

        base = slugify(text)
        slug = base
        n = used.get(base, 0)
        if base in used:
            # GitHub appends -1, -2, ... and skips suffixes that are already taken
            while slug in used:
                n += 1
                slug = f"{base}-{n}"
            used[base] = n
        used[slug] = used.get(slug, 0)

        label = text.replace("[", r"\[").replace("]", r"\]")
        out.append(f"{'  ' * (len(stack) - 1)}- [{label}](#{slug})")
    return out


def main():
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "HANDBOOK.md")
    dst = Path(sys.argv[2] if len(sys.argv) > 2 else "TOC.md")
    toc = build_toc(src.read_text(encoding="utf-8").splitlines())
    dst.write_text("\n".join(toc) + "\n", encoding="utf-8")
    print(f"wrote {len(toc)} entries to {dst}")


if __name__ == "__main__":
    main()
