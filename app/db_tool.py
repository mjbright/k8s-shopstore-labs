#!/usr/bin/env python3
"""
db_tool.py - inspect / dump / load / empty the ShopStore SQLite database.
Python standard library only (works in python:3.x-slim, on a Node, or on your laptop).

Usage:
  db_tool.py [--db PATH] stats                 row counts per table
  db_tool.py [--db PATH] dump                  human readable dump of every table
  db_tool.py [--db PATH] table NAME            human readable dump of ONE table (exit 2 if unknown)
  db_tool.py [--db PATH] sqldump [FILE]        SQL dump (like `sqlite3 .dump`) to stdout or FILE
  db_tool.py [--db PATH] load FILE             load an SQL dump into a NEW/empty database file
  db_tool.py [--db PATH] empty [--all]         delete customers, sessions, carts, orders and
                                               reset stock (--all: drop every table; the app
                                               re-creates and re-seeds them at next start)

The database path defaults to $DB_PATH, then ./data/shopstore.db
"""
import argparse
import os
import sqlite3
import sys

TABLES = ["users", "sessions", "products", "cart_items", "orders", "order_items", "stock_log"]
SEED_STOCK = {  # sku -> initial stock (kept in sync with shopstore.py SEED_PRODUCTS)
    "M-TR-001": 10, "M-TR-002": 8, "M-TR-003": 2, "M-UP-001": 20, "M-UP-002": 15, "M-SH-001": 5,
    "M-SH-002": 6, "M-SO-001": 30, "M-SO-002": 25, "W-DR-001": 7, "W-DR-002": 4, "W-DR-003": 1,
    "W-SK-001": 9, "W-SK-002": 6, "W-UW-001": 20, "W-UW-002": 10, "W-SH-001": 5, "W-SH-002": 8,
    "W-SH-003": 3,
}
HIDDEN = {"pw_hash", "salt"}  # never print password material


def connect(path, must_exist=True):
    if must_exist and not os.path.exists(path):
        sys.exit(f"ERROR: database {path} does not exist")
    return sqlite3.connect(path)


def existing_tables(conn):
    return [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                       "AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def print_table(conn, name):
    cur = conn.execute(f"SELECT * FROM {name}")
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    keep = [i for i, c in enumerate(cols) if c not in HIDDEN]
    cols = [cols[i] for i in keep]
    rows = [[str(r[i]) for i in keep] for r in rows]
    widths = [max([len(c)] + [len(r[i]) for r in rows]) for i, c in enumerate(cols)]
    print(f"\n=== {name} ({len(rows)} rows) ===")
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(v.ljust(w) for v, w in zip(r, widths)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.environ.get("DB_PATH", os.path.join("data", "shopstore.db")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats")
    sub.add_parser("dump")
    t = sub.add_parser("table"); t.add_argument("name")
    s = sub.add_parser("sqldump"); s.add_argument("file", nargs="?")
    l = sub.add_parser("load"); l.add_argument("file")
    e = sub.add_parser("empty"); e.add_argument("--all", action="store_true")
    a = ap.parse_args()

    print(f"# database: {a.db}", file=sys.stderr)
    if a.cmd == "stats":
        conn = connect(a.db)
        for name in existing_tables(conn):
            print(f"{name:12} {conn.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]:6} rows")
    elif a.cmd == "dump":
        conn = connect(a.db)
        for name in existing_tables(conn):
            print_table(conn, name)
    elif a.cmd == "table":
        conn = connect(a.db)
        if a.name not in existing_tables(conn):
            print(f"ERROR: no table called {a.name!r} (tables: {', '.join(existing_tables(conn))})", file=sys.stderr)
            sys.exit(2)
        print_table(conn, a.name)
    elif a.cmd == "sqldump":
        conn = connect(a.db)
        out = open(a.file, "w") if a.file else sys.stdout
        for line in conn.iterdump():
            out.write(line + "\n")
        if a.file:
            out.close()
            print(f"# written to {a.file}", file=sys.stderr)
    elif a.cmd == "load":
        if os.path.exists(a.db) and existing_tables(connect(a.db)):
            sys.exit(f"ERROR: {a.db} already contains tables - stop the app and move it away first")
        os.makedirs(os.path.dirname(os.path.abspath(a.db)), exist_ok=True)
        conn = connect(a.db, must_exist=False)
        conn.executescript(open(a.file).read())
        conn.commit()
        print(f"# loaded {a.file} into {a.db}", file=sys.stderr)
    elif a.cmd == "empty":
        conn = connect(a.db)
        if a.all:
            for name in existing_tables(conn):
                conn.execute(f"DROP TABLE {name}")
            print("# all tables dropped - restart the app to re-create and re-seed them", file=sys.stderr)
        else:
            for name in ("sessions", "cart_items", "order_items", "orders", "stock_log"):
                conn.execute(f"DELETE FROM {name}")
            conn.execute("DELETE FROM users WHERE username <> 'admin'")
            conn.executemany("UPDATE products SET stock=? WHERE sku=?", [(v, k) for k, v in SEED_STOCK.items()])
            print("# customers, sessions, carts and orders deleted; stock reset", file=sys.stderr)
        conn.commit()


if __name__ == "__main__":
    main()
