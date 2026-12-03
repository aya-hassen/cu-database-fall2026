"""Migration under load: what happens to writes while the types are converted?

Run:  python measure_concurrent_alter.py [rows] [repeats] [output_file]
      defaults: 200000 rows, 3 repeats

measure_migration.py times the conversion on idle tables. A real table keeps
receiving writes, so this script runs one writer thread that inserts login
rows as fast as it can while the ALTER TABLE runs, and records what the writer
saw. The ALTER is the same one every time: login_log's id and user_id from
CHAR(36) to UUID and ip_address from VARCHAR(15) to INET4. Only the clause that
says how the server may run it changes:

  default            no ALGORITHM or LOCK clause: the server picks
  copy_lock_none     ALGORITHM=COPY, LOCK=NONE   (asks for writes to continue)
  copy_lock_shared   ALGORITHM=COPY, LOCK=SHARED (explicitly lets reads, not writes)
  inplace            ALGORITHM=INPLACE           (asks for no table copy)
  instant_add_column ALGORITHM=INSTANT, ADD COLUMN: the reference for "no stall at all";
                     it changes no types, so it is not the same work

What each run records, taken from the writer's point of view:
  alter seconds          how long the ALTER took
  writes during          INSERTs that completed while the ALTER was running
  longest stall ms       the longest single INSERT during the run, which is
                         the pause an application would have felt
  writer errors          INSERTs that failed, with the first error message
  ALTER outcome          done, or the server's refusal
  rows intact            every row the writer inserted is read back afterwards

Every statement the server refuses is a result, not a crash: "this combination
is not allowed on this version" is exactly what a reader needs to know.
The table is built in a scratch database (sql_features_concurrent), refilled
from scratch for every run, and dropped at the end. The project tables are not
touched. The results belong to the server version printed at the top.
"""
import statistics
import sys
import threading
import time
import uuid

import mysql.connector

from db import get_connection, ident, server_version

SCRATCH = "sql_features_concurrent"
TABLE = "login_log_baseline"
WRITER_IP = "172.16.0.1"  # build() only makes 10.x addresses, so this marks the writer's rows

CONVERT = ("MODIFY id UUID NOT NULL, MODIFY user_id UUID NOT NULL, "
           "MODIFY ip_address INET4 NOT NULL")

# name -> the ALTER clause list after the table name
MODES = {
    "default": CONVERT,
    "copy_lock_none": CONVERT + ", ALGORITHM=COPY, LOCK=NONE",
    "copy_lock_shared": CONVERT + ", ALGORITHM=COPY, LOCK=SHARED",
    "inplace": CONVERT + ", ALGORITHM=INPLACE",
    "instant_add_column": "ADD COLUMN note VARCHAR(10) NULL, ALGORITHM=INSTANT",
}


def build(cursor, n):
    """Create the table and fill it with n rows made by the server (SEQUENCE engine)."""
    cursor.execute(f"DROP TABLE IF EXISTS {ident(TABLE)}")
    cursor.execute(
        f"CREATE TABLE {ident(TABLE)} ("
        " id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,"
        " user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,"
        " ip_address VARCHAR(15) CHARACTER SET ascii NOT NULL,"
        " logged_in_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
        " PRIMARY KEY (id), KEY idx_user (user_id)) ENGINE=InnoDB")
    cursor.execute(
        f"INSERT INTO {ident(TABLE)} (id, user_id, ip_address) "
        "SELECT UUID(), UUID(), CONCAT('10.', seq MOD 250, '.', seq MOD 200, '.', seq MOD 100 + 1) "
        "FROM seq_1_to_%s", (n,))


class Writer(threading.Thread):
    """Inserts one row at a time on its own connection and records each INSERT's duration."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.samples = []          # (start_time, duration) of each completed INSERT
        self.errors = []
        self.written = {}          # id -> user_id of every INSERT the server accepted
        self.ready = threading.Event()

    def run(self):
        conn = get_connection(SCRATCH)
        conn.autocommit = True
        cursor = conn.cursor()
        insert = (f"INSERT INTO {ident(TABLE)} (id, user_id, ip_address) "
                  "VALUES (%s, %s, %s)")
        self.ready.set()
        while not self.stop.is_set():
            row = (str(uuid.uuid4()), str(uuid.uuid4()), WRITER_IP)
            start = time.perf_counter()
            try:
                cursor.execute(insert, row)
                self.samples.append((start, time.perf_counter() - start))
                self.written[row[0]] = row[1]
            except mysql.connector.Error as err:
                self.errors.append(f"{err.errno}: {err.msg}")
                time.sleep(0.01)
        cursor.close()
        conn.close()


def count_intact(cursor, written):
    """How many of the writer's rows are in the table, with the same user_id and address."""
    cursor.execute(f"SELECT id, user_id, ip_address FROM {ident(TABLE)} WHERE ip_address = %s",
                   (WRITER_IP,))
    found = {str(i): str(u) for i, u, ip in cursor.fetchall() if str(ip) == WRITER_IP}
    return sum(1 for key, user in written.items() if found.get(key) == user)


