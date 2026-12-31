#!/usr/bin/env python3
"""Deduplicate contacts.csv -> contacts_clean.csv (one row per person, keyed on email)."""
import csv, re, sys

def norm_phone(p):
    d = re.sub(r"\D", "", p)
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"({d[:3]}) {d[3:6]}-{d[6:]}" if len(d) == 10 else p.strip()

def norm_name(n):
    return " ".join(w[:1].upper() + w[1:].lower() for w in n.split())

def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "contacts.csv"
    dst = sys.argv[2] if len(sys.argv) > 2 else "contacts_clean.csv"

    seen = {}
    with open(src, newline="") as f:
        for r in csv.DictReader(f):
            email = r["email"].strip().lower()
            seen.setdefault(email, {"name": norm_name(r["name"]), "email": email,
                                    "phone": norm_phone(r["phone"])})

    with open(dst, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["name", "email", "phone"])
        w.writeheader()
        w.writerows(seen.values())

    print(f"{len(seen)} unique contacts written to {dst}")


if __name__ == "__main__":
    main()
