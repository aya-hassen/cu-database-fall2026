"""Edge cases and failure modes: what do UUID, INET4, INET6 and RETURNING do
when they are given something awkward?

Run:  python edge_cases.py [output_file]
No project data is needed. Everything happens in a scratch database
(sql_features_edge) that is dropped at the end; the project tables are not touched.

Six experiments, each printing what the server actually did, so a reader
sees the behaviour instead of taking our word for it:

  1. UUID against CHAR(36): which spellings the native type accepts, and what
     it does with garbage. The CHAR(36) baseline stores anything.
  2. INET4 against VARCHAR(15): the same for addresses, plus an INET6 column
     that holds both IPv4 and IPv6 addresses.
  3. The same inputs under strict and non-strict sql_mode: does bad input fail,
     or is it silently turned into something else?
  4. RETURNING: the statements it works with (multi-row INSERT, INSERT ...
     SELECT, ON DUPLICATE KEY UPDATE, REPLACE), what it does inside a
     transaction that is rolled back, how it interacts with a trigger, and
     what it refuses (multi-table DELETE).
  5. Whether ORDER BY on UUID() / UUID_V4() / UUID_V7() values follows creation order.
  6. INET4 values in INET6 columns, and aggregates or subqueries inside RETURNING.

Results depend on the server version. The output states the version it ran
on; a result file committed in results/ belongs to that version only.
"""
import sys
import time
import warnings

import mysql.connector

from db import get_connection, ident, server_version, version_tuple

# The connector turns server warnings into Python warnings; this script prints
# them itself (see mark and show), so the duplicates on stderr are silenced.
warnings.filterwarnings("ignore")

SCRATCH = "sql_features_edge"
OUT = []


def say(line=""):
    print(line)
    OUT.append(line)


def attempt(cursor, sql, params=None):
    """Run one statement. Return ('ok', rows) or ('error', message)."""
    try:
        cursor.execute(sql, params)
        rows = cursor.fetchall() if cursor.with_rows else []
        return "ok", rows, cursor.warnings
    except mysql.connector.Error as err:
        return "error", f"{err.errno}: {err.msg}", None


def mark(outcome):
    """One word for a table cell: REJECTED, accepted, or accepted+WARNING when the
    server took the statement but raised a warning (it changed or cut the value)."""
    if outcome[0] == "error":
        return "REJECTED"
    return "accepted+WARNING" if outcome[2] else "accepted"


def show(label, outcome):
    status, detail, warnings = outcome
    if status == "ok":
        text = "accepted"
        if detail:
            text += f", returned {detail}"
        if warnings:
            text += "  [warning: " + "; ".join(w[2] for w in warnings) + "]"
    else:
        text = f"REJECTED  {detail}"
    say(f"  {label:<34} {text}")


# ---- 1. UUID ----------------------------------------------------------------

UUID_INPUTS = [
    ("canonical lowercase", "5f4d2a10-3b7c-4e0a-9d51-0a1b2c3d4e5f"),
    ("uppercase", "5F4D2A10-3B7C-4E0A-9D51-0A1B2C3D4E5F"),
    ("without dashes", "5f4d2a103b7c4e0a9d510a1b2c3d4e5f"),
    ("with braces", "{5f4d2a10-3b7c-4e0a-9d51-0a1b2c3d4e5f}"),
    ("one character too short", "5f4d2a10-3b7c-4e0a-9d51-0a1b2c3d4e5"),
    ("not hexadecimal", "zzzzzzzz-3b7c-4e0a-9d51-0a1b2c3d4e5f"),
    ("empty string", ""),
    ("plain text", "not-a-uuid"),
]


def experiment_uuid(cursor, label):
    say(f"== 1. UUID against CHAR(36)   (sql_mode: {label})")
    cursor.execute("DROP TABLE IF EXISTS t_uuid_native, t_uuid_char")
    cursor.execute("CREATE TABLE t_uuid_native (v UUID NOT NULL)")
    cursor.execute("CREATE TABLE t_uuid_char (v CHAR(36) CHARACTER SET ascii NOT NULL)")
    say(f"  {'input':<34} {'UUID column':<20} CHAR(36) column")
    for name, value in UUID_INPUTS:
        native = attempt(cursor, "INSERT INTO t_uuid_native VALUES (%s)", (value,))
        plain = attempt(cursor, "INSERT INTO t_uuid_char VALUES (%s)", (value,))
        n, p = mark(native), mark(plain)
        say(f"  {name:<34} {n:<20} {p}")
    cursor.execute("SELECT v FROM t_uuid_native ORDER BY v")
    stored = [str(r[0]) for r in cursor.fetchall()]
    say(f"  what the UUID column stored: {stored}")
    cursor.execute("SELECT COUNT(*) FROM t_uuid_char")
    say(f"  CHAR(36) rows stored: {cursor.fetchone()[0]} of {len(UUID_INPUTS)} (it checks nothing)")
    say()


# ---- 2. INET4 / INET6 ---------------------------------------------------------

