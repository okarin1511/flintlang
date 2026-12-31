#!/usr/bin/env python3
"""Summarize sales CSVs: revenue per region and top product by units.

Usage: python3 summarize_sales.py [data_dir]   (default: ./data next to this script)
"""
import csv
import sys
from pathlib import Path


def parse_row(row):
    region = row["region"].strip()
    product = row["product"].strip()
    n = int(row["units"])
    price = float(row["unit_price"])
    if not region or not product:
        raise ValueError("missing region/product")
    return region, product, n, price


def tally(names, datas):
    revenue = {}
    units = {}
    rows = skipped = 0
    for k in range(len(names)):
        name = names[k]
        for i, row in enumerate(datas[k], start=2):
            try:
                region, product, n, price = parse_row(row)
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                skipped += 1
                print(f"skipped {name}:{i}: {e}", file=sys.stderr)
                continue
            rows += 1
            revenue[region] = revenue.get(region, 0.0) + n * price
            units[product] = units.get(product, 0) + n
    return rows, skipped, revenue, units


def read_all(data_dir):
    names = []
    datas = []
    for path in sorted(data_dir.glob("*.csv")):
        with path.open(newline="") as f:
            datas.append([dict(r) for r in csv.DictReader(f)])
        names.append(path.name)
    return names, datas


def main():
    data_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "data"
    names, datas = read_all(data_dir)
    rows, skipped, revenue, units = tally(names, datas)

    print(f"Files: {len(names)}  Rows: {rows}  Skipped: {skipped}\n")
    print("Revenue by region:")
    for region, total in sorted(revenue.items(), key=lambda kv: -kv[1]):
        print(f"  {region:<10} {total:>14,.2f}")
    print("\nUnits by product:")
    for product, n in sorted(units.items(), key=lambda kv: -kv[1]):
        print(f"  {product:<12} {n:>8,}")
    if units:
        top = max(units, key=units.get)
        print(f"\nTop product by units: {top} ({units[top]:,})")


if __name__ == "__main__":
    main()
