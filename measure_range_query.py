"""Range queries: INET4 against text addresses, both indexed.

Run:  python measure_range_query.py [rows] [repeats] [output_file]
      defaults: 200000 rows, 20 repeats

The same addresses (generate_data.build_rows, fixed seed) go into two tables
that differ only in the column type. Three ways of asking "how many addresses
lie between LOW and HIGH" are compared:

  inet4            INET4 column, BETWEEN
  text_naive       VARCHAR(15) column, BETWEEN (compares text)
  text_inet_aton   VARCHAR(15) column, INET_ATON(ip) BETWEEN ... (numeric, but
                   the function hides the column from an index range scan)

For each: the answer, whether it matches the count computed in Python, what
EXPLAIN says, and the query time over repeats interleaved across the variants
(median, minimum, maximum, standard deviation). Everything happens in a
scratch database (sql_features_range) that is dropped at the end.
"""
import ipaddress
import statistics
import sys
import time

from db import get_connection, ident, server_version
from generate_data import build_rows, insert_chunks

SCRATCH = "sql_features_range"
LOW, HIGH = "10.0.0.0", "10.63.255.255"

TABLES = {"range_inet4": "INET4 NOT NULL", "range_text": "VARCHAR(15) CHARACTER SET ascii NOT NULL"}

# name -> query. Table names are quoted by db.ident(); the bounds are always
# passed as parameters (BOUNDS), never written into the statement.
BOUNDS = (LOW, HIGH)
QUERIES = {
    "inet4": f"SELECT COUNT(*) FROM {ident('range_inet4')} WHERE ip BETWEEN %s AND %s",
    "text_naive": f"SELECT COUNT(*) FROM {ident('range_text')} WHERE ip BETWEEN %s AND %s",
    "text_inet_aton": (f"SELECT COUNT(*) FROM {ident('range_text')} "
                       "WHERE INET_ATON(ip) BETWEEN INET_ATON(%s) AND INET_ATON(%s)"),
}


def build(cursor, ips):
    """Create both tables in the current database and fill them with the same addresses."""
    for name, column in TABLES.items():
        cursor.execute(f"DROP TABLE IF EXISTS {ident(name)}")
        cursor.execute(f"CREATE TABLE {ident(name)} (id INT AUTO_INCREMENT PRIMARY KEY, "
                       f"ip {column}, KEY (ip)) ENGINE=InnoDB")
        insert_chunks(cursor, f"INSERT INTO {ident(name)} (ip) VALUES (%s)", [(ip,) for ip in ips])
        cursor.execute(f"ANALYZE TABLE {ident(name)}")
        cursor.fetchall()


def expected_count(ips):
    low, high = ipaddress.IPv4Address(LOW), ipaddress.IPv4Address(HIGH)
    return sum(1 for ip in ips if low <= ipaddress.IPv4Address(ip) <= high)


def count_matches(cursor, name):
    cursor.execute(QUERIES[name], BOUNDS)
    (count,) = cursor.fetchone()
    return count


def explain(cursor, name):
    cursor.execute("EXPLAIN " + QUERIES[name], BOUNDS)
    columns = [d[0] for d in cursor.description]
    return dict(zip(columns, cursor.fetchone()))


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200_000
    repeats = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    out_file = sys.argv[3] if len(sys.argv) > 3 else None
    lines = []

    def say(line=""):
        print(line)
        lines.append(line)

    ips = [ip for _id, _user, ip in build_rows(n, n, "unused")[1]]
    want = expected_count(ips)
    conn = get_connection()
    cursor = conn.cursor()
    try:
        say(f"MariaDB version: {server_version(cursor)}")
        say(f"Rows: {n:,}, range {LOW} to {HIGH}, expected matches: {want:,}, repeats: {repeats}")
        say()
        cursor.execute(f"DROP DATABASE IF EXISTS {ident(SCRATCH)}")
        cursor.execute(f"CREATE DATABASE {ident(SCRATCH)}")
        cursor.execute(f"USE {ident(SCRATCH)}")
        build(cursor, ips)
        conn.commit()

        times = {name: [] for name in QUERIES}
        counts = {}
        for _ in range(repeats):
            for name in QUERIES:
                start = time.perf_counter()
                counts[name] = count_matches(cursor, name)
                times[name].append(1000 * (time.perf_counter() - start))

        say(f"{'variant':<16}{'matches':>9}{'correct':>9}{'EXPLAIN type':>14}{'rows est.':>11}"
            f"{'median ms':>11}{'min ms':>9}{'max ms':>9}{'stdev ms':>10}")
        for name in QUERIES:
            plan, t = explain(cursor, name), times[name]
            sd = statistics.stdev(t) if len(t) > 1 else 0.0
            say(f"{name:<16}{counts[name]:>9}{str(counts[name] == want):>9}{plan['type']:>14}"
                f"{plan['rows']:>11}{statistics.median(t):>11.2f}{min(t):>9.2f}{max(t):>9.2f}{sd:>10.2f}")
    finally:
        cursor.execute(f"DROP DATABASE IF EXISTS {ident(SCRATCH)}")
        conn.commit()
        cursor.close()
        conn.close()
        if out_file:
            with open(out_file, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()