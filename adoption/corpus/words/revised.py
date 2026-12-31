#!/usr/bin/env python3
"""Show the most common non-stopword words across all .txt files in a folder.

Usage: python3 topwords.py [-n 10] [-d books]
"""
import argparse
import re
from pathlib import Path

STOPWORDS = set("""
a about above after again against all am an and any are aren't as at be because
been before being below between both but by can can't cannot could couldn't did
didn't do does doesn't doing don't down during each few for from further had
hadn't has hasn't have haven't having he he'd he'll he's her here here's hers
herself him himself his how how's i i'd i'll i'm i've if in into is isn't it
it's its itself let's me more most mustn't my myself no nor not of off on once
only or other ought our ours ourselves out over own same shan't she she'd she'll
she's should shouldn't so some such than that that's the their theirs them
themselves then there there's these they they'd they'll they're they've this
those through to too under until up very was wasn't we we'd we'll we're we've
were weren't what what's when when's where where's which while who who's whom
why why's with won't would wouldn't you you'd you'll you're you've your yours
yourself yourselves
also upon shall will may might must us one said say says yet thus
""".split())

WORD_RE = re.compile(r"[a-z][a-z0-9]*(?:'[a-z]+)*")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("-n", type=int, default=10, help="how many words to show")
    p.add_argument("-d", default=str(Path(__file__).parent / "books"),
                   help="folder containing .txt files")
    args = p.parse_args()

    files = sorted(Path(args.d).glob("*.txt"))
    if not files:
        raise SystemExit(f"No .txt files in {args.d}")

    counts = {}
    for f in files:
        text = f.read_text(encoding="utf-8", errors="ignore").lower()
        text = text.replace("’", "'")
        for w in WORD_RE.findall(text):
            if w not in STOPWORDS and len(w) > 1:
                counts[w] = counts.get(w, 0) + 1

    print(f"Top {args.n} words across {len(files)} files:")
    for i, (w, c) in enumerate(sorted(counts.items(), key=lambda kv: kv[1],
                                        reverse=True)[:max(args.n, 0)], 1):
        print(f"{i:>3}. {w:<15} {c}")


if __name__ == "__main__":
    main()
