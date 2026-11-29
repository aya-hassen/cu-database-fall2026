"""Show the four tables as MariaDB reports them, and check the column types.

Run:  python describe_tables.py      (needs DB_PASSWORD set, see app_modern.py)
      python describe_tables.py results/describe_tables.txt
          (also writes the same text to that file, as UTF-8)

Load database/schema.sql first. The script prints the server version, then
DESCRIBE for each table, then checks the types that matter to this project:
the modern tables must report uuid and inet4, the baseline tables char(36) and
varchar(15). It exits with status 1 if any type differs, so it can be used as
a check as well as a record. Run it from the repository root.
"""
import sys

import mysql.connector

from app_modern import get_connection

TABLES = [
    "users_modern",
    "login_log_modern",
    "users_baseline",
    "login_log_baseline",
]

# (table, column): the type DESCRIBE must report for it.
EXPECTED_TYPES = {
    ("users_modern", "id"): "uuid",
    ("login_log_modern", "id"): "uuid",
    ("login_log_modern", "user_id"): "uuid",
    ("login_log_modern", "ip_address"): "inet4",
    ("users_baseline", "id"): "char(36)",
    ("login_log_baseline", "id"): "char(36)",
    ("login_log_baseline", "user_id"): "char(36)",
    ("login_log_baseline", "ip_address"): "varchar(15)",
}

HEADER = ("Field", "Type", "Null", "Key", "Default", "Extra")


def text(value):
    """DESCRIBE values as plain strings (some connector versions give bytes)."""
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray)):
        return value.decode()
    return str(value)


def format_table(rows):
    """Left-aligned columns, like the mariadb command-line client."""
    rows = [HEADER] + [tuple(text(v) for v in row) for row in rows]
    widths = [max(len(r[i]) for r in rows) for i in range(len(HEADER))]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(r, widths)).rstrip()
        for r in rows
    ]


def main():
    out = []

    def say(line=""):
        out.append(line)
        print(line)

    try:
        conn = get_connection()
    except mysql.connector.Error as err:
        sys.exit(f"Cannot connect: {err} (check DB_HOST, DB_PORT, DB_USER, "
                 "DB_PASSWORD, DB_NAME)")
    cursor = conn.cursor()
    types = {}
    try:
        cursor.execute("SELECT VERSION()")
        say("MariaDB version: " + text(cursor.fetchone()[0]))
        say()
        for table in TABLES:
            cursor.execute(f"DESCRIBE {table}")  # fixed table names, no user input
            rows = cursor.fetchall()
            say("DESCRIBE " + table + ";")
            for line in format_table(rows):
                say(line)
            say()
            for row in rows:
                types[(table, text(row[0]))] = text(row[1]).lower()
    except mysql.connector.Error as err:
        sys.exit(f"Database error: {err} (did you load database/schema.sql?)")
    finally:
        cursor.close()
        conn.close()

    say("CHECK: column types against what the project expects")
    failed = 0
    for (table, column), expected in EXPECTED_TYPES.items():
        found = types.get((table, column), "(column missing)")
        ok = found == expected
        failed += not ok
        say(f"  {'OK      ' if ok else 'MISMATCH'}  {table}.{column}: "
            f"expected {expected}, found {found}")
    say()
    say("All types as expected." if not failed
        else f"{failed} column type(s) differ from the schema.")

    if len(sys.argv) > 1:
        with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(out) + "\n")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()