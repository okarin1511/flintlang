#!/usr/bin/env python3
"""Turn titles into unique URL slugs. Usage: slugify.py [titles.txt] [slugs.txt]"""
import re
import sys
import unicodedata

# Letters that don't decompose under NFKD
SPECIAL = {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ð": "d",
           "þ": "th", "ł": "l", "ı": "i"}


def slugify(title, special):
    t = title.lower()
    t = "".join(special.get(c, c) for c in t)
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"['’`]", "", t)           # don't -> dont
    t = re.sub(r"[^a-z0-9]+", "-", t)     # everything else separates words
    return t.strip("-") or "untitled"


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "titles.txt"
    dst = sys.argv[2] if len(sys.argv) > 2 else "slugs.txt"
    with open(src, encoding="utf-8") as f:
        titles = f.read().splitlines()
    used, counts, out = set(), {}, []
    for title in titles:
        base = slugify(title, SPECIAL)
        slug = base
        n = counts.get(base, 1)
        while slug in used:
            n += 1
            slug = f"{base}-{n}"
        counts[base] = n
        used.add(slug)
        out.append(slug)
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")


main()
