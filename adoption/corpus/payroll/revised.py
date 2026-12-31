#!/usr/bin/env python3
"""Compute monthly payroll. Usage: python3 payroll.py [employees.csv] [timesheets.csv] [payroll.csv]
Weeks start Monday; hours over 40 in a week are paid at 1.5x."""
import csv, sys
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

def read_rows(path):
    return list(csv.DictReader(open(path, encoding="utf-8")))


def main():
    emp_f, ts_f, out_f = (sys.argv[1:] + ["employees.csv", "timesheets.csv", "payroll.csv"][len(sys.argv) - 1:])[:3]
    rates = {}
    names = {}
    for r in read_rows(emp_f):
        rates[r["id"]] = Decimal(r["hourly_rate"]); names[r["id"]] = r["name"]

    weekly = defaultdict(lambda: defaultdict(Decimal))  # id -> week start -> hours
    for r in csv.DictReader(open(ts_f, encoding="utf-8")):
        d = datetime.strptime(r["date"], "%Y-%m-%d")
        a = datetime.strptime(r["date"] + " " + r["clock_in"], "%Y-%m-%d %H:%M")
        b = datetime.strptime(r["date"] + " " + r["clock_out"], "%Y-%m-%d %H:%M")
        if b <= a: b += timedelta(days=1)  # overnight shift
        wk = (d - timedelta(days=d.weekday())).date()
        weekly[r["employee_id"]][wk] += Decimal((b - a).seconds) / 3600

    q = lambda x, p="0.01": x.quantize(Decimal(p), ROUND_HALF_UP)
    total = Decimal(0)
    with open(out_f, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(["name", "regular_hours", "overtime_hours", "pay", "employee_id"])
        for i in names:
            reg = sum((min(h, 40) for h in weekly[i].values()), Decimal(0))
            ot = sum((max(h - 40, 0) for h in weekly[i].values()), Decimal(0))
            pay = q(rates[i] * (reg + ot * Decimal("1.5")))
            total += pay
            w.writerow([names[i], q(reg), q(ot), pay, i])
    print(f"Total payroll: {total:,.2f}")


if __name__ == "__main__":
    main()
