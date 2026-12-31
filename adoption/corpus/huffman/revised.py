#!/usr/bin/env python3
"""Byte-level Huffman compressor. Usage: python3 huffman.py [input] (default book.txt)
Writes <input>.huff and <input>.decoded, then verifies the round trip."""
import hashlib, heapq, struct, sys
from collections import Counter

def build_codes(freq):
    heap = [(f, i, (s,)) for i, (s, f) in enumerate(sorted(freq.items()))]
    heapq.heapify(heap)
    codes = {s: "" for s in freq}
    n = len(heap)
    if n == 1:
        return {next(iter(freq)): "0"}
    while len(heap) > 1:
        f1, _, a = heapq.heappop(heap)
        f2, _, b = heapq.heappop(heap)
        for s in a: codes[s] = "0" + codes[s]
        for s in b: codes[s] = "1" + codes[s]
        heapq.heappush(heap, (f1 + f2, n, a + b)); n += 1
    return codes

def compress(data):
    freq = Counter(data)
    codes = build_codes(freq)
    # header: symbol count, then (byte, 8-byte freq) pairs; then total length
    header = struct.pack(">H", len(freq))
    for s, f in sorted(freq.items()):
        header += struct.pack(">BQ", s, f)
    table = [codes.get(b, "") for b in range(256)]
    bits = "".join(table[b] for b in data)
    pad = (-len(bits)) % 8
    bits += "0" * pad
    body = int(bits, 2).to_bytes(len(bits) // 8, "big") if bits else b""
    return header + struct.pack(">B", pad) + body, freq, codes

def decompress(blob):
    k = struct.unpack_from(">H", blob, 0)[0]
    freq = {}
    off = 2
    for _ in range(k):
        s, f = struct.unpack_from(">BQ", blob, off); off += 9
        freq[s] = f
    pad = blob[off]; off += 1
    codes = build_codes(freq)
    rev = {c: s for s, c in codes.items()}
    total = sum(freq.values())
    bits = bin(int.from_bytes(blob[off:], "big"))[2:].zfill(8 * (len(blob) - off)) if len(blob) > off else ""
    if pad: bits = bits[:-pad]
    out, cur = [0] * total, ""
    n = 0
    for ch in bits:
        cur += ch
        if cur in rev:
            if n < total: out[n] = rev[cur]
            n += 1; cur = ""
    assert n == total
    return bytes(out)

def show(s): return repr(chr(s)) if 32 < s < 127 else {32: "' ' (space)", 10: r"'\n'", 13: r"'\r'", 9: r"'\t'"}.get(s, f"0x{s:02x}")

if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "book.txt"
    data = open(path, "rb").read()
    blob, freq, codes = compress(data)
    open(path + ".huff", "wb").write(blob)
    back = decompress(open(path + ".huff", "rb").read())
    open(path + ".decoded", "wb").write(back)
    print(f"Original:   {len(data):,} bytes")
    print(f"Compressed: {len(blob):,} bytes (incl. {len(blob) - (sum(len(codes[b]) * f for b, f in freq.items()) + 7) // 8:,}-byte header)")
    print(f"Ratio:      {len(blob) / len(data):.4f}  (saved {100 * (1 - len(blob) / len(data)):.2f}%)")
    print("\nTop 10 symbols:")
    print(f"{'symbol':<14}{'count':>10}  code")
    for s, f in freq.most_common(10):
        print(f"{show(s):<14}{f:>10,}  {codes[s]}")
    h1, h2 = hashlib.sha256(data).hexdigest(), hashlib.sha256(back).hexdigest()
    print(f"\nSHA-256 original: {h1}\nSHA-256 decoded:  {h2}")
    print("Length equal:", len(data) == len(back), "| Bytes identical:", data == back)
    sys.exit(0 if data == back else 1)
