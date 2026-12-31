#!/usr/bin/env python3
"""Generate per-customer plain-text invoices and per-country gross revenue.

Usage: python3 generate_invoices.py [data_dir] [out_dir]
Defaults: the folder containing this script, and <data_dir>/invoices.
VAT is computed per line (rounded half-up to cents) so figures add up exactly.
"""
import json, sys
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

CENT = Decimal("0.01")
money = lambda d: d.quantize(CENT, ROUND_HALF_UP)

def load(base, n):
    return json.loads((base / n).read_text(encoding="utf-8"), parse_float=Decimal)


def main():
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else base / "invoices"
    customers = {c["id"]: c for c in load(base, "customers.json")}
    orders = load(base, "orders.json")
    rates = {k: Decimal(str(v)) for k, v in load(base, "vat_rates.json").items()}

    by_cust = defaultdict(list)
    for o in orders:
        if o["customer"] not in customers:
            sys.exit(f"Order {o['order']} references unknown customer {o['customer']}")
        by_cust[o["customer"]].append(o)
    missing = {c["country"] for c in customers.values()} - rates.keys()
    if missing:
        sys.exit(f"No VAT rate for: {', '.join(sorted(missing))}")

    out.mkdir(exist_ok=True)
    for f in out.glob("invoice_*.txt"):
        f.unlink()
    country_gross = defaultdict(Decimal)

    for cid, cust in sorted(customers.items()):
        rate = rates[cust["country"]]
        L = [f"INVOICE", f"Customer: {cust['name']} (ID {cid})",
             f"Location: {cust['city']}, {cust['country']}", f"VAT rate: {rate}%", ""]
        tn = tv = Decimal(0)
        for o in by_cust.get(cid, []):
            L.append(f"Order {o['order']}")
            on = ov = Decimal(0)
            for ln in o["lines"]:
                net = money(ln["qty"] * ln["price"])
                vat = money(net * rate / 100)
                on += net; ov += vat
                L.append(f"  {ln['item']:<14}{ln['qty']:>4} x {ln['price']:>9,.2f}"
                         f"  net {net:>10,.2f}  VAT {vat:>9,.2f}  gross {net+vat:>10,.2f}")
            L.append(f"  Order total: net {on:,.2f}  VAT {ov:,.2f}  gross {on+ov:,.2f}\n")
            tn += on; tv += ov
        L += ["=" * 40, f"Total net:   {tn:>12,.2f}", f"Total VAT:   {tv:>12,.2f}",
              f"Total gross: {tn+tv:>12,.2f}"]
        country_gross[cust["country"]] += tn + tv
        (out / f"invoice_{cid:04d}.txt").write_text("\n".join(L) + "\n", encoding="utf-8")

    print(f"Wrote {len(customers)} invoices to {out}\n\nGross revenue per country:")
    for k, v in sorted(country_gross.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<10}{v:>16,.2f}")
    print(f"  {'TOTAL':<10}{sum(country_gross.values()):>16,.2f}")


if __name__ == "__main__":
    main()
