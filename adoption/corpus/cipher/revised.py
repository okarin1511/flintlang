#!/usr/bin/env python3
"""Crack a Caesar cipher via letter frequencies: secret.txt -> plain.txt."""
import string
import sys
from collections import Counter

# English letter frequencies (percent), a..z
ENGLISH = [8.167, 1.492, 2.782, 4.253, 12.702, 2.228, 2.015, 6.094, 6.966,
           0.153, 0.772, 4.025, 2.406, 6.749, 7.507, 1.929, 0.095, 5.987,
           6.327, 9.056, 2.758, 0.978, 2.360, 0.150, 1.974, 0.074]


def shift(text, k):
    out = []
    for c in text:
        if c.isalpha():
            base = ord('A') if c.isupper() else ord('a')
            out.append(chr((ord(c) - base - k) % 26 + base))
        else:
            out.append(c)
    return ''.join(out)


def find_key(text, english):
    counts = Counter(c for c in text.lower() if c in string.ascii_lowercase)
    total = sum(counts.values())
    best_key, best_score = 0, float('inf')
    for k in range(26):
        # chi-squared of the text decrypted with key k vs. English
        score = 0.0
        for i in range(26):
            observed = counts[chr((i + k) % 26 + 97)]
            expected = english[i] / 100 * total
            score += (observed - expected) ** 2 / expected
        if score < best_score:
            best_key, best_score = k, score
    return best_key


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else 'secret.txt'
    dst = sys.argv[2] if len(sys.argv) > 2 else 'plain.txt'
    with open(src, encoding='utf-8') as f:
        cipher = f.read()
    key = find_key(cipher, ENGLISH)
    plain = shift(cipher, key)
    with open(dst, 'w', encoding='utf-8') as f:
        f.write(plain)
    print(f'Key (shift): {key}')
    print(plain[:200])


if __name__ == '__main__':
    main()