INET_INPUTS = [
    ("plain IPv4", "192.168.1.10"),
    ("leading zeros", "192.168.001.010"),
    ("only three parts", "192.168.1"),
    ("part above 255", "256.1.1.1"),
    ("trailing space", "192.168.1.10 "),
    ("IPv6 loopback", "::1"),
    ("IPv4-mapped IPv6", "::ffff:192.168.1.10"),
    ("plain text", "not-an-ip"),
]


def experiment_inet(cursor, label):
    say(f"== 2. INET4 and INET6 against VARCHAR(15)   (sql_mode: {label})")
    cursor.execute("DROP TABLE IF EXISTS t_ip4, t_ip6, t_ipchar")
    cursor.execute("CREATE TABLE t_ip4 (v INET4 NOT NULL)")
    cursor.execute("CREATE TABLE t_ip6 (v INET6 NOT NULL)")
    cursor.execute("CREATE TABLE t_ipchar (v VARCHAR(15) CHARACTER SET ascii NOT NULL)")
    say(f"  {'input':<24} {'INET4':<18} {'INET6':<18} VARCHAR(15)")
    for name, value in INET_INPUTS:
        marks = []
        for table in ("t_ip4", "t_ip6", "t_ipchar"):
            outcome = attempt(cursor, f"INSERT INTO {ident(table)} VALUES (%s)", (value,))
            marks.append(mark(outcome))
        say(f"  {name:<24} {marks[0]:<18} {marks[1]:<18} {marks[2]}")
    cursor.execute("SELECT v FROM t_ip4 ORDER BY v")
    say(f"  INET4 stored:  {[str(r[0]) for r in cursor.fetchall()]}")
    cursor.execute("SELECT v FROM t_ip6 ORDER BY v")
    say(f"  INET6 stored:  {[str(r[0]) for r in cursor.fetchall()]}")
    cursor.execute("SELECT v FROM t_ipchar ORDER BY v")
    say(f"  VARCHAR stored: {[r[0] for r in cursor.fetchall()]}")
    say()


# ---- 4. RETURNING ---------------------------------------------------------------

