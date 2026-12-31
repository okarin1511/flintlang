#!/usr/bin/env python3
"""Command-line todo app. Tasks are stored in todo.json next to this script
(override with the TODO_FILE environment variable).

Usage:
  todo.py add "Write report" -p high [-d 2027-01-15]
  todo.py list [--all]
  todo.py done ID
  todo.py delete ID
"""
import argparse
import json
import os
import sys
from datetime import date

PRIORITIES = {"high": 0, "medium": 1, "low": 2}
DEFAULT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "todo.json")
FILE = os.environ.get("TODO_FILE", DEFAULT_FILE)


def load():
    if not os.path.exists(FILE):
        return {"next_id": 1, "tasks": []}
    with open(FILE) as f:
        return json.load(f)


def save(data):
    tmp = FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, FILE)


def valid_date(s):
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid date '{s}', use YYYY-MM-DD")


def find(data, task_id):
    for t in data["tasks"]:
        if t["id"] == task_id:
            return t
    sys.exit(f"No task with id {task_id}")


def cmd_add(args):
    data = load()
    task = {"id": data["next_id"], "title": args.title, "priority": args.priority,
            "due": args.due, "done": False}
    data["next_id"] += 1
    data["tasks"].append(task)
    save(data)
    print(f"Added #{task['id']}: {task['title']}")


def cmd_list(args):
    data = load()
    tasks = [t for t in data["tasks"] if args.all or not t["done"]]
    # priority first, then due date (no due date sorts last), then id
    tasks.sort(key=lambda t: (t["done"], PRIORITIES[t["priority"]],
                              t["due"] is None, t["due"] or "", t["id"]))
    if not tasks:
        print("No tasks.")
        return
    today = date.today().isoformat()
    print(f"{'ID':>3}  {'':3} {'PRIORITY':<8}  {'DUE':<10}  TITLE")
    for t in tasks:
        mark = "[x]" if t["done"] else "[ ]"
        due = t["due"] or "-"
        late = " (overdue)" if t["due"] and t["due"] < today and not t["done"] else ""
        print(f"{t['id']:>3}  {mark} {t['priority']:<8}  {due:<10}  {t['title']}{late}")


def cmd_done(args):
    data = load()
    t = find(data, args.id)
    t["done"] = True
    save(data)
    print(f"Marked #{t['id']} done: {t['title']}")


def cmd_delete(args):
    data = load()
    t = find(data, args.id)
    data["tasks"].remove(t)
    save(data)
    print(f"Deleted #{t['id']}: {t['title']}")


def main():
    p = argparse.ArgumentParser(description="Simple command-line todo app")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="add a task")
    a.add_argument("title")
    a.add_argument("-p", "--priority", choices=PRIORITIES, default="medium")
    a.add_argument("-d", "--due", type=valid_date, help="due date, YYYY-MM-DD")
    a.set_defaults(func=cmd_add)

    l = sub.add_parser("list", help="list tasks (pending only unless --all)")
    l.add_argument("-a", "--all", action="store_true", help="include completed tasks")
    l.set_defaults(func=cmd_list)

    d = sub.add_parser("done", help="mark a task done")
    d.add_argument("id", type=int)
    d.set_defaults(func=cmd_done)

    x = sub.add_parser("delete", help="delete a task")
    x.add_argument("id", type=int)
    x.set_defaults(func=cmd_delete)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