def one_run(conn, cursor, mode, n):
    build(cursor, n)
    conn.commit()
    writer = Writer()
    writer.start()
    writer.ready.wait()
    t_warm = time.perf_counter()
    time.sleep(1.0)                       # let the writer reach steady state

    outcome, t0 = "done", time.perf_counter()
    try:
        cursor.execute(f"ALTER TABLE {ident(TABLE)} {MODES[mode]}")
    except mysql.connector.Error as err:
        outcome = f"REFUSED {err.errno}: {err.msg}"
    t1 = time.perf_counter()

    time.sleep(0.5)                       # a little after, to see recovery
    writer.stop.set()
    writer.join()
    conn.commit()                         # fresh snapshot before reading the writer's rows
    intact = count_intact(cursor, writer.written)

    during = [d for s, d in writer.samples if t0 <= s <= t1]
    rate_before = sum(1 for s, d in writer.samples if t_warm <= s < t0) / (t0 - t_warm)
    refused = outcome != "done"
    # an INSERT that began before the ALTER but finished during it was stalled by it
    stalled = [d for s, d in writer.samples if s < t1 and s + d >= t0]
    return {
        "alter_s": t1 - t0,
        "writes_during": None if refused else len(during),
        "expected_if_unblocked": None if refused else rate_before * (t1 - t0),
        "rate_before": rate_before,
        "longest_stall_ms": 1000 * max(stalled, default=0.0),
        "errors": len(writer.errors),
        "first_error": writer.errors[0] if writer.errors else "",
        "outcome": outcome,
        "written": len(writer.written),
        "intact": intact,
    }


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200_000
    repeats = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    out_file = sys.argv[3] if len(sys.argv) > 3 else None
    lines = []

    def say(line=""):
        print(line)
        lines.append(line)

    conn = get_connection()
    cursor = conn.cursor()
    try:
        say(f"MariaDB version: {server_version(cursor)}")
        say(f"Table: {n:,} rows, one writer thread inserting single rows, {repeats} runs per mode")
        say()
        cursor.execute(f"DROP DATABASE IF EXISTS {ident(SCRATCH)}")
        cursor.execute(f"CREATE DATABASE {ident(SCRATCH)}")
        cursor.execute(f"USE {ident(SCRATCH)}")

        results = {mode: [] for mode in MODES}
        for r in range(1, repeats + 1):
            for mode in MODES:
                res = one_run(conn, cursor, mode, n)
                results[mode].append(res)
                if res["intact"] != res["written"]:
                    say(f"run {r}  {mode}: only {res['intact']} of {res['written']} writer rows intact")
                if res["writes_during"] is None:
                    say(f"run {r}  {mode:<19} {res['outcome']}")
                    continue
                say(f"run {r}  {mode:<19} done  alter {res['alter_s']:.2f}s  "
                    f"writes during {res['writes_during']:>5} "
                    f"(about {res['expected_if_unblocked']:.0f} if unblocked, "
                    f"writer ran at {res['rate_before']:.0f}/s before)  "
                    f"longest stall {res['longest_stall_ms']:>8.1f} ms  errors {res['errors']}")

        say()
        say(f"{'mode':<20}{'ALTER median s':>15}{'writes during (med)':>21}"
            f"{'if unblocked (med)':>20}{'longest stall (max ms)':>24}{'writer errors':>15}")
        for mode, runs in results.items():
            done = [x for x in runs if x["writes_during"] is not None]
            if not done:
                say(f"{mode:<20}{'refused by the server in every run':>15}")
                continue
            say(f"{mode:<20}{statistics.median(x['alter_s'] for x in done):>15.2f}"
                f"{statistics.median(x['writes_during'] for x in done):>21.0f}"
                f"{statistics.median(x['expected_if_unblocked'] for x in done):>20.0f}"
                f"{max(x['longest_stall_ms'] for x in done):>24.1f}"
                f"{sum(x['errors'] for x in done):>15}")
        say()
        for mode, runs in results.items():
            outcomes = {x["outcome"] for x in runs}
            if outcomes != {"done"}:
                say(f"{mode}: {sorted(outcomes)[0]}")
            firsts = [x["first_error"] for x in runs if x["first_error"]]
            if firsts:
                say(f"{mode}: first writer error: {firsts[0]}")
        written = sum(x["written"] for runs in results.values() for x in runs)
        intact = sum(x["intact"] for runs in results.values() for x in runs)
        say(f"Writer rows checked after every run: {intact} of {written} present and unchanged.")
        if intact != written:
            sys.exit("Rows written during the test were lost or changed.")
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