def experiment_returning(cursor, conn, version):
    say("== 4. RETURNING: what it works with, and what it refuses")
    cursor.execute("DROP TABLE IF EXISTS r_items, r_other")
    cursor.execute("CREATE TABLE r_items (id INT AUTO_INCREMENT PRIMARY KEY, "
                   "name VARCHAR(20) NOT NULL UNIQUE, qty INT NOT NULL DEFAULT 0, "
                   "created TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    cursor.execute("CREATE TABLE r_other (item_id INT PRIMARY KEY)")
    conn.commit()

    show("multi-row INSERT", attempt(
        cursor, "INSERT INTO r_items (name, qty) VALUES ('a', 1), ('b', 2), ('c', 3) "
                "RETURNING id, name"))
    show("INSERT ... SELECT", attempt(
        cursor, "INSERT INTO r_items (name, qty) SELECT 'd', 4 FROM DUAL RETURNING id, name"))
    show("ON DUPLICATE KEY UPDATE", attempt(
        cursor, "INSERT INTO r_items (name, qty) VALUES ('a', 10) "
                "ON DUPLICATE KEY UPDATE qty = qty + VALUES(qty) RETURNING id, name, qty"))
    show("REPLACE", attempt(
        cursor, "REPLACE INTO r_items (name, qty) VALUES ('b', 20) RETURNING id, name, qty"))
    show("expression and alias", attempt(
        cursor, "INSERT INTO r_items (name, qty) VALUES ('e', 5) "
                "RETURNING UPPER(name) AS shouting, qty * 2 AS doubled"))
    show("DELETE ... RETURNING *", attempt(
        cursor, "DELETE FROM r_items WHERE name = 'e' RETURNING id, name, qty"))

    cursor.execute("INSERT INTO r_other VALUES (1)")
    show("multi-table DELETE", attempt(
        cursor, "DELETE r_items FROM r_items JOIN r_other ON r_other.item_id = r_items.id "
                "RETURNING r_items.id"))

    if version >= (13, 0, 0):
        show("UPDATE ... RETURNING", attempt(
            cursor, "UPDATE r_items SET qty = qty + 1 WHERE name = 'a' RETURNING id, qty"))
    else:
        say(f"  {'UPDATE ... RETURNING':<34} not run: needs MariaDB 13.0 or newer")

    # Inside a transaction that is rolled back: the rows came back, but are they kept?
    conn.commit()
    status, rows, _ = attempt(
        cursor, "INSERT INTO r_items (name, qty) VALUES ('ghost', 99) RETURNING id, name")
    conn.rollback()
    cursor.execute("SELECT COUNT(*) FROM r_items WHERE name = 'ghost'")
    kept = cursor.fetchone()[0]
    say(f"  {'INSERT then ROLLBACK':<34} returned {rows}; rows kept after rollback: {kept}")

    # A BEFORE INSERT trigger that changes the data: does RETURNING show the stored value?
    cursor.execute("DROP TRIGGER IF EXISTS r_items_bi")
    cursor.execute("CREATE TRIGGER r_items_bi BEFORE INSERT ON r_items "
                   "FOR EACH ROW SET NEW.name = UPPER(NEW.name)")
    status, rows, _ = attempt(
        cursor, "INSERT INTO r_items (name, qty) VALUES ('quiet', 1) RETURNING name")
    cursor.execute("SELECT name FROM r_items WHERE qty = 1 AND name LIKE 'QUIET'")
    stored = cursor.fetchone()
    say(f"  {'BEFORE INSERT trigger':<34} client typed 'quiet', RETURNING gave {rows}, "
        f"table holds {stored}")
    conn.rollback()
    say()


# ---- 5. UUID ordering by version ------------------------------------------------

def experiment_uuid_order(cursor, version):
    say("== 5. Does ORDER BY on a UUID follow creation order?")
    # whole statements, so no SQL is assembled from names at run time
    makers = {"UUID": "SET @u = UUID()"}
    if version >= (11, 7, 0):
        makers.update({"UUID_V4": "SET @u = UUID_V4()", "UUID_V7": "SET @u = UUID_V7()"})
    for function, make in makers.items():
        cursor.execute("DROP TABLE IF EXISTS t_order")
        cursor.execute("CREATE TABLE t_order (n INT PRIMARY KEY, v UUID NOT NULL, "
                       "s CHAR(36) CHARACTER SET ascii NOT NULL)")
        for n in range(200):
            cursor.execute(make)
            cursor.execute("INSERT INTO t_order VALUES (%s, @u, @u)", (n,))
            time.sleep(0.002)
        result = []
        for column in ("v", "s"):
            cursor.execute(f"SELECT n FROM t_order ORDER BY {ident(column)}")
            result.append([r[0] for r in cursor.fetchall()] == list(range(200)))
        say(f"  {function + '()':<34} UUID column: {result[0]}   CHAR(36) column: {result[1]}")
    if len(makers) == 1:
        say("  UUID_V4() and UUID_V7() not run: need MariaDB 11.7 or newer")
    say()


# ---- 6. INET4 with INET6, and RETURNING restrictions ----------------------------

def experiment_limits(cursor, conn, version):
    say("== 6. INET4 with INET6, and what RETURNING may not contain")
    cursor.execute("DROP TABLE IF EXISTS t_a, t_b, t_ret")
    cursor.execute("CREATE TABLE t_a (v INET4 NOT NULL)")
    cursor.execute("CREATE TABLE t_b (v INET6 NOT NULL)")
    cursor.execute("INSERT INTO t_a VALUES ('192.168.1.10')")
    if version >= (11, 3, 0):
        show("INET4 column into INET6 column", attempt(cursor, "INSERT INTO t_b SELECT v FROM t_a"))
        show("join INET4 = INET6", attempt(cursor, "SELECT COUNT(*) FROM t_a JOIN t_b ON t_a.v = t_b.v"))
    else:
        say("  INET4 to INET6 conversion not run: needs MariaDB 11.3 or newer")
    cursor.execute("CREATE TABLE t_ret (n INT)")
    show("aggregate in RETURNING", attempt(cursor, "INSERT INTO t_ret VALUES (1), (2) RETURNING SUM(n)"))
    show("two-row subquery in RETURNING", attempt(
        cursor, "INSERT INTO t_ret VALUES (3) RETURNING (SELECT v FROM t_a UNION ALL SELECT v FROM t_a)"))
    conn.rollback()
    say()


def main():
    out_file = sys.argv[1] if len(sys.argv) > 1 else None
    conn = get_connection()
    conn.get_warnings = True  # so cursor.warnings is filled after each statement
    cursor = conn.cursor()
    try:
        version = server_version(cursor)
        say(f"MariaDB version: {version}")
        cursor.execute("SELECT @@GLOBAL.sql_mode")
        say(f"Server default sql_mode: {cursor.fetchone()[0]}")
        say()
        cursor.execute(f"DROP DATABASE IF EXISTS {ident(SCRATCH)}")
        cursor.execute(f"CREATE DATABASE {ident(SCRATCH)}")
        cursor.execute(f"USE {ident(SCRATCH)}")

        strict = "STRICT_TRANS_TABLES,STRICT_ALL_TABLES,ERROR_FOR_DIVISION_BY_ZERO"
        for label, mode in (("strict", strict), ("non-strict, empty", "")):
            cursor.execute("SET SESSION sql_mode = %s", (mode,))
            experiment_uuid(cursor, label)
            experiment_inet(cursor, label)
        cursor.execute("SET SESSION sql_mode = DEFAULT")
        experiment_returning(cursor, conn, version_tuple(version))
        experiment_uuid_order(cursor, version_tuple(version))
        experiment_limits(cursor, conn, version_tuple(version))
    finally:
        cursor.execute(f"DROP DATABASE IF EXISTS {ident(SCRATCH)}")
        conn.commit()
        cursor.close()
        conn.close()
        if out_file:
            with open(out_file, "w", encoding="utf-8") as handle:
                handle.write("\n".join(OUT) + "\n")


if __name__ == "__main__":
    main()