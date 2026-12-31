#!/usr/bin/env python3
"""Per-language avg stars and top words in 4-5 star reviews; best city overall.

Usage: python3 analyze_reviews.py [reviews.tsv]
"""
import csv, re, sys, unicodedata
from collections import Counter, defaultdict

def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "reviews.tsv"
    stars = defaultdict(list)
    words = defaultdict(Counter)
    cities = defaultdict(list)

    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            s = int(row["stars"])
            lang = row["lang"]
            stars[lang].append(s)
            cities[unicodedata.normalize("NFC", row["hotel_city"])].append(s)
            if s >= 4:
                words[lang].update(re.findall(r"\w+", row["text"].lower()))

    for lang in sorted(stars):
        avg = sum(stars[lang]) / len(stars[lang])
        print(f"== {lang}: {len(stars[lang])} reviews, average {avg:.2f} stars")
        top = ", ".join(f"{w} ({n})" for w, n in words[lang].most_common(10))
        print(f"   top 10 words (4-5 stars): {top}")

    avgs = {c: sum(v) / len(v) for c, v in cities.items()}
    print("\nCity averages (best first):")
    for c, a in sorted(avgs.items(), key=lambda x: -x[1])[:5]:
        print(f"   {c}: {a:.3f} ({len(cities[c])} reviews)")
    print(f"Best city: {max(avgs, key=avgs.get)}")


if __name__ == "__main__":
    main()
