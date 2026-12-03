"""Insert speed: does the id type, or the order the ids arrive in, change how
fast rows go in?

Run:  python measure_insert_speed.py [rows] [repeats] [output_file]
      defaults: 100000 rows, 5 repeats

Up to seven variants, one table each, identical except for the primary key:

  char_v4    CHAR(36) key, random version-4 UUIDs made in Python
  char_v7    CHAR(36) key, time-ordered version-7 UUIDs made in Python
  uuid_v4    UUID key,     random version-4 UUIDs made in Python
  uuid_v7    UUID key,     time-ordered version-7 UUIDs made in Python
  uuid_server UUID key with DEFAULT UUID(), made by the server (the project's
              modern version)
  uuid_server_v4, uuid_server_v7
              the same with DEFAULT UUID_V4() / UUID_V7() (MariaDB 11.7+), which
              separates "made by the server" from "which UUID version"

What is held constant: the same number of rows, the same payload columns, the
same batch size (1,000 rows per INSERT, one COMMIT per batch), a fresh table
for every repeat, InnoDB on all of them. What the script reports for each
variant over all repeats: median, minimum, maximum and standard deviation of
the total insert time, rows per second at the median, and the table size
after the load.

How to read the result: a random key lands anywhere in the primary-key index,
a time-ordered key always lands at the end. That difference only costs time
once the index no longer fits in memory (innodb_buffer_pool_size). The script
prints the buffer pool size and the final index size so a reader can tell
which case they measured. With the default 100,000 rows both usually fit, and
then the variants differ little; raise the row count, or lower the buffer
pool, to reach the other case.

The scratch database (sql_features_speed) is dropped at the end; the project
tables are not touched.
"""
import os
import statistics
import sys
import time
import uuid

from db import get_connection, ident, server_version, version_tuple

SCRATCH = "sql_features_speed"
BATCH = 1000

VARIANTS = {
    "char_v4": ("CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL", "v4"),
    "char_v7": ("CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL", "v7"),
    "uuid_v4": ("UUID NOT NULL", "v4"),
    "uuid_v7": ("UUID NOT NULL", "v7"),
    "uuid_server": ("UUID NOT NULL DEFAULT UUID()", "server"),
    "uuid_server_v4": ("UUID NOT NULL DEFAULT UUID_V4()", "server"),
    "uuid_server_v7": ("UUID NOT NULL DEFAULT UUID_V7()", "server"),
}
NEEDS_11_7 = ("uuid_server_v4", "uuid_server_v7")  # UUID_V4() and UUID_V7()


def uuid7():
    """A version-7 UUID: 48-bit millisecond timestamp, then random bits.

    Written out here because uuid.uuid7() only exists from Python 3.14 on and
    this repository supports 3.13."""
    millis = int(time.time() * 1000) & ((1 << 48) - 1)
    rand = int.from_bytes(os.urandom(10), "big")
    rand_a = (rand >> 62) & 0xFFF           # 12 bits
    rand_b = rand & ((1 << 62) - 1)         # 62 bits
    value = (millis << 80) | (0x7 << 76) | (rand_a << 64) | (0x2 << 62) | rand_b
    return str(uuid.UUID(int=value))


def make_ids(kind, n):
    if kind == "v4":
        return [str(uuid.uuid4()) for _ in range(n)]
    if kind == "v7":
        return [uuid7() for _ in range(n)]
    return None  # the server makes them


def load(cursor, conn, table, kind, n):
    """Insert n rows in batches and return the elapsed seconds (ids are made first, untimed)."""
    ids = make_ids(kind, n)
    t = ident(table)
    start = time.perf_counter()
    for first in range(0, n, BATCH):
        count = min(BATCH, n - first)
        if ids is None:
            cursor.executemany(f"INSERT INTO {t} (note) VALUES (%s)",
                               [("row",)] * count)
        else:
            cursor.executemany(f"INSERT INTO {t} (id, note) VALUES (%s, %s)",
                               [(ids[first + i], "row") for i in range(count)])
        conn.commit()
    return time.perf_counter() - start


def table_size(cursor, table):
    cursor.execute(f"ANALYZE TABLE {ident(table)}")
    cursor.fetchall()
    cursor.execute("SELECT DATA_LENGTH, INDEX_LENGTH FROM information_schema.TABLES "
                   "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s", (SCRATCH, table))
    data, index = cursor.fetchone()
    return int(data), int(index)


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
    repeats = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    out_file = sys.argv[3] if len(sys.argv) > 3 else None
    lines = []

    def say(line=""):
        print(line)
        lines.append(line)

    conn = get_connection()
    cursor = conn.cursor()
    try:
        version = server_version(cursor)
        say(f"MariaDB version: {version}")
        variants = {name: spec for name, spec in VARIANTS.items()
                    if name not in NEEDS_11_7 or version_tuple(version) >= (11, 7, 0)}
        if len(variants) < len(VARIANTS):
            say("Skipped (need MariaDB 11.7 or newer): " + ", ".join(NEEDS_11_7))
        cursor.execute("SELECT @@innodb_buffer_pool_size, @@innodb_flush_log_at_trx_commit")
        pool, flush = cursor.fetchone()
        say(f"innodb_buffer_pool_size: {int(pool):,} bytes, innodb_flush_log_at_trx_commit: {flush}")
        say(f"Rows per run: {n:,}, batch: {BATCH} rows per INSERT and COMMIT, repeats: {repeats}")
        say(f"Python: {sys.version.split()[0]}, CPUs seen by Python: {os.cpu_count()}")
        say()

        cursor.execute(f"DROP DATABASE IF EXISTS {ident(SCRATCH)}")
        cursor.execute(f"CREATE DATABASE {ident(SCRATCH)}")
        cursor.execute(f"USE {ident(SCRATCH)}")

        times = {name: [] for name in variants}
        sizes = {}
        # Interleave the variants round by round, so a slow moment on the
        # machine does not land on just one of them.
        for r in range(1, repeats + 1):
            for name, (column, kind) in variants.items():
                table = f"speed_{name}"
                cursor.execute(f"DROP TABLE IF EXISTS {ident(table)}")
                cursor.execute(f"CREATE TABLE {ident(table)} (id {column}, "
                               "note VARCHAR(10) NOT NULL, PRIMARY KEY (id)) ENGINE=InnoDB")
                seconds = load(cursor, conn, table, kind, n)
                times[name].append(seconds)
                if r == repeats:
                    sizes[name] = table_size(cursor, table)
            say(f"repeat {r} done: " + "   ".join(
                f"{name} {times[name][-1]:.2f}s" for name in variants))

        say()
        say(f"{'variant':<16}{'median s':>10}{'min s':>9}{'max s':>9}{'stdev s':>9}"
            f"{'rows/s':>10}{'data+index MB':>16}")
        base = statistics.median(times["char_v4"])
        for name in variants:
            t = times[name]
            med = statistics.median(t)
            sd = statistics.stdev(t) if len(t) > 1 else 0.0
            data, index = sizes[name]
            say(f"{name:<16}{med:>10.2f}{min(t):>9.2f}{max(t):>9.2f}{sd:>9.2f}"
                f"{n / med:>10,.0f}{(data + index) / 1e6:>16.1f}")
        say()
        say("Median time relative to char_v4 (1.00 = the same; below 1.00 = faster):")
        for name in variants:
            say(f"  {name:<16}{statistics.median(times[name]) / base:>6.2f}")
        say()
        say("Spread: when max minus min is a large part of the median, the machine was "
            "too noisy to rank those variants.")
